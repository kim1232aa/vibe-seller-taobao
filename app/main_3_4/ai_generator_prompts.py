"""Prompts, typed models, policy helpers, and QC mappings for AI 3:4 slots.

Keeps pure metadata, prompt construction, option validation, and filename
helpers separate from Pillow imaging and Magpie invocation in
``app/main_3_4/ai_generator.py`` so every module stays well below 800 lines.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from enum import StrEnum
import json
from pathlib import Path
from types import MappingProxyType
from typing import Any

from pydantic import BaseModel, ConfigDict

from app.main_3_4.generator import (
    MAX_MAIN_3_4_SLOTS,
    GenerationError,
    candidate_filename,
)

DEFAULT_AI_ASPECT_RATIO = '3:4'
DEFAULT_TOP_BAND_RATIO = 0.18
DEFAULT_BOTTOM_BAND_RATIO = 0.22
MAX_SINGLE_BAND_RATIO = 0.45
MAX_COMBINED_BAND_RATIO = 0.85

DEFAULT_TEXT_GRID_ROWS = 4
DEFAULT_TEXT_GRID_COLS = 4
DEFAULT_EDGE_PIXEL_THRESHOLD = 45
DEFAULT_BLOCK_DENSITY_THRESHOLD = 0.12
DEFAULT_HEAVY_BLOCK_RATIO_THRESHOLD = 0.1875  # 3 / 16 blocks
TEXT_ANALYSIS_SIZE = 256

RISK_NONE = 'none'
RISK_TEXT_HEAVY = 'text_heavy'
RISK_FULL_IMAGE_TEXT_DISTORTION = 'full_image_text_distortion'
TEXT_HEAVY_DISCLAIMER = (
    '初版启发式边缘密度检测，可能对复杂纹理/印花或低对比大字误判；'
    '仅用于风险标注与告知，不会改变用户指定的生成方式'
)

# Upstream QC three-item terminology mapped to ``review.VISION_CHECK_KEYS``.
# Shared with M34 (prompt construction in vision_reviewer.py) and M36 (UI i18n).
AI_QC_CHECK_MAP: MappingProxyType[str, tuple[str, ...]] = MappingProxyType({
    '货对版': ('same_product', 'appearance_consistent'),
    '无乱码': ('text_matches_original',),
    '无变形': ('subject_intact', 'no_artifacts'),
    '无新增元素': ('no_extra_items', 'no_prohibited_overlay'),
})

_MAX_TITLE_CHARS = 120
_REPO_ROOT = Path(__file__).resolve().parents[2]


class GenerationMethod(StrEnum):
    """Per-slot generation strategy."""

    EXTEND = 'extend'
    AI = 'ai'


class AIMode(StrEnum):
    """How source pixels are sent to the image model in AI mode."""

    CROP_RECOMPOSITE = 'crop_recomposite'
    FULL_IMAGE = 'full_image'


class AIGenerationFailureReason(StrEnum):
    """Typed failure codes for AI 3:4 generation."""

    MAGPIE_NOT_CONFIGURED = 'magpie_not_configured'
    AI_TIMEOUT = 'ai_timeout'
    AI_HTTP_ERROR = 'ai_http_error'
    AI_ASPECT_RATIO_MISMATCH = 'ai_aspect_ratio_mismatch'
    AI_OUTPUT_TOO_SMALL = 'ai_output_too_small'
    AI_OUTPUT_CORRUPT = 'ai_output_corrupt'
    AI_OUTPUT_TOO_LARGE = 'ai_output_too_large'
    SOURCE_UNDECODABLE = 'source_undecodable'
    SOURCE_TOO_SMALL = 'source_too_small'
    SOURCE_NOT_SQUARE = 'source_not_square'
    INVALID_REQUEST = 'invalid_request'
    OUTPUT_DIR_INSIDE_REPO = 'output_dir_inside_repo'
    PILLOW_UNAVAILABLE = 'pillow_unavailable'
    GENERATION_FAILED = 'generation_failed'


_R = AIGenerationFailureReason
FATAL_AI_FAILURE_REASONS = frozenset({
    _R.OUTPUT_DIR_INSIDE_REPO,
    _R.PILLOW_UNAVAILABLE,
    _R.INVALID_REQUEST,
})


class AIGenerationError(ValueError):
    """Typed failure raised by AI 3:4 generation; never fakes an output."""

    def __init__(
        self,
        reason: AIGenerationFailureReason,
        detail: str,
        *,
        slot_index: int | None = None,
        width: int | None = None,
        height: int | None = None,
        size_bytes: int | None = None,
    ) -> None:
        self.reason = reason
        self.detail = detail
        self.slot_index = slot_index
        self.width = width
        self.height = height
        self.size_bytes = size_bytes
        super().__init__(f'{reason.value}: {detail}')


class TextDensityAnalysis(BaseModel):
    """Explainable block edge-density measurement for text-band advisory."""

    model_config = ConfigDict(frozen=True)

    is_text_heavy: bool
    grid_rows: int
    grid_cols: int
    edge_pixel_threshold: int
    block_density_threshold: float
    heavy_block_ratio_threshold: float
    block_densities: tuple[float, ...]
    heavy_block_count: int
    total_blocks: int
    heavy_block_ratio: float
    top_band_density: float
    bottom_band_density: float
    disclaimer: str = TEXT_HEAVY_DISCLAIMER


class CropRecompositeGeometry(BaseModel):
    """Recorded crop/paste geometry so humans and QC can inspect seams."""

    model_config = ConfigDict(frozen=True)

    top_band_ratio: float
    bottom_band_ratio: float
    source_size: tuple[int, int]
    top_source_px: int
    bottom_source_px: int
    top_paste_box: tuple[int, int, int, int] | None
    middle_ai_box: tuple[int, int, int, int]
    bottom_paste_box: tuple[int, int, int, int] | None
    seam_y: tuple[int, ...]


class SlotMethodDecision(BaseModel):
    """Resolved per-slot method, mode, and advisory risk label."""

    model_config = ConfigDict(frozen=True)

    slot_index: int
    requested_method: GenerationMethod
    effective_method: GenerationMethod
    ai_mode: AIMode
    text_heavy_advisory: bool = False
    risk: str = RISK_NONE


class SlotGenerationOptions(BaseModel):
    """Validated per-item and per-slot AI/extend options for orchestration."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    generation_method: GenerationMethod = GenerationMethod.EXTEND
    generation_methods: dict[int, GenerationMethod] = {}
    ai_mode: AIMode = AIMode.CROP_RECOMPOSITE
    ai_modes: dict[int, AIMode] = {}
    ai_model: str | None = None
    top_band_ratio: float = DEFAULT_TOP_BAND_RATIO
    bottom_band_ratio: float = DEFAULT_BOTTOM_BAND_RATIO
    ai_generate_fn: Callable[..., Awaitable[bytes]] | None = None


