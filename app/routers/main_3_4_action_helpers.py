"""Slot-planning helpers split out of ``app/routers/main_3_4_actions.py``."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.main_3_4 import repository as repo
from app.main_3_4.schemas import GenerateRequest, RetryRequest
from app.main_3_4.slot_state import (
    MAX_SLOTS,
    infer_implicit_retry_slots,
    parse_slot_occupancy,
    plan_generation_slots,
    validate_explicit_retry_slots,
)
from app.main_3_4.slot_utils import (
    build_slot_retry_plan,
    candidate_target_aspect,
    effective_slot_index,
    extract_borrowed_sources_by_slot,
)
from app.models.main_3_4 import Main34Candidate, Main34Item


def explicit_generate_slot_opts(
    item: Main34Item,
    body: GenerateRequest,
    *,
    resume_missing_slots: bool = False,
) -> dict[str, Any]:
    sources = repo.parse_json_list(item.source_images)
    occupancy = parse_slot_occupancy(item.slot_occupancy)
    resolved_aspect = body.target_aspect or '3:4'
    try:
        planned = plan_generation_slots(
            sources,
            occupancy,
            max_candidates=MAX_SLOTS,
            target_slots=body.slot_indices,
            borrow_source_slot=body.borrow_source_slot,
            reference_slots=body.reference_slots,
            target_aspect=resolved_aspect,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not planned:
        raise HTTPException(
            status_code=400, detail='slot_indices cannot be empty'
        )
    opts: dict[str, Any] = {
        'target_slots': planned,
        'borrow_source_slot': body.borrow_source_slot,
    }
    if body.reference_slots is not None:
        opts['reference_slots'] = list(body.reference_slots)
    if body.target_aspect is not None:
        opts['target_aspect'] = body.target_aspect
    if resume_missing_slots:
        opts['resume_missing_slots'] = True
    return opts


def merge_retry_plan(
    all_cands: Sequence[Main34Candidate],
    target_slots: Sequence[int] | None,
    *,
    increment_retry: bool,
    sources: Sequence[Any] = (),
    borrow_source_slot: int | None = None,
) -> dict[str, Any]:
    if not target_slots:
        return {'target_slots': None}
    overrides, counts = build_slot_retry_plan(
        all_cands, target_slots, increment_retry=increment_retry
    )
    opts: dict[str, Any] = {
        'target_slots': list(target_slots),
        'slot_method_overrides': overrides or None,
        'slot_retry_counts': counts or None,
    }
    if borrow_source_slot is not None:
        opts['borrow_source_slot'] = borrow_source_slot
    elif sources:
        from app.main_3_4.slot_state import (  # noqa: PLC0415
            select_active_candidates_by_slot,
        )

        active = select_active_candidates_by_slot(all_cands)
        borrowed = extract_borrowed_sources_by_slot(
            active, sources, only_slots=target_slots
        )
        if borrowed:
            opts['slot_borrow_sources'] = borrowed
    return opts


async def resolve_retry_target_slots(
    db: AsyncSession,
    item: Main34Item,
    body: RetryRequest,
    active: Sequence[Main34Candidate],
) -> tuple[list[int] | None, bool, str | None]:
    sources = repo.parse_json_list(item.source_images)
    occupancy = parse_slot_occupancy(item.slot_occupancy)
    raw_slots = list(body.slot_indices or ())
    inferred_aspect: str | None = body.target_aspect
    for cid in body.candidate_ids or ():
        cand = await repo.target_candidate(db, item, cid)
        s_idx = effective_slot_index(cand)
        if s_idx is not None:
            raw_slots.append(s_idx)
        if inferred_aspect is None and candidate_target_aspect(cand) == '1:1':
            inferred_aspect = '1:1'
    if not raw_slots:
        if body.borrow_source_slot is not None:
            raise HTTPException(
                status_code=400,
                detail='borrow_source_slot requires explicit target slots',
            )
        if body.reference_slots is not None:
            raise HTTPException(
                status_code=400,
                detail='reference_slots requires explicit target slots',
            )
        if body.candidate_ids:
            return None, True, inferred_aspect
        return (
            infer_implicit_retry_slots(item.status, sources, occupancy, active),
            False,
            inferred_aspect,
        )
    inherited = (
        extract_borrowed_sources_by_slot(active, sources)
        if body.borrow_source_slot is None and body.reference_slots is None
        else None
    )
    try:
        validated = validate_explicit_retry_slots(
            raw_slots,
            sources,
            occupancy,
            borrow_source_slot=body.borrow_source_slot,
            inherited_borrow_sources=inherited,
            reference_slots=body.reference_slots,
            target_aspect=inferred_aspect or '3:4',
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return sorted(validated), True, inferred_aspect
