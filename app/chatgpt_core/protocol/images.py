from __future__ import annotations

import base64
from collections.abc import Iterable
import io
import re
import time
from typing import Any

from ..errors import CredentialRequiredError
from ..services.image_store import ImageStore
from ..services.panorama_hd_service import (
    is_pano_output_size,
    upscale_panorama_bytes,
)

OUTPUT_SIZE_TARGETS = {
    '1k': {
        '1:1': (1024, 1024),
        '16:9': (1280, 720),
        '9:16': (720, 1280),
        '4:3': (1024, 768),
        '3:4': (768, 1024),
    },
    '2k': {
        '1:1': (2048, 2048),
        '16:9': (2560, 1440),
        '9:16': (1440, 2560),
        '4:3': (2048, 1536),
        '3:4': (1536, 2048),
    },
    '4k': {
        '1:1': (4800, 4800),
        '16:9': (4800, 2700),
        '9:16': (2700, 4800),
        '4:3': (4800, 3600),
        '3:4': (3600, 4800),
    },
}
EXPLICIT_IMAGE_SIZE_MAX_EDGE = 3840
EXPLICIT_IMAGE_SIZE_MAX_PIXELS = 8_294_400
EXPLICIT_IMAGE_SIZE_MAX_RATIO = 3

IMAGE_EDIT_PRESERVATION_HINT = (
    '参考图编辑要求：保持参考图原始构图、透视、主体比例和画面宽高比，'
    '除非用户明确要求改变。需要清晰化、高清化、放大或修复时，'
    '只增强清晰度、细节和可读性，不要拉伸、压扁、裁切主体或重排版式。'
    '参考图中如有中文、英文、数字、Logo、图表标注、海报文案或界面文字，'
    '必须逐字照抄并保持清晰可读；不要臆造、替换、遗漏字符或生成乱码。'
)
IMAGE_NO_UNREQUESTED_TEXT_HINT = (
    '默认不要在画面中主动添加任何文字、标题、字幕、标语、标牌、Logo、'
    '水印、装饰字或类似排版元素；如果用户只是描述主体、场景、风格或物体，'
    '不要把系统规则里的文字术语画进图片。'
)


def encode_images(images: Iterable[tuple[bytes, str, str]]) -> list[str]:
    return [
        base64.b64encode(data).decode('ascii')
        for data, _, _ in images
        if data
    ]


def _even_dimension(value: float) -> int:
    dimension = max(1, round(value))
    return dimension + dimension % 2


def _parse_ratio(value: str | None) -> tuple[float, float] | None:
    text = str(value or '').strip().lower()
    match = re.fullmatch(
        r'(\d+(?:\.\d+)?)\s*[:x]\s*(\d+(?:\.\d+)?)',
        text,
    )
    if not match:
        return None
    width, height = float(match.group(1)), float(match.group(2))
    if width <= 0 or height <= 0:
        return None
    return width, height


def _parse_explicit_dimensions(value: str | None) -> tuple[int, int] | None:
    text = str(value or '').strip().lower().replace(' ', '')
    match = re.fullmatch(r'(\d+)x(\d+)', text)
    if not match:
        return None
    width, height = int(match.group(1)), int(match.group(2))
    if width <= 0 or height <= 0:
        return None
    if max(width, height) > EXPLICIT_IMAGE_SIZE_MAX_EDGE:
        return None
    if width * height > EXPLICIT_IMAGE_SIZE_MAX_PIXELS:
        return None
    if max(width, height) / min(width, height) > EXPLICIT_IMAGE_SIZE_MAX_RATIO:
        return None
    return width, height


def _dimensions_for_ratio(
    long_edge: int,
    ratio: tuple[float, float],
) -> tuple[int, int]:
    width_ratio, height_ratio = ratio
    if width_ratio >= height_ratio:
        width = long_edge
        height = _even_dimension(long_edge * height_ratio / width_ratio)
    else:
        width = _even_dimension(long_edge * width_ratio / height_ratio)
        height = long_edge
    return width, height


def _target_dimensions(
    image: Any,
    output_size: str | None,
    aspect_ratio: str | None,
) -> tuple[int, int] | None:
    preset = OUTPUT_SIZE_TARGETS.get(str(output_size or '').lower())
    if not preset:
        return _parse_explicit_dimensions(aspect_ratio)
    ratio = str(aspect_ratio or '').strip()
    if ratio in preset:
        return preset[ratio]
    long_edge = max(preset['1:1'])
    parsed_ratio = _parse_ratio(ratio)
    if parsed_ratio:
        return _dimensions_for_ratio(long_edge, parsed_ratio)
    width, height = image.size
    if width <= 0 or height <= 0:
        return preset['1:1']
    if width >= height:
        target_width = long_edge
        target_height = max(1, round(long_edge * height / width))
    else:
        target_height = long_edge
        target_width = max(1, round(long_edge * width / height))
    return (
        target_width + target_width % 2,
        target_height + target_height % 2,
    )