class AIGeneratedImageResult(BaseModel):
    """Metadata for one persisted AI-generated 3:4 candidate JPEG."""

    model_config = ConfigDict(frozen=True)

    item_id: str
    slot_index: int
    output_path: Path
    filename: str
    width: int
    height: int
    raw_ai_width: int
    raw_ai_height: int
    aspect_ratio: str = DEFAULT_AI_ASPECT_RATIO
    size_bytes: int
    generation_method: GenerationMethod = GenerationMethod.AI
    ai_mode: AIMode
    model_used: str
    risk: str = RISK_NONE
    generation_note: str
    text_analysis: TextDensityAnalysis
    recomposite_geometry: CropRecompositeGeometry | None = None
    jpeg_quality: int
    quality_downshifted: bool
    encode_attempts: int


class SlotDispatchOutcome(BaseModel):
    """Unified output returned to the orchestrator for one generated slot."""

    model_config = ConfigDict(frozen=True)

    image_path: Path
    filename: str
    width: int
    height: int
    size_bytes: int
    extension_method: Any = None
    model_used: str | None = None
    generation_method: GenerationMethod
    generation_note: str
    risk: str = RISK_NONE
    aspect_ratio: str = DEFAULT_AI_ASPECT_RATIO


def _clean_title(title: str) -> str:
    return ' '.join((title or '').split())[:_MAX_TITLE_CHARS]


