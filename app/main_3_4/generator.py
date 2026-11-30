"""Deterministic 3:4 main-image generator using zero-edit border extension.

Live verification on Taobao/Tmall Qianniu (``all_sucai``) established:
- Target format: 3:4 portrait JPEG at ``1440x1920``, max 5 slots, <= 20 MB,
  source dimensions >= 200 px, main-image filename prefix ``1_<itemId>_<n>.jpg``.
- Image-to-image AI redraw distorts Chinese marketing text and shrinks the
  product, so this module never calls any image model and never alters source
  pixels inside the placed source rectangle.
- Two deterministic border-extension strategies preserve every source pixel:
  1. ``flat_gradient`` (studio/white backgrounds): samples top/bottom edge
     strips and fills padding with a linear gradient matched to strip means.
  2. ``blurred_cover`` (scene/textured backgrounds): scales source to cover
     ``1440x1920``, applies ``GaussianBlur(48)`` background, and pastes the
     sharp scaled source centred at width ``1440``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
import io
import os
from pathlib import Path
import re
import tempfile
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict

from app.browser.wrapper import validate_store_slug
from app.config import DOWNLOADS_DIR
from app.taobao_publish.models import (
    DEFAULT_ASPECT_TOLERANCE,
    ImageAspect,
    image_aspect,
)

if TYPE_CHECKING:
    from PIL import Image as PILImage

TARGET_WIDTH = 1440
TARGET_HEIGHT = 1920
TARGET_ASPECT_RATIO = TARGET_WIDTH / TARGET_HEIGHT
MAX_MAIN_3_4_SLOTS = 5
MAX_OUTPUT_BYTES = 20 * 1024 * 1024
MIN_SOURCE_SIDE_PX = 200
UPLOAD_PREFIX_MAIN = '1_'

DEFAULT_EDGE_STRIP_PX = 8
DEFAULT_EDGE_VARIANCE_THRESHOLD = 100.0
DEFAULT_BLUR_RADIUS = 48.0
DEFAULT_JPEG_QUALITY = 95
FALLBACK_JPEG_QUALITY = 75

_REPO_ROOT = Path(__file__).resolve().parents[2]
_TRANSPARENT_CANVAS_RGB = (255, 255, 255)


class ExtensionMethod(StrEnum):
    """Deterministic border-extension methods preserving all source pixels."""

    FLAT_GRADIENT = 'flat_gradient'
    BLURRED_COVER = 'blurred_cover'


class GenerationFailureReason(StrEnum):
    """Typed rejection reasons for deterministic 3:4 generation."""

    INSUFFICIENT_SOURCE_IMAGES = 'insufficient_source_images'
    REQUESTED_COUNT_EXCEEDS_MAX = 'requested_count_exceeds_max'
    INVALID_REQUEST = 'invalid_request'
    SOURCE_NOT_FOUND = 'source_not_found'
    SOURCE_UNDECODABLE = 'source_undecodable'
    SOURCE_TOO_SMALL = 'source_too_small'
    SOURCE_NOT_SQUARE = 'source_not_square'
    OUTPUT_DIMENSIONS_INVALID = 'output_dimensions_invalid'
    OUTPUT_TOO_LARGE = 'output_too_large'
    OUTPUT_DIR_INSIDE_REPO = 'output_dir_inside_repo'
    PILLOW_UNAVAILABLE = 'pillow_unavailable'


class GenerationError(ValueError):
    """Typed failure carrying a structured reason and measured context."""

    def __init__(
        self,
        reason: GenerationFailureReason,
        detail: str,
        *,
        source_path: Path | None = None,
        slot_index: int | None = None,
        width: int | None = None,
        height: int | None = None,
        size_bytes: int | None = None,
    ) -> None:
        self.reason = reason
        self.detail = detail
        self.source_path = source_path
        self.slot_index = slot_index
        self.width = width
        self.height = height
        self.size_bytes = size_bytes
        super().__init__(f'{reason.value}: {detail}')


class EdgeAnalysis(BaseModel):
    """Measured edge-strip statistics and chosen border-extension method."""

    model_config = ConfigDict(frozen=True)

    method: ExtensionMethod
    reason: str
    edge_variance: float
    top_variance: float
    bottom_variance: float
    variance_threshold: float
    strip_height_px: int
    top_mean_rgb: tuple[int, int, int]
    bottom_mean_rgb: tuple[int, int, int]


class GeneratedImageResult(BaseModel):
    """Metadata for a single generated 1440x1920 3:4 main-image JPEG."""

    model_config = ConfigDict(frozen=True)

    item_id: str
    slot_index: int
    source_path: Path
    output_path: Path
    filename: str
    source_width: int
    source_height: int
    width: int
    height: int
    aspect_ratio: float
    size_bytes: int
    placed_box: tuple[int, int, int, int]
    method: ExtensionMethod
    choice_reason: str
    edge_analysis: EdgeAnalysis
    jpeg_quality: int
    quality_downshifted: bool
    encode_attempts: int
    model_used: None = None


class ItemGenerationResult(BaseModel):
    """Ordered 3:4 generation batch result for one item."""

    model_config = ConfigDict(frozen=True)

    store_slug: str
    item_id: str
    output_dir: Path
    requested_count: int | None
    source_count: int
    generated_count: int
    outputs: tuple[GeneratedImageResult, ...]


@dataclass(frozen=True)
class _RenderOptions:
    max_bytes: int = MAX_OUTPUT_BYTES
    initial_quality: int = DEFAULT_JPEG_QUALITY
    fallback_quality: int = FALLBACK_JPEG_QUALITY
    variance_threshold: float = DEFAULT_EDGE_VARIANCE_THRESHOLD
    blur_radius: float = DEFAULT_BLUR_RADIUS
    strip_height: int = DEFAULT_EDGE_STRIP_PX
    aspect_tolerance: float = DEFAULT_ASPECT_TOLERANCE


_R = GenerationFailureReason


def _load_pillow() -> tuple[Any, Any, Any, Any]:
    """Import Pillow lazily so server boot tolerates optional imaging deps."""
    try:
        from PIL import (  # noqa: PLC0415 -- lazy: Pillow is optional
            Image,
            ImageFilter,
            ImageOps,
            ImageStat,
        )
    except ImportError as exc:
        raise GenerationError(
            _R.PILLOW_UNAVAILABLE, 'Pillow is required for 3:4 generation'
        ) from exc
    return Image, ImageFilter, ImageOps, ImageStat


def _validate_item_id(item_id: str) -> str:
    if not isinstance(item_id, str):
        raise GenerationError(_R.INVALID_REQUEST, 'item_id must be str')
    stripped = item_id.strip()
    if not stripped or '..' in stripped or '/' in stripped or '\\' in stripped:
        raise GenerationError(
            _R.INVALID_REQUEST, f'Invalid item_id: {item_id!r}'
        )
    return stripped


def candidate_filename(
    item_id: str, slot_index: int = 1, ext: str = 'jpg'
) -> str:
    """Format filename with Qianniu's ``1_<itemId>_<n>.jpg`` convention."""
    clean_item = _validate_item_id(item_id)
    if not 1 <= slot_index <= MAX_MAIN_3_4_SLOTS:
        raise GenerationError(
            _R.INVALID_REQUEST,
            f'slot_index must be 1..{MAX_MAIN_3_4_SLOTS}; got {slot_index}',
            slot_index=slot_index,
        )
    safe_item = re.sub(r'[^A-Za-z0-9_-]', '_', clean_item) or 'item'
    clean_ext = ext.lstrip('.').lower() or 'jpg'
    return f'{UPLOAD_PREFIX_MAIN}{safe_item}_{slot_index}.{clean_ext}'


