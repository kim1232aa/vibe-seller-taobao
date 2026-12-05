"""Pure-Pillow image validation, white purification, alpha cutout, and ranking."""

from __future__ import annotations

from collections import deque
from collections.abc import Sequence
import io
from typing import Any

from pydantic import BaseModel, ConfigDict

from app.main_3_4.ai_image_ops import (
    _load_pillow,
    _to_opaque_rgb,
    detect_text_heavy_image,
)
from app.main_3_4.text_overlay import apply_text_overlay
from app.material_center.spec import (
    MATERIAL_MAX_BYTES,
    TARGET_SQUARE_SIDE_PX,
    MaterialSpecError,
    MaterialType,
    material_aspect,
    minimum_dimensions,
    parse_material_type,
)
from app.taobao_publish.models import (
    DEFAULT_ASPECT_TOLERANCE,
    ImageAspect,
    image_aspect,
)

_SUPPORTED_FORMATS = frozenset({'PNG', 'JPEG', 'JPG'})


class MaterialDeterministicResult(BaseModel):
    """Layer-1 deterministic inspection result for one material candidate."""

    model_config = ConfigDict(frozen=True)

    ok: bool
    reasons: tuple[str, ...] = ()
    width: int | None = None
    height: int | None = None
    image_format: str | None = None
    size_bytes: int = 0
    has_alpha: bool = False


class RankedReferenceSlot(BaseModel):
    """Reference image suitability ranking for white/transparent/scene generation."""

    model_config = ConfigDict(frozen=True)

    slot_index: int
    is_text_heavy: bool
    heavy_block_ratio: float
    recommended: bool


def _is_near_white(r: int, g: int, b: int) -> bool:
    hi = max(r, g, b)
    lo = min(r, g, b)
    return lo >= 228 and (hi - lo) <= 24


def _border_seeds(w: int, h: int, rgb_bytes: bytes) -> list[int]:
    seeds: list[int] = []
    for x in range(w):
        for y in (0, h - 1):
            idx = (y * w + x) * 3
            if _is_near_white(
                rgb_bytes[idx], rgb_bytes[idx + 1], rgb_bytes[idx + 2]
            ):
                seeds.append(y * w + x)
    for y in range(1, h - 1):
        for x in (0, w - 1):
            idx = (y * w + x) * 3
            if _is_near_white(
                rgb_bytes[idx], rgb_bytes[idx + 1], rgb_bytes[idx + 2]
            ):
                seeds.append(y * w + x)
    return seeds


def _edge_connected_white_mask(rgb_bytes: bytes, w: int, h: int) -> bytearray:
    """Mark exterior pixels connected to image borders that look near-white."""
    total = w * h
    mask = bytearray(total)
    queue: deque[int] = deque()
    for pos in _border_seeds(w, h, rgb_bytes):
        if not mask[pos]:
            mask[pos] = 1
            queue.append(pos)

    while queue:
        pos = queue.popleft()
        x = pos % w
        y = pos // w
        for nx, ny in (
            (x - 1, y),
            (x + 1, y),
            (x, y - 1),
            (x, y + 1),
        ):
            if 0 <= nx < w and 0 <= ny < h:
                npos = ny * w + nx
                if mask[npos]:
                    continue
                idx = npos * 3
                if _is_near_white(
                    rgb_bytes[idx], rgb_bytes[idx + 1], rgb_bytes[idx + 2]
                ):
                    mask[npos] = 1
                    queue.append(npos)
    return mask


def _dimension_reasons(
    width: int,
    height: int,
    aspect: ImageAspect,
) -> list[str]:
    reasons: list[str] = []
    if image_aspect(width, height, DEFAULT_ASPECT_TOLERANCE) != aspect:
        reasons.append('aspect_mismatch')
    min_w, min_h = minimum_dimensions(aspect)
    if width < min_w or height < min_h:
        reasons.append('resolution_too_small')
    return reasons


def _fit_material_canvas(img: Any, target: tuple[int, int], Image: Any) -> Any:
    tw, th = target
    aspect = ImageAspect.SQUARE if tw == th else ImageAspect.PORTRAIT
    reasons = _dimension_reasons(img.width, img.height, aspect)
    mw, mh = minimum_dimensions(aspect)
    if reasons or tw < mw or th < mh:
        raise MaterialSpecError(
            f'素材尺寸 {img.width}×{img.height}，要求 {aspect}、最低 {mw}×{mh}；'
            '不能拉伸或插值放大。'
        )
    if img.size == target or img.width < tw or img.height < th:
        return img
    return img.resize(target, Image.Resampling.LANCZOS)


