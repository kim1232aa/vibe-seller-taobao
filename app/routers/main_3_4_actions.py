"""Action endpoints (scan, generate, review, retry, skip) for 3:4 workbench."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
import inspect
import json
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.config import AI_BOT_ROLE
from app.database import get_db
from app.main_3_4 import repository as repo
from app.main_3_4.orchestrator import (
    FetcherLike,
    OrchestrationConflictError,
    OrchestrationError,
)
from app.main_3_4.review import VisionReviewer, run_ai_review
from app.main_3_4.scan_transport import CdpScanDriver, scan_store_inventory
from app.main_3_4.scanner import QianniuScanTransport, ScannedWorkbenchItem
from app.main_3_4.schemas import (
    AIReviewRequest,
    AIReviewResponse,
    HumanReviewRequest,
    RetryRequest,
    ScanItemInput,
    ScanRequest,
    ScanResponse,
    WorkbenchItemOut,
)
from app.main_3_4.state import (
    DEFAULT_MAX_AUTO_RETRIES,
    HumanDecision,
    ItemStateSnapshot,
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
from app.main_3_4.wiring import (
    CandidateGeneratorFn,
    format_scan_error_detail,
    get_candidate_generator,
    get_scan_driver,
    get_source_fetcher,
    get_vision_reviewer,
    monotonic_iso_clock,
)
from app.models.main_3_4 import Main34Item
from app.models.user import User
from app.taobao_publish.submit_contract import GateResolution

actions_router = APIRouter()

_RESCANNABLE_STATUSES = (
    WorkbenchItemStatus.UNSCANNED.value,
    WorkbenchItemStatus.MISSING_3_4.value,
    WorkbenchItemStatus.DONE.value,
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


def _normalize_scan_entries(
    entries: Sequence[ScanItemInput | ScannedWorkbenchItem],
) -> list[tuple[str, str, list[Any], list[Any], str]]:
    normalized: list[tuple[str, str, list[Any], list[Any], str]] = []
    for entry in entries:
        item_id = entry.item_id.strip()
        if not item_id:
            raise HTTPException(
                status_code=400, detail='item_id cannot be blank'
            )
        if isinstance(entry, ScannedWorkbenchItem):
            cur_list = [img.to_dict() for img in entry.current_3_4_images]
            status = entry.status
        else:
            cur_list = list(entry.current_3_4_images)
            status = (
                WorkbenchItemStatus.DONE.value
                if repo.has_valid_3_4_image(cur_list)
                else WorkbenchItemStatus.MISSING_3_4.value
            )
        normalized.append((
            item_id,
            entry.title,
            list(entry.source_images),
            cur_list,
            status,
        ))
    return normalized


async def _upsert_scan_entries(
    db: AsyncSession,
    store_id: str,
    entries: Sequence[ScanItemInput | ScannedWorkbenchItem],
    now: str,
) -> list[Main34Item]:
    records = _normalize_scan_entries(entries)
    touched: list[Main34Item] = []
    by_item_id: dict[str, Main34Item] = {}
    for item_id, title, source_images, cur_images, scanned_status in records:
        existing = by_item_id.get(item_id)
        if existing is None:
            existing = (
                await db.execute(
                    select(Main34Item).where(
                        Main34Item.store_id == store_id,
                        Main34Item.item_id == item_id,
                    )
                )
            ).scalar_one_or_none()
        src_json = json.dumps(source_images, ensure_ascii=False)
        cur_json = json.dumps(cur_images, ensure_ascii=False)
        if existing is None:
            row = Main34Item(
                store_id=store_id,
                item_id=item_id,
                title=title,
                source_images=src_json,
                current_3_4_images=cur_json,
                status=scanned_status,
                last_scanned_at=now,
                created_at=now,
                updated_at=now,
            )
            db.add(row)
            by_item_id[item_id] = row
            touched.append(row)
        else:
            existing.title = title or existing.title
            existing.source_images = src_json
            existing.current_3_4_images = cur_json
            existing.last_scanned_at = now
            existing.updated_at = now
            if existing.status in _RESCANNABLE_STATUSES:
                existing.status = scanned_status
            by_item_id[item_id] = existing
            if existing not in touched:
                touched.append(existing)

    await db.commit()
    for row in touched:
        await db.refresh(row)
    return touched


async def _call_orchestrator(
    orchestrate: CandidateGeneratorFn,
    db: AsyncSession,
    store_id: str,
    item_id: str,
    *,
    fetcher: FetcherLike,
    allow_retry: bool,
    automatic: bool,
    after_iso: str | None,
):
    kwargs: dict[str, Any] = {
        'fetcher': fetcher,
        'allow_retry': allow_retry,
        'automatic': automatic,
    }
    try:
        sig = inspect.signature(orchestrate)
        accepts_kw = any(
            p.kind == inspect.Parameter.VAR_KEYWORD
            for p in sig.parameters.values()
        )
        if 'clock' in sig.parameters or accepts_kw:
            kwargs['clock'] = monotonic_iso_clock(after_iso)
    except (TypeError, ValueError):
        pass
    return await orchestrate(db, store_id, item_id, **kwargs)


async def _revert_failed_generation(
    db: AsyncSession,
    item: Main34Item,
    fallback_status: WorkbenchItemStatus,
    detail: str,
) -> None:
    await db.refresh(item)
    if fallback_status == WorkbenchItemStatus.MISSING_3_4:
        if item.status == WorkbenchItemStatus.GENERATING.value:
            cand = await repo.latest_candidate(db, item.id)
            fallback = transition(
                repo.snapshot_from_records(item, cand),
                WorkbenchItemStatus.MISSING_3_4,
            )
            item.status = fallback.status.value
    else:
        item.status = fallback_status.value
    item.last_error = detail
    item.updated_at = repo.now_iso()
    await db.commit()
    await db.refresh(item)


async def _run_generation_step(
    db: AsyncSession,
    store_id: str,
    item: Main34Item,
    next_snap: ItemStateSnapshot,
    *,
    fallback_status: WorkbenchItemStatus,
    after_iso: str | None,
    fetcher: FetcherLike,
    orchestrate: CandidateGeneratorFn,
    allow_retry: bool,
    automatic: bool,
) -> WorkbenchItemOut:
    item.status = next_snap.status.value
    item.auto_retry_count = next_snap.auto_retry_count
    item.last_error = None
    item.updated_at = repo.now_iso()
    await db.commit()
    await db.refresh(item)

    try:
        await _call_orchestrator(
            orchestrate,
            db,
            store_id,
            item.item_id,
            fetcher=fetcher,
            allow_retry=allow_retry,
            automatic=automatic,
            after_iso=after_iso,
        )
    except OrchestrationConflictError as exc:
        await _revert_failed_generation(db, item, fallback_status, str(exc))
        raise HTTPException(status_code=409, detail=str(exc))
    except OrchestrationError as exc:
        await _revert_failed_generation(db, item, fallback_status, str(exc))

    await db.refresh(item)
    return repo.item_to_out(
        item,
        latest_candidate=await repo.latest_candidate(db, item.id),
        latest_writeback=await repo.latest_writeback(db, item.id),
    )


@actions_router.post('/scan', response_model=ScanResponse)
async def trigger_scan(
    store_id: str,
    body: ScanRequest = Body(default_factory=ScanRequest),
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
    scan_driver: CdpScanDriver | QianniuScanTransport | None = Depends(
        get_scan_driver
    ),
):
    """Scan Qianniu inventory via injected CDP driver or surface human gate."""
    await repo.require_taobao_store(db, store_id)
    now = repo.now_iso()

    if body.items:
        touched = await _upsert_scan_entries(db, store_id, body.items, now)
        return ScanResponse(
            ok=True,
            store_id=store_id,
            scanned_count=len(touched),
            gate_resolution=GateResolution.RESOLVED.value,
            last_scanned_at=now,
            counts=await repo.build_counts(db, store_id),
            items=await repo.hydrate_items(db, touched),
        )

    if scan_driver is None:
        return ScanResponse(
            ok=False,
            store_id=store_id,
            scanned_count=0,
            gate_resolution=GateResolution.HUMAN_REQUIRED.value,
            detail=(
                'SCANNER_UNAVAILABLE: No verified Qianniu scanner injected; '
                'provide scanned item records to inventory'
            ),
            counts=await repo.build_counts(db, store_id),
            items=[],
        )

    scan_result = await scan_store_inventory(scan_driver)
    if not scan_result.ok:
        return ScanResponse(
            ok=False,
            store_id=store_id,
            scanned_count=0,
            gate_resolution=GateResolution.HUMAN_REQUIRED.value,
            detail=format_scan_error_detail(scan_result.error),
            counts=await repo.build_counts(db, store_id),
            items=[],
        )

    touched = await _upsert_scan_entries(db, store_id, scan_result.items, now)
    anomaly_detail = (
        f'ANOMALIES: {len(scan_result.anomalies)} item(s) with 0 source 1:1 '
        'images'
        if scan_result.anomalies
        else None
    )
    return ScanResponse(
        ok=True,
        store_id=store_id,
        scanned_count=len(touched),
        gate_resolution=GateResolution.RESOLVED.value,
        detail=anomaly_detail,
        last_scanned_at=now,
        counts=await repo.build_counts(db, store_id),
        items=await repo.hydrate_items(db, touched),
    )


@actions_router.post(
    '/items/{item_id}/generate', response_model=WorkbenchItemOut
)
async def start_item_generation(
    store_id: str,
    item_id: str,
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
    fetcher: FetcherLike = Depends(get_source_fetcher),
    orchestrate: CandidateGeneratorFn = Depends(get_candidate_generator),
):
    """Transition into GENERATING and run candidate generation orchestrator."""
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
    return await _run_generation_step(
        db,
        store_id,
        item,
        next_snap,
        fallback_status=WorkbenchItemStatus.MISSING_3_4,
        after_iso=candidate.created_at if candidate else None,
        fetcher=fetcher,
        orchestrate=orchestrate,
        allow_retry=False,
        automatic=False,
    )


@actions_router.post(
    '/items/{item_id}/ai-review', response_model=AIReviewResponse
)
async def trigger_ai_review(
    store_id: str,
    item_id: str,
    body: AIReviewRequest = Body(default_factory=AIReviewRequest),
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
    reviewer: VisionReviewer | None = Depends(get_vision_reviewer),
    fetcher: FetcherLike = Depends(get_source_fetcher),
    orchestrate: CandidateGeneratorFn = Depends(get_candidate_generator),
):
    """Run deterministic + vision AI review; auto-retry regenerates up to 2x."""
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
        reject_reason = '; '.join(review_result.reasons) or 'ai_rejected'
        item.last_error = reject_reason
        if body.auto_retry:
            decision = handle_ai_rejection_retry(next_snap, automatic=True)
            if decision.auto_retried:
                item.status = WorkbenchItemStatus.AI_REJECTED.value
                item.auto_retry_count = next_snap.auto_retry_count
                item.updated_at = repo.now_iso()
                await db.commit()
                await db.refresh(item)
                try:
                    await _call_orchestrator(
                        orchestrate,
                        db,
                        store_id,
                        item.item_id,
                        fetcher=fetcher,
                        allow_retry=True,
                        automatic=True,
                        after_iso=candidate.created_at,
                    )
                    auto_retried = True
                except OrchestrationError as exc:
                    await _revert_failed_generation(
                        db, item, WorkbenchItemStatus.MISSING_3_4, str(exc)
                    )
                    parked = not can_auto_retry(
                        item.auto_retry_count, DEFAULT_MAX_AUTO_RETRIES
                    )
            else:
                item.status = decision.snapshot.status.value
                item.auto_retry_count = decision.snapshot.auto_retry_count
                item.updated_at = repo.now_iso()
                await db.commit()
                parked = decision.parked
        else:
            item.status = next_snap.status.value
            item.auto_retry_count = next_snap.auto_retry_count
            item.updated_at = repo.now_iso()
            await db.commit()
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
        latest_candidate=await repo.latest_candidate(db, item.id),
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


@actions_router.post('/items/{item_id}/retry', response_model=WorkbenchItemOut)
async def retry_item_generation(
    store_id: str,
    item_id: str,
    body: RetryRequest = Body(default_factory=RetryRequest),
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
    fetcher: FetcherLike = Depends(get_source_fetcher),
    orchestrate: CandidateGeneratorFn = Depends(get_candidate_generator),
):
    """Regenerate 3:4 candidates from a rejected or skipped item."""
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

    return await _run_generation_step(
        db,
        store_id,
        item,
        next_snap,
        fallback_status=snap.status,
        after_iso=candidate.created_at if candidate else None,
        fetcher=fetcher,
        orchestrate=orchestrate,
        allow_retry=True,
        automatic=body.automatic,
    )


@actions_router.post('/items/{item_id}/skip', response_model=WorkbenchItemOut)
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


@actions_router.post(
    '/items/{item_id}/human-review', response_model=WorkbenchItemOut
)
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
