"""Reset endpoint for 3:4 items stuck in GENERATING / AI_REVIEWING.

Split out of ``main_3_4_actions`` to keep that module under the 800-line
limit; it is registered on the same ``/api/stores/{store_id}/main-3-4``
router, so the URL is unchanged.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.database import get_db
from app.main_3_4 import repository as repo
from app.main_3_4.ai_generator import AI_SLOT_DEADLINE_S
from app.main_3_4.recovery import STUCK_ITEM_STATUSES, recover_stuck_items
from app.main_3_4.schemas import WorkbenchItemOut
from app.models.user import User

stuck_router = APIRouter()

# A user reset is refused while an item is younger than this. One slot is
# bounded by AI_SLOT_DEADLINE_S and an item has at most five slots run in
# sequence, so a live item can legitimately be busy for 5x that. Adding
# headroom above it means a reset never reclaims an item a running request
# still owns. The toolbar shows the reset button from the same age.
RESET_MIN_AGE_S = int(AI_SLOT_DEADLINE_S * 5) + 300


@stuck_router.post('/items/{item_id}/reset', response_model=WorkbenchItemOut)
async def reset_stuck_item(
    store_id: str,
    item_id: str,
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    """Un-park an item stuck in GENERATING / AI_REVIEWING.

    By ``RESET_MIN_AGE_S`` no legitimate job can still own the item, so a
    reset cannot steal it from a running request. Where the item goes is
    decided by its own candidates, exactly as at boot.
    """
    await repo.require_taobao_store(db, store_id)
    item = await repo.find_item(db, store_id, item_id)
    if item.status not in (s.value for s in STUCK_ITEM_STATUSES):
        raise HTTPException(
            status_code=409,
            detail=(
                'Only an item stuck in generating or ai_reviewing can be '
                f'reset; got {item.status}'
            ),
        )
    cutoff = datetime.now(UTC) - timedelta(seconds=RESET_MIN_AGE_S)
    moved = await recover_stuck_items(
        db,
        store_id=store_id,
        older_than=cutoff,
        detail='Reset by user after being stuck; it can be processed again.',
    )
    if not any(moved_item.item_id == item.item_id for moved_item, _ in moved):
        raise HTTPException(
            status_code=409,
            detail=(
                f'This item was updated less than {RESET_MIN_AGE_S // 60} '
                'minutes ago and may still be processing; wait for it to '
                'finish or time out first.'
            ),
        )
    await db.refresh(item)
    return await repo.hydrate_item(db, item)
