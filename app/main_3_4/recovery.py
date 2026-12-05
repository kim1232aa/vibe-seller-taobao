"""Recovery for 3:4 items parked in a state no job will ever move them out of.

``GENERATING`` and ``AI_REVIEWING`` mean a server-side job in THIS process
is working on the item. After a restart or crash, or when a call hangs past
every deadline, that job is gone and nothing else touches the item: it can
never be generated again and every button refuses it. This module puts each
such item back where its own evidence says it belongs, through the same
state machine the live flow uses.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime
import json
import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.main_3_4 import repository as repo
from app.main_3_4.slot_state import (
    candidate_ai_verdict,
    parse_slot_occupancy,
    reviewable_candidates,
    select_active_candidates_by_slot,
    select_primary_candidate,
)
from app.main_3_4.state import (
    AIOutcome,
    StateTransitionError,
    WorkbenchItemStatus,
    aggregate_item_ai_status,
    transition,
)
from app.models.main_3_4 import Main34Candidate, Main34Item

logger = logging.getLogger(__name__)

# An item parked in one of these states has a job that was supposed to move
# it on; see the module docstring.
STUCK_ITEM_STATUSES: tuple[WorkbenchItemStatus, ...] = (
    WorkbenchItemStatus.GENERATING,
    WorkbenchItemStatus.AI_REVIEWING,
)


def recover_target(
    candidates: Sequence[Main34Candidate],
    *,
    from_status: WorkbenchItemStatus,
    resume_ai_review: bool = False,
) -> tuple[WorkbenchItemStatus, AIOutcome | None]:
    """Pick the recovery state and the outcome needed to enter it.

    Startup can leave unfinished verdicts for its AI review worker. Manual
    recovery hands unfinished candidates to a human and keeps existing AI
    verdicts on their candidates.
    """
    active = select_active_candidates_by_slot(candidates)
    verdicts = [v for c in active if (v := candidate_ai_verdict(c)) is not None]
    if not active:
        return WorkbenchItemStatus.MISSING_3_4, None
    unreviewed = len(verdicts) < len(active)
    if unreviewed and not resume_ai_review:
        return WorkbenchItemStatus.PENDING_HUMAN_REVIEW, AIOutcome.NEEDS_HUMAN
    if AIOutcome.REJECT in verdicts:
        return WorkbenchItemStatus.AI_REJECTED, AIOutcome.REJECT
    if unreviewed:
        return WorkbenchItemStatus.AI_REVIEWING, None
    outcome: AIOutcome
    if all(v is AIOutcome.PASS for v in verdicts):
        outcome = AIOutcome.PASS
    else:
        outcome = AIOutcome.NEEDS_HUMAN
    return aggregate_item_ai_status(verdicts), outcome


def _recovered_snapshot(
    item: Main34Item,
    candidates: Sequence[Main34Candidate],
    *,
    resume_ai_review: bool,
) -> WorkbenchItemStatus | None:
    """The status *item* should move to, or ``None`` if the state machine
    refuses every path (the caller then leaves it untouched)."""
    target, outcome = recover_target(
        candidates,
        from_status=WorkbenchItemStatus(item.status),
        resume_ai_review=resume_ai_review,
    )
    snapshot = repo.snapshot_from_records(
        item, select_primary_candidate(candidates)
    )
    if outcome is not None:
        # The state machine judges one item-level outcome; hand it the
        # aggregated one, as apply_ai_review does for the live flow.
        snapshot = replace(snapshot, ai_outcome=outcome)
    try:
        # Walk the same path the live flow takes. A GENERATING item cannot
        # jump straight to human review: it goes through AI_REVIEWING first
        # (the step the dead job never got to), then on to its target.
        if (
            snapshot.status is WorkbenchItemStatus.GENERATING
            and target is WorkbenchItemStatus.PENDING_HUMAN_REVIEW
        ):
            snapshot = transition(snapshot, WorkbenchItemStatus.AI_REVIEWING)
        return transition(snapshot, target).status
    except StateTransitionError:
        logger.warning(
            'main_3_4 recover: item %s kept in %s (transition to %s '
            'refused by the state machine)',
            item.item_id,
            item.status,
            target.value,
        )
        return None


async def recover_stuck_items(
    db: AsyncSession,
    *,
    store_id: str | None = None,
    workbench_item_id: str | None = None,
    older_than: datetime | None = None,
    detail: str | None,
    operator_id: str | None = None,
    require_unreviewed: bool = False,
) -> list[tuple[Main34Item, WorkbenchItemStatus]]:
    """Recover interrupted work, or hand it to the explicit human operator.

    Startup leaves unfinished reviews for its worker. Manual callers hold
    the item claim and provide the human operator for the candidate audit.
    """
    conditions = [Main34Item.status.in_([s.value for s in STUCK_ITEM_STATUSES])]
    if store_id:
        conditions.append(Main34Item.store_id == store_id)
    if workbench_item_id:
        conditions.append(Main34Item.id == workbench_item_id)
    if older_than is not None:
        conditions.append(Main34Item.updated_at < older_than.isoformat())
    rows = list(
        (await db.execute(select(Main34Item).where(*conditions))).scalars()
    )
    moved: list[tuple[Main34Item, WorkbenchItemStatus]] = []
    for item in rows:
        candidates = await repo.list_candidates(db, item.id)
        taken_over = []
        if operator_id is not None:
            eligible = reviewable_candidates(
                repo.parse_json_list(item.source_images),
                parse_slot_occupancy(item.slot_occupancy),
                select_active_candidates_by_slot(candidates),
            )
            taken_over = [c for c in eligible if candidate_ai_verdict(c) is None]
        if require_unreviewed and not taken_over:
            continue
        next_status = _recovered_snapshot(
            item, candidates, resume_ai_review=operator_id is None
        )
        if next_status is None:
            continue
        now = repo.now_iso()
        if next_status is WorkbenchItemStatus.PENDING_HUMAN_REVIEW:
            for cand in taken_over:
                review = repo.parse_json_dict(cand.human_review) or {}
                review['takeover'] = {'by': operator_id, 'at': now}
                cand.human_review = json.dumps(review, ensure_ascii=False)
        item.status = next_status.value
        item.last_error = detail
        item.updated_at = now
        moved.append((item, next_status))
    if moved:
        await db.commit()
        for item, _ in moved:
            await db.refresh(item)
    return moved
