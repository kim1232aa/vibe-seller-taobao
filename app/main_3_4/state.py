"""Pure workbench state machine with hard domain guards."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from enum import StrEnum

from app.config import AI_BOT_ROLE

DEFAULT_MAX_AUTO_RETRIES = 2
HUMAN_DIRECT_SOURCE = 'human_direct'


class WorkbenchItemStatus(StrEnum):
    """Lifecycle states of a 3:4 main-image workbench item."""

    UNSCANNED = 'unscanned'
    MISSING_3_4 = 'missing_3_4'
    GENERATING = 'generating'
    AI_REVIEWING = 'ai_reviewing'
    AI_REJECTED = 'ai_rejected'
    PENDING_HUMAN_REVIEW = 'pending_human_review'
    HUMAN_REJECTED = 'human_rejected'
    PENDING_WRITEBACK = 'pending_writeback'
    WRITING = 'writing'
    PENDING_PUBLISH = 'pending_publish'
    READBACK_CHECKING = 'readback_checking'
    READBACK_FAILED = 'readback_failed'
    DONE = 'done'
    SKIPPED = 'skipped'


class WritebackStatus(StrEnum):
    """Lifecycle states of a writeback attempt record."""

    PENDING_WRITEBACK = 'pending_writeback'
    WRITING = 'writing'
    PENDING_PUBLISH = 'pending_publish'
    DONE = 'done'
    READBACK_FAILED = 'readback_failed'


class AIOutcome(StrEnum):
    """Permitted outcomes from two-layer AI review."""

    PASS = 'pass'
    REJECT = 'reject'
    NEEDS_HUMAN = 'needs_human'


class HumanDecision(StrEnum):
    """Permitted outcomes from human inspection."""

    APPROVE = 'approve'
    REJECT = 'reject'


class ReadbackOutcome(StrEnum):
    """Permitted outcomes from post-writeback verification."""

    MATCHED = 'matched'
    MISMATCH = 'mismatch'


class StateTransitionError(ValueError):
    """Raised whenever a workbench transition violates a domain guard."""


class RetryLimitExceededError(StateTransitionError):
    """Raised when an automatic retry exceeds the configured retry cap."""


ALLOWED_TRANSITIONS: dict[
    WorkbenchItemStatus, frozenset[WorkbenchItemStatus]
] = {
    WorkbenchItemStatus.UNSCANNED: frozenset({
        WorkbenchItemStatus.MISSING_3_4,
        WorkbenchItemStatus.GENERATING,
        WorkbenchItemStatus.PENDING_HUMAN_REVIEW,
        WorkbenchItemStatus.DONE,
    }),
    WorkbenchItemStatus.MISSING_3_4: frozenset({
        WorkbenchItemStatus.GENERATING,
        WorkbenchItemStatus.PENDING_HUMAN_REVIEW,
        WorkbenchItemStatus.SKIPPED,
        WorkbenchItemStatus.DONE,
    }),
    WorkbenchItemStatus.GENERATING: frozenset({
        WorkbenchItemStatus.AI_REVIEWING,
        WorkbenchItemStatus.MISSING_3_4,
        WorkbenchItemStatus.AI_REJECTED,
    }),
    WorkbenchItemStatus.AI_REVIEWING: frozenset({
        # Re-entering review is idempotent: recovery re-opens an item whose
        # review never finished, so the remaining slots can actually be judged.
        WorkbenchItemStatus.AI_REVIEWING,
        WorkbenchItemStatus.PENDING_HUMAN_REVIEW,
        WorkbenchItemStatus.AI_REJECTED,
    }),
    WorkbenchItemStatus.AI_REJECTED: frozenset({
        WorkbenchItemStatus.GENERATING,
        WorkbenchItemStatus.MISSING_3_4,
        WorkbenchItemStatus.SKIPPED,
    }),
    WorkbenchItemStatus.PENDING_HUMAN_REVIEW: frozenset({
        WorkbenchItemStatus.PENDING_HUMAN_REVIEW,
        WorkbenchItemStatus.PENDING_WRITEBACK,
        WorkbenchItemStatus.HUMAN_REJECTED,
        WorkbenchItemStatus.GENERATING,
        WorkbenchItemStatus.MISSING_3_4,
    }),
    WorkbenchItemStatus.HUMAN_REJECTED: frozenset({
        WorkbenchItemStatus.GENERATING,
        WorkbenchItemStatus.PENDING_HUMAN_REVIEW,
        WorkbenchItemStatus.MISSING_3_4,
        WorkbenchItemStatus.SKIPPED,
    }),
    WorkbenchItemStatus.PENDING_WRITEBACK: frozenset({
        WorkbenchItemStatus.WRITING,
        WorkbenchItemStatus.READBACK_CHECKING,
        WorkbenchItemStatus.PENDING_HUMAN_REVIEW,
        WorkbenchItemStatus.MISSING_3_4,
    }),
    WorkbenchItemStatus.WRITING: frozenset({
        WorkbenchItemStatus.PENDING_PUBLISH,
        WorkbenchItemStatus.READBACK_CHECKING,
        WorkbenchItemStatus.PENDING_WRITEBACK,
        WorkbenchItemStatus.READBACK_FAILED,
    }),
    WorkbenchItemStatus.PENDING_PUBLISH: frozenset({
        WorkbenchItemStatus.READBACK_CHECKING,
        WorkbenchItemStatus.READBACK_FAILED,
        WorkbenchItemStatus.PENDING_WRITEBACK,
    }),
    WorkbenchItemStatus.READBACK_CHECKING: frozenset({
        WorkbenchItemStatus.DONE,
        WorkbenchItemStatus.READBACK_FAILED,
    }),
    WorkbenchItemStatus.READBACK_FAILED: frozenset({
        WorkbenchItemStatus.READBACK_CHECKING,
        WorkbenchItemStatus.PENDING_HUMAN_REVIEW,
        WorkbenchItemStatus.MISSING_3_4,
        WorkbenchItemStatus.SKIPPED,
    }),
    WorkbenchItemStatus.DONE: frozenset({
        WorkbenchItemStatus.MISSING_3_4,
        WorkbenchItemStatus.PENDING_HUMAN_REVIEW,
        # Read-only re-verification of an already published item.
        WorkbenchItemStatus.READBACK_CHECKING,
        WorkbenchItemStatus.DONE,
    }),
    WorkbenchItemStatus.SKIPPED: frozenset({
        WorkbenchItemStatus.MISSING_3_4,
        WorkbenchItemStatus.GENERATING,
        WorkbenchItemStatus.PENDING_HUMAN_REVIEW,
    }),
}


@dataclass(frozen=True)
class ItemStateSnapshot:
    """Immutable state snapshot evaluated by pure transition guards."""

    status: WorkbenchItemStatus
    auto_retry_count: int = 0
    max_auto_retries: int = DEFAULT_MAX_AUTO_RETRIES
    ai_outcome: AIOutcome | None = None
    human_decision: HumanDecision | None = None
    readback_outcome: ReadbackOutcome | None = None

    def __post_init__(self) -> None:
        if self.auto_retry_count < 0:
            raise ValueError('auto_retry_count must be non-negative')
        if self.max_auto_retries < 0:
            raise ValueError('max_auto_retries must be non-negative')


@dataclass(frozen=True)
class RetryDecision:
    """Result of handling an AI rejection against the automatic retry cap."""

    snapshot: ItemStateSnapshot
    auto_retried: bool
    parked: bool


def can_auto_retry(
    auto_retry_count: int,
    max_auto_retries: int = DEFAULT_MAX_AUTO_RETRIES,
) -> bool:
    """True only when fewer than max_auto_retries automatic retries ran."""
    return auto_retry_count < max_auto_retries


def require_transition(
    snapshot: ItemStateSnapshot,
    target: WorkbenchItemStatus,
    *,
    automatic: bool = False,
) -> None:
    """Validate that moving *snapshot* to *target* satisfies every guard."""
    current = snapshot.status
    allowed = ALLOWED_TRANSITIONS.get(current, frozenset())
    if target not in allowed:
        raise StateTransitionError(
            f'Transition {current.value} -> {target.value} is not allowed'
        )

    if target == WorkbenchItemStatus.PENDING_HUMAN_REVIEW:
        if current == WorkbenchItemStatus.AI_REJECTED:
            raise StateTransitionError(
                'AI rejected item cannot transition to human review'
            )
        if (
            current == WorkbenchItemStatus.AI_REVIEWING
            and snapshot.ai_outcome
            not in (AIOutcome.PASS, AIOutcome.NEEDS_HUMAN)
        ):
            raise StateTransitionError(
                'Human review requires AI outcome pass or needs_human'
            )

    if target == WorkbenchItemStatus.PENDING_WRITEBACK:
        if (
            current == WorkbenchItemStatus.PENDING_HUMAN_REVIEW
            and snapshot.human_decision != HumanDecision.APPROVE
        ):
            raise StateTransitionError(
                'Cannot enter pending_writeback without human approval'
            )

    if target in (
        WorkbenchItemStatus.WRITING,
        WorkbenchItemStatus.PENDING_PUBLISH,
        WorkbenchItemStatus.READBACK_CHECKING,
    ):
        if snapshot.human_decision != HumanDecision.APPROVE:
            raise StateTransitionError(
                'Cannot start writeback or readback before human approval '
                'is recorded'
            )
    if target == WorkbenchItemStatus.WRITING:
        if current == WorkbenchItemStatus.READBACK_FAILED:
            raise StateTransitionError(
                'Readback failure forbids re-entering writeback directly'
            )

    if target == WorkbenchItemStatus.DONE:
        if current not in (
            WorkbenchItemStatus.UNSCANNED,
            WorkbenchItemStatus.MISSING_3_4,
            WorkbenchItemStatus.DONE,
        ):
            if snapshot.human_decision != HumanDecision.APPROVE:
                raise StateTransitionError(
                    'Cannot mark done before human approval is recorded'
                )
            if snapshot.readback_outcome != ReadbackOutcome.MATCHED:
                raise StateTransitionError(
                    'Readback that does not match can never become done'
                )

    if (
        current == WorkbenchItemStatus.AI_REJECTED
        and target == WorkbenchItemStatus.GENERATING
        and automatic
        and not can_auto_retry(
            snapshot.auto_retry_count, snapshot.max_auto_retries
        )
    ):
        raise RetryLimitExceededError(
            'Automatic retry limit reached '
            f'({snapshot.auto_retry_count}/{snapshot.max_auto_retries}); '
            'item must stay parked at ai_rejected'
        )


def transition(
    snapshot: ItemStateSnapshot,
    target: WorkbenchItemStatus,
    *,
    automatic: bool = False,
) -> ItemStateSnapshot:
    """Return a new snapshot in *target* or raise StateTransitionError."""
    require_transition(snapshot, target, automatic=automatic)
    retry_count = snapshot.auto_retry_count
    if (
        snapshot.status == WorkbenchItemStatus.AI_REJECTED
        and target == WorkbenchItemStatus.GENERATING
        and automatic
    ):
        retry_count += 1
    return replace(
        snapshot,
        status=target,
        auto_retry_count=retry_count,
    )


def start_generation(
    snapshot: ItemStateSnapshot,
    *,
    automatic: bool = False,
) -> ItemStateSnapshot:
    """Move an eligible item into GENERATING."""
    return transition(
        snapshot,
        WorkbenchItemStatus.GENERATING,
        automatic=automatic,
    )


def submit_for_ai_review(snapshot: ItemStateSnapshot) -> ItemStateSnapshot:
    """Move a generated item into AI_REVIEWING (clears stale verdicts)."""
    next_snap = transition(snapshot, WorkbenchItemStatus.AI_REVIEWING)
    return replace(
        next_snap,
        ai_outcome=None,
        human_decision=None,
        readback_outcome=None,
    )


def aggregate_item_ai_status(
    slot_verdicts: Sequence[AIOutcome],
    *,
    has_unreviewed_slots: bool = False,
) -> WorkbenchItemStatus:
    """Aggregate per-slot AI verdicts into one honest item-level status.

    Rules:
    - Any ``REJECT`` slot -> ``AI_REJECTED`` (never ``DONE`` or
      ``PENDING_HUMAN_REVIEW``, even when other slots passed).
    - No ``REJECT`` and unreviewed slots remain -> ``AI_REVIEWING``.
    - Empty verdicts with no unreviewed slots -> ``MISSING_3_4``.
    - All slots ``PASS`` or ``NEEDS_HUMAN`` -> ``PENDING_HUMAN_REVIEW``
      (never auto-advances to ``PENDING_WRITEBACK`` or ``DONE``).
    """
    if any(v is AIOutcome.REJECT for v in slot_verdicts):
        return WorkbenchItemStatus.AI_REJECTED
    if has_unreviewed_slots:
        return WorkbenchItemStatus.AI_REVIEWING
    if not slot_verdicts:
        return WorkbenchItemStatus.MISSING_3_4
    return WorkbenchItemStatus.PENDING_HUMAN_REVIEW


def apply_ai_review(
    snapshot: ItemStateSnapshot,
    outcome: AIOutcome,
) -> ItemStateSnapshot:
    """Apply the two-layer AI review outcome under strict state guards."""
    evaluated = replace(snapshot, ai_outcome=outcome, human_decision=None)
    if outcome == AIOutcome.REJECT:
        return transition(evaluated, WorkbenchItemStatus.AI_REJECTED)
    return transition(evaluated, WorkbenchItemStatus.PENDING_HUMAN_REVIEW)


def handle_ai_rejection_retry(
    snapshot: ItemStateSnapshot,
    *,
    automatic: bool = True,
) -> RetryDecision:
    """Retry after AI_REJECTED up to max_auto_retries, else park there."""
    if snapshot.status != WorkbenchItemStatus.AI_REJECTED:
        raise StateTransitionError(
            f'Expected ai_rejected status, got {snapshot.status.value}'
        )
    if automatic and not can_auto_retry(
        snapshot.auto_retry_count, snapshot.max_auto_retries
    ):
        return RetryDecision(
            snapshot=snapshot,
            auto_retried=False,
            parked=True,
        )
    retried = transition(
        snapshot,
        WorkbenchItemStatus.GENERATING,
        automatic=automatic,
    )
    return RetryDecision(
        snapshot=retried,
        auto_retried=automatic,
        parked=False,
    )


def apply_human_review(
    snapshot: ItemStateSnapshot,
    decision: HumanDecision,
) -> ItemStateSnapshot:
    """Record explicit human decision (never bypasses AI rejection)."""
    if snapshot.ai_outcome == AIOutcome.REJECT:
        raise StateTransitionError(
            'Cannot record human review on an AI-rejected candidate'
        )
    evaluated = replace(snapshot, human_decision=decision)
    if decision == HumanDecision.APPROVE:
        return transition(evaluated, WorkbenchItemStatus.PENDING_WRITEBACK)
    return transition(evaluated, WorkbenchItemStatus.HUMAN_REJECTED)


def approve_human_direct_writeback(
    snapshot: ItemStateSnapshot,
    *,
    operator: str,
    role: str,
    source: str,
    validated_candidate_ids: Sequence[str],
) -> ItemStateSnapshot:
    """Authorize this operator's preflighted writeback, not future requests."""
    if (
        source != HUMAN_DIRECT_SOURCE
        or not role
        or role == AI_BOT_ROLE
        or not operator.strip()
    ):
        raise StateTransitionError('Direct writeback requires a human operator')
    if not validated_candidate_ids:
        raise StateTransitionError('Direct writeback requires validated images')
    if snapshot.status in (
        WorkbenchItemStatus.WRITING,
        WorkbenchItemStatus.PENDING_PUBLISH,
        WorkbenchItemStatus.READBACK_CHECKING,
        WorkbenchItemStatus.READBACK_FAILED,
    ):
        raise StateTransitionError(
            f'Cannot start direct writeback from {snapshot.status.value}'
        )
    return replace(
        snapshot,
        status=WorkbenchItemStatus.PENDING_WRITEBACK,
        human_decision=HumanDecision.APPROVE,
        readback_outcome=None,
    )


