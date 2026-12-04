"""Prompts, typed models, policy helpers, and QC mappings for AI slots.

Pure AI full-image generation with visual auto-briefing; no deterministic
border-extension/outpainting or fixed prompt templates.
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
from app.main_3_4.qianniu_spec import MODAL_MIN_SIDE_PX

DEFAULT_AI_ASPECT_RATIO = '3:4'
VALID_TARGET_ASPECTS: tuple[str, ...] = ('3:4', '1:1')
# 仅离线（cached_gateway_catalog() 为 None 且无用户存储）兜底；
# 在线时默认模型来自网关动态发现的第一个可用项（或用户已保存的有效默认项）。
DEFAULT_WORKBENCH_AI_MODEL = 'gptfree-pool/gpt-image-2.6'

# Live probes (2026-12-01): the codex reverse-proxy ignores both ``size``
# and ``aspect_ratio`` — every request, even 3:4, comes back as a
# 1536x1024 landscape render, so it can never satisfy a 3:4/1:1 slot.
RATIO_NONCOMPLIANT_GENERATION_MODELS = frozenset({'codex/gpt-image-2'})

MIN_AI_SOURCE_SIDE_PX = MODAL_MIN_SIDE_PX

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
    '仅用于风险标注与告知，不会改变生成方式'
)

# Upstream QC terminology mapped to ``review.VISION_CHECK_KEYS``.
AI_QC_CHECK_MAP: MappingProxyType[str, tuple[str, ...]] = MappingProxyType({
    '货对版': ('same_product', 'appearance_consistent'),
    '无乱码': ('text_matches_original',),
    '无变形': ('subject_intact', 'no_artifacts'),
    '无新增元素': ('no_extra_items', 'no_prohibited_overlay'),
})

_REPO_ROOT = Path(__file__).resolve().parents[2]


class PromptStyle(StrEnum):
    """Image-to-image brief mode: always auto-written by a vision model."""

    AUTO = 'auto'


class GenerationMethod(StrEnum):
    """Per-slot generation strategy: pure AI full-image generation."""

    AI = 'ai'


class AIMode(StrEnum):
    """How source pixels are handled in AI mode."""

    FULL_IMAGE = 'full_image'


class AIGenerationFailureReason(StrEnum):
    """Typed failure codes for AI 3:4 / 1:1 generation."""

    MAGPIE_NOT_CONFIGURED = 'magpie_not_configured'
    AI_TIMEOUT = 'ai_timeout'
    AI_HTTP_ERROR = 'ai_http_error'
    AI_ASPECT_RATIO_MISMATCH = 'ai_aspect_ratio_mismatch'
    AI_OUTPUT_TOO_SMALL = 'ai_output_too_small'
    AI_OUTPUT_CORRUPT = 'ai_output_corrupt'
    AI_OUTPUT_TOO_LARGE = 'ai_output_too_large'
    AI_REFERENCE_DUPLICATE = 'ai_reference_duplicate'
    SOURCE_UNDECODABLE = 'source_undecodable'
    SOURCE_TOO_SMALL = 'source_too_small'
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
    """Typed failure raised by AI generation; never fakes an output."""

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
    """Validated per-item and per-slot AI options for orchestration."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    generation_method: GenerationMethod = GenerationMethod.AI
    generation_methods: dict[int, GenerationMethod] = {}
    ai_mode: AIMode = AIMode.FULL_IMAGE
    ai_modes: dict[int, AIMode] = {}
    prompt_style: PromptStyle = PromptStyle.AUTO
    ai_model: str | None = None
    ai_models: dict[int, str] = {}
    reference_slots: list[int] | None = None
    target_aspect: str = DEFAULT_AI_ASPECT_RATIO
    prompt_model: str | None = None
    feedback: str | None = None
    slot_feedback: dict[int, str] = {}
    previous_prompt: str | None = None
    slot_previous_prompts: dict[int, str] = {}
    ai_generate_fn: Callable[..., Awaitable[bytes]] | None = None
    brief_fn: Callable[..., Awaitable[str]] | None = None


class AIGeneratedImageResult(BaseModel):
    """Metadata for one persisted AI-generated candidate JPEG."""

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
    jpeg_quality: int
    quality_downshifted: bool
    encode_attempts: int


def parse_prompt_style(value: PromptStyle | str | None) -> PromptStyle:
    if value is None:
        return PromptStyle.AUTO
    if isinstance(value, PromptStyle):
        return value
    cleaned = str(value).strip().lower()
    if cleaned == PromptStyle.AUTO.value:
        return PromptStyle.AUTO
    raise AIGenerationError(
        _R.INVALID_REQUEST,
        f'Invalid prompt_style {value!r}; expected auto',
    )


def parse_target_aspect(value: str | None) -> str:
    if value is None:
        return DEFAULT_AI_ASPECT_RATIO
    cleaned = str(value).strip()
    if cleaned in VALID_TARGET_ASPECTS:
        return cleaned
    raise AIGenerationError(
        _R.INVALID_REQUEST,
        f'Invalid target_aspect {value!r}; expected 3:4 or 1:1',
    )


