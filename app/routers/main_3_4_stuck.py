"""Reset endpoint for 3:4 items stuck in GENERATING / AI_REVIEWING.

Split out of ``main_3_4_actions`` to keep that module under the 800-line
limit; it is registered on the same ``/api/stores/{store_id}/main-3-4``
router, so the URL is unchanged.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.config import AI_BOT_ROLE
from app.database import get_db
from app.main_3_4 import repository as repo
from app.main_3_4.ai_generator import AI_SLOT_DEADLINE_S
from app.main_3_4.concurrency import REVIEW_SLOT_CONCURRENCY
from app.main_3_4.item_claims import claim_workbench_item
from app.main_3_4.qianniu_spec import MAX_MAIN_3_4_SLOTS
from app.main_3_4.recovery import STUCK_ITEM_STATUSES, recover_stuck_items
from app.main_3_4.resume_review import resume_item_ai_review
from app.main_3_4.review import VisionReviewer
from app.main_3_4.schemas import HumanReviewRequest, WorkbenchItemOut
from app.main_3_4.slot_state import (
    compute_human_review_item_outcome,
    parse_slot_occupancy,
    reviewable_candidates,
    select_active_candidates_by_slot,
)
from app.main_3_4.slot_utils import build_human_review_record
from app.main_3_4.state import WorkbenchItemStatus
from app.main_3_4.vision_reviewer import REVIEW_DEADLINE_S
from app.main_3_4.wiring import get_vision_reviewer
from app.models.main_3_4 import Main34Candidate, Main34Item
from app.models.user import User

stuck_router = APIRouter()

# A user reset is refused while an item is younger than this. It must cover
# the longest a live request can legitimately own the item, and no more: a
# generation (AI_SLOT_DEADLINE_S) followed by the review rounds it takes for
# every slot at the real review concurrency. The earlier constant multiplied
# the generation deadline by the slot count, assuming slots run one after
# another — reviews are 2-wide, so that overstated the bound by minutes and
# left a dead row on screen long after any job could still exist.
_REVIEW_ROUNDS = -(-MAX_MAIN_3_4_SLOTS // REVIEW_SLOT_CONCURRENCY)
_RAW_MIN_AGE_S = AI_SLOT_DEADLINE_S + _REVIEW_ROUNDS * REVIEW_DEADLINE_S + 300
# Rounded up to whole minutes so the web UI can state the same number: the
# reset button appears at exactly this age (STUCK_RESET_AFTER_MS in
# WorkbenchRow.tsx), so a click is never refused with "may still be
# processing".
RESET_MIN_AGE_S = int(-(-_RAW_MIN_AGE_S // 60) * 60)


async def _human_recovery_operator(
    request: Request, user: User = Depends(get_current_user)
) -> User:
    if user.role == AI_BOT_ROLE or getattr(request.state, 'auth_via', '') not in (
        'session', 'no_auth',
    ):
        raise HTTPException(403, 'Recovery requires a human web session')
    return user


@stuck_router.post(
    '/items/{item_id}/human-takeover', response_model=WorkbenchItemOut
)
async def take_over_ai_review(
    store_id: str,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(_human_recovery_operator),
    item: Main34Item = Depends(claim_workbench_item),
):
    """Hand off an orphaned review after acquiring the review worker's claim."""
    if item.status != WorkbenchItemStatus.AI_REVIEWING.value:
        raise HTTPException(409, 'Only an item awaiting AI review can be taken over')
    moved = await recover_stuck_items(
        db,
        store_id=store_id,
        workbench_item_id=item.id,
        detail=None,
        operator_id=user.id,
        require_unreviewed=True,
    )
    if not moved:
        raise HTTPException(409, 'No unreviewed candidate can be taken over')
    return await repo.hydrate_item(db, item)


@stuck_router.post('/items/{item_id}/reset', response_model=WorkbenchItemOut)
async def reset_stuck_item(
    store_id: str,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(_human_recovery_operator),
    item: Main34Item = Depends(claim_workbench_item),
):
    """Un-park an old item without reclaiming a live job's claim."""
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
        workbench_item_id=item.id,
        older_than=cutoff,
        detail='Reset by user after being stuck; it can be processed again.',
        operator_id=user.id,
    )
    if not moved:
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


@stuck_router.post(
    '/items/{item_id}/resume-ai-review', response_model=WorkbenchItemOut
)
async def resume_ai_review(
    candidate_id: str | None = Body(default=None, embed=True),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
    reviewer: VisionReviewer | None = Depends(get_vision_reviewer),
    item: Main34Item = Depends(claim_workbench_item),
):
    """Finish one missing AI review; never approve or replace a candidate."""
    if user.role == AI_BOT_ROLE:
        raise HTTPException(403, 'Only a human user can resume AI review')
    await resume_item_ai_review(
        db, item, reviewer=reviewer, candidate_id=candidate_id
    )
    return await repo.hydrate_item(db, item)


@stuck_router.post(
    '/items/{item_id}/override-ai-reject', response_model=WorkbenchItemOut
)
async def override_ai_reject(
    store_id: str,
    item_id: str,
    body: HumanReviewRequest,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Explicitly allow a human UI operator to approve an AI-rejected slot."""
    if user.role == AI_BOT_ROLE:
        raise HTTPException(
            status_code=403,
            detail='Only a human user in the web UI can override AI rejection',
        )
    if body.decision != 'approve':
        raise HTTPException(
            status_code=400, detail='override-ai-reject only supports approve'
        )
    await repo.require_taobao_store(db, store_id)
    item = await repo.find_item(db, store_id, item_id)

    targeted: list[Main34Candidate] = []
    if body.candidate_ids is not None:
        if not body.candidate_ids:
            raise HTTPException(
                status_code=400, detail='candidate_ids cannot be empty'
            )
        seen: set[str] = set()
        for cid in body.candidate_ids:
            if cid not in seen:
                seen.add(cid)
                targeted.append(await repo.target_candidate(db, item, cid))
    else:
        targeted.append(
            await repo.target_candidate(db, item, body.candidate_id)
        )

    sources = repo.parse_json_list(item.source_images)
    occupancy = parse_slot_occupancy(item.slot_occupancy)
    active = select_active_candidates_by_slot(
        await repo.list_candidates(db, item.id)
    )
    eligible = reviewable_candidates(sources, occupancy, active)
    if any(c not in eligible for c in targeted):
        raise HTTPException(
            status_code=409,
            detail='候选图已被替换或该比例的格位已有图片，请刷新后核对。',
        )

    for cand in targeted:
        ai_data = repo.parse_json_dict(cand.ai_review) or {}
        det = ai_data.get('deterministic')
        if isinstance(det, dict) and det.get('ok') is False:
            raise HTTPException(
                status_code=409,
                detail=(
                    '该候选图未通过本地规格校验（尺寸/比例/格式），'
                    '不能人工放行，请重做或重新上传。'
                ),
            )

    now, note = repo.now_iso(), body.note.strip()
    payload = build_human_review_record(
        'approve',
        note,
        body.checklist,
        user.id,
        now,
        override_ai_reject=True,
    )
    for cand in targeted:
        cand.human_review = payload
    item.status, item.last_error = compute_human_review_item_outcome(
        'approve', note, sources, occupancy, eligible
    )
    item.updated_at = now
    await db.commit()
    await db.refresh(item)
    return await repo.hydrate_item(db, item)
