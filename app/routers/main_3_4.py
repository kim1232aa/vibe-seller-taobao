"""REST API for the Taobao/Tmall 3:4 main-image workbench."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import replace
import json
import re

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.config import AI_BOT_ROLE
from app.database import get_db
from app.main_3_4 import repository as repo
from app.main_3_4.item_claims import claim_item
from app.main_3_4.scan_transport import apply_item_filters, build_shelf_counts
from app.main_3_4.schemas import (
    AttachCandidateRequest,
    GateOut,
    ReadbackRequestBody,
    ReadbackUnlockRequestBody,
    ReadbackUnlockResponse,
    WorkbenchItemOut,
    WorkbenchListResponse,
    WritebackActionResponse,
    WritebackRequestBody,
)
from app.main_3_4.slot_state import can_approve_candidate
from app.main_3_4.state import (
    RetryLimitExceededError,
    StateTransitionError,
    WorkbenchItemStatus,
    WritebackStatus,
    start_generation,
    submit_for_ai_review,
    transition,
)
from app.main_3_4.wiring import (
    ApprovedCandidatesResolutionError,
    ApprovedCandidatesResolverFn,
    apply_readback_images,
    archive_url,
    build_action_response,
    build_slot_targets,
    candidate_slot_index,
    extract_expected_slots_from_wb,
    get_approved_candidates_resolver as get_approved_candidates_resolver,
    get_browser_manager as get_browser_manager,
    get_candidate_generator as get_candidate_generator,
    get_mtop_scan_transport as get_mtop_scan_transport,
    get_scan_driver as get_scan_driver,
    get_source_fetcher as get_source_fetcher,
    get_vision_reviewer as get_vision_reviewer,
    get_writeback_contract as get_writeback_contract,
    monotonic_iso_clock,
    multi_candidate_snapshot,
    parse_item_slot_occupancy,
    resolve_and_pack_archive,
    resolve_item_readback_lock,
    resolve_target_candidates,
    select_readback_writeback,
    serialize_after_snapshot,
)
from app.main_3_4.writeback import (
    AutomaticReuploadForbiddenError,
    ReadbackStatus,
    WritebackContract,
    WritebackGateCode,
    WritebackRequest,
    execute_readback,
    execute_writeback,
)
from app.main_3_4.writeback_slots import READBACK_UNLOCK_GATE_CODE
from app.models.main_3_4 import (
    Main34Candidate,
    Main34Item,
    Main34Writeback,
)
from app.models.user import User
from app.routers.main_3_4_actions import actions_router
from app.routers.main_3_4_batch import batch_router
from app.routers.main_3_4_materials import materials_router
from app.routers.main_3_4_stuck import stuck_router
from app.routers.main_3_4_upload import upload_router
from app.taobao_publish.submit_contract import GateResolution
from app.uploads import serve_file

router = APIRouter(
    prefix='/api/stores/{store_id}/main-3-4',
    tags=['main-3-4'],
)
router.include_router(actions_router)
router.include_router(batch_router)
router.include_router(materials_router)
router.include_router(stuck_router)
router.include_router(upload_router)

_writeback_locks: defaultdict[tuple[str, str], asyncio.Lock] = defaultdict(
    asyncio.Lock
)


@asynccontextmanager
async def _one_writeback_at_a_time(store_id: str, item_id: str):
    """Serialize writeback per item; a second concurrent request gets 409."""
    lock = _writeback_locks[(store_id, item_id)]
    if lock.locked():
        raise HTTPException(
            status_code=409, detail='已有写回在进行，请勿重复提交'
        )
    async with lock:
        yield


async def _claim_writeback_item(
    store_id: str, item_id: str, db: AsyncSession = Depends(get_db)
):
    await repo.require_taobao_store(db, store_id)
    item = await repo.find_item(db, store_id, item_id)
    stack = AsyncExitStack()
    try:
        await stack.enter_async_context(
            _one_writeback_at_a_time(store_id, item.item_id)
        )
        stack.enter_context(claim_item(store_id, item.id))
        await db.refresh(item)
        yield item
    finally:
        await stack.aclose()


@router.get('/items', response_model=WorkbenchListResponse)
async def list_workbench_items(
    store_id: str,
    status: str | None = Query(None),
    shelf_status: str | None = Query(None),
    q: str | None = Query(None),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    """List workbench items with optional status/shelf/search filter & total."""
    store = await repo.require_store(db, store_id)
    platforms = repo.store_platforms(store)
    supported = repo.is_supported_store(store)
    counts = await repo.build_counts(db, store_id)
    shelf_counts = await build_shelf_counts(db, store_id)

    stmt = apply_item_filters(
        select(Main34Item).where(Main34Item.store_id == store_id),
        status=status,
        shelf_status=shelf_status,
        q=q,
    )
    total = int(
        (
            await db.execute(select(func.count()).select_from(stmt.subquery()))
        ).scalar_one()
    )
    order = (Main34Item.updated_at.desc(), Main34Item.item_id.asc())
    rows = list(
        (
            await db.execute(stmt.order_by(*order).offset(offset).limit(limit))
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
        batch_jobs_supported=supported,
        last_scanned_at=last_scanned_at,
        counts=counts,
        total=total,
        shelf_counts=shelf_counts,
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
        slot_index=body.slot_index,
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


@router.get('/items/{item_id}/candidates/archive')
async def download_approved_candidates_archive(
    store_id: str,
    item_id: str,
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
    resolve_approved: ApprovedCandidatesResolverFn = Depends(
        get_approved_candidates_resolver
    ),
):
    """Download the human-approved candidates for both main-image aspects."""
    await repo.require_taobao_store(db, store_id)
    item = await repo.find_item(db, store_id, item_id)
    try:
        approved = await resolve_approved(db, item)
    except ApprovedCandidatesResolutionError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    if not approved:
        raise HTTPException(
            status_code=404,
            detail='No human-approved candidate images available for archive',
        )

    ordered = sorted(
        (
            (cand, candidate_slot_index(cand, fallback=idx))
            for idx, cand in enumerate(approved, start=1)
        ),
        key=lambda pair: pair[1],
    )
    zip_bytes = await asyncio.to_thread(
        resolve_and_pack_archive, ordered, item.item_id
    )
    safe_item = re.sub(r'[^A-Za-z0-9_-]', '_', item.item_id.strip()) or 'item'
    zip_name = f'main_3_4_{safe_item}_candidates.zip'
    return Response(
        content=zip_bytes,
        media_type='application/zip',
        headers={
            'Content-Disposition': f'attachment; filename="{zip_name}"',
            'X-Content-Type-Options': 'nosniff',
        },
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
    resolve_approved: ApprovedCandidatesResolverFn = Depends(
        get_approved_candidates_resolver
    ),
    item: Main34Item = Depends(_claim_writeback_item),
):
    """Request multi-slot writeback through the verified gate; defaults to HUMAN_REQUIRED."""
    store = await repo.require_taobao_store(db, store_id)
    try:
        candidates = await resolve_target_candidates(
            db,
            item,
            candidate_id=body.candidate_id,
            candidate_ids=body.candidate_ids,
            resolve_approved=resolve_approved,
        )
    except ApprovedCandidatesResolutionError as exc:
        latest_cand = await repo.latest_candidate(db, item.id)
        latest_wb = await repo.latest_writeback(db, item.id)
        item_out = repo.item_to_out(
            item, latest_candidate=latest_cand, latest_writeback=latest_wb
        )
        archive_link = archive_url(store_id, item.item_id)
        return WritebackActionResponse(
            gate_resolution=GateResolution.HUMAN_REQUIRED.value,
            readback_status=ReadbackStatus.NOT_RUN.value,
            auto_reupload_allowed=False,
            gate=GateOut(
                code=WritebackGateCode.ITEM_MISMATCH.value,
                resolution=GateResolution.HUMAN_REQUIRED.value,
                detail=str(exc),
                archive_url=archive_link,
                manual_upload_url=contract.manual_upload_url,
            ),
            archive_url=archive_link,
            manual_upload_url=contract.manual_upload_url,
            writeback=(
                repo.writeback_to_out(latest_wb)
                if latest_wb is not None
                else None
            ),
            item=item_out,
        )

    active = await repo.active_candidates_for_item(db, item.id)
    active_ids = {candidate.candidate_id for candidate in active}
    if any(candidate.candidate_id not in active_ids for candidate in candidates):
        raise HTTPException(409, '候选图已被替换，请刷新并确认最新图片。')

    slot_targets, manual_slots = build_slot_targets(store_id, item, candidates)
    primary = next(
        (
            c
            for c in candidates
            if c.candidate_id == slot_targets[0].candidate_id
        ),
        candidates[0],
    )
    target_ids = [t.candidate_id for t in slot_targets]
    lock_state, all_wbs = await resolve_item_readback_lock(
        db, item.id, target_ids
    )

    snap = multi_candidate_snapshot(item, candidates)
    recorded_occ, occ_missing = parse_item_slot_occupancy(item)
    if snap.human_decision and any(not can_approve_candidate(c) for c in candidates):
        raise HTTPException(409, '本次写回包含尚未通过 AI 审核的候选图。')
    if contract.channel == 'http':
        if _user.role == AI_BOT_ROLE:
            raise HTTPException(
                status_code=403, detail='HTTP publish requires a human'
            )
        if (
            snap.human_decision is None
            or snap.human_decision.value != 'approve'
        ):
            raise HTTPException(
                status_code=409, detail='Writeback requires human approval'
            )
        by_id = {candidate.candidate_id: candidate for candidate in candidates}
        slot_targets = tuple([
            replace(
                target,
                image_path=str(
                    await asyncio.to_thread(
                        repo.resolve_candidate_path,
                        by_id[target.candidate_id],
                        require_exists=True,
                    )
                ),
            )
            for target in slot_targets
        ])
    req = WritebackRequest(
        store_id=store_id,
        store_name=store.name,
        item_id=item.item_id,
        candidate_id=primary.candidate_id,
        candidate_image_path=(
            slot_targets[0].image_path
            if contract.channel == 'http'
            else primary.image_path
        ),
        state=snap,
        automatic=body.automatic,
        auto_reupload_allowed=not lock_state.locked,
        readback_locked=lock_state.locked,
        manual_unlock_confirmed=lock_state.manual_unlock_confirmed,
        candidate_image_paths=tuple(t.image_path for t in slot_targets),
        slot_targets=slot_targets,
        recorded_slot_occupancy=recorded_occ,
        recorded_occupancy_missing=occ_missing,
    )
    try:
        outcome = await execute_writeback(req, contract)
    except AutomaticReuploadForbiddenError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except StateTransitionError as exc:
        raise HTTPException(status_code=409, detail=str(exc))

    now = monotonic_iso_clock(all_wbs[-1].created_at if all_wbs else None)()
    archive_link = archive_url(store_id, item.item_id)
    wb = Main34Writeback(
        workbench_item_id=item.id,
        store_id=store_id,
        item_id=item.item_id,
        candidate_id=primary.candidate_id,
        before_snapshot=json.dumps(
            outcome.before_snapshot.model_dump(mode='json')
            if outcome.before_snapshot is not None
            else {},
            ensure_ascii=False,
        ),
        after_snapshot=serialize_after_snapshot(
            outcome,
            manual_slots=manual_slots,
            archive_link=archive_link,
            candidate_ids=[t.candidate_id for t in slot_targets],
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
        apply_readback_images(item, outcome.after_snapshot)

    await db.commit()
    await db.refresh(item)
    await db.refresh(wb)

    item_out = repo.item_to_out(
        item, latest_candidate=primary, latest_writeback=wb
    )
    return build_action_response(
        outcome,
        store_id=store_id,
        item_id=item.item_id,
        primary_candidate=primary,
        writeback=wb,
        item_out=item_out,
        manual_upload_url=contract.manual_upload_url,
        manual_slots=manual_slots,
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
    resolve_approved: ApprovedCandidatesResolverFn = Depends(
        get_approved_candidates_resolver
    ),
):
    """Re-read the Qianniu 3:4 slots without re-uploading."""
    store = await repo.require_taobao_store(db, store_id)
    item = await repo.find_item(db, store_id, item_id)
    try:
        candidates = await resolve_target_candidates(
            db,
            item,
            candidate_id=body.candidate_id,
            candidate_ids=body.candidate_ids,
            resolve_approved=resolve_approved,
        )
    except ApprovedCandidatesResolutionError as exc:
        raise HTTPException(status_code=409, detail=str(exc))

    slot_targets, manual_slots = build_slot_targets(store_id, item, candidates)
    primary = next(
        (
            c
            for c in candidates
            if c.candidate_id == slot_targets[0].candidate_id
        ),
        candidates[0],
    )
    target_ids = [t.candidate_id for t in slot_targets]
    lock_state, all_wbs = await resolve_item_readback_lock(
        db, item.id, target_ids
    )
    wb = select_readback_writeback(
        all_wbs,
        candidate_ids=target_ids,
        explicit_candidate_id=body.candidate_id,
    )

    for locked_wb in all_wbs:
        if (
            locked_wb.writeback_id == lock_state.locked_writeback_id
            and (repo.parse_json_dict(locked_wb.after_snapshot) or {}).get(
                'write_mode'
            )
            == 'http'
        ):
            raise HTTPException(
                status_code=409,
                detail=locked_wb.error or 'Inspect HTTP readback in Qianniu',
            )
    snap = multi_candidate_snapshot(item, candidates)
    before_snap = repo.baseline_before_snapshot(store, item, wb)
    expected_url = wb.expected_url if wb is not None else None
    expected_image_id = wb.expected_image_id if wb is not None else None
    expected_slots = extract_expected_slots_from_wb(
        wb,
        candidate_id=body.candidate_id,
        targets=slot_targets,
    )

    req = WritebackRequest(
        store_id=store_id,
        store_name=store.name,
        item_id=item.item_id,
        candidate_id=primary.candidate_id,
        candidate_image_path=primary.image_path,
        state=snap,
        auto_reupload_allowed=False,
        readback_locked=lock_state.locked,
        manual_unlock_confirmed=lock_state.manual_unlock_confirmed,
        candidate_image_paths=tuple(t.image_path for t in slot_targets),
        slot_targets=slot_targets,
    )
    try:
        outcome = await execute_readback(
            req,
            contract,
            before_snapshot=before_snap,
            expected_url=expected_url,
            expected_image_id=expected_image_id,
            expected_slots=expected_slots or None,
        )
    except StateTransitionError as exc:
        raise HTTPException(status_code=409, detail=str(exc))

    now = monotonic_iso_clock(all_wbs[-1].created_at if all_wbs else None)()
    archive_link = archive_url(store_id, item.item_id)
    if outcome.readback_status != ReadbackStatus.NOT_RUN:
        if wb is None or wb.gate_code == READBACK_UNLOCK_GATE_CODE:
            wb = Main34Writeback(
                workbench_item_id=item.id,
                store_id=store_id,
                item_id=item.item_id,
                candidate_id=primary.candidate_id,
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
        wb.after_snapshot = serialize_after_snapshot(
            outcome,
            manual_slots=manual_slots,
            archive_link=archive_link,
            candidate_ids=[t.candidate_id for t in slot_targets],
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
            apply_readback_images(item, outcome.after_snapshot)
        await db.commit()
        await db.refresh(item)
        await db.refresh(wb)

    item_out = repo.item_to_out(
        item, latest_candidate=primary, latest_writeback=wb
    )
    return build_action_response(
        outcome,
        store_id=store_id,
        item_id=item.item_id,
        primary_candidate=primary,
        writeback=wb,
        item_out=item_out,
        manual_upload_url=contract.manual_upload_url,
        manual_slots=manual_slots,
    )


@router.post(
    '/items/{item_id}/readback-unlock', response_model=ReadbackUnlockResponse
)
async def unlock_readback_mismatch(
    store_id: str,
    item_id: str,
    body: ReadbackUnlockRequestBody = Body(
        default_factory=ReadbackUnlockRequestBody
    ),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Explicit human unlock after readback mismatch; returns to human review."""
    if user.role == AI_BOT_ROLE:
        raise HTTPException(
            status_code=403,
            detail=(
                'Only a human user in the web UI can unlock a readback-locked '
                '3:4 item'
            ),
        )
    await repo.require_taobao_store(db, store_id)
    item = await repo.find_item(db, store_id, item_id)
    lock_state, all_wbs = await resolve_item_readback_lock(db, item.id)
    if (
        not lock_state.locked
        and item.status != WorkbenchItemStatus.READBACK_FAILED.value
    ):
        raise HTTPException(
            status_code=409,
            detail='Item is not locked by a readback mismatch',
        )

    latest_cand = await repo.latest_candidate(db, item.id)
    anchor_cand_id = (
        all_wbs[-1].candidate_id
        if all_wbs
        else (latest_cand.candidate_id if latest_cand is not None else None)
    )
    if not anchor_cand_id:
        raise HTTPException(
            status_code=404, detail='No candidate image attached for item'
        )

    current_status = WorkbenchItemStatus(item.status)
    if current_status in (
        WorkbenchItemStatus.READBACK_FAILED,
        WorkbenchItemStatus.PENDING_WRITEBACK,
    ):
        snap = repo.snapshot_from_records(item, latest_cand)
        next_status = transition(
            snap, WorkbenchItemStatus.PENDING_HUMAN_REVIEW
        ).status
    elif current_status in (
        WorkbenchItemStatus.AI_REJECTED,
        WorkbenchItemStatus.HUMAN_REJECTED,
        WorkbenchItemStatus.GENERATING,
        WorkbenchItemStatus.AI_REVIEWING,
    ):
        next_status = current_status
    else:
        next_status = WorkbenchItemStatus.PENDING_HUMAN_REVIEW

    now = monotonic_iso_clock(all_wbs[-1].created_at if all_wbs else None)()
    note = body.note.strip()
    unlock_wb = Main34Writeback(
        workbench_item_id=item.id,
        store_id=store_id,
        item_id=item.item_id,
        candidate_id=anchor_cand_id,
        before_snapshot='{}',
        after_snapshot=json.dumps(
            {
                'readback_unlock': {
                    'unlocked_by': user.id,
                    'unlocked_username': user.username,
                    'unlocked_at': now,
                    'note': note,
                    'previous_status': item.status,
                }
            },
            ensure_ascii=False,
        ),
        status=WritebackStatus.PENDING_WRITEBACK.value,
        gate_resolution=GateResolution.RESOLVED.value,
        gate_code=READBACK_UNLOCK_GATE_CODE,
        manual_upload_url=None,
        auto_reupload_allowed=False,
        error=None,
        created_at=now,
        updated_at=now,
    )
    db.add(unlock_wb)
    item.status = next_status.value
    item.last_error = None
    item.updated_at = now
    await db.commit()
    await db.refresh(item)
    await db.refresh(unlock_wb)

    item_out = repo.item_to_out(
        item, latest_candidate=latest_cand, latest_writeback=unlock_wb
    )
    return ReadbackUnlockResponse(
        unlocked=True,
        unlocked_by=user.id,
        unlocked_at=now,
        note=note,
        readback_locked=True,
        manual_unlock_confirmed=True,
        item=item_out,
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
