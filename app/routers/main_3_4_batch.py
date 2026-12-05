"""Submit, monitor, and cancel 3:4 workbench generation/review jobs."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from contextlib import asynccontextmanager
from functools import partial
import logging

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.database import async_session, get_db
from app.main_3_4 import repository as repo
from app.main_3_4.batch import (
    BatchBusyError,
    BatchCapacityError,
    BatchItem,
    BatchItemStatus,
    BatchJobOut,
    BatchManager,
    BatchStatus,
    NotifyProgress,
)
from app.main_3_4.concurrency import bind_generation_progress
from app.main_3_4.generator import MAX_MAIN_3_4_SLOTS
from app.main_3_4.item_claims import claim_item
from app.main_3_4.orchestrator import FetcherLike
from app.main_3_4.recovery import _recovered_snapshot
from app.main_3_4.review import AIReviewVerdict, VisionReviewer
from app.main_3_4.review_concurrency import bind_review_progress
from app.main_3_4.reviewer_select import reviewer_for_model
from app.main_3_4.schemas import AIReviewRequest, GenerateRequest, RetryRequest
from app.main_3_4.slot_state import (
    effective_slot_index,
    infer_implicit_retry_slots,
    parse_slot_occupancy,
    plan_generation_slots,
    select_active_candidates_by_slot,
)
from app.main_3_4.slot_utils import extract_borrowed_sources_by_slot
from app.main_3_4.state import WorkbenchItemStatus as Status
from app.main_3_4.wiring import (
    CandidateGeneratorFn,
    get_candidate_generator,
    get_source_fetcher,
    get_vision_reviewer,
)
from app.models.main_3_4 import Main34Candidate, Main34Item
from app.models.user import User
from app.routers.main_3_4_actions import (
    retry_item_generation,
    start_item_generation,
    trigger_ai_review,
)
from app.text_utils import SafeStr

logger = logging.getLogger(__name__)

_INITIAL = (Status.UNSCANNED, Status.MISSING_3_4)
_RETRYABLE = (Status.AI_REJECTED, Status.HUMAN_REJECTED, Status.SKIPPED)


class BatchRequest(GenerateRequest):
    item_ids: list[SafeStr] = Field(min_length=1, max_length=500)
    review_model: SafeStr | None = None


def get_batch_manager(app: FastAPI) -> BatchManager:
    manager = getattr(app.state, 'main_3_4_batches', None)
    if manager is None or manager.session_factory is not async_session:
        app.state.main_3_4_batches = BatchManager(async_session)
    return app.state.main_3_4_batches


@asynccontextmanager
async def _lifespan(app: FastAPI):
    manager = get_batch_manager(app)
    await manager.recover()
    try:
        yield
    finally:
        await manager.stop()


batch_router = APIRouter(prefix='/batch-jobs', lifespan=_lifespan)


def _estimate_target_slots(
    item: Main34Item,
    active_cands: Sequence[Main34Candidate],
    *,
    target_slots: Sequence[int] | None = None,
    borrow_source_slot: int | None = None,
) -> int:
    try:
        sources = repo.parse_json_list(item.source_images)
        occupancy = parse_slot_occupancy(item.slot_occupancy)
        if item.status in _INITIAL:
            return len(
                plan_generation_slots(
                    sources,
                    occupancy,
                    max_candidates=MAX_MAIN_3_4_SLOTS,
                    target_slots=target_slots,
                    borrow_source_slot=borrow_source_slot,
                )
            )
        if item.status in _RETRYABLE:
            if target_slots is not None:
                inherited = (
                    extract_borrowed_sources_by_slot(active_cands, sources)
                    if borrow_source_slot is None
                    else None
                )
                return len(
                    plan_generation_slots(
                        sources,
                        occupancy,
                        max_candidates=MAX_MAIN_3_4_SLOTS,
                        target_slots=target_slots,
                        borrow_source_slot=borrow_source_slot,
                        inherited_borrow_sources=inherited,
                    )
                )
            retry_slots = infer_implicit_retry_slots(
                item.status, sources, occupancy, active_cands
            )
            if retry_slots is not None:
                return len(retry_slots)
            if active_cands:
                return len(active_cands)
            return len(
                plan_generation_slots(
                    sources,
                    occupancy,
                    max_candidates=MAX_MAIN_3_4_SLOTS,
                    target_slots=None,
                )
            )
        if target_slots is not None and item.status in (
            Status.AI_REVIEWING.value,
            Status.PENDING_HUMAN_REVIEW.value,
        ):
            return len(
                plan_generation_slots(
                    sources,
                    occupancy,
                    max_candidates=MAX_MAIN_3_4_SLOTS,
                    target_slots=target_slots,
                    borrow_source_slot=borrow_source_slot,
                )
            )
    except ValueError:
        return 0
    return 0


async def _resolve_items(
    db: AsyncSession,
    store_id: str,
    refs: list[str],
    *,
    target_slots: Sequence[int] | None = None,
    borrow_source_slot: int | None = None,
) -> list[BatchItem]:
    rows = list(
        (
            await db.execute(
                select(Main34Item).where(
                    Main34Item.store_id == store_id,
                    Main34Item.id.in_(refs) | Main34Item.item_id.in_(refs),
                )
            )
        ).scalars()
    )
    retry_ids = [r.id for r in rows if r.status in _RETRYABLE]
    cands_by_item: dict[str, list[Main34Candidate]] = {}
    if retry_ids:
        cand_rows = list(
            (
                await db.execute(
                    select(Main34Candidate)
                    .where(Main34Candidate.workbench_item_id.in_(retry_ids))
                    .order_by(Main34Candidate.created_at.asc())
                )
            ).scalars()
        )
        for cand in cand_rows:
            cands_by_item.setdefault(cand.workbench_item_id, []).append(cand)

    matches: dict[str, BatchItem] = {}
    for row in rows:
        active = select_active_candidates_by_slot(cands_by_item.get(row.id, ()))
        entry = BatchItem(
            id=row.id,
            item_id=row.item_id,
            item_status=row.status,
            target_slots=_estimate_target_slots(
                row,
                active,
                target_slots=target_slots,
                borrow_source_slot=borrow_source_slot,
            ),
        )
        matches[row.id] = matches[row.item_id] = entry

    items: dict[str, BatchItem] = {}
    for ref in refs:
        target = matches.get(ref)
        if target is None:
            raise HTTPException(
                status_code=404, detail='Workbench item not found'
            )
        items.setdefault(target.id, target)
    return list(items.values())


async def _recover_cancelled_item(
    store_id: str,
    progress: BatchItem,
    detail: str,
) -> None:
    try:
        async with async_session() as db:
            with claim_item(store_id, progress.id):
                item = await db.get(Main34Item, progress.id)
                if item is None or item.status not in (
                    Status.GENERATING.value,
                    Status.AI_REVIEWING.value,
                ):
                    return
                cands = await repo.list_candidates(db, item.id)
                # A user cancel hands unreviewed images to the person; a
                # shutdown leaves them for the review worker at next boot.
                next_status = _recovered_snapshot(
                    item,
                    cands,
                    resume_ai_review=progress.status
                    is BatchItemStatus.INTERRUPTED,
                )
                if next_status is None:
                    return
                item.status = next_status.value
                item.last_error = detail
                item.updated_at = repo.now_iso()
                await db.commit()
                progress.item_status = item.status
    except Exception:
        logger.debug('Cancelled batch item recovery failed', exc_info=True)


async def _process_item(
    progress: BatchItem,
    notify: NotifyProgress,
    *,
    store_id: str,
    generation: GenerateRequest,
    retry: RetryRequest,
    fetcher: FetcherLike,
    orchestrate: CandidateGeneratorFn,
    reviewer: VisionReviewer | None,
    resuming: bool = False,
) -> None:
    already_produced = 0

    async def on_initial_gen(event: str, value: int) -> None:
        if event == 'planned':
            progress.target_slots = already_produced + value
        elif event == 'slot_produced':
            progress.produced_slots += 1
            progress.target_slots = max(
                progress.target_slots, progress.produced_slots
            )
        await notify()

    try:
        async with async_session() as db:
            with claim_item(store_id, progress.id):
                item = await db.get(Main34Item, progress.id)
                if item is None or item.store_id != store_id:
                    raise HTTPException(
                        status_code=404, detail='Item not found'
                    )
                progress.item_status = item.status
                deps = dict(
                    db=db, item=item, fetcher=fetcher, orchestrate=orchestrate
                )
                generate = None
                if resuming and item.status == Status.AI_REVIEWING:
                    active = select_active_candidates_by_slot(
                        await repo.list_candidates(db, item.id)
                    )
                    planned = plan_generation_slots(
                        repo.parse_json_list(item.source_images),
                        parse_slot_occupancy(item.slot_occupancy),
                        max_candidates=MAX_MAIN_3_4_SLOTS,
                        target_slots=generation.slot_indices,
                        borrow_source_slot=generation.borrow_source_slot,
                    )
                    existing = {effective_slot_index(c): c for c in active}
                    remaining = [
                        slot for slot in planned if slot not in existing
                    ]
                    already_produced = len(existing)
                    progress.produced_slots = already_produced
                    progress.reviewed_slots = sum(
                        c.ai_review is not None for c in active
                    )
                    if remaining:
                        generate = start_item_generation
                        generation_body = generation.model_copy(
                            update={'slot_indices': remaining}
                        )
                elif item.status in _INITIAL:
                    generate, generation_body = (
                        start_item_generation,
                        generation,
                    )
                elif item.status in _RETRYABLE:
                    generate, generation_body = retry_item_generation, retry
                elif (
                    (
                        generation.slot_indices is not None
                        or generation.borrow_source_slot is not None
                    )
                    and item.status
                    in (
                        Status.AI_REVIEWING.value,
                        Status.PENDING_HUMAN_REVIEW.value,
                    )
                    and not resuming
                ):
                    generate, generation_body = (
                        start_item_generation,
                        generation,
                    )
                elif resuming and item.status == Status.PENDING_HUMAN_REVIEW:
                    progress.status = BatchItemStatus.SUCCEEDED
                    return
                else:
                    progress.status = BatchItemStatus.SKIPPED
                    progress.target_slots = 0
                    progress.detail = f'Cannot generate from {item.status}'
                    return

                if generate is not None:
                    progress.status = BatchItemStatus.GENERATING
                    progress.produced_slots = already_produced
                    await notify()
                    with bind_generation_progress(on_initial_gen):
                        output = await generate(
                            store_id, generation_body, **deps
                        )
                else:
                    output = await repo.hydrate_item(db, item)
                if (
                    not progress.produced_slots
                    and output.status == Status.AI_REVIEWING
                ):
                    produced = len(output.candidates) or progress.target_slots
                    progress.target_slots = max(progress.target_slots, produced)
                    progress.produced_slots = produced
                progress.item_status = output.status
                progress.auto_retry_count = output.auto_retry_count
                if output.status != Status.AI_REVIEWING:
                    progress.status = BatchItemStatus.FAILED
                    progress.detail = (
                        output.last_error or 'No candidates generated'
                    )
                    return

                progress.status = BatchItemStatus.REVIEWING
                await notify()
                partial_error = (
                    output.last_error if generate is not None else None
                )
                for attempt in range(output.max_auto_retries + 2):

                    async def on_review(
                        event: str, value: int, *, round_idx: int = attempt
                    ) -> None:
                        if event == 'review_started':
                            if round_idx == 0:
                                progress.target_slots = max(
                                    progress.target_slots, value
                                )
                            else:
                                progress.reviewed_slots = max(
                                    0, progress.reviewed_slots - value
                                )
                        elif event == 'slot_reviewed':
                            limit = (
                                progress.target_slots
                                or progress.reviewed_slots + 1
                            )
                            progress.reviewed_slots = min(
                                limit, progress.reviewed_slots + 1
                            )
                        await notify()

                    async def on_retry_gen(event: str, value: int) -> None:
                        if event == 'planned':
                            progress.produced_slots = max(
                                0, progress.produced_slots - value
                            )
                        elif event == 'slot_produced':
                            limit = (
                                progress.target_slots
                                or progress.produced_slots + 1
                            )
                            progress.produced_slots = min(
                                limit, progress.produced_slots + 1
                            )
                        await notify()

                    with (
                        bind_review_progress(on_review),
                        bind_generation_progress(on_retry_gen),
                    ):
                        review = await trigger_ai_review(
                            store_id,
                            AIReviewRequest(auto_retry=True),
                            reviewer=reviewer,
                            **deps,
                        )
                    output = review.item
                    progress.item_status = output.status
                    progress.auto_retry_count = output.auto_retry_count
                    if (
                        not review.auto_retried
                        or output.status != Status.AI_REVIEWING
                    ):
                        break

                if progress.reviewed_slots == 0 and review.reviews:
                    progress.target_slots = max(
                        progress.target_slots, len(review.reviews)
                    )
                    progress.reviewed_slots = len(review.reviews)
                progress.review_verdict = review.review.verdict.value
                if any(
                    r.verdict == AIReviewVerdict.NEEDS_HUMAN
                    for r in review.reviews
                ):
                    progress.review_verdict = AIReviewVerdict.NEEDS_HUMAN.value
                if (
                    output.status == Status.PENDING_HUMAN_REVIEW
                    and not partial_error
                ):
                    progress.status = BatchItemStatus.SUCCEEDED
                    progress.detail = '; '.join(review.review.reasons) or None
                else:
                    progress.status = BatchItemStatus.FAILED
                    progress.detail = (
                        output.last_error
                        or partial_error
                        or f'Ended in {output.status}'
                    )
    except asyncio.CancelledError:
        if progress.status is BatchItemStatus.INTERRUPTED:
            await _recover_cancelled_item(
                store_id, progress, 'Server interrupted batch processing'
            )
        else:
            await _recover_cancelled_item(
                store_id, progress, 'Cancelled by user'
            )
            progress.status = BatchItemStatus.SKIPPED
            progress.detail = 'Cancelled by user'
        raise
    except HTTPException as exc:
        progress.status = (
            BatchItemStatus.SKIPPED
            if exc.status_code == 409
            and progress.status == BatchItemStatus.QUEUED
            else BatchItemStatus.FAILED
        )
        progress.detail = str(exc.detail)


@batch_router.post('', response_model=BatchJobOut, status_code=202)
async def create_batch_job(
    store_id: str,
    body: BatchRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
    fetcher: FetcherLike = Depends(get_source_fetcher),
    orchestrate: CandidateGeneratorFn = Depends(get_candidate_generator),
    reviewer: VisionReviewer | None = Depends(get_vision_reviewer),
):
    await repo.require_taobao_store(db, store_id)
    reviewer = reviewer_for_model(reviewer, body.review_model)
    if body.borrow_source_slot is not None and not body.slot_indices:
        raise HTTPException(
            status_code=400,
            detail='borrow_source_slot requires explicit target slots',
        )
    items = await _resolve_items(
        db,
        store_id,
        list(dict.fromkeys(body.item_ids)),
        target_slots=body.slot_indices,
        borrow_source_slot=body.borrow_source_slot,
    )
    return await _submit(
        get_batch_manager(request.app),
        store_id,
        user.id,
        items,
        body,
        fetcher,
        orchestrate,
        reviewer,
    )


async def _submit(
    manager: BatchManager,
    store_id: str,
    user_id: str,
    items: list[BatchItem],
    body: BatchRequest,
    fetcher: FetcherLike,
    orchestrate: CandidateGeneratorFn,
    reviewer: VisionReviewer | None,
    *,
    resuming: bool = False,
) -> BatchJobOut:
    options = body.model_dump(exclude={'item_ids'}, mode='json')
    process = partial(
        _process_item,
        store_id=store_id,
        generation=GenerateRequest.model_validate(options),
        retry=RetryRequest.model_validate(options),
        fetcher=fetcher,
        orchestrate=orchestrate,
        reviewer=reviewer,
        resuming=resuming,
    )
    try:
        job = await manager.submit(
            store_id,
            user_id,
            items,
            process,
            options=options,
        )
    except BatchBusyError:
        raise HTTPException(
            status_code=409, detail='A batch is already running for this store'
        )
    except BatchCapacityError:
        raise HTTPException(status_code=429, detail='The batch queue is full')
    return job.snapshot()


@batch_router.get('/latest', response_model=BatchJobOut | None)
async def latest_batch_job(
    store_id: str, request: Request, user: User = Depends(get_current_user)
):
    job = await get_batch_manager(request.app).get(store_id, user.id)
    return job.snapshot() if job else None


@batch_router.get('/{job_id}', response_model=BatchJobOut)
async def get_batch_job(
    store_id: str,
    job_id: str,
    request: Request,
    user: User = Depends(get_current_user),
):
    job = await get_batch_manager(request.app).get(store_id, user.id, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail='Batch job not found')
    return job.snapshot()


@batch_router.post('/{job_id}/cancel', response_model=BatchJobOut)
async def cancel_batch_job(
    store_id: str,
    job_id: str,
    request: Request,
    user: User = Depends(get_current_user),
):
    job = await get_batch_manager(request.app).cancel(store_id, user.id, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail='Batch job not found')
    return job.snapshot()


@batch_router.post(
    '/{job_id}/resume', response_model=BatchJobOut, status_code=202
)
async def resume_batch_job(
    store_id: str,
    job_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
    fetcher: FetcherLike = Depends(get_source_fetcher),
    orchestrate: CandidateGeneratorFn = Depends(get_candidate_generator),
    reviewer: VisionReviewer | None = Depends(get_vision_reviewer),
):
    await repo.require_taobao_store(db, store_id)
    manager = get_batch_manager(request.app)
    old = await manager.get(store_id, user.id, job_id)
    if old is None:
        raise HTTPException(404, 'Batch job not found')
    pending = [i for i in old.items if i.status is BatchItemStatus.INTERRUPTED]
    latest = await manager.get(store_id, user.id)
    if (
        old.status is not BatchStatus.INTERRUPTED
        or not pending
        or (latest is not None and latest.job_id != job_id)
    ):
        raise HTTPException(409, 'Only the latest interrupted batch can resume')
    refs = [i.id for i in pending]
    options = dict(old.options)
    # Legacy interrupted batches may still carry removed 'extend'/'outpaint'
    # strategies; coerce them to the current pure-AI contract instead of a 422.
    if options.get('generation_method') is not None:
        options['generation_method'] = 'ai'
    if options.get('ai_mode') is not None:
        options['ai_mode'] = 'full_image'
    if options.get('prompt_style') is not None:
        options['prompt_style'] = 'auto'
    if options.get('generation_methods'):
        options['generation_methods'] = {
            k: 'ai' for k in options['generation_methods']
        }
    if options.get('ai_modes'):
        options['ai_modes'] = {
            k: 'full_image' for k in options['ai_modes']
        }
    body = BatchRequest.model_validate({**options, 'item_ids': refs})
    reviewer = reviewer_for_model(reviewer, body.review_model)
    items = await _resolve_items(
        db,
        store_id,
        refs,
        target_slots=body.slot_indices,
        borrow_source_slot=body.borrow_source_slot,
    )
    previous = {i.id: i for i in pending}
    for item in items:
        item.target_slots = max(
            item.target_slots, previous[item.id].target_slots
        )
    return await _submit(
        manager,
        store_id,
        user.id,
        items,
        body,
        fetcher,
        orchestrate,
        reviewer,
        resuming=True,
    )
