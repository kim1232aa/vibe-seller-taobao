"""The stuck-item reset threshold must match the real worst-case runtime.

A reset that fires while a request still owns the item steals its work; one
that fires far too late leaves a merchant staring at a dead row. The threshold
is derived from the generation deadline and the review budget, so this test
pins that derivation rather than a magic number.
"""

from __future__ import annotations

import pytest

from app.main_3_4.ai_generator import AI_SLOT_DEADLINE_S
from app.main_3_4.concurrency import REVIEW_SLOT_CONCURRENCY
from app.main_3_4.qianniu_spec import MAX_MAIN_3_4_SLOTS
from app.main_3_4.vision_reviewer import REVIEW_DEADLINE_S
from app.routers.main_3_4_stuck import RESET_MIN_AGE_S

pytestmark = pytest.mark.unit


def test_reset_threshold_covers_the_longest_legitimate_run() -> None:
    review_rounds = -(-MAX_MAIN_3_4_SLOTS // REVIEW_SLOT_CONCURRENCY)
    worst_case = AI_SLOT_DEADLINE_S + review_rounds * REVIEW_DEADLINE_S

    assert RESET_MIN_AGE_S >= worst_case, (
        'a reset must never fire while a live request can still own the item'
    )
    # Derived as worst case + 300s headroom, then rounded up to a whole
    # minute so the web UI can show the same number.
    assert RESET_MIN_AGE_S <= worst_case + 300 + 60, (
        'a stuck row must not wait far longer than the work could have taken'
    )
    assert RESET_MIN_AGE_S % 60 == 0, (
        'the server bound must be a whole minute so the reset button can '
        'match it exactly'
    )


def test_reset_threshold_is_derived_not_inflated() -> None:
    # The old constant multiplied the generation deadline by the slot count,
    # assuming slots run one after another. Reviews are 2-wide, so that
    # overstated the bound by ~8 minutes and kept a dead row on screen.
    serial_assumption = int(AI_SLOT_DEADLINE_S * MAX_MAIN_3_4_SLOTS) + 300
    assert RESET_MIN_AGE_S < serial_assumption