def ai_candidate_filename(
    item_id: str,
    slot_index: int = 1,
    ext: str = 'jpg',
    *,
    target_aspect: str = DEFAULT_AI_ASPECT_RATIO,
) -> str:
    """Format AI candidate filename ``1_<itemId>_<n>[_1x1]_ai.jpg``."""
    try:
        base = candidate_filename(item_id, slot_index, ext=ext)
    except GenerationError as exc:
        raise AIGenerationError(
            _R.INVALID_REQUEST, exc.detail, slot_index=slot_index
        ) from exc
    aspect = parse_target_aspect(target_aspect)
    tag = '_1x1_ai' if aspect == '1:1' else '_ai'
    stem, dot, suffix = base.rpartition('.')
    if not dot:
        return f'{base}{tag}'
    return f'{stem}{tag}.{suffix}'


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
        return GenerationMethod.AI
    if isinstance(value, GenerationMethod):
        return value
    cleaned = str(value).strip().lower()
    if cleaned == GenerationMethod.AI.value:
        return GenerationMethod.AI
    raise AIGenerationError(
        _R.INVALID_REQUEST,
        f'Invalid generation_method {value!r}; expected ai',
    )


def parse_ai_mode(value: AIMode | str | None) -> AIMode:
    if value is None:
        return AIMode.FULL_IMAGE
    if isinstance(value, AIMode):
        return value
    cleaned = str(value).strip().lower()
    if cleaned == AIMode.FULL_IMAGE.value:
        return AIMode.FULL_IMAGE
    raise AIGenerationError(
        _R.INVALID_REQUEST,
        f'Invalid ai_mode {value!r}; expected full_image',
    )


def build_slot_options(
    *,
    generation_method: GenerationMethod | str | None = None,
    generation_methods: Mapping[str | int, GenerationMethod | str]
    | None = None,
    ai_mode: AIMode | str | None = None,
    ai_modes: Mapping[str | int, AIMode | str] | None = None,
    ai_model: str | None = None,
    ai_models: Mapping[str | int, str] | None = None,
    reference_slots: list[int] | None = None,
    target_aspect: str | None = None,
    prompt_style: PromptStyle | str | None = None,
    prompt_model: str | None = None,
    feedback: str | None = None,
    slot_feedback: dict[int, str] = {},
    previous_prompt: str | None = None,
    slot_previous_prompts: dict[int, str] = {},
    ai_generate_fn: Callable[..., Awaitable[bytes]] | None = None,
    brief_fn: Callable[..., Awaitable[str]] | None = None,
) -> SlotGenerationOptions:
    """Validate and pack per-item/per-slot pure-AI generation options."""
    resolved_aspect = parse_target_aspect(target_aspect)
    per_slot_methods = {
        parse_slot_key(k): parse_method(v)
        for k, v in (generation_methods or {}).items()
    }
    per_slot_modes = {
        parse_slot_key(k): parse_ai_mode(v) for k, v in (ai_modes or {}).items()
    }
    per_slot_models = {
        parse_slot_key(k): str(v).strip()
        for k, v in (ai_models or {}).items()
        if str(v).strip()
    }
    clean_model = (ai_model or '').strip() or None
    parsed_method = parse_method(generation_method)
    cleaned_refs: list[int] | None = None
    if reference_slots is not None:
        cleaned_refs = [parse_slot_key(slot) for slot in reference_slots]
    return SlotGenerationOptions(
        generation_method=parsed_method,
        generation_methods=per_slot_methods,
        ai_mode=parse_ai_mode(ai_mode),
        ai_modes=per_slot_modes,
        ai_model=clean_model,
        ai_models=per_slot_models,
        reference_slots=cleaned_refs,
        target_aspect=resolved_aspect,
        prompt_style=parse_prompt_style(prompt_style),
        prompt_model=(prompt_model or '').strip() or None,
        feedback=(feedback or '').strip() or None,
        slot_feedback={
            parse_slot_key(slot): str(note).strip()
            for slot, note in slot_feedback.items()
            if str(note).strip()
        },
        previous_prompt=(previous_prompt or '').strip() or None,
        slot_previous_prompts={
            parse_slot_key(slot): str(text).strip()
            for slot, text in slot_previous_prompts.items()
            if str(text).strip()
        },
        ai_generate_fn=ai_generate_fn,
        brief_fn=brief_fn,
    )


def extract_generation_request_kwargs(body: Any) -> dict[str, Any]:
    """Extract explicit AI/per-slot kwargs from GenerateRequest/RetryRequest."""
    if body is None:
        return {}
    out: dict[str, Any] = {}
    for field in (
        'generation_method',
        'generation_methods',
        'ai_mode',
        'ai_modes',
        'ai_model',
        'reference_slots',
        'target_aspect',
        'prompt_style',
        'prompt_model',
        'feedback',
        'slot_feedback',
    ):
        val = getattr(body, field, None)
        if val is not None:
            out[field] = val
    return out


