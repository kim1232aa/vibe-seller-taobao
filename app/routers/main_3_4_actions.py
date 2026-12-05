"""Action endpoints (scan, generate, review, retry, skip, plan) for 3:4 workbench."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
import json
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.config import AI_BOT_ROLE
from app.database import get_db
from app.main_3_4 import repository as repo
from app.main_3_4.ai_generator import extract_generation_request_kwargs
from app.main_3_4.ai_orchestration import (
    extract_slot_feedback_from_candidates,
    extract_slot_previous_prompts,
    merge_retry_generation_kwargs,
    resolve_candidate_generation_method,
    run_orchestrator_with_ai,
)
from app.main_3_4.concurrency import REVIEW_SLOT_CONCURRENCY
from app.main_3_4.item_claims import claim_workbench_item
from app.main_3_4.orchestrator import (
    FetcherLike,
    OrchestrationConflictError,
    OrchestrationError,
)
from app.main_3_4.review import AIReviewResult, VisionReviewer, run_ai_review
from app.main_3_4.review_concurrency import review_slot_results
from app.main_3_4.reviewer_select import review_targets, reviewer_for_model
from app.main_3_4.scan_transport import CdpScanDriver, execute_store_scan
from app.main_3_4.scanner import QianniuScanTransport
from app.main_3_4.schemas import (
    AIReviewRequest,
    AIReviewResponse,
    GenerateRequest,
    HumanReviewRequest,
    RetryRequest,
    ScanRequest,
    ScanResponse,
    WorkbenchItemOut,
    WritebackPlanResponse,
)
from app.main_3_4.slot_state import (
    can_approve_candidate,
    candidate_ai_verdict,
    candidate_human_decision,
    compute_human_review_item_outcome,
    missing_unfilled_slots_for_resume,
    parse_slot_occupancy,
    resolve_retry_next_snapshot,
    reviewable_candidates,
    select_active_candidates_by_slot,
    select_primary_candidate,
)
from app.main_3_4.slot_state_candidates import candidate_human_takeover
from app.main_3_4.slot_utils import (
    build_human_review_record,
    candidate_reference_slots,
    candidate_target_aspect,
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
    _unwrap_dep,
    format_scan_error_detail,
    get_browser_manager,
    get_candidate_generator,
    get_mtop_scan_transport,
    get_scan_driver,
    get_source_fetcher,
    get_vision_reviewer,
    monotonic_iso_clock,
    resolve_managed_mtop_cookies,
)
from app.models.main_3_4 import Main34Candidate, Main34Item
from app.models.user import User
from app.routers.main_3_4_action_helpers import (
    explicit_generate_slot_opts as _explicit_generate_slot_opts,
    merge_retry_plan as _merge_retry_plan,
    resolve_retry_target_slots as _resolve_retry_target_slots,
)
from app.routers.main_3_4_video_status import apply_scanned_video_status

actions_router = APIRouter()


async def _human_review_operator(user: User = Depends(get_current_user)) -> User:
    if user.role == AI_BOT_ROLE:
        raise HTTPException(
            status_code=403,
            detail=(
                'Only a human user in the web UI can confirm or reject '
                'a 3:4 candidate image'
            ),
        )
    return user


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


@actions_router.post('/scan', response_model=ScanResponse)
async def trigger_scan(
    store_id: str,
    body: ScanRequest = Body(default_factory=ScanRequest),
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
    scan_driver: CdpScanDriver | QianniuScanTransport | None = Depends(
        get_scan_driver
    ),
    mtop_transport: Any = Depends(get_mtop_scan_transport),
    manager: Any = Depends(get_browser_manager),
):
    """Scan Qianniu inventory progressively via MTOP or CDP fallback."""
    manager = _unwrap_dep(manager, get_browser_manager)
    scan = await execute_store_scan(
        db,
        store_id,
        body,
        scan_driver=scan_driver,
        mtop_transport=_unwrap_dep(mtop_transport, get_mtop_scan_transport),
        manager=manager,
        cookies_resolver=resolve_managed_mtop_cookies,
        error_formatter=format_scan_error_detail,
    )
    if body.items or not scan.ok or not scan.items:
        return scan
    store = await repo.require_taobao_store(db, store_id)
    return await apply_scanned_video_status(db, store, manager, scan)


@actions_router.post(
    '/items/{item_id}/generate', response_model=WorkbenchItemOut
)
async def start_item_generation(
    store_id: str,
    body: GenerateRequest = Body(default_factory=GenerateRequest),
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
    fetcher: FetcherLike = Depends(get_source_fetcher),
    orchestrate: CandidateGeneratorFn = Depends(get_candidate_generator),
    item: Main34Item = Depends(claim_workbench_item),
):
    """Transition into GENERATING and generate empty 3:4 slots (resumable)."""
    all_cands = await repo.list_candidates(db, item.id)
    active = select_active_candidates_by_slot(all_cands)
    snap = repo.snapshot_from_records(item, select_primary_candidate(active))
    after_iso = max((c.created_at for c in all_cands), default=None)

    if snap.status == WorkbenchItemStatus.GENERATING:
        raise HTTPException(
            status_code=409, detail='Item generation is already in progress'
        )
    has_explicit = any(
        val is not None
        for val in (
            body.slot_indices,
            body.borrow_source_slot,
            body.reference_slots,
            body.target_aspect,
        )
    )
    if snap.status in (
        WorkbenchItemStatus.UNSCANNED,
        WorkbenchItemStatus.MISSING_3_4,
    ):
        slot_opts = (
            _explicit_generate_slot_opts(item, body) if has_explicit else None
        )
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
            slot_opts=slot_opts,
            generation_kwargs=extract_generation_request_kwargs(body),
        )
    if snap.status in (
        WorkbenchItemStatus.AI_REVIEWING,
        WorkbenchItemStatus.PENDING_HUMAN_REVIEW,
        WorkbenchItemStatus.PENDING_WRITEBACK,
        WorkbenchItemStatus.DONE,
    ):
        if has_explicit:
            slot_opts = _explicit_generate_slot_opts(
                item, body, resume_missing_slots=True
            )
        else:
            missing = missing_unfilled_slots_for_resume(
                repo.parse_json_list(item.source_images),
                parse_slot_occupancy(item.slot_occupancy),
                active,
            )
            slot_opts = (
                {'target_slots': missing, 'resume_missing_slots': True}
                if missing
                else None
            )
        if slot_opts is not None:
            gen_kwargs = extract_generation_request_kwargs(body)
            slot_feedback = extract_slot_feedback_from_candidates(
                all_cands,
                explicit_feedback=getattr(body, 'feedback', None),
                target_aspect=slot_opts.get('target_aspect'),
            )
            if slot_feedback:
                gen_kwargs['slot_feedback'] = slot_feedback
            slot_prev_prompts = extract_slot_previous_prompts(
                all_cands, target_aspect=slot_opts.get('target_aspect')
            )
            if slot_prev_prompts:
                gen_kwargs['slot_previous_prompts'] = slot_prev_prompts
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
                slot_opts=slot_opts,
                generation_kwargs=gen_kwargs,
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
    scoped: bool,
    fetcher: FetcherLike,
    orchestrate: CandidateGeneratorFn,
) -> tuple[bool, bool]:
    item.last_error = format_ai_reject_reason(
        rejected_cands, fresh_results, repo.parse_json_dict
    )
    if scoped:
        rejected_cands = [
            c
            for c in rejected_cands
            if c.candidate_id in fresh_results
            and effective_slot_index(c) is not None
        ]
    next_snap = apply_ai_review(snap, AIOutcome.REJECT)
    if not auto_retry or not rejected_cands:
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
    sources = repo.parse_json_list(item.source_images)
    groups: dict[str, list[Main34Candidate]] = {}
    for cand in rejected_cands:
        groups.setdefault(candidate_target_aspect(cand), []).append(cand)
    after_iso = max((c.created_at for c in all_cands), default=None)
    retried = False
    errors = []
    for aspect, candidates in groups.items():
        history = [c for c in all_cands if candidate_target_aspect(c) == aspect]
        slots = {effective_slot_index(c) for c in candidates}
        retry_slots = (
            None if None in slots else sorted(s for s in slots if s is not None)
        )
        options = _merge_retry_plan(
            history, retry_slots, increment_retry=True, sources=sources
        )
        references = {}
        for candidate in candidates:
            slot = effective_slot_index(candidate)
            refs = candidate_reference_slots(candidate, sources)
            if slot is not None and refs:
                references[slot] = refs
        if references:
            options['slot_reference_slots'] = references
        options['target_aspect'] = aspect
        if item.status != WorkbenchItemStatus.AI_REJECTED.value:
            item.status = WorkbenchItemStatus.AI_REJECTED.value
            await db.commit()
        try:
            await _call_orchestrator(
                orchestrate,
                db,
                store_id,
                item.item_id,
                fetcher=fetcher,
                allow_retry=True,
                automatic=not retried,
                after_iso=after_iso,
                slot_opts=options,
                extra_kwargs=merge_retry_generation_kwargs(None, history),
            )
        except OrchestrationError as exc:
            errors.append(str(exc))
            await _revert_failed_generation(
                db,
                item,
                WorkbenchItemStatus.AI_REVIEWING
                if retried
                else WorkbenchItemStatus.MISSING_3_4,
                str(exc),
            )
        else:
            retried = True
            after_iso = item.updated_at
    if retried and errors:
        item.last_error = '；'.join(errors)
        await db.commit()
    return retried, not retried and not can_auto_retry(
        item.auto_retry_count, DEFAULT_MAX_AUTO_RETRIES
    )


@actions_router.post(
    '/items/{item_id}/ai-review', response_model=AIReviewResponse
)
async def trigger_ai_review(
    store_id: str,
    body: AIReviewRequest = Body(default_factory=AIReviewRequest),
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
    reviewer: VisionReviewer | None = Depends(get_vision_reviewer),
    fetcher: FetcherLike = Depends(get_source_fetcher),
    orchestrate: CandidateGeneratorFn = Depends(get_candidate_generator),
    item: Main34Item = Depends(claim_workbench_item),
):
    """Run per-slot deterministic + reference-paired vision AI review."""
    reviewer = reviewer_for_model(reviewer, body.review_model)
    all_cands = await repo.list_candidates(db, item.id)
    active = select_active_candidates_by_slot(all_cands)
    human_owned = {
        cand.candidate_id for cand in active
        if candidate_ai_verdict(cand) is None and candidate_human_takeover(cand)
    }
    ai_targets = [cand for cand in active if cand.candidate_id not in human_owned]

    scoped = bool(body.candidate_id or body.slot_indices)
    if body.candidate_id:
        candidate = await repo.target_candidate(db, item, body.candidate_id)
        if candidate.candidate_id in human_owned:
            raise HTTPException(409, 'This candidate is awaiting human review')
        to_review = [candidate]
    else:
        to_review = review_targets(ai_targets, body.slot_indices)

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

    async def review(cand: Main34Candidate, reviewer: VisionReviewer | None):
        path = await asyncio.to_thread(repo.resolve_candidate_path, cand)
        method = cand.generation_method or resolve_candidate_generation_method(
            cand
        )
        review_kwargs = filter_supported_kwargs(
            run_ai_review,
            {
                'item_id': item.item_id,
                'title': item.title,
                'reference_images': reference_images_for_candidate(
                    cand, sources, repo.parse_json_list
                ),
                'reviewer': reviewer,
                'slot_index': effective_slot_index(cand),
                'generation_method': method,
                'strict_text_check': method.strip().lower() == 'ai',
            },
            {'target_aspect': candidate_target_aspect(cand)},
        )
        return await run_ai_review(path, **review_kwargs)

    for start in range(0, len(to_review), REVIEW_SLOT_CONCURRENCY):
        slots = to_review[start : start + REVIEW_SLOT_CONCURRENCY]
        async with review_slot_results(slots, reviewer, review) as results:
            async for cand, res in results:
                cand.ai_review = res.model_dump_json()
                await db.commit()
                await db.refresh(cand)
                fresh_results[cand.candidate_id] = res

    review_entries, verdicts, rejected_cands, has_unreviewed = (
        collect_active_ai_review_summary(
            ai_targets or to_review, fresh_results, repo.parse_json_dict
        )
    )

    if scoped:
        review_entries = [
            r for r in review_entries if r.candidate_id in fresh_results
        ]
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
            scoped=scoped,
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


@actions_router.post('/items/{item_id}/retry', response_model=WorkbenchItemOut)
async def retry_item_generation(
    store_id: str,
    body: RetryRequest = Body(default_factory=RetryRequest),
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
    fetcher: FetcherLike = Depends(get_source_fetcher),
    orchestrate: CandidateGeneratorFn = Depends(get_candidate_generator),
    item: Main34Item = Depends(claim_workbench_item),
):
    """Regenerate rejected or explicitly selected 3:4 slots."""
    all_cands = await repo.list_candidates(db, item.id)
    active = select_active_candidates_by_slot(all_cands)
    snap = repo.snapshot_from_records(item, select_primary_candidate(active))

    target_slots, explicit, resolved_aspect = await _resolve_retry_target_slots(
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

    slot_opts = _merge_retry_plan(
        all_cands,
        target_slots,
        increment_retry=body.automatic,
        sources=repo.parse_json_list(item.source_images),
        borrow_source_slot=body.borrow_source_slot,
    )
    if body.reference_slots is not None:
        slot_opts['reference_slots'] = list(body.reference_slots)
    if resolved_aspect is not None:
        slot_opts['target_aspect'] = resolved_aspect
    gen_kwargs = merge_retry_generation_kwargs(
        body, all_cands, target_aspect=resolved_aspect
    )
    if resolved_aspect is not None:
        gen_kwargs['target_aspect'] = resolved_aspect
    if body.reference_slots is not None:
        gen_kwargs['reference_slots'] = list(body.reference_slots)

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
        slot_opts=slot_opts,
        generation_kwargs=gen_kwargs,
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
    request: Request,
    body: HumanReviewRequest,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(_human_review_operator),
    item: Main34Item = Depends(claim_workbench_item),
):
    """Record explicit per-slot human approval or rejection (never writes)."""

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
    active = select_active_candidates_by_slot(await repo.list_candidates(db, item.id))
    eligible = reviewable_candidates(sources, occupancy, active)
    if any(c not in eligible for c in targeted):
        raise HTTPException(409, '候选图已被替换或该比例的格位已有图片，请刷新后核对。')
    takeovers = {c.candidate_id: candidate_human_takeover(c) for c in targeted}
    for cand in targeted:
        if body.decision == 'approve' and not can_approve_candidate(cand):
            raise HTTPException(409, '请先完成这张候选图的 AI 审核，已驳回的图需重做。')
        if takeovers[cand.candidate_id] and getattr(
            request.state, 'auth_via', ''
        ) not in ('session', 'no_auth'):
            raise HTTPException(403, 'Takeover review requires a human web session')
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
        takeover = takeovers[cand.candidate_id]
        cand.human_review = (
            json.dumps({**json.loads(payload), 'takeover': takeover}, ensure_ascii=False)
            if takeover else payload
        )
    item.status, item.last_error = compute_human_review_item_outcome(
        body.decision, note, sources, occupancy, eligible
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
