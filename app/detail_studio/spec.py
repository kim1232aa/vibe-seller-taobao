"""Detail-page specifications, 7-stage slot schema, and Taobao rule notes.

Taobao detail-image evidence in this repository:
1. ``refs/taobao-publish-tech-report.md`` (section 3 ``PictureTypeEnum`` &
   section 5.3-5.4):
   - Explicitly separates ``PC详情`` (``pcDescription`` HTML ``<img>``) and
     ``手机详情`` (``jarAppDescription`` structured JSON, either built from
     PC desc via ``wapDescAutoGen`` or uploaded via ``delMPicUpload``).
   - Confirms detail images are bound AFTER ``GoodsAdd`` returns ``ItemNewID``
     via ``GetPicUploadUrl`` + ``GoodsEdit`` backfill.
   - **UNVERIFIED in report**: exact pixel width, max slice height, and per-
     image file-size cap for ``PC详情`` / ``手机详情`` are NOT recorded in
     the decompiled report (only ``800x800`` appears as a sample in section 2.3).
2. ``app/taobao_publish/local_channel.py`` (Qianniu detail editor payloads):
   - Line 1101 ``_DEFAULT_BASE_WIDTH = 620``: fallback base width when the
     page's ``descPageRenderModel.wholeConfigBO.width`` and
     ``sample_group.boxStyle.width`` are absent (line 1619 native mobile
     fallback also sets ``{'width': '620', 'height': '620'}``).
   - Line 1102 ``_DEFAULT_SPLIT_HEIGHT = 960``: fallback slice height when
     ``wholeConfigBO.splitHeight`` is absent.
3. OneMix reference (``.scratch/gap_src/onemix/.../studio.py:1161,1210,1568``):
   - Used PDD-oriented ``750`` width and raw ``aspect_ratio='750:1100'``.
   - Gateway capability tables (``app/vision_magpie.py``,
     ``app/vision_birdsun.py``, ``app/vision_nano_banana.py``) reject
     non-standard ratio strings like ``'750:1100'`` with ``RatioUnsupported``
     on profile-checked models (e.g. Seedream / Qwen).

Therefore:
- Generation calls send standard gateway ratios (default ``'3:4'``, optional
  ``'2:3'``, ``'9:16'``, ``'1:1'``, ``'4:3'``, ``'3:2'``, ``'16:9'``,
  ``'21:9'`` per selected model capabilities) and per-slot resolution tiers
  (``1K`` / ``2K`` / ``3K`` / ``4K`` / ``rec``).
- Post-processing downscales (never upscales) to a configurable target width:
  default ``750`` px (industry mobile convention; **UNVERIFIED** against live
  Taobao docs), with presets ``620`` (Qianniu ``_DEFAULT_BASE_WIDTH``),
  ``790`` (common PC detail convention; **UNVERIFIED**), and ``1440``
  (high-res preservation aligned with ``qianniu_spec.py``).
- File-size limit defaults to ``3 MB`` (aligned with
  ``app/material_center/spec.py`` ``MATERIAL_MAX_BYTES``; exact detail-image
  MB cap is **UNVERIFIED** in ``refs/taobao-publish-tech-report.md``) and is
  overridable via ``DETAIL_STUDIO_MAX_BYTES``.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
import re
from typing import Any

from app.free_studio import FreeStudioError
from app.free_studio.sizes import (
    get_model_capabilities,
    validate_model_size_selection,
)
from app.main_3_4.ecommerce_presets import STYLE_PRESETS_MAP, list_presets


def _env_int(name: str, default: int, *, low: int, high: int) -> int:
    raw = os.environ.get(name, '').strip()
    if not raw:
        return default
    try:
        val = int(raw)
    except ValueError:
        return default
    return val if low <= val <= high else default


# Industry mobile detail width (750px); UNVERIFIED in taobao-publish-tech-report.md.
# Override via DETAIL_STUDIO_DEFAULT_WIDTH or per-project selector.
UNVERIFIED_TAOBAO_MOBILE_WIDTH_PX = 750
UNVERIFIED_TAOBAO_PC_WIDTH_PX = 790
QIANNIU_DETAIL_FALLBACK_WIDTH_PX = 620
QIANNIU_DETAIL_FALLBACK_SPLIT_HEIGHT_PX = 960
HD_PRESERVE_WIDTH_PX = 1440

DETAIL_STUDIO_ALLOWED_WIDTHS: tuple[int, ...] = (620, 750, 790, 1440)
DETAIL_STUDIO_DEFAULT_WIDTH_PX: int = _env_int(
    'DETAIL_STUDIO_DEFAULT_WIDTH',
    UNVERIFIED_TAOBAO_MOBILE_WIDTH_PX,
    low=620,
    high=1440,
)

# Minimum acceptable output width before flagging a render as undersized.
MIN_ACCEPTABLE_DETAIL_WIDTH_PX = 620

# Standard aspect ratios supported by image gateways (Seedream / Qwen / Birdsun / Nano).
DETAIL_STUDIO_ASPECT_RATIOS: tuple[str, ...] = (
    '3:4',
    '2:3',
    '9:16',
    '1:1',
    '4:3',
    '3:2',
    '16:9',
    '21:9',
)
DETAIL_STUDIO_DEFAULT_ASPECT = '3:4'
DETAIL_STUDIO_ALLOWED_RESOLUTIONS: tuple[str, ...] = (
    '1K',
    '2K',
    '3K',
    '4K',
    'rec',
)
DETAIL_STUDIO_DEFAULT_RESOLUTION = '2K'

_DETAIL_RATIO_PREFERENCE: tuple[str, ...] = ('3:4', '2:3', '9:16', '1:1')
_GENERIC_RESOLUTION_SIZES: dict[str, dict[str, tuple[int, int]]] = {
    '1K': {
        '1:1': (1024, 1024),
        '3:4': (768, 1024),
        '4:3': (1024, 768),
        '2:3': (768, 1152),
        '3:2': (1152, 768),
        '9:16': (720, 1280),
        '16:9': (1280, 720),
        '21:9': (1344, 576),
    },
    '2K': {
        '1:1': (1440, 1440),
        '3:4': (1440, 1920),
        '4:3': (1920, 1440),
        '2:3': (1440, 2160),
        '3:2': (2160, 1440),
        '9:16': (1440, 2560),
        '16:9': (2560, 1440),
        '21:9': (2688, 1152),
    },
    '3K': {
        '1:1': (2160, 2160),
        '3:4': (2160, 2880),
        '4:3': (2880, 2160),
        '2:3': (2048, 3072),
        '3:2': (3072, 2048),
        '9:16': (1728, 3072),
        '16:9': (3072, 1728),
        '21:9': (3136, 1344),
    },
    '4K': {
        '1:1': (2560, 2560),
        '3:4': (2160, 2880),
        '4:3': (2880, 2160),
        '2:3': (2048, 3072),
        '3:2': (3072, 2048),
        '9:16': (2160, 3840),
        '16:9': (3840, 2160),
        '21:9': (3840, 1648),
    },
}

# 3 MB default cap (aligned with Material Center; detail MB cap UNVERIFIED).
DETAIL_STUDIO_DEFAULT_MAX_BYTES: int = _env_int(
    'DETAIL_STUDIO_MAX_BYTES',
    3 * 1024 * 1024,
    low=512 * 1024,
    high=20 * 1024 * 1024,
)

# Aspect tolerance for deterministic post-generation / Layer-1 validation.
DETAIL_ASPECT_TOLERANCE = 0.05


@dataclass(frozen=True)
class DetailStageDef:
    """One fixed stage in the 7-slot Taobao detail-page sequence."""

    slot_id: str
    index: int
    stage_name: str
    default_title: str
    default_desc: str


# Fixed 7-stage funnel matching app/main_3_4/ecommerce_presets.py detail_01..detail_07:
# 首屏海报 -> 机能实测 -> 3D 结构 -> 防污演示 -> 场景融入 -> 规格指南 -> 质检售后
DETAIL_STAGE_DEFS: tuple[DetailStageDef, ...] = (
    DetailStageDef(
        slot_id='detail_01',
        index=1,
        stage_name='首屏海报',
        default_title='详情01_海报头图震撼大片',
        default_desc='详情页第一屏视觉海报，预留35%顶部文案安全区，奠定高端爆款基调',
    ),
    DetailStageDef(
        slot_id='detail_02',
        index=2,
        stage_name='机能实测',
        default_title='详情02_核心机能实测与对比',
        default_desc='商业级产品实测与痛点对比海报，微距抓拍瞬间，直击买家焦虑',
    ),
    DetailStageDef(
        slot_id='detail_03',
        index=3,
        stage_name='3D 结构',
        default_title='详情03_科技结构与材质3D解构',
        default_desc='高科技3D立体爆炸图与材质剖面解构，45度轴测透视，悬浮多层结构清晰拆解',
    ),
    DetailStageDef(
        slot_id='detail_04',
        index=4,
        stage_name='防污演示',
        default_title='详情04_一擦即净防污清洁演示',
        default_desc='商业级防污抗油实测切片，泼洒酱汁水渍轻擦即净对比，打理极度省心',
    ),
    DetailStageDef(
        slot_id='detail_05',
        index=5,
        stage_name='场景融入',
        default_title='详情05_全屋多场景融入体验',
        default_desc='现代轻奢居家实拍大片，全屋各处自然融入，百搭日常格调',
    ),
    DetailStageDef(
        slot_id='detail_06',
        index=6,
        stage_name='规格指南',
        default_title='详情06_全场景矩阵与规格指南',
        default_desc='商业产品规格指南与真实生活空间搭配海报，正交俯视排版，带真实比例参照物',
    ),
    DetailStageDef(
        slot_id='detail_07',
        index=7,
        stage_name='质检售后',
        default_title='详情07_权威质检与无忧售后保障',
        default_desc='环保质检认证报告、加厚抗震包装、无忧退换贴心保障',
    ),
)

DETAIL_SLOT_IDS: tuple[str, ...] = tuple(d.slot_id for d in DETAIL_STAGE_DEFS)
DETAIL_STAGE_BY_ID: dict[str, DetailStageDef] = {
    d.slot_id: d for d in DETAIL_STAGE_DEFS
}

WIDTH_PRESET_DESCRIPTIONS: tuple[dict[str, object], ...] = (
    {
        'width': 750,
        'label': '750px（无线端常用·未在接口报告验证）',
        'verified': False,
        'note': '参考 OneMix 及无线端常见经验值；未在 taobao-publish-tech-report.md 验证',
    },
    {
        'width': 790,
        'label': '790px（PC端常用·未在接口报告验证）',
        'verified': False,
        'note': '电商 PC 详情常用宽；未在 taobao-publish-tech-report.md 验证',
    },
    {
        'width': 620,
        'label': '620px（千牛神笔兜底基准宽）',
        'verified': True,
        'note': '来自 app/taobao_publish/local_channel.py _DEFAULT_BASE_WIDTH=620',
    },
    {
        'width': 1440,
        'label': '1440px（超清原图保留）',
        'verified': True,
        'note': '对齐 qianniu_spec.py 高清输出，发布时再由千牛按比例缩放/切片',
    },
)


class DetailStudioError(ValueError):
    """Domain error carrying HTTP status code and machine-readable code."""

    def __init__(
        self, code: str, message: str, *, status_code: int = 400
    ) -> None:
        self.code = code
        self.message = message
        self.status_code = status_code
        super().__init__(f'{code}: {message}')


def validate_target_width(width: int | None) -> int:
    if width is None:
        return DETAIL_STUDIO_DEFAULT_WIDTH_PX
    if width not in DETAIL_STUDIO_ALLOWED_WIDTHS:
        allowed = ', '.join(str(w) for w in DETAIL_STUDIO_ALLOWED_WIDTHS)
        raise DetailStudioError(
            'INVALID_TARGET_WIDTH',
            f'目标宽度 {width} 不在可选范围内（支持：{allowed}）',
        )
    return width


def validate_aspect_ratio(ratio: str | None) -> str:
    cleaned = (ratio or DETAIL_STUDIO_DEFAULT_ASPECT).strip()
    if cleaned not in DETAIL_STUDIO_ASPECT_RATIOS:
        allowed = ', '.join(DETAIL_STUDIO_ASPECT_RATIOS)
        raise DetailStudioError(
            'INVALID_ASPECT_RATIO',
            f'详情图画幅 {cleaned!r} 不支持（支持：{allowed}）',
        )
    return cleaned


def canonical_resolution_token(resolution: str | None) -> str:
    """Normalize resolution tokens to ``1K``/``2K``/``3K``/``4K``/``rec``."""
    raw = (resolution or '').strip()
    if not raw:
        return ''
    if raw.lower() == 'rec' or raw == '官方推荐':
        return 'rec'
    upper = raw.upper()
    if upper in ('1K', '2K', '3K', '4K'):
        return upper
    allowed = ', '.join(DETAIL_STUDIO_ALLOWED_RESOLUTIONS)
    raise DetailStudioError(
        'INVALID_RESOLUTION',
        f'详情图分辨率档位 {raw!r} 不支持（支持：{allowed}）',
    )


def _pick_detail_aspect(aspects: list[str], fallback: str) -> str:
    for prefer in _DETAIL_RATIO_PREFERENCE:
        if prefer in aspects:
            return prefer
    return fallback if fallback in aspects else (aspects[0] if aspects else '3:4')


def detail_model_capabilities(model_id: str | None) -> dict[str, Any]:
    """Expose OneMix-aligned per-model resolutions, ratios, and pixels."""
    caps = get_model_capabilities(model_id)
    raw_pixels: dict[str, dict[str, tuple[int, int]]] = (
        caps.get('pixels_by_tier') or {}
    )
    resolutions: list[dict[str, Any]] = []
    pixels_by_tier: dict[str, dict[str, list[int]]] = {}
    for row in caps.get('resolutions') or ():
        token = canonical_resolution_token(str(row.get('value') or '')) or '2K'
        tier_key = str(row.get('value') or '').lower()
        aspects = [
            ar for ar in row['aspects'] if ar in DETAIL_STUDIO_ASPECT_RATIOS
        ]
        if not aspects:
            continue
        tier_pixels = raw_pixels.get(tier_key) or {}
        res_pixels = {ar: list(tier_pixels[ar]) for ar in aspects if ar in tier_pixels}
        pixels_by_tier[token] = res_pixels
        resolutions.append({
            'value': token,
            'label': str(row.get('label') or token),
            'aspects': aspects,
            'default_aspect': _pick_detail_aspect(aspects, ''),
            'pixels': res_pixels,
        })

    def_res = canonical_resolution_token(caps.get('default_resolution'))
    def_row = next(
        (r for r in resolutions if r['value'] == def_res),
        resolutions[0] if resolutions else None,
    )
    def_res = def_row['value'] if def_row else ''
    def_aspect = def_row['default_aspect'] if def_row else ''
    return {
        'known_profile': bool(caps.get('known_profile')),
        'is_video': bool(caps.get('is_video')),
        'unsupported_model_tier': bool(caps.get('unsupported_model_tier')),
        'resolutions': resolutions,
        'default_resolution': def_res,
        'default_aspect': def_aspect,
        'allows_auto_aspect': bool(caps.get('allows_auto_aspect')),
        'pixels_by_tier': pixels_by_tier,
    }


def clamp_slot_size_for_model(
    model_id: str | None,
    resolution: str | None,
    aspect_ratio: str | None,
) -> tuple[str, str]:
    """Clamp ``(resolution, aspect_ratio)`` to a model's legal defaults."""
    caps = detail_model_capabilities(model_id)
    if caps['is_video']:
        raise DetailStudioError(
            'VIDEO_MODEL_UNSUPPORTED',
            f'「{model_id}」是视频模型，不能用于详情图生成，请更换生图模型',
            status_code=400,
        )
    if caps['unsupported_model_tier']:
        raise DetailStudioError(
            'INVALID_SIZE_COMBINATION',
            f'模型「{model_id}」携带了规格表不支持的分辨率档位',
            status_code=400,
        )
    rows = caps['resolutions']
    norm_res = canonical_resolution_token(resolution)
    picked_row = next(
        (r for r in rows if r['value'] == norm_res),
        next(
            (r for r in rows if r['value'] == caps['default_resolution']),
            rows[0] if rows else None,
        ),
    )
    if picked_row is None:
        raise DetailStudioError(
            'INVALID_SIZE_COMBINATION', f'模型「{model_id}」没有可用的详情图尺寸'
        )
    chosen_res = str(picked_row['value'])
    clean_aspect = (aspect_ratio or '').strip()
    if clean_aspect in picked_row['aspects']:
        return chosen_res, clean_aspect
    return chosen_res, picked_row['default_aspect']