def _has_alpha(img: Any) -> bool:
    return 'A' in img.getbands() or 'transparency' in img.info


def _decode_rgb(raw_bytes: bytes) -> tuple[Any, Any]:
    Image, _draw, _flt, ImageOps, _stat = _load_pillow()
    if not raw_bytes:
        raise MaterialSpecError('Empty image bytes')
    try:
        with Image.open(io.BytesIO(raw_bytes)) as opened:
            opened.load()
            transposed = ImageOps.exif_transpose(opened)
            return _to_opaque_rgb(transposed, Image), Image
    except Exception as exc:
        raise MaterialSpecError(f'Undecodable image: {exc}') from exc


def purify_white_background(
    raw_bytes: bytes,
    *,
    target_size: int = TARGET_SQUARE_SIDE_PX,
    output_format: str = 'JPEG',
    max_bytes: int = MATERIAL_MAX_BYTES,
) -> tuple[bytes, int, int]:
    """Normalize exterior near-white backdrop to RGB(255,255,255)."""
    rgb, Image = _decode_rgb(raw_bytes)
    rgb = _fit_material_canvas(rgb, (target_size, target_size), Image)
    w, h = rgb.size
    src = rgb.tobytes()
    mask = _edge_connected_white_mask(src, w, h)
    out = bytearray(src)
    for pos, is_bg in enumerate(mask):
        if is_bg:
            idx = pos * 3
            out[idx] = 255
            out[idx + 1] = 255
            out[idx + 2] = 255
    cleaned = Image.frombytes('RGB', (w, h), bytes(out))
    fmt = output_format.upper()
    encoded = _encode_under_limit(
        cleaned, fmt='PNG' if fmt == 'PNG' else 'JPEG', max_bytes=max_bytes
    )
    return encoded, w, h


def _encode_under_limit(
    img: Any,
    *,
    fmt: str,
    max_bytes: int,
    initial_quality: int = 95,
) -> bytes:
    limit = min(max_bytes, MATERIAL_MAX_BYTES)
    label = '3MB' if limit == MATERIAL_MAX_BYTES else f'{limit} 字节'
    if fmt == 'PNG':
        buf = io.BytesIO()
        img.save(buf, format='PNG', optimize=True)
        data = buf.getvalue()
        if len(data) <= limit:
            return data
        alpha = '；不能丢弃 Alpha 透明通道' if _has_alpha(img) else ''
        raise MaterialSpecError(
            f'PNG 无损压缩后仍有 {len(data)} 字节，超过 {label}{alpha}。'
        )
    for quality in (initial_quality, 85, 75):
        buf = io.BytesIO()
        try:
            img.save(buf, format='JPEG', quality=quality, optimize=True)
        except OSError:
            # libjpeg's optimized buffer can be too small for dense images.
            buf = io.BytesIO()
            try:
                img.save(buf, format='JPEG', quality=quality)
            except OSError as exc:
                raise MaterialSpecError(f'JPEG 编码失败：{exc}') from exc
        data = buf.getvalue()
        if len(data) <= limit:
            return data
    raise MaterialSpecError(f'JPEG 降低质量后仍超过 {label}，未保存。')


