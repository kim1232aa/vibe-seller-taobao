"""AI-assisted 3:4 main-image generation per slot via Magpie.

Reuses ``app.vision.generate_image`` (Magpie provider, ``aspect_ratio='3:4'``)
without duplicating gateway transport logic, and implements:
- Explainable block edge-density text detection (advisory only: tags
  ``risk='text_heavy'`` and logs thresholds/block scores; never silently
  downgrades a user's ``'ai'`` choice to ``'extend'``).
- ``crop_recomposite`` (default): crop top/bottom marketing text bands
  (default 18% / 22% from ``refs/taobao-shop-growth`` §4, parameterized),
  send only the middle product area to AI generation for a text-free 3:4
  base, then hard-paste the untouched original bands back at exact coordinates
  (no feathering/blur hiding seams) and log coordinates in ``generation_note``.
- ``full_image`` (opt-in): send the full source with strict verbatim text
  preservation instructions and tag ``risk='full_image_text_distortion'``.
- Honest typed per-slot failures: never substitutes border-extension output
  for a failed AI call, and never marks failures as success.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import io
import os
from pathlib import Path
import shutil
import tempfile
from typing import TYPE_CHECKING, Any

import httpx

from app import vision
from app.main_3_4.ai_generator_prompts import (
    AI_QC_CHECK_MAP as AI_QC_CHECK_MAP,
    DEFAULT_AI_ASPECT_RATIO as DEFAULT_AI_ASPECT_RATIO,
    DEFAULT_BLOCK_DENSITY_THRESHOLD as DEFAULT_BLOCK_DENSITY_THRESHOLD,
    DEFAULT_BOTTOM_BAND_RATIO as DEFAULT_BOTTOM_BAND_RATIO,
    DEFAULT_EDGE_PIXEL_THRESHOLD as DEFAULT_EDGE_PIXEL_THRESHOLD,
    DEFAULT_HEAVY_BLOCK_RATIO_THRESHOLD as DEFAULT_HEAVY_BLOCK_RATIO_THRESHOLD,
    DEFAULT_TEXT_GRID_COLS as DEFAULT_TEXT_GRID_COLS,
    DEFAULT_TEXT_GRID_ROWS as DEFAULT_TEXT_GRID_ROWS,
    DEFAULT_TOP_BAND_RATIO as DEFAULT_TOP_BAND_RATIO,
    FATAL_AI_FAILURE_REASONS as FATAL_AI_FAILURE_REASONS,
    RISK_FULL_IMAGE_TEXT_DISTORTION as RISK_FULL_IMAGE_TEXT_DISTORTION,
    RISK_NONE as RISK_NONE,
    RISK_TEXT_HEAVY as RISK_TEXT_HEAVY,
    TEXT_ANALYSIS_SIZE as TEXT_ANALYSIS_SIZE,
    TEXT_HEAVY_DISCLAIMER as TEXT_HEAVY_DISCLAIMER,
    AIGeneratedImageResult as AIGeneratedImageResult,
    AIGenerationError as AIGenerationError,
    AIGenerationFailureReason as AIGenerationFailureReason,
    AIMode as AIMode,
    CropRecompositeGeometry as CropRecompositeGeometry,
    GenerationMethod as GenerationMethod,
    SlotDispatchOutcome as SlotDispatchOutcome,
    SlotGenerationOptions as SlotGenerationOptions,
    SlotMethodDecision as SlotMethodDecision,
    TextDensityAnalysis as TextDensityAnalysis,
    ai_candidate_filename as ai_candidate_filename,
    ai_review_extra_instructions as ai_review_extra_instructions,
    apply_candidate_generation_fields as apply_candidate_generation_fields,
    build_ai_generation_prompt as build_ai_generation_prompt,
    build_slot_options as build_slot_options,
    compute_ai_risk,
    ensure_outside_repo,
    expected_slot_filenames as expected_slot_filenames,
    extract_generation_request_kwargs as extract_generation_request_kwargs,
    format_generation_note as format_generation_note,
    parse_ai_mode,
    requested_method_for_slot as requested_method_for_slot,
    resolve_candidate_generation_method as resolve_candidate_generation_method,
    resolve_slot_method as resolve_slot_method,
    target_filename_for_slot as target_filename_for_slot,
    validate_band_ratios,
)
from app.main_3_4.generator import (
    DEFAULT_JPEG_QUALITY,
    FALLBACK_JPEG_QUALITY,
    MAX_OUTPUT_BYTES,
    MIN_SOURCE_SIDE_PX,
    TARGET_ASPECT_RATIO,
    TARGET_HEIGHT,
    TARGET_WIDTH,
    GeneratedImageResult,
)
from app.main_3_4.review import MIN_HEIGHT, MIN_WIDTH
from app.taobao_publish.models import (
    DEFAULT_ASPECT_TOLERANCE,
    ImageAspect,
    image_aspect,
)

if TYPE_CHECKING:
    from PIL import Image as PILImage

_R = AIGenerationFailureReason
_TRANSPARENT_CANVAS_RGB = (255, 255, 255)


def _load_pillow() -> tuple[Any, Any, Any]:
    try:
        from PIL import (  # noqa: PLC0415 -- lazy: Pillow is optional
            Image,
            ImageFilter,
            ImageOps,
        )
    except ImportError as exc:
        raise AIGenerationError(
            _R.PILLOW_UNAVAILABLE, 'Pillow is required for AI 3:4 generation'
        ) from exc
    return Image, ImageFilter, ImageOps


def _to_opaque_rgb(img: PILImage.Image, image_mod: Any) -> PILImage.Image:
    if img.mode == 'RGB':
        return img.copy()
    has_alpha = 'A' in img.getbands() or (
        img.mode == 'P' and 'transparency' in img.info
    )
    if has_alpha:
        rgba = img.convert('RGBA')
        if rgba.getchannel('A').getextrema()[0] < 255:
            backdrop = image_mod.new(
                'RGBA', rgba.size, (*_TRANSPARENT_CANVAS_RGB, 255)
            )
            return image_mod.alpha_composite(backdrop, rgba).convert('RGB')
        return rgba.convert('RGB')
    return img.convert('RGB')


def _decode_rgb_bytes(
    raw_bytes: bytes,
    *,
    reason: AIGenerationFailureReason,
    label: str,
    slot_index: int | None = None,
) -> PILImage.Image:
    Image, _flt, ImageOps = _load_pillow()
    if not raw_bytes:
        raise AIGenerationError(
            reason, f'{label}: empty bytes', slot_index=slot_index
        )
    try:
        with Image.open(io.BytesIO(raw_bytes)) as opened:
            opened.load()
            return _to_opaque_rgb(ImageOps.exif_transpose(opened), Image)
    except Exception as exc:
        raise AIGenerationError(
            reason, f'{label}: {exc}', slot_index=slot_index
        ) from exc


def detect_text_heavy_image(
    img: PILImage.Image,
    *,
    grid_rows: int = DEFAULT_TEXT_GRID_ROWS,
    grid_cols: int = DEFAULT_TEXT_GRID_COLS,
    edge_pixel_threshold: int = DEFAULT_EDGE_PIXEL_THRESHOLD,
    block_density_threshold: float = DEFAULT_BLOCK_DENSITY_THRESHOLD,
    heavy_block_ratio_threshold: float = DEFAULT_HEAVY_BLOCK_RATIO_THRESHOLD,
) -> TextDensityAnalysis:
    """Pure, explainable block edge-density heuristic for text-heavy images."""
    Image, ImageFilter, _ops = _load_pillow()
    if grid_rows < 1 or grid_cols < 1:
        raise AIGenerationError(
            _R.INVALID_REQUEST,
            f'grid_rows and grid_cols must be >= 1; got {grid_rows}x{grid_cols}',
        )
    gray = img.convert('L').resize(
        (TEXT_ANALYSIS_SIZE, TEXT_ANALYSIS_SIZE), Image.Resampling.BILINEAR
    )
    edges = gray.filter(ImageFilter.FIND_EDGES)
    w, h = edges.size
    bw = max(1, w // grid_cols)
    bh = max(1, h // grid_rows)

    densities: list[float] = []
    for row in range(grid_rows):
        y0 = max(1, row * bh)
        y1 = min(h - 1, (row + 1) * bh if row < grid_rows - 1 else h - 1)
        for col in range(grid_cols):
            x0 = max(1, col * bw)
            x1 = min(w - 1, (col + 1) * bw if col < grid_cols - 1 else w - 1)
            raw = edges.crop((x0, y0, x1, y1)).tobytes()
            if not raw:
                densities.append(0.0)
                continue
            hit = sum(1 for px in raw if px >= edge_pixel_threshold)
            densities.append(round(hit / len(raw), 4))

    total_blocks = len(densities)
    heavy_count = sum(1 for d in densities if d >= block_density_threshold)
    heavy_ratio = round(heavy_count / max(1, total_blocks), 4)
    top_row = densities[:grid_cols]
    bot_row = densities[-grid_cols:]
    return TextDensityAnalysis(
        is_text_heavy=heavy_ratio >= heavy_block_ratio_threshold,
        grid_rows=grid_rows,
        grid_cols=grid_cols,
        edge_pixel_threshold=edge_pixel_threshold,
        block_density_threshold=block_density_threshold,
        heavy_block_ratio_threshold=heavy_block_ratio_threshold,
        block_densities=tuple(densities),
        heavy_block_count=heavy_count,
        total_blocks=total_blocks,
        heavy_block_ratio=heavy_ratio,
        top_band_density=round(sum(top_row) / max(1, len(top_row)), 4),
        bottom_band_density=round(sum(bot_row) / max(1, len(bot_row)), 4),
    )


def detect_text_heavy(
    source_bytes: bytes,
    *,
    grid_rows: int = DEFAULT_TEXT_GRID_ROWS,
    grid_cols: int = DEFAULT_TEXT_GRID_COLS,
    edge_pixel_threshold: int = DEFAULT_EDGE_PIXEL_THRESHOLD,
    block_density_threshold: float = DEFAULT_BLOCK_DENSITY_THRESHOLD,
    heavy_block_ratio_threshold: float = DEFAULT_HEAVY_BLOCK_RATIO_THRESHOLD,
) -> TextDensityAnalysis:
    """Decode *source_bytes* and run :func:`detect_text_heavy_image`."""
    rgb = _decode_rgb_bytes(
        source_bytes,
        reason=_R.SOURCE_UNDECODABLE,
        label='Failed to decode source image',
    )
    return detect_text_heavy_image(
        rgb,
        grid_rows=grid_rows,
        grid_cols=grid_cols,
        edge_pixel_threshold=edge_pixel_threshold,
        block_density_threshold=block_density_threshold,
        heavy_block_ratio_threshold=heavy_block_ratio_threshold,
    )


def _decode_and_validate_source(
    source_bytes: bytes,
    *,
    slot_index: int,
    aspect_tolerance: float,
) -> PILImage.Image:
    rgb = _decode_rgb_bytes(
        source_bytes,
        reason=_R.SOURCE_UNDECODABLE,
        label='Failed to decode source image',
        slot_index=slot_index,
    )
    w, h = rgb.size
    if w < MIN_SOURCE_SIDE_PX or h < MIN_SOURCE_SIDE_PX:
        raise AIGenerationError(
            _R.SOURCE_TOO_SMALL,
            f'Source {w}x{h} < {MIN_SOURCE_SIDE_PX}px',
            slot_index=slot_index,
            width=w,
            height=h,
        )
    if image_aspect(w, h, aspect_tolerance) != ImageAspect.SQUARE:
        raise AIGenerationError(
            _R.SOURCE_NOT_SQUARE,
            f'Source {w}x{h} is not 1:1 (tol={aspect_tolerance})',
            slot_index=slot_index,
            width=w,
            height=h,
        )
    return rgb


def _prepare_reference_sync(
    source_bytes: bytes,
    *,
    slot_index: int,
    ai_mode: AIMode,
    top_band_ratio: float,
    bottom_band_ratio: float,
    aspect_tolerance: float,
    staging_dir: Path | None,
    existing_analysis: TextDensityAnalysis | None,
) -> tuple[
    Path,
    str,
    PILImage.Image,
    TextDensityAnalysis,
    PILImage.Image | None,
    PILImage.Image | None,
    int,
    int,
]:
    rgb = _decode_and_validate_source(
        source_bytes, slot_index=slot_index, aspect_tolerance=aspect_tolerance
    )
    analysis = (
        existing_analysis
        if existing_analysis is not None
        else detect_text_heavy_image(rgb)
    )
    src_w, src_h = rgb.size
    top_band: PILImage.Image | None = None
    bottom_band: PILImage.Image | None = None
    top_src_px = 0
    bot_src_px = 0

    if ai_mode is AIMode.CROP_RECOMPOSITE:
        top_src_px = round(src_h * top_band_ratio)
        bot_src_px = round(src_h * bottom_band_ratio)
        if top_src_px > 0:
            top_band = rgb.crop((0, 0, src_w, top_src_px))
        if bot_src_px > 0:
            bottom_band = rgb.crop((0, src_h - bot_src_px, src_w, src_h))
        ref_img = rgb.crop((0, top_src_px, src_w, src_h - bot_src_px))
        ref_name = f'slot_{slot_index}_middle.png'
    else:
        ref_img = rgb
        ref_name = f'slot_{slot_index}_full.png'

    if staging_dir is not None:
        staging_dir.mkdir(parents=True, exist_ok=True)
    tmp_dir = Path(tempfile.mkdtemp(prefix='main34_ai_', dir=staging_dir))
    buf = io.BytesIO()
    ref_img.save(buf, format='PNG')
    (tmp_dir / ref_name).write_bytes(buf.getvalue())
    return (
        tmp_dir,
        ref_name,
        rgb,
        analysis,
        top_band,
        bottom_band,
        top_src_px,
        bot_src_px,
    )


def _encode_jpeg_bytes(
    canvas: PILImage.Image, *, quality: int, subsampling: int
) -> bytes:
    buf = io.BytesIO()
    canvas.save(
        buf,
        format='JPEG',
        quality=quality,
        subsampling=subsampling,
        optimize=True,
    )
    return buf.getvalue()


def _write_bytes_atomic(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f'.{target.stem}.', suffix='.tmp', dir=target.parent
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, 'wb') as handle:
            handle.write(data)
            handle.flush()
        tmp_path.replace(target)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _recomposite_canvas(
    ai_rgb: PILImage.Image,
    *,
    src_size: tuple[int, int],
    top_band: PILImage.Image | None,
    bottom_band: PILImage.Image | None,
    top_band_ratio: float,
    bottom_band_ratio: float,
    top_src_px: int,
    bot_src_px: int,
    slot_index: int,
) -> tuple[PILImage.Image, CropRecompositeGeometry]:
    Image, _flt, ImageOps = _load_pillow()
    src_w, _src_h = src_size
    top_out_h = round(top_src_px * TARGET_WIDTH / src_w) if top_band else 0
    bot_out_h = round(bot_src_px * TARGET_WIDTH / src_w) if bottom_band else 0
    mid_out_h = TARGET_HEIGHT - top_out_h - bot_out_h
    if mid_out_h <= 0:
        raise AIGenerationError(
            _R.INVALID_REQUEST,
            f'Band heights ({top_out_h}+{bot_out_h}) exceed canvas '
            f'{TARGET_HEIGHT}',
            slot_index=slot_index,
        )
    canvas = Image.new('RGB', (TARGET_WIDTH, TARGET_HEIGHT), (255, 255, 255))
    middle_fitted = ImageOps.fit(
        ai_rgb,
        (TARGET_WIDTH, mid_out_h),
        method=Image.Resampling.LANCZOS,
        centering=(0.5, 0.5),
    )
    canvas.paste(middle_fitted, (0, top_out_h))

    top_box: tuple[int, int, int, int] | None = None
    bot_box: tuple[int, int, int, int] | None = None
    seams: list[int] = []
    if top_band is not None and top_out_h > 0:
        top_scaled = top_band.resize(
            (TARGET_WIDTH, top_out_h), Image.Resampling.LANCZOS
        )
        # Hard paste without feathering/blur so any seam stays inspectable.
        canvas.paste(top_scaled, (0, 0))
        top_box = (0, 0, TARGET_WIDTH, top_out_h)
        if canvas.crop(top_box).tobytes() != top_scaled.tobytes():
            raise AssertionError('Top band pixels drifted on composite')
        seams.append(top_out_h)
    if bottom_band is not None and bot_out_h > 0:
        bot_scaled = bottom_band.resize(
            (TARGET_WIDTH, bot_out_h), Image.Resampling.LANCZOS
        )
        bot_y0 = TARGET_HEIGHT - bot_out_h
        canvas.paste(bot_scaled, (0, bot_y0))
        bot_box = (0, bot_y0, TARGET_WIDTH, TARGET_HEIGHT)
        if canvas.crop(bot_box).tobytes() != bot_scaled.tobytes():
            raise AssertionError('Bottom band pixels drifted on composite')
        seams.append(bot_y0)

    geometry = CropRecompositeGeometry(
        top_band_ratio=top_band_ratio,
        bottom_band_ratio=bottom_band_ratio,
        source_size=src_size,
        top_source_px=top_src_px,
        bottom_source_px=bot_src_px,
        top_paste_box=top_box,
        middle_ai_box=(0, top_out_h, TARGET_WIDTH, TARGET_HEIGHT - bot_out_h),
        bottom_paste_box=bot_box,
        seam_y=tuple(seams),
    )
    return canvas, geometry


def _finalize_ai_output_sync(
    ai_raw_bytes: bytes,
    *,
    src_size: tuple[int, int],
    ai_mode: AIMode,
    top_band: PILImage.Image | None,
    bottom_band: PILImage.Image | None,
    top_band_ratio: float,
    bottom_band_ratio: float,
    top_src_px: int,
    bot_src_px: int,
    output_path: Path,
    slot_index: int,
    max_bytes: int,
    aspect_tolerance: float,
) -> tuple[int, int, int, int, bool, int, CropRecompositeGeometry | None]:
    Image, _flt, ImageOps = _load_pillow()
    ai_rgb = _decode_rgb_bytes(
        ai_raw_bytes,
        reason=_R.AI_OUTPUT_CORRUPT,
        label='AI generator returned corrupt/undecodable image',
        slot_index=slot_index,
    )

    raw_w, raw_h = ai_rgb.size
    if image_aspect(raw_w, raw_h, aspect_tolerance) != ImageAspect.PORTRAIT:
        raise AIGenerationError(
            _R.AI_ASPECT_RATIO_MISMATCH,
            f'AI returned {raw_w}x{raw_h}, not 3:4 portrait',
            slot_index=slot_index,
            width=raw_w,
            height=raw_h,
        )
    if raw_w < MIN_WIDTH or raw_h < MIN_HEIGHT:
        raise AIGenerationError(
            _R.AI_OUTPUT_TOO_SMALL,
            f'AI returned {raw_w}x{raw_h} < required {MIN_WIDTH}x{MIN_HEIGHT}',
            slot_index=slot_index,
            width=raw_w,
            height=raw_h,
        )

    geometry: CropRecompositeGeometry | None = None
    if ai_mode is AIMode.CROP_RECOMPOSITE:
        canvas, geometry = _recomposite_canvas(
            ai_rgb,
            src_size=src_size,
            top_band=top_band,
            bottom_band=bottom_band,
            top_band_ratio=top_band_ratio,
            bottom_band_ratio=bottom_band_ratio,
            top_src_px=top_src_px,
            bot_src_px=bot_src_px,
            slot_index=slot_index,
        )
    else:
        canvas = ImageOps.fit(
            ai_rgb,
            (TARGET_WIDTH, TARGET_HEIGHT),
            method=Image.Resampling.LANCZOS,
            centering=(0.5, 0.5),
        )

    encoded = _encode_jpeg_bytes(
        canvas, quality=DEFAULT_JPEG_QUALITY, subsampling=0
    )
    quality_used, downshifted, attempts = DEFAULT_JPEG_QUALITY, False, 1
    if len(encoded) > max_bytes:
        encoded = _encode_jpeg_bytes(
            canvas, quality=FALLBACK_JPEG_QUALITY, subsampling=2
        )
        quality_used, downshifted, attempts = FALLBACK_JPEG_QUALITY, True, 2
        if len(encoded) > max_bytes:
            raise AIGenerationError(
                _R.AI_OUTPUT_TOO_LARGE,
                f'AI JPEG ({len(encoded)} bytes) > max {max_bytes}',
                slot_index=slot_index,
                width=TARGET_WIDTH,
                height=TARGET_HEIGHT,
                size_bytes=len(encoded),
            )

    with Image.open(io.BytesIO(encoded)) as verified:
        verified.load()
        fmt = (verified.format or '').upper()
        vw, vh = verified.size
    if (
        fmt != 'JPEG'
        or vw != TARGET_WIDTH
        or vh != TARGET_HEIGHT
        or (vw / vh) != TARGET_ASPECT_RATIO
    ):
        raise AIGenerationError(
            _R.AI_OUTPUT_CORRUPT,
            f'Encoded output verification failed: {fmt} {vw}x{vh}',
            slot_index=slot_index,
            width=vw,
            height=vh,
        )

    _write_bytes_atomic(output_path, encoded)
    return (
        raw_w,
        raw_h,
        len(encoded),
        quality_used,
        downshifted,
        attempts,
        geometry,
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
    ai_mode: AIMode | str = AIMode.CROP_RECOMPOSITE,
    top_band_ratio: float = DEFAULT_TOP_BAND_RATIO,
    bottom_band_ratio: float = DEFAULT_BOTTOM_BAND_RATIO,
    max_bytes: int = MAX_OUTPUT_BYTES,
    aspect_tolerance: float = DEFAULT_ASPECT_TOLERANCE,
    text_analysis: TextDensityAnalysis | None = None,
    generate_image_fn: Callable[..., Awaitable[bytes]] | None = None,
    client: Any = None,
) -> AIGeneratedImageResult:
    """Generate one 1440x1920 3:4 AI candidate via ``app.vision.generate_image``."""
    resolved_mode = parse_ai_mode(ai_mode)
    top_r, bot_r = validate_band_ratios(top_band_ratio, bottom_band_ratio)
    filename = ai_candidate_filename(item_id, slot_index)
    target_dir = ensure_outside_repo(Path(output_dir))
    resolved_staging = (
        ensure_outside_repo(Path(staging_dir)) if staging_dir else None
    )
    try:
        resolved_model = vision.resolve_request_model('magpie', model)
    except vision.VisionConfigError as exc:
        raise AIGenerationError(
            _R.INVALID_REQUEST, str(exc), slot_index=slot_index
        ) from exc

    (
        tmp_dir,
        ref_name,
        src_rgb,
        analysis,
        top_band,
        bottom_band,
        top_src_px,
        bot_src_px,
    ) = await asyncio.to_thread(
        _prepare_reference_sync,
        source_bytes,
        slot_index=slot_index,
        ai_mode=resolved_mode,
        top_band_ratio=top_r,
        bottom_band_ratio=bot_r,
        aspect_tolerance=aspect_tolerance,
        staging_dir=resolved_staging,
        existing_analysis=text_analysis,
    )

    prompt = build_ai_generation_prompt(
        title, slot_index, ai_mode=resolved_mode.value
    )
    gen_fn = generate_image_fn or vision.generate_image
    call_kwargs: dict[str, Any] = {
        'prompt': prompt,
        'model': resolved_model,
        'reference_images': [ref_name],
        'task_dir': tmp_dir,
        'aspect_ratio': DEFAULT_AI_ASPECT_RATIO,
        'provider': 'magpie',
    }
    if client is not None:
        call_kwargs['client'] = client

    try:
        try:
            ai_raw_bytes = await gen_fn(**call_kwargs)
        except Exception as exc:
            raise _map_vision_exception(exc, slot_index=slot_index) from exc

        output_path = target_dir / filename
        (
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
            src_size=src_rgb.size,
            ai_mode=resolved_mode,
            top_band=top_band,
            bottom_band=bottom_band,
            top_band_ratio=top_r,
            bottom_band_ratio=bot_r,
            top_src_px=top_src_px,
            bot_src_px=bot_src_px,
            output_path=output_path,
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
        model=resolved_model,
        aspect_ratio=DEFAULT_AI_ASPECT_RATIO,
        text_analysis=analysis,
        ai_mode=resolved_mode,
        risk=risk,
        recomposite_geometry=geometry,
        raw_ai_size=(raw_w, raw_h),
        output_size=(TARGET_WIDTH, TARGET_HEIGHT),
    )
    return AIGeneratedImageResult(
        item_id=item_id.strip(),
        slot_index=slot_index,
        output_path=output_path,
        filename=filename,
        width=TARGET_WIDTH,
        height=TARGET_HEIGHT,
        raw_ai_width=raw_w,
        raw_ai_height=raw_h,
        aspect_ratio=DEFAULT_AI_ASPECT_RATIO,
        size_bytes=size_bytes,
        generation_method=GenerationMethod.AI,
        ai_mode=resolved_mode,
        model_used=resolved_model,
        risk=risk,
        generation_note=note,
        text_analysis=analysis,
        recomposite_geometry=geometry,
        jpeg_quality=quality_used,
        quality_downshifted=downshifted,
        encode_attempts=attempts,
    )


async def generate_slot_with_policy(
    raw_bytes: bytes,
    *,
    item_id: str,
    title: str,
    slot_index: int,
    output_dir: Path,
    staging_dir: Path | None,
    opts: SlotGenerationOptions | None,
    extend_fn: Callable[[], GeneratedImageResult],
) -> SlotDispatchOutcome:
    """Dispatch one slot to extend or AI strictly honoring user selection."""
    req_method = requested_method_for_slot(slot_index, opts)
    if req_method is GenerationMethod.EXTEND:
        gen_res = await asyncio.to_thread(extend_fn)
        note = format_generation_note(
            generation_method=GenerationMethod.EXTEND,
            requested_method=GenerationMethod.EXTEND,
            model='',
            aspect_ratio=DEFAULT_AI_ASPECT_RATIO,
            risk=RISK_NONE,
            output_size=(gen_res.width, gen_res.height),
            extension_method=gen_res.method.value,
            choice_reason=gen_res.choice_reason,
        )
        return SlotDispatchOutcome(
            image_path=gen_res.output_path,
            filename=gen_res.filename,
            width=gen_res.width,
            height=gen_res.height,
            size_bytes=gen_res.size_bytes,
            extension_method=gen_res.method,
            model_used=None,
            generation_method=GenerationMethod.EXTEND,
            generation_note=note,
            risk=RISK_NONE,
        )

    assert opts is not None
    analysis = await asyncio.to_thread(detect_text_heavy, raw_bytes)
    decision = resolve_slot_method(slot_index, analysis, opts=opts)
    ai_res = await generate_ai_3_4_image(
        raw_bytes,
        item_id,
        slot_index,
        title=title,
        output_dir=output_dir,
        staging_dir=staging_dir,
        model=opts.ai_model,
        ai_mode=decision.ai_mode,
        top_band_ratio=opts.top_band_ratio,
        bottom_band_ratio=opts.bottom_band_ratio,
        text_analysis=analysis,
        generate_image_fn=opts.ai_generate_fn,
    )
    return SlotDispatchOutcome(
        image_path=ai_res.output_path,
        filename=ai_res.filename,
        width=ai_res.width,
        height=ai_res.height,
        size_bytes=ai_res.size_bytes,
        extension_method=None,
        model_used=ai_res.model_used,
        generation_method=GenerationMethod.AI,
        generation_note=ai_res.generation_note,
        risk=ai_res.risk,
        aspect_ratio=ai_res.aspect_ratio,
    )
