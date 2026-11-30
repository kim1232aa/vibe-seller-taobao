"""A slot with no matching 1:1 source can be filled on purpose.

The default path never pads a slot that has no ``source_images[slot-1]``
(``test_fewer_sources_than_5_never_pads_missing_slots`` pins that). This
file covers the explicit exception: the caller names the slot AND the
source slot to borrow as the reference image, so 4 source images can fill
slot 5 using, say, the photo from slot 1.

Policy: borrowing is never inferred. Without an explicit
``borrow_source_slot`` the planner behaves exactly as before.
"""

from __future__ import annotations

import pytest

from app.main_3_4.slot_state import (
    SlotOccupancy,
    plan_generation_slots,
)


def _occupied(flags):
    return [
        SlotOccupancy(slot_index=i, occupied=flag)
        for i, flag in enumerate(flags, start=1)
    ]


_SOURCES_4 = ['s1', 's2', 's3', 's4']
_ALL_EMPTY = _occupied([False] * 5)


def test_without_borrow_the_planner_still_refuses_a_sourceless_slot():
    with pytest.raises(ValueError, match='no corresponding 1:1 source'):
        plan_generation_slots(
            _SOURCES_4, _ALL_EMPTY, max_candidates=5, target_slots=[5]
        )


def test_borrow_source_slot_lets_an_explicit_slot_be_planned():
    assert plan_generation_slots(
        _SOURCES_4,
        _ALL_EMPTY,
        max_candidates=5,
        target_slots=[5],
        borrow_source_slot=1,
    ) == [5]


def test_borrow_must_name_a_slot_that_has_a_source_image():
    with pytest.raises(ValueError, match='borrow_source_slot'):
        plan_generation_slots(
            _SOURCES_4,
            _ALL_EMPTY,
            max_candidates=5,
            target_slots=[5],
            borrow_source_slot=5,
        )


def test_borrow_is_refused_when_the_target_slot_has_its_own_source():
    # Slot 2 can already use source_images[1]; borrowing would silently
    # swap the product photo, so it is a request error, not a fallback.
    with pytest.raises(ValueError, match='already has its own source'):
        plan_generation_slots(
            _SOURCES_4,
            _ALL_EMPTY,
            max_candidates=5,
            target_slots=[2],
            borrow_source_slot=1,
        )


def test_borrow_requires_explicit_target_slots():
    # Never let borrowing widen an implicit "fill everything empty" run.
    with pytest.raises(ValueError, match='explicit target slots'):
        plan_generation_slots(
            _SOURCES_4,
            _ALL_EMPTY,
            max_candidates=5,
            target_slots=None,
            borrow_source_slot=1,
        )


def test_a_filled_target_slot_is_still_refused_even_when_borrowing():
    occupied = _occupied([True, True, True, True, False])
    assert plan_generation_slots(
        _SOURCES_4,
        occupied,
        max_candidates=5,
        target_slots=[5],
        borrow_source_slot=2,
    ) == [5]
    with pytest.raises(ValueError, match='already filled on Qianniu'):
        plan_generation_slots(
            _SOURCES_4,
            occupied,
            max_candidates=5,
            target_slots=[3],
            borrow_source_slot=2,
        )
