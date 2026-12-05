"""Finish previously interrupted AI reviews without revisiting human choices."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import datetime
import json
import logging
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.main_3_4 import repository as repo
from app.main_3_4.ai_orchestration import resolve_candidate_generation_method
from app.main_3_4.concurrency import (
    REVIEW_SLOT_CONCURRENCY,
    ordered_slot_results,
    slot_dispatch_guard,
)
from app.main_3_4.item_claims import claim_item
from app.main_3_4.review import VisionReviewer, run_ai_review
from app.main_3_4.slot_state import (
    candidate_ai_verdict,
    compute_human_review_item_outcome,
    has_human_ai_override,
    parse_slot_occupancy,
    reviewable_candidates,
)
from app.main_3_4.slot_utils import (
    candidate_target_aspect,
    effective_slot_index,
    format_ai_reject_reason,
    reference_images_for_candidate,
)
from app.main_3_4.state import (
    AIOutcome,
    StateTransitionError,
    WorkbenchItemStatus,
    aggregate_item_ai_status,
    apply_ai_review,
)
from app.models.main_3_4 import Main34Candidate, Main34Item

logger = logging.getLogger(__name__)

ReviewFn = Callable[..., Awaitable[Any]]


def _awaiting_review(candidate: Main34Candidate, *, ai_only: bool) -> bool:
    if candidate_ai_verdict(candidate) is not None or has_human_ai_override(
        candidate
    ):
        return False
    method = resolve_candidate_generation_method(candidate)
    return method == 'ai' if ai_only else method != 'upload'


async def _active_review_targets(
    db: AsyncSession, item: Main34Item
) -> tuple[list[Any], list[Main34Candidate]]:
    sources = repo.parse_json_list(item.source_images)
    return sources, reviewable_candidates(
        sources,
        parse_slot_occupancy(item.slot_occupancy),
        await repo.active_candidates_for_item(db, item.id),
    )


async def _fill_missing_reviews(
    db: AsyncSession,
    item: Main34Item,
    sources: Sequence[Any],
    targets: Sequence[Main34Candidate],
    review: ReviewFn,
) -> list[Main34Candidate]:
    dispatch = asyncio.Semaphore(REVIEW_SLOT_CONCURRENCY)

    async def inspect(candidate: Main34Candidate) -> str | None:
        try:
            path = await asyncio.to_thread(
                repo.resolve_candidate_path, candidate, require_exists=True
            )
            method = resolve_candidate_generation_method(candidate)
            async with slot_dispatch_guard(dispatch):
                result = await review(
                    Path(path),
                    item_id=item.item_id,
                    title=item.title,
                    reference_images=reference_images_for_candidate(
                        candidate, sources, repo.parse_json_list
                    ),
                    slot_index=effective_slot_index(candidate),
                    generation_method=method,
                    strict_text_check=method == 'ai',
                    target_aspect=candidate_target_aspect(candidate),
                )
            if isinstance(result, Mapping):
                return json.dumps(dict(result), ensure_ascii=False)
            return result.model_dump_json()
        except Exception:
            logger.warning(
                'main_3_4 resume: review of item %s slot %s failed',
                item.item_id,
                effective_slot_index(candidate),
                exc_info=True,
            )
            return None

    reviewed = []
    for start in range(0, len(targets), REVIEW_SLOT_CONCURRENCY):
        window = targets[start : start + REVIEW_SLOT_CONCURRENCY]
        async with ordered_slot_results(
            window, inspect, ordered_dispatch=True
        ) as results:
            async for candidate, payload in results:
                if payload is None:
                    continue
                candidate.ai_review = payload
                reviewed.append(candidate)
                await db.commit()
    return reviewed


async def resume_item_ai_review(
    db: AsyncSession,
    item: Main34Item,
    *,
    reviewer: VisionReviewer | None,
    candidate_id: str | None = None,
) -> None:
    """Fill the next gap in an item already parked for human attention."""
    if item.status not in (
        WorkbenchItemStatus.PENDING_HUMAN_REVIEW.value,
        WorkbenchItemStatus.AI_REJECTED.value,
    ):
        raise HTTPException(409, 'This item is not awaiting human review')
    sources, active = await _active_review_targets(db, item)
    pending = [
        c
        for c in active
        if _awaiting_review(c, ai_only=True)
        and (candidate_id is None or c.candidate_id == candidate_id)
    ]
    if not pending:
        raise HTTPException(
            409, 'No candidate needs AI review; refresh the item'
        )

    async def inspect(path: Path, **kwargs: Any) -> Any:
        return await run_ai_review(path, reviewer=reviewer, **kwargs)

    reviewed = await _fill_missing_reviews(
        db, item, sources, pending[:1], inspect
    )
    candidate = pending[0]
    if not reviewed or candidate_ai_verdict(candidate) is None:
        slot = effective_slot_index(candidate)
        label = f'#{slot}' if slot is not None else candidate.candidate_id
        raise HTTPException(
            409, f'AI review could not read {label}; regenerate or upload it'
        )
    if item.status == WorkbenchItemStatus.PENDING_HUMAN_REVIEW.value:
        _, item.last_error = compute_human_review_item_outcome(
            'approve',
            '',
            sources,
            parse_slot_occupancy(item.slot_occupancy),
            active,
        )
    elif candidate_ai_verdict(candidate) is AIOutcome.REJECT:
        item.last_error = format_ai_reject_reason(
            _rejected_candidates(active), {}, repo.parse_json_dict
        )
    item.updated_at = repo.now_iso()
    await db.commit()


def _rejected_candidates(
    active: Sequence[Main34Candidate],
) -> list[Main34Candidate]:
    return [
        c
        for c in active
        if candidate_ai_verdict(c) is AIOutcome.REJECT
        and not has_human_ai_override(c)
    ]


async def _resume_parked_item(
    db: AsyncSession, item: Main34Item, review: ReviewFn
) -> bool:
    sources, active = await _active_review_targets(db, item)
    pending = [c for c in active if _awaiting_review(c, ai_only=False)]
    await _fill_missing_reviews(db, item, sources, pending, review)
    rejected = _rejected_candidates(active)
    remaining = any(_awaiting_review(c, ai_only=False) for c in active)
    verdicts = [
        AIOutcome.NEEDS_HUMAN
        if has_human_ai_override(c)
        else candidate_ai_verdict(c) or AIOutcome.NEEDS_HUMAN
        for c in active
        if not _awaiting_review(c, ai_only=False)
    ]
    target = aggregate_item_ai_status(verdicts, has_unreviewed_slots=remaining)
    if target not in (
        WorkbenchItemStatus.AI_REJECTED,
        WorkbenchItemStatus.PENDING_HUMAN_REVIEW,
    ):
        return False
    snap = repo.snapshot_from_records(item, None)
    outcome = AIOutcome.REJECT if rejected else AIOutcome.NEEDS_HUMAN
    try:
        item.status = apply_ai_review(snap, outcome).status.value
    except StateTransitionError:
        logger.warning(
            'main_3_4 resume: transition refused for %s', item.item_id
        )
        return False
    item.last_error = (
        format_ai_reject_reason(rejected, {}, repo.parse_json_dict)
        if rejected
        else None
    )
    item.updated_at = repo.now_iso()
    await db.commit()
    return True


async def resume_parked_reviews(
    db: AsyncSession,
    *,
    review: ReviewFn,
    older_than: datetime | None = None,
    store_id: str | None = None,
) -> list[str]:
    """Finish AI_REVIEWING items that are no longer owned by a live job."""
    reviewing = WorkbenchItemStatus.AI_REVIEWING.value
    conditions = [Main34Item.status == reviewing]
    if store_id:
        conditions.append(Main34Item.store_id == store_id)
    cutoff = older_than.isoformat() if older_than is not None else None
    if cutoff is not None:
        conditions.append(Main34Item.updated_at < cutoff)
    rows = list(
        (await db.execute(select(Main34Item).where(*conditions))).scalars()
    )

    resumed = []
    for item in rows:
        try:
            with claim_item(item.store_id, item.id):
                await db.refresh(item)
                if item.status != reviewing or (
                    cutoff is not None and item.updated_at >= cutoff
                ):
                    continue
                if await _resume_parked_item(db, item, review):
                    resumed.append(item.item_id)
        except HTTPException as exc:
            if exc.status_code != 409:
                raise
    return resumed