def cutout_white_bg_to_transparent_png(
    raw_bytes: bytes,
    *,
    target_size: int = TARGET_SQUARE_SIDE_PX,
    max_bytes: int = MATERIAL_MAX_BYTES,
) -> tuple[bytes, int, int]:
    """Remove exterior white background via border floodfill into RGBA PNG."""
    Image, _draw, ImageFilter, ImageOps, _stat = _load_pillow()
    if not raw_bytes:
        raise MaterialSpecError('Empty image bytes')
    try:
        with Image.open(io.BytesIO(raw_bytes)) as opened:
            opened.load()
            transposed = ImageOps.exif_transpose(opened)
    except Exception as exc:
        raise MaterialSpecError(f'Undecodable image: {exc}') from exc

    target = (target_size, target_size)
    if _has_alpha(transposed):
        rgba = transposed.convert('RGBA')
        if rgba.getchannel('A').getextrema()[0] < 255:
            resized = _fit_material_canvas(rgba, target, Image)
            encoded = _encode_under_limit(
                resized, fmt='PNG', max_bytes=max_bytes
            )
            return encoded, resized.width, resized.height

    rgb = _fit_material_canvas(_to_opaque_rgb(transposed, Image), target, Image)
    w, h = rgb.size
    src = rgb.tobytes()
    mask = _edge_connected_white_mask(src, w, h)
    if sum(mask) == w * h:
        raise MaterialSpecError('Image appears completely blank white')

    alpha_raw = bytes(0 if bg else 255 for bg in mask)
    alpha_img = Image.frombytes('L', (w, h), alpha_raw)
    # Feather only the immediate exterior edge while keeping core subject 255.
    blurred = alpha_img.filter(ImageFilter.GaussianBlur(radius=0.8))
    b_bytes = blurred.tobytes()
    rgba_bytes = bytearray(w * h * 4)
    for pos in range(w * h):
        a = 0 if mask[pos] else (255 if b_bytes[pos] >= 245 else b_bytes[pos])
        s_idx = pos * 3
        d_idx = pos * 4
        r, g, b = src[s_idx], src[s_idx + 1], src[s_idx + 2]
        # Decontaminate white halo on semi-transparent boundary pixels.
        if 0 < a < 255:
            af = a / 255.0
            r = max(0, min(255, round((r - 255.0 * (1.0 - af)) / af)))
            g = max(0, min(255, round((g - 255.0 * (1.0 - af)) / af)))
            b = max(0, min(255, round((b - 255.0 * (1.0 - af)) / af)))
        rgba_bytes[d_idx] = r
        rgba_bytes[d_idx + 1] = g
        rgba_bytes[d_idx + 2] = b
        rgba_bytes[d_idx + 3] = a

    out_img = Image.frombytes('RGBA', (w, h), bytes(rgba_bytes))
    encoded = _encode_under_limit(out_img, fmt='PNG', max_bytes=max_bytes)
    return encoded, w, h


def normalize_scene_image(
    raw_bytes: bytes,
    target_w: int,
    target_h: int,
    *,
    max_bytes: int = MATERIAL_MAX_BYTES,
) -> tuple[bytes, int, int]:
    rgb, Image = _decode_rgb(raw_bytes)
    canvas = _fit_material_canvas(rgb, (target_w, target_h), Image)
    encoded = _encode_under_limit(
        canvas,
        fmt='JPEG',
        max_bytes=max_bytes,
        initial_quality=92,
    )
    return encoded, canvas.width, canvas.height


def render_scene_text_overlay(
    raw_bytes: bytes,
    plan: dict[str, Any],
    target_w: int,
    target_h: int,
    *,
    max_bytes: int = MATERIAL_MAX_BYTES,
) -> tuple[bytes, int, int]:
    rgb, Image = _decode_rgb(raw_bytes)
    rgb = _fit_material_canvas(rgb, (target_w, target_h), Image)
    buffer = io.BytesIO()
    rgb.save(buffer, format='PNG')
    try:
        composed = apply_text_overlay(buffer.getvalue(), plan)
    except (RuntimeError, OSError) as exc:
        raise MaterialSpecError(f'中文文字叠加失败：{exc}') from exc
    final_rgb, _ = _decode_rgb(composed)
    encoded = _encode_under_limit(final_rgb, fmt='JPEG', max_bytes=max_bytes)
    return encoded, final_rgb.width, final_rgb.height