def validate_model_slot_size(
    model_id: str | None,
    resolution: str | None,
    aspect_ratio: str | None,
) -> tuple[str, str, tuple[int, int] | None]:
    """Validate ``(model_id, resolution, aspect_ratio)`` and return pixels."""
    caps = detail_model_capabilities(model_id)
    if caps['is_video']:
        raise DetailStudioError(
            'VIDEO_MODEL_UNSUPPORTED',
            f'「{model_id}」是视频模型，不能用于详情图生成，请更换生图模型',
            status_code=400,
        )
    if caps['unsupported_model_tier']:
        raise DetailStudioError(
            'INVALID_SIZE_COMBINATION',
            f'模型「{model_id}」携带了规格表不支持的分辨率档位',
            status_code=400,
        )
    norm_res = canonical_resolution_token(resolution)
    if not norm_res:
        norm_res = caps['default_resolution'] or DETAIL_STUDIO_DEFAULT_RESOLUTION

    raw_aspect = (aspect_ratio or '').strip()
    if not raw_aspect:
        row = next(
            (r for r in caps['resolutions'] if r['value'] == norm_res),
            None,
        )
        legal = list(row['aspects']) if row else list(DETAIL_STUDIO_ASPECT_RATIOS)
        norm_aspect = _pick_detail_aspect(legal, DETAIL_STUDIO_DEFAULT_ASPECT)
    else:
        norm_aspect = validate_aspect_ratio(raw_aspect)

    clean_model = (model_id or '').strip()
    if not clean_model:
        row = next(
            (r for r in caps['resolutions'] if r['value'] == norm_res),
            None,
        )
        if row is None:
            raise DetailStudioError(
                'INVALID_SIZE_COMBINATION',
                f'当前模型不支持 {norm_res} 分辨率档位',
                status_code=400,
            )
        if norm_aspect not in row['aspects']:
            legal_str = ' / '.join(row['aspects'])
            raise DetailStudioError(
                'INVALID_SIZE_COMBINATION',
                f'{norm_res} 档位不支持 {norm_aspect} 比例（可选：{legal_str}）',
                status_code=400,
            )
        return norm_res, norm_aspect, None

    try:
        fs_res, fs_aspect, target_pixels = validate_model_size_selection(
            clean_model, norm_res.lower(), norm_aspect
        )
    except FreeStudioError as exc:
        raise DetailStudioError(
            'INVALID_SIZE_COMBINATION', exc.message, status_code=exc.status_code
        ) from exc
    return (
        canonical_resolution_token(fs_res) or norm_res,
        fs_aspect or norm_aspect,
        target_pixels,
    )