def build_ai_generation_prompt(
    title: str,
    slot_index: int,
    *,
    ai_mode: str = 'crop_recomposite',
) -> str:
    """Build the Magpie image-generation prompt for slot *slot_index*."""
    clean_title = _clean_title(title)
    title_clause = f'商品标题参考：{clean_title}。' if clean_title else ''
    slot_clause = f'这是第 {slot_index} 张商品主图。'

    if ai_mode == AIMode.CROP_RECOMPOSITE.value:
        return (
            '请基于参考图中的商品主体，生成一张 3:4 竖版电商主图底图。'
            f'{slot_clause}{title_clause}'
            '严格要求：'
            '1. 仅优化背景并自然延展为 3:4 竖版构图，将商品主体完整居中放置，'
            '上下保留干净的背景留白以便后续贴回原图边带；'
            '2. 不许改变商品本身，必须严格保持商品的款式、轮廓、颜色、图案、'
            '材质与主体占比，禁止缩小商品或造成商品变形；'
            '3. 画面中禁止出现任何文字、中文、英文、数字、卖点标语、价格、'
            '促销角标、品牌 Logo 或水印（原图文字带已裁出，将在生成后原像素贴回）；'
            '4. 禁止乱码、禁止扭曲变形、禁止新增原图不存在的物体或装饰元素。'
        )

    if ai_mode == AIMode.FULL_IMAGE.value:
        return (
            '请基于参考图生成一张 3:4 竖版电商主图。'
            f'{slot_clause}{title_clause}'
            '严格要求：'
            '1. 输出必须为 3:4 竖版构图；'
            '2. 必须逐字保留原图上所有文字（包括中文、数字、英文）的原样内容、'
            '字形、笔画和相对位置，绝不可改写、遗漏、扭曲或重绘成乱码；'
            '3. 不许改商品本身，严格保持商品的款式、外观、颜色、细节与主体比例，'
            '禁止商品变形或明显缩小；'
            '4. 禁止新增任何原图不存在的卖点、价格、促销语、品牌、角标、水印或额外元素。'
        )

    raise ValueError(f'Unsupported ai_mode: {ai_mode!r}')


def ai_review_extra_instructions(generation_note: str = '') -> str:
    """Return extra vision-review instructions for AI-generated 3:4 candidates.

    Shared wording for M34's single prompt builder in ``vision_reviewer.py``
    when ``strict_text_check=True`` or ``generation_method == 'ai'``.
    """
    base = (
        '【AI 生成候选重点核对（必须对照第 1 张原图逐项检查）】'
        '1. 无乱码（text_matches_original）：核对原图上原有文字（中文/数字/英文）'
        '是否被改坏、缺笔、变形或变成乱码；'
        '2. 货对版与无变形（same_product、appearance_consistent、'
        'subject_intact、no_artifacts）：核对商品本体是否与原图一致，'
        '是否存在改形、换款、变色、明显缩小或画面畸变；'
        '3. 无新增元素（no_extra_items、no_prohibited_overlay）：'
        '核对是否新增了原图不存在的文字、卖点、价格、促销语、品牌或额外物体；'
        '4. 接缝核查：若采用了原图上下边带贴回（crop_recomposite），'
        '检查上下边带与中间 AI 区域的衔接线是否存在明显割裂、错位或重影。'
        '任一项不通过必须判 reject，不得放行。'
    )
    note = (generation_note or '').strip()
    if note:
        return f'{base} 生成元数据参考：{note[:600]}'
    return base


def validate_band_ratios(
    top_band_ratio: float, bottom_band_ratio: float
) -> tuple[float, float]:
    """Validate parameterized top/bottom text-band crop ratios."""
    if not (0.0 <= top_band_ratio < MAX_SINGLE_BAND_RATIO):
        raise AIGenerationError(
            _R.INVALID_REQUEST,
            f'top_band_ratio must be in [0, {MAX_SINGLE_BAND_RATIO}); '
            f'got {top_band_ratio}',
        )
    if not (0.0 <= bottom_band_ratio < MAX_SINGLE_BAND_RATIO):
        raise AIGenerationError(
            _R.INVALID_REQUEST,
            f'bottom_band_ratio must be in [0, {MAX_SINGLE_BAND_RATIO}); '
            f'got {bottom_band_ratio}',
        )
    if top_band_ratio + bottom_band_ratio >= MAX_COMBINED_BAND_RATIO:
        raise AIGenerationError(
            _R.INVALID_REQUEST,
            'top_band_ratio + bottom_band_ratio must be < '
            f'{MAX_COMBINED_BAND_RATIO}',
        )
    return float(top_band_ratio), float(bottom_band_ratio)


def ai_candidate_filename(
    item_id: str, slot_index: int = 1, ext: str = 'jpg'
) -> str:
    """Format AI candidate filename ``1_<itemId>_<n>_ai.jpg``."""
    try:
        base = candidate_filename(item_id, slot_index, ext=ext)
    except GenerationError as exc:
        raise AIGenerationError(
            _R.INVALID_REQUEST, exc.detail, slot_index=slot_index
        ) from exc
    stem, dot, suffix = base.rpartition('.')
    if not dot:
        return f'{base}_ai'
    return f'{stem}_ai.{suffix}'


def parse_slot_key(raw_key: str | int) -> int:
    try:
        slot = int(str(raw_key).strip())
    except ValueError as exc:
        raise AIGenerationError(
            _R.INVALID_REQUEST, f'Invalid slot key: {raw_key!r}'
        ) from exc
    if not 1 <= slot <= MAX_MAIN_3_4_SLOTS:
        raise AIGenerationError(
            _R.INVALID_REQUEST,
            f'Slot key must be 1..{MAX_MAIN_3_4_SLOTS}; got {slot}',
        )
    return slot


