"""Preflight image targets and keep direct approval scoped to its audit row."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.main_3_4 import repository as repo
from app.main_3_4.review import DEFAULT_MAX_BYTES, check_image_file
from app.main_3_4.schemas import (
    DirectWritebackRequestBody,
    DirectWritebackSkippedSlot,
    ManualFallbackSlotOut,
)
from app.main_3_4.slot_state_candidates import (
    MAX_SLOTS,
    parse_slot_occupancy,
    target_empty_slots_for_generation,
)
from app.main_3_4.slot_utils import (
    candidate_target_aspect,
    effective_slot_index,
    extract_source_url,
)
from app.main_3_4.state import (
    HUMAN_DIRECT_SOURCE,
    HumanDecision,
    WorkbenchItemStatus,
    WritebackStatus,
)
from app.main_3_4.wiring import build_slot_targets
from app.main_3_4.writeback_slots import WritebackSlotTarget, safe_slot_filename
from app.models.main_3_4 import Main34Candidate, Main34Item, Main34Writeback
from app.taobao_publish.models import ImageAspect


@dataclass
class DirectWritebackPlan:
    targets: list[WritebackSlotTarget]
    manual_slots: list[ManualFallbackSlotOut]
    skipped_slots: list[DirectWritebackSkippedSlot]


async def select_direct_candidates(
    db: AsyncSession,
    item: Main34Item,
    active: Sequence[Main34Candidate],
    body: DirectWritebackRequestBody,
) -> list[Main34Candidate]:
    if not body.candidate_id and not body.candidate_ids:
        return list(active)
    requested = (
        (body.candidate_id,) if body.candidate_id else body.candidate_ids
    )
    ids = {cid.strip() for cid in requested or () if cid.strip()}
    if not ids:
        raise HTTPException(400, 'candidate_ids cannot be empty')
    active_ids = {c.candidate_id for c in active}
    inactive = ids - active_ids
    if inactive:
        await repo.target_candidate(db, item, min(inactive))
        raise HTTPException(409, '候选图已被替换，请刷新后重试。')
    return [c for c in active if c.candidate_id in ids]


def _validate_image(
    candidate: Main34Candidate, target: WritebackSlotTarget
) -> tuple[str, tuple[str, ...]]:
    try:
        path = repo.resolve_candidate_path(candidate, require_exists=True)
        if path.stat().st_size > DEFAULT_MAX_BYTES:
            return '', ('file_too_large',)
    except HTTPException as exc:
        reason = (
            'image_not_found'
            if exc.status_code == 404
            else 'invalid_candidate_path'
        )
        return '', (reason,)
    except FileNotFoundError:
        return '', ('image_not_found',)
    except OSError:
        return '', ('image_unreadable',)
    aspect = (
        ImageAspect.SQUARE
        if target.target_aspect == '1:1'
        else ImageAspect.PORTRAIT
    )
    result = check_image_file(path, expected_aspect=aspect, tolerance=0.0)
    return str(path), result.reasons


async def preflight_direct_candidates(
    item: Main34Item,
    candidates: Sequence[Main34Candidate],
    *,
    all_slots: bool,
    square_supported: bool,
    completed_ids: set[str],
) -> DirectWritebackPlan:
    sources = repo.parse_json_list(item.source_images)
    occupancy = parse_slot_occupancy(item.slot_occupancy)
    occupied = {s.slot_index for s in occupancy or () if s.occupied}
    squares = {
        idx
        for idx, source in enumerate(sources[:MAX_SLOTS], start=1)
        if extract_source_url(source)
    }
    used_portraits = {
        slot
        for c in candidates
        if candidate_target_aspect(c) != '1:1'
        and (slot := effective_slot_index(c))
    } | occupied
    plan = DirectWritebackPlan([], [], [])
    covered: set[int] = set()
    for candidate in candidates:
        (target,), (manual,) = build_slot_targets(
            item.store_id, item, [candidate]
        )
        slot = effective_slot_index(candidate)
        if slot is not None and slot != target.slot_index:
            filename = safe_slot_filename(
                item.item_id,
                slot,
                fallback_path=target.image_path,
                target_aspect=target.target_aspect,
            )
            target = replace(target, slot_index=slot, filename=filename)
            manual = manual.model_copy(
                update={
                    'slot_index': slot,
                    'filename': filename,
                }
            )
        square = target.target_aspect == '1:1'
        if slot is None and not square:
            slot = next(
                (i for i in range(1, MAX_SLOTS + 1) if i not in used_portraits),
                None,
            )
            if slot is not None:
                filename = safe_slot_filename(
                    item.item_id,
                    slot,
                    fallback_path=target.image_path,
                )
                target = replace(
                    target,
                    slot_index=slot,
                    filename=filename,
                    slot_inferred=True,
                )
                manual = manual.model_copy(
                    update={
                        'slot_index': slot,
                        'filename': filename,
                    }
                )
                used_portraits.add(slot)
        if not square and slot is not None:
            covered.add(slot)
        if candidate.candidate_id in completed_ids:
            continue
        if slot is None:
            reasons = ('slot_unassigned',)
        elif slot in (squares if square else occupied):
            reasons = ('slot_occupied',)
        elif square and not square_supported:
            reasons = ('square_channel_unsupported',)
        elif square and slot != len(squares) + 1:
            reasons = ('square_slot_gap',)
        else:
            path, reasons = await asyncio.to_thread(
                _validate_image, candidate, target
            )
            if not reasons:
                plan.targets.append(replace(target, image_path=path))
                plan.manual_slots.append(manual)
                if square:
                    squares.add(slot)
                continue
        plan.skipped_slots.append(
            DirectWritebackSkippedSlot(
                slot_index=slot or target.slot_index,
                target_aspect=manual.target_aspect,
                candidate_id=candidate.candidate_id,
                reasons=reasons,
            )
        )

    if len(plan.targets) > 1:
        kept = DirectWritebackPlan([], [], plan.skipped_slots)
        for target, manual in zip(plan.targets, plan.manual_slots, strict=True):
            if target.slot_inferred:
                kept.skipped_slots.append(
                    DirectWritebackSkippedSlot(
                        slot_index=target.slot_index,
                        target_aspect=manual.target_aspect,
                        candidate_id=target.candidate_id,
                        reasons=('slot_unassigned',),
                    )
                )
            else:
                kept.targets.append(target)
                kept.manual_slots.append(manual)
        plan = kept

    if all_slots:
        plan.skipped_slots.extend(
            DirectWritebackSkippedSlot(
                slot_index=slot, target_aspect='3:4', reasons=('no_candidate',)
            )
            for slot in target_empty_slots_for_generation(sources, occupancy)
            if slot not in covered
        )
    plan.skipped_slots.sort(key=lambda s: (s.slot_index, s.target_aspect))
    return plan


def direct_approval_audit(
    row: Main34Writeback | None,
) -> dict[str, Any] | None:
    if row is None:
        return None
    after = repo.parse_json_dict(row.after_snapshot) or {}
    approval = after.get('human_approval')
    if not isinstance(approval, dict) or after.get('human_direct') is not True:
        return None
    ids = after.get('candidate_ids')
    status = after.get('previous_status')
    if (
        approval.get('source') != HUMAN_DIRECT_SOURCE
        or approval.get('decision') != HumanDecision.APPROVE.value
        or not after.get('operator')
        or approval.get('operator') != after['operator']
        or not isinstance(ids, list)
        or not ids
        or any(not isinstance(cid, str) for cid in ids)
        or not isinstance(status, str)
        or status not in {value.value for value in WorkbenchItemStatus}
        or not isinstance(after.get('manual_slots'), list)
    ):
        return None
    return {
        key: after[key]
        for key in (
            'human_direct',
            'operator',
            'human_approval',
            'previous_status',
            'skipped_slots',
            'candidate_ids',
            'manual_slots',
        )
        if key in after
    }


def regular_workbench_status(
    item: Main34Item,
    last_attempt: Main34Writeback | None,
    active: Sequence[Main34Candidate],
) -> str:
    """Recover the regular state if a direct attempt was interrupted."""
    if (
        last_attempt is None
        or last_attempt.status != WritebackStatus.PENDING_WRITEBACK.value
        or last_attempt.gate_resolution is not None
        or item.status != WorkbenchItemStatus.PENDING_WRITEBACK.value
    ):
        return item.status
    audit = direct_approval_audit(last_attempt)
    if audit is None:
        return item.status
    for candidate in active:
        review = repo.parse_json_dict(candidate.human_review) or {}
        if (
            review.get('decision') == HumanDecision.APPROVE.value
            and (review.get('reviewed_at') or '') > last_attempt.created_at
        ):
            return item.status
    return audit['previous_status']
