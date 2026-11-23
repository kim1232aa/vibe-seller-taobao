"""AI-assisted 3:4 main-image generation per slot via Magpie.

Reuses ``app.vision.generate_image`` (Magpie provider, ``aspect_ratio='3:4'``)
without duplicating gateway transport logic:
- ``AIMode.OUTPAINT`` (default): scales the original source to width 1440
  (1440x1440 for 1:1; height <= 1440 for non-square), places it centered on a
  1440x1920 canvas with edge-mean top/bottom bands softened in an outer 60px
  ring as the *model reference only*, asks Magpie to extend only the
  background outward, then pastes the untouched original pixels back over the
  center (asserting byte-for-byte identity pre-encode) and measures actual
  seam colour jumps (tagging ``risk='visible_seam'`` above threshold).
- ``AIMode.FULL_IMAGE`` (opt-in): sends the full original with explicit
  verbatim text-preservation instructions and tags
  ``risk='full_image_text_distortion'``.
- Explainable 4x4 edge-density text detection tags ``risk='text_heavy'`` and
  writes all thresholds and block scores into ``generation_note``; it never
  silently downgrades a user's ``'ai'`` choice to ``'extend'``.
- Honest typed per-slot failures: never substitutes border-extension output
  for a failed AI call.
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
    requested_method_for_slot as requested_method_for_slot,
    requested_model_for_slot as requested_model_for_slot,
    resolve_slot_method as resolve_slot_method,
)
from app.main_3_4.generator import (
    DEFAULT_JPEG_QUALITY,
    FALLBACK_JPEG_QUALITY,
    MAX_OUTPUT_BYTES,
    TARGET_ASPECT_RATIO,
    TARGET_HEIGHT,
    TARGET_WIDTH,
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
_REFERENCE_JPEG_QUALITY = 90


def _load_pillow() -> tuple[Any, Any, Any, Any, Any]:
    try:
        from PIL import (  # noqa: PLC0415 -- lazy: Pillow is optional
            Image,
            ImageDraw,
            ImageFilter,
            ImageOps,
            ImageStat,
        )
    except ImportError as exc:
        raise AIGenerationError(
            _R.PILLOW_UNAVAILABLE, 'Pillow is required for AI 3:4 generation'
        ) from exc
    return Image, ImageDraw, ImageFilter, ImageOps, ImageStat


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
    Image, _draw, _flt, ImageOps, _stat = _load_pillow()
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
    Image, _draw, ImageFilter, _ops, _stat = _load_pillow()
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


def _edge_mean_rgb(
    im: PILImage.Image, box: tuple[int, int, int, int]
) -> tuple[int, int, int]:
    _Image, _draw, _flt, _ops, ImageStat = _load_pillow()
    mean = ImageStat.Stat(im.crop(box)).mean[:3]
    return (
        max(0, min(255, int(mean[0]))),
        max(0, min(255, int(mean[1]))),
        max(0, min(255, int(mean[2]))),
    )


def measure_seam_color_step(im: PILImage.Image, y: int) -> float:
    """Mean per-channel RGB jump across row *y* (0 = perfectly continuous)."""
    tw = im.width
    above = im.crop((0, max(0, y - 6), tw, max(1, y - 2))).resize((48, 1))
    below = im.crop((
        0,
        min(im.height - 1, y + 3),
        tw,
        min(im.height, y + 7),
    )).resize((48, 1))
    a_bytes = above.tobytes()
    b_bytes = below.tobytes()
    if not a_bytes or len(a_bytes) != len(b_bytes):
        return 0.0
    return round(
        sum(abs(a - b) for a, b in zip(a_bytes, b_bytes, strict=True))
        / len(a_bytes),
        2,
    )


def scale_source_for_outpaint(src_rgb: PILImage.Image) -> PILImage.Image:
    """Scale source to width 1440 with height <= 1440 (square -> 1440x1440)."""
    Image, _draw, _flt, ImageOps, _stat = _load_pillow()
    src_w, src_h = src_rgb.size
    if src_w == src_h:
        if (src_w, src_h) == (TARGET_WIDTH, TARGET_WIDTH):
            return src_rgb.copy()
        return ImageOps.fit(
            src_rgb,
            (TARGET_WIDTH, TARGET_WIDTH),
            method=Image.Resampling.LANCZOS,
            centering=(0.5, 0.5),
        )
    scaled_h = round(src_h * TARGET_WIDTH / src_w)
    if scaled_h <= TARGET_WIDTH:
        return src_rgb.resize(
            (TARGET_WIDTH, max(1, scaled_h)), Image.Resampling.LANCZOS
        )
    return ImageOps.fit(
        src_rgb,
        (TARGET_WIDTH, TARGET_WIDTH),
        method=Image.Resampling.LANCZOS,
        centering=(0.5, 0.5),
    )


def build_outpaint_reference(
    src_placed: PILImage.Image,
    *,
    blur_radius: int = OUTPAINT_REF_BLUR_RADIUS,
    feather_px: int = OUTPAINT_REF_FEATHER_PX,
) -> tuple[PILImage.Image, int, tuple[int, int, int], tuple[int, int, int]]:
    """Build the 1440x1920 model reference image for background outpainting.

    Fills top/bottom bands with edge-strip mean RGB and blends a Gaussian-blurred
    version within the 60px ring outside the centered source so the model sees
    one continuous photograph instead of a hard collage boundary.
    This image is sent ONLY to the model as reference, never used as final.
    """
    Image, ImageDraw, ImageFilter, _ops, _stat = _load_pillow()
    placed_w, placed_h = src_placed.size
    sample_h = min(OUTPAINT_EDGE_SAMPLE_PX, placed_h)
    top_c = _edge_mean_rgb(src_placed, (0, 0, placed_w, sample_h))
    bot_c = _edge_mean_rgb(
        src_placed, (0, max(0, placed_h - sample_h), placed_w, placed_h)
    )
    y0 = (TARGET_HEIGHT - placed_h) // 2
    y1 = y0 + placed_h

    canvas = Image.new('RGB', (TARGET_WIDTH, TARGET_HEIGHT), (255, 255, 255))
    draw = ImageDraw.Draw(canvas)
    if y0 > 0:
        draw.rectangle((0, 0, TARGET_WIDTH, y0), fill=top_c)
    if y1 < TARGET_HEIGHT:
        draw.rectangle((0, y1, TARGET_WIDTH, TARGET_HEIGHT), fill=bot_c)
    canvas.paste(src_placed, (0, y0))

    if blur_radius > 0 and feather_px > 0:
        blurred = canvas.filter(ImageFilter.GaussianBlur(blur_radius))
        mask = Image.new('L', (TARGET_WIDTH, TARGET_HEIGHT), 0)
        mask_draw = ImageDraw.Draw(mask)
        if y0 > 0:
            mask_draw.rectangle(
                (0, max(0, y0 - feather_px), TARGET_WIDTH, y0), fill=255
            )
        if y1 < TARGET_HEIGHT:
            mask_draw.rectangle(
                (0, y1, TARGET_WIDTH, min(TARGET_HEIGHT, y1 + feather_px)),
                fill=255,
            )
        canvas = Image.composite(blurred, canvas, mask)
    return canvas, y0, top_c, bot_c


def compose_outpaint_canvas(
    src_placed: PILImage.Image,
    ai_rgb: PILImage.Image,
    *,
    source_size: tuple[int, int] | None = None,
    top_edge_rgb: tuple[int, int, int] = (255, 255, 255),
    bottom_edge_rgb: tuple[int, int, int] = (255, 255, 255),
) -> tuple[PILImage.Image, OutpaintGeometry]:
    """Composite untouched ``src_placed`` over AI-outpainted 1440x1920 base.

    Never feathers the final seam; asserts byte-for-byte identity of the center
    placed rectangle and measures actual seam colour jumps on the composite.
    """
    Image, _draw, _flt, ImageOps, _stat = _load_pillow()
    placed_w, placed_h = src_placed.size
    y0 = (TARGET_HEIGHT - placed_h) // 2
    y1 = y0 + placed_h
    placed_box = (0, y0, placed_w, y1)

    ai_fit = ImageOps.fit(
        ai_rgb,
        (TARGET_WIDTH, TARGET_HEIGHT),
        method=Image.Resampling.LANCZOS,
        centering=(0.5, 0.5),
    )
    final = ai_fit.copy()
    final.paste(src_placed, (0, y0))
    if final.crop(placed_box).tobytes() != src_placed.tobytes():
        raise AssertionError('Center placed pixels drifted from original')

    seams: list[int] = []
    step_top: float | None = None
    step_bot: float | None = None
    if y0 >= 6:
        seams.append(y0)
        step_top = measure_seam_color_step(final, y0)
    if y1 <= TARGET_HEIGHT - 7:
        seams.append(y1)
        step_bot = measure_seam_color_step(final, y1)
    steps = [s for s in (step_top, step_bot) if s is not None]
    geometry = OutpaintGeometry(
        source_size=source_size or src_placed.size,
        placed_size=(placed_w, placed_h),
        placed_box=placed_box,
        top_band_px=y0,
        bottom_band_px=TARGET_HEIGHT - y1,
        seam_y=tuple(seams),
        seam_color_step_top=step_top,
        seam_color_step_bottom=step_bot,
        seam_color_step_max=max(steps) if steps else 0.0,
        top_edge_rgb=top_edge_rgb,
        bottom_edge_rgb=bottom_edge_rgb,
    )
    return final, geometry


def _decode_and_validate_source(
    source_bytes: bytes, *, slot_index: int
) -> PILImage.Image:
    rgb = _decode_rgb_bytes(
        source_bytes,
        reason=_R.SOURCE_UNDECODABLE,
        label='Failed to decode source image',
        slot_index=slot_index,
    )
    w, h = rgb.size
    if w < MIN_AI_SOURCE_SIDE_PX or h < MIN_AI_SOURCE_SIDE_PX:
        raise AIGenerationError(
            _R.SOURCE_TOO_SMALL,
            f'Source {w}x{h} < {MIN_AI_SOURCE_SIDE_PX}px',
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
    staging_dir: Path | None,
    existing_analysis: TextDensityAnalysis | None,
) -> tuple[
    Path,
    str,
    tuple[int, int],
    PILImage.Image,
    TextDensityAnalysis,
    tuple[int, int, int],
    tuple[int, int, int],
]:
    rgb = _decode_and_validate_source(source_bytes, slot_index=slot_index)
    analysis = (
        existing_analysis
        if existing_analysis is not None
        else detect_text_heavy_image(rgb)
    )
    top_c = (255, 255, 255)
    bot_c = (255, 255, 255)
    if ai_mode is AIMode.OUTPAINT:
        src_placed = scale_source_for_outpaint(rgb)
        ref_img, _y0, top_c, bot_c = build_outpaint_reference(src_placed)
        ref_name = f'slot_{slot_index}_outpaint_ref.jpg'
    else:
        src_placed = rgb
        ref_img = rgb
        ref_name = f'slot_{slot_index}_full.jpg'

    if staging_dir is not None:
        staging_dir.mkdir(parents=True, exist_ok=True)
    tmp_dir = Path(tempfile.mkdtemp(prefix='main34_ai_', dir=staging_dir))
    buf = io.BytesIO()
    ref_img.save(buf, format='JPEG', quality=_REFERENCE_JPEG_QUALITY)
    (tmp_dir / ref_name).write_bytes(buf.getvalue())
    return tmp_dir, ref_name, rgb.size, src_placed, analysis, top_c, bot_c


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


def _finalize_ai_output_sync(
    ai_raw_bytes: bytes,
    *,
    source_size: tuple[int, int],
    src_placed: PILImage.Image,
    ai_mode: AIMode,
    top_edge_rgb: tuple[int, int, int],
    bottom_edge_rgb: tuple[int, int, int],
    output_path: Path,
    slot_index: int,
    max_bytes: int,
    aspect_tolerance: float,
) -> tuple[int, int, int, int, bool, int, OutpaintGeometry | None]:
    Image, _draw, _flt, ImageOps, _stat = _load_pillow()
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

    geometry: OutpaintGeometry | None = None
    if ai_mode is AIMode.OUTPAINT:
        canvas, geometry = compose_outpaint_canvas(
            src_placed,
            ai_rgb,
            source_size=source_size,
            top_edge_rgb=top_edge_rgb,
            bottom_edge_rgb=bottom_edge_rgb,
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
    ai_mode: AIMode | str = AIMode.OUTPAINT,
    max_bytes: int = MAX_OUTPUT_BYTES,
    aspect_tolerance: float = DEFAULT_ASPECT_TOLERANCE,
    text_analysis: TextDensityAnalysis | None = None,
    generate_image_fn: Callable[..., Awaitable[bytes]] | None = None,
    client: Any = None,
) -> AIGeneratedImageResult:
    """Generate one 1440x1920 3:4 AI candidate via ``app.vision.generate_image``."""
    resolved_mode = parse_ai_mode(ai_mode)
    filename = ai_candidate_filename(item_id, slot_index)
    target_dir = ensure_outside_repo(Path(output_dir))
    resolved_staging = (
        ensure_outside_repo(Path(staging_dir)) if staging_dir else None
    )
    requested_model = (model or '').strip() or DEFAULT_WORKBENCH_AI_MODEL
    try:
        resolved_model = vision.resolve_request_model('magpie', requested_model)
    except vision.VisionConfigError as exc:
        raise AIGenerationError(
            _R.INVALID_REQUEST, str(exc), slot_index=slot_index
        ) from exc

    (
        tmp_dir,
        ref_name,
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
            source_size=source_size,
            src_placed=src_placed,
            ai_mode=resolved_mode,
            top_edge_rgb=top_c,
            bottom_edge_rgb=bot_c,
            output_path=output_path,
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
        aspect_ratio=DEFAULT_AI_ASPECT_RATIO,
        text_analysis=analysis,
        ai_mode=resolved_mode,
        risk=risk,
        outpaint_geometry=geometry,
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
        outpaint_geometry=geometry,
        jpeg_quality=quality_used,
        quality_downshifted=downshifted,
        encode_attempts=attempts,
    )
