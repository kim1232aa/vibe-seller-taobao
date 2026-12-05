"""Specifications, naming rules, and limits for Taobao Material Center."""

from __future__ import annotations

from enum import StrEnum
import re
from types import MappingProxyType

from app.main_3_4.qianniu_spec import (
    MIN_ACCEPTABLE_1_1_SIZE,
    MIN_ACCEPTABLE_3_4_HEIGHT,
    MIN_ACCEPTABLE_3_4_WIDTH,
    UPLOAD_PREFIX_MAP,
    VERIFIED_RECOMMENDED_1_1_SIZE,
    VERIFIED_RECOMMENDED_3_4_HEIGHT,
    VERIFIED_RECOMMENDED_3_4_WIDTH,
)

OVERLAY_METHOD = 'ai_overlay'
MATERIAL_MAX_BYTES = 3 * 1024 * 1024  # Live Qianniu tooltip: 小于 3M
MIN_SQUARE_SIDE_PX = MIN_ACCEPTABLE_1_1_SIZE
MIN_PORTRAIT_WIDTH_PX = MIN_ACCEPTABLE_3_4_WIDTH
MIN_PORTRAIT_HEIGHT_PX = MIN_ACCEPTABLE_3_4_HEIGHT
TARGET_SQUARE_SIDE_PX = VERIFIED_RECOMMENDED_1_1_SIZE
TARGET_PORTRAIT_WIDTH_PX = VERIFIED_RECOMMENDED_3_4_WIDTH
TARGET_PORTRAIT_HEIGHT_PX = VERIFIED_RECOMMENDED_3_4_HEIGHT


def target_dimensions(aspect: str) -> tuple[int, int]:
    if aspect == '3:4':
        return TARGET_PORTRAIT_WIDTH_PX, TARGET_PORTRAIT_HEIGHT_PX
    return TARGET_SQUARE_SIDE_PX, TARGET_SQUARE_SIDE_PX


def minimum_dimensions(aspect: str) -> tuple[int, int]:
    if aspect == '3:4':
        return MIN_PORTRAIT_WIDTH_PX, MIN_PORTRAIT_HEIGHT_PX
    return MIN_SQUARE_SIDE_PX, MIN_SQUARE_SIDE_PX


COPY_FIELD_LIMITS: MappingProxyType[str, int] = MappingProxyType({
    'sell_point_1': 12,
    'sell_point_2': 12,
    'short_title': 10,
    'item_title_8': 8,
    'recommend_reason': 10,
})

COPY_FIELD_LABELS: MappingProxyType[str, str] = MappingProxyType({
    'sell_point_1': '卖点1',
    'sell_point_2': '卖点2',
    'short_title': '短标题',
    'item_title_8': '宝贝名称',
    'recommend_reason': '推荐理由',
})

# Mapping between Qianniu sellerMaterialDataListV2 item names and local keys.
QIANNIU_COPY_ITEM_NAMES: MappingProxyType[str, str] = MappingProxyType({
    'sellPoint1': 'sell_point_1',
    'sellPoint2': 'sell_point_2',
    'sc_item_title_10': 'short_title',
    'itemTitle8': 'item_title_8',
    'itemDeclaration': 'recommend_reason',
})


class MaterialType(StrEnum):
    """Supported image material types in Qianniu Material Center."""

    WHITE_BG = 'white_bg'
    TRANSPARENT = 'transparent'
    SCENE = 'scene'


QIANNIU_IMAGE_ITEM_NAMES: MappingProxyType[str, MaterialType] = (
    MappingProxyType({
        'itemWhiteImg': MaterialType.WHITE_BG,
        'sc_item_img_800_800_transparent': MaterialType.TRANSPARENT,
        'sc_item_img_800_800_scene': MaterialType.SCENE,
    })
)

_TYPE_FILE_SLUG: MappingProxyType[MaterialType, str] = MappingProxyType({
    MaterialType.WHITE_BG: 'white',
    MaterialType.TRANSPARENT: 'transparent',
    MaterialType.SCENE: 'scene',
})


class MaterialSpecError(ValueError):
    """Raised when a material identifier, type, or copy field is invalid."""


def parse_material_type(raw: MaterialType | str) -> MaterialType:
    if isinstance(raw, MaterialType):
        return raw
    cleaned = str(raw or '').strip().lower()
    for mt in MaterialType:
        if mt.value == cleaned:
            return mt
    raise MaterialSpecError(f'Unsupported material type: {raw!r}')


def material_aspect(mt: MaterialType, requested: str) -> str:
    if mt is MaterialType.SCENE and str(requested).strip() == '3:4':
        return '3:4'
    return '1:1'


def validate_item_id(item_id: str) -> str:
    if not isinstance(item_id, str):
        raise MaterialSpecError('item_id must be a string')
    cleaned = item_id.strip()
    if not cleaned or '..' in cleaned or '/' in cleaned or '\\' in cleaned:
        raise MaterialSpecError(f'Invalid item_id: {item_id!r}')
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', cleaned):
        raise MaterialSpecError(f'Invalid item_id characters: {item_id!r}')
    return cleaned


def material_filename(
    item_id: str,
    material_type: MaterialType | str,
    *,
    ext: str | None = None,
    target_aspect: str = '1:1',
) -> str:
    """Build Qianniu-prefixed filename: ``2_`` white, ``3_`` transparent, ``4_`` scene."""
    safe_item = validate_item_id(item_id)
    mt = parse_material_type(material_type)
    prefix = UPLOAD_PREFIX_MAP[mt.value]
    slug = _TYPE_FILE_SLUG[mt]
    resolved_ext = (
        'png'
        if mt is MaterialType.TRANSPARENT
        else (ext or 'jpg').lstrip('.').lower() or 'jpg'
    )
    aspect_tag = '_3x4' if material_aspect(mt, target_aspect) == '3:4' else ''
    return f'{prefix}{safe_item}_{slug}{aspect_tag}.{resolved_ext}'


def clamp_copy_fields(raw: dict[str, object]) -> dict[str, str]:
    """Normalize and truncate selling-point copy fields to Qianniu limits."""
    out: dict[str, str] = {}
    for key, limit in COPY_FIELD_LIMITS.items():
        val = str(raw.get(key) or '').strip()
        val = re.sub(r'\s+', ' ', val)
        out[key] = val[:limit]
    return out