def resolve_detail_request_size(
    model_id: str | None,
    resolution: str | None,
    aspect_ratio: str,
    *,
    target_pixels: tuple[int, int] | None = None,
) -> str:
    """Resolve ``WIDTHxHEIGHT`` string for upstream image gateways."""
    if target_pixels is not None:
        return f'{target_pixels[0]}x{target_pixels[1]}'
    bare = (
        (model_id or '').strip().lower().rsplit(':', 1)[-1].rsplit('/', 1)[-1]
    )
    if bare.startswith('gpt-image-1') or bare.startswith('dall-e-'):
        return '1024x1024' if aspect_ratio == '1:1' else 'auto'
    norm_res = canonical_resolution_token(resolution) or '2K'
    if norm_res == 'rec':
        norm_res = '2K'
    table = _GENERIC_RESOLUTION_SIZES.get(
        norm_res, _GENERIC_RESOLUTION_SIZES['2K']
    )
    if aspect_ratio in table:
        w, h = table[aspect_ratio]
        return f'{w}x{h}'
    rw, rh = parse_ratio_wh(aspect_ratio)
    short_map = {'1K': 768, '2K': 1440, '3K': 2160, '4K': 2160}
    short = short_map.get(norm_res, 1440)
    if rw <= rh:
        w = short
        h = max(16, round((short * rh / rw) / 16) * 16)
    else:
        h = short
        w = max(16, round((short * rw / rh) / 16) * 16)
    return f'{w}x{h}'


