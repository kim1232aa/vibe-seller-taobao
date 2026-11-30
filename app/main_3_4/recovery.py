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
import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.main_3_4 import repository as repo
from app.main_3_4.slot_state import (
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


def _candidate_verdict(candidate: Main34Candidate) -> AIOutcome | None:
    raw = (repo.parse_json_dict(candidate.ai_review) or {}).get('verdict')
    try:
        return AIOutcome(raw) if raw is not None else None
    except ValueError:
        return None


def recover_target(
    candidates: Sequence[Main34Candidate],
    *,
    from_status: WorkbenchItemStatus,
) -> tuple[WorkbenchItemStatus, AIOutcome | None]:
    """Where a stuck item belongs, from the verdicts its slots already carry.

    The item-level verdict is the project's own aggregation rule
    (``aggregate_item_ai_status``), so recovery lands an item exactly where
    the review flow itself would have put it had it finished: a REJECT
    anywhere parks it at AI_REJECTED with its reason intact, and every slot
    PASS/NEEDS_HUMAN sends it to a person.

    Two cases have no finished verdict to go on, and are split by where the
    item already is, because the state machine only lets AI_REVIEWING move
    to a human or to AI_REJECTED:

    - still GENERATING with nothing (or something unreviewed): the 3:4
      image is not there yet, so back to MISSING_3_4 to be generated again;
    - already AI_REVIEWING with a slot the model never judged: the images
      exist and a person is the final gate anyway, so they go to human
      review rather than being thrown away, and rather than being left
      stuck, which is the only alternative the state machine offers.

    Returns the target plus the item-level outcome the state machine must
    see (``None`` when no verdict applies).
    """
    active = select_active_candidates_by_slot(candidates)
    verdicts: list[AIOutcome] = []
    unreviewed = False
    for cand in active:
        verdict = _candidate_verdict(cand)
        if verdict is None:
            unreviewed = True
        else:
            verdicts.append(verdict)
    if any(v is AIOutcome.REJECT for v in verdicts):
        return WorkbenchItemStatus.AI_REJECTED, AIOutcome.REJECT
    if not active:
        return WorkbenchItemStatus.MISSING_3_4, None
    if unreviewed:
        # Images exist but the review never finished. Filing this under a
        # person would lock it away from AI review (only generating or
        # ai_reviewing can be reviewed), so re-open the review instead.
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
) -> WorkbenchItemStatus | None:
    """The status *item* should move to, or ``None`` if the state machine
    refuses every path (the caller then leaves it untouched)."""
    target, outcome = recover_target(
        candidates, from_status=WorkbenchItemStatus(item.status)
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
    older_than: datetime | None = None,
    detail: str,
) -> list[tuple[Main34Item, WorkbenchItemStatus]]:
    """Move items out of GENERATING / AI_REVIEWING, each by its own evidence.

    ``store_id=None`` sweeps every store (used at boot). ``older_than``
    limits the sweep to items last touched before that instant, so a live
    job is never reclaimed from under a running request. Returns the items
    moved and where each one went; an item whose transition is refused by
    the state machine is left untouched and reported via logging.
    """
    conditions = [Main34Item.status.in_([s.value for s in STUCK_ITEM_STATUSES])]
    if store_id:
        conditions.append(Main34Item.store_id == store_id)
    if older_than is not None:
        conditions.append(Main34Item.updated_at < older_than.isoformat())
    rows = list(
        (await db.execute(select(Main34Item).where(*conditions))).scalars()
    )
    moved: list[tuple[Main34Item, WorkbenchItemStatus]] = []
    for item in rows:
        candidates = await repo.list_candidates(db, item.id)
        next_status = _recovered_snapshot(item, candidates)
        if next_status is None:
            continue
        item.status = next_status.value
        item.last_error = detail
        item.updated_at = repo.now_iso()
        moved.append((item, next_status))
    if moved:
        await db.commit()
        for item, _ in moved:
            await db.refresh(item)
    return moved