def prepare_image_bytes(
    image_data: bytes,
    output_size: str | None = None,
    aspect_ratio: str | None = None,
) -> bytes:
    target = str(output_size or '').strip().lower()
    if is_pano_output_size(target):
        return upscale_panorama_bytes(image_data, target)
    if (
        target not in OUTPUT_SIZE_TARGETS
        and not _parse_explicit_dimensions(aspect_ratio)
    ):
        return image_data
    try:
        from PIL import (  # noqa: PLC0415 — Pillow is an optional extra
            Image,
            ImageOps,
        )

        with Image.open(io.BytesIO(image_data)) as original:
            image = ImageOps.exif_transpose(original)
            dimensions = _target_dimensions(image, target, aspect_ratio)
            if not dimensions:
                return image_data
            if image.mode not in {'RGB', 'RGBA'}:
                image = image.convert(
                    'RGBA' if 'A' in image.getbands() else 'RGB'
                )
            resized = image.resize(dimensions, Image.Resampling.LANCZOS)
            buffer = io.BytesIO()
            resized.save(buffer, format='PNG', optimize=True)
            return buffer.getvalue()
    except Exception:
        return image_data


def normalize_image_quality(value: object) -> str:
    normalized = str(value or '').strip().lower()
    return normalized if normalized in {'low', 'medium', 'high'} else 'medium'


def build_image_prompt(
    prompt: str,
    size: str | None,
    has_reference_images: bool = False,
    quality: object = 'medium',
    model: object = 'gpt-image-2',
) -> str:
    del quality
    model_name = str(model or 'gpt-image-2').strip() or 'gpt-image-2'
    text = f'调用{model_name}模型生成 {prompt.strip()}'.strip()
    text = f'{text}\n\n{IMAGE_NO_UNREQUESTED_TEXT_HINT}'
    if has_reference_images:
        text = f'{text}\n\n{IMAGE_EDIT_PRESERVATION_HINT}'
    if not size:
        return text
    if size == '2:1':
        return (
            f'{text}\n\n'
            '必须输出为标准 2:1 的 360 度球形全景贴图，'
            '格式是 equirectangular panorama / lat-long environment map。'
            '这不是普通相机照片，也不是超宽幅单视角照片。'
            '画面需要表现完整环绕空间：前方、左侧、右侧、背后、天空和地面'
            '都要有内容。'
            '左右边缘必须能无缝衔接；地平线保持在画面中线附近；'
            '顶部和底部允许出现球面全景常见的极点拉伸。'
            '避免单一消失点、避免普通广角透视、避免只画一个正面场景。'
            'flat preview may look horizontally stretched or polar-distorted, '
            'but it must look correct in a 360 panorama viewer.'
        )
    hints = {
        '1:1': '输出为 1:1 正方形构图，主体居中，适合正方形画幅。',
        '16:9': '输出为 16:9 横屏构图，适合宽画幅展示。',
        '9:16': '输出为 9:16 竖屏构图，适合竖版画幅展示。',
        '4:3': '输出为 4:3 比例，兼顾宽度与高度，适合展示画面细节。',
        '3:4': '输出为 3:4 比例，纵向构图，适合人物肖像或竖向场景。',
    }
    hint = hints.get(size, f'输出图片，宽高比为 {size}。')
    return f'{text}\n\n{hint}'


def save_image_bytes(
    image_data: bytes,
    base_url: str | None = None,
    *,
    image_store: ImageStore | None = None,
) -> str:
    if image_store is None:
        raise CredentialRequiredError(
            'an initialized ImageStore is required to persist images'
        )
    return image_store.save(image_data, base_url)


def format_image_result(
    items: list[dict[str, Any]],
    prompt: str,
    response_format: str,
    base_url: str | None = None,
    created: int | None = None,
    message: str = '',
    output_size: str | None = None,
    size: str | None = None,
    persist_result: bool = True,
    image_store: ImageStore | None = None,
) -> dict[str, Any]:
    data = []
    for item in items:
        encoded = str(item.get('b64_json') or '').strip()
        if not encoded:
            continue
        revised_prompt = str(
            item.get('revised_prompt') or prompt
        ).strip() or prompt
        image_bytes = prepare_image_bytes(
            base64.b64decode(encoded),
            output_size,
            size,
        )
        image_url = (
            save_image_bytes(
                image_bytes,
                base_url,
                image_store=image_store,
            )
            if persist_result
            else ''
        )
        if response_format == 'b64_json':
            data.append({
                'b64_json': base64.b64encode(image_bytes).decode('ascii'),
                'url': image_url,
                'revised_prompt': revised_prompt,
            })
        else:
            data.append({
                'url': image_url,
                'revised_prompt': revised_prompt,
            })
    result: dict[str, Any] = {
        'created': created or int(time.time()),
        'data': data,
    }
    if message and not data:
        result['message'] = message
    return result