def parse_ratio_wh(ratio: str) -> tuple[int, int]:
    cleaned = validate_aspect_ratio(ratio)
    w_str, h_str = cleaned.split(':')
    return int(w_str), int(h_str)


def aspect_matches(
    width: int,
    height: int,
    expected_ratio: str,
    *,
    tolerance: float = DETAIL_ASPECT_TOLERANCE,
) -> bool:
    if width <= 0 or height <= 0:
        return False
    rw, rh = parse_ratio_wh(expected_ratio)
    expected = rw / rh
    actual = width / height
    return abs(actual - expected) / expected <= tolerance


def load_detail_preset_templates() -> list[dict]:
    """Load the fixed 7 detail presets from ``ecommerce_presets.py``."""
    raw = list_presets('detail')
    by_id = {str(row.get('slot_id')): row for row in raw}
    out: list[dict] = []
    for stage in DETAIL_STAGE_DEFS:
        preset = dict(by_id.get(stage.slot_id) or {})
        out.append({
            'slot_id': stage.slot_id,
            'kind': 'detail',
            'index': stage.index,
            'stage_name': stage.stage_name,
            'title': str(preset.get('title') or stage.default_title),
            'desc': str(preset.get('desc') or stage.default_desc),
            'template': str(preset.get('template') or ''),
            'default_template': str(
                preset.get('default_template') or preset.get('template') or ''
            ),
            'is_custom': bool(preset.get('is_custom', False)),
        })
    return out


