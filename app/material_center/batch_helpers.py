"""Shared helpers and slot execution for Material Center batch jobs."""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from contextlib import contextmanager
from typing import Any

from fastapi import HTTPException
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.material_center import service
from app.material_center.schemas import (
    MaterialBatchJobOut,
    MaterialBatchSlotOut,
    MaterialBatchSlotType,
)
from app.material_center.service_helpers import (
    has_qianniu_asset,
    resolve_material_asset_path,
)
from app.material_center.spec import (
    MaterialType,
    material_aspect,
    parse_material_type,
)
from app.models.material_center import (
    MaterialCenterBatchJob,
    MaterialCenterCandidate,
    MaterialCenterItem,
)
from app.models.store import Store

SLOT_ORDER: tuple[MaterialBatchSlotType, ...] = (
    'white_bg',
    'transparent',
    'scene',
    'copy',
)
ACTIVE_JOB_STATUSES = ('queued', 'running', 'stopping')
ACTIVE_SLOT_STATUSES = ('queued', 'running')
_active_items: set[tuple[str, str]] = set()


@contextmanager
def claim_material_item(
    store_id: str, item_id: str
) -> Generator[None, None, None]:
    """Ensure only one AI/batch worker edits a store item at a time."""
    key = (store_id, str(item_id).strip())
    if key in _active_items:
        raise HTTPException(
            status_code=409,
            detail='该商品正在处理素材中，请等待完成或先停止批量任务',
        )
    _active_items.add(key)
    try:
        yield
    finally:
        _active_items.discard(key)


def canonical_slot_types(
    requested: list[MaterialBatchSlotType],
) -> list[MaterialBatchSlotType]:
    picked = set(requested)
    return [slot for slot in SLOT_ORDER if slot in picked]


def is_nonempty_asset_sync(image_path: str) -> bool:
    path = resolve_material_asset_path(image_path)
    return path.is_file() and path.stat().st_size > 0


def candidate_is_rejected(cand: MaterialCenterCandidate) -> bool:
    hr = cand.human_review or {}
    ar = cand.ai_review or {}
    return hr.get('decision') == 'reject' or ar.get('verdict') == 'reject'


async def find_valid_white_candidate(
    cands: list[MaterialCenterCandidate],
) -> MaterialCenterCandidate | None:
    for cand in cands:
        if cand.material_type != MaterialType.WHITE_BG.value:
            continue
        if candidate_is_rejected(cand):
            continue
        if await asyncio.to_thread(is_nonempty_asset_sync, cand.image_path):
            return cand
    return None


async def check_slot_valid_artifact(
    item: MaterialCenterItem,
    cands: list[MaterialCenterCandidate],
    slot_type: str,
    *,
    recorded_candidate_id: str | None = None,
    recorded_reason: str | None = None,
) -> tuple[bool, str | None, str | None]:
    if slot_type == 'copy':
        draft = item.copy_draft or {}
        has_copy = any(str(val or '').strip() for val in draft.values())
        return (has_copy, None, 'existing_valid_copy' if has_copy else None)

    mt = parse_material_type(slot_type)
    if recorded_candidate_id:
        match = next(
            (c for c in cands if c.candidate_id == recorded_candidate_id),
            None,
        )
        if match is None or candidate_is_rejected(match):
            return False, None, None
        exists = await asyncio.to_thread(
            is_nonempty_asset_sync, match.image_path
        )
        if exists:
            return True, match.candidate_id, 'existing_valid_artifact'
        return False, None, None

    if has_qianniu_asset(item, mt):
        return True, None, 'qianniu_existing'

    if recorded_reason == 'qianniu_existing':
        return False, None, None

    for cand in cands:
        if cand.material_type != mt.value or candidate_is_rejected(cand):
            continue
        if await asyncio.to_thread(is_nonempty_asset_sync, cand.image_path):
            return True, cand.candidate_id, 'existing_valid_artifact'
    return False, None, None