def requested_method_for_slot(
    slot_index: int, opts: SlotGenerationOptions | None
) -> GenerationMethod:
    """Return the generation method for *slot_index* (always AI)."""
    if opts is None:
        return GenerationMethod.AI
    if slot_index in opts.generation_methods:
        return opts.generation_methods[slot_index]
    return opts.generation_method


def requested_model_for_slot(
    slot_index: int, opts: SlotGenerationOptions | None
) -> str | None:
    """Return explicit per-slot or item-level AI model, or None for default."""
    if opts is None:
        return None
    if slot_index in opts.ai_models:
        return opts.ai_models[slot_index]
    return opts.ai_model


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


def compute_ai_risk(
    text_analysis: TextDensityAnalysis,
    ai_mode: AIMode = AIMode.FULL_IMAGE,
) -> str:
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
    """Resolve effective AI method and advisory risk tags for *slot_index*."""
    req_method = requested_method_for_slot(slot_index, opts)
    ai_mode = (
        opts.ai_modes.get(slot_index, opts.ai_mode)
        if opts is not None
        else AIMode.FULL_IMAGE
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
    ai_mode: AIMode | None = AIMode.FULL_IMAGE,
    prompt_style: PromptStyle = PromptStyle.AUTO,
    risk: str = RISK_NONE,
    raw_ai_size: tuple[int, int] | None = None,
    output_size: tuple[int, int] | None = None,
    feedback: str | None = None,
    prompt: str | None = None,
) -> str:
    """Serialize transparent, inspectable generation provenance as JSON."""
    payload: dict[str, Any] = {
        'generation_method': generation_method.value,
        'requested_method': requested_method.value,
        'model': model,
        'aspect_ratio': aspect_ratio,
        'prompt_style': prompt_style.value,
        'risk': risk,
    }
    if ai_mode is not None:
        payload['ai_mode'] = ai_mode.value
    if raw_ai_size is not None:
        payload['raw_ai_size'] = list(raw_ai_size)
    if output_size is not None:
        payload['output_size'] = list(output_size)
    if text_analysis is not None:
        payload['text_analysis'] = text_analysis.model_dump(mode='json')
    clean_feedback = (feedback or '').strip()
    if clean_feedback:
        payload['revision_feedback'] = clean_feedback
    clean_prompt = (prompt or '').strip()
    if clean_prompt:
        payload['prompt'] = clean_prompt
    return json.dumps(payload, ensure_ascii=False)


# ---------------------------------------------------------------------------
# AUTO brief: a vision model reads the original and writes the image-edit brief.
# ---------------------------------------------------------------------------

COMPLEMENTARY_BRIEF_INSTRUCTION = (
    'You are writing a brief for a new {aspect_desc} Taobao main image '
    'that complements the existing product photos.\n'
    'Step 1: inspect every attached reference image for the physical product '
    'details, including shape, count, color and shades, material, and the '
    'brand or labels printed on its packaging.\n'
    'Step 2: design a BRAND-NEW, distinct complementary camera angle, '
    'arrangement, and clean studio or tabletop showcase composition that '
    'clearly differs from every attached reference image.\n'
    "Step 3: do not clone Reference #1's exact pose, hands or models, "
    'split collage layout, or floating marketing text placement. Keep the '
    'exact physical unit count consistent with the product shown in the '
    'references (do not duplicate a single product into two separate units). '
    'Synthesize '
    'the product accurately into one unified, clean, compliant commercial '
    'shot, and never invent prices, QR codes, or fake badges.\n'
    'Rules for the brief:\n'
    '- English, 2 to 4 sentences, plain prose.\n'
    '- Reply with the brief only. No preamble, no quotes, no JSON, no '
    'markdown.'
)

AUTO_BRIEF_INSTRUCTION = (
    'You are writing an image-editing brief for a product photo that must '
    'become a 3:4 Taobao main image.\n'
    'Step 1: describe what you actually see — the product, and every piece '
    'of text, label, badge or selling point printed in the image.\n'
    'Step 2: decide how to recompose it naturally into a full-bleed 3:4 frame '
    'without adding solid white borders, letterbox padding, or pasted frames. '
    'Say only what must change.\n'
    'Step 3: list what must survive, naming each element from step 1: the '
    'product (shape, colour, print, stitching, count) and all of its '
    'existing text — same wording, same position, same colour.\n'
    'Rules for the brief:\n'
    '- English, 2 to 4 sentences, plain prose.\n'
    "- Never ask to remove or rewrite existing text: it is the product's "
    'own copy. Forbid only NEW text, logos and watermarks.\n'
    '- If the image has no text at all, say nothing about text.\n'
    '- Reply with the brief only. No preamble, no quotes, no JSON, no '
    'markdown.\n'
    'Do not describe what to keep as "the product as it is" — name the '
    'parts, because an image model redraws from your words and will drop '
    'whatever you did not name.'
)