def _ensure_outside_repo(target_dir: Path) -> Path:
    resolved = target_dir.resolve()
    repo_resolved = _REPO_ROOT.resolve()
    if resolved == repo_resolved or resolved.is_relative_to(repo_resolved):
        raise GenerationError(
            _R.OUTPUT_DIR_INSIDE_REPO,
            f'Output dir must be outside repo ({resolved})',
        )
    return target_dir


def resolve_store_download_dir(
    store_slug: str,
    *,
    downloads_root: Path | None = None,
    create: bool = True,
) -> Path:
    """Return ``<downloads_root>/<slug>`` after validating slug and guard."""
    try:
        slug = validate_store_slug(store_slug)
    except ValueError as exc:
        raise GenerationError(_R.INVALID_REQUEST, str(exc)) from exc
    root = Path(downloads_root) if downloads_root is not None else DOWNLOADS_DIR
    target_dir = _ensure_outside_repo(root / slug)
    if create:
        target_dir.mkdir(parents=True, exist_ok=True)
    return target_dir


def _resolve_target_dir(
    *,
    store_slug: str | None,
    output_dir: str | Path | None,
    downloads_root: str | Path | None,
) -> Path:
    if output_dir is not None:
        return _ensure_outside_repo(Path(output_dir))
    if store_slug is None:
        raise GenerationError(
            _R.INVALID_REQUEST, 'Either store_slug or output_dir is required'
        )
    root = Path(downloads_root) if downloads_root is not None else None
    return resolve_store_download_dir(
        store_slug, downloads_root=root, create=False
    )