def serialize_batch_job(row: MaterialCenterBatchJob) -> MaterialBatchJobOut:
    raw_slots = list(row.slots or [])
    slots = [MaterialBatchSlotOut.model_validate(s) for s in raw_slots]
    counts = {
        'succeeded': sum(s.status == 'succeeded' for s in slots),
        'failed': sum(s.status == 'failed' for s in slots),
        'skipped': sum(s.status == 'skipped' for s in slots),
        'stopped': sum(s.status == 'stopped' for s in slots),
        'interrupted': sum(s.status == 'interrupted' for s in slots),
        'queued': sum(s.status == 'queued' for s in slots),
        'running': sum(s.status == 'running' for s in slots),
    }
    completed = counts['succeeded'] + counts['failed'] + counts['skipped']
    return MaterialBatchJobOut(
        job_id=row.id,
        store_id=row.store_id,
        status=row.status,  # type: ignore[arg-type]
        only_pending=bool(row.only_pending),
        stop_requested=bool(row.stop_requested),
        current_slot_key=row.current_slot_key,
        slot_types=list(row.slot_types or []),  # type: ignore[arg-type]
        total=len(slots),
        completed=completed,
        **counts,
        error=row.error,
        slots=slots,
        created_at=row.created_at,
        updated_at=row.updated_at,
        finished_at=row.finished_at,
    )


async def load_items_and_cands_map(
    db: AsyncSession, store_id: str, item_ids: list[str]
) -> tuple[
    dict[str, MaterialCenterItem], dict[str, list[MaterialCenterCandidate]]
]:
    items_map: dict[str, MaterialCenterItem] = {}
    cands_map: dict[str, list[MaterialCenterCandidate]] = {}
    if not item_ids:
        return items_map, cands_map
    item_rows = list(
        await db.scalars(
            select(MaterialCenterItem).where(
                MaterialCenterItem.store_id == store_id,
                MaterialCenterItem.item_id.in_(item_ids),
            )
        )
    )
    items_map = {it.item_id: it for it in item_rows}
    pks = [it.id for it in item_rows]
    if pks:
        cand_rows = list(
            await db.scalars(
                select(MaterialCenterCandidate)
                .where(MaterialCenterCandidate.center_item_id.in_(pks))
                .order_by(desc(MaterialCenterCandidate.created_at))
            )
        )
        for cand in cand_rows:
            cands_map.setdefault(cand.center_item_id, []).append(cand)
    return items_map, cands_map


def interrupt_batch_row(row: MaterialCenterBatchJob, now: str) -> None:
    row.status = 'interrupted'
    row.current_slot_key = None
    row.updated_at = now
    row.finished_at = now
    row.slots = [
        {**dict(slot), 'status': 'interrupted', 'finished_at': now}
        if slot.get('status') in ACTIVE_SLOT_STATUSES
        else dict(slot)
        for slot in (row.slots or [])
    ]


async def resolve_store_items(
    db: AsyncSession, store_id: str, refs: list[str]
) -> list[MaterialCenterItem]:
    deduped = list(
        dict.fromkeys(str(r).strip() for r in refs if str(r).strip())
    )
    if not deduped:
        raise HTTPException(status_code=400, detail='请至少选择一件商品')
    rows = list(
        await db.scalars(
            select(MaterialCenterItem).where(
                MaterialCenterItem.store_id == store_id,
                MaterialCenterItem.id.in_(deduped)
                | MaterialCenterItem.item_id.in_(deduped),
            )
        )
    )
    by_ref: dict[str, MaterialCenterItem] = {}
    for row in rows:
        by_ref[row.id] = row
        by_ref[row.item_id] = row
    ordered: list[MaterialCenterItem] = []
    seen_pks: set[str] = set()
    for ref in deduped:
        item = by_ref.get(ref)
        if item is None:
            raise HTTPException(
                status_code=404, detail=f'未找到商品素材记录：{ref}'
            )
        if item.id not in seen_pks:
            seen_pks.add(item.id)
            ordered.append(item)
    return ordered


