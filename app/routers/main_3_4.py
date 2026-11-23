"""REST API for the Taobao/Tmall 3:4 main-image workbench."""

from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.database import get_db
from app.main_3_4 import repository as repo
from app.main_3_4.schemas import (
    AttachCandidateRequest,
    ReadbackRequestBody,
    WorkbenchItemOut,
    WorkbenchListResponse,
    WritebackActionResponse,
    WritebackRequestBody,
)
from app.main_3_4.state import (
    RetryLimitExceededError,
    StateTransitionError,
    WorkbenchItemStatus,
    start_generation,
    submit_for_ai_review,
)
from app.main_3_4.wiring import (
    get_candidate_generator as get_candidate_generator,
    get_scan_driver as get_scan_driver,
    get_source_fetcher as get_source_fetcher,
    get_vision_reviewer as get_vision_reviewer,
    get_writeback_contract as get_writeback_contract,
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
from app.routers.main_3_4_actions import actions_router
from app.uploads import serve_file

router = APIRouter(
    prefix='/api/stores/{store_id}/main-3-4',
    tags=['main-3-4'],
)
router.include_router(actions_router)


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
