"""Reusable reference-image usage labels & similarity prompt builder.

Pure-function module ported from ``image/page.tsx`` (getReferenceUsageLabel &
buildReferenceInstruction) for Free Studio, Main Image Workbench, and Buyer
Show. Supports 6 usage categories (general/person/style/pose/composition/product)
paired with 0-100 similarity sliders.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import math
from typing import Any

VALID_REFERENCE_USAGES: tuple[str, ...] = (
    'general',
    'person',
    'style',
    'pose',
    'composition',
    'product',
)

REFERENCE_USAGE_LABELS: dict[str, str] = {
    'general': '通用参考',
    'person': '人物参考',
    'style': '风格参考',
    'pose': '姿势参考',
    'composition': '构图参考',
    'product': '产品参考',
}

REFERENCE_USAGE_SHORT_LABELS: dict[str, str] = {
    'general': '通用',
    'person': '人物',
    'style': '风格',
    'pose': '姿势',
    'composition': '构图',
    'product': '产品',
}

DEFAULT_REFERENCE_STRENGTHS: dict[str, int] = {
    'person': 82,
    'style': 62,
    'pose': 62,
    'composition': 58,
    'product': 88,
    'general': 80,
}


def normalize_reference_usage(value: object) -> str:
    """Coerce an arbitrary usage token into one of the 6 supported usages."""
    if isinstance(value, str):
        cleaned = value.strip().lower()
        if cleaned in REFERENCE_USAGE_LABELS:
            return cleaned
    return 'general'


def get_reference_usage_label(usage: str | None, *, short: bool = False) -> str:
    """Return the Chinese display label for a reference usage category."""
    norm = normalize_reference_usage(usage)
    table = REFERENCE_USAGE_SHORT_LABELS if short else REFERENCE_USAGE_LABELS
    return table[norm]


def _clamp_strength(value: object, fallback: int) -> int:
    if isinstance(value, bool) or value is None:
        return fallback
    try:
        num = float(value)
    except (TypeError, ValueError):
        return fallback
    if not math.isfinite(num):
        return fallback
    return max(0, min(100, round(num)))


def normalize_reference_strengths(
    raw: Mapping[str, Any] | None = None,
) -> dict[str, int]:
    """Normalize a 6-axis similarity dict with defaults and 0-100 clamping."""
    source = raw if isinstance(raw, Mapping) else {}
    return {
        key: _clamp_strength(source.get(key), default)
        for key, default in DEFAULT_REFERENCE_STRENGTHS.items()
    }


def get_reference_strength_tone(value: int | float) -> str:
    """Return the Chinese control-strength guidance phrase for a 0-100 score."""
    score = _clamp_strength(value, 0)
    if score >= 80:
        return '强一致，尽量贴近参考图'
    if score >= 55:
        return '中等参考，保留主要特征'
    if score >= 25:
        return '轻度参考，只取关键方向'
    return '弱参考，优先服从文字描述'


def _image_attr(image: object, key: str) -> Any:
    if isinstance(image, Mapping):
        return image.get(key)
    return getattr(image, key, None)


def build_reference_instruction(
    images: Sequence[Any],
    strengths: Mapping[str, Any] | None = None,
) -> str:
    """Build structured Chinese control instructions for reference images."""
    if not images:
        return ''

    norm = normalize_reference_strengths(strengths)
    usage_lines: list[str] = []
    for index, image in enumerate(images, start=1):
        label = get_reference_usage_label(_image_attr(image, 'usage'))
        name = str(_image_attr(image, 'name') or '').strip()
        file_label = f'（{name}）' if name else ''
        usage_lines.append(f'{index}. {label}{file_label}')

    return '\n'.join([
        '[参考图控制]',
        (
            '用户上传了多张参考图，请按每张图片标注的用途分别参考，'
            '不要把不同用途混在一起。'
        ),
        (
            '如果只有一张通用参考图，默认把它当作主图/原图来编辑：'
            '除非用户文字明确要求改变，否则必须保持原图的主体、场景、'
            '构图、透视、景别、日夜时间、光线方向、整体配色、材质质感、'
            '可见文字/标识和关键细节一致。'
        ),
        (
            '当用户要求生成同款、扩展、主图或详情页时，优先复用参考图的'
            '真实外观和视觉身份；不要擅自把白天改成夜景、把浅色调改成暗色调、'
            '把品牌色改成其它色系，或额外添加与参考图冲突的戏剧化氛围。'
        ),
        *usage_lines,
        (
            f'[人物一致性] {norm["person"]}/100，'
            f'{get_reference_strength_tone(norm["person"])}。'
            '如有人物参考，请保持同一人物的脸型、五官比例、发型、发色、'
            '服装款式与整体气质一致；只在用户明确要求时调整表情、光线和姿态。'
        ),
        (
            f'[风格相似度] {norm["style"]}/100，'
            f'{get_reference_strength_tone(norm["style"])}。'
            '如有风格参考，请借鉴画风、质感、配色、镜头语言和后期氛围；'
            '如果参考图本身是主图/原图，必须保留原本的色彩倾向、'
            '明暗关系和时间氛围。'
        ),
        (
            f'[姿势相似度] {norm["pose"]}/100，'
            f'{get_reference_strength_tone(norm["pose"])}。'
            '如有姿势参考，请优先保持身体姿态、手势、视线方向和动作节奏。'
        ),
        (
            f'[构图相似度] {norm["composition"]}/100，'
            f'{get_reference_strength_tone(norm["composition"])}。'
            '如有构图参考，请保持主体位置、景别、透视关系、留白和画面重心。'
        ),
        (
            f'[产品一致性] {norm["product"]}/100，'
            f'{get_reference_strength_tone(norm["product"])}。'
            '如有产品参考，请保持产品外观、形状、结构、材质、颜色、'
            '标识、包装和关键细节不变；可以只更换背景、场景、灯光和拍摄角度。'
        ),
        (
            f'[通用参考度] {norm["general"]}/100，'
            f'{get_reference_strength_tone(norm["general"])}。'
            '如有通用参考，请保留主体、场景、光线、配色与关键细节，'
            '按该相似度在忠实原图与响应文字描述之间取得平衡。'
        ),
    ])


def inject_reference_instruction(
    prompt: str,
    images: Sequence[Any],
    strengths: Mapping[str, Any] | None = None,
) -> str:
    """Prepend structured reference control instructions when refs exist."""
    clean_prompt = (prompt or '').strip()
    instruction = build_reference_instruction(images, strengths)
    if not instruction:
        return clean_prompt
    if not clean_prompt:
        return instruction
    return f'{instruction}\n\n{clean_prompt}'
