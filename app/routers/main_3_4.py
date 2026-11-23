"""REST API for the Taobao/Tmall 3:4 main-image workbench."""

from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.config import AI_BOT_ROLE
from app.database import get_db
from app.main_3_4 import repository as repo
from app.main_3_4.review import VisionReviewer, run_ai_review
from app.main_3_4.schemas import (
    AIReviewRequest,
    AIReviewResponse,
    AttachCandidateRequest,
    HumanReviewRequest,
    ReadbackRequestBody,
    RetryRequest,
    ScanRequest,
    ScanResponse,
    WorkbenchItemOut,
    WorkbenchListResponse,
    WritebackActionResponse,
    WritebackRequestBody,
)
from app.main_3_4.state import (
    DEFAULT_MAX_AUTO_RETRIES,
    HumanDecision,
    RetryLimitExceededError,
    StateTransitionError,
    WorkbenchItemStatus,
    apply_ai_review,
    apply_human_review,
    can_auto_retry,
    handle_ai_rejection_retry,
    start_generation,
    submit_for_ai_review,
    transition,
)
from app.main_3_4.writeback import (
    AutomaticReuploadForbiddenError,
    ReadbackStatus,
    WritebackContract,
    WritebackRequest,
    execute_readback,
    execute_writeback,
)
from app.models.main_3_4 import (
    Main34Candidate,
    Main34Item,
    Main34Writeback,
)
from app.models.user import User
from app.taobao_publish.submit_contract import GateResolution
from app.uploads import serve_file

router = APIRouter(
    prefix='/api/stores/{store_id}/main-3-4',
    tags=['main-3-4'],
)


def _refuse_task_agent(user: User) -> None:
    if user.role == AI_BOT_ROLE:
        raise HTTPException(
            status_code=403,
            detail=(
                'Only a human user in the web UI can confirm or reject '
                'a 3:4 candidate image'
            ),
        )


def get_vision_reviewer() -> VisionReviewer | None:
    """Dependency hook for injecting a vision reviewer; defaults to None."""
    return None


def get_writeback_contract() -> WritebackContract:
    """Dependency hook for verified writeback route + session; fail-closed."""
    return WritebackContract()