def detail_export_filename(
    index: int,
    slot_id: str,
    title: str,
    *,
    ext: str = 'jpg',
) -> str:
    safe_base = re.sub(r'[/\\:*?"<>|\x00]', '_', (title or slot_id)).strip()
    safe_base = safe_base[:64] or slot_id
    clean_ext = ext.lstrip('.').lower() or 'jpg'
    return f'{index:02d}_{safe_base}.{clean_ext}'


def spec_metadata() -> dict:
    """Expose verified vs unverified detail-image spec metadata to the UI."""
    return {
        'default_width_px': DETAIL_STUDIO_DEFAULT_WIDTH_PX,
        'allowed_widths': list(DETAIL_STUDIO_ALLOWED_WIDTHS),
        'width_presets': list(WIDTH_PRESET_DESCRIPTIONS),
        'default_aspect_ratio': DETAIL_STUDIO_DEFAULT_ASPECT,
        'aspect_ratios': list(DETAIL_STUDIO_ASPECT_RATIOS),
        'default_resolution': DETAIL_STUDIO_DEFAULT_RESOLUTION,
        'allowed_resolutions': list(DETAIL_STUDIO_ALLOWED_RESOLUTIONS),
        'max_bytes': DETAIL_STUDIO_DEFAULT_MAX_BYTES,
        'min_acceptable_width_px': MIN_ACCEPTABLE_DETAIL_WIDTH_PX,
        'fallback_split_height_px': QIANNIU_DETAIL_FALLBACK_SPLIT_HEIGHT_PX,
        'style_presets': dict(STYLE_PRESETS_MAP),
        'unverified_notes': [
            '750px（无线端）/ 790px（PC端）宽度及单张 3MB 上限未在 refs/taobao-publish-tech-report.md 中取得硬证据，均已设为可配置。',
            '620px 基准宽与 960px 切片高度来自本仓 app/taobao_publish/local_channel.py 对千牛神笔详情结构的采集兜底值。',
            '淘宝详情图需先通过发布流水线拿到 ItemNewID 后再回填绑定，本工作台不新增自动发布，仅预览确认与导出 ZIP。',
        ],
    }