def parse_method(value: GenerationMethod | str | None) -> GenerationMethod:
    if value is None:
        return GenerationMethod.EXTEND
    if isinstance(value, GenerationMethod):
        return value
    cleaned = str(value).strip().lower()
    try:
        return GenerationMethod(cleaned)
    except ValueError as exc:
        raise AIGenerationError(
            _R.INVALID_REQUEST,
            f'Invalid generation_method {value!r}; expected extend or ai',
        ) from exc


def parse_ai_mode(value: AIMode | str | None) -> AIMode:
    if value is None:
        return AIMode.CROP_RECOMPOSITE
    if isinstance(value, AIMode):
        return value
    cleaned = str(value).strip().lower()
    try:
        return AIMode(cleaned)
    except ValueError as exc:
        raise AIGenerationError(
            _R.INVALID_REQUEST,
            f'Invalid ai_mode {value!r}; expected crop_recomposite or '
            'full_image',
        ) from exc


def build_slot_options(
    *,
    generation_method: GenerationMethod | str | None = None,
    generation_methods: Mapping[str | int, GenerationMethod | str]
    | None = None,
    ai_mode: AIMode | str | None = None,
    ai_modes: Mapping[str | int, AIMode | str] | None = None,
    ai_model: str | None = None,
    top_band_ratio: float | None = None,
    bottom_band_ratio: float | None = None,
    ai_generate_fn: Callable[..., Awaitable[bytes]] | None = None,
) -> SlotGenerationOptions | None:
    """Validate and pack per-item/per-slot generation options."""
    has_any = any((
        generation_method is not None,
        bool(generation_methods),
        ai_mode is not None,
        bool(ai_modes),
        ai_model is not None,
        top_band_ratio is not None,
        bottom_band_ratio is not None,
        ai_generate_fn is not None,
    ))
    if not has_any:
        return None
    top_r, bot_r = validate_band_ratios(
        DEFAULT_TOP_BAND_RATIO if top_band_ratio is None else top_band_ratio,
        DEFAULT_BOTTOM_BAND_RATIO
        if bottom_band_ratio is None
        else bottom_band_ratio,
    )
    per_slot_methods = {
        parse_slot_key(k): parse_method(v)
        for k, v in (generation_methods or {}).items()
    }
    per_slot_modes = {
        parse_slot_key(k): parse_ai_mode(v) for k, v in (ai_modes or {}).items()
    }
    clean_model = (ai_model or '').strip() or None
    return SlotGenerationOptions(
        generation_method=parse_method(generation_method),
        generation_methods=per_slot_methods,
        ai_mode=parse_ai_mode(ai_mode),
        ai_modes=per_slot_modes,
        ai_model=clean_model,
        top_band_ratio=top_r,
        bottom_band_ratio=bot_r,
        ai_generate_fn=ai_generate_fn,
    )


def extract_generation_request_kwargs(body: Any) -> dict[str, Any]:
    """Extract non-default AI/per-slot kwargs from GenerateRequest/RetryRequest."""
    if body is None:
        return {}
    out: dict[str, Any] = {}
    for field in (
        'generation_method',
        'generation_methods',
        'ai_mode',
        'ai_modes',
        'ai_model',
        'top_band_ratio',
        'bottom_band_ratio',
    ):
        val = getattr(body, field, None)
        if val is not None:
            out[field] = val
    return out


def requested_method_for_slot(
    slot_index: int, opts: SlotGenerationOptions | None
) -> GenerationMethod:
    """Return the user-selected generation method for *slot_index*."""
    if opts is None:
        return GenerationMethod.EXTEND
    if slot_index in opts.generation_methods:
        return opts.generation_methods[slot_index]
    return opts.generation_method


def expected_slot_filenames(
    item_id: str, slot_index: int, opts: SlotGenerationOptions | None
) -> tuple[str, ...]:
    """Filenames that slot *slot_index* will read or produce."""
    if requested_method_for_slot(slot_index, opts) is GenerationMethod.AI:
        return (ai_candidate_filename(item_id, slot_index),)
    return (candidate_filename(item_id, slot_index),)


def target_filename_for_slot(
    item_id: str, slot_index: int, opts: SlotGenerationOptions | None
) -> str:
    """Target filename for *slot_index* under *opts*."""
    if requested_method_for_slot(slot_index, opts) is GenerationMethod.AI:
        return ai_candidate_filename(item_id, slot_index)
    return candidate_filename(item_id, slot_index)