def begin_writeback(snapshot: ItemStateSnapshot) -> ItemStateSnapshot:
    """Enter WRITING only from PENDING_WRITEBACK with human approval."""
    if snapshot.status != WorkbenchItemStatus.PENDING_WRITEBACK:
        raise StateTransitionError(
            'Writeback requires pending_writeback status; '
            f'current status is {snapshot.status.value}'
        )
    return transition(snapshot, WorkbenchItemStatus.WRITING)


def mark_pending_publish(snapshot: ItemStateSnapshot) -> ItemStateSnapshot:
    """Record form slotting before inline publish (slotted != persisted)."""
    return transition(snapshot, WorkbenchItemStatus.PENDING_PUBLISH)


def enter_readback(snapshot: ItemStateSnapshot) -> ItemStateSnapshot:
    """Transition into READBACK_CHECKING after write or manual upload."""
    if snapshot.human_decision != HumanDecision.APPROVE:
        raise StateTransitionError(
            'Cannot verify writeback readback without human approval'
        )
    return transition(snapshot, WorkbenchItemStatus.READBACK_CHECKING)


def apply_user_upload(
    snapshot: ItemStateSnapshot,
    *,
    ai_outcome: AIOutcome | None = None,
) -> ItemStateSnapshot:
    """Transition an item after a validated user slot upload via ``transition()``.

    Preserves the hard invariant that ``AI_REJECTED -> PENDING_HUMAN_REVIEW``
    is forbidden on ``transition()``: replacing an ``AI_REJECTED`` item with a
    new upload steps through ``GENERATING -> AI_REVIEWING -> apply_ai_review``.
    """
    if ai_outcome is not None:
        if snapshot.status == WorkbenchItemStatus.AI_REVIEWING:
            reviewing = snapshot
        else:
            step = snapshot
            if step.status in (
                WorkbenchItemStatus.PENDING_WRITEBACK,
                WorkbenchItemStatus.READBACK_FAILED,
            ):
                step = transition(
                    step, WorkbenchItemStatus.PENDING_HUMAN_REVIEW
                )
            elif step.status == WorkbenchItemStatus.DONE:
                step = transition(step, WorkbenchItemStatus.MISSING_3_4)
            gen = start_generation(step, automatic=False)
            reviewing = submit_for_ai_review(gen)
        return apply_ai_review(reviewing, ai_outcome)

    if snapshot.status == WorkbenchItemStatus.AI_REJECTED:
        gen = start_generation(snapshot, automatic=False)
        reviewing = submit_for_ai_review(gen)
        return apply_ai_review(reviewing, AIOutcome.NEEDS_HUMAN)
    if snapshot.status == WorkbenchItemStatus.AI_REVIEWING:
        return apply_ai_review(snapshot, AIOutcome.NEEDS_HUMAN)
    return replace(
        transition(snapshot, WorkbenchItemStatus.PENDING_HUMAN_REVIEW),
        ai_outcome=None,
        human_decision=None,
        readback_outcome=None,
    )