def _clamp_rgb_tuple(values: Sequence[float]) -> tuple[int, int, int]:
    return (
        max(0, min(255, round(values[0]))),
        max(0, min(255, round(values[1]))),
        max(0, min(255, round(values[2]))),
    )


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


def _load_and_validate_source(
    source_path: Path, *, slot_index: int | None, aspect_tolerance: float
) -> tuple[PILImage.Image, int, int]:
    Image, _flt, ImageOps, _stat = _load_pillow()
    ctx: dict[str, Any] = {'source_path': source_path, 'slot_index': slot_index}
    if not source_path.is_file():
        raise GenerationError(
            _R.SOURCE_NOT_FOUND, f'Source not found: {source_path}', **ctx
        )
    try:
        raw_bytes = source_path.read_bytes()
        if not raw_bytes:
            raise ValueError('empty file')
        with Image.open(io.BytesIO(raw_bytes)) as opened:
            opened.load()
            rgb = _to_opaque_rgb(ImageOps.exif_transpose(opened), Image)
    except Exception as exc:
        raise GenerationError(
            _R.SOURCE_UNDECODABLE,
            f'Failed to decode {source_path}: {exc}',
            **ctx,
        ) from exc

    src_w, src_h = rgb.size
    if src_w < MIN_SOURCE_SIDE_PX or src_h < MIN_SOURCE_SIDE_PX:
        raise GenerationError(
            _R.SOURCE_TOO_SMALL,
            f'Source {src_w}x{src_h} < {MIN_SOURCE_SIDE_PX}px',
            width=src_w,
            height=src_h,
            **ctx,
        )
    if image_aspect(src_w, src_h, aspect_tolerance) != ImageAspect.SQUARE:
        raise GenerationError(
            _R.SOURCE_NOT_SQUARE,
            f'Source {src_w}x{src_h} is not 1:1 (tol={aspect_tolerance})',
            width=src_w,
            height=src_h,
            **ctx,
        )
    return rgb, src_w, src_h