def ensure_outside_repo(target_dir: Path) -> Path:
    """Reject output/staging paths inside the repository root."""
    resolved = target_dir.resolve()
    repo_resolved = _REPO_ROOT.resolve()
    if resolved == repo_resolved or resolved.is_relative_to(repo_resolved):
        raise AIGenerationError(
            _R.OUTPUT_DIR_INSIDE_REPO,
            f'Output dir must be outside repo ({resolved})',
        )
    return target_dir


def compute_ai_risk(text_analysis: TextDensityAnalysis, ai_mode: AIMode) -> str:
    """Return advisory risk label(s) for an AI candidate (never empty)."""
    risks: list[str] = []
    if text_analysis.is_text_heavy:
        risks.append(RISK_TEXT_HEAVY)
    if ai_mode is AIMode.FULL_IMAGE:
        risks.append(RISK_FULL_IMAGE_TEXT_DISTORTION)
    return ','.join(risks) if risks else RISK_NONE


def resolve_slot_method(
    slot_index: int,
    text_analysis: TextDensityAnalysis,
    *,
    opts: SlotGenerationOptions | None = None,
) -> SlotMethodDecision:
    """Resolve effective method and advisory risk tags for *slot_index*.

    Heuristics only annotate ``risk`` and ``generation_note``; they never
    silently downgrade a user's chosen ``'ai'`` method to ``'extend'``.
    """
    req_method = requested_method_for_slot(slot_index, opts)
    ai_mode = (
        opts.ai_modes.get(slot_index, opts.ai_mode)
        if opts is not None
        else AIMode.CROP_RECOMPOSITE
    )
    if req_method is GenerationMethod.EXTEND:
        return SlotMethodDecision(
            slot_index=slot_index,
            requested_method=req_method,
            effective_method=GenerationMethod.EXTEND,
            ai_mode=ai_mode,
            text_heavy_advisory=text_analysis.is_text_heavy,
            risk=RISK_NONE,
        )

    return SlotMethodDecision(
        slot_index=slot_index,
        requested_method=req_method,
        effective_method=GenerationMethod.AI,
        ai_mode=ai_mode,
        text_heavy_advisory=text_analysis.is_text_heavy,
        risk=compute_ai_risk(text_analysis, ai_mode),
    )


def format_generation_note(
    *,
    generation_method: GenerationMethod,
    requested_method: GenerationMethod,
    model: str,
    aspect_ratio: str = DEFAULT_AI_ASPECT_RATIO,
    text_analysis: TextDensityAnalysis | None = None,
    ai_mode: AIMode | None = None,
    risk: str = RISK_NONE,
    recomposite_geometry: CropRecompositeGeometry | None = None,
    raw_ai_size: tuple[int, int] | None = None,
    output_size: tuple[int, int] | None = None,
    extension_method: str | None = None,
    choice_reason: str | None = None,
) -> str:
    """Serialize transparent, inspectable generation provenance as JSON."""
    payload: dict[str, Any] = {
        'generation_method': generation_method.value,
        'requested_method': requested_method.value,
        'model': model,
        'aspect_ratio': aspect_ratio,
        'risk': risk,
    }
    if ai_mode is not None:
        payload['ai_mode'] = ai_mode.value
    if raw_ai_size is not None:
        payload['raw_ai_size'] = list(raw_ai_size)
    if output_size is not None:
        payload['output_size'] = list(output_size)
    if extension_method is not None:
        payload['extension_method'] = extension_method
    if choice_reason is not None:
        payload['choice_reason'] = choice_reason
    if recomposite_geometry is not None:
        payload['recomposite'] = recomposite_geometry.model_dump(mode='json')
    if text_analysis is not None:
        payload['text_analysis'] = text_analysis.model_dump(mode='json')
    return json.dumps(payload, ensure_ascii=False)


def apply_candidate_generation_fields(cand: Any, prod: Any) -> None:
    """Assign M34/M37 candidate generation fields directly on ORM record."""
    cand.slot_index = prod.slot_index
    cand.generation_method = prod.generation_method
    cand.generation_note = prod.generation_note
    cand.risk = prod.risk


def resolve_candidate_generation_method(candidate: Any) -> str:
    """Read ``candidate.generation_method`` when populated, else infer from path."""
    if hasattr(candidate, 'generation_method'):
        val = candidate.generation_method
        if isinstance(val, str) and val.strip():
            return val.strip().lower()
    image_path = getattr(candidate, 'image_path', '') or ''
    if Path(image_path).stem.endswith('_ai'):
        return GenerationMethod.AI.value
    return GenerationMethod.EXTEND.value