def _border_whiteness_ratio(img: Any) -> float:
    w, h = img.size
    rgb = img.tobytes()
    hits = 0
    total = 0
    step = max(1, min(w, h) // 40)
    for x in range(0, w, step):
        for y in (0, 2, h - 3, h - 1):
            if 0 <= y < h:
                idx = (y * w + x) * 3
                total += 1
                if _is_near_white(rgb[idx], rgb[idx + 1], rgb[idx + 2]):
                    hits += 1
    for y in range(0, h, step):
        for x in (0, 2, w - 3, w - 1):
            if 0 <= x < w:
                idx = (y * w + x) * 3
                total += 1
                if _is_near_white(rgb[idx], rgb[idx + 1], rgb[idx + 2]):
                    hits += 1
    return hits / max(1, total)


def validate_material_image_bytes(
    raw_bytes: bytes,
    material_type: MaterialType | str,
    *,
    target_aspect: str = '1:1',
    max_bytes: int = MATERIAL_MAX_BYTES,
) -> MaterialDeterministicResult:
    """Validate candidate image bytes against Qianniu Material Center rules."""
    mt = parse_material_type(material_type)
    size_bytes = len(raw_bytes)
    if size_bytes == 0:
        return MaterialDeterministicResult(
            ok=False, reasons=('empty_file',), size_bytes=0
        )

    Image, _draw, _flt, ImageOps, _stat = _load_pillow()
    reasons: list[str] = []
    if size_bytes > min(max_bytes, MATERIAL_MAX_BYTES):
        reasons.append('file_too_large')

    try:
        with Image.open(io.BytesIO(raw_bytes)) as opened:
            opened.load()
            fmt = (opened.format or '').upper()
            transposed = ImageOps.exif_transpose(opened)
            w, h = transposed.size
            has_alpha_band = _has_alpha(transposed)
            rgba_check = transposed.convert('RGBA') if has_alpha_band else None
            rgb_check = _to_opaque_rgb(transposed, Image)
    except Exception:
        return MaterialDeterministicResult(
            ok=False, reasons=('corrupt_image',), size_bytes=size_bytes
        )

    if fmt not in _SUPPORTED_FORMATS:
        reasons.append('unsupported_format')

    expected = ImageAspect(material_aspect(mt, target_aspect))
    reasons.extend(_dimension_reasons(w, h, expected))

    has_true_alpha = False
    if mt is MaterialType.TRANSPARENT:
        if fmt != 'PNG' or rgba_check is None:
            reasons.append('missing_alpha_channel')
        else:
            alpha = rgba_check.getchannel('A')
            min_a, max_a = alpha.getextrema()
            corners = [
                alpha.getpixel((0, 0)),
                alpha.getpixel((w - 1, 0)),
                alpha.getpixel((0, h - 1)),
                alpha.getpixel((w - 1, h - 1)),
            ]
            if max_a == 0:
                reasons.append('blank_image')
            elif min_a >= 250 or sum(1 for a in corners if a <= 15) < 2:
                reasons.append('missing_alpha_channel')
            else:
                has_true_alpha = True
    elif mt is MaterialType.WHITE_BG:
        if _border_whiteness_ratio(rgb_check) < 0.70:
            reasons.append('background_not_white')

    return MaterialDeterministicResult(
        ok=len(reasons) == 0,
        reasons=tuple(reasons),
        width=w,
        height=h,
        image_format=fmt,
        size_bytes=size_bytes,
        has_alpha=has_true_alpha,
    )


def render_checkerboard_preview_png(
    raw_bytes: bytes, *, tile_px: int = 16
) -> bytes:
    """Composite a transparent RGBA PNG onto a neutral checkerboard for AI vision."""
    Image, ImageDraw, _flt, ImageOps, _stat = _load_pillow()
    with Image.open(io.BytesIO(raw_bytes)) as opened:
        opened.load()
        rgba = ImageOps.exif_transpose(opened).convert('RGBA')
    w, h = rgba.size
    bg = Image.new('RGBA', (w, h), (225, 228, 232, 255))
    draw = ImageDraw.Draw(bg)
    for y in range(0, h, tile_px):
        for x in range(0, w, tile_px):
            if ((x // tile_px) + (y // tile_px)) % 2 == 1:
                draw.rectangle(
                    (x, y, x + tile_px - 1, y + tile_px - 1),
                    fill=(190, 195, 204, 255),
                )
    merged = Image.alpha_composite(bg, rgba).convert('RGB')
    buf = io.BytesIO()
    merged.save(buf, format='JPEG', quality=90)
    return buf.getvalue()


def rank_reference_slots(
    slot_images: Sequence[tuple[int, bytes]],
) -> list[RankedReferenceSlot]:
    """Rank 1:1 slots, favoring clean product shots over dense text sheets."""
    scored: list[RankedReferenceSlot] = []
    for slot_index, raw_bytes in slot_images:
        rgb, _ = _decode_rgb(raw_bytes)
        analysis = detect_text_heavy_image(rgb)
        scored.append(
            RankedReferenceSlot(
                slot_index=slot_index,
                is_text_heavy=analysis.is_text_heavy,
                heavy_block_ratio=analysis.heavy_block_ratio,
                recommended=not analysis.is_text_heavy,
            )
        )
    scored.sort(
        key=lambda r: (r.is_text_heavy, r.heavy_block_ratio, r.slot_index)
    )
    return scored
