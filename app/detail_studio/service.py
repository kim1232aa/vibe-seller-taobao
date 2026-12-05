"""Project lifecycle, reference intake, planning, and store lookup."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
import json
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.detail_studio import planner, storage
from app.detail_studio.schemas import (
    BatchUpdateDetailSlotSizesRequest,
    CreateDetailProjectRequest,
    DetailProductProfileOut,
    DetailProjectOut,
    DetailSlotOut,
    PlanDetailSlotsRequest,
    RefineDetailSlotRequest,
    StoreItemSummaryOut,
    UpdateDetailProjectRequest,
    UpdateDetailSlotRequest,
)
from app.detail_studio.spec import (
    DETAIL_SLOT_IDS,
    DETAIL_STAGE_BY_ID,
    DETAIL_STUDIO_DEFAULT_ASPECT,
    DETAIL_STUDIO_DEFAULT_RESOLUTION,
    DetailStudioError,
    canonical_resolution_token,
    clamp_slot_size_for_model,
    detail_model_capabilities,
    validate_aspect_ratio,
    validate_model_slot_size,
    validate_target_width,
)
from app.main_3_4.model_registry import default_generation
from app.main_3_4.source_fetcher import (
    HttpSourceImageFetcher,
    SourceFetchError,
    UnsafeSourceUrlError,
)
from app.models.main_3_4 import Main34Item
from app.models.material_center import MaterialCenterItem
from app.models.store import Store

ExtractFn = Callable[..., Awaitable[tuple[dict[str, Any], DetailProductProfileOut]]]


def require_slot(project: DetailProjectOut, slot_id: str) -> DetailSlotOut:
    if slot_id not in DETAIL_STAGE_BY_ID:
        raise DetailStudioError(
            'INVALID_SLOT_ID',
            f'详情页仅支持固定 7 个卡位（{", ".join(DETAIL_SLOT_IDS)}）',
            status_code=400,
        )
    slot = next((s for s in project.slots if s.slot_id == slot_id), None)
    if slot is None:
        raise DetailStudioError(
            'SLOT_NOT_FOUND', f'未找到卡位：{slot_id}', status_code=404
        )
    return slot


def replace_slot(
    slots: Sequence[DetailSlotOut], updated_slot: DetailSlotOut
) -> list[DetailSlotOut]:
    return [
        updated_slot if s.slot_id == updated_slot.slot_id else s for s in slots
    ]


async def load_project_reference_bytes(
    project: DetailProjectOut,
) -> list[bytes]:
    if not project.references:
        raise DetailStudioError(
            'MISSING_REFERENCE',
            '请先上传或导入至少 1 张商品参考图',
            status_code=400,
        )
    out: list[bytes] = []
    for ref in project.references:
        if not ref.rel_path:
            continue
        raw = await asyncio.to_thread(
            storage.read_project_rel_bytes_sync, project.id, ref.rel_path
        )
        out.append(raw)
    if not out:
        raise DetailStudioError(
            'MISSING_REFERENCE', '未找到可用的本地参考图文件', status_code=400
        )
    return out


async def create_project(
    req: CreateDetailProjectRequest, db: AsyncSession | None = None
) -> DetailProjectOut:
    target_w = validate_target_width(req.target_width_px)
    explicit_model = req.ai_model.strip()
    eff_model = explicit_model or default_generation() or None
    explicit_res = (
        canonical_resolution_token(req.default_resolution)
        if req.default_resolution is not None
        else ''
    )
    aspect_set = 'default_aspect_ratio' in req.model_fields_set
    res_set = (
        'default_resolution' in req.model_fields_set
        and bool(explicit_res)
    )
    if explicit_model:
        if aspect_set or res_set:
            default_res, aspect, _ = validate_model_slot_size(
                explicit_model,
                explicit_res if res_set else None,
                req.default_aspect_ratio if aspect_set else None,
            )
        else:
            default_res, aspect = clamp_slot_size_for_model(
                explicit_model, None, None
            )
    else:
        caps = detail_model_capabilities(eff_model)
        if res_set:
            default_res = explicit_res
        else:
            default_res = (
                caps['default_resolution'] or DETAIL_STUDIO_DEFAULT_RESOLUTION
            )
        if aspect_set:
            aspect = validate_aspect_ratio(req.default_aspect_ratio)
        else:
            aspect = (
                caps['default_aspect'] or DETAIL_STUDIO_DEFAULT_ASPECT
            )
            if not caps['resolutions']:
                aspect = DETAIL_STUDIO_DEFAULT_ASPECT
    if not default_res:
        default_res = DETAIL_STUDIO_DEFAULT_RESOLUTION
    store_name: str | None = None
    if db is not None and req.store_id and req.store_id != 'default':
        store = await db.get(Store, req.store_id)
        if store is not None:
            store_name = store.name
    return await asyncio.to_thread(
        storage.create_project_sync,
        store_id=req.store_id,
        store_name=store_name,
        item_id=req.item_id,
        title=req.title,
        product_name=req.product_name,
        selling_points=req.selling_points,
        preset_style=req.preset_style,
        user_hints=req.user_hints,
        target_width_px=target_w,
        default_aspect_ratio=aspect,
        default_resolution=default_res,
        ai_model=req.ai_model,
        review_model=req.review_model,
        auto_review=req.auto_review,
    )


async def list_projects(store_id: str | None = None) -> list[DetailProjectOut]:
    return await asyncio.to_thread(
        storage.list_projects_sync, store_id=store_id or None
    )


async def get_project(project_id: str) -> DetailProjectOut:
    return await asyncio.to_thread(storage.get_project_sync, project_id)


async def update_project(
    project_id: str, req: UpdateDetailProjectRequest
) -> DetailProjectOut:
    target_w = (
        validate_target_width(req.target_width_px)
        if req.target_width_px is not None
        else None
    )
    aspect = (
        validate_aspect_ratio(req.default_aspect_ratio)
        if req.default_aspect_ratio is not None
        else None
    )
    resolution = (
        canonical_resolution_token(req.default_resolution)
        if req.default_resolution is not None
        else None
    )

    def _mutate(proj: DetailProjectOut) -> DetailProjectOut:
        updates: dict[str, Any] = {}
        if req.item_id is not None:
            updates['item_id'] = req.item_id.strip()
        if req.title is not None:
            updates['title'] = req.title.strip()
        if req.product_name is not None:
            updates['product_name'] = req.product_name.strip()
        if req.selling_points is not None:
            updates['selling_points'] = [
                s.strip() for s in req.selling_points if s.strip()
            ]
        if req.preset_style is not None:
            updates['preset_style'] = req.preset_style.strip()
        if req.user_hints is not None:
            updates['user_hints'] = req.user_hints.strip()
        if target_w is not None:
            updates['target_width_px'] = target_w
        if req.ai_model is not None:
            updates['ai_model'] = req.ai_model.strip()

        next_model = (
            updates.get('ai_model', proj.ai_model).strip()
            or default_generation()
            or None
        )
        if aspect is not None or resolution is not None:
            cand_res = (
                resolution if resolution is not None else proj.default_resolution
            )
            cand_aspect = (
                aspect if aspect is not None else proj.default_aspect_ratio
            )
            if resolution is not None and aspect is None:
                norm_res, _, _ = validate_model_slot_size(
                    next_model, cand_res or None, None
                )
                _, norm_aspect = clamp_slot_size_for_model(
                    next_model, norm_res, cand_aspect
                )
            else:
                norm_res, norm_aspect, _ = validate_model_slot_size(
                    next_model, cand_res or None, cand_aspect
                )
            updates['default_resolution'] = norm_res
            updates['default_aspect_ratio'] = norm_aspect
        elif req.ai_model is not None:
            clamped_res, clamped_aspect = clamp_slot_size_for_model(
                next_model,
                proj.default_resolution or None,
                proj.default_aspect_ratio,
            )
            updates['default_resolution'] = clamped_res
            updates['default_aspect_ratio'] = clamped_aspect

        if req.ai_model is not None:
            slots = []
            now = storage.now_iso()
            for slot in proj.slots:
                slot_res, slot_aspect = clamp_slot_size_for_model(
                    next_model,
                    slot.resolution or proj.default_resolution or None,
                    slot.aspect_ratio,
                )
                if (slot_res, slot_aspect) != (slot.resolution, slot.aspect_ratio):
                    slot = slot.model_copy(update={
                        'resolution': slot_res,
                        'aspect_ratio': slot_aspect,
                        'updated_at': now,
                    })
                slots.append(slot)
            updates['slots'] = slots

        if req.review_model is not None:
            updates['review_model'] = req.review_model.strip()
        if req.auto_review is not None:
            updates['auto_review'] = req.auto_review
        return proj.model_copy(update=updates)

    return await asyncio.to_thread(
        storage.update_project_sync, project_id, _mutate
    )


async def upload_references(
    project_id: str, files: Sequence[tuple[str, bytes]]
) -> DetailProjectOut:
    if not files:
        raise DetailStudioError('EMPTY_UPLOAD', '请至少选择 1 张商品参考图')
    project = await get_project(project_id)
    for fname, raw in files:
        project, _ = await asyncio.to_thread(
            storage.save_reference_sync,
            project.id,
            filename=fname,
            raw_bytes=raw,
        )
    return project


async def import_references_from_urls(
    project_id: str, urls: Sequence[str], *, fetcher: Any = None
) -> DetailProjectOut:
    project = await get_project(project_id)
    active_fetcher = fetcher or HttpSourceImageFetcher()
    imported = 0
    last_err: str | None = None
    for idx, raw_url in enumerate(urls, start=1):
        clean_url = (raw_url or '').strip()
        if not clean_url:
            continue
        try:
            raw_bytes = await active_fetcher.fetch(clean_url)
            name = (
                Path(urlsplit(clean_url).path).name or f'imported_{idx}.jpg'
            )
            project, _ = await asyncio.to_thread(
                storage.save_reference_sync,
                project.id,
                filename=name,
                raw_bytes=raw_bytes,
                source_url=clean_url,
            )
            imported += 1
        except (UnsafeSourceUrlError, SourceFetchError, DetailStudioError) as exc:
            last_err = str(exc)
            continue
    if imported == 0:
        raise DetailStudioError(
            'REFERENCE_IMPORT_FAILED',
            f'未能成功导入任何参考图{f"（{last_err}）" if last_err else ""}',
            status_code=400,
        )
    return project


async def remove_reference(project_id: str, ref_id: str) -> DetailProjectOut:
    return await asyncio.to_thread(
        storage.remove_reference_sync, project_id, ref_id
    )


async def plan_seven_slots(
    project_id: str,
    req: PlanDetailSlotsRequest,
    *,
    extract_fn: ExtractFn | None = None,
) -> DetailProjectOut:
    project = await get_project(project_id)
    prod_name = (
        req.product_name
        if req.product_name is not None
        else project.product_name
    ).strip()
    selling_points = (
        [s.strip() for s in req.selling_points if s.strip()]
        if req.selling_points is not None
        else list(project.selling_points)
    )
    style = (
        req.preset_style
        if req.preset_style is not None
        else project.preset_style
    ).strip()
    hints = (
        req.user_hints if req.user_hints is not None else project.user_hints
    ).strip()
    profile = project.profile

    if req.use_ai_extract:
        ref_bytes = await load_project_reference_bytes(project)
        extractor = extract_fn or planner.extract_detail_product_info
        extracted, new_profile = await extractor(
            title=prod_name or project.title,
            selling_points=selling_points,
            reference_bytes=ref_bytes,
            review_model=req.review_model or project.review_model or None,
        )
        if not prod_name:
            prod_name = str(extracted.get('product_name') or '').strip()
        if not selling_points and extracted.get('selling_points'):
            selling_points = list(extracted['selling_points'])
        profile = new_profile

    if req.pain_point_test is not None:
        profile = profile.model_copy(
            update={'pain_point_test': req.pain_point_test.strip()}
        )
    if req.layer_structure is not None:
        profile = profile.model_copy(
            update={'layer_structure': req.layer_structure.strip()}
        )
    if req.scale_props is not None:
        profile = profile.model_copy(
            update={
                'scale_props': [
                    p.strip() for p in req.scale_props if p.strip()
                ]
            }
        )
    if req.primary_scene is not None:
        profile = profile.model_copy(
            update={'primary_scene': req.primary_scene.strip()}
        )
    if req.sub_scenes is not None:
        profile = profile.model_copy(
            update={
                'sub_scenes': [s.strip() for s in req.sub_scenes if s.strip()]
            }
        )

    slots = await asyncio.to_thread(
        planner.build_adaptive_detail_slots,
        product_name=prod_name or project.title,
        selling_points=selling_points,
        preset_style=style,
        user_hints=hints,
        pain_point_test=profile.pain_point_test,
        layer_structure=profile.layer_structure,
        scale_props=profile.scale_props,
        primary_scene=profile.primary_scene,
        sub_scenes=profile.sub_scenes,
        default_aspect=project.default_aspect_ratio,
        default_resolution=project.default_resolution,
        existing_slots=project.slots,
        preserve_edited_prompts=req.preserve_edited_prompts,
    )

    def _save(cur: DetailProjectOut) -> DetailProjectOut:
        return cur.model_copy(
            update={
                'product_name': prod_name or cur.product_name,
                'selling_points': selling_points,
                'preset_style': style,
                'user_hints': hints,
                'profile': profile,
                'slots': slots,
            }
        )

    return await asyncio.to_thread(
        storage.update_project_sync, project.id, _save
    )


async def update_slot(
    project_id: str, slot_id: str, req: UpdateDetailSlotRequest
) -> DetailProjectOut:
    aspect = (
        validate_aspect_ratio(req.aspect_ratio)
        if req.aspect_ratio is not None
        else None
    )
    resolution = (
        canonical_resolution_token(req.resolution)
        if req.resolution is not None
        else None
    )

    def _mutate(proj: DetailProjectOut) -> DetailProjectOut:
        slot = require_slot(proj, slot_id)
        eff_model = proj.ai_model.strip() or default_generation() or None
        updates: dict[str, Any] = {'updated_at': storage.now_iso()}
        if req.prompt is not None:
            updates['prompt'] = req.prompt.strip()
        if resolution is not None and aspect is not None:
            norm_res, norm_aspect, _ = validate_model_slot_size(
                eff_model, resolution or None, aspect
            )
            updates['resolution'] = norm_res
            updates['aspect_ratio'] = norm_aspect
        elif resolution is not None:
            norm_res, _, _ = validate_model_slot_size(
                eff_model, resolution or None, None
            )
            _, norm_aspect = clamp_slot_size_for_model(
                eff_model, norm_res, slot.aspect_ratio
            )
            updates['resolution'] = norm_res
            updates['aspect_ratio'] = norm_aspect
        elif aspect is not None:
            cur_res = slot.resolution or proj.default_resolution or None
            norm_res, norm_aspect, _ = validate_model_slot_size(
                eff_model, cur_res, aspect
            )
            updates['aspect_ratio'] = norm_aspect
            if not slot.resolution:
                updates['resolution'] = norm_res
        if req.ref_image_index is not None:
            max_idx = max(0, len(proj.references) - 1)
            updates['ref_image_index'] = min(req.ref_image_index, max_idx)
        next_slot = slot.model_copy(update=updates)
        return proj.model_copy(
            update={'slots': replace_slot(proj.slots, next_slot)}
        )

    return await asyncio.to_thread(
        storage.update_project_sync, project_id, _mutate
    )


async def batch_update_slot_sizes(
    project_id: str, req: BatchUpdateDetailSlotSizesRequest
) -> DetailProjectOut:
    aspect = validate_aspect_ratio(req.aspect_ratio)
    resolution = (
        canonical_resolution_token(req.resolution)
        if req.resolution is not None
        else None
    )
    target_ids: set[str] | None = None
    if req.slot_ids is not None:
        cleaned_ids = {sid for sid in req.slot_ids if sid in DETAIL_STAGE_BY_ID}
        if not cleaned_ids:
            raise DetailStudioError(
                'INVALID_SLOT_ID', '未指定有效的详情图卡位', status_code=400
            )
        target_ids = cleaned_ids

    def _mutate(proj: DetailProjectOut) -> DetailProjectOut:
        eff_model = proj.ai_model.strip() or default_generation() or None
        norm_res, norm_aspect, _ = validate_model_slot_size(
            eff_model,
            resolution or proj.default_resolution or None,
            aspect,
        )
        now = storage.now_iso()
        next_slots = [
            slot.model_copy(
                update={
                    'aspect_ratio': norm_aspect,
                    'resolution': norm_res,
                    'updated_at': now,
                }
            )
            if target_ids is None or slot.slot_id in target_ids
            else slot
            for slot in proj.slots
        ]
        return proj.model_copy(update={'slots': next_slots})

    return await asyncio.to_thread(
        storage.update_project_sync, project_id, _mutate
    )


async def refine_slot(
    project_id: str,
    slot_id: str,
    req: RefineDetailSlotRequest,
    *,
    refine_fn: Callable[..., Awaitable[str]] | None = None,
) -> DetailProjectOut:
    project = await get_project(project_id)
    slot = require_slot(project, slot_id)
    ref_bytes = await load_project_reference_bytes(project)
    idx = (
        slot.ref_image_index
        if 0 <= slot.ref_image_index < len(ref_bytes)
        else 0
    )
    fn = refine_fn or planner.refine_slot_prompt_with_ai
    refined = await fn(
        slot=slot,
        product_name=project.product_name or project.title,
        feedback=req.feedback,
        reference_bytes=[ref_bytes[idx], *ref_bytes[:2]],
        review_model=req.review_model or project.review_model or None,
    )

    def _save(cur: DetailProjectOut) -> DetailProjectOut:
        target = require_slot(cur, slot_id)
        next_slot = target.model_copy(
            update={'prompt': refined, 'updated_at': storage.now_iso()}
        )
        return cur.model_copy(
            update={'slots': replace_slot(cur.slots, next_slot)}
        )

    return await asyncio.to_thread(
        storage.update_project_sync, project.id, _save
    )


def _extract_urls_from_main34(raw_sources: str) -> list[str]:
    try:
        parsed = json.loads(raw_sources or '[]')
    except (ValueError, TypeError):
        return []
    if not isinstance(parsed, list):
        return []
    urls: list[str] = []
    for entry in parsed:
        if isinstance(entry, str) and entry.strip():
            urls.append(entry.strip())
        elif isinstance(entry, dict):
            u = str(entry.get('url') or entry.get('src') or '').strip()
            if u:
                urls.append(u)
    return urls


async def list_store_items_readonly(
    db: AsyncSession, store_id: str
) -> list[StoreItemSummaryOut]:
    """Read-only lookup of synced store items (Material Center & Main 3:4)."""
    clean_store = (store_id or '').strip()
    if not clean_store or clean_store == 'default':
        return []
    out: list[StoreItemSummaryOut] = []
    seen_ids: set[str] = set()

    mc_rows = list(
        await db.scalars(
            select(MaterialCenterItem)
            .where(MaterialCenterItem.store_id == clean_store)
            .order_by(desc(MaterialCenterItem.updated_at))
            .limit(30)
        )
    )
    for row in mc_rows:
        urls = [
            str(r.get('url') or '').strip()
            for r in (row.reference_images or [])
            if isinstance(r, dict) and str(r.get('url') or '').strip()
        ]
        if not urls and row.cover_url:
            urls = [row.cover_url]
        draft = row.copy_draft or {}
        pts = [
            str(draft.get(k) or '').strip()
            for k in ('sell_point_1', 'sell_point_2', 'recommend_reason')
            if str(draft.get(k) or '').strip()
        ]
        out.append(
            StoreItemSummaryOut(
                source='material_center',
                item_id=row.item_id,
                title=row.title,
                cover_url=row.cover_url,
                reference_urls=urls,
                selling_points=pts,
            )
        )
        seen_ids.add(row.item_id)

    m34_rows = list(
        await db.scalars(
            select(Main34Item)
            .where(Main34Item.store_id == clean_store)
            .order_by(desc(Main34Item.updated_at))
            .limit(30)
        )
    )
    for row in m34_rows:
        if row.item_id in seen_ids:
            continue
        urls = _extract_urls_from_main34(row.source_images)
        out.append(
            StoreItemSummaryOut(
                source='main_3_4',
                item_id=row.item_id,
                title=row.title,
                cover_url=urls[0] if urls else None,
                reference_urls=urls,
                selling_points=[],
            )
        )
    return out
