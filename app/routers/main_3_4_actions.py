"""Action endpoints (scan, generate, review, retry, skip, plan) for 3:4 workbench."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
import json
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.config import AI_BOT_ROLE
from app.database import get_db
from app.main_3_4 import repository as repo
from app.main_3_4.ai_generator import extract_generation_request_kwargs
from app.main_3_4.ai_orchestration import (
    merge_retry_generation_kwargs,
    resolve_candidate_generation_method,
    run_orchestrator_with_ai,
)
from app.main_3_4.orchestrator import (
    FetcherLike,
    OrchestrationConflictError,
    OrchestrationError,
)
from app.main_3_4.review import AIReviewResult, VisionReviewer, run_ai_review
from app.main_3_4.scan_transport import (
    CdpScanDriver,
    scan_store_inventory,
    upsert_scan_entries,
)
from app.main_3_4.scanner import QianniuScanTransport, ScannedWorkbenchItem
from app.main_3_4.schemas import (
    AIReviewRequest,
    AIReviewResponse,
    GenerateRequest,
    HumanReviewRequest,
    RetryRequest,
    ScanItemInput,
    ScanRequest,
    ScanResponse,
    WorkbenchItemOut,
    WritebackPlanResponse,
)
from app.main_3_4.slot_state import (
    candidate_human_decision,
    compute_human_review_item_outcome,
    infer_implicit_retry_slots,
    missing_unfilled_slots_for_resume,
    parse_slot_occupancy,
    resolve_retry_next_snapshot,
    select_active_candidates_by_slot,
    select_primary_candidate,
    validate_explicit_retry_slots,
)
from app.main_3_4.slot_utils import (
    build_human_review_record,
    build_slot_retry_plan,
    collect_active_ai_review_summary,
    effective_slot_index,
    filter_supported_kwargs,
    format_ai_reject_reason,
    reference_images_for_candidate,
    select_primary_ai_review_candidate,
)
from app.main_3_4.state import (
    DEFAULT_MAX_AUTO_RETRIES,
    AIOutcome,
    HumanDecision,
    ItemStateSnapshot,
    RetryLimitExceededError,
    StateTransitionError,
    WorkbenchItemStatus,
    aggregate_item_ai_status,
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
from app.models.main_3_4 import Main34Candidate, Main34Item
from app.models.user import User
from app.taobao_publish.submit_contract import GateResolution

actions_router = APIRouter()


def _refuse_task_agent(user: User) -> None:
    if user.role == AI_BOT_ROLE:
        raise HTTPException(
            status_code=403,
            detail=(
                'Only a human user in the web UI can confirm or reject '
                'a 3:4 candidate image'
            ),
        )


async def _upsert_scan_entries(
    db: AsyncSession,
    store_id: str,
    entries: Sequence[ScanItemInput | ScannedWorkbenchItem],
    now: str,
) -> list[Main34Item]:
    try:
        return await upsert_scan_entries(db, store_id, entries, now)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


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
    slot_opts: Mapping[str, Any] | None = None,
    extra_kwargs: Mapping[str, Any] | None = None,
):
    optional: dict[str, Any] = {'clock': monotonic_iso_clock(after_iso)}
    if slot_opts:
        optional.update(slot_opts)
    return await run_orchestrator_with_ai(
        orchestrate,
        db,
        store_id,
        item_id,
        base_kwargs={
            'fetcher': fetcher,
            'allow_retry': allow_retry,
            'automatic': automatic,
        },
        optional_kwargs=optional,
        generation_kwargs=extra_kwargs,
    )


async def _revert_failed_generation(
    db: AsyncSession,
    item: Main34Item,
    fallback_status: WorkbenchItemStatus,
    detail: str,
) -> None:
    await db.refresh(item)
    if (
        fallback_status == WorkbenchItemStatus.MISSING_3_4
        and item.status == WorkbenchItemStatus.GENERATING.value
    ):
        cand = await repo.latest_candidate(db, item.id)
        item.status = transition(
            repo.snapshot_from_records(item, cand),
            WorkbenchItemStatus.MISSING_3_4,
        ).status.value
    elif fallback_status != WorkbenchItemStatus.MISSING_3_4:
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
    slot_opts: Mapping[str, Any] | None = None,
    generation_kwargs: Mapping[str, Any] | None = None,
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
            slot_opts=slot_opts,
            extra_kwargs=generation_kwargs,
        )
    except OrchestrationConflictError as exc:
        await _revert_failed_generation(db, item, fallback_status, str(exc))
        raise HTTPException(status_code=409, detail=str(exc))
    except OrchestrationError as exc:
        await _revert_failed_generation(db, item, fallback_status, str(exc))
    await db.refresh(item)
    return await repo.hydrate_item(db, item)


async def _scan_human_gate(
    db: AsyncSession, store_id: str, detail: str
) -> ScanResponse:
    return ScanResponse(
        ok=False,
        store_id=store_id,
        scanned_count=0,
        gate_resolution=GateResolution.HUMAN_REQUIRED.value,
        detail=detail,
        counts=await repo.build_counts(db, store_id),
        items=[],
    )


def _build_scan_ok_response(
    store_id: str,
    now: str,
    counts: dict[str, int],
    items: list[WorkbenchItemOut],
    detail: str | None = None,
) -> ScanResponse:
    return ScanResponse(
        ok=True,
        store_id=store_id,
        scanned_count=len(items),
        gate_resolution=GateResolution.RESOLVED.value,
        detail=detail,
        last_scanned_at=now,
        counts=counts,
        items=items,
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
        return _build_scan_ok_response(
            store_id,
            now,
            await repo.build_counts(db, store_id),
            await repo.hydrate_items(db, touched),
        )
    if scan_driver is None:
        return await _scan_human_gate(
            db,
            store_id,
            'SCANNER_UNAVAILABLE: No verified Qianniu scanner injected; '
            'provide scanned item records to inventory',
        )
    scan_result = await scan_store_inventory(scan_driver)
    if not scan_result.ok:
        return await _scan_human_gate(
            db, store_id, format_scan_error_detail(scan_result.error)
        )
    touched = await _upsert_scan_entries(db, store_id, scan_result.items, now)
    anomaly_detail = (
        f'ANOMALIES: {len(scan_result.anomalies)} item(s) with 0 source 1:1 '
        'images'
        if scan_result.anomalies
        else None
    )
    return _build_scan_ok_response(
        store_id,
        now,
        await repo.build_counts(db, store_id),
        await repo.hydrate_items(db, touched),
        detail=anomaly_detail,
    )


@actions_router.post(
    '/items/{item_id}/generate', response_model=WorkbenchItemOut
)
async def start_item_generation(
    store_id: str,
    item_id: str,
    body: GenerateRequest = Body(default_factory=GenerateRequest),
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
    fetcher: FetcherLike = Depends(get_source_fetcher),
    orchestrate: CandidateGeneratorFn = Depends(get_candidate_generator),
):
    """Transition into GENERATING and generate empty 3:4 slots (resumable)."""
    await repo.require_taobao_store(db, store_id)
    item = await repo.find_item(db, store_id, item_id)
    all_cands = await repo.list_candidates(db, item.id)
    active = select_active_candidates_by_slot(all_cands)
    snap = repo.snapshot_from_records(item, select_primary_candidate(active))
    after_iso = max((c.created_at for c in all_cands), default=None)

    if snap.status == WorkbenchItemStatus.GENERATING:
        raise HTTPException(
            status_code=409, detail='Item generation is already in progress'
        )
    if snap.status in (
        WorkbenchItemStatus.UNSCANNED,
        WorkbenchItemStatus.MISSING_3_4,
    ):
        return await _run_generation_step(
            db,
            store_id,
            item,
            start_generation(snap, automatic=False),
            fallback_status=WorkbenchItemStatus.MISSING_3_4,
            after_iso=after_iso,
            fetcher=fetcher,
            orchestrate=orchestrate,
            allow_retry=False,
            automatic=False,
            generation_kwargs=extract_generation_request_kwargs(body),
        )
    if snap.status in (
        WorkbenchItemStatus.AI_REVIEWING,
        WorkbenchItemStatus.PENDING_HUMAN_REVIEW,
    ):
        missing = missing_unfilled_slots_for_resume(
            repo.parse_json_list(item.source_images),
            parse_slot_occupancy(item.slot_occupancy),
            active,
        )
        if missing:
            return await _run_generation_step(
                db,
                store_id,
                item,
                _status_snapshot_for_resume(snap),
                fallback_status=snap.status,
                after_iso=after_iso,
                fetcher=fetcher,
                orchestrate=orchestrate,
                allow_retry=False,
                automatic=False,
                slot_opts={
                    'target_slots': missing,
                    'resume_missing_slots': True,
                },
                generation_kwargs=extract_generation_request_kwargs(body),
            )
    raise HTTPException(
        status_code=409,
        detail=(
            'Start generation is only allowed from unscanned or '
            f'missing_3_4 status; got {snap.status.value}'
        ),
    )


def _status_snapshot_for_resume(
    snap: ItemStateSnapshot,
) -> ItemStateSnapshot:
    return ItemStateSnapshot(
        status=WorkbenchItemStatus.GENERATING,
        auto_retry_count=snap.auto_retry_count,
        max_auto_retries=snap.max_auto_retries,
    )


def _merge_retry_plan(
    all_cands: Sequence[Main34Candidate],
    target_slots: Sequence[int] | None,
    *,
    increment_retry: bool,
) -> dict[str, Any]:
    if not target_slots:
        return {'target_slots': None}
    overrides, counts = build_slot_retry_plan(
        all_cands, target_slots, increment_retry=increment_retry
    )
    return {
        'target_slots': list(target_slots),
        'slot_method_overrides': overrides or None,
        'slot_retry_counts': counts or None,
    }


async def _handle_ai_rejected_outcome(
    db: AsyncSession,
    store_id: str,
    item: Main34Item,
    snap: ItemStateSnapshot,
    all_cands: Sequence[Main34Candidate],
    rejected_cands: Sequence[Main34Candidate],
    fresh_results: Mapping[str, AIReviewResult],
    *,
    auto_retry: bool,
    fetcher: FetcherLike,
    orchestrate: CandidateGeneratorFn,
) -> tuple[bool, bool]:
    item.last_error = format_ai_reject_reason(
        rejected_cands, fresh_results, repo.parse_json_dict
    )
    next_snap = apply_ai_review(snap, AIOutcome.REJECT)
    if not auto_retry:
        item.status = next_snap.status.value
        item.auto_retry_count = next_snap.auto_retry_count
        item.updated_at = repo.now_iso()
        await db.commit()
        return False, not can_auto_retry(
            next_snap.auto_retry_count, next_snap.max_auto_retries
        )
    decision = handle_ai_rejection_retry(next_snap, automatic=True)
    if not decision.auto_retried:
        item.status = decision.snapshot.status.value
        item.auto_retry_count = decision.snapshot.auto_retry_count
        item.updated_at = repo.now_iso()
        await db.commit()
        return False, decision.parked

    item.status = WorkbenchItemStatus.AI_REJECTED.value
    item.auto_retry_count = next_snap.auto_retry_count
    item.updated_at = repo.now_iso()
    await db.commit()
    await db.refresh(item)
    slot_list = [effective_slot_index(c) for c in rejected_cands]
    retry_slots = (
        sorted({int(s) for s in slot_list if s is not None})
        if all(s is not None for s in slot_list)
        else None
    )
    try:
        await _call_orchestrator(
            orchestrate,
            db,
            store_id,
            item.item_id,
            fetcher=fetcher,
            allow_retry=True,
            automatic=True,
            after_iso=max((c.created_at for c in all_cands), default=None),
            slot_opts=_merge_retry_plan(
                all_cands, retry_slots, increment_retry=True
            ),
            extra_kwargs=merge_retry_generation_kwargs(None, all_cands),
        )
        return True, False
    except OrchestrationError as exc:
        await _revert_failed_generation(
            db, item, WorkbenchItemStatus.MISSING_3_4, str(exc)
        )
        return False, not can_auto_retry(
            item.auto_retry_count, DEFAULT_MAX_AUTO_RETRIES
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
    """Run per-slot deterministic + reference-paired vision AI review."""
    await repo.require_taobao_store(db, store_id)
    item = await repo.find_item(db, store_id, item_id)
    all_cands = await repo.list_candidates(db, item.id)
    active = select_active_candidates_by_slot(all_cands)

    if body.candidate_id:
        to_review = [await repo.target_candidate(db, item, body.candidate_id)]
    else:
        if not active:
            raise HTTPException(
                status_code=404, detail='No candidate image attached for item'
            )
        unreviewed = [c for c in active if c.ai_review is None]
        to_review = unreviewed if unreviewed else active

    snap = repo.snapshot_from_records(item, to_review[0])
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

    sources = repo.parse_json_list(item.source_images)
    fresh_results: dict[str, AIReviewResult] = {}
    for cand in to_review:
        resolved_path = await asyncio.to_thread(
            repo.resolve_candidate_path, cand
        )
        refs = reference_images_for_candidate(
            cand, sources, repo.parse_json_list
        )
        cand_method = cand.generation_method or resolve_candidate_generation_method(
            cand
        )
        strict = cand_method.strip().lower() == 'ai'
        res = await run_ai_review(
            resolved_path,
            item_id=item.item_id,
            title=item.title,
            reference_images=refs,
            reviewer=reviewer,
            slot_index=effective_slot_index(cand),
            generation_method=cand_method,
            strict_text_check=strict,
        )
        cand.ai_review = json.dumps(
            res.model_dump(mode='json'), ensure_ascii=False
        )
        await db.commit()
        await db.refresh(cand)
        fresh_results[cand.candidate_id] = res

    review_entries, verdicts, rejected_cands, has_unreviewed = (
        collect_active_ai_review_summary(
            active or to_review, fresh_results, repo.parse_json_dict
        )
    )

    agg_status = aggregate_item_ai_status(
        verdicts, has_unreviewed_slots=has_unreviewed
    )
    if agg_status == WorkbenchItemStatus.AI_REJECTED:
        auto_retried, parked = await _handle_ai_rejected_outcome(
            db,
            store_id,
            item,
            snap,
            all_cands,
            rejected_cands,
            fresh_results,
            auto_retry=body.auto_retry,
            fetcher=fetcher,
            orchestrate=orchestrate,
        )
    else:
        auto_retried, parked = False, False
        item.last_error = None
        item.status = agg_status.value
        item.auto_retry_count = snap.auto_retry_count
        item.updated_at = repo.now_iso()
        await db.commit()

    await db.refresh(item)
    primary_cand = select_primary_ai_review_candidate(
        to_review, rejected_cands, fresh_results, body.candidate_id
    )
    await db.refresh(primary_cand)
    return AIReviewResponse(
        item=await repo.hydrate_item(db, item),
        candidate=repo.candidate_to_out(store_id, primary_cand),
        review=fresh_results[primary_cand.candidate_id],
        reviews=review_entries,
        auto_retry_eligible=can_auto_retry(
            item.auto_retry_count, DEFAULT_MAX_AUTO_RETRIES
        ),
        auto_retried=auto_retried,
        parked=parked,
    )


async def _resolve_retry_target_slots(
    db: AsyncSession,
    item: Main34Item,
    body: RetryRequest,
    active: Sequence[Main34Candidate],
) -> tuple[list[int] | None, bool]:
    sources = repo.parse_json_list(item.source_images)
    occupancy = parse_slot_occupancy(item.slot_occupancy)
    if not (body.slot_indices or body.candidate_ids):
        return (
            infer_implicit_retry_slots(item.status, sources, occupancy, active),
            False,
        )
    raw_slots = list(body.slot_indices or ())
    for cid in body.candidate_ids or ():
        cand = await repo.target_candidate(db, item, cid)
        s_idx = effective_slot_index(cand)
        if s_idx is not None:
            raw_slots.append(s_idx)
    if not raw_slots:
        return None, True
    try:
        validated = validate_explicit_retry_slots(raw_slots, sources, occupancy)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return sorted(validated), True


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
    """Regenerate rejected or explicitly selected 3:4 slots."""
    await repo.require_taobao_store(db, store_id)
    item = await repo.find_item(db, store_id, item_id)
    all_cands = await repo.list_candidates(db, item.id)
    active = select_active_candidates_by_slot(all_cands)
    snap = repo.snapshot_from_records(item, select_primary_candidate(active))

    target_slots, explicit = await _resolve_retry_target_slots(
        db, item, body, active
    )
    has_human_rejected = any(
        candidate_human_decision(c) is HumanDecision.REJECT for c in active
    )
    try:
        next_snap = resolve_retry_next_snapshot(
            snap,
            automatic=body.automatic,
            explicit_subset=explicit,
            has_human_rejected=has_human_rejected,
        )
    except (RetryLimitExceededError, StateTransitionError) as exc:
        raise HTTPException(status_code=409, detail=str(exc))

    return await _run_generation_step(
        db,
        store_id,
        item,
        next_snap,
        fallback_status=snap.status,
        after_iso=max((c.created_at for c in all_cands), default=None),
        fetcher=fetcher,
        orchestrate=orchestrate,
        allow_retry=True,
        automatic=body.automatic,
        slot_opts=_merge_retry_plan(
            all_cands, target_slots, increment_retry=body.automatic
        ),
        generation_kwargs=merge_retry_generation_kwargs(body, all_cands),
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
    snap = repo.snapshot_from_records(
        item, await repo.latest_candidate(db, item.id)
    )
    try:
        next_snap = transition(snap, WorkbenchItemStatus.SKIPPED)
    except StateTransitionError as exc:
        raise HTTPException(status_code=409, detail=str(exc))

    item.status = next_snap.status.value
    item.updated_at = repo.now_iso()
    await db.commit()
    await db.refresh(item)
    return await repo.hydrate_item(db, item)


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
    """Record explicit per-slot human approval or rejection (never writes)."""
    _refuse_task_agent(user)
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

    for cand in targeted:
        try:
            apply_human_review(
                repo.snapshot_from_records(item, cand),
                HumanDecision(body.decision),
            )
        except StateTransitionError as exc:
            raise HTTPException(status_code=409, detail=str(exc))

    now, note = repo.now_iso(), body.note.strip()
    payload = build_human_review_record(
        body.decision, note, body.checklist, user.id, now
    )
    for cand in targeted:
        cand.human_review = payload
    active = select_active_candidates_by_slot(
        await repo.list_candidates(db, item.id)
    )
    item.status, item.last_error = compute_human_review_item_outcome(
        body.decision,
        note,
        repo.parse_json_list(item.source_images),
        parse_slot_occupancy(item.slot_occupancy),
        active,
    )
    item.updated_at = now
    await db.commit()
    await db.refresh(item)
    return await repo.hydrate_item(db, item)


@actions_router.get(
    '/items/{item_id}/writeback-plan', response_model=WritebackPlanResponse
)
async def get_writeback_plan(
    store_id: str,
    item_id: str,
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    """Return ordered per-slot confirmed candidates ready for writeback."""
    await repo.require_taobao_store(db, store_id)
    item = await repo.find_item(db, store_id, item_id)
    return repo.build_writeback_plan(
        item, await repo.list_candidates(db, item.id)
    )
