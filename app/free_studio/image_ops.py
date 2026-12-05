"""Pure-Pillow local source-image editing operations for Free Studio.

All functions operate on raw bytes synchronously (invoked via
``asyncio.to_thread`` from async routes/services) and never touch external
paid APIs or alter files in ``app/material_center`` or ``app/image_library``.
"""

from __future__ import annotations

from collections import deque
import io
from typing import Any

from PIL import (
    Image,
    ImageEnhance,
    ImageFilter,
    ImageOps,
    UnidentifiedImageError,
)

from app.free_studio import FreeStudioError
from app.main_3_4.triptych import split_triptych_image

_MAX_CANVAS_SIDE = 4096
_MIN_CROP_PX = 8


def _open_rgba(raw_bytes: bytes) -> Image.Image:
    if not raw_bytes:
        raise FreeStudioError('empty_image', '图片内容为空', status_code=400)
    try:
        with Image.open(io.BytesIO(raw_bytes)) as opened:
            opened.load()
            return ImageOps.exif_transpose(opened).convert('RGBA')
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise FreeStudioError(
            'invalid_image', f'无法解析图片内容: {exc}', status_code=400
        ) from exc


def _to_png_bytes(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    out = img
    if out.mode == 'RGBA':
        alpha = out.getchannel('A')
        if alpha.getextrema() == (255, 255):
            out = out.convert('RGB')
    elif out.mode not in ('RGB', 'L'):
        out = out.convert('RGB')
    out.save(buf, format='PNG', optimize=True)
    return buf.getvalue()


def crop_image_bytes(
    raw_bytes: bytes,
    *,
    x: float,
    y: float,
    width: float,
    height: float,
    normalized: bool = True,
) -> bytes:
    """Crop an image using normalized ``[0..1]`` or pixel coordinates."""
    img = _open_rgba(raw_bytes)
    iw, ih = img.size
    if normalized:
        left = round(x * iw)
        top = round(y * ih)
        right = round((x + width) * iw)
        bottom = round((y + height) * ih)
    else:
        left = round(x)
        top = round(y)
        right = round(x + width)
        bottom = round(y + height)

    left = max(0, min(iw - _MIN_CROP_PX, left))
    top = max(0, min(ih - _MIN_CROP_PX, top))
    right = max(left + _MIN_CROP_PX, min(iw, right))
    bottom = max(top + _MIN_CROP_PX, min(ih, bottom))
    if right - left < _MIN_CROP_PX or bottom - top < _MIN_CROP_PX:
        raise FreeStudioError(
            'invalid_crop', '裁剪区域过小（宽高至少 8px）', status_code=400
        )
    return _to_png_bytes(img.crop((left, top, right, bottom)))


def rotate_image_bytes(
    raw_bytes: bytes,
    *,
    angle: float = 0.0,
    flip_x: bool = False,
    flip_y: bool = False,
    fill_white: bool = False,
) -> bytes:
    """Rotate (lossless 90-degree multiples or arbitrary) and/or flip."""
    img = _open_rgba(raw_bytes)
    if flip_x:
        img = ImageOps.mirror(img)
    if flip_y:
        img = ImageOps.flip(img)

    norm_angle = float(angle) % 360.0
    if abs(norm_angle) > 1e-3:
        if abs(norm_angle - 90.0) < 1e-3:
            img = img.transpose(Image.Transpose.ROTATE_270)
        elif abs(norm_angle - 180.0) < 1e-3:
            img = img.transpose(Image.Transpose.ROTATE_180)
        elif abs(norm_angle - 270.0) < 1e-3:
            img = img.transpose(Image.Transpose.ROTATE_90)
        else:
            fill = (255, 255, 255, 255) if fill_white else (0, 0, 0, 0)
            img = img.rotate(
                -norm_angle,
                resample=Image.Resampling.BICUBIC,
                expand=True,
                fillcolor=fill,
            )
    return _to_png_bytes(img)


def resize_image_bytes(
    raw_bytes: bytes,
    *,
    width: int,
    height: int,
) -> bytes:
    """Standard Lanczos resampling (explicitly NOT AI super-resolution)."""
    if (
        width < 16
        or height < 16
        or width > _MAX_CANVAS_SIDE
        or height > _MAX_CANVAS_SIDE
    ):
        raise FreeStudioError(
            'invalid_resize',
            f'目标宽高需在 16..{_MAX_CANVAS_SIDE} 之间',
            status_code=400,
        )
    img = _open_rgba(raw_bytes)
    resized = img.resize((width, height), Image.Resampling.LANCZOS)
    return _to_png_bytes(resized)


def split_image_bytes(
    raw_bytes: bytes,
    *,
    mode: str = 'grid',
    cols: int = 2,
    rows: int = 2,
) -> list[bytes]:
    """Split an image into grid tiles or triptych 1x3 panels."""
    img = _open_rgba(raw_bytes)
    if mode == 'triptych':
        panels = split_triptych_image(img)
        return [_to_png_bytes(panel) for panel in panels]

    if (
        cols < 1
        or cols > 4
        or rows < 1
        or rows > 4
        or (cols == 1 and rows == 1)
    ):
        raise FreeStudioError(
            'invalid_split',
            '网格切分的行列数需在 1..4 之间，且总块数大于 1',
            status_code=400,
        )
    iw, ih = img.size
    if iw < cols * 16 or ih < rows * 16:
        raise FreeStudioError(
            'invalid_split', '原图分辨率过小，无法按该网格切分', status_code=400
        )
    tiles: list[bytes] = []
    for r in range(rows):
        y0 = round(r * ih / rows)
        y1 = round((r + 1) * ih / rows)
        for c in range(cols):
            x0 = round(c * iw / cols)
            x1 = round((c + 1) * iw / cols)
            tiles.append(_to_png_bytes(img.crop((x0, y0, x1, y1))))
    return tiles


def _is_near_white(r: int, g: int, b: int, *, tolerance: int) -> bool:
    floor = max(160, 255 - tolerance)
    hi = max(r, g, b)
    lo = min(r, g, b)
    return lo >= floor and (hi - lo) <= max(18, tolerance)


def _edge_white_mask(
    rgb_bytes: bytes, w: int, h: int, *, tolerance: int
) -> bytearray:
    mask = bytearray(w * h)
    q: deque[int] = deque()
    for x in range(w):
        for y in (0, h - 1):
            idx = (y * w + x) * 3
            if _is_near_white(
                rgb_bytes[idx],
                rgb_bytes[idx + 1],
                rgb_bytes[idx + 2],
                tolerance=tolerance,
            ):
                pos = y * w + x
                if not mask[pos]:
                    mask[pos] = 1
                    q.append(pos)
    for y in range(1, h - 1):
        for x in (0, w - 1):
            idx = (y * w + x) * 3
            if _is_near_white(
                rgb_bytes[idx],
                rgb_bytes[idx + 1],
                rgb_bytes[idx + 2],
                tolerance=tolerance,
            ):
                pos = y * w + x
                if not mask[pos]:
                    mask[pos] = 1
                    q.append(pos)

    while q:
        pos = q.popleft()
        x = pos % w
        y = pos // w
        for nx, ny in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
            if 0 <= nx < w and 0 <= ny < h:
                npos = ny * w + nx
                if mask[npos]:
                    continue
                idx = npos * 3
                if _is_near_white(
                    rgb_bytes[idx],
                    rgb_bytes[idx + 1],
                    rgb_bytes[idx + 2],
                    tolerance=tolerance,
                ):
                    mask[npos] = 1
                    q.append(npos)
    return mask


def purify_or_cutout_white_bytes(
    raw_bytes: bytes,
    *,
    action: str = 'cutout',
    tolerance: int = 27,
) -> bytes:
    """Floodfill near-white border background to pure white or transparent PNG."""
    tol = max(5, min(70, int(tolerance)))
    rgba = _open_rgba(raw_bytes)
    w, h = rgba.size
    backdrop = Image.new('RGBA', (w, h), (255, 255, 255, 255))
    rgb = Image.alpha_composite(backdrop, rgba).convert('RGB')
    src = rgb.tobytes()
    mask = _edge_white_mask(src, w, h, tolerance=tol)
    if action == 'purify':
        out = bytearray(src)
        for pos, bg in enumerate(mask):
            if bg:
                idx = pos * 3
                out[idx] = 255
                out[idx + 1] = 255
                out[idx + 2] = 255
        cleaned = Image.frombytes('RGB', (w, h), bytes(out))
        return _to_png_bytes(cleaned)

    if sum(mask) == w * h:
        raise FreeStudioError(
            'blank_white_image',
            '图像整体接近纯白，未检测到可保留主体',
            status_code=400,
        )
    alpha_raw = bytes(0 if bg else 255 for bg in mask)
    alpha_img = Image.frombytes('L', (w, h), alpha_raw)
    blurred = alpha_img.filter(ImageFilter.GaussianBlur(radius=0.8))
    b_bytes = blurred.tobytes()
    out_rgba = bytearray(w * h * 4)
    for pos in range(w * h):
        a = 0 if mask[pos] else (255 if b_bytes[pos] >= 245 else b_bytes[pos])
        s_idx = pos * 3
        d_idx = pos * 4
        r, g, b = src[s_idx], src[s_idx + 1], src[s_idx + 2]
        if 0 < a < 255:
            af = a / 255.0
            r = max(0, min(255, round((r - 255.0 * (1.0 - af)) / af)))
            g = max(0, min(255, round((g - 255.0 * (1.0 - af)) / af)))
            b = max(0, min(255, round((b - 255.0 * (1.0 - af)) / af)))
        out_rgba[d_idx] = r
        out_rgba[d_idx + 1] = g
        out_rgba[d_idx + 2] = b
        out_rgba[d_idx + 3] = a
    out_img = Image.frombytes('RGBA', (w, h), bytes(out_rgba))
    buf = io.BytesIO()
    out_img.save(buf, format='PNG', optimize=True)
    return buf.getvalue()


def adjust_image_bytes(
    raw_bytes: bytes,
    *,
    brightness: float = 1.0,
    contrast: float = 1.0,
    saturation: float = 1.0,
    sharpness: float = 1.0,
) -> bytes:
    """Adjust brightness/contrast/saturation/sharpness preserving alpha."""
    rgba = _open_rgba(raw_bytes)
    alpha = rgba.getchannel('A')
    rgb = rgba.convert('RGB')
    if abs(brightness - 1.0) > 1e-3:
        rgb = ImageEnhance.Brightness(rgb).enhance(
            max(0.2, min(2.0, float(brightness)))
        )
    if abs(contrast - 1.0) > 1e-3:
        rgb = ImageEnhance.Contrast(rgb).enhance(
            max(0.2, min(2.0, float(contrast)))
        )
    if abs(saturation - 1.0) > 1e-3:
        rgb = ImageEnhance.Color(rgb).enhance(
            max(0.0, min(2.0, float(saturation)))
        )
    if abs(sharpness - 1.0) > 1e-3:
        rgb = ImageEnhance.Sharpness(rgb).enhance(
            max(0.0, min(2.0, float(sharpness)))
        )
    merged = rgb.convert('RGBA')
    merged.putalpha(alpha)
    return _to_png_bytes(merged)


def composite_layers_bytes(
    base_bytes: bytes,
    overlay_bytes: bytes,
    *,
    x: float = 0.0,
    y: float = 0.0,
    scale: float = 1.0,
    opacity: float = 1.0,
) -> bytes:
    """Alpha-composite an overlay/paint layer onto a base image."""
    base = _open_rgba(base_bytes)
    overlay = _open_rgba(overlay_bytes)
    bw, bh = base.size
    clamped_scale = max(0.05, min(3.0, float(scale)))
    if abs(clamped_scale - 1.0) > 1e-3:
        nw = max(1, round(overlay.width * clamped_scale))
        nh = max(1, round(overlay.height * clamped_scale))
        overlay = overlay.resize((nw, nh), Image.Resampling.LANCZOS)

    clamped_opacity = max(0.0, min(1.0, float(opacity)))
    if clamped_opacity < 0.999:
        alpha = overlay.getchannel('A').point(
            lambda px: round(px * clamped_opacity)
        )
        overlay.putalpha(alpha)

    px = round(float(x) * bw) if -1.0 <= x <= 1.0 else round(float(x))
    py = round(float(y) * bh) if -1.0 <= y <= 1.0 else round(float(y))
    canvas = base.copy()
    canvas.alpha_composite(overlay, dest=(px, py))
    return _to_png_bytes(canvas)


def resolve_image_source_summary(meta: dict[str, Any]) -> str:
    return f'{meta.get("width", 0)}x{meta.get("height", 0)}'