async def rebuild_resume_slots(
    db: AsyncSession,
    store_id: str,
    row: MaterialCenterBatchJob,
    *,
    only_pending: bool,
) -> tuple[list[dict[str, Any]], int, bool]:
    item_ids = list({str(s.get('item_id') or '') for s in (row.slots or [])})
    items_map, cands_map = await load_items_and_cands_map(
        db, store_id, item_ids
    )
    was_redo_all = not bool(row.only_pending)
    rebuilt: list[dict[str, Any]] = []
    queued_count = 0
    for raw_slot in row.slots or []:
        slot = dict(raw_slot)
        st = str(slot.get('slot_type') or '')
        iid = str(slot.get('item_id') or '')
        item_obj = items_map.get(iid)
        cands = cands_map.get(item_obj.id, []) if item_obj is not None else []

        if not only_pending:
            slot.update({
                'status': 'queued',
                'candidate_id': None,
                'skipped_reason': None,
                'error': None,
                'started_at': None,
                'finished_at': None,
                'force_regen': True,
            })
            queued_count += 1
        elif slot.get('status') in ('succeeded', 'skipped'):
            valid = False
            if item_obj is not None:
                valid, _, _ = await check_slot_valid_artifact(
                    item_obj,
                    cands,
                    st,
                    recorded_candidate_id=slot.get('candidate_id'),
                    recorded_reason=slot.get('skipped_reason'),
                )
            if not valid:
                slot.update({
                    'status': 'queued',
                    'candidate_id': None,
                    'skipped_reason': None,
                    'error': None,
                    'started_at': None,
                    'finished_at': None,
                    'force_regen': True,
                })
                queued_count += 1
        else:
            slot.update({
                'status': 'queued',
                'error': None,
                'started_at': None,
                'finished_at': None,
                **(
                    {'force_regen': True}
                    if was_redo_all or slot.get('force_regen')
                    else {}
                ),
            })
            queued_count += 1
        rebuilt.append(slot)
    return rebuilt, queued_count, was_redo_all


async def execute_batch_slot(
    db: AsyncSession,
    store: Store,
    item: MaterialCenterItem,
    cands: list[MaterialCenterCandidate],
    slot_type: str,
    options: dict[str, Any],
) -> str | None:
    ai_model = options.get('ai_model')
    review_model = options.get('review_model')
    auto_review = bool(options.get('auto_review', True))

    if slot_type == 'copy':
        await service.generate_item_copy_draft(
            db, store, item.item_id, model=review_model, commit=False
        )
        return None

    if slot_type == 'transparent':
        white_cand = await find_valid_white_candidate(cands)
        if white_cand is not None:
            cand, _, _ = await service.cutout_from_white_bg_candidate(
                db,
                store,
                item.item_id,
                source_candidate_id=white_cand.candidate_id,
                review_model=review_model,
                auto_review=auto_review,
                commit=False,
            )
            return cand.candidate_id
        cand, _, _ = await service.generate_material_candidate(
            db,
            store,
            item.item_id,
            material_type='transparent',
            target_aspect='1:1',
            ai_model=ai_model,
            review_model=review_model,
            auto_review=auto_review,
            commit=False,
        )
        return cand.candidate_id

    if slot_type == 'white_bg':
        preset_id = (
            'sku_01' if options.get('preset_slot_id') == 'sku_01' else None
        )
        preset_ctx = (
            dict(options.get('preset_context') or {})
            if preset_id == 'sku_01'
            else None
        )
        cand, _, _ = await service.generate_material_candidate(
            db,
            store,
            item.item_id,
            material_type='white_bg',
            target_aspect='1:1',
            preset_slot_id=preset_id,
            preset_context=preset_ctx,
            ai_model=ai_model,
            review_model=review_model,
            auto_review=auto_review,
            commit=False,
        )
        return cand.candidate_id

    aspect = material_aspect(
        MaterialType.SCENE, str(options.get('target_aspect') or '1:1')
    )
    cand, _, _ = await service.generate_material_candidate(
        db,
        store,
        item.item_id,
        material_type='scene',
        target_aspect=aspect,
        preset_slot_id=options.get('preset_slot_id'),
        preset_context=dict(options.get('preset_context') or {}),
        text_mode=str(options.get('text_mode') or 'none'),
        text_blocks=list(options.get('text_blocks') or []),
        ai_model=ai_model,
        review_model=review_model,
        auto_review=auto_review,
        commit=False,
    )
    return cand.candidate_id