def analyze_edge_strips(
    scaled_rgb: PILImage.Image,
    *,
    strip_height: int = DEFAULT_EDGE_STRIP_PX,
    variance_threshold: float = DEFAULT_EDGE_VARIANCE_THRESHOLD,
    blur_radius: float = DEFAULT_BLUR_RADIUS,
) -> EdgeAnalysis:
    """Measure top and bottom edge-strip color variance to pick extension."""
    _Image, _flt, _ops, ImageStat = _load_pillow()
    if strip_height < 1 or variance_threshold < 0:
        raise GenerationError(
            _R.INVALID_REQUEST,
            f'Invalid strip_height={strip_height} or '
            f'variance_threshold={variance_threshold}',
        )

    width, height = scaled_rgb.size
    eff_strip = max(1, min(strip_height, height // 4))
    top_stat = ImageStat.Stat(scaled_rgb.crop((0, 0, width, eff_strip)))
    bot_stat = ImageStat.Stat(
        scaled_rgb.crop((0, height - eff_strip, width, height))
    )
    top_var = sum(top_stat.var) / 3.0
    bot_var = sum(bot_stat.var) / 3.0
    edge_var = max(top_var, bot_var)

    if edge_var <= variance_threshold:
        method = ExtensionMethod.FLAT_GRADIENT
        reason = (
            f'edge variance {edge_var:.2f} <= {variance_threshold:.2f} '
            f'(top={top_var:.2f}, bottom={bot_var:.2f}); '
            'selected flat_gradient from sampled top/bottom strips'
        )
    else:
        method = ExtensionMethod.BLURRED_COVER
        reason = (
            f'edge variance {edge_var:.2f} > {variance_threshold:.2f} '
            f'(top={top_var:.2f}, bottom={bot_var:.2f}); '
            f'selected blurred_cover (GaussianBlur radius={blur_radius:g})'
        )

    return EdgeAnalysis(
        method=method,
        reason=reason,
        edge_variance=round(edge_var, 4),
        top_variance=round(top_var, 4),
        bottom_variance=round(bot_var, 4),
        variance_threshold=variance_threshold,
        strip_height_px=eff_strip,
        top_mean_rgb=_clamp_rgb_tuple(top_stat.mean),
        bottom_mean_rgb=_clamp_rgb_tuple(bot_stat.mean),
    )


def _interpolate_rows(
    start_rgb: tuple[int, int, int],
    end_rgb: tuple[int, int, int],
    count: int,
) -> list[tuple[int, int, int]]:
    if count <= 0:
        return []
    if count == 1:
        return [end_rgb]
    denom = count - 1
    return [
        _clamp_rgb_tuple([
            start_rgb[c] + (end_rgb[c] - start_rgb[c]) * (idx / denom)
            for c in range(3)
        ])
        for idx in range(count)
    ]


def _build_flat_gradient_background(
    analysis: EdgeAnalysis, *, scaled_height: int, top_pad: int
) -> PILImage.Image:
    Image, _flt, _ops, _stat = _load_pillow()
    bottom_pad = TARGET_HEIGHT - (top_pad + scaled_height)
    top_mean, bot_mean = analysis.top_mean_rgb, analysis.bottom_mean_rgb
    delta = tuple(top_mean[c] - bot_mean[c] for c in range(3))
    top_f = (top_pad / max(1, scaled_height)) * 0.5
    bot_f = (bottom_pad / max(1, scaled_height)) * 0.5
    outer_top = _clamp_rgb_tuple([
        top_mean[c] + delta[c] * top_f for c in range(3)
    ])
    outer_bot = _clamp_rgb_tuple([
        bot_mean[c] - delta[c] * bot_f for c in range(3)
    ])

    col_rows = (
        _interpolate_rows(outer_top, top_mean, top_pad)
        + [top_mean] * scaled_height
        + _interpolate_rows(bot_mean, outer_bot, bottom_pad)
    )
    column = Image.new('RGB', (1, TARGET_HEIGHT))
    column.putdata(col_rows)
    return column.resize(
        (TARGET_WIDTH, TARGET_HEIGHT), Image.Resampling.NEAREST
    )


def compose_3_4_canvas(
    source_rgb: PILImage.Image,
    *,
    strip_height: int = DEFAULT_EDGE_STRIP_PX,
    variance_threshold: float = DEFAULT_EDGE_VARIANCE_THRESHOLD,
    blur_radius: float = DEFAULT_BLUR_RADIUS,
) -> tuple[
    PILImage.Image, EdgeAnalysis, tuple[int, int, int, int], PILImage.Image
]:
    """Build a 1440x1920 RGB canvas with exact source pixels placed at center.

    Returns ``(canvas, edge_analysis, placed_box, scaled_source)``.
    """
    Image, ImageFilter, ImageOps, _stat = _load_pillow()
    if blur_radius < 0:
        raise GenerationError(
            _R.INVALID_REQUEST, f'blur_radius must be >= 0; got {blur_radius}'
        )

    source_rgb = _to_opaque_rgb(source_rgb, Image)
    src_w, src_h = source_rgb.size
    scaled_h = round(src_h * TARGET_WIDTH / src_w)
    if scaled_h > TARGET_HEIGHT:
        raise GenerationError(
            _R.SOURCE_NOT_SQUARE,
            f'Scaled height {scaled_h} > {TARGET_HEIGHT}',
            width=src_w,
            height=src_h,
        )
    scaled = (
        source_rgb
        if (src_w, src_h) == (TARGET_WIDTH, scaled_h)
        else source_rgb.resize(
            (TARGET_WIDTH, scaled_h), Image.Resampling.LANCZOS
        )
    )

    analysis = analyze_edge_strips(
        scaled,
        strip_height=strip_height,
        variance_threshold=variance_threshold,
        blur_radius=blur_radius,
    )
    top_pad = (TARGET_HEIGHT - scaled_h) // 2
    placed_box = (0, top_pad, TARGET_WIDTH, top_pad + scaled_h)

    if analysis.method == ExtensionMethod.FLAT_GRADIENT:
        canvas = _build_flat_gradient_background(
            analysis, scaled_height=scaled_h, top_pad=top_pad
        )
    else:
        cover = ImageOps.fit(
            scaled,
            (TARGET_WIDTH, TARGET_HEIGHT),
            method=Image.Resampling.LANCZOS,
            centering=(0.5, 0.5),
        )
        canvas = cover.filter(ImageFilter.GaussianBlur(radius=blur_radius))

    canvas.paste(scaled, (0, top_pad))
    if canvas.size != (TARGET_WIDTH, TARGET_HEIGHT):
        raise GenerationError(
            _R.OUTPUT_DIMENSIONS_INVALID,
            f'Canvas size {canvas.size} != {(TARGET_WIDTH, TARGET_HEIGHT)}',
            width=canvas.width,
            height=canvas.height,
        )
    if canvas.crop(placed_box).tobytes() != scaled.tobytes():
        raise AssertionError('Placed rectangle drifted from scaled source')
    return canvas, analysis, placed_box, scaled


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


def _encode_with_single_downshift(
    canvas: PILImage.Image,
    *,
    opts: _RenderOptions,
    source_path: Path,
    slot_index: int,
) -> tuple[bytes, int, bool, int]:
    if opts.max_bytes <= 0 or not (
        1 <= opts.fallback_quality < opts.initial_quality <= 100
    ):
        raise GenerationError(
            _R.INVALID_REQUEST,
            f'Invalid JPEG limits max_bytes={opts.max_bytes}, '
            f'qualities=({opts.fallback_quality}, {opts.initial_quality})',
        )

    encoded = _encode_jpeg_bytes(
        canvas, quality=opts.initial_quality, subsampling=0
    )
    if len(encoded) <= opts.max_bytes:
        return encoded, opts.initial_quality, False, 1

    # Single quality downshift; never loop on compression.
    downshifted = _encode_jpeg_bytes(
        canvas, quality=opts.fallback_quality, subsampling=2
    )
    if len(downshifted) <= opts.max_bytes:
        return downshifted, opts.fallback_quality, True, 2

    raise GenerationError(
        _R.OUTPUT_TOO_LARGE,
        f'JPEG ({len(downshifted)} bytes) > max {opts.max_bytes} after '
        f'single downshift to {opts.fallback_quality}',
        source_path=source_path,
        slot_index=slot_index,
        width=TARGET_WIDTH,
        height=TARGET_HEIGHT,
        size_bytes=len(downshifted),
    )


def _verify_encoded_jpeg(
    jpeg_bytes: bytes, *, source_path: Path, slot_index: int
) -> None:
    Image, _flt, _ops, _stat = _load_pillow()
    with Image.open(io.BytesIO(jpeg_bytes)) as decoded:
        decoded.load()
        fmt = (decoded.format or '').upper()
        w, h = decoded.size
    ratio = w / h if h else 0.0
    if (
        fmt != 'JPEG'
        or w != TARGET_WIDTH
        or h != TARGET_HEIGHT
        or ratio != TARGET_ASPECT_RATIO
    ):
        raise GenerationError(
            _R.OUTPUT_DIMENSIONS_INVALID,
            f'Decoded {fmt} {w}x{h} (ratio={ratio}) != JPEG '
            f'{TARGET_WIDTH}x{TARGET_HEIGHT}',
            source_path=source_path,
            slot_index=slot_index,
            width=w,
            height=h,
        )


def _write_bytes_atomic(target: Path, data: bytes) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f'.{target.stem}.', suffix='.tmp', dir=target.parent
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, 'wb') as handle:
            handle.write(data)
        try:
            os.link(tmp_path, target)
        except OSError:
            version = tempfile.mkdtemp(prefix='candidate-', dir=target.parent)
            target = Path(version) / target.name
            tmp_path.replace(target)
        return target
    finally:
        tmp_path.unlink(missing_ok=True)


def _prepare_slot_payload(
    source_path: Path,
    *,
    item_id: str,
    slot_index: int,
    target_dir: Path,
    opts: _RenderOptions,
) -> tuple[bytes, GeneratedImageResult]:
    filename = candidate_filename(item_id, slot_index)
    rgb, src_w, src_h = _load_and_validate_source(
        source_path,
        slot_index=slot_index,
        aspect_tolerance=opts.aspect_tolerance,
    )
    canvas, analysis, placed_box, _scaled = compose_3_4_canvas(
        rgb,
        strip_height=opts.strip_height,
        variance_threshold=opts.variance_threshold,
        blur_radius=opts.blur_radius,
    )
    jpeg_bytes, quality_used, downshifted, attempts = (
        _encode_with_single_downshift(
            canvas, opts=opts, source_path=source_path, slot_index=slot_index
        )
    )
    _verify_encoded_jpeg(
        jpeg_bytes, source_path=source_path, slot_index=slot_index
    )
    result = GeneratedImageResult(
        item_id=item_id.strip(),
        slot_index=slot_index,
        source_path=source_path,
        output_path=target_dir / filename,
        filename=filename,
        source_width=src_w,
        source_height=src_h,
        width=TARGET_WIDTH,
        height=TARGET_HEIGHT,
        aspect_ratio=TARGET_ASPECT_RATIO,
        size_bytes=len(jpeg_bytes),
        placed_box=placed_box,
        method=analysis.method,
        choice_reason=analysis.reason,
        edge_analysis=analysis,
        jpeg_quality=quality_used,
        quality_downshifted=downshifted,
        encode_attempts=attempts,
        model_used=None,
    )
    return jpeg_bytes, result


def _select_ordered_sources(
    sources: Sequence[Path], item_id: str, requested_count: int | None
) -> list[Path]:
    if requested_count is None:
        if not sources:
            raise GenerationError(
                _R.INSUFFICIENT_SOURCE_IMAGES,
                f'No source 1:1 images provided for {item_id}',
            )
        return list(sources[:MAX_MAIN_3_4_SLOTS])
    if requested_count < 1:
        raise GenerationError(
            _R.INVALID_REQUEST, f'requested_count < 1: {requested_count}'
        )
    if requested_count > MAX_MAIN_3_4_SLOTS:
        raise GenerationError(
            _R.REQUESTED_COUNT_EXCEEDS_MAX,
            f'requested_count {requested_count} > {MAX_MAIN_3_4_SLOTS}',
        )
    if len(sources) < requested_count:
        raise GenerationError(
            _R.INSUFFICIENT_SOURCE_IMAGES,
            f'Requested {requested_count} images for {item_id}, got '
            f'{len(sources)} source(s); refusing to duplicate',
        )
    return list(sources[:requested_count])


def generate_main_3_4_image(
    source_path: str | Path,
    item_id: str,
    slot_index: int = 1,
    *,
    store_slug: str | None = None,
    output_dir: str | Path | None = None,
    downloads_root: str | Path | None = None,
    max_bytes: int = MAX_OUTPUT_BYTES,
    initial_quality: int = DEFAULT_JPEG_QUALITY,
    fallback_quality: int = FALLBACK_JPEG_QUALITY,
    variance_threshold: float = DEFAULT_EDGE_VARIANCE_THRESHOLD,
    blur_radius: float = DEFAULT_BLUR_RADIUS,
    strip_height: int = DEFAULT_EDGE_STRIP_PX,
    aspect_tolerance: float = DEFAULT_ASPECT_TOLERANCE,
) -> GeneratedImageResult:
    """Generate one 1440x1920 JPEG candidate into the store download dir."""
    target_dir = _resolve_target_dir(
        store_slug=store_slug,
        output_dir=output_dir,
        downloads_root=downloads_root,
    )
    opts = _RenderOptions(
        max_bytes=max_bytes,
        initial_quality=initial_quality,
        fallback_quality=fallback_quality,
        variance_threshold=variance_threshold,
        blur_radius=blur_radius,
        strip_height=strip_height,
        aspect_tolerance=aspect_tolerance,
    )
    jpeg_bytes, result = _prepare_slot_payload(
        Path(source_path),
        item_id=item_id,
        slot_index=slot_index,
        target_dir=target_dir,
        opts=opts,
    )
    path = _write_bytes_atomic(result.output_path, jpeg_bytes)
    return result.model_copy(update={'output_path': path})


def generate_item_main_images(
    store_slug: str,
    item_id: str,
    source_images: Sequence[str | Path],
    *,
    requested_count: int | None = None,
    downloads_root: str | Path | None = None,
    output_dir: str | Path | None = None,
    max_bytes: int = MAX_OUTPUT_BYTES,
    initial_quality: int = DEFAULT_JPEG_QUALITY,
    fallback_quality: int = FALLBACK_JPEG_QUALITY,
    variance_threshold: float = DEFAULT_EDGE_VARIANCE_THRESHOLD,
    blur_radius: float = DEFAULT_BLUR_RADIUS,
    strip_height: int = DEFAULT_EDGE_STRIP_PX,
    aspect_tolerance: float = DEFAULT_ASPECT_TOLERANCE,
) -> ItemGenerationResult:
    """Generate ordered 3:4 candidates (i-to-i, max 5) for one item.

    Never duplicates a source image or synthesizes multiple variations from one
    source: when ``requested_count`` exceeds available ``source_images`` (or
    ``source_images`` is empty), raises :class:`GenerationError`.
    """
    clean_item = _validate_item_id(item_id)
    target_dir = _resolve_target_dir(
        store_slug=store_slug,
        output_dir=output_dir,
        downloads_root=downloads_root,
    )
    try:
        valid_slug = validate_store_slug(store_slug)
    except ValueError as exc:
        raise GenerationError(_R.INVALID_REQUEST, str(exc)) from exc

    sources = [Path(p) for p in source_images]
    selected = _select_ordered_sources(sources, clean_item, requested_count)
    opts = _RenderOptions(
        max_bytes=max_bytes,
        initial_quality=initial_quality,
        fallback_quality=fallback_quality,
        variance_threshold=variance_threshold,
        blur_radius=blur_radius,
        strip_height=strip_height,
        aspect_tolerance=aspect_tolerance,
    )
    prepared = [
        _prepare_slot_payload(
            src_path,
            item_id=clean_item,
            slot_index=slot_index,
            target_dir=target_dir,
            opts=opts,
        )
        for slot_index, src_path in enumerate(selected, start=1)
    ]

    outputs: list[GeneratedImageResult] = []
    for jpeg_bytes, result in prepared:
        path = _write_bytes_atomic(result.output_path, jpeg_bytes)
        outputs.append(result.model_copy(update={'output_path': path}))

    return ItemGenerationResult(
        store_slug=valid_slug,
        item_id=clean_item,
        output_dir=target_dir,
        requested_count=requested_count,
        source_count=len(sources),
        generated_count=len(outputs),
        outputs=tuple(outputs),
    )
