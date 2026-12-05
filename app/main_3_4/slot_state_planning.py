"""Per-slot generation planning and retry slot validation."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from app.main_3_4.slot_state_candidates import (
    MAX_SLOTS,
    SlotOccupancy,
    candidate_ai_verdict,
    candidate_human_decision,
    target_empty_slots_for_generation,
)
from app.main_3_4.slot_utils import (
    effective_slot_index,
    extract_borrowed_sources_by_slot,
)
from app.main_3_4.state import (
    AIOutcome,
    HumanDecision,
    WorkbenchItemStatus,
)


def _validate_explicit_slots(
    raw_slots: Sequence[int],
    raw_sources: Sequence[Any],
    occupancy: Sequence[SlotOccupancy] | None,
    *,
    borrow_source_slot: int | None,
    inherited_borrow_sources: Mapping[int, int] | None,
    reference_slots: Sequence[int] | None = None,
    target_aspect: str = '3:4',
    retry_labels: bool,
) -> list[int]:
    if target_aspect not in ('3:4', '1:1'):
        raise ValueError(f'Unsupported target_aspect: {target_aspect!r}')
    if borrow_source_slot is not None and reference_slots is not None:
        raise ValueError(
            'Use either borrow_source_slot or reference_slots, not both'
        )
    if reference_slots is not None:
        if not raw_slots:
            raise ValueError('reference_slots requires explicit target slots')
        if not reference_slots:
            raise ValueError('reference_slots cannot be empty')
        for ref_slot in reference_slots:
            if isinstance(ref_slot, bool) or not 1 <= ref_slot <= len(
                raw_sources
            ):
                raise ValueError(
                    f'reference_slots entry {ref_slot} has no 1:1 source '
                    f'image (available 1..{len(raw_sources)})'
                )
    if borrow_source_slot is not None:
        if not raw_slots:
            raise ValueError(
                'borrow_source_slot requires explicit target slots'
            )
        if isinstance(
            borrow_source_slot, bool
        ) or not 1 <= borrow_source_slot <= len(raw_sources):
            raise ValueError(
                f'borrow_source_slot {borrow_source_slot} has no 1:1 source '
                f'image (available 1..{len(raw_sources)})'
            )
    occ_map = (
        {s.slot_index: s.occupied for s in occupancy}
        if occupancy is not None
        else {}
    )
    prefix = '#' if retry_labels else ''
    validated: list[int] = []
    for raw_slot in raw_slots:
        if isinstance(raw_slot, bool) or not 1 <= raw_slot <= MAX_SLOTS:
            msg = (
                f'Invalid slot_index: {raw_slot} (must be 1..{MAX_SLOTS})'
                if retry_labels
                else f'target slot {raw_slot} out of range 1..{MAX_SLOTS}'
            )
            raise ValueError(msg)
        if target_aspect == '1:1':
            if raw_slot <= len(raw_sources):
                raise ValueError(
                    f'Slot {prefix}{raw_slot} already has a 1:1 source image'
                )
            if borrow_source_slot is None and reference_slots is None:
                inherited = (inherited_borrow_sources or {}).get(raw_slot)
                if type(inherited) is not int or not 1 <= inherited <= len(
                    raw_sources
                ):
                    raise ValueError(
                        f'Slot {prefix}{raw_slot} has no 1:1 reference images'
                    )
        else:
            if occ_map.get(raw_slot, False):
                raise ValueError(
                    f'Slot {prefix}{raw_slot} is already filled on Qianniu'
                )
            if borrow_source_slot is None and reference_slots is None:
                if raw_slot > len(raw_sources):
                    inherited = (inherited_borrow_sources or {}).get(raw_slot)
                    if (
                        inherited is None
                        or isinstance(inherited, bool)
                        or not 1 <= inherited <= len(raw_sources)
                    ):
                        noun = (
                            'source image'
                            if retry_labels
                            else '1:1 source image'
                        )
                        raise ValueError(
                            f'Slot {prefix}{raw_slot} has no corresponding '
                            f'{noun}'
                        )
            elif borrow_source_slot is not None and raw_slot <= len(
                raw_sources
            ):
                raise ValueError(
                    f'Slot {prefix}{raw_slot} already has its own source '
                    'image; omit borrow_source_slot'
                )
        if raw_slot not in validated:
            validated.append(raw_slot)
    return validated


def plan_generation_slots(
    raw_sources: Sequence[Any],
    occupancy: Sequence[SlotOccupancy] | None,
    *,
    max_candidates: int,
    target_slots: Sequence[int] | None,
    borrow_source_slot: int | None = None,
    inherited_borrow_sources: Mapping[int, int] | None = None,
    reference_slots: Sequence[int] | None = None,
    slot_reference_slots: Mapping[int, Sequence[int]] | None = None,
    target_aspect: str = '3:4',
) -> list[int]:
    """Compute sorted target slot indices (1..5), validating explicit subsets."""
    if target_slots is None:
        if borrow_source_slot is not None:
            raise ValueError(
                'borrow_source_slot requires explicit target slots'
            )
        if reference_slots is not None:
            raise ValueError('reference_slots requires explicit target slots')
        if target_aspect == '1:1':
            raise ValueError('target_aspect=1:1 requires explicit target slots')
        return target_empty_slots_for_generation(
            raw_sources, occupancy, max_slots=max_candidates
        )
    if slot_reference_slots:
        planned = []
        for slot in sorted(set(target_slots)):
            refs = slot_reference_slots.get(slot, reference_slots)
            planned.extend(
                _validate_explicit_slots(
                    [slot],
                    raw_sources,
                    occupancy,
                    borrow_source_slot=borrow_source_slot if not refs else None,
                    inherited_borrow_sources=inherited_borrow_sources,
                    reference_slots=refs,
                    target_aspect=target_aspect,
                    retry_labels=False,
                )
            )
        return planned
    planned = _validate_explicit_slots(
        target_slots,
        raw_sources,
        occupancy,
        borrow_source_slot=borrow_source_slot,
        inherited_borrow_sources=inherited_borrow_sources,
        reference_slots=reference_slots,
        target_aspect=target_aspect,
        retry_labels=False,
    )
    planned.sort()
    return planned


def validate_explicit_retry_slots(
    raw_slots: Sequence[int],
    sources: Sequence[Any],
    occupancy: Sequence[SlotOccupancy] | None,
    *,
    borrow_source_slot: int | None = None,
    inherited_borrow_sources: Mapping[int, int] | None = None,
    reference_slots: Sequence[int] | None = None,
    target_aspect: str = '3:4',
) -> list[int]:
    """Validate explicit 1..5 retry slot indices against occupancy and sources."""
    return _validate_explicit_slots(
        raw_slots,
        sources,
        occupancy,
        borrow_source_slot=borrow_source_slot,
        inherited_borrow_sources=inherited_borrow_sources,
        reference_slots=reference_slots,
        target_aspect=target_aspect,
        retry_labels=True,
    )


def missing_unfilled_slots_for_resume(
    sources: Sequence[Any],
    occupancy: Sequence[SlotOccupancy] | None,
    active_candidates: Sequence[Any],
) -> list[int]:
    """Return empty Qianniu slots with source images that still lack a candidate."""
    required = target_empty_slots_for_generation(sources, occupancy)
    done = {
        effective_slot_index(c)
        for c in active_candidates
        if effective_slot_index(c) is not None
    }
    return [s for s in required if s not in done]


def resolve_retry_next_snapshot(
    snap: Any,
    *,
    automatic: bool,
    explicit_subset: bool,
    has_human_rejected: bool,
) -> Any:
    """Validate and compute the next GENERATING snapshot for POST /retry."""
    from app.main_3_4.state import (  # noqa: PLC0415
        StateTransitionError,
        start_generation,
    )

    if snap.status == WorkbenchItemStatus.AI_REJECTED:
        return start_generation(snap, automatic=automatic)
    if not automatic and snap.status in (
        WorkbenchItemStatus.HUMAN_REJECTED,
        WorkbenchItemStatus.SKIPPED,
    ):
        return start_generation(snap, automatic=False)
    if (
        not automatic
        and snap.status == WorkbenchItemStatus.PENDING_HUMAN_REVIEW
        and (explicit_subset or has_human_rejected)
    ):
        return start_generation(snap, automatic=False)
    if (
        not automatic
        and explicit_subset
        and snap.status
        in (
            WorkbenchItemStatus.UNSCANNED,
            WorkbenchItemStatus.MISSING_3_4,
        )
    ):
        return start_generation(snap, automatic=False)
    raise StateTransitionError(
        f'Retry not allowed from status {snap.status.value}'
    )


def infer_implicit_retry_slots(
    item_status: str,
    sources: Sequence[Any],
    occupancy: Sequence[SlotOccupancy] | None,
    active_candidates: Sequence[Any],
) -> list[int] | None:
    """Infer rejected-only slot subset when /retry omits explicit targets."""
    if item_status == WorkbenchItemStatus.AI_REJECTED.value:
        rejected = [
            c
            for c in active_candidates
            if candidate_ai_verdict(c) is AIOutcome.REJECT
        ]
    elif item_status in (
        WorkbenchItemStatus.HUMAN_REJECTED.value,
        WorkbenchItemStatus.PENDING_HUMAN_REVIEW.value,
    ):
        rejected = [
            c
            for c in active_candidates
            if candidate_human_decision(c) is HumanDecision.REJECT
        ]
    else:
        return None
    if not rejected:
        return None
    occ_map = (
        {s.slot_index: s.occupied for s in occupancy}
        if occupancy is not None
        else {}
    )
    rej_slots = [effective_slot_index(c) for c in rejected]
    if all(
        s is not None
        and not occ_map.get(s, False)
        and (
            1 <= s <= len(sources)
            or bool(extract_borrowed_sources_by_slot([cand], sources))
        )
        for cand, s in zip(rejected, rej_slots, strict=True)
    ):
        return sorted({int(s) for s in rej_slots if s is not None})
    return None
