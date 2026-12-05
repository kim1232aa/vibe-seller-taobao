"""Per-slot occupancy parsing, candidate verdicts, and review completeness."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import json
from typing import Any

from app.main_3_4.ai_orchestration import resolve_candidate_generation_method
from app.main_3_4.slot_utils import (
    candidate_target_aspect,
    effective_slot_index,
    extract_source_url,
)
from app.main_3_4.state import (
    AIOutcome,
    HumanDecision,
    WorkbenchItemStatus,
)

MAX_SLOTS = 5


@dataclass(frozen=True)
class SlotOccupancy:
    """Observed occupancy of one Qianniu 3:4 slot (1..5)."""

    slot_index: int
    occupied: bool
    url: str | None = None
    width: int | None = None
    height: int | None = None
    raw_url: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            'slot_index': self.slot_index,
            'occupied': self.occupied,
            'url': self.url,
            'width': self.width,
            'height': self.height,
        }


def _parse_json_any(raw: Any) -> Any:
    if isinstance(raw, str):
        if not raw.strip():
            return None
        try:
            return json.loads(raw)
        except (ValueError, TypeError):
            return None
    return raw


def parse_slot_occupancy(
    raw_slot_occupancy: str | Sequence[Any] | None,
) -> list[SlotOccupancy] | None:
    """Normalize stored per-slot Qianniu occupancy into slots 1..5 or None.

    ``slot_occupancy`` is the single source of truth for per-slot Qianniu
    state. Returning ``None`` means occupancy is unknown (never scanned with
    per-slot DOM extraction), never "all 5 slots empty".
    """
    parsed = _parse_json_any(raw_slot_occupancy)
    if not isinstance(parsed, list) or not parsed:
        return None
    by_slot: dict[int, SlotOccupancy] = {}
    for entry in parsed:
        if not isinstance(entry, dict):
            continue
        idx = entry.get('slot_index')
        if (
            not isinstance(idx, int)
            or isinstance(idx, bool)
            or not 1 <= idx <= MAX_SLOTS
        ):
            continue
        occupied = bool(entry.get('occupied'))
        url = entry.get('url') or entry.get('src')
        clean_url = (
            str(url).strip() if isinstance(url, str) and url.strip() else None
        )
        w = entry.get('width')
        h = entry.get('height')
        by_slot[idx] = SlotOccupancy(
            slot_index=idx,
            occupied=occupied,
            url=clean_url if occupied else None,
            width=w if isinstance(w, int) and not isinstance(w, bool) else None,
            height=h
            if isinstance(h, int) and not isinstance(h, bool)
            else None,
        )
    if not by_slot:
        return None
    return [
        by_slot.get(i, SlotOccupancy(slot_index=i, occupied=False))
        for i in range(1, MAX_SLOTS + 1)
    ]


def parse_td3_slots_from_raw(
    raw_slots: Sequence[Any],
    *,
    strip_thumb_fn: Any,
    max_slots: int = MAX_SLOTS,
) -> list[SlotOccupancy]:
    """Normalize DOM-ordered ``td3_slots`` payload into 5 SlotOccupancy rows."""
    by_slot: dict[int, SlotOccupancy] = {}
    for pos, entry in enumerate(raw_slots, start=1):
        if not isinstance(entry, dict):
            continue
        raw_idx = entry.get('slot_index')
        slot_idx = (
            int(raw_idx)
            if isinstance(raw_idx, int)
            and not isinstance(raw_idx, bool)
            and 1 <= raw_idx <= max_slots
            else pos
        )
        if not 1 <= slot_idx <= max_slots:
            continue
        src = str(entry.get('src') or entry.get('url') or '').strip()
        is_occ = (
            bool(entry.get('occupied'))
            if 'occupied' in entry
            else bool(src) and not entry.get('is_empty')
        )
        if is_occ and src:
            w = entry.get('naturalWidth') or entry.get('width')
            h = entry.get('naturalHeight') or entry.get('height')
            by_slot[slot_idx] = SlotOccupancy(
                slot_index=slot_idx,
                occupied=True,
                url=strip_thumb_fn(src),
                width=int(w)
                if isinstance(w, int) and not isinstance(w, bool)
                else None,
                height=int(h)
                if isinstance(h, int) and not isinstance(h, bool)
                else None,
                raw_url=src,
            )
        else:
            by_slot[slot_idx] = SlotOccupancy(
                slot_index=slot_idx, occupied=False
            )
    return [
        by_slot.get(i, SlotOccupancy(slot_index=i, occupied=False))
        for i in range(1, max_slots + 1)
    ]


def target_empty_slots_for_generation(
    source_images: Sequence[Any],
    occupancy: Sequence[SlotOccupancy] | None,
    *,
    max_slots: int = MAX_SLOTS,
) -> list[int]:
    """Return 1-based slot indices that need generation.

    When *occupancy* is known, only slots that are empty on Qianniu AND have
    a corresponding ``source_images[slot - 1]`` are returned. When *occupancy*
    is ``None``, falls back to ``1..min(len(source_images), max_slots)``.
    """
    cap = min(len(source_images), max_slots, MAX_SLOTS)
    if cap <= 0:
        return []
    if occupancy is None:
        return list(range(1, cap + 1))

    occ_map = {s.slot_index: s.occupied for s in occupancy}
    return [slot for slot in range(1, cap + 1) if not occ_map.get(slot, False)]


def candidate_ai_verdict(candidate: Any) -> AIOutcome | None:
    """Extract AIOutcome from ``candidate.ai_review`` JSON, or None."""
    data = _parse_json_any(getattr(candidate, 'ai_review', None))
    if not isinstance(data, dict):
        return None
    verdict = data.get('verdict')
    if verdict in (
        AIOutcome.PASS.value,
        AIOutcome.REJECT.value,
        AIOutcome.NEEDS_HUMAN.value,
    ):
        return AIOutcome(verdict)
    return None


def candidate_human_decision(candidate: Any) -> HumanDecision | None:
    """Extract HumanDecision from ``candidate.human_review`` JSON, or None."""
    data = _parse_json_any(getattr(candidate, 'human_review', None))
    if not isinstance(data, dict):
        return None
    decision = data.get('decision')
    if decision in (
        HumanDecision.APPROVE.value,
        HumanDecision.REJECT.value,
    ):
        return HumanDecision(decision)
    return None


def has_human_ai_override(candidate: Any) -> bool:
    """True when a human explicitly overrode an AI vision rejection."""
    human = _parse_json_any(getattr(candidate, 'human_review', None))
    if not isinstance(human, dict):
        return False
    if (
        human.get('decision') != HumanDecision.APPROVE.value
        or human.get('override_ai_reject') is not True
    ):
        return False
    ai_data = _parse_json_any(getattr(candidate, 'ai_review', None))
    if isinstance(ai_data, dict):
        det = ai_data.get('deterministic')
        if isinstance(det, dict) and det.get('ok') is False:
            return False
    return True


def candidate_human_takeover(candidate: Any) -> dict[str, str] | None:
    human = _parse_json_any(getattr(candidate, 'human_review', None))
    takeover = human.get('takeover') if isinstance(human, dict) else None
    if isinstance(takeover, dict) and all(
        isinstance(takeover.get(key), str) and takeover[key]
        for key in ('by', 'at')
    ):
        return takeover
    return None


def can_approve_candidate(candidate: Any) -> bool:
    if has_human_ai_override(candidate):
        return True
    verdict = candidate_ai_verdict(candidate)
    if verdict is None and candidate_human_takeover(candidate):
        ai_data = _parse_json_any(getattr(candidate, 'ai_review', None))
        det = ai_data.get('deterministic') if isinstance(ai_data, dict) else None
        return not (isinstance(det, dict) and det.get('ok') is False)
    if resolve_candidate_generation_method(candidate) == 'ai':
        return verdict in (AIOutcome.PASS, AIOutcome.NEEDS_HUMAN)
    return verdict is not AIOutcome.REJECT


def is_candidate_human_approved(candidate: Any) -> bool:
    return candidate_human_decision(
        candidate
    ) is HumanDecision.APPROVE and can_approve_candidate(candidate)


def _has_candidate_review(candidate: Any) -> bool:
    return getattr(candidate, 'ai_review', None) is not None or (
        getattr(candidate, 'human_review', None) is not None
        and (
            candidate_human_takeover(candidate) is None
            or candidate_human_decision(candidate) is not None
        )
    )


def select_active_candidates_by_slot(
    candidates: Sequence[Any],
) -> list[Any]:
    """Keep the newest candidate per ``(slot_index, target_aspect)``.

    For retries on the same slot and aspect, the latest candidate (by
    ``created_at``, tie-broken by sequence position) wins. Both ``3:4`` and
    ``1:1`` candidates for the same slot stay active simultaneously.
    """
    latest_by_key: dict[
        tuple[int | None, str], tuple[tuple[str, int], Any]
    ] = {}
    for pos, cand in enumerate(candidates):
        key = (effective_slot_index(cand), candidate_target_aspect(cand))
        rank = (str(getattr(cand, 'created_at', '') or ''), pos)
        prev = latest_by_key.get(key)
        if prev is None or rank >= prev[0]:
            latest_by_key[key] = (rank, cand)

    slotted_times = [
        str(getattr(pair[1], 'created_at', '') or '')
        for key, pair in latest_by_key.items()
        if key[0] is not None
    ]
    if slotted_times:
        for key in [k for k in latest_by_key if k[0] is None]:
            unslotted = latest_by_key[key][1]
            unslotted_time = str(getattr(unslotted, 'created_at', '') or '')
            is_reviewed = _has_candidate_review(unslotted)
            if is_reviewed and unslotted_time < max(slotted_times):
                del latest_by_key[key]

    ordered = [pair[1] for pair in latest_by_key.values()]
    ordered.sort(
        key=lambda c: (
            effective_slot_index(c) is None,
            effective_slot_index(c) or (MAX_SLOTS + 1),
            0 if candidate_target_aspect(c) == '3:4' else 1,
            str(getattr(c, 'created_at', '') or ''),
        )
    )
    return ordered


def compute_human_review_item_outcome(
    decision: str,
    note: str,
    sources: Sequence[Any],
    occupancy: Sequence[SlotOccupancy] | None,
    active_candidates: Sequence[Any],
) -> tuple[str, str | None]:
    """Compute ``(item_status, last_error)`` after updating per-slot human_review."""
    if decision == 'approve':
        all_confirmed, missing_slots, _ = evaluate_human_confirm_completeness(
            sources, occupancy, active_candidates
        )
        if all_confirmed:
            return WorkbenchItemStatus.PENDING_WRITEBACK.value, None
        missing_str = ', '.join(f'#{s}' for s in missing_slots)
        return (
            WorkbenchItemStatus.PENDING_HUMAN_REVIEW.value,
            f'还差格位未确认: {missing_str}',
        )

    all_rejected = bool(active_candidates) and all(
        candidate_human_decision(c) is HumanDecision.REJECT
        for c in active_candidates
    )
    if all_rejected:
        return (
            WorkbenchItemStatus.HUMAN_REJECTED.value,
            note or 'Rejected during human review',
        )
    rej_labels = [
        f'#{effective_slot_index(c)}'
        if effective_slot_index(c) is not None
        else str(getattr(c, 'candidate_id', ''))
        for c in active_candidates
        if candidate_human_decision(c) is HumanDecision.REJECT
    ]
    suffix = f' ({note})' if note else ''
    return (
        WorkbenchItemStatus.PENDING_HUMAN_REVIEW.value,
        f'已退回格位: {", ".join(rej_labels)}{suffix}',
    )


def select_primary_candidate(active_candidates: Sequence[Any]) -> Any | None:
    """Pick the 1st unconfirmed candidate in slot order (else the 1st one)."""
    if not active_candidates:
        return None
    for cand in active_candidates:
        if not is_candidate_human_approved(cand):
            return cand
    return active_candidates[0]


def evaluate_human_confirm_completeness(
    source_images: Sequence[Any],
    occupancy: Sequence[SlotOccupancy] | None,
    active_candidates: Sequence[Any],
) -> tuple[bool, list[int], list[Any]]:
    """Evaluate the current candidate set for its requested slots and aspects.

    Returns ``(all_confirmed, missing_slots, approved_candidates_sorted)``.
    """
    targets = reviewable_candidates(source_images, occupancy, active_candidates)
    approved = [c for c in targets if is_candidate_human_approved(c)]
    missing = {
        slot
        for c in targets
        if not is_candidate_human_approved(c)
        and (slot := effective_slot_index(c)) is not None
    }
    if not targets or any(effective_slot_index(c) is None for c in targets):
        empty = target_empty_slots_for_generation(source_images, occupancy)
        if not targets or len(empty) > 1:
            return (
                False,
                empty,
                [c for c in approved if effective_slot_index(c) is not None],
            )
    return len(approved) == len(targets), sorted(missing), approved


def reviewable_candidates(
    source_images: Sequence[Any],
    occupancy: Sequence[SlotOccupancy] | None,
    active_candidates: Sequence[Any],
) -> list[Any]:
    occupied_portraits = {
        row.slot_index for row in occupancy or () if row.occupied
    }
    result = []
    for candidate in active_candidates:
        slot = effective_slot_index(candidate)
        if slot is not None:
            if candidate_target_aspect(candidate) == '1:1':
                if slot <= len(source_images) and extract_source_url(
                    source_images[slot - 1]
                ):
                    continue
            elif slot in occupied_portraits:
                continue
        result.append(candidate)
    return result


def build_reusable_candidates_by_slot(
    all_rows: Sequence[Any],
    planned_slots: set[int],
    *,
    allow_retry: bool,
    target_slots: Sequence[int] | None,
) -> tuple[dict[int, Any], int, int]:
    """Return reusable non-rejected candidates by slot + unreviewed counts."""
    if allow_retry or target_slots is not None:
        return {}, 0, 0
    active = [
        c
        for c in select_active_candidates_by_slot(all_rows)
        if candidate_target_aspect(c) != '1:1'
    ]
    reusable: dict[int, Any] = {}
    for cand in active:
        slot = effective_slot_index(cand)
        if slot is None or slot not in planned_slots:
            continue
        if candidate_ai_verdict(cand) is AIOutcome.REJECT:
            continue
        if candidate_human_decision(cand) is HumanDecision.REJECT:
            continue
        reusable[slot] = cand

    reviewed_times = [
        r.created_at
        for r in all_rows
        if _has_candidate_review(r)
    ]
    latest_reviewed = max(reviewed_times) if reviewed_times else None
    unreviewed = [
        r
        for r in all_rows
        if not _has_candidate_review(r)
        and (latest_reviewed is None or r.created_at > latest_reviewed)
    ]
    unmatched = sum(
        1 for r in unreviewed if effective_slot_index(r) not in planned_slots
    )
    return reusable, len(unreviewed), unmatched
