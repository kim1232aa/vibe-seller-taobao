from __future__ import annotations

import io
import math

PANO_OUTPUT_TARGETS = {
    '8k_pano': (8192, 4096),
    '12k_pano': (12288, 6144),
}
PANO_OUTPUT_ALIASES = {
    '8k': '8k_pano',
    '8kpano': '8k_pano',
    '8k_pano': '8k_pano',
    '8192x4096': '8k_pano',
    '12k': '12k_pano',
    '12kpano': '12k_pano',
    '12k_pano': '12k_pano',
    '12288x6144': '12k_pano',
}


def normalize_pano_output_size(value: object) -> str:
    normalized = str(value or '').strip().lower().replace(' ', '')
    return PANO_OUTPUT_ALIASES.get(normalized.replace('-', '_'), '')


def is_pano_output_size(value: object) -> bool:
    return bool(normalize_pano_output_size(value))


def pano_target_dimensions(value: object) -> tuple[int, int] | None:
    return PANO_OUTPUT_TARGETS.get(normalize_pano_output_size(value))


def _crop_to_equirectangular(image):
    from PIL import ImageOps  # noqa: PLC0415 — optional Pillow

    source = ImageOps.exif_transpose(image).convert('RGB')
    width, height = source.size
    if width <= 0 or height <= 0:
        return source
    ratio = width / height
    if 1.98 <= ratio <= 2.02:
        return source
    if ratio > 2:
        target_width = int(height * 2)
        left = max(0, (width - target_width) // 2)
        return source.crop((left, 0, left + target_width, height))
    target_height = max(1, int(width / 2))
    top = max(0, (height - target_height) // 2)
    return source.crop((0, top, width, top + target_height))


def _crop_with_horizontal_wrap(image, left: int, top: int, right: int, bottom: int):
    from PIL import Image  # noqa: PLC0415 — optional Pillow

    width, height = image.size
    top = max(0, min(height, top))
    bottom = max(top + 1, min(height, bottom))
    output_width = max(1, right - left)
    output_height = max(1, bottom - top)
    output = Image.new('RGB', (output_width, output_height))
    cursor = 0
    while cursor < output_width:
        source_x = (left + cursor) % width
        segment_width = min(width - source_x, output_width - cursor)
        segment = image.crop((source_x, top, source_x + segment_width, bottom))
        output.paste(segment, (cursor, 0))
        cursor += segment_width
    return output


def _enhance_tile(tile):
    from PIL import (  # noqa: PLC0415 — optional Pillow
        ImageEnhance,
        ImageFilter,
    )

    enhanced = ImageEnhance.Contrast(tile).enhance(1.04)
    enhanced = ImageEnhance.Sharpness(enhanced).enhance(1.18)
    return enhanced.filter(
        ImageFilter.UnsharpMask(radius=1.15, percent=70, threshold=3)
    )


def upscale_panorama_bytes(image_data: bytes, output_size: object) -> bytes:
    from PIL import Image  # noqa: PLC0415 — optional Pillow

    target = pano_target_dimensions(output_size)
    if not target:
        return image_data
    with Image.open(io.BytesIO(image_data)) as opened:
        source = _crop_to_equirectangular(opened)
    source_width, source_height = source.size
    target_width, target_height = target
    result = Image.new('RGB', target)
    tile_size = 1024
    overlap = 96
    for target_y in range(0, target_height, tile_size):
        for target_x in range(0, target_width, tile_size):
            paste_left = target_x
            paste_top = target_y
            paste_right = min(target_x + tile_size, target_width)
            paste_bottom = min(target_y + tile_size, target_height)
            work_left = target_x - overlap
            work_top = max(0, target_y - overlap)
            work_right = min(target_width, paste_right + overlap)
            work_bottom = min(target_height, paste_bottom + overlap)
            source_left = math.floor(work_left * source_width / target_width)
            source_top = math.floor(work_top * source_height / target_height)
            source_right = max(
                source_left + 1,
                math.floor(work_right * source_width / target_width),
            )
            source_bottom = max(
                source_top + 1,
                math.floor(work_bottom * source_height / target_height),
            )
            tile = _crop_with_horizontal_wrap(
                source,
                source_left,
                source_top,
                source_right,
                source_bottom,
            )
            resized = tile.resize(
                (work_right - work_left, work_bottom - work_top),
                Image.Resampling.LANCZOS,
            )
            enhanced = _enhance_tile(resized)
            inner = enhanced.crop((
                paste_left - work_left,
                paste_top - work_top,
                paste_right - work_left,
                paste_bottom - work_top,
            ))
            result.paste(inner, (paste_left, paste_top))
    buffer = io.BytesIO()
    result.save(buffer, format='PNG', optimize=True)
    return buffer.getvalue()
