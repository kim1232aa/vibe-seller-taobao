"""Service orchestration for the independent Material Center workbench."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import shutil
import tempfile
from typing import Any
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import vision
from app.config import DOWNLOADS_DIR as DOWNLOADS_DIR
from app.main_3_4.qianniu_material_browser import MaterialReadError
from app.main_3_4.source_fetcher import HttpSourceImageFetcher
from app.material_center.generation_options import (
    overlay_copy_from_note,
    prepare_overlay_plan,
    render_preset_context,
    resolve_generation_preset,
    scene_base_prompt,
)
from app.material_center.image_ops import (
    cutout_white_bg_to_transparent_png,
    normalize_scene_image,
    purify_white_background,
    rank_reference_slots,
    render_scene_text_overlay,
    validate_material_image_bytes,
)
from app.material_center.prompts import (
    extract_preset_profile,
    generate_copy_draft,
    generation_size_hint,
    write_material_brief,
)
from app.material_center.qianniu_sync import (
    fetch_item_square_references,
    fetch_material_center_page,
)
from app.material_center.reviewer import (
    MaterialReviewOutcome,
    review_material_candidate,
)
from app.material_center.service_helpers import (
    _candidate_out as _candidate_out,
    _compute_item_status as _compute_item_status,
    _item_missing_types as _item_missing_types,
    _merge_copy_draft,
    _now_iso as _now_iso,
    _resolve_generation_provider,
    _write_asset_sync,
    compute_counts as compute_counts,
    load_item_and_candidates as load_item_and_candidates,
    pack_material_archive_sync as pack_material_archive_sync,
    read_material_asset,
    resolve_material_asset_path as resolve_material_asset_path,
    serialize_item as serialize_item,
)
from app.material_center.spec import (
    OVERLAY_METHOD,
    MaterialType,
    material_aspect,
    material_filename,
    parse_material_type,
    target_dimensions,
)
from app.models.main_3_4 import Main34Item
from app.models.material_center import (
    MaterialCenterCandidate,
    MaterialCenterItem,
)
from app.models.store import Store
from app.vision_magpie import MAGPIE_GENERATION_TIMEOUT_S


async def _apply_observed_video_status(
    db: AsyncSession,
    store_id: str,
    item_id: str,
    assets: dict[str, Any],
    now: str,
) -> None:
    video = assets.get('video') if isinstance(assets, dict) else None
    if not isinstance(video, dict) or video.get('observed') is not True:
        return
    count = video.get('count')
    if not isinstance(count, int) or count < 0:
        return
    status = 'present' if count > 0 else 'missing'
    item = await db.scalar(
        select(Main34Item).where(
            Main34Item.store_id == store_id,
            Main34Item.item_id == item_id,
        )
    )
    if item is None or item.video_status == status:
        return
    item.video_status = status
    item.updated_at = now


async def sync_material_items(
    db: AsyncSession,
    store: Store,
    manager: Any,
    *,
    query: str = '',
    page: int = 1,
    page_size: int = 10,
    fetch_slots: bool = True,
) -> tuple[list[dict[str, Any]], int]:
    remote = await fetch_material_center_page(
        store, manager, query=query, page=page, page_size=page_size
    )
    now = _now_iso()
    synced: list[dict[str, Any]] = []
    for row in remote.items:
        existing = await db.scalar(
            select(MaterialCenterItem).where(
                MaterialCenterItem.store_id == store.id,
                MaterialCenterItem.item_id == row.item_id,
            )
        )
        refs = list(existing.reference_images or []) if existing else []
        if fetch_slots:
            try:
                fetched_refs = await fetch_item_square_references(
                    store, manager, row.item_id
                )
                if fetched_refs:
                    refs = fetched_refs
            except MaterialReadError:
                pass
        if not refs and row.cover_url:
            refs = [{'slot': 1, 'url': row.cover_url, 'kind': '主图封面'}]

        merged_copy = _merge_copy_draft(
            existing.copy_draft if existing else None, row.qianniu_assets
        )
        if existing is None:
            existing = MaterialCenterItem(
                store_id=store.id,
                item_id=row.item_id,
                title=row.title,
                price=row.price,
                shelf_status=row.shelf_status,
                cover_url=row.cover_url,
                reference_images=refs,
                qianniu_assets=row.qianniu_assets,
                copy_draft=merged_copy,
                status='synced',
                last_synced_at=now,
                created_at=now,
                updated_at=now,
            )
            db.add(existing)
            await db.flush()
            cands: list[MaterialCenterCandidate] = []
        else:
            existing.title = row.title or existing.title
            existing.price = row.price
            existing.shelf_status = row.shelf_status
            existing.cover_url = row.cover_url or existing.cover_url
            existing.reference_images = refs
            existing.qianniu_assets = row.qianniu_assets
            existing.copy_draft = merged_copy
            existing.last_synced_at = now
            existing.updated_at = now
            cands = list(
                await db.scalars(
                    select(MaterialCenterCandidate)
                    .where(
                        MaterialCenterCandidate.center_item_id == existing.id
                    )
                    .order_by(desc(MaterialCenterCandidate.created_at))
                )
            )
        existing.status = _compute_item_status(existing, cands)
        await _apply_observed_video_status(
            db, store.id, row.item_id, row.qianniu_assets, now
        )
        synced.append(serialize_item(existing, cands))

    await db.commit()
    return synced, remote.total


async def _fetch_selected_reference_bytes(
    item: MaterialCenterItem,
    requested_slots: list[int] | None,
) -> tuple[list[str], list[bytes]]:
    refs = list(item.reference_images or [])
    if not refs and item.cover_url:
        refs = [{'slot': 1, 'url': item.cover_url, 'kind': '封面'}]
    if not refs:
        raise HTTPException(
            status_code=400, detail='该商品暂无可用参考图，请先同步或手动上传'
        )

    by_slot = {
        int(r.get('slot', idx)): str(r.get('url') or '').strip()
        for idx, r in enumerate(refs, start=1)
        if r.get('url')
    }
    fetcher = HttpSourceImageFetcher()
    if requested_slots:
        chosen = [s for s in requested_slots if s in by_slot]
        if not chosen:
            raise HTTPException(
                status_code=400, detail='所选参考图槽位无效，请重新勾选'
            )
        urls = [by_slot[s] for s in chosen]
        raw_list = [await fetcher.fetch(u) for u in urls]
        return urls, raw_list

    fetched: list[tuple[int, str, bytes]] = []
    for slot_idx in sorted(by_slot)[:5]:
        url = by_slot[slot_idx]
        try:
            data = await fetcher.fetch(url)
            fetched.append((slot_idx, url, data))
        except Exception:
            continue
    if not fetched:
        raise HTTPException(
            status_code=502, detail='下载参考图失败，请稍后重试'
        )

    ranked = await asyncio.to_thread(
        rank_reference_slots, [(s, b) for s, _u, b in fetched]
    )
    rank_map = {r.slot_index: r for r in ranked}
    annotated: list[dict[str, Any]] = []
    for r in refs:
        slot_num = r.get('slot')
        rk = rank_map.get(slot_num) if isinstance(slot_num, int) else None
        annotated.append(
            {
                **r,
                'recommended': rk.recommended,
                'is_text_heavy': rk.is_text_heavy,
            }
            if rk is not None
            else r
        )
    item.reference_images = annotated

    clean = [r.slot_index for r in ranked if r.recommended][:2]
    picked = clean or [ranked[0].slot_index]
    by_fetched = {s: (u, b) for s, u, b in fetched}
    return [by_fetched[s][0] for s in picked], [
        by_fetched[s][1] for s in picked
    ]


async def _run_review_and_save(
    db: AsyncSession,
    item: MaterialCenterItem,
    cand: MaterialCenterCandidate,
    *,
    review_model: str | None,
    auto_review: bool,
) -> None:
    del db
    if not auto_review:
        return
    overlay_copy = (
        overlay_copy_from_note(cand.generation_note)
        if cand.generation_method == OVERLAY_METHOD
        else None
    )
    candidate_path = await asyncio.to_thread(
        resolve_material_asset_path, cand.image_path
    )
    outcome: MaterialReviewOutcome = await review_material_candidate(
        item_id=item.item_id,
        title=item.title,
        material_type=cand.material_type,
        candidate_path=candidate_path,
        overlay_copy=overlay_copy,
        reference_images=list(cand.reference_images or []),
        target_aspect=cand.target_aspect,
        model=review_model,
    )
    cand.ai_review = {
        'verdict': outcome.verdict.value,
        'reasons': list(outcome.reasons),
        'checks': dict(outcome.checks),
        'model': outcome.model,
    }


def _stage_ref_files_sync(ref_bytes: list[bytes]) -> tuple[Path, list[str]]:
    tmp_dir = Path(tempfile.mkdtemp(prefix='mc_gen_'))
    names: list[str] = []
    for idx, data in enumerate(ref_bytes, start=1):
        name = f'ref_{idx}.jpg'
        (tmp_dir / name).write_bytes(data)
        names.append(name)
    return tmp_dir, names


async def _persist_candidate(
    db: AsyncSession,
    item: MaterialCenterItem,
    store: Store,
    *,
    material_type: MaterialType,
    ext: str,
    width: int,
    height: int,
    raw_bytes: bytes,
    has_alpha: bool,
    target_aspect: str,
    model: str,
    method: str,
    custom_prompt: str | None,
    note: str,
    ref_urls: list[str],
    review_model: str | None,
    auto_review: bool,
    commit: bool = True,
) -> tuple[
    MaterialCenterCandidate, MaterialCenterItem, list[MaterialCenterCandidate]
]:
    fname = material_filename(
        item.item_id, material_type, ext=ext, target_aspect=target_aspect
    )
    candidate_id = str(uuid4())
    saved_path = await asyncio.to_thread(
        _write_asset_sync,
        store,
        item.item_id,
        DOWNLOADS_DIR,
        fname,
        raw_bytes,
        candidate_id=candidate_id,
    )
    now = _now_iso()
    cand = MaterialCenterCandidate(
        candidate_id=candidate_id,
        center_item_id=item.id,
        store_id=store.id,
        item_id=item.item_id,
        material_type=material_type.value,
        image_path=str(saved_path),
        image_format=ext,
        width=width,
        height=height,
        size_bytes=len(raw_bytes),
        has_alpha=has_alpha,
        target_aspect=target_aspect,
        model=model,
        generation_method=method,
        custom_prompt=custom_prompt,
        generation_note=note,
        reference_images=ref_urls,
        created_at=now,
    )
    await _run_review_and_save(
        db, item, cand, review_model=review_model, auto_review=auto_review
    )
    db.add(cand)
    await db.flush()
    item.updated_at = now
    _, all_cands = await load_item_and_candidates(db, store.id, item.item_id)
    item.status = _compute_item_status(item, all_cands)
    if commit:
        await db.commit()
        await db.refresh(cand)
        await db.refresh(item)
    return cand, item, all_cands


def _latest_rejected_feedback(
    candidates: list[MaterialCenterCandidate],
    material_type: MaterialType,
) -> str | None:
    for cand in candidates:
        if cand.material_type != material_type.value:
            continue
        hr = cand.human_review or {}
        ar = cand.ai_review or {}
        human_rejected = hr.get('decision') == 'reject'
        ai_rejected = ar.get('verdict') == 'reject'
        if not human_rejected and not ai_rejected:
            continue
        parts: list[str] = []
        note = str(hr.get('note') or '').strip()
        if note:
            parts.append(note)
        if ai_rejected:
            for reason in ar.get('reasons') or ():
                text = str(reason or '').strip()
                if text and text not in parts:
                    parts.append(text)
        if parts:
            return '; '.join(parts)[:500]
    return None


async def generate_material_candidate(
    db: AsyncSession,
    store: Store,
    item_id: str,
    *,
    material_type: str,
    reference_slots: list[int] | None = None,
    target_aspect: str = '1:1',
    custom_prompt: str | None = None,
    preset_slot_id: str | None = None,
    preset_context: dict[str, str] | None = None,
    text_mode: str = 'none',
    text_blocks: list[dict[str, str]] | None = None,
    ai_model: str | None = None,
    review_model: str | None = None,
    auto_review: bool = True,
    commit: bool = True,
) -> tuple[
    MaterialCenterCandidate, MaterialCenterItem, list[MaterialCenterCandidate]
]:
    mt = parse_material_type(material_type)
    aspect = material_aspect(mt, target_aspect)
    item, existing_cands = await load_item_and_candidates(db, store.id, item_id)
    template = await resolve_generation_preset(
        mt, preset_slot_id, preset_context, text_mode, text_blocks
    )
    draft = item.copy_draft or {}
    overlay = prepare_overlay_plan(
        title=item.title,
        copy_draft=draft,
        custom_prompt=custom_prompt,
        text_mode=text_mode,
        text_blocks=text_blocks,
    )
    revision_feedback = _latest_rejected_feedback(existing_cands, mt)
    ref_urls, ref_bytes = await _fetch_selected_reference_bytes(
        item, reference_slots
    )
    req_model, resolved_model, provider = _resolve_generation_provider(ai_model)
    visual_context = custom_prompt
    if template is not None and preset_slot_id is not None:
        selling_points = '、'.join(
            draft[key]
            for key in ('sell_point_1', 'sell_point_2')
            if draft.get(key)
        )
        profile = await extract_preset_profile(
            item.title, selling_points, ref_bytes, model=review_model
        )
        rendered = render_preset_context(
            template,
            preset_slot_id,
            profile,
            title=item.title,
            selling_points=selling_points,
            overrides=preset_context,
        )
        visual_context = '\n'.join(filter(None, (custom_prompt, rendered)))
    prompt_context = (
        scene_base_prompt(visual_context or '') if overlay else visual_context
    )
    tmp_dir, ref_names = await asyncio.to_thread(
        _stage_ref_files_sync, ref_bytes
    )
    try:
        brief = await write_material_brief(
            [tmp_dir / name for name in ref_names],
            material_type=mt,
            target_aspect=aspect,
            custom_prompt=prompt_context,
            revision_feedback=revision_feedback,
            model=review_model,
        )
        if overlay:
            brief = scene_base_prompt(brief)
        brief += (
            '\nOutput specification (not visible text): '
            + generation_size_hint(aspect)
        )
        raw_generated = await asyncio.wait_for(
            vision.generate_image(
                prompt=brief,
                model=resolved_model,
                reference_images=ref_names,
                task_dir=tmp_dir,
                aspect_ratio=aspect,
                provider=provider,
                magpie_edit_references=len(ref_names) > 1,
            ),
            timeout=MAGPIE_GENERATION_TIMEOUT_S,
        )
    finally:
        await asyncio.to_thread(shutil.rmtree, tmp_dir, True)

    note = brief
    if mt is MaterialType.TRANSPARENT:
        out_bytes, w, h = await asyncio.to_thread(
            cutout_white_bg_to_transparent_png, raw_generated
        )
        ext, has_alpha, method = 'png', True, 'ai_cutout'
    elif mt is MaterialType.WHITE_BG:
        out_bytes, w, h = await asyncio.to_thread(
            purify_white_background, raw_generated, output_format='JPEG'
        )
        ext, has_alpha, method = 'jpg', False, 'ai'
    else:
        tw, th = target_dimensions(aspect)
        ext, has_alpha, method = 'jpg', False, 'ai'
        if overlay:
            out_bytes, w, h = await asyncio.to_thread(
                render_scene_text_overlay, raw_generated, overlay, tw, th
            )
            method = OVERLAY_METHOD
            note = json.dumps(
                {
                    'brief': brief,
                    'preset_slot_id': preset_slot_id,
                    'text_blocks': overlay['text_blocks'],
                },
                ensure_ascii=False,
            )
        else:
            out_bytes, w, h = await asyncio.to_thread(
                normalize_scene_image, raw_generated, tw, th
            )

    return await _persist_candidate(
        db,
        item,
        store,
        material_type=mt,
        ext=ext,
        width=w,
        height=h,
        raw_bytes=out_bytes,
        has_alpha=has_alpha,
        target_aspect=aspect,
        model=req_model,
        method=method,
        custom_prompt=(custom_prompt or '').strip() or None,
        note=note,
        ref_urls=ref_urls,
        review_model=review_model,
        auto_review=auto_review,
        commit=commit,
    )


async def cutout_from_white_bg_candidate(
    db: AsyncSession,
    store: Store,
    item_id: str,
    *,
    source_candidate_id: str | None = None,
    review_model: str | None = None,
    auto_review: bool = True,
    commit: bool = True,
) -> tuple[
    MaterialCenterCandidate, MaterialCenterItem, list[MaterialCenterCandidate]
]:
    item, cands = await load_item_and_candidates(db, store.id, item_id)
    source = (
        next((c for c in cands if c.candidate_id == source_candidate_id), None)
        if source_candidate_id
        else next(
            (
                c
                for c in cands
                if c.material_type == MaterialType.WHITE_BG.value
            ),
            None,
        )
    )
    if source is None:
        raise HTTPException(
            status_code=404, detail='未找到可用白底图，请先生成或上传白底图'
        )
    src_bytes = await asyncio.to_thread(read_material_asset, source.image_path)
    out_bytes, w, h = await asyncio.to_thread(
        cutout_white_bg_to_transparent_png, src_bytes
    )
    return await _persist_candidate(
        db,
        item,
        store,
        material_type=MaterialType.TRANSPARENT,
        ext='png',
        width=w,
        height=h,
        raw_bytes=out_bytes,
        has_alpha=True,
        target_aspect='1:1',
        model=source.model,
        method='cutout',
        custom_prompt=None,
        note='从白底图边缘连通提取真 Alpha 透明通道 PNG',
        ref_urls=list(source.reference_images or []),
        review_model=review_model,
        auto_review=auto_review,
        commit=commit,
    )


async def purify_white_candidate(
    db: AsyncSession,
    store: Store,
    item_id: str,
    *,
    candidate_id: str | None = None,
    review_model: str | None = None,
    auto_review: bool = True,
) -> tuple[
    MaterialCenterCandidate, MaterialCenterItem, list[MaterialCenterCandidate]
]:
    item, cands = await load_item_and_candidates(db, store.id, item_id)
    target = (
        next((c for c in cands if c.candidate_id == candidate_id), None)
        if candidate_id
        else next(
            (
                c
                for c in cands
                if c.material_type == MaterialType.WHITE_BG.value
            ),
            None,
        )
    )
    if target is None:
        raise HTTPException(status_code=404, detail='未找到白底图候选')
    src_bytes = await asyncio.to_thread(read_material_asset, target.image_path)
    out_bytes, w, h = await asyncio.to_thread(
        purify_white_background, src_bytes, output_format='JPEG'
    )
    return await _persist_candidate(
        db,
        item,
        store,
        material_type=MaterialType.WHITE_BG,
        ext='jpg',
        width=w,
        height=h,
        raw_bytes=out_bytes,
        has_alpha=False,
        target_aspect='1:1',
        model=target.model,
        method='purify',
        custom_prompt=None,
        note='白底提纯（外围浅灰背景压平为 RGB 255,255,255）',
        ref_urls=list(target.reference_images or []),
        review_model=review_model,
        auto_review=auto_review,
    )


async def generate_item_copy_draft(
    db: AsyncSession,
    store: Store,
    item_id: str,
    *,
    reference_slots: list[int] | None = None,
    model: str | None = None,
    commit: bool = True,
) -> tuple[MaterialCenterItem, list[MaterialCenterCandidate]]:
    item, cands = await load_item_and_candidates(db, store.id, item_id)
    ref_bytes: list[bytes] = []
    try:
        _urls, ref_bytes = await _fetch_selected_reference_bytes(
            item, reference_slots
        )
    except HTTPException:
        pass
    draft = await generate_copy_draft(
        title=item.title, reference_image_bytes=ref_bytes, model=model
    )
    item.copy_draft = draft.model_dump()
    item.updated_at = _now_iso()
    if commit:
        await db.commit()
        await db.refresh(item)
    return item, cands


async def save_uploaded_material_candidate(
    db: AsyncSession,
    store: Store,
    item_id: str,
    *,
    material_type: str,
    target_aspect: str,
    raw_bytes: bytes,
    review_model: str | None = None,
    auto_review: bool = True,
) -> tuple[
    MaterialCenterCandidate, MaterialCenterItem, list[MaterialCenterCandidate]
]:
    mt = parse_material_type(material_type)
    target_aspect = material_aspect(mt, target_aspect)
    det = await asyncio.to_thread(
        validate_material_image_bytes,
        raw_bytes,
        mt,
        target_aspect=target_aspect,
    )
    if not det.ok or det.width is None or det.height is None:
        raise HTTPException(
            status_code=422,
            detail={
                'code': 'invalid_material_image',
                'reasons': list(det.reasons),
                'message': '上传图片未通过本地规则预检：'
                + '、'.join(det.reasons),
            },
        )
    item, _ = await load_item_and_candidates(db, store.id, item_id)
    ext = (
        'png'
        if mt is MaterialType.TRANSPARENT or det.image_format == 'PNG'
        else 'jpg'
    )
    return await _persist_candidate(
        db,
        item,
        store,
        material_type=mt,
        ext=ext,
        width=det.width,
        height=det.height,
        raw_bytes=raw_bytes,
        has_alpha=det.has_alpha,
        target_aspect=target_aspect,
        model='',
        method='upload',
        custom_prompt=None,
        note='用户本地上传',
        ref_urls=[],
        review_model=review_model,
        auto_review=auto_review,
    )
