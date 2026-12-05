"""Periodic sweep for reviews parked in AI_REVIEWING.

Boot recovery plus the background resume covers a restart. A live process can
still park an item: a review that dies mid-flight leaves it in
``ai_reviewing`` with no job owning it. This sweep finishes those, using the
15-minute age floor and the per-item claim so a live review is not taken
over.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import logging

from app.database import async_session
from app.main_3_4.resume_review import resume_parked_reviews
from app.main_3_4.review import run_ai_review
from app.main_3_4.wiring import get_vision_reviewer

logger = logging.getLogger(__name__)

# Longest a live review can legitimately hold an item (5 slots x 150s) plus
# headroom, so the sweep never steals a running review.
PARKED_REVIEW_MIN_AGE_S = 15 * 60


async def sweep_parked_main_3_4_reviews() -> int:
    """Finish parked reviews older than the age floor; return how many moved."""
    reviewer = get_vision_reviewer()
    if reviewer is None:
        return 0
    cutoff = datetime.now(UTC) - timedelta(seconds=PARKED_REVIEW_MIN_AGE_S)
    async with async_session() as db:
        resumed = await resume_parked_reviews(
            db,
            review=lambda path, **kw: run_ai_review(
                path, reviewer=reviewer, **kw
            ),
            older_than=cutoff,
        )
    if resumed:
        logger.info(
            'main_3_4 sweep: finished %d parked review(s)', len(resumed)
        )
    return len(resumed)
