"""Legal resolution tiers & aspect ratios per image model.

Mirrors ``frontend/src/constants/modelImageSizes.ts`` so both frontend and
backend reject illegal ``(model, output_size, aspect_ratio)`` combinations.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any

from app import vision, vision_models
from app.free_studio import FreeStudioError
from app.vision_gateways import split_gateway_model

_TIER_LABEL = {
    '1k': '1K',
    '2k': '2K',
    '3k': '3K',
    '4k': '4K',
    'rec': '官方推荐',
}

_STANDARD_ASPECTS: tuple[str, ...] = (
    '1:1',
    '3:4',
    '4:3',
    '16:9',
    '9:16',
    '3:2',
    '2:3',
)

_SEEDREAM_5_LITE_2K: dict[str, tuple[int, int]] = {
    '1:1': (2048, 2048),
    '4:3': (2304, 1728),
    '3:4': (1728, 2304),
    '16:9': (2848, 1600),
    '9:16': (1600, 2848),
    '3:2': (2496, 1664),
    '2:3': (1664, 2496),
    '21:9': (3136, 1344),
}

_SEEDREAM_5_LITE_3K: dict[str, tuple[int, int]] = {
    '1:1': (3072, 3072),
    '4:3': (3456, 2592),
    '3:4': (2592, 3456),
    '16:9': (4096, 2304),
    '9:16': (2304, 4096),
    '3:2': (3744, 2496),
    '2:3': (2496, 3744),
    '21:9': (4704, 2016),
}

_SEEDREAM_4_5_2K: dict[str, tuple[int, int]] = {
    '1:1': (2048, 2048),
    '4:3': (2304, 1728),
    '3:4': (1728, 2304),
    '16:9': (2560, 1440),
    '9:16': (1440, 2560),
    '3:2': (2496, 1664),
    '2:3': (1664, 2496),
    '21:9': (3024, 1296),
}

_SEEDREAM_4_4K: dict[str, tuple[int, int]] = {
    '1:1': (4096, 4096),
    '4:3': (4694, 3520),
    '3:2': (4992, 3328),
    '16:9': (5404, 3040),
    '21:9': (6198, 2656),
}

_SEEDREAM_4_1K: dict[str, tuple[int, int]] = {'1:1': (1024, 1024)}

_SEEDREAM_4_2K: dict[str, tuple[int, int]] = {
    '1:1': (2048, 2048),
    '4:3': (2304, 1728),
    '3:2': (2496, 1664),
    '16:9': (2560, 1440),
    '21:9': (3024, 1296),
}

_QWEN_IMAGE_2_REC: dict[str, tuple[int, int]] = {
    '1:1': (2048, 2048),
    '16:9': (2688, 1536),
    '9:16': (1536, 2688),
    '4:3': (2368, 1728),
    '3:4': (1728, 2368),
}


@dataclass(frozen=True)
class StrategyProfile:
    size_format: str
    resolutions: tuple[str, ...]
    sizes_by_resolution: dict[str, dict[str, tuple[int, int]]]
    default_resolution: str
    default_aspect: str


_PROFILE_SEEDREAM_5_LITE = StrategyProfile(
    size_format='seedream',
    resolutions=('2k', '3k'),
    sizes_by_resolution={'2k': _SEEDREAM_5_LITE_2K, '3k': _SEEDREAM_5_LITE_3K},
    default_resolution='2k',
    default_aspect='1:1',
)

_PROFILE_SEEDREAM_5_PRO = StrategyProfile(
    size_format='seedream',
    resolutions=('1k', '2k'),
    sizes_by_resolution={'1k': _SEEDREAM_4_1K, '2k': _SEEDREAM_4_2K},
    default_resolution='2k',
    default_aspect='1:1',
)

_PROFILE_SEEDREAM_4_5 = StrategyProfile(
    size_format='seedream',
    resolutions=('2k', '4k'),
    sizes_by_resolution={'2k': _SEEDREAM_4_5_2K, '4k': _SEEDREAM_4_4K},
    default_resolution='2k',
    default_aspect='1:1',
)

_PROFILE_SEEDREAM_4_0 = StrategyProfile(
    size_format='seedream',
    resolutions=('1k', '2k', '4k'),
    sizes_by_resolution={
        '1k': _SEEDREAM_4_1K,
        '2k': _SEEDREAM_4_2K,
        '4k': _SEEDREAM_4_4K,
    },
    default_resolution='2k',
    default_aspect='1:1',
)

_PROFILE_QWEN_IMAGE_2 = StrategyProfile(
    size_format='qwen',
    resolutions=('rec',),
    sizes_by_resolution={'rec': _QWEN_IMAGE_2_REC},
    default_resolution='rec',
    default_aspect='1:1',
)

_PROFILE_SEEDANCE_VIDEO = StrategyProfile(
    size_format='tier',
    resolutions=('720p', '480p'),
    sizes_by_resolution={},
    default_resolution='720p',
    default_aspect='9:16',
)

_STRATEGY_PROFILES: dict[str, StrategyProfile] = {
    'doubao_seedream_5': _PROFILE_SEEDREAM_5_LITE,
    'doubao_seedream_5_lite': _PROFILE_SEEDREAM_5_LITE,
    'doubao_seedream_5_pro': _PROFILE_SEEDREAM_5_PRO,
    'doubao_seedream_4_5': _PROFILE_SEEDREAM_4_5,
    'doubao_seedream_4_0': _PROFILE_SEEDREAM_4_0,
    'doubao_seedance_2_mini': _PROFILE_SEEDANCE_VIDEO,
    'doubao_seedance_2_fast': _PROFILE_SEEDANCE_VIDEO,
    'doubao_seedance_2': _PROFILE_SEEDANCE_VIDEO,
    'qwen_image_2_0_pro': _PROFILE_QWEN_IMAGE_2,
    'qwen_image_2_0_pro_2026_06_22': _PROFILE_QWEN_IMAGE_2,
    'qwen_image_2_0': _PROFILE_QWEN_IMAGE_2,
}


def _extract_strategy_and_tier(
    model_id: str | None,
) -> tuple[str, str | None]:
    _, bare = split_gateway_model((model_id or '').strip())
    tail = bare.lower().rsplit('/', 1)[-1]
    norm = re.sub(r'[.-]', '_', tail)
    tier_match = re.search(r'_(\d+k)$', norm)
    tier = tier_match.group(1).lower() if tier_match else None
    strategy = re.sub(r'_\d+k$', '', norm)
    if strategy not in _STRATEGY_PROFILES:
        strategy = re.sub(r'_(?:\d{6}|\d{8}|\d{4}_\d{2}_\d{2})$', '', strategy)
        strategy = re.sub(r'^(seedream|seedance)_', r'doubao_\1_', strategy)
        strategy = re.sub(
            r'^doubao_seedream_5_0(?=_|$)', 'doubao_seedream_5', strategy
        )
        strategy = re.sub(
            r'^doubao_seedance_2_0(?=_|$)', 'doubao_seedance_2', strategy
        )
    return strategy, tier


def _kie_model_capabilities(model_id: str) -> dict[str, Any] | None:
    clean = (model_id or '').strip()
    if clean.startswith('kie:'):
        clean = clean.split(':', 1)[1]
    if not vision.is_known_model(clean):
        return None
    m = vision.get_model(clean)
    family = vision.kie_family_id(m.id)
    ratios = [r for r in vision.kie_aspect_ratios(family) if r != 'auto']
    if not ratios:
        ratios = list(_STANDARD_ASPECTS)
    tier_raw = str(
        m.extra.get('resolution') or m.extra.get('size') or ''
    ).lower()
    if tier_raw in ('1k', '2k', '4k'):
        tier = tier_raw
    elif m.extra.get('quality') == 'basic':
        tier = '1k'
    elif m.extra.get('quality') == 'high':
        tier = '2k'
    elif m.id.endswith('-4k'):
        tier = '4k'
    elif m.id.endswith('-2k'):
        tier = '2k'
    else:
        tier = '1k'
    allows_auto = 'auto' in (
        vision_models.RATIO_CAPABILITIES.get(family, {}).get('values') or []
    )
    return {
        'known_profile': True,
        'is_video': False,
        'unsupported_model_tier': False,
        'resolutions': [
            {
                'value': tier,
                'label': _TIER_LABEL.get(tier, tier.upper()),
                'aspects': ratios,
            }
        ],
        'default_resolution': tier,
        'default_aspect': '1:1' if '1:1' in ratios else ratios[0],
        'allows_auto_aspect': allows_auto,
        'pixels_by_tier': {},
    }


def get_model_capabilities(model_id: str | None) -> dict[str, Any]:
    """Return legal resolutions and aspect ratios for *model_id*."""
    cleaned = (model_id or '').strip()
    from app.free_studio.chatgpt_pool import is_pool_model  # noqa: PLC0415

    if is_pool_model(cleaned):
        explicit = any(
            cleaned.lower().endswith(f'-{tier}')
            for tier in ('1k', '2k', '4k')
        )
        tiers = (
            (cleaned.lower().rsplit('-', 1)[-1],)
            if explicit
            else ('1k', '2k', '4k')
        )
        return {
            'known_profile': True,
            'is_video': False,
            'unsupported_model_tier': False,
            'resolutions': [
                {
                    'value': tier,
                    'label': _TIER_LABEL[tier],
                    'aspects': ['1:1', '3:4', '4:3', '16:9', '9:16'],
                }
                for tier in tiers
            ],
            'default_resolution': '2k' if not explicit else tiers[0],
            'default_aspect': '1:1',
            'allows_auto_aspect': True,
            'pixels_by_tier': {},
        }
    strategy, explicit_tier = _extract_strategy_and_tier(cleaned)
    profile = _STRATEGY_PROFILES.get(strategy)
    if profile is not None:
        if profile.size_format == 'tier':
            return {
                'known_profile': True,
                'is_video': True,
                'unsupported_model_tier': False,
                'resolutions': [],
                'default_resolution': '',
                'default_aspect': '',
                'allows_auto_aspect': False,
                'pixels_by_tier': {},
            }
        if explicit_tier is not None:
            if explicit_tier not in profile.sizes_by_resolution:
                return {
                    'known_profile': True,
                    'is_video': False,
                    'unsupported_model_tier': True,
                    'resolutions': [],
                    'default_resolution': '',
                    'default_aspect': '',
                    'allows_auto_aspect': False,
                    'pixels_by_tier': {},
                }
            res_list = (explicit_tier,)
        else:
            res_list = profile.resolutions

        resolutions = []
        pixels_by_tier: dict[str, dict[str, tuple[int, int]]] = {}
        for res in res_list:
            size_map = profile.sizes_by_resolution[res]
            resolutions.append({
                'value': res,
                'label': _TIER_LABEL.get(res, res.upper()),
                'aspects': list(size_map.keys()),
            })
            pixels_by_tier[res] = dict(size_map)

        default_res = (
            explicit_tier
            if explicit_tier in res_list
            else profile.default_resolution
        )
        default_aspects = list(profile.sizes_by_resolution[default_res].keys())
        default_aspect = (
            profile.default_aspect
            if profile.default_aspect in default_aspects
            else default_aspects[0]
        )
        return {
            'known_profile': True,
            'is_video': False,
            'unsupported_model_tier': False,
            'resolutions': resolutions,
            'default_resolution': default_res,
            'default_aspect': default_aspect,
            'allows_auto_aspect': False,
            'pixels_by_tier': pixels_by_tier,
        }

    kie_caps = _kie_model_capabilities(cleaned)
    if kie_caps is not None:
        return kie_caps

    _, bare = split_gateway_model(cleaned)
    lower_bare = bare.lower()
    if 'gemini-2.5' in lower_bare:
        tier_values = ('1k',)
        default_res = '1k'
    elif explicit_tier in ('1k', '2k', '4k'):
        tier_values = (explicit_tier,)
        default_res = explicit_tier
    else:
        tier_values = ('1k', '2k', '4k')
        default_res = '2k'

    return {
        'known_profile': False,
        'is_video': False,
        'unsupported_model_tier': False,
        'resolutions': [
            {
                'value': tier,
                'label': _TIER_LABEL.get(tier, tier.upper()),
                'aspects': list(_STANDARD_ASPECTS),
            }
            for tier in tier_values
        ],
        'default_resolution': default_res,
        'default_aspect': '1:1',
        'allows_auto_aspect': True,
        'pixels_by_tier': {},
    }


def normalize_output_size(value: str | None) -> str:
    """Normalize resolution tier token to lowercase (e.g. ``'2k'``, ``'rec'``)."""
    cleaned = (value or '').strip().lower()
    if cleaned in ('1k', '2k', '3k', '4k', 'rec'):
        return cleaned
    return '2k'


def validate_model_size_selection(
    model_id: str | None,
    output_size: str | None,
    aspect_ratio: str | None,
) -> tuple[str, str, tuple[int, int] | None]:
    """Validate ``(model, output_size, aspect_ratio)`` and return normalized.

    Raises :class:`FreeStudioError` (400) for video models or illegal
    resolution/aspect combinations per ``modelImageSizes.ts``.
    """
    caps = get_model_capabilities(model_id)
    if caps['is_video']:
        raise FreeStudioError(
            'video_model_unsupported',
            f'「{model_id}」是视频模型，不能用于自由生图，请更换生图模型',
            status_code=400,
        )
    if caps['unsupported_model_tier']:
        raise FreeStudioError(
            'invalid_size_combination',
            f'模型「{model_id}」携带了规格表不支持的分辨率档位',
            status_code=400,
        )

    resolutions = {row['value']: row for row in caps['resolutions']}
    norm_size = (
        normalize_output_size(output_size)
        if (output_size or '').strip()
        else caps['default_resolution']
    )
    if norm_size not in resolutions:
        legal = ' / '.join(row['label'] for row in caps['resolutions'])
        raise FreeStudioError(
            'invalid_size_combination',
            f'模型「{model_id}」不支持 {norm_size.upper()} 档位，合法档位：{legal}',
            status_code=400,
        )

    row = resolutions[norm_size]
    legal_aspects: list[str] = list(row['aspects'])
    raw_aspect = (aspect_ratio or '').strip()
    if not raw_aspect or raw_aspect.lower() == 'auto':
        norm_aspect = (
            '' if caps['allows_auto_aspect'] else caps['default_aspect']
        )
    elif raw_aspect not in legal_aspects:
        raise FreeStudioError(
            'invalid_size_combination',
            (
                f'模型「{model_id}」在 {row["label"]} 档位下不支持 '
                f'{raw_aspect} 比例，合法比例：{" / ".join(legal_aspects)}'
            ),
            status_code=400,
        )
    else:
        norm_aspect = raw_aspect

    target_pixels = None
    if norm_aspect:
        target_pixels = (
            caps['pixels_by_tier'].get(norm_size, {}).get(norm_aspect)
        )
    return norm_size, norm_aspect, target_pixels
