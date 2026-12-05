"""Single-task reverse inference and image generation pipeline helpers."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import inspect
from pathlib import Path
import random
import time
from typing import TYPE_CHECKING, Any

from app.buyershow.burst import (
    SCENE_ASSET_RULE,
    generate_burst_frames,
    validate_burst,
)
from app.buyershow.gateway import BuyerShowError
from app.buyershow.prompts import (
    build_same_conv_single_prompt,
    build_same_conv_triptych_prompt,
    build_single_buyer_prompt,
    build_triptych_prompt,
)
from app.buyershow.same_conv import (
    SAME_CONV_DEFAULT_MODEL,
    SAME_CONV_DEFAULT_QUALITY,
    SameConvCancelledError,
)
from app.buyershow.schemas import BuyerShowTaskOut, ProductProfile
from app.buyershow.serializers import serialize_task

if TYPE_CHECKING:
    from app.buyershow.service import BuyerShowService


def classify_exception(exc: Exception) -> tuple[str, str, str]:
    """Map an exception to ``(error_code, error_message, task_status)``."""
    if isinstance(exc, SameConvCancelledError | InterruptedError):
        return (
            'cancelled',
            str(exc).strip() or '任务已被用户手动停止',
            'stopped',
        )
    if isinstance(exc, BuyerShowError):
        status = 'stopped' if exc.code == 'cancelled' else 'failed'
        return exc.code, exc.message, status
    return 'generation_failed', str(exc).strip() or type(exc).__name__, 'failed'


def accepts_kwarg(fn: Callable[..., Any], name: str) -> bool:
    """Return True if *fn* accepts keyword argument *name*."""
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    for param in sig.parameters.values():
        if param.kind == inspect.Parameter.VAR_KEYWORD:
            return True
        if param.name == name and param.kind in (
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY,
        ):
            return True
    return False


def mark_task_unexecuted_sync(
    service: BuyerShowService,
    task_id: str,
    *,
    status: str,
    error_code: str,
    error_message: str,
    clear_outputs: bool = False,
) -> dict[str, Any] | None:
    """Persist stopped/skipped/failed status and optionally clear outputs."""
    updates: dict[str, Any] = {
        'status': status,
        'error_code': error_code,
        'error_message': error_message,
    }
    if clear_outputs:
        service.storage.clear_outputs_sync(task_id)
        updates.update({
            'panorama_filename': None,
            'panorama_width': None,
            'panorama_height': None,
            'splits': [],
            'human_review': None,
        })
    return service.storage.update_task_sync(task_id, updates)


async def _mark_cancelled_on_abort(
    service: BuyerShowService,
    task_id: str,
    *,
    reason: str,
    clear_outputs: bool,
) -> None:
    if reason == 'circuit_breaker':
        await asyncio.shield(
            asyncio.to_thread(
                mark_task_unexecuted_sync,
                service,
                task_id,
                status='skipped',
                error_code='circuit_breaker',
                error_message='触发连续失败自动熔断，本任务未执行',
                clear_outputs=clear_outputs,
            )
        )
        return
    await asyncio.shield(
        asyncio.to_thread(
            mark_task_unexecuted_sync,
            service,
            task_id,
            status='stopped',
            error_code='cancelled',
            error_message='任务已被用户手动停止',
            clear_outputs=clear_outputs,
        )
    )


async def run_reverse_task(
    service: BuyerShowService,
    task_id: str,
    *,
    engine_mode: str = 'gateway',
    review_model: str | None = None,
    reverse_fn: Callable[..., Awaitable[dict[str, Any]]],
) -> BuyerShowTaskOut:
    """Execute visual reverse engineering for *task_id* with stop tracking."""
    task = await asyncio.to_thread(service.storage.get_task_sync, task_id)
    if task is None:
        raise BuyerShowError(
            'not_found', f'任务不存在: {task_id}', status_code=404
        )
    src_path = await asyncio.to_thread(
        service.storage.get_source_path_sync, str(task['source_image_id'])
    )
    if src_path is None:
        raise BuyerShowError('not_found', '原参考图文件已缺失', status_code=404)

    bound_epoch = service.cancellation.current_epoch()
    effective_review = (
        (review_model or '').strip()
        or str(task.get('review_model') or '').strip()
        or None
    )
    await asyncio.to_thread(
        service.storage.update_task_sync,
        task_id,
        {
            'status': 'running',
            'engine_mode': engine_mode,
            'error_code': None,
            'error_message': None,
            'review_model': effective_review or '',
        },
    )
    current_task = asyncio.current_task()
    service.cancellation.track_async_task(current_task)
    persisted = False
    try:
        if service.cancellation.is_stopped(bound_epoch):
            raise BuyerShowError(
                'cancelled', '任务已被用户手动停止', status_code=499
            )
        if engine_mode == 'chatgpt_same_conv':
            rev = await service.same_conv.reverse_in_conversation(src_path)
        else:
            rev_kwargs: dict[str, Any] = {'review_model': effective_review}
            if accepts_kwarg(reverse_fn, 'stop_checker'):
                rev_kwargs['stop_checker'] = lambda: (
                    service.cancellation.is_stopped(bound_epoch)
                )
            rev = await reverse_fn(src_path, **rev_kwargs)
        detected = str(rev.get('main_color') or '').strip()
        conv_id = str(rev.get('conversation_id') or '')
        msg_id = str(rev.get('message_id') or '')
        preview = await service.match_color_preview(detected, count=1)
        next_status = (
            'succeeded'
            if task.get('status') == 'succeeded' and task.get('splits')
            else 'pending'
        )
        updated = await asyncio.to_thread(
            service.storage.update_task_sync,
            task_id,
            {
                'status': next_status,
                'reverse_info': rev,
                'conversation_id': conv_id,
                'message_id': msg_id,
                'detected_color': detected,
                'matched_color_id': preview.get('matched_color_id', ''),
                'matched_color_name': preview.get('matched_color_name', ''),
                'is_fallback_color': bool(preview.get('is_fallback', False)),
                'decision_reason': preview.get('decision_reason', ''),
                'error_code': None,
                'error_message': None,
            },
        )
        persisted = True
        assert updated is not None
        return serialize_task(updated)
    except asyncio.CancelledError:
        if not persisted:
            await _mark_cancelled_on_abort(
                service, task_id, reason='cancelled', clear_outputs=False
            )
        raise
    except Exception as exc:
        err_code, err_msg, next_status = classify_exception(exc)
        await asyncio.to_thread(
            service.storage.update_task_sync,
            task_id,
            {
                'status': next_status,
                'error_code': err_code,
                'error_message': err_msg,
            },
        )
        if isinstance(exc, BuyerShowError):
            raise
        raise BuyerShowError(err_code, err_msg, status_code=500) from exc
    finally:
        service.cancellation.track_async_task(current_task, unregister=True)


async def run_generate_task(
    service: BuyerShowService,
    task_id: str,
    *,
    mode: str = 'triptych',
    engine_mode: str = 'gateway',
    aspect_ratio: str = '9:16',
    draw_count: str = '1',
    custom_prompt: str = '',
    ai_model: str | None = None,
    review_model: str | None = None,
    color_id: str | None = None,
    force_reverse: bool = False,
    product_profile: ProductProfile | None = None,
    reverse_fn: Callable[..., Awaitable[dict[str, Any]]],
    generate_fn: Callable[..., Awaitable[tuple[bytes, str]]],
    batch_stop_checker: Callable[[], bool] | None = None,
    cancel_reason_fn: Callable[[], str] | None = None,
    enable_fission: bool = False,
) -> BuyerShowTaskOut:
    """Execute full buyer-show generation and slicing for *task_id*."""
    validate_burst(enable_fission, mode, engine_mode, aspect_ratio)
    t0 = time.monotonic()
    task = await asyncio.to_thread(service.storage.get_task_sync, task_id)
    if task is None:
        raise BuyerShowError(
            'not_found', f'任务不存在: {task_id}', status_code=404
        )
    src_path = await asyncio.to_thread(
        service.storage.get_source_path_sync, str(task['source_image_id'])
    )
    if src_path is None:
        raise BuyerShowError('not_found', '原参考图文件已缺失', status_code=404)

    bound_epoch = service.cancellation.current_epoch()

    def _stop_checker() -> bool:
        return service.cancellation.is_stopped(bound_epoch) or (
            batch_stop_checker is not None and batch_stop_checker()
        )

    effective_review = (
        (review_model or '').strip()
        or str(task.get('review_model') or '').strip()
        or None
    )
    effective_gen = (
        (ai_model or '').strip()
        or str(task.get('generation_model') or '').strip()
        or None
    )
    active_profile = (
        product_profile.model_dump()
        if product_profile is not None
        else await asyncio.to_thread(service.storage.get_profile_sync)
    )

    await asyncio.to_thread(
        service.storage.update_task_sync,
        task_id,
        {
            'status': 'running',
            'mode': mode,
            'engine_mode': engine_mode,
            'aspect_ratio': aspect_ratio,
            'draw_count': draw_count,
            'custom_prompt': custom_prompt,
            'enable_fission': enable_fission,
            'generation_model': effective_gen or '',
            'review_model': effective_review or '',
            'product_profile': active_profile,
            'error_code': None,
            'error_message': None,
        },
    )

    current_task = asyncio.current_task()
    service.cancellation.track_async_task(current_task)
    persisted_success = False
    try:
        if _stop_checker():
            raise BuyerShowError(
                'cancelled', '任务已被用户手动停止', status_code=499
            )
        rev = task.get('reverse_info')
        if engine_mode == 'chatgpt_same_conv':
            needs_rev = (
                force_reverse
                or not isinstance(rev, dict)
                or not rev.get('conversation_id')
            )
            if needs_rev:
                rev = await service.same_conv.reverse_in_conversation(src_path)
        elif (
            force_reverse
            or not isinstance(rev, dict)
            or not rev.get('scene_prompt_cn')
        ):
            rev_kwargs: dict[str, Any] = {'review_model': effective_review}
            if accepts_kwarg(reverse_fn, 'stop_checker'):
                rev_kwargs['stop_checker'] = _stop_checker
            rev = await reverse_fn(src_path, **rev_kwargs)

        if _stop_checker():
            raise BuyerShowError(
                'cancelled', '任务已被用户手动停止', status_code=499
            )

        detected_color = str(rev.get('main_color') or '').strip()
        conv_id = str(rev.get('conversation_id') or '')
        msg_id = str(rev.get('message_id') or '')

        n_draw = (
            random.choice([1, 2])
            if draw_count == 'random'
            else (2 if draw_count == '2' else 1)
        )
        draw_res = await asyncio.to_thread(
            service.colors.draw_reference_images_sync,
            detected_color,
            n_draw,
            color_id,
        )
        if not draw_res['ok']:
            raise BuyerShowError(
                'color_library_empty',
                str(draw_res['msg']),
                status_code=400,
            )

        ref_paths = [Path(p) for p in draw_res['paths']]
        if engine_mode == 'chatgpt_same_conv':
            if mode == 'triptych':
                prompt = build_same_conv_triptych_prompt(
                    rev,
                    custom_extra=custom_prompt,
                    product_profile=active_profile,
                )
            else:
                prompt = build_same_conv_single_prompt(
                    aspect_ratio=aspect_ratio,
                    custom_extra=custom_prompt,
                    product_profile=active_profile,
                )
            sc_res = await service.same_conv.generate_in_conversation(
                product_paths=ref_paths,
                prompt=prompt + SCENE_ASSET_RULE,
                conversation_id=conv_id,
                parent_message_id=msg_id,
                account_token_id=str(
                    (rev or {}).get('token_id')
                    or (rev or {}).get('account_token_id')
                    or ''
                ),
                model=effective_gen or SAME_CONV_DEFAULT_MODEL,
                quality=SAME_CONV_DEFAULT_QUALITY,
            )
            raw_bytes = sc_res['image_bytes']
            used_gen_model = effective_gen or SAME_CONV_DEFAULT_MODEL
            conv_id = str(sc_res.get('conversation_id') or conv_id)
            msg_id = str(sc_res.get('message_id') or msg_id)
        else:
            if mode == 'triptych':
                prompt = build_triptych_prompt(
                    rev,
                    custom_extra=custom_prompt,
                    product_profile=active_profile,
                )
                target_ratio = '27:16'
            else:
                prompt = build_single_buyer_prompt(
                    rev,
                    aspect_ratio=aspect_ratio,
                    custom_extra=custom_prompt,
                    product_profile=active_profile,
                )
                target_ratio = aspect_ratio
            gen_kwargs: dict[str, Any] = {
                'prompt': prompt + SCENE_ASSET_RULE,
                'reference_paths': ref_paths,
                'aspect_ratio': target_ratio,
                'ai_model': effective_gen,
                'staging_parent': service.storage.root / 'tmp',
            }
            if accepts_kwarg(generate_fn, 'stop_checker'):
                gen_kwargs['stop_checker'] = _stop_checker
            raw_bytes, used_gen_model = await generate_fn(**gen_kwargs)
            conv_id = ''
            msg_id = ''

        extra_frames = (
            await generate_burst_frames(
                raw_bytes, generate_fn, gen_kwargs, _stop_checker
            )
            if enable_fission
            else []
        )
        if _stop_checker():
            raise BuyerShowError(
                'cancelled', '任务已被用户手动停止', status_code=499
            )

        stem = Path(str(task.get('source_filename') or task_id)).stem
        if mode == 'triptych':
            out_meta = await asyncio.to_thread(
                service.storage.write_triptych_outputs_sync,
                task_id,
                raw_bytes,
                stem,
            )
        else:
            out_meta = await asyncio.to_thread(
                service.storage.write_single_output_sync,
                task_id,
                raw_bytes,
                stem,
                extra_frames=extra_frames,
            )

        elapsed = round(time.monotonic() - t0, 2)
        updated = await asyncio.to_thread(
            service.storage.update_task_sync,
            task_id,
            {
                'status': 'succeeded',
                'error_code': None,
                'error_message': None,
                'reverse_info': rev,
                'conversation_id': conv_id,
                'message_id': msg_id,
                'detected_color': detected_color,
                'matched_color_id': draw_res['color_id'],
                'matched_color_name': draw_res['color_name'],
                'is_fallback_color': draw_res['is_fallback'],
                'decision_reason': draw_res['decision_reason'],
                'drawn_images': draw_res['drawn_refs'],
                'generation_model': used_gen_model,
                'human_review': None,
                'folder_recipe': {
                    'mode': mode,
                    'engine_mode': engine_mode,
                    'aspect_ratio': aspect_ratio,
                    'draw_count': draw_count,
                    'custom_prompt': custom_prompt,
                    'ai_model': effective_gen or '',
                    'review_model': effective_review or '',
                    'product_profile': active_profile,
                    'enable_fission': enable_fission,
                    'color_id': color_id or '',
                },
                'elapsed_s': elapsed,
                **out_meta,
            },
        )
        persisted_success = True
        assert updated is not None
        return serialize_task(updated)
    except asyncio.CancelledError:
        if not persisted_success:
            reason = cancel_reason_fn() if cancel_reason_fn else 'cancelled'
            await _mark_cancelled_on_abort(
                service, task_id, reason=reason, clear_outputs=True
            )
        raise
    except Exception as exc:
        err_code, err_msg, next_status = classify_exception(exc)
        try:
            await asyncio.shield(
                asyncio.to_thread(
                    mark_task_unexecuted_sync,
                    service,
                    task_id,
                    status=next_status,
                    error_code=err_code,
                    error_message=err_msg,
                    clear_outputs=True,
                )
            )
        except asyncio.CancelledError:
            pass
        if isinstance(exc, BuyerShowError):
            raise
        raise BuyerShowError(err_code, err_msg, status_code=500) from exc
    finally:
        service.cancellation.track_async_task(current_task, unregister=True)