@router.get('/items', response_model=WorkbenchListResponse)
async def list_workbench_items(
    store_id: str,
    status: str | None = Query(None),
    q: str | None = Query(None),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    """List workbench items with optional status/search filter and counts."""
    store = await repo.require_store(db, store_id)
    platforms = repo.store_platforms(store)
    supported = repo.is_supported_store(store)
    counts = await repo.build_counts(db, store_id)

    stmt = select(Main34Item).where(Main34Item.store_id == store_id)
    if status:
        valid_statuses = {s.value for s in WorkbenchItemStatus}
        if status not in valid_statuses:
            raise HTTPException(
                status_code=400, detail=f'Invalid status filter: {status}'
            )
        stmt = stmt.where(Main34Item.status == status)
    if q and q.strip():
        needle = f'%{q.strip()}%'
        stmt = stmt.where(
            Main34Item.title.ilike(needle) | Main34Item.item_id.ilike(needle)
        )

    rows = list(
        (
            await db.execute(
                stmt
                .order_by(
                    Main34Item.updated_at.desc(), Main34Item.item_id.asc()
                )
                .offset(offset)
                .limit(limit)
            )
        ).scalars()
    )
    last_scanned_at = (
        await db.execute(
            select(Main34Item.last_scanned_at)
            .where(
                Main34Item.store_id == store_id,
                Main34Item.last_scanned_at.is_not(None),
            )
            .order_by(Main34Item.last_scanned_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()

    return WorkbenchListResponse(
        store_id=store_id,
        supported=supported,
        platforms=platforms,
        last_scanned_at=last_scanned_at,
        counts=counts,
        items=await repo.hydrate_items(db, rows),
    )


@router.post('/scan', response_model=ScanResponse)
async def trigger_scan(
    store_id: str,
    body: ScanRequest = Body(default_factory=ScanRequest),
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    """Persist scanned item inventory or surface a human-required scan gate."""
    await repo.require_taobao_store(db, store_id)
    now = repo.now_iso()
    if not body.items:
        return ScanResponse(
            ok=True,
            store_id=store_id,
            scanned_count=0,
            gate_resolution=GateResolution.HUMAN_REQUIRED.value,
            detail=(
                'No verified Qianniu scanner injected; provide scanned item '
                'records to inventory'
            ),
            counts=await repo.build_counts(db, store_id),
            items=[],
        )

    touched: list[Main34Item] = []
    for entry in body.items:
        item_id = entry.item_id.strip()
        if not item_id:
            raise HTTPException(
                status_code=400, detail='item_id cannot be blank'
            )
        has_3_4 = repo.has_valid_3_4_image(entry.current_3_4_images)
        scanned_status = (
            WorkbenchItemStatus.DONE.value
            if has_3_4
            else WorkbenchItemStatus.MISSING_3_4.value
        )
        existing = (
            await db.execute(
                select(Main34Item).where(
                    Main34Item.store_id == store_id,
                    Main34Item.item_id == item_id,
                )
            )
        ).scalar_one_or_none()

        src_json = json.dumps(entry.source_images, ensure_ascii=False)
        cur_json = json.dumps(entry.current_3_4_images, ensure_ascii=False)
        if existing is None:
            row = Main34Item(
                store_id=store_id,
                item_id=item_id,
                title=entry.title,
                source_images=src_json,
                current_3_4_images=cur_json,
                status=scanned_status,
                last_scanned_at=now,
                created_at=now,
                updated_at=now,
            )
            db.add(row)
            touched.append(row)
        else:
            existing.title = entry.title or existing.title
            existing.source_images = src_json
            existing.current_3_4_images = cur_json
            existing.last_scanned_at = now
            existing.updated_at = now
            if existing.status in (
                WorkbenchItemStatus.UNSCANNED.value,
                WorkbenchItemStatus.MISSING_3_4.value,
                WorkbenchItemStatus.DONE.value,
            ):
                existing.status = scanned_status
            touched.append(existing)

    await db.commit()
    for row in touched:
        await db.refresh(row)

    return ScanResponse(
        ok=True,
        store_id=store_id,
        scanned_count=len(touched),
        gate_resolution=GateResolution.RESOLVED.value,
        last_scanned_at=now,
        counts=await repo.build_counts(db, store_id),
        items=await repo.hydrate_items(db, touched),
    )


@router.post('/items/{item_id}/generate', response_model=WorkbenchItemOut)
async def start_item_generation(
    store_id: str,
    item_id: str,
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    """Transition an unscanned or missing_3_4 item into GENERATING."""
    await repo.require_taobao_store(db, store_id)
    item = await repo.find_item(db, store_id, item_id)
    candidate = await repo.latest_candidate(db, item.id)
    snap = repo.snapshot_from_records(item, candidate)
    if snap.status == WorkbenchItemStatus.GENERATING:
        raise HTTPException(
            status_code=409, detail='Item generation is already in progress'
        )
    if snap.status not in (
        WorkbenchItemStatus.UNSCANNED,
        WorkbenchItemStatus.MISSING_3_4,
    ):
        raise HTTPException(
            status_code=409,
            detail=(
                'Start generation is only allowed from unscanned or '
                f'missing_3_4 status; got {snap.status.value}'
            ),
        )
    next_snap = start_generation(snap, automatic=False)
    item.status = next_snap.status.value
    item.last_error = None
    item.updated_at = repo.now_iso()
    await db.commit()
    await db.refresh(item)
    return repo.item_to_out(
        item,
        latest_candidate=candidate,
        latest_writeback=await repo.latest_writeback(db, item.id),
    )


@router.post('/items/{item_id}/candidates', response_model=WorkbenchItemOut)
async def attach_candidate(
    store_id: str,
    item_id: str,
    body: AttachCandidateRequest,
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    """Attach a generated/uploaded 3:4 candidate image path to an item."""
    await repo.require_taobao_store(db, store_id)
    item = await repo.find_item(db, store_id, item_id)

    image_path = body.image_path.strip()
    if not image_path:
        raise HTTPException(
            status_code=400, detail='image_path cannot be blank'
        )
    await asyncio.to_thread(
        repo.contain_candidate_path, image_path, task_id=body.task_id
    )

    snap = repo.snapshot_from_records(
        item, await repo.latest_candidate(db, item.id)
    )
    try:
        if snap.status == WorkbenchItemStatus.GENERATING:
            next_snap = submit_for_ai_review(snap)
        else:
            gen_snap = start_generation(snap, automatic=body.automatic)
            next_snap = submit_for_ai_review(gen_snap)
    except RetryLimitExceededError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except StateTransitionError as exc:
        raise HTTPException(status_code=409, detail=str(exc))

    now = repo.now_iso()
    candidate = Main34Candidate(
        workbench_item_id=item.id,
        store_id=store_id,
        item_id=item.item_id,
        task_id=body.task_id,
        image_path=image_path,
        prompt_version=body.prompt_version,
        model=body.model,
        reference_images=json.dumps(body.reference_images, ensure_ascii=False),
        created_at=now,
    )
    db.add(candidate)
    item.status = next_snap.status.value
    item.auto_retry_count = next_snap.auto_retry_count
    item.last_error = None
    item.updated_at = now
    await db.commit()
    await db.refresh(item)
    await db.refresh(candidate)

    return repo.item_to_out(
        item,
        latest_candidate=candidate,
        latest_writeback=await repo.latest_writeback(db, item.id),
    )


@router.post('/items/{item_id}/ai-review', response_model=AIReviewResponse)
async def trigger_ai_review(
    store_id: str,
    item_id: str,
    body: AIReviewRequest = Body(default_factory=AIReviewRequest),
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
    reviewer: VisionReviewer | None = Depends(get_vision_reviewer),
):
    """Run deterministic + vision AI review on an item's candidate image."""
    await repo.require_taobao_store(db, store_id)
    item = await repo.find_item(db, store_id, item_id)
    candidate = await repo.target_candidate(db, item, body.candidate_id)

    snap = repo.snapshot_from_records(item, candidate)
    try:
        if snap.status == WorkbenchItemStatus.GENERATING:
            snap = submit_for_ai_review(snap)
        elif snap.status != WorkbenchItemStatus.AI_REVIEWING:
            raise StateTransitionError(
                'AI review requires generating or ai_reviewing status; '
                f'got {snap.status.value}'
            )
    except StateTransitionError as exc:
        raise HTTPException(status_code=409, detail=str(exc))

    resolved_path = await asyncio.to_thread(
        repo.resolve_candidate_path, candidate
    )
    review_result = await run_ai_review(
        resolved_path,
        item_id=item.item_id,
        title=item.title,
        reference_images=repo.parse_json_list(candidate.reference_images),
        reviewer=reviewer,
    )

    candidate.ai_review = json.dumps(
        review_result.model_dump(mode='json'), ensure_ascii=False
    )
    next_snap = apply_ai_review(snap, review_result.verdict)
    auto_retried = False
    parked = False

    if next_snap.status == WorkbenchItemStatus.AI_REJECTED:
        item.last_error = '; '.join(review_result.reasons) or 'ai_rejected'
        if body.auto_retry:
            decision = handle_ai_rejection_retry(next_snap, automatic=True)
            next_snap = decision.snapshot
            auto_retried = decision.auto_retried
            parked = decision.parked
        else:
            parked = not can_auto_retry(
                next_snap.auto_retry_count, next_snap.max_auto_retries
            )
    else:
        item.last_error = None

    item.status = next_snap.status.value
    item.auto_retry_count = next_snap.auto_retry_count
    item.updated_at = repo.now_iso()
    await db.commit()
    await db.refresh(item)
    await db.refresh(candidate)

    item_out = repo.item_to_out(
        item,
        latest_candidate=candidate,
        latest_writeback=await repo.latest_writeback(db, item.id),
    )
    return AIReviewResponse(
        item=item_out,
        candidate=repo.candidate_to_out(store_id, candidate),
        review=review_result,
        auto_retry_eligible=can_auto_retry(
            item.auto_retry_count, DEFAULT_MAX_AUTO_RETRIES
        ),
        auto_retried=auto_retried,
        parked=parked,
    )


@router.post('/items/{item_id}/retry', response_model=WorkbenchItemOut)
async def retry_item_generation(
    store_id: str,
    item_id: str,
    body: RetryRequest = Body(default_factory=RetryRequest),
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    """Move an AI- or human-rejected item back to GENERATING (capped if auto)."""
    await repo.require_taobao_store(db, store_id)
    item = await repo.find_item(db, store_id, item_id)
    candidate = await repo.latest_candidate(db, item.id)
    snap = repo.snapshot_from_records(item, candidate)
    try:
        if snap.status == WorkbenchItemStatus.AI_REJECTED:
            next_snap = start_generation(snap, automatic=body.automatic)
        elif not body.automatic and snap.status in (
            WorkbenchItemStatus.HUMAN_REJECTED,
            WorkbenchItemStatus.SKIPPED,
        ):
            next_snap = start_generation(snap, automatic=False)
        else:
            raise StateTransitionError(
                f'Retry not allowed from status {snap.status.value}'
            )
    except RetryLimitExceededError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except StateTransitionError as exc:
        raise HTTPException(status_code=409, detail=str(exc))

    item.status = next_snap.status.value
    item.auto_retry_count = next_snap.auto_retry_count
    item.updated_at = repo.now_iso()
    await db.commit()
    await db.refresh(item)

    return repo.item_to_out(
        item,
        latest_candidate=candidate,
        latest_writeback=await repo.latest_writeback(db, item.id),
    )


@router.post('/items/{item_id}/skip', response_model=WorkbenchItemOut)
async def skip_item(
    store_id: str,
    item_id: str,
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    """Mark a missing, rejected, or readback-failed item as skipped."""
    await repo.require_taobao_store(db, store_id)
    item = await repo.find_item(db, store_id, item_id)
    candidate = await repo.latest_candidate(db, item.id)
    snap = repo.snapshot_from_records(item, candidate)
    try:
        next_snap = transition(snap, WorkbenchItemStatus.SKIPPED)
    except StateTransitionError as exc:
        raise HTTPException(status_code=409, detail=str(exc))

    item.status = next_snap.status.value
    item.updated_at = repo.now_iso()
    await db.commit()
    await db.refresh(item)
    return repo.item_to_out(
        item,
        latest_candidate=candidate,
        latest_writeback=await repo.latest_writeback(db, item.id),
    )


@router.post('/items/{item_id}/human-review', response_model=WorkbenchItemOut)
async def record_human_review(
    store_id: str,
    item_id: str,
    body: HumanReviewRequest,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Record explicit human approval or rejection with note (never writes)."""
    _refuse_task_agent(user)
    await repo.require_taobao_store(db, store_id)
    item = await repo.find_item(db, store_id, item_id)
    candidate = await repo.target_candidate(db, item, body.candidate_id)

    snap = repo.snapshot_from_records(item, candidate)
    try:
        next_snap = apply_human_review(snap, HumanDecision(body.decision))
    except StateTransitionError as exc:
        raise HTTPException(status_code=409, detail=str(exc))

    now = repo.now_iso()
    note = body.note.strip()
    candidate.human_review = json.dumps(
        {
            'decision': body.decision,
            'note': note,
            'checklist': body.checklist or {},
            'reviewer_id': user.id,
            'reviewed_at': now,
        },
        ensure_ascii=False,
    )
    item.status = next_snap.status.value
    item.last_error = (
        None
        if body.decision == 'approve'
        else (note or 'Rejected during human review')
    )
    item.updated_at = now
    await db.commit()
    await db.refresh(item)
    await db.refresh(candidate)

    return repo.item_to_out(
        item,
        latest_candidate=candidate,
        latest_writeback=await repo.latest_writeback(db, item.id),
    )


@router.post(
    '/items/{item_id}/writeback', response_model=WritebackActionResponse
)
async def request_writeback(
    store_id: str,
    item_id: str,
    body: WritebackRequestBody = Body(default_factory=WritebackRequestBody),
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
    contract: WritebackContract = Depends(get_writeback_contract),
):
    """Request writeback through the verified gate; defaults to HUMAN_REQUIRED."""
    store = await repo.require_taobao_store(db, store_id)
    item = await repo.find_item(db, store_id, item_id)
    candidate = await repo.target_candidate(db, item, body.candidate_id)
    prev_wb = await repo.latest_writeback(db, item.id, candidate.candidate_id)

    snap = repo.snapshot_from_records(item, candidate)
    auto_allowed = (
        prev_wb.auto_reupload_allowed if prev_wb is not None else True
    )
    req = WritebackRequest(
        store_id=store_id,
        store_name=store.name,
        item_id=item.item_id,
        candidate_id=candidate.candidate_id,
        candidate_image_path=candidate.image_path,
        state=snap,
        automatic=body.automatic,
        auto_reupload_allowed=auto_allowed,
    )
    try:
        outcome = await execute_writeback(req, contract)
    except AutomaticReuploadForbiddenError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except StateTransitionError as exc:
        raise HTTPException(status_code=409, detail=str(exc))

    now = repo.now_iso()
    wb = Main34Writeback(
        workbench_item_id=item.id,
        store_id=store_id,
        item_id=item.item_id,
        candidate_id=candidate.candidate_id,
        before_snapshot=json.dumps(
            outcome.before_snapshot.model_dump(mode='json')
            if outcome.before_snapshot is not None
            else {},
            ensure_ascii=False,
        ),
        after_snapshot=json.dumps(
            outcome.after_snapshot.model_dump(mode='json')
            if outcome.after_snapshot is not None
            else {},
            ensure_ascii=False,
        ),
        status=outcome.writeback_status.value,
        gate_resolution=outcome.resolution.value,
        gate_code=(outcome.gate.code.value if outcome.gate else None),
        manual_upload_url=(
            outcome.gate.manual_upload_url
            if outcome.gate and outcome.gate.manual_upload_url
            else contract.manual_upload_url
        ),
        expected_url=outcome.expected_url,
        expected_image_id=outcome.expected_image_id,
        auto_reupload_allowed=outcome.auto_reupload_allowed,
        error=outcome.error,
        created_at=now,
        updated_at=now,
    )
    db.add(wb)
    item.status = outcome.item_status.value
    item.last_error = outcome.error
    item.updated_at = now
    if (
        outcome.readback_status == ReadbackStatus.MATCHED
        and outcome.after_snapshot is not None
    ):
        item.current_3_4_images = json.dumps(
            [
                img.model_dump(mode='json')
                for img in outcome.after_snapshot.images_3_4
            ],
            ensure_ascii=False,
        )

    await db.commit()
    await db.refresh(item)
    await db.refresh(wb)

    item_out = repo.item_to_out(
        item, latest_candidate=candidate, latest_writeback=wb
    )
    return repo.writeback_action_response(
        outcome,
        store_id=store_id,
        candidate=candidate,
        writeback=wb,
        item_out=item_out,
        manual_upload_url=contract.manual_upload_url,
    )


@router.post(
    '/items/{item_id}/readback', response_model=WritebackActionResponse
)
async def request_readback(
    store_id: str,
    item_id: str,
    body: ReadbackRequestBody = Body(default_factory=ReadbackRequestBody),
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
    contract: WritebackContract = Depends(get_writeback_contract),
):
    """Re-read the Qianniu 3:4 slot without re-uploading."""
    store = await repo.require_taobao_store(db, store_id)
    item = await repo.find_item(db, store_id, item_id)
    candidate = await repo.target_candidate(db, item, body.candidate_id)
    wb = await repo.latest_writeback(db, item.id, candidate.candidate_id)

    snap = repo.snapshot_from_records(item, candidate)
    before_snap = repo.baseline_before_snapshot(store, item, wb)
    expected_url = wb.expected_url if wb is not None else None
    expected_image_id = wb.expected_image_id if wb is not None else None
    req = WritebackRequest(
        store_id=store_id,
        store_name=store.name,
        item_id=item.item_id,
        candidate_id=candidate.candidate_id,
        candidate_image_path=candidate.image_path,
        state=snap,
        auto_reupload_allowed=(
            wb.auto_reupload_allowed if wb is not None else False
        ),
    )
    try:
        outcome = await execute_readback(
            req,
            contract,
            before_snapshot=before_snap,
            expected_url=expected_url,
            expected_image_id=expected_image_id,
        )
    except StateTransitionError as exc:
        raise HTTPException(status_code=409, detail=str(exc))

    now = repo.now_iso()
    if outcome.readback_status != ReadbackStatus.NOT_RUN:
        if wb is None:
            wb = Main34Writeback(
                workbench_item_id=item.id,
                store_id=store_id,
                item_id=item.item_id,
                candidate_id=candidate.candidate_id,
                before_snapshot=json.dumps(
                    before_snap.model_dump(mode='json'), ensure_ascii=False
                ),
                after_snapshot='{}',
                status=outcome.writeback_status.value,
                gate_resolution=outcome.resolution.value,
                gate_code=(outcome.gate.code.value if outcome.gate else None),
                manual_upload_url=contract.manual_upload_url,
                expected_url=expected_url,
                expected_image_id=expected_image_id,
                auto_reupload_allowed=outcome.auto_reupload_allowed,
                error=outcome.error,
                created_at=now,
                updated_at=now,
            )
            db.add(wb)
        wb.after_snapshot = json.dumps(
            outcome.after_snapshot.model_dump(mode='json')
            if outcome.after_snapshot is not None
            else {},
            ensure_ascii=False,
        )
        wb.status = outcome.writeback_status.value
        wb.gate_resolution = outcome.resolution.value
        wb.gate_code = outcome.gate.code.value if outcome.gate else None
        wb.manual_upload_url = (
            outcome.gate.manual_upload_url
            if outcome.gate and outcome.gate.manual_upload_url
            else (wb.manual_upload_url or contract.manual_upload_url)
        )
        wb.auto_reupload_allowed = outcome.auto_reupload_allowed
        wb.error = outcome.error
        wb.updated_at = now
        item.status = outcome.item_status.value
        item.last_error = outcome.error
        item.updated_at = now
        if (
            outcome.readback_status == ReadbackStatus.MATCHED
            and outcome.after_snapshot is not None
        ):
            item.current_3_4_images = json.dumps(
                [
                    img.model_dump(mode='json')
                    for img in outcome.after_snapshot.images_3_4
                ],
                ensure_ascii=False,
            )
        await db.commit()
        await db.refresh(item)
        await db.refresh(wb)

    item_out = repo.item_to_out(
        item, latest_candidate=candidate, latest_writeback=wb
    )
    return repo.writeback_action_response(
        outcome,
        store_id=store_id,
        candidate=candidate,
        writeback=wb,
        item_out=item_out,
        manual_upload_url=contract.manual_upload_url,
    )


@router.get('/candidates/{candidate_id}/download')
async def download_candidate_image(
    store_id: str,
    candidate_id: str,
    attachment: bool = Query(True),
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    """Download or preview an attached candidate image for manual upload."""
    await repo.require_store(db, store_id)
    candidate = await db.get(Main34Candidate, candidate_id)
    if candidate is None or candidate.store_id != store_id:
        raise HTTPException(status_code=404, detail='Candidate not found')
    path = await asyncio.to_thread(
        repo.resolve_candidate_path, candidate, require_exists=True
    )
    if attachment:
        return serve_file(path, path.name, 'application/octet-stream')
    suffix = path.suffix.lower()
    media_type = (
        'image/png'
        if suffix == '.png'
        else 'image/jpeg'
        if suffix in ('.jpg', '.jpeg')
        else 'application/octet-stream'
    )
    return serve_file(path, path.name, media_type)
