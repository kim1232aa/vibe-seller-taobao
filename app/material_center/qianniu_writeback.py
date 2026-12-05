"""Qianniu Material Center writeback orchestration and readback verification."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.material_center.image_ops import validate_material_image_bytes
from app.material_center.qianniu_sync import QianniuMaterialCenterRow
from app.material_center.qianniu_writeback_transport import (
    BrowserYinheWritebackTransport as BrowserYinheWritebackTransport,
    MaterialWritebackError as MaterialWritebackError,
    YinheWritebackTransport as YinheWritebackTransport,
    _extract_uploaded_url_from_body as _extract_uploaded_url_from_body,
    _inspect_raw_response as _inspect_raw_response,
)
from app.material_center.service_helpers import (
    _candidate_is_approved,
    _candidate_pending_writeback,
    _compute_item_status,
    _merge_copy_draft,
    load_item_and_candidates,
    material_urls_match,
    resolve_material_asset_path,
    serialize_item,
)
from app.material_center.spec import (
    COPY_FIELD_LABELS,
    COPY_FIELD_LIMITS,
    MATERIAL_MAX_BYTES,
    MaterialType,
    clamp_copy_fields,
)
from app.models.material_center import (
    MaterialCenterCandidate,
    MaterialCenterItem,
)
from app.models.store import Store

_TYPE_LABELS = {
    MaterialType.WHITE_BG.value: '白底图',
    MaterialType.TRANSPARENT.value: '透明图',
    MaterialType.SCENE.value: '场景图',
}


def _select_target_candidates(
    item: MaterialCenterItem,
    cands: list[MaterialCenterCandidate],
    *,
    material_types: Sequence[str] | None,
    candidate_ids: Mapping[str, str] | None,
) -> dict[str, MaterialCenterCandidate]:
    explicit_types = set(material_types) if material_types is not None else None
    chosen: dict[str, MaterialCenterCandidate] = {}

    for mt in (
        MaterialType.WHITE_BG.value,
        MaterialType.TRANSPARENT.value,
        MaterialType.SCENE.value,
    ):
        if explicit_types is not None and mt not in explicit_types:
            continue
        if candidate_ids and mt in candidate_ids:
            target_id = candidate_ids[mt]
            cand = next(
                (
                    c
                    for c in cands
                    if c.candidate_id == target_id and c.material_type == mt
                ),
                None,
            )
            if cand is None:
                raise HTTPException(
                    status_code=404,
                    detail=f'指定的{_TYPE_LABELS[mt]}候选图不存在',
                )
            if not _candidate_is_approved(cand):
                raise HTTPException(
                    status_code=409,
                    detail=f'{_TYPE_LABELS[mt]}尚未人工「确认可用」，请先看图确认后再写回千牛',
                )
            chosen[mt] = cand
            continue

        of_type = [c for c in cands if c.material_type == mt]
        if explicit_types is not None:
            cand = next((c for c in of_type if _candidate_is_approved(c)), None)
            if cand is None:
                raise HTTPException(
                    status_code=409,
                    detail=f'{_TYPE_LABELS[mt]}尚未人工「确认可用」，请先看图确认后再写回千牛',
                )
            chosen[mt] = cand
        else:
            cand = next(
                (c for c in of_type if _candidate_pending_writeback(item, c)),
                None,
            )
            if cand is not None:
                chosen[mt] = cand

    return chosen


def _validate_candidate_files_sync(
    targets: Mapping[str, MaterialCenterCandidate],
) -> dict[str, Path]:
    resolved: dict[str, Path] = {}
    for mt, cand in targets.items():
        path = resolve_material_asset_path(cand.image_path)
        if not path.is_file():
            raise MaterialWritebackError(
                'validation_error',
                f'{_TYPE_LABELS[mt]}本地图片文件丢失，请重新生成后再补。',
            )
        raw_bytes = path.read_bytes()
        if not raw_bytes or len(raw_bytes) > MATERIAL_MAX_BYTES:
            raise MaterialWritebackError(
                'validation_error',
                f'{_TYPE_LABELS[mt]}超过千牛 3MB 大小限制，请重新生成或压缩。',
            )
        try:
            checked = validate_material_image_bytes(
                raw_bytes,
                MaterialType(mt),
                target_aspect=cand.target_aspect or '1:1',
            )
        except Exception as exc:
            raise MaterialWritebackError(
                'validation_error',
                f'{_TYPE_LABELS[mt]}未通过本地规格校验：{exc}',
            ) from exc
        if not checked.ok:
            reasons = '、'.join(checked.reasons)
            raise MaterialWritebackError(
                'validation_error',
                f'{_TYPE_LABELS[mt]}未通过本地规格校验：{reasons}',
            )
        resolved[mt] = path
    return resolved


def _plan_copy_updates(
    item: MaterialCenterItem,
    remote_row: QianniuMaterialCenterRow,
    *,
    include_copy: bool,
) -> dict[str, str]:
    if not include_copy:
        return {}
    draft = item.copy_draft or {}
    remote_copy = (remote_row.qianniu_assets or {}).get('copy_fields') or {}
    updates: dict[str, str] = {}
    for key, limit in COPY_FIELD_LIMITS.items():
        raw_val = str(draft.get(key) or '').strip()
        if not raw_val:
            continue
        if len(raw_val) > limit:
            label = COPY_FIELD_LABELS.get(key, key)
            raise MaterialWritebackError(
                'validation_error',
                f'「{label}」当前 {len(raw_val)} 字，超过千牛上限 {limit} 字，请先缩短再回写。',
            )
        clamped = clamp_copy_fields({**draft, key: raw_val})[key]
        if clamped and clamped != str(remote_copy.get(key) or '').strip():
            updates[key] = clamped
    return updates


async def writeback_material_item(
    db: AsyncSession,
    store: Store,
    manager: Any,
    item_id: str,
    *,
    material_types: Sequence[str] | None = None,
    include_copy: bool = True,
    candidate_ids: Mapping[str, str] | None = None,
    transport: YinheWritebackTransport | None = None,
) -> dict[str, Any]:
    """Upload approved materials and copy updates to Qianniu and verify readback."""
    item, all_cands = await load_item_and_candidates(db, store.id, item_id)
    targets = _select_target_candidates(
        item,
        all_cands,
        material_types=material_types,
        candidate_ids=candidate_ids,
    )
    paths = await asyncio.to_thread(_validate_candidate_files_sync, targets)

    if transport is not None:
        return await _execute_with_transport(
            db, item, all_cands, targets, paths, include_copy, transport
        )

    async with BrowserYinheWritebackTransport(store, manager) as live:
        return await _execute_with_transport(
            db, item, all_cands, targets, paths, include_copy, live
        )


async def _execute_with_transport(
    db: AsyncSession,
    item: MaterialCenterItem,
    all_cands: list[MaterialCenterCandidate],
    targets: Mapping[str, MaterialCenterCandidate],
    paths: Mapping[str, Path],
    include_copy: bool,
    transport: YinheWritebackTransport,
) -> dict[str, Any]:
    fetched = await transport.fetch_item_and_meta(item.item_id)
    if fetched is None:
        raise MaterialWritebackError(
            'validation_error',
            f'千牛素材中心未查到商品 {item.item_id}，请确认商品未删除后重试。',
        )
    remote_row, form_meta = fetched
    copy_updates = _plan_copy_updates(
        item, remote_row, include_copy=include_copy
    )

    if not targets and not copy_updates:
        raise HTTPException(
            status_code=409,
            detail='当前没有待补到千牛的已确认图片或新文案（请先在看图里点「确认可用」或修改文案）。',
        )

    missing_meta = [
        _TYPE_LABELS.get(k, COPY_FIELD_LABELS.get(k, k))
        for k in [*targets.keys(), *copy_updates.keys()]
        if k not in form_meta or form_meta[k].get('template_id') is None
    ]
    if missing_meta:
        raise MaterialWritebackError(
            'validation_error',
            f'千牛该商品当前类目未开放字段：{"、".join(missing_meta)}。',
        )

    uploaded_urls: dict[str, str] = {}
    saved_images: list[str] = []
    saved_copy: list[str] = []

    try:
        for mt in targets:
            meta = form_meta[mt]
            cdn_url = await transport.upload_image(
                paths[mt],
                upload_action=meta.get('upload_action'),
            )
            await transport.save_field(meta, cdn_url)
            uploaded_urls[mt] = cdn_url
            saved_images.append(mt)

        for key, val in copy_updates.items():
            await transport.save_field(form_meta[key], val)
            saved_copy.append(key)
    except MaterialWritebackError as exc:
        item.last_error = exc.message
        item.updated_at = datetime.now(UTC).isoformat()
        await db.commit()
        raise

    observed_row: QianniuMaterialCenterRow | None = None
    for attempt in range(2):
        await asyncio.sleep(1.0 if attempt == 0 else 1.5)
        readback = await transport.fetch_item_and_meta(item.item_id)
        if readback is None:
            continue
        observed_row = readback[0]
        if _all_matched(observed_row, uploaded_urls, copy_updates):
            break

    now = datetime.now(UTC).isoformat()
    if observed_row is None:
        item.last_error = (
            '已提交千牛，但回读验证暂时拉取不到最新结果，请稍后刷新同步核对。'
        )
        item.updated_at = now
        await db.commit()
        await db.refresh(item)
        return {
            'ok': False,
            'readback_verified': False,
            'written_images': saved_images,
            'written_copy_fields': saved_copy,
            'platform_auditing': [],
            'message': item.last_error,
            'item': serialize_item(item, all_cands),
        }

    mismatches: list[str] = []
    platform_auditing: list[str] = []
    obs_assets = observed_row.qianniu_assets or {}

    for mt, exp_url in uploaded_urls.items():
        slot = obs_assets.get(mt) or {}
        obs_url = slot.get('url')
        if not material_urls_match(exp_url, obs_url):
            mismatches.append(_TYPE_LABELS[mt])
        else:
            cand = targets[mt]
            cand.human_review = {
                **(cand.human_review or {}),
                'decision': 'approve',
                'written_url': obs_url or exp_url,
                'written_at': now,
            }
            if '审核' in str(slot.get('status') or ''):
                platform_auditing.append(mt)

    obs_copy = obs_assets.get('copy_fields') or {}
    for key, exp_val in copy_updates.items():
        if str(obs_copy.get(key) or '').strip() != exp_val:
            mismatches.append(COPY_FIELD_LABELS.get(key, key))

    item.title = observed_row.title or item.title
    item.price = observed_row.price
    item.shelf_status = observed_row.shelf_status
    item.cover_url = observed_row.cover_url or item.cover_url
    item.qianniu_assets = obs_assets
    item.copy_draft = _merge_copy_draft(item.copy_draft, obs_assets)
    item.last_synced_at = now
    item.updated_at = now

    if mismatches:
        item.last_error = f'部分内容回读不一致（未确认落库）：{"、".join(mismatches)}，请到千牛核对。'
        item.status = _compute_item_status(item, all_cands)
        await db.commit()
        await db.refresh(item)
        return {
            'ok': False,
            'readback_verified': False,
            'written_images': [
                mt for mt in saved_images if _TYPE_LABELS[mt] not in mismatches
            ],
            'written_copy_fields': [
                k
                for k in saved_copy
                if COPY_FIELD_LABELS.get(k, k) not in mismatches
            ],
            'platform_auditing': platform_auditing,
            'message': item.last_error,
            'item': serialize_item(item, all_cands),
        }

    item.last_error = None
    item.status = _compute_item_status(item, all_cands)
    await db.commit()
    await db.refresh(item)

    parts: list[str] = []
    if saved_images:
        parts.append('、'.join(_TYPE_LABELS[m] for m in saved_images))
    if saved_copy:
        parts.append(f'{len(saved_copy)}项卖点文案')
    audit_hint = (
        f'（{"、".join(_TYPE_LABELS[m] for m in platform_auditing)}平台审核中）'
        if platform_auditing
        else ''
    )
    msg = f'已把 {" + ".join(parts)} 补到千牛并回读核验生效{audit_hint}'
    return {
        'ok': True,
        'readback_verified': True,
        'written_images': saved_images,
        'written_copy_fields': saved_copy,
        'platform_auditing': platform_auditing,
        'message': msg,
        'item': serialize_item(item, all_cands),
    }


def _all_matched(
    row: QianniuMaterialCenterRow,
    uploaded_urls: Mapping[str, str],
    copy_updates: Mapping[str, str],
) -> bool:
    assets = row.qianniu_assets or {}
    for mt, exp_url in uploaded_urls.items():
        if not material_urls_match(exp_url, (assets.get(mt) or {}).get('url')):
            return False
    obs_copy = assets.get('copy_fields') or {}
    for k, exp_val in copy_updates.items():
        if str(obs_copy.get(k) or '').strip() != exp_val:
            return False
    return True
