"""Pure per-slot occupancy, candidate ordering, and status aggregation."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import json
from typing import Any

from app.main_3_4.slot_utils import effective_slot_index, extract_source_url
from app.main_3_4.state import (
    AIOutcome,
    HumanDecision,
    WorkbenchItemStatus,
    aggregate_item_ai_status as aggregate_item_ai_status,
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


def is_candidate_human_approved(candidate: Any) -> bool:
    """True only when explicitly human-approved and not AI-rejected."""
    return (
        candidate_human_decision(candidate) is HumanDecision.APPROVE
        and candidate_ai_verdict(candidate) is not AIOutcome.REJECT
    )


def select_active_candidates_by_slot(
    candidates: Sequence[Any],
) -> list[Any]:
    """Keep the newest candidate per slot, sorted ascending by ``slot_index``.

    For retries on the same slot, the latest candidate (by ``created_at``,
    tie-broken by sequence position) wins. Unparsed legacy candidates
    (``slot_index is None``) collapse to their newest entry at the end,
    except when superseded by a newer slotted generation/retry after they
    were already reviewed.
    """
    latest_by_key: dict[int | None, tuple[tuple[str, int], Any]] = {}
    for pos, cand in enumerate(candidates):
        key = effective_slot_index(cand)
        rank = (str(getattr(cand, 'created_at', '') or ''), pos)
        prev = latest_by_key.get(key)
        if prev is None or rank >= prev[0]:
            latest_by_key[key] = (rank, cand)

    slotted_times = [
        str(getattr(pair[1], 'created_at', '') or '')
        for key, pair in latest_by_key.items()
        if key is not None
    ]
    if None in latest_by_key and slotted_times:
        unslotted = latest_by_key[None][1]
        unslotted_time = str(getattr(unslotted, 'created_at', '') or '')
        is_reviewed = (
            getattr(unslotted, 'ai_review', None) is not None
            or getattr(unslotted, 'human_review', None) is not None
        )
        if is_reviewed and unslotted_time < max(slotted_times):
            del latest_by_key[None]

    ordered = [pair[1] for pair in latest_by_key.values()]
    ordered.sort(
        key=lambda c: (
            effective_slot_index(c) is None,
            effective_slot_index(c) or (MAX_SLOTS + 1),
            str(getattr(c, 'created_at', '') or ''),
        )
    )
    return ordered


def plan_generation_slots(
    raw_sources: Sequence[Any],
    occupancy: Sequence[SlotOccupancy] | None,
    *,
    max_candidates: int,
    target_slots: Sequence[int] | None,
) -> list[int]:
    """Compute sorted target slot indices (1..5), validating explicit subsets."""
    if target_slots is None:
        return target_empty_slots_for_generation(
            raw_sources, occupancy, max_slots=max_candidates
        )
    occ_map = (
        {s.slot_index: s.occupied for s in occupancy}
        if occupancy is not None
        else {}
    )
    planned: list[int] = []
    for raw_slot in target_slots:
        if not 1 <= raw_slot <= MAX_SLOTS:
            raise ValueError(
                f'target slot {raw_slot} out of range 1..{MAX_SLOTS}'
            )
        if occ_map.get(raw_slot, False):
            raise ValueError(f'Slot {raw_slot} is already filled on Qianniu')
        if raw_slot > len(raw_sources):
            raise ValueError(
                f'Slot {raw_slot} has no corresponding 1:1 source image'
            )
        if raw_slot not in planned:
            planned.append(raw_slot)
    planned.sort()
    return planned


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


def normalize_scan_entry(
    entry: Any,
    *,
    has_valid_3_4_fn: Any,
) -> tuple[str, str, list[Any], list[Any], str | None, str]:
    """Normalize a ScannedWorkbenchItem or ScanItemInput for DB upsert."""
    item_id = entry.item_id.strip()
    if not item_id:
        raise ValueError('item_id cannot be blank')
    if hasattr(entry, 'empty_slot_count') and hasattr(entry, 'status'):
        cur_list = [img.to_dict() for img in entry.current_3_4_images]
        occ_json = (
            json.dumps(
                [s.to_dict() for s in entry.slot_occupancy],
                ensure_ascii=False,
            )
            if getattr(entry, 'slot_occupancy', None)
            else None
        )
        return (
            item_id,
            entry.title,
            list(entry.source_images),
            cur_list,
            occ_json,
            entry.status,
        )

    occ = parse_slot_occupancy(getattr(entry, 'slot_occupancy', None))
    if occ is not None:
        occ_json = json.dumps([s.to_dict() for s in occ], ensure_ascii=False)
        cur_list = [
            {
                'url': s.url,
                'slot_index': s.slot_index,
                **({'width': s.width} if s.width is not None else {}),
                **({'height': s.height} if s.height is not None else {}),
            }
            for s in occ
            if s.occupied and s.url
        ]
        filled = sum(1 for s in occ if s.occupied)
        status = (
            WorkbenchItemStatus.DONE.value
            if filled >= MAX_SLOTS
            else WorkbenchItemStatus.MISSING_3_4.value
        )
    else:
        occ_json = None
        cur_list = list(entry.current_3_4_images)
        status = (
            WorkbenchItemStatus.DONE.value
            if has_valid_3_4_fn(cur_list)
            else WorkbenchItemStatus.MISSING_3_4.value
        )
    return (
        item_id,
        entry.title,
        list(entry.source_images),
        cur_list,
        occ_json,
        status,
    )


def validate_explicit_retry_slots(
    raw_slots: Sequence[int],
    sources: Sequence[Any],
    occupancy: Sequence[SlotOccupancy] | None,
) -> list[int]:
    """Validate explicit 1..5 retry slot indices against occupancy and sources."""
    occ_map = (
        {s.slot_index: s.occupied for s in occupancy}
        if occupancy is not None
        else {}
    )
    validated: list[int] = []
    for raw_slot in raw_slots:
        if not 1 <= raw_slot <= MAX_SLOTS:
            raise ValueError(
                f'Invalid slot_index: {raw_slot} (must be 1..{MAX_SLOTS})'
            )
        if occ_map.get(raw_slot, False):
            raise ValueError(f'Slot #{raw_slot} is already filled on Qianniu')
        if raw_slot > len(sources):
            raise ValueError(
                f'Slot #{raw_slot} has no corresponding source image'
            )
        if raw_slot not in validated:
            validated.append(raw_slot)
    return validated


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
        s is not None and 1 <= s <= len(sources) and not occ_map.get(s, False)
        for s in rej_slots
    ):
        return sorted({int(s) for s in rej_slots if s is not None})
    return None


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
    """Evaluate whether every required empty slot has a human-approved candidate.

    Returns ``(all_confirmed, missing_slots, approved_candidates_sorted)``.
    """
    required_slots = target_empty_slots_for_generation(source_images, occupancy)
    if required_slots:
        approved_by_slot: dict[int, Any] = {}
        for cand in active_candidates:
            slot = effective_slot_index(cand)
            if slot is not None and is_candidate_human_approved(cand):
                approved_by_slot[slot] = cand
        # Legacy single-candidate fallback: when 1 source image exists and
        # only a manually attached unslotted candidate exists.
        if (
            not approved_by_slot
            and len(required_slots) == 1
            and len(active_candidates) == 1
            and effective_slot_index(active_candidates[0]) is None
            and is_candidate_human_approved(active_candidates[0])
        ):
            return True, [], [active_candidates[0]]
        missing = [s for s in required_slots if s not in approved_by_slot]
        approved = [
            approved_by_slot[s] for s in required_slots if s in approved_by_slot
        ]
        return len(missing) == 0, missing, approved

    # Legacy manual-attach item with 0 source_images: require all active
    # candidates to be approved.
    approved = [c for c in active_candidates if is_candidate_human_approved(c)]
    all_ok = bool(active_candidates) and len(approved) == len(active_candidates)
    return all_ok, [], approved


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
    active = select_active_candidates_by_slot(all_rows)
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
        if r.ai_review is not None or r.human_review is not None
    ]
    latest_reviewed = max(reviewed_times) if reviewed_times else None
    unreviewed = [
        r
        for r in all_rows
        if r.ai_review is None
        and r.human_review is None
        and (latest_reviewed is None or r.created_at > latest_reviewed)
    ]
    unmatched = sum(
        1 for r in unreviewed if effective_slot_index(r) not in planned_slots
    )
    return reusable, len(unreviewed), unmatched


def build_raw_slot_states(
    source_images: Sequence[Any],
    occupancy: Sequence[SlotOccupancy] | None,
    current_3_4_images: Sequence[Any],
    active_candidates: Sequence[Any],
) -> list[dict[str, Any]]:
    """Build the 5-slot state descriptors (slots 1..5) for UI & API."""
    occ_by_slot: dict[int, SlotOccupancy] = (
        {s.slot_index: s for s in occupancy} if occupancy is not None else {}
    )
    legacy_3_4_urls: list[str] = []
    if occupancy is None:
        for entry in current_3_4_images:
            url = extract_source_url(entry)
            if url:
                legacy_3_4_urls.append(url)

    cand_by_slot: dict[int, Any] = {}
    unslotted_cands: list[Any] = []
    for cand in active_candidates:
        slot = effective_slot_index(cand)
        if slot is not None:
            cand_by_slot[slot] = cand
        else:
            unslotted_cands.append(cand)

    slots: list[dict[str, Any]] = []
    for slot_index in range(1, MAX_SLOTS + 1):
        source_url = (
            extract_source_url(source_images[slot_index - 1])
            if slot_index <= len(source_images)
            else None
        )
        occ = occ_by_slot.get(slot_index)
        cand = cand_by_slot.get(slot_index)
        if cand is None and slot_index == 1 and unslotted_cands:
            cand = unslotted_cands[0]

        if occ is not None and occ.occupied:
            slots.append({
                'slot_index': slot_index,
                'qianniu_image_url': occ.url,
                'candidate': cand,
                'state': 'filled_on_qianniu',
                'source_image_url': source_url,
                'retry_count': int(getattr(cand, 'retry_count', 0) or 0)
                if cand is not None
                else 0,
            })
        elif (
            occupancy is None
            and cand is None
            and slot_index <= len(legacy_3_4_urls)
        ):
            slots.append({
                'slot_index': slot_index,
                'qianniu_image_url': legacy_3_4_urls[slot_index - 1],
                'candidate': None,
                'state': 'filled_on_qianniu',
                'source_image_url': source_url,
                'retry_count': 0,
            })
        elif cand is not None:
            slots.append({
                'slot_index': slot_index,
                'qianniu_image_url': None,
                'candidate': cand,
                'state': 'candidate',
                'source_image_url': source_url,
                'retry_count': int(getattr(cand, 'retry_count', 0) or 0),
            })
        elif source_url is not None:
            slots.append({
                'slot_index': slot_index,
                'qianniu_image_url': None,
                'candidate': None,
                'state': 'empty',
                'source_image_url': source_url,
                'retry_count': 0,
            })
        else:
            slots.append({
                'slot_index': slot_index,
                'qianniu_image_url': None,
                'candidate': None,
                'state': 'no_source',
                'source_image_url': None,
                'retry_count': 0,
            })
    return slots
