"""Batch generation, AI vision review, and human confirmation runner."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from app.detail_studio import generator, reviewer, service, storage
from app.detail_studio.schemas import (
    BatchGenerateDetailRequest,
    DetailAIReviewOut,
    DetailBatchStateOut,
    DetailHumanReviewOut,
    DetailProjectOut,
    DetailSlotOut,
    GenerateDetailSlotRequest,
    HumanReviewDetailSlotRequest,
)
from app.detail_studio.spec import (
    DETAIL_STAGE_BY_ID,
    DETAIL_STUDIO_DEFAULT_MAX_BYTES,
    DetailStudioError,
    canonical_resolution_token,
    validate_model_slot_size,
    validate_target_width,
)
from app.main_3_4.model_registry import default_generation

GenerateSlotFn = Callable[..., Awaitable[dict[str, Any]]]
ReviewSlotFn = Callable[..., Awaitable[DetailAIReviewOut]]

_ACTIVE_TASKS: dict[str, asyncio.Task[Any]] = {}
_STOP_FLAGS: dict[str, bool] = {}


def _latest_rejection_feedback(slot: DetailSlotOut) -> str | None:
    parts: list[str] = []
    if slot.human_review and slot.human_review.decision == 'reject':
        note = (slot.human_review.note or '').strip()
        if note:
            parts.append(note)
    if slot.ai_review and slot.ai_review.verdict == 'reject':
        for r in slot.ai_review.reasons:
            if r and r not in parts:
                parts.append(r)
    return '；'.join(parts)[:500] if parts else None


async def delete_project(project_id: str) -> None:
    task = _ACTIVE_TASKS.get(project_id)
    if task is not None and not task.done():
        raise DetailStudioError(
            'BATCH_RUNNING',
            '当前项目正在批量生成，请先停止后再删除',
            status_code=409,
        )
    await asyncio.to_thread(storage.delete_project_sync, project_id)


async def _execute_one_slot(
    project_id: str,
    slot_id: str,
    *,
    prompt_override: str | None = None,
    aspect_override: str | None = None,
    resolution_override: str | None = None,
    ref_index_override: int | None = None,
    target_width_override: int | None = None,
    ai_model_override: str | None = None,
    review_model_override: str | None = None,
    auto_review_override: bool | None = None,
    generate_fn: GenerateSlotFn | None = None,
    review_fn: ReviewSlotFn | None = None,
) -> DetailProjectOut:
    project = await service.get_project(project_id)
    slot = service.require_slot(project, slot_id)
    ref_bytes = await service.load_project_reference_bytes(project)

    chosen_ai_model = (
        ai_model_override
        if ai_model_override is not None
        else project.ai_model
    ).strip()
    effective_model = chosen_ai_model or default_generation() or None
    raw_res = (
        canonical_resolution_token(resolution_override)
        if resolution_override is not None
        else (slot.resolution or project.default_resolution)
    )
    chosen_resolution, chosen_aspect, _ = validate_model_slot_size(
        effective_model,
        raw_res or None,
        aspect_override or slot.aspect_ratio,
    )
    chosen_width = validate_target_width(
        target_width_override or project.target_width_px
    )
    chosen_ref_idx = (
        ref_index_override
        if ref_index_override is not None
        else slot.ref_image_index
    )
    chosen_prompt = (
        prompt_override if prompt_override is not None else slot.prompt
    ).strip() or slot.desc
    chosen_rev_model = (
        review_model_override
        if review_model_override is not None
        else project.review_model
    ).strip()
    do_review = (
        auto_review_override
        if auto_review_override is not None
        else project.auto_review
    )
    feedback = _latest_rejection_feedback(slot)

    def _mark_generating(cur: DetailProjectOut) -> DetailProjectOut:
        t = service.require_slot(cur, slot_id).model_copy(
            update={
                'status': 'generating',
                'error_code': None,
                'error_message': None,
                'prompt': chosen_prompt,
                'aspect_ratio': chosen_aspect,
                'resolution': chosen_resolution,
                'ref_image_index': min(
                    chosen_ref_idx, max(0, len(cur.references) - 1)
                ),
                'updated_at': storage.now_iso(),
            }
        )
        return cur.model_copy(
            update={'slots': service.replace_slot(cur.slots, t)}
        )

    await asyncio.to_thread(
        storage.update_project_sync, project_id, _mark_generating
    )

    gen_impl = generate_fn or generator.generate_detail_slot_image
    rev_impl = review_fn or reviewer.review_detail_candidate

    try:
        gen_kwargs: dict[str, Any] = {
            'prompt': chosen_prompt,
            'stage_name': slot.stage_name,
            'product_name': project.product_name or project.title,
            'reference_bytes': ref_bytes,
            'primary_ref_index': chosen_ref_idx,
            'aspect_ratio': chosen_aspect,
            'target_width_px': chosen_width,
            'model': chosen_ai_model or None,
            'revision_feedback': feedback,
            'max_bytes': DETAIL_STUDIO_DEFAULT_MAX_BYTES,
        }
        if generator._supports_kwarg(gen_impl, 'resolution'):
            gen_kwargs['resolution'] = chosen_resolution
        gen_result = await gen_impl(**gen_kwargs)
        img_bytes = gen_result['image_bytes']
        rel_path = await asyncio.to_thread(
            storage.save_slot_output_sync, project_id, slot_id, img_bytes
        )
        ai_review: DetailAIReviewOut | None = None
        if do_review:
            lead_idx = (
                chosen_ref_idx if 0 <= chosen_ref_idx < len(ref_bytes) else 0
            )
            ordered_refs = [
                ref_bytes[lead_idx],
                *[b for i, b in enumerate(ref_bytes) if i != lead_idx],
            ]
            rev_kwargs: dict[str, Any] = {
                'product_name': project.product_name or project.title,
                'stage_name': slot.stage_name,
                'slot_title': slot.title,
                'candidate_bytes': img_bytes,
                'reference_bytes_list': ordered_refs,
                'target_width_px': chosen_width,
                'expected_aspect': chosen_aspect,
                'max_bytes': DETAIL_STUDIO_DEFAULT_MAX_BYTES,
                'review_model': chosen_rev_model or None,
            }
            if generator._supports_kwarg(rev_impl, 'expected_resolution'):
                rev_kwargs['expected_resolution'] = chosen_resolution
            ai_review = await rev_impl(**rev_kwargs)

        def _mark_done(cur: DetailProjectOut) -> DetailProjectOut:
            t = service.require_slot(cur, slot_id).model_copy(
                update={
                    'status': 'succeeded',
                    'error_code': None,
                    'error_message': None,
                    'image_rel_path': rel_path,
                    'width': gen_result['width'],
                    'height': gen_result['height'],
                    'raw_width': gen_result.get('raw_width'),
                    'raw_height': gen_result.get('raw_height'),
                    'size_bytes': gen_result['size_bytes'],
                    'model_used': gen_result.get('model_used'),
                    'ai_review': ai_review,
                    'human_review': None,
                    'updated_at': storage.now_iso(),
                }
            )
            return cur.model_copy(
                update={'slots': service.replace_slot(cur.slots, t)}
            )

        return await asyncio.to_thread(
            storage.update_project_sync, project_id, _mark_done
        )
    except Exception as exc:
        code = (
            exc.code
            if isinstance(exc, DetailStudioError)
            else 'GENERATION_FAILED'
        )
        msg = (
            exc.message
            if isinstance(exc, DetailStudioError)
            else str(exc) or type(exc).__name__
        )

        def _mark_failed(cur: DetailProjectOut) -> DetailProjectOut:
            t = service.require_slot(cur, slot_id).model_copy(
                update={
                    'status': 'failed',
                    'error_code': code,
                    'error_message': msg,
                    'updated_at': storage.now_iso(),
                }
            )
            return cur.model_copy(
                update={'slots': service.replace_slot(cur.slots, t)}
            )

        await asyncio.to_thread(
            storage.update_project_sync, project_id, _mark_failed
        )
        raise


async def generate_one_slot(
    project_id: str,
    slot_id: str,
    req: GenerateDetailSlotRequest,
    *,
    generate_fn: GenerateSlotFn | None = None,
    review_fn: ReviewSlotFn | None = None,
) -> DetailProjectOut:
    return await _execute_one_slot(
        project_id,
        slot_id,
        prompt_override=req.prompt,
        aspect_override=req.aspect_ratio,
        resolution_override=req.resolution,
        ref_index_override=req.ref_image_index,
        target_width_override=req.target_width_px,
        ai_model_override=req.ai_model,
        review_model_override=req.review_model,
        auto_review_override=req.auto_review,
        generate_fn=generate_fn,
        review_fn=review_fn,
    )


async def review_one_slot(
    project_id: str,
    slot_id: str,
    *,
    review_model: str | None = None,
    review_fn: ReviewSlotFn | None = None,
) -> DetailProjectOut:
    project = await service.get_project(project_id)
    slot = service.require_slot(project, slot_id)
    if not slot.image_rel_path:
        raise DetailStudioError(
            'SLOT_NO_IMAGE', '该卡位尚未生成详情图，无法审核', status_code=400
        )
    cand_bytes = await asyncio.to_thread(
        storage.read_project_rel_bytes_sync, project.id, slot.image_rel_path
    )
    ref_bytes = await service.load_project_reference_bytes(project)
    idx = (
        slot.ref_image_index
        if 0 <= slot.ref_image_index < len(ref_bytes)
        else 0
    )
    ordered_refs = [
        ref_bytes[idx],
        *[b for i, b in enumerate(ref_bytes) if i != idx],
    ]
    rev_impl = review_fn or reviewer.review_detail_candidate
    outcome = await rev_impl(
        product_name=project.product_name or project.title,
        stage_name=slot.stage_name,
        slot_title=slot.title,
        candidate_bytes=cand_bytes,
        reference_bytes_list=ordered_refs,
        target_width_px=project.target_width_px,
        expected_aspect=slot.aspect_ratio,
        **(
            {'expected_resolution': slot.resolution or project.default_resolution}
            if generator._supports_kwarg(rev_impl, 'expected_resolution')
            else {}
        ),
        max_bytes=DETAIL_STUDIO_DEFAULT_MAX_BYTES,
        review_model=review_model or project.review_model or None,
    )

    def _save(cur: DetailProjectOut) -> DetailProjectOut:
        t = service.require_slot(cur, slot_id).model_copy(
            update={'ai_review': outcome, 'updated_at': storage.now_iso()}
        )
        return cur.model_copy(
            update={'slots': service.replace_slot(cur.slots, t)}
        )

    return await asyncio.to_thread(
        storage.update_project_sync, project.id, _save
    )


async def human_review_slot(
    project_id: str,
    slot_id: str,
    req: HumanReviewDetailSlotRequest,
) -> DetailProjectOut:
    def _save(cur: DetailProjectOut) -> DetailProjectOut:
        slot = service.require_slot(cur, slot_id)
        if not slot.image_rel_path:
            raise DetailStudioError(
                'SLOT_NO_IMAGE',
                '该卡位尚未生成详情图，无法人工确认',
                status_code=400,
            )
        review = DetailHumanReviewOut(
            decision=req.decision,
            note=(req.note or '').strip() or None,
            checklist=dict(req.checklist),
            reviewed_at=storage.now_iso(),
        )
        next_slot = slot.model_copy(
            update={'human_review': review, 'updated_at': storage.now_iso()}
        )
        return cur.model_copy(
            update={'slots': service.replace_slot(cur.slots, next_slot)}
        )

    return await asyncio.to_thread(
        storage.update_project_sync, project_id, _save
    )


def _select_batch_targets(
    project: DetailProjectOut, req: BatchGenerateDetailRequest
) -> list[str]:
    if req.slot_ids:
        wanted = [sid for sid in req.slot_ids if sid in DETAIL_STAGE_BY_ID]
        if not wanted:
            raise DetailStudioError(
                'INVALID_SLOT_ID', '未指定有效的详情图卡位', status_code=400
            )
        return wanted
    targets: list[str] = []
    for slot in sorted(project.slots, key=lambda s: s.index):
        if req.only_failed:
            if slot.status in ('failed', 'stopped'):
                targets.append(slot.slot_id)
        elif req.only_pending:
            if slot.status != 'succeeded' or not slot.image_rel_path:
                targets.append(slot.slot_id)
        else:
            targets.append(slot.slot_id)
    return targets


async def _run_batch_worker(
    project_id: str,
    target_slot_ids: list[str],
    req: BatchGenerateDetailRequest,
    *,
    generate_fn: GenerateSlotFn | None = None,
    review_fn: ReviewSlotFn | None = None,
) -> None:
    sem = asyncio.Semaphore(req.concurrency)
    state_lock = asyncio.Lock()
    completed = 0
    succeeded = 0
    failed = 0
    active_ids: set[str] = set()

    async def _sync_progress(running: bool) -> None:
        stop_req = bool(_STOP_FLAGS.get(project_id, False))
        cur_ids = sorted(active_ids)

        def _mut(cur: DetailProjectOut) -> DetailProjectOut:
            return cur.model_copy(
                update={
                    'batch_state': cur.batch_state.model_copy(
                        update={
                            'running': running,
                            'stop_requested': stop_req,
                            'total': len(target_slot_ids),
                            'completed': completed,
                            'succeeded': succeeded,
                            'failed': failed,
                            'current_slot_ids': cur_ids,
                            'finished_at': (
                                None if running else storage.now_iso()
                            ),
                        }
                    )
                }
            )

        await asyncio.to_thread(storage.update_project_sync, project_id, _mut)

    async def _run_slot(sid: str) -> None:
        nonlocal completed, succeeded, failed
        async with sem:
            if _STOP_FLAGS.get(project_id):
                return
            async with state_lock:
                if _STOP_FLAGS.get(project_id):
                    return
                active_ids.add(sid)
                await _sync_progress(True)
            ok = False
            try:
                await _execute_one_slot(
                    project_id,
                    sid,
                    resolution_override=req.resolution,
                    target_width_override=req.target_width_px,
                    ai_model_override=req.ai_model,
                    review_model_override=req.review_model,
                    auto_review_override=req.auto_review,
                    generate_fn=generate_fn,
                    review_fn=review_fn,
                )
                ok = True
            except Exception:
                ok = False
            finally:
                async with state_lock:
                    active_ids.discard(sid)
                    completed += 1
                    if ok:
                        succeeded += 1
                    else:
                        failed += 1
                    await _sync_progress(True)

    try:
        await asyncio.gather(*(_run_slot(sid) for sid in target_slot_ids))
    finally:
        await _sync_progress(False)
        _STOP_FLAGS.pop(project_id, None)
        _ACTIVE_TASKS.pop(project_id, None)


async def start_batch_generate(
    project_id: str,
    req: BatchGenerateDetailRequest,
    *,
    generate_fn: GenerateSlotFn | None = None,
    review_fn: ReviewSlotFn | None = None,
) -> DetailProjectOut:
    existing = _ACTIVE_TASKS.get(project_id)
    if existing is not None and not existing.done():
        raise DetailStudioError(
            'BATCH_ALREADY_RUNNING',
            '该项目已在执行批量生成，请等待完成或先点击停止',
            status_code=409,
        )
    project = await service.get_project(project_id)
    await service.load_project_reference_bytes(project)
    targets = _select_batch_targets(project, req)
    if not targets:
        raise DetailStudioError(
            'NO_TARGET_SLOTS',
            '没有符合条件的待生成卡位',
            status_code=400,
        )

    _STOP_FLAGS[project_id] = False
    started_at = storage.now_iso()

    def _init_batch(cur: DetailProjectOut) -> DetailProjectOut:
        return cur.model_copy(
            update={
                'batch_state': DetailBatchStateOut(
                    running=True,
                    stop_requested=False,
                    total=len(targets),
                    completed=0,
                    succeeded=0,
                    failed=0,
                    current_slot_ids=[],
                    started_at=started_at,
                    finished_at=None,
                )
            }
        )

    started_proj = await asyncio.to_thread(
        storage.update_project_sync, project_id, _init_batch
    )
    if req.wait:
        await _run_batch_worker(
            project_id,
            targets,
            req,
            generate_fn=generate_fn,
            review_fn=review_fn,
        )
        return await service.get_project(project_id)

    task = asyncio.create_task(
        _run_batch_worker(
            project_id,
            targets,
            req,
            generate_fn=generate_fn,
            review_fn=review_fn,
        )
    )
    _ACTIVE_TASKS[project_id] = task
    return started_proj


async def stop_batch_generate(project_id: str) -> DetailProjectOut:
    _STOP_FLAGS[project_id] = True

    def _mark_stop(cur: DetailProjectOut) -> DetailProjectOut:
        return cur.model_copy(
            update={
                'batch_state': cur.batch_state.model_copy(
                    update={'stop_requested': True}
                )
            }
        )

    return await asyncio.to_thread(
        storage.update_project_sync, project_id, _mark_stop
    )
