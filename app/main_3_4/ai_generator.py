"""AI-assisted 3:4 / 1:1 main-image generation per slot."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
import inspect
from pathlib import Path
import shutil
from typing import Any

import httpx

from app import vision
from app.main_3_4.ai_generator_prompts import (
    AI_QC_CHECK_MAP as AI_QC_CHECK_MAP,
    DEFAULT_AI_ASPECT_RATIO as DEFAULT_AI_ASPECT_RATIO,
    DEFAULT_BLOCK_DENSITY_THRESHOLD as DEFAULT_BLOCK_DENSITY_THRESHOLD,
    DEFAULT_EDGE_PIXEL_THRESHOLD as DEFAULT_EDGE_PIXEL_THRESHOLD,
    DEFAULT_HEAVY_BLOCK_RATIO_THRESHOLD as DEFAULT_HEAVY_BLOCK_RATIO_THRESHOLD,
    DEFAULT_TEXT_GRID_COLS as DEFAULT_TEXT_GRID_COLS,
    DEFAULT_TEXT_GRID_ROWS as DEFAULT_TEXT_GRID_ROWS,
    DEFAULT_WORKBENCH_AI_MODEL as DEFAULT_WORKBENCH_AI_MODEL,
    FATAL_AI_FAILURE_REASONS as FATAL_AI_FAILURE_REASONS,
    MIN_AI_SOURCE_SIDE_PX as MIN_AI_SOURCE_SIDE_PX,
    RATIO_NONCOMPLIANT_GENERATION_MODELS as RATIO_NONCOMPLIANT_GENERATION_MODELS,
    RISK_FULL_IMAGE_TEXT_DISTORTION as RISK_FULL_IMAGE_TEXT_DISTORTION,
    RISK_NONE as RISK_NONE,
    RISK_TEXT_HEAVY as RISK_TEXT_HEAVY,
    TEXT_ANALYSIS_SIZE as TEXT_ANALYSIS_SIZE,
    TEXT_HEAVY_DISCLAIMER as TEXT_HEAVY_DISCLAIMER,
    AIGeneratedImageResult as AIGeneratedImageResult,
    AIGenerationError as AIGenerationError,
    AIGenerationFailureReason as AIGenerationFailureReason,
    AIMode as AIMode,
    GenerationMethod as GenerationMethod,
    PromptStyle,
    SlotGenerationOptions as SlotGenerationOptions,
    SlotMethodDecision as SlotMethodDecision,
    TextDensityAnalysis as TextDensityAnalysis,
    ai_candidate_filename as ai_candidate_filename,
    build_slot_options as build_slot_options,
    compute_ai_risk,
    ensure_outside_repo,
    extract_generation_request_kwargs as extract_generation_request_kwargs,
    format_generation_note as format_generation_note,
    parse_ai_mode,
    parse_prompt_style as parse_prompt_style,
    parse_target_aspect as parse_target_aspect,
    requested_method_for_slot as requested_method_for_slot,
    requested_model_for_slot as requested_model_for_slot,
    resolve_slot_method as resolve_slot_method,
)
from app.main_3_4.ai_image_ops import (
    _decode_and_validate_source as _decode_and_validate_source,
    _decode_rgb_bytes as _decode_rgb_bytes,
    _encode_jpeg_bytes as _encode_jpeg_bytes,
    _finalize_ai_output_sync,
    _load_pillow as _load_pillow,
    _prepare_reference_sync,
    _to_opaque_rgb as _to_opaque_rgb,
    _write_bytes_atomic as _write_bytes_atomic,
    detect_text_heavy as detect_text_heavy,
    detect_text_heavy_image as detect_text_heavy_image,
)
from app.main_3_4.auto_brief import write_auto_brief
from app.main_3_4.concurrency import make_loop_semaphore, slot_dispatch_guard
from app.main_3_4.generator import MAX_OUTPUT_BYTES
from app.main_3_4.model_registry import default_generation
from app.taobao_publish.models import DEFAULT_ASPECT_TOLERANCE
from app.vision_gateways import (
    resolve_workbench_generation_route,
    split_gateway_model,
)
from app.vision_magpie import MAGPIE_GENERATION_TIMEOUT_S

_R = AIGenerationFailureReason
AI_SLOT_DEADLINE_S = MAGPIE_GENERATION_TIMEOUT_S
DEFAULT_GEN_CONCURRENCY = 25
get_generation_semaphore = make_loop_semaphore(
    'VIBE_MAIN_3_4_GEN_CONCURRENCY', DEFAULT_GEN_CONCURRENCY
)


def _supports_kwarg(fn: Callable[..., Any], name: str) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    return name in sig.parameters or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
    )


def _map_vision_exception(
    exc: Exception, *, slot_index: int
) -> AIGenerationError:
    if isinstance(exc, AIGenerationError):
        return exc
    if isinstance(exc, vision.VisionConfigError):
        return AIGenerationError(
            _R.MAGPIE_NOT_CONFIGURED, str(exc), slot_index=slot_index
        )
    if isinstance(exc, vision.AspectRatioMismatch):
        return AIGenerationError(
            _R.AI_ASPECT_RATIO_MISMATCH, str(exc), slot_index=slot_index
        )
    if isinstance(exc, vision.RatioUnsupported):
        return AIGenerationError(
            _R.INVALID_REQUEST, str(exc), slot_index=slot_index
        )
    if isinstance(exc, httpx.TimeoutException | TimeoutError):
        return AIGenerationError(
            _R.AI_TIMEOUT,
            str(exc).strip() or 'Magpie image generation timed out',
            slot_index=slot_index,
        )
    if isinstance(exc, httpx.HTTPStatusError):
        return AIGenerationError(
            _R.AI_HTTP_ERROR,
            f'HTTP {exc.response.status_code}: {exc}',
            slot_index=slot_index,
        )
    if isinstance(exc, httpx.RequestError | RuntimeError):
        return AIGenerationError(
            _R.AI_HTTP_ERROR,
            str(exc).strip() or type(exc).__name__,
            slot_index=slot_index,
        )
    return AIGenerationError(
        _R.GENERATION_FAILED,
        str(exc).strip() or type(exc).__name__,
        slot_index=slot_index,
    )


_DUPLICATE_THUMBNAIL_SIDE = 32
_DUPLICATE_DHASH_MAX_BITS = 2
_DUPLICATE_MIN_CORRELATION = 0.995


def _visual_signature(image: Any) -> tuple[list[int], tuple[bool, ...]]:
    Image, _draw, _filter, _ops, _stat = _load_pillow()
    gray = image.convert('L').resize(
        (_DUPLICATE_THUMBNAIL_SIDE, _DUPLICATE_THUMBNAIL_SIDE),
        Image.Resampling.LANCZOS,
    )
    pixels = list(gray.tobytes())
    small = gray.resize((9, 8), Image.Resampling.LANCZOS)
    values = list(small.tobytes())
    dhash = tuple(
        values[row * 9 + col] > values[row * 9 + col + 1]
        for row in range(8)
        for col in range(8)
    )
    return pixels, dhash


def _pearson_correlation(left: Sequence[int], right: Sequence[int]) -> float:
    count = min(len(left), len(right))
    if count == 0:
        return 0.0
    left_mean = sum(left[:count]) / count
    right_mean = sum(right[:count]) / count
    left_delta = [value - left_mean for value in left[:count]]
    right_delta = [value - right_mean for value in right[:count]]
    denominator = (
        sum(value * value for value in left_delta)
        * sum(value * value for value in right_delta)
    ) ** 0.5
    if not denominator:
        return 1.0 if left_delta == right_delta else 0.0
    return (
        sum(a * b for a, b in zip(left_delta, right_delta, strict=True))
        / denominator
    )


def _duplicate_reference_index(
    candidate_bytes: bytes,
    reference_bytes: Sequence[bytes],
    *,
    slot_index: int,
) -> int | None:
    target = _decode_rgb_bytes(
        candidate_bytes,
        reason=_R.AI_OUTPUT_CORRUPT,
        label='Failed to decode AI image for duplicate check',
        slot_index=slot_index,
    )
    target_pixels, target_hash = _visual_signature(target)
    for index, raw in enumerate(reference_bytes, start=1):
        reference = _decode_rgb_bytes(
            raw,
            reason=_R.SOURCE_UNDECODABLE,
            label='Failed to decode reference for duplicate check',
            slot_index=slot_index,
        )
        pixels, image_hash = _visual_signature(reference)
        distance = sum(
            left != right
            for left, right in zip(target_hash, image_hash, strict=True)
        )
        if (
            distance <= _DUPLICATE_DHASH_MAX_BITS
            and _pearson_correlation(target_pixels, pixels)
            >= _DUPLICATE_MIN_CORRELATION
        ):
            return index
    return None


async def generate_ai_3_4_image(
    source_bytes: bytes,
    item_id: str,
    slot_index: int = 1,
    *,
    title: str = '',
    output_dir: str | Path,
    staging_dir: str | Path | None = None,
    model: str | None = None,
    ai_mode: AIMode | str = AIMode.FULL_IMAGE,
    prompt_style: PromptStyle | str = PromptStyle.AUTO,
    prompt_model: str | None = None,
    extra_reference_bytes: Sequence[bytes] = (),
    target_aspect: str = DEFAULT_AI_ASPECT_RATIO,
    complementary_shot: bool = False,
    feedback: str | None = None,
    previous_prompt: str | None = None,
    max_bytes: int = MAX_OUTPUT_BYTES,
    aspect_tolerance: float = DEFAULT_ASPECT_TOLERANCE,
    text_analysis: TextDensityAnalysis | None = None,
    generate_image_fn: Callable[..., Awaitable[bytes]] | None = None,
    brief_fn: Callable[..., Awaitable[str]] | None = None,
    client: Any = None,
) -> AIGeneratedImageResult:
    """Generate one pure-AI 3:4 (<=1440x1920) or 1:1 (<=1440x1440) candidate."""
    del title
    resolved_mode = parse_ai_mode(ai_mode)
    resolved_style = parse_prompt_style(prompt_style)
    resolved_aspect = parse_target_aspect(target_aspect)
    filename = ai_candidate_filename(
        item_id, slot_index, target_aspect=resolved_aspect
    )
    target_dir = ensure_outside_repo(Path(output_dir))
    resolved_staging = (
        ensure_outside_repo(Path(staging_dir)) if staging_dir else None
    )
    requested_model = (model or '').strip() or default_generation()
    if not requested_model:
        raise AIGenerationError(
            _R.MAGPIE_NOT_CONFIGURED,
            '未发现可用的生图模型，请在设置中检查网关连接或配置生图模型',
            slot_index=slot_index,
        )
    _, bare_model = split_gateway_model(requested_model)
    if (
        requested_model in RATIO_NONCOMPLIANT_GENERATION_MODELS
        or bare_model in RATIO_NONCOMPLIANT_GENERATION_MODELS
    ):
        raise AIGenerationError(
            _R.INVALID_REQUEST,
            f'模型 {requested_model} 不遵守尺寸/比例参数'
            '（该反代通道实测任何请求都返回 1536x1024 横版图），'
            '无法用于主图生图，请在工作台切换其他支持目标比例的生图模型',
            slot_index=slot_index,
        )
    try:
        resolved_model, resolved_provider = resolve_workbench_generation_route(
            requested_model
        )
    except vision.VisionConfigError as exc:
        raise AIGenerationError(
            _R.INVALID_REQUEST, str(exc), slot_index=slot_index
        ) from exc

    (
        tmp_dir,
        ref_name,
        extra_names,
        _source_size,
        analysis,
    ) = await asyncio.to_thread(
        _prepare_reference_sync,
        source_bytes,
        slot_index=slot_index,
        extra_reference_bytes=extra_reference_bytes,
        staging_dir=resolved_staging,
        existing_analysis=text_analysis,
    )

    try:
        complementary = (
            complementary_shot or resolved_aspect == '1:1' or bool(extra_names)
        )
        clean_feedback = (feedback or '').strip() or None
        clean_prev_prompt = (previous_prompt or '').strip() or None
        if brief_fn is not None:
            candidate_kwargs = {
                'extra_reference_paths': [tmp_dir / n for n in extra_names],
                'target_aspect': resolved_aspect,
                'model': prompt_model,
                'complementary_shot': complementary,
                'feedback': clean_feedback,
                'previous_prompt': clean_prev_prompt,
            }
            brief_kwargs: dict[str, Any] = {
                k: v
                for k, v in candidate_kwargs.items()
                if _supports_kwarg(brief_fn, k)
            }
            prompt = await brief_fn(tmp_dir / ref_name, **brief_kwargs)
        else:
            brief_kwargs = {
                'extra_reference_paths': [tmp_dir / n for n in extra_names],
                'target_aspect': resolved_aspect,
                'model': prompt_model,
                'complementary_shot': complementary,
                'feedback': clean_feedback,
                'previous_prompt': clean_prev_prompt,
            }
            if client is not None:
                brief_kwargs['client'] = client
            prompt = await write_auto_brief(tmp_dir / ref_name, **brief_kwargs)

        gen_fn = generate_image_fn or vision.generate_image
        call_kwargs: dict[str, Any] = {
            'model': resolved_model,
            'reference_images': [ref_name, *extra_names],
            'task_dir': tmp_dir,
            'aspect_ratio': resolved_aspect,
            'provider': resolved_provider,
        }
        if extra_names and generate_image_fn is None:
            call_kwargs['magpie_edit_references'] = True
        if client is not None:
            call_kwargs['client'] = client

        async def _render(prompt_text: str) -> bytes:
            try:
                async with slot_dispatch_guard(get_generation_semaphore()):
                    return await asyncio.wait_for(
                        gen_fn(**{**call_kwargs, 'prompt': prompt_text}),
                        timeout=AI_SLOT_DEADLINE_S,
                    )
            except Exception as exc:
                raise _map_vision_exception(exc, slot_index=slot_index) from exc

        ai_raw_bytes = await _render(prompt)
        if resolved_aspect == '1:1':
            references = [source_bytes, *extra_reference_bytes]
            duplicate = await asyncio.to_thread(
                _duplicate_reference_index,
                ai_raw_bytes,
                references,
                slot_index=slot_index,
            )
            if duplicate is not None:
                prompt = (
                    f'{prompt}\n\nCORRECTION: The previous render reproduced '
                    f'reference image #{duplicate} instead of creating a new '
                    '1:1 composition. Generate a clearly different camera '
                    'angle, arrangement and background while keeping the '
                    'product details accurate. Do not copy or lightly edit '
                    'any reference image.'
                )
                ai_raw_bytes = await _render(prompt)
                duplicate = await asyncio.to_thread(
                    _duplicate_reference_index,
                    ai_raw_bytes,
                    references,
                    slot_index=slot_index,
                )
                if duplicate is not None:
                    raise AIGenerationError(
                        _R.AI_REFERENCE_DUPLICATE,
                        f'1:1 output stayed near-identical to reference image '
                        f'#{duplicate} after one automatic retry; not saved',
                        slot_index=slot_index,
                    )

        (
            output_path,
            raw_w,
            raw_h,
            size_bytes,
            quality_used,
            downshifted,
            attempts,
            out_w,
            out_h,
        ) = await asyncio.to_thread(
            _finalize_ai_output_sync,
            ai_raw_bytes,
            target_aspect=resolved_aspect,
            output_path=target_dir / filename,
            slot_index=slot_index,
            max_bytes=max_bytes,
            aspect_tolerance=aspect_tolerance,
        )
    finally:
        await asyncio.to_thread(shutil.rmtree, tmp_dir, True)

    risk = compute_ai_risk(analysis, resolved_mode)
    note = format_generation_note(
        generation_method=GenerationMethod.AI,
        requested_method=GenerationMethod.AI,
        model=requested_model,
        aspect_ratio=resolved_aspect,
        text_analysis=analysis,
        ai_mode=resolved_mode,
        prompt_style=resolved_style,
        risk=risk,
        raw_ai_size=(raw_w, raw_h),
        output_size=(out_w, out_h),
        feedback=clean_feedback,
        prompt=prompt,
    )
    return AIGeneratedImageResult(
        item_id=item_id.strip(),
        slot_index=slot_index,
        output_path=output_path,
        filename=filename,
        width=out_w,
        height=out_h,
        raw_ai_width=raw_w,
        raw_ai_height=raw_h,
        aspect_ratio=resolved_aspect,
        size_bytes=size_bytes,
        generation_method=GenerationMethod.AI,
        ai_mode=resolved_mode,
        model_used=split_gateway_model(resolved_model)[1],
        risk=risk,
        generation_note=note,
        text_analysis=analysis,
        jpeg_quality=quality_used,
        quality_downshifted=downshifted,
        encode_attempts=attempts,
    )
