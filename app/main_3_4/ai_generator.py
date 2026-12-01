"""AI-assisted 3:4 / 1:1 main-image generation per slot via Magpie."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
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
    OUTPAINT_EDGE_SAMPLE_PX as OUTPAINT_EDGE_SAMPLE_PX,
    OUTPAINT_REF_BLUR_RADIUS as OUTPAINT_REF_BLUR_RADIUS,
    OUTPAINT_REF_FEATHER_PX as OUTPAINT_REF_FEATHER_PX,
    RATIO_NONCOMPLIANT_GENERATION_MODELS as RATIO_NONCOMPLIANT_GENERATION_MODELS,
    RISK_FULL_IMAGE_TEXT_DISTORTION as RISK_FULL_IMAGE_TEXT_DISTORTION,
    RISK_NONE as RISK_NONE,
    RISK_TEXT_HEAVY as RISK_TEXT_HEAVY,
    RISK_VISIBLE_SEAM as RISK_VISIBLE_SEAM,
    SEAM_VISIBLE_COLOR_STEP_THRESHOLD as SEAM_VISIBLE_COLOR_STEP_THRESHOLD,
    TEXT_ANALYSIS_SIZE as TEXT_ANALYSIS_SIZE,
    TEXT_HEAVY_DISCLAIMER as TEXT_HEAVY_DISCLAIMER,
    AIGeneratedImageResult as AIGeneratedImageResult,
    AIGenerationError as AIGenerationError,
    AIGenerationFailureReason as AIGenerationFailureReason,
    AIMode as AIMode,
    GenerationMethod as GenerationMethod,
    OutpaintGeometry as OutpaintGeometry,
    PromptStyle,
    SlotGenerationOptions as SlotGenerationOptions,
    SlotMethodDecision as SlotMethodDecision,
    TextDensityAnalysis as TextDensityAnalysis,
    ai_candidate_filename as ai_candidate_filename,
    ai_review_extra_instructions as ai_review_extra_instructions,
    build_ai_generation_prompt as build_ai_generation_prompt,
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
    _edge_mean_rgb as _edge_mean_rgb,
    _encode_jpeg_bytes as _encode_jpeg_bytes,
    _finalize_ai_output_sync,
    _load_pillow as _load_pillow,
    _prepare_reference_sync,
    _target_dimensions,
    _to_opaque_rgb as _to_opaque_rgb,
    _write_bytes_atomic as _write_bytes_atomic,
    build_outpaint_reference as build_outpaint_reference,
    compose_outpaint_canvas as compose_outpaint_canvas,
    detect_text_heavy as detect_text_heavy,
    detect_text_heavy_image as detect_text_heavy_image,
    measure_seam_color_step as measure_seam_color_step,
    scale_source_for_outpaint as scale_source_for_outpaint,
)
from app.main_3_4.concurrency import make_loop_semaphore, slot_dispatch_guard
from app.main_3_4.generator import MAX_OUTPUT_BYTES
from app.taobao_publish.models import DEFAULT_ASPECT_TOLERANCE
from app.vision_magpie import MAGPIE_GENERATION_TIMEOUT_S

_R = AIGenerationFailureReason
AI_SLOT_DEADLINE_S = MAGPIE_GENERATION_TIMEOUT_S
DEFAULT_GEN_CONCURRENCY = 25
get_generation_semaphore = make_loop_semaphore(
    'VIBE_MAIN_3_4_GEN_CONCURRENCY', DEFAULT_GEN_CONCURRENCY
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


async def generate_ai_3_4_image(
    source_bytes: bytes,
    item_id: str,
    slot_index: int = 1,
    *,
    title: str = '',
    output_dir: str | Path,
    staging_dir: str | Path | None = None,
    model: str | None = None,
    ai_mode: AIMode | str = AIMode.OUTPAINT,
    prompt_style: str = 'extend',
    prompt_model: str | None = None,
    extra_reference_bytes: Sequence[bytes] = (),
    target_aspect: str = DEFAULT_AI_ASPECT_RATIO,
    max_bytes: int = MAX_OUTPUT_BYTES,
    aspect_tolerance: float = DEFAULT_ASPECT_TOLERANCE,
    text_analysis: TextDensityAnalysis | None = None,
    generate_image_fn: Callable[..., Awaitable[bytes]] | None = None,
    client: Any = None,
) -> AIGeneratedImageResult:
    """Generate one 3:4 or 1:1 AI candidate via ``app.vision.generate_image``."""
    resolved_mode = parse_ai_mode(ai_mode)
    resolved_aspect = parse_target_aspect(target_aspect)
    if resolved_aspect == '1:1' and ai_mode is AIMode.OUTPAINT:
        resolved_mode = AIMode.FULL_IMAGE
    out_w, out_h = _target_dimensions(resolved_aspect)
    filename = ai_candidate_filename(
        item_id, slot_index, target_aspect=resolved_aspect
    )
    target_dir = ensure_outside_repo(Path(output_dir))
    resolved_staging = (
        ensure_outside_repo(Path(staging_dir)) if staging_dir else None
    )
    requested_model = (model or '').strip() or DEFAULT_WORKBENCH_AI_MODEL
    if requested_model in RATIO_NONCOMPLIANT_GENERATION_MODELS:
        raise AIGenerationError(
            _R.INVALID_REQUEST,
            f'模型 {requested_model} 不遵守尺寸/比例参数'
            '（该反代通道实测任何请求都返回 1536x1024 横版图），'
            '无法用于主图生图，请改用 gptfree-pool/gpt-image-2.6 系列模型',
            slot_index=slot_index,
        )
    try:
        if requested_model.startswith('birdsun:'):
            resolved_model = requested_model.split(':', 1)[1]
            resolved_provider = 'birdsun'
        elif requested_model.startswith('nano:'):
            resolved_model = requested_model.split(':', 1)[1]
            resolved_provider = 'nano'
        else:
            resolved_model = vision.resolve_request_model(
                'magpie', requested_model
            )
            resolved_provider = 'magpie'
    except vision.VisionConfigError as exc:
        raise AIGenerationError(
            _R.INVALID_REQUEST, str(exc), slot_index=slot_index
        ) from exc

    (
        tmp_dir,
        ref_name,
        extra_names,
        source_size,
        src_placed,
        analysis,
        top_c,
        bot_c,
    ) = await asyncio.to_thread(
        _prepare_reference_sync,
        source_bytes,
        slot_index=slot_index,
        ai_mode=resolved_mode,
        target_aspect=resolved_aspect,
        extra_reference_bytes=extra_reference_bytes,
        staging_dir=resolved_staging,
        existing_analysis=text_analysis,
    )

    if parse_prompt_style(prompt_style) is PromptStyle.AUTO:
        from app.main_3_4.auto_brief import write_auto_brief  # noqa: PLC0415

        prompt = await write_auto_brief(
            tmp_dir / ref_name,
            extra_reference_paths=[tmp_dir / n for n in extra_names],
            target_aspect=resolved_aspect,
            model=prompt_model,
        )
    else:
        prompt = build_ai_generation_prompt(
            title,
            slot_index,
            ai_mode=resolved_mode.value,
            prompt_style=prompt_style,
            target_aspect=resolved_aspect,
            reference_count=1 + len(extra_names),
        )
    gen_fn = generate_image_fn or vision.generate_image
    call_kwargs: dict[str, Any] = {
        'prompt': prompt,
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

    try:
        try:
            async with slot_dispatch_guard(get_generation_semaphore()):
                ai_raw_bytes = await asyncio.wait_for(
                    gen_fn(**call_kwargs), timeout=AI_SLOT_DEADLINE_S
                )
        except Exception as exc:
            raise _map_vision_exception(exc, slot_index=slot_index) from exc

        (
            output_path,
            raw_w,
            raw_h,
            size_bytes,
            quality_used,
            downshifted,
            attempts,
            geometry,
        ) = await asyncio.to_thread(
            _finalize_ai_output_sync,
            ai_raw_bytes,
            source_size=source_size,
            src_placed=src_placed,
            ai_mode=resolved_mode,
            target_aspect=resolved_aspect,
            top_edge_rgb=top_c,
            bottom_edge_rgb=bot_c,
            output_path=target_dir / filename,
            slot_index=slot_index,
            max_bytes=max_bytes,
            aspect_tolerance=aspect_tolerance,
        )
    finally:
        await asyncio.to_thread(shutil.rmtree, tmp_dir, True)

    seam_max = geometry.seam_color_step_max if geometry is not None else None
    risk = compute_ai_risk(
        analysis, resolved_mode, seam_color_step_max=seam_max
    )
    note = format_generation_note(
        generation_method=GenerationMethod.AI,
        requested_method=GenerationMethod.AI,
        model=resolved_model,
        aspect_ratio=resolved_aspect,
        text_analysis=analysis,
        ai_mode=resolved_mode,
        risk=risk,
        outpaint_geometry=geometry,
        raw_ai_size=(raw_w, raw_h),
        output_size=(out_w, out_h),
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
        model_used=resolved_model,
        risk=risk,
        generation_note=note,
        text_analysis=analysis,
        outpaint_geometry=geometry,
        jpeg_quality=quality_used,
        quality_downshifted=downshifted,
        encode_attempts=attempts,
    )
