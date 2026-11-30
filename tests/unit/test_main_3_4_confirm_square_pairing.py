"""Review follows the selected aspect and slot of each candidate."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.main_3_4.slot_state import (
    SlotOccupancy,
    evaluate_human_confirm_completeness,
)

pytestmark = pytest.mark.unit


def _cand(slot: int, aspect: str, approved: bool) -> SimpleNamespace:
    return SimpleNamespace(
        slot_index=slot,
        target_aspect=aspect,
        image_path=f'/vibe/main_3_4/shop/item_{slot}.jpg',
        item_id='item-1',
        human_review={'decision': 'approve'} if approved else None,
        ai_review={'verdict': 'pass'},
        created_at='2026-11-29T00:00:00',
    )


def _sources_and_occupancy():
    sources = [f'https://img.alicdn.com/s{i}.jpg' for i in range(1, 5)]
    occupancy = [SlotOccupancy(i, True) for i in range(1, 5)] + [
        SlotOccupancy(5, False)
    ]
    return sources, occupancy


def test_approved_portrait_is_ready_without_generating_a_square():
    sources, occupancy = _sources_and_occupancy()
    # Slot 5 has only an approved 3:4 candidate; there is no 5th 1:1 source.
    ok, missing, _ = evaluate_human_confirm_completeness(
        sources, occupancy, [_cand(5, '3:4', True)]
    )
    assert ok is True
    assert missing == []


def test_single_square_is_ready_when_unrequested_portrait_slots_are_empty():
    sources, _ = _sources_and_occupancy()
    occupancy = [SlotOccupancy(i, False) for i in range(1, 6)]
    square = _cand(5, '1:1', True)
    ok, missing, approved = evaluate_human_confirm_completeness(sources, occupancy, [square])
    assert (ok, missing, approved) == (True, [], [square])


def test_extra_portrait_slot_with_matching_square_is_ready():
    sources, occupancy = _sources_and_occupancy()
    ok, missing, _ = evaluate_human_confirm_completeness(
        sources,
        occupancy,
        [_cand(5, '3:4', True), _cand(5, '1:1', True)],
    )
    assert ok is True
    assert missing == []


def test_square_only_supplement_still_ready():
    sources, occupancy = _sources_and_occupancy()
    ok, missing, _ = evaluate_human_confirm_completeness(
        sources, occupancy, [_cand(5, '1:1', True)]
    )
    assert ok is True
    assert missing == []