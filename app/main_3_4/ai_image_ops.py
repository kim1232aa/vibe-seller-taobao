"""Pillow & staging image ops for AI 3:4 / 1:1 candidate generation."""

from __future__ import annotations

from collections.abc import Sequence
import io
from pathlib import Path
import tempfile
from typing import TYPE_CHECKING, Any

from app.main_3_4.ai_generator_prompts import (
    DEFAULT_AI_ASPECT_RATIO,
    DEFAULT_BLOCK_DENSITY_THRESHOLD,
    DEFAULT_EDGE_PIXEL_THRESHOLD,
    DEFAULT_HEAVY_BLOCK_RATIO_THRESHOLD,
    DEFAULT_TEXT_GRID_COLS,
    DEFAULT_TEXT_GRID_ROWS,
    MIN_AI_SOURCE_SIDE_PX,
    TEXT_ANALYSIS_SIZE,
    AIGenerationError,
    AIGenerationFailureReason,
    TextDensityAnalysis,
)
from app.main_3_4.generator import (
    DEFAULT_JPEG_QUALITY,
    FALLBACK_JPEG_QUALITY,
    MIN_TARGET_1_1_SIZE,
    MIN_TARGET_HEIGHT,
    MIN_TARGET_WIDTH,
    TARGET_1_1_SIZE,
    TARGET_HEIGHT,
    TARGET_WIDTH,
    _write_bytes_atomic as _write_bytes_atomic,
)
from app.taobao_publish.models import ImageAspect, image_aspect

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
    extra_reference_bytes: Sequence[bytes] = (),
    staging_dir: Path | None,
    existing_analysis: TextDensityAnalysis | None,
) -> tuple[
    Path,
    str,
    list[str],
    tuple[int, int],
    TextDensityAnalysis,
]:
    rgb = _decode_and_validate_source(source_bytes, slot_index=slot_index)
    analysis = (
        existing_analysis
        if existing_analysis is not None
        else detect_text_heavy_image(rgb)
    )
    ref_name = f'slot_{slot_index}_full.jpg'

    if staging_dir is not None:
        staging_dir.mkdir(parents=True, exist_ok=True)
    tmp_dir = Path(tempfile.mkdtemp(prefix='main34_ai_', dir=staging_dir))
    buf = io.BytesIO()
    rgb.save(buf, format='JPEG', quality=_REFERENCE_JPEG_QUALITY)
    (tmp_dir / ref_name).write_bytes(buf.getvalue())

    extra_names: list[str] = []
    for idx, extra_bytes in enumerate(extra_reference_bytes, start=1):
        extra_rgb = _decode_and_validate_source(
            extra_bytes, slot_index=slot_index
        )
        extra_name = f'slot_{slot_index}_ref_{idx}.jpg'
        extra_buf = io.BytesIO()
        extra_rgb.save(
            extra_buf, format='JPEG', quality=_REFERENCE_JPEG_QUALITY
        )
        (tmp_dir / extra_name).write_bytes(extra_buf.getvalue())
        extra_names.append(extra_name)

    return tmp_dir, ref_name, extra_names, rgb.size, analysis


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


def _target_dimensions(target_aspect: str) -> tuple[int, int]:
    """Return 2026-11 live-verified recommended target dimensions."""
    if target_aspect == '1:1':
        return TARGET_1_1_SIZE, TARGET_1_1_SIZE
    return TARGET_WIDTH, TARGET_HEIGHT


def _min_acceptable_dimensions(target_aspect: str) -> tuple[int, int]:
    """Return platform minimum acceptable dimensions (never reject compliant renders)."""
    if target_aspect == '1:1':
        return MIN_TARGET_1_1_SIZE, MIN_TARGET_1_1_SIZE
    return MIN_TARGET_WIDTH, MIN_TARGET_HEIGHT


def _finalize_ai_output_sync(
    ai_raw_bytes: bytes,
    *,
    target_aspect: str = DEFAULT_AI_ASPECT_RATIO,
    output_path: Path,
    slot_index: int,
    max_bytes: int,
    aspect_tolerance: float,
) -> tuple[Path, int, int, int, int, bool, int, int, int]:
    Image, _draw, _flt, _ops, _stat = _load_pillow()
    ai_rgb = _decode_rgb_bytes(
        ai_raw_bytes,
        reason=_R.AI_OUTPUT_CORRUPT,
        label='AI generator returned corrupt/undecodable image',
        slot_index=slot_index,
    )
    raw_w, raw_h = ai_rgb.size
    expected_aspect = (
        ImageAspect.SQUARE if target_aspect == '1:1' else ImageAspect.PORTRAIT
    )
    target_w, target_h = _target_dimensions(target_aspect)
    min_w, min_h = _min_acceptable_dimensions(target_aspect)
    if image_aspect(raw_w, raw_h, aspect_tolerance) != expected_aspect:
        raise AIGenerationError(
            _R.AI_ASPECT_RATIO_MISMATCH,
            f'AI returned {raw_w}x{raw_h}, not {target_aspect}',
            slot_index=slot_index,
            width=raw_w,
            height=raw_h,
        )
    if raw_w < min_w or raw_h < min_h:
        raise AIGenerationError(
            _R.AI_OUTPUT_TOO_SMALL,
            f'AI returned {raw_w}x{raw_h} < required {min_w}x{min_h}',
            slot_index=slot_index,
            width=raw_w,
            height=raw_h,
        )

    # 永不插值放大：>= 推荐目标时等比缩放到推荐目标（相等时跳过）；
    # 若在 [最低规格, 推荐目标) 之间则保留原始像素并如实回传宽高。
    if raw_w >= target_w and raw_h >= target_h:
        canvas = (
            ai_rgb
            if (raw_w, raw_h) == (target_w, target_h)
            else ai_rgb.resize((target_w, target_h), Image.Resampling.LANCZOS)
        )
    else:
        canvas = ai_rgb
    out_w, out_h = canvas.size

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
                width=out_w,
                height=out_h,
                size_bytes=len(encoded),
            )

    with Image.open(io.BytesIO(encoded)) as verified:
        verified.load()
        fmt = (verified.format or '').upper()
        vw, vh = verified.size
    if (
        fmt != 'JPEG'
        or vw != out_w
        or vh != out_h
        or image_aspect(vw, vh, aspect_tolerance) != expected_aspect
    ):
        raise AIGenerationError(
            _R.AI_OUTPUT_CORRUPT,
            f'Encoded output verification failed: {fmt} {vw}x{vh}',
            slot_index=slot_index,
            width=vw,
            height=vh,
        )

    path = _write_bytes_atomic(output_path, encoded)
    return (
        path,
        raw_w,
        raw_h,
        len(encoded),
        quality_used,
        downshifted,
        attempts,
        out_w,
        out_h,
    )
