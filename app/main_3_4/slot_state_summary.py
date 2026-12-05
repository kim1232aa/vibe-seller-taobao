"""Scan normalization, slot failure formatting, and 5-slot state builders."""

from __future__ import annotations

from collections.abc import Sequence
import json
from typing import Any

from app.main_3_4.slot_state_candidates import (
    MAX_SLOTS,
    SlotOccupancy,
    parse_slot_occupancy,
)
from app.main_3_4.slot_utils import (
    candidate_ref_url,
    candidate_target_aspect,
    effective_slot_index,
    extract_source_url,
)
from app.main_3_4.state import WorkbenchItemStatus


def format_slot_failures_error(
    prefix: str,
    *,
    produced: int,
    attempted: int,
    failures: Sequence[Any],
) -> str:
    """Format per-slot generation failures into a readable status summary."""
    details = '; '.join(
        f'slot {f.slot_index} (source[{f.source_index}]): '
        f'{f.reason.value}: {f.detail}'
        for f in failures
    )
    return f'{prefix} ({produced}/{attempted} produced): {details}'


def normalize_scan_entry(
    entry: Any,
    *,
    count_valid_3_4_fn: Any,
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
        # Mirror the occupancy branch: DONE only when every slot holds a
        # verified portrait — a single valid 3:4 image is not "complete".
        status = (
            WorkbenchItemStatus.DONE.value
            if count_valid_3_4_fn(cur_list) >= MAX_SLOTS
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
    sq_cand_by_slot: dict[int, Any] = {}
    unslotted_cands: list[Any] = []
    for cand in active_candidates:
        slot = effective_slot_index(cand)
        if candidate_target_aspect(cand) == '1:1':
            if slot is not None:
                sq_cand_by_slot[slot] = cand
            continue
        if slot is not None:
            cand_by_slot[slot] = cand
        else:
            unslotted_cands.append(cand)

    def _slot_row(
        slot_index: int,
        state: str,
        *,
        qn_url: str | None = None,
        cand: Any = None,
        sq_cand: Any = None,
        src_url: str | None = None,
    ) -> dict[str, Any]:
        return {
            'slot_index': slot_index,
            'qianniu_image_url': qn_url,
            'candidate': cand,
            'square_candidate': sq_cand,
            'state': state,
            'source_image_url': src_url,
            'retry_count': (
                int(getattr(cand, 'retry_count', 0) or 0) if cand else 0
            ),
        }

    slots: list[dict[str, Any]] = []
    for slot_index in range(1, MAX_SLOTS + 1):
        source_url = (
            extract_source_url(source_images[slot_index - 1])
            if slot_index <= len(source_images)
            else None
        )
        occ = occ_by_slot.get(slot_index)
        cand = cand_by_slot.get(slot_index)
        sq_cand = sq_cand_by_slot.get(slot_index)
        if cand is None and slot_index == 1 and unslotted_cands:
            cand = unslotted_cands[0]

        if occ is not None and occ.occupied:
            slots.append(
                _slot_row(
                    slot_index,
                    'filled_on_qianniu',
                    qn_url=occ.url,
                    cand=cand,
                    sq_cand=sq_cand,
                    src_url=source_url,
                )
            )
        elif (
            occupancy is None
            and cand is None
            and slot_index <= len(legacy_3_4_urls)
        ):
            slots.append(
                _slot_row(
                    slot_index,
                    'filled_on_qianniu',
                    qn_url=legacy_3_4_urls[slot_index - 1],
                    sq_cand=sq_cand,
                    src_url=source_url,
                )
            )
        elif cand is not None:
            slots.append(
                _slot_row(
                    slot_index,
                    'candidate',
                    cand=cand,
                    sq_cand=sq_cand,
                    src_url=source_url or candidate_ref_url(cand),
                )
            )
        elif source_url is not None:
            slots.append(
                _slot_row(
                    slot_index, 'empty', sq_cand=sq_cand, src_url=source_url
                )
            )
        else:
            slots.append(_slot_row(slot_index, 'no_source', sq_cand=sq_cand))
    return slots