def apply_candidate_withdraw(
    snapshot: ItemStateSnapshot,
    target: WorkbenchItemStatus,
) -> ItemStateSnapshot:
    """Transition an item after withdrawing a workbench slot candidate."""
    if target not in (
        WorkbenchItemStatus.MISSING_3_4,
        WorkbenchItemStatus.PENDING_HUMAN_REVIEW,
        WorkbenchItemStatus.HUMAN_REJECTED,
        WorkbenchItemStatus.AI_REJECTED,
    ):
        raise StateTransitionError(
            f'Withdraw cannot transition to {target.value}'
        )
    if snapshot.status in (
        WorkbenchItemStatus.GENERATING,
        WorkbenchItemStatus.WRITING,
        WorkbenchItemStatus.PENDING_PUBLISH,
        WorkbenchItemStatus.READBACK_CHECKING,
    ):
        raise StateTransitionError(
            f'Cannot withdraw candidate from active status {snapshot.status.value}'
        )
    if snapshot.status == target:
        return snapshot
    if (
        snapshot.status == WorkbenchItemStatus.AI_REJECTED
        and target == WorkbenchItemStatus.PENDING_HUMAN_REVIEW
    ):
        cleared = transition(snapshot, WorkbenchItemStatus.MISSING_3_4)
        return transition(cleared, WorkbenchItemStatus.PENDING_HUMAN_REVIEW)
    if (
        snapshot.status == WorkbenchItemStatus.PENDING_WRITEBACK
        and target == WorkbenchItemStatus.HUMAN_REJECTED
    ):
        back = transition(snapshot, WorkbenchItemStatus.PENDING_HUMAN_REVIEW)
        return transition(back, WorkbenchItemStatus.HUMAN_REJECTED)
    if (
        snapshot.status == WorkbenchItemStatus.PENDING_WRITEBACK
        and target == WorkbenchItemStatus.AI_REJECTED
    ):
        cleared = transition(snapshot, WorkbenchItemStatus.MISSING_3_4)
        gen = start_generation(cleared, automatic=False)
        rev = submit_for_ai_review(gen)
        return apply_ai_review(rev, AIOutcome.REJECT)
    return transition(snapshot, target)


def apply_readback(
    snapshot: ItemStateSnapshot,
    outcome: ReadbackOutcome,
) -> ItemStateSnapshot:
    """Finalize as DONE on MATCHED or park at READBACK_FAILED on MISMATCH."""
    evaluated = replace(snapshot, readback_outcome=outcome)
    if outcome == ReadbackOutcome.MATCHED:
        return transition(evaluated, WorkbenchItemStatus.DONE)
    return transition(evaluated, WorkbenchItemStatus.READBACK_FAILED)
