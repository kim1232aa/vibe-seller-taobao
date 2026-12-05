"""Per-slot AI orchestration bridge, retry history memory, and review wiring."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field
import importlib
import inspect
import json
from pathlib import Path
import re
from typing import Any

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.main_3_4.ai_generator import (
    FATAL_AI_FAILURE_REASONS,
    RATIO_NONCOMPLIANT_GENERATION_MODELS,
    AIGeneratedImageResult,
    AIGenerationError,
    AIGenerationFailureReason,
    AIMode,
    GenerationMethod,
    PromptStyle,
    SlotGenerationOptions,
    build_slot_options,
    extract_generation_request_kwargs,
    generate_ai_3_4_image,
    requested_model_for_slot,
)
from app.main_3_4.slot_utils import (
    candidate_target_aspect,
    effective_slot_index,
)
from app.models.main_3_4 import Main34Candidate, Main34Item
from app.vision_gateways import split_gateway_model

_SLOT_PATH_RE = re.compile(r'_(\d+)(?:_ai)?\.[^.]+$')
_CONTEXT_ONLY_GENERATION_KEYS = frozenset({
    'feedback',
    'slot_feedback',
    'previous_prompt',
    'slot_previous_prompts',
})


@dataclass
class _AIRunContext:
    opts: SlotGenerationOptions
    item_title: str = ''
    produced_ai: dict[int, AIGeneratedImageResult] = field(default_factory=dict)
    ai_failures: dict[int, AIGenerationError] = field(default_factory=dict)


_ACTIVE_AI_CTX: ContextVar[_AIRunContext | None] = ContextVar(
    'main_3_4_active_ai_ctx', default=None
)


class AIOrchestrationResult(BaseModel):
    """Combined orchestration result plus typed per-slot AI outcomes/failures."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    result: Any
    ai_candidates: dict[int, AIGeneratedImageResult] = {}
    ai_failures: dict[int, AIGenerationError] = {}


def _orchestrator_module() -> Any:
    return importlib.import_module('app.main_3_4.orchestrator')


def _map_ai_reason_to_orchestration(
    orch: Any, reason: AIGenerationFailureReason
) -> Any:
    enum_cls = orch.OrchestrationFailureReason
    try:
        return enum_cls(reason.value)
    except ValueError:
        return enum_cls.GENERATION_FAILED


async def ai_slot(
    slot_index: int,
    raw_bytes: bytes,
    item_id: str,
    source_url: str,
    cfg: Any,
    *,
    source_index: int | None = None,
    extra_reference_bytes: Sequence[bytes] = (),
    extra_reference_urls: Sequence[str] = (),
    target_aspect: str | None = None,
) -> Any:
    """Execute pure-AI generation for *slot_index* using the active context."""
    ctx = _ACTIVE_AI_CTX.get()
    if ctx is None:
        ctx = _AIRunContext(
            opts=build_slot_options(ai_model=getattr(cfg, 'model', None) or None),
            item_title='',
        )

    orch = _orchestrator_module()
    resolved_src_idx = slot_index - 1 if source_index is None else source_index
    ai_mode = ctx.opts.ai_modes.get(slot_index, ctx.opts.ai_mode)
    ai_model = requested_model_for_slot(slot_index, ctx.opts)
    resolved_aspect = target_aspect or ctx.opts.target_aspect
    feedback = ctx.opts.slot_feedback.get(slot_index) or ctx.opts.feedback
    previous_prompt = (
        ctx.opts.slot_previous_prompts.get(slot_index)
        or ctx.opts.previous_prompt
    )
    try:
        ai_res = await generate_ai_3_4_image(
            raw_bytes,
            item_id,
            slot_index,
            title=ctx.item_title,
            output_dir=cfg.target_dir,
            staging_dir=cfg.staging_dir,
            model=ai_model,
            ai_mode=ai_mode,
            prompt_style=ctx.opts.prompt_style.value,
            prompt_model=ctx.opts.prompt_model,
            extra_reference_bytes=extra_reference_bytes,
            target_aspect=resolved_aspect,
            complementary_shot=resolved_src_idx != slot_index - 1,
            feedback=feedback,
            previous_prompt=previous_prompt,
            generate_image_fn=ctx.opts.ai_generate_fn,
            brief_fn=ctx.opts.brief_fn,
        )
    except AIGenerationError as exc:
        ctx.ai_failures[slot_index] = exc
        mapped = _map_ai_reason_to_orchestration(orch, exc.reason)
        if exc.reason in FATAL_AI_FAILURE_REASONS:
            raise orch.OrchestrationError(mapped, exc.detail, item_id=item_id)
        detail = (
            exc.detail
            if mapped.value == exc.reason.value
            else f'{exc.reason.value}: {exc.detail}'
        )
        return orch.SlotFailure(
            slot_index=slot_index,
            source_index=resolved_src_idx,
            source_url=source_url,
            reason=mapped,
            detail=detail,
        )

    ctx.produced_ai[slot_index] = ai_res
    all_refs = tuple([source_url, *extra_reference_urls])
    return orch.ProducedCandidate(
        slot_index=slot_index,
        source_index=resolved_src_idx,
        source_url=source_url,
        reference_urls=all_refs,
        target_aspect=ai_res.aspect_ratio,
        image_path=ai_res.output_path,
        filename=ai_res.filename,
        width=ai_res.width,
        height=ai_res.height,
        size_bytes=ai_res.size_bytes,
        method=GenerationMethod.AI.value,
        model_used=ai_res.model_used,
        reused_existing=False,
    )


async def _load_item_title(
    db: AsyncSession, store_id: str, item_id: str
) -> str:
    stmt = select(Main34Item.title).where(
        Main34Item.store_id == store_id,
        (Main34Item.id == item_id) | (Main34Item.item_id == item_id),
    )
    title = (await db.execute(stmt)).scalar_one_or_none()
    return title or ''


async def _persist_ai_candidate_fields(
    db: AsyncSession,
    result: Any,
    produced_ai: Mapping[int, AIGeneratedImageResult],
    *,
    slot_retry_counts: Mapping[int, int] | None = None,
) -> None:
    if not produced_ai or result is None:
        return
    candidates = getattr(result, 'candidates', ()) or ()
    updated: list[Main34Candidate] = []
    for prod in candidates:
        ai_res = produced_ai.get(prod.slot_index)
        if ai_res is None or not prod.candidate_id:
            continue
        cand = await db.get(Main34Candidate, prod.candidate_id)
        if cand is None:
            continue
        cand.model = ai_res.model_used
        cand.slot_index = prod.slot_index
        cand.target_aspect = ai_res.aspect_ratio
        cand.generation_method = GenerationMethod.AI.value
        cand.generation_note = ai_res.generation_note
        cand.risk = ai_res.risk
        if slot_retry_counts and prod.slot_index in slot_retry_counts:
            cand.retry_count = int(slot_retry_counts[prod.slot_index])
        updated.append(cand)
    if updated:
        await db.commit()
        for cand in updated:
            await db.refresh(cand)


async def generate_candidates_with_ai(
    db: AsyncSession,
    store_id: str,
    item_id: str,
    *,
    generation_method: GenerationMethod | str | None = None,
    generation_methods: Mapping[str | int, GenerationMethod | str]
    | None = None,
    ai_mode: AIMode | str | None = None,
    ai_modes: Mapping[str | int, AIMode | str] | None = None,
    prompt_style: str | None = None,
    prompt_model: str | None = None,
    ai_model: str | None = None,
    ai_models: Mapping[str | int, str] | None = None,
    feedback: str | None = None,
    slot_feedback: Mapping[str | int, str] | None = None,
    previous_prompt: str | None = None,
    slot_previous_prompts: Mapping[str | int, str] | None = None,
    ai_generate_fn: Callable[..., Awaitable[bytes]] | None = None,
    brief_fn: Callable[..., Awaitable[str]] | None = None,
    orchestrate_fn: Callable[..., Awaitable[Any]] | None = None,
    **orchestrator_kwargs: Any,
) -> AIOrchestrationResult:
    """Run ``orchestrator.generate_candidates_for_item`` with pure AI."""
    orch = _orchestrator_module()
    runner = orchestrate_fn or orch.generate_candidates_for_item
    parent_ctx = _ACTIVE_AI_CTX.get()
    resolved_feedback = (
        feedback
        if feedback is not None
        else (parent_ctx.opts.feedback if parent_ctx is not None else None)
    )
    resolved_slot_feedback = (
        dict(slot_feedback)
        if slot_feedback is not None
        else (
            dict(parent_ctx.opts.slot_feedback)
            if parent_ctx is not None
            else {}
        )
    )
    resolved_prev_prompt = (
        previous_prompt
        if previous_prompt is not None
        else (
            parent_ctx.opts.previous_prompt if parent_ctx is not None else None
        )
    )
    resolved_slot_prev_prompts = (
        dict(slot_previous_prompts)
        if slot_previous_prompts is not None
        else (
            dict(parent_ctx.opts.slot_previous_prompts)
            if parent_ctx is not None
            else {}
        )
    )
    try:
        opts = build_slot_options(
            generation_method=generation_method,
            generation_methods=generation_methods,
            ai_mode=ai_mode,
            ai_modes=ai_modes,
            ai_model=ai_model,
            ai_models=ai_models,
            prompt_style=prompt_style,
            prompt_model=prompt_model,
            feedback=resolved_feedback,
            slot_feedback=resolved_slot_feedback,
            previous_prompt=resolved_prev_prompt,
            slot_previous_prompts=resolved_slot_prev_prompts,
            ai_generate_fn=ai_generate_fn,
            brief_fn=brief_fn,
        )
    except AIGenerationError as exc:
        raise orch.OrchestrationError(
            _map_ai_reason_to_orchestration(orch, exc.reason),
            exc.detail,
            item_id=item_id,
        )

    title = await _load_item_title(db, store_id, item_id)
    ctx = _AIRunContext(opts=opts, item_title=title)
    token = _ACTIVE_AI_CTX.set(ctx)
    try:
        res = await runner(db, store_id, item_id, **orchestrator_kwargs)
    finally:
        _ACTIVE_AI_CTX.reset(token)

    await _persist_ai_candidate_fields(
        db,
        res,
        ctx.produced_ai,
        slot_retry_counts=orchestrator_kwargs.get('slot_retry_counts'),
    )
    return AIOrchestrationResult(
        result=res,
        ai_candidates=dict(ctx.produced_ai),
        ai_failures=dict(ctx.ai_failures),
    )


async def run_orchestrator_with_ai(
    orchestrate: Callable[..., Awaitable[Any]],
    db: AsyncSession,
    store_id: str,
    item_id: str,
    *,
    base_kwargs: Mapping[str, Any],
    optional_kwargs: Mapping[str, Any] | None = None,
    generation_kwargs: Mapping[str, Any] | None = None,
) -> Any:
    """Invoke *orchestrate* with scoped pure-AI context."""
    gen_kw = dict(generation_kwargs or {})
    orch = _orchestrator_module()
    try:
        opts = build_slot_options(**gen_kw)
    except AIGenerationError as exc:
        raise orch.OrchestrationError(
            _map_ai_reason_to_orchestration(orch, exc.reason),
            exc.detail,
            item_id=item_id,
        )

    call_kwargs: dict[str, Any] = dict(base_kwargs)
    try:
        sig = inspect.signature(orchestrate)
        accepts_kw = any(
            p.kind == inspect.Parameter.VAR_KEYWORD
            for p in sig.parameters.values()
        )
        for key, value in (optional_kwargs or {}).items():
            if key in sig.parameters or accepts_kw:
                call_kwargs[key] = value
        for key, value in gen_kw.items():
            if key in sig.parameters or (
                accepts_kw and key not in _CONTEXT_ONLY_GENERATION_KEYS
            ):
                call_kwargs[key] = value
    except (TypeError, ValueError):
        pass

    title = await _load_item_title(db, store_id, item_id)
    ctx = _AIRunContext(opts=opts, item_title=title)
    token = _ACTIVE_AI_CTX.set(ctx)
    try:
        res = await orchestrate(db, store_id, item_id, **call_kwargs)
    finally:
        _ACTIVE_AI_CTX.reset(token)

    await _persist_ai_candidate_fields(
        db,
        res,
        ctx.produced_ai,
        slot_retry_counts=(optional_kwargs or {}).get('slot_retry_counts'),
    )
    return res


def _parse_json_object(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str) or not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _append_unique(items: list[str], value: Any) -> None:
    text = str(value or '').strip()
    if text and text not in items:
        items.append(text)


def _candidate_feedback(candidate: Any) -> list[str]:
    parts: list[str] = []
    human = _parse_json_object(getattr(candidate, 'human_review', None))
    note = human.get('note')
    if isinstance(note, str) and note.strip():
        _append_unique(parts, note.strip())
    review = _parse_json_object(getattr(candidate, 'ai_review', None))
    if review.get('verdict') != 'reject':
        return parts
    for reason in review.get('reasons', ()):
        _append_unique(parts, reason)
    vision = review.get('vision')
    if isinstance(vision, dict):
        for key in (
            'reasons',
            'added_elements',
            'corrupted_original_text',
            'compliance_issues',
        ):
            for reason in vision.get(key, ()):
                _append_unique(parts, reason)
    return parts


def extract_slot_feedback_from_candidates(
    candidates: Sequence[Any],
    *,
    explicit_feedback: str | None = None,
    target_aspect: str | None = None,
) -> dict[int, str]:
    """Build concise per-slot feedback from the latest matching candidates."""
    latest: dict[tuple[int, str], Any] = {}
    for candidate in candidates:
        slot = parse_candidate_slot_index(candidate) or effective_slot_index(
            candidate
        )
        if slot is None:
            continue
        aspect = candidate_target_aspect(candidate)
        if target_aspect is not None and aspect != target_aspect:
            continue
        key = (slot, aspect)
        latest.pop(key, None)
        latest[key] = candidate

    feedback_by_slot: dict[int, list[str]] = {}
    explicit = (explicit_feedback or '').strip()
    for (slot, _aspect), candidate in latest.items():
        parts = [explicit] if explicit else []
        parts.extend(_candidate_feedback(candidate))
        if parts:
            feedback_by_slot[slot] = parts

    result: dict[int, str] = {}
    for slot, parts in feedback_by_slot.items():
        text = '; '.join(dict.fromkeys(parts))
        result[slot] = text[:500]
    return result


def extract_slot_previous_prompts(
    candidates: Sequence[Any],
    *,
    target_aspect: str | None = None,
) -> dict[int, str]:
    """Extract latest saved brief prompt per slot from ``generation_note``."""
    latest: dict[tuple[int, str], str] = {}
    for candidate in candidates:
        slot = parse_candidate_slot_index(candidate) or effective_slot_index(
            candidate
        )
        if slot is None:
            continue
        aspect = candidate_target_aspect(candidate)
        if target_aspect is not None and aspect != target_aspect:
            continue
        parsed = _parse_json_object(getattr(candidate, 'generation_note', None))
        prompt = parsed.get('prompt')
        if isinstance(prompt, str) and prompt.strip():
            latest[(slot, aspect)] = prompt.strip()[:1200]
    out: dict[int, str] = {}
    for (slot, _aspect), text in latest.items():
        out[slot] = text
    return out


def parse_candidate_slot_index(candidate: Any) -> int | None:
    """Read ``candidate.slot_index`` if set, else parse ``1_<id>_<n>(_ai)?``."""
    raw_slot = getattr(candidate, 'slot_index', None)
    if isinstance(raw_slot, int) and 1 <= raw_slot <= 5:
        return raw_slot
    name = Path(getattr(candidate, 'image_path', '') or '').name
    match = _SLOT_PATH_RE.search(name)
    if not match:
        return None
    slot = int(match.group(1))
    return slot if 1 <= slot <= 5 else None


def resolve_candidate_generation_method(candidate: Any) -> str:
    """Read ``candidate.generation_method`` when set, else infer from path."""
    val = getattr(candidate, 'generation_method', None)
    if isinstance(val, str) and val.strip():
        return val.strip().lower()
    image_path = getattr(candidate, 'image_path', '') or ''
    if Path(image_path).stem.endswith('_ai'):
        return GenerationMethod.AI.value
    return 'extend'


def _valid_inherited_model(candidate: Any) -> str:
    """Extract previously selected model if still usable for AI generation."""
    model = (getattr(candidate, 'model', '') or '').strip()
    raw = getattr(candidate, 'generation_note', None)
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except ValueError:
            parsed = None
        if isinstance(parsed, Mapping):
            selected = parsed.get('model')
            if isinstance(selected, str) and split_gateway_model(selected)[1] == model:
                model = selected.strip()
    if not model:
        return ''
    _, bare = split_gateway_model(model)
    if (
        model in RATIO_NONCOMPLIANT_GENERATION_MODELS
        or bare in RATIO_NONCOMPLIANT_GENERATION_MODELS
        or model == 'pillow'
    ):
        return ''
    return model


def infer_history_generation_kwargs(
    candidates: Sequence[Any],
) -> dict[str, Any]:
    """Derive per-slot AI generation settings from prior runs.

    Legacy ``'extend'`` rows are upgraded to pure AI (``'ai'`` /
    ``'full_image'`` / ``'auto'``).
    """
    latest_by_slot: dict[int, Any] = {}
    fallback_latest: Any = None
    for cand in candidates:
        fallback_latest = cand
        slot = parse_candidate_slot_index(cand)
        if slot is not None:
            latest_by_slot[slot] = cand

    if not latest_by_slot:
        if fallback_latest is None:
            return {}
        out: dict[str, Any] = {
            'generation_method': GenerationMethod.AI.value,
            'ai_mode': AIMode.FULL_IMAGE.value,
            'prompt_style': PromptStyle.AUTO.value,
        }
        model = _valid_inherited_model(fallback_latest)
        if model:
            out['ai_model'] = model
        return out

    methods: dict[str, str] = {}
    modes: dict[str, str] = {}
    models: dict[str, str] = {}
    for slot in sorted(latest_by_slot):
        cand = latest_by_slot[slot]
        methods[str(slot)] = GenerationMethod.AI.value
        modes[str(slot)] = AIMode.FULL_IMAGE.value
        model = _valid_inherited_model(cand)
        if model:
            models[str(slot)] = model

    out = {
        'generation_methods': methods,
        'ai_modes': modes,
        'prompt_style': PromptStyle.AUTO.value,
    }
    if models:
        out['ai_models'] = models
    return out


def merge_retry_generation_kwargs(
    body: Any,
    previous_candidates: Sequence[Any],
    *,
    target_aspect: str | None = None,
) -> dict[str, Any]:
    """Combine explicit retry overrides with each slot's inherited AI model."""
    explicit = extract_generation_request_kwargs(body)
    explicit_feedback = explicit.get('feedback')
    resolved_aspect = target_aspect or explicit.get('target_aspect')
    slot_feedback = extract_slot_feedback_from_candidates(
        previous_candidates,
        explicit_feedback=explicit_feedback,
        target_aspect=resolved_aspect,
    )
    if slot_feedback:
        explicit['slot_feedback'] = slot_feedback
    slot_prev_prompts = extract_slot_previous_prompts(
        previous_candidates, target_aspect=resolved_aspect
    )
    if slot_prev_prompts:
        explicit['slot_previous_prompts'] = slot_prev_prompts
    history = infer_history_generation_kwargs(previous_candidates)
    if not history:
        return explicit

    merged: dict[str, Any] = {
        'generation_method': explicit.get(
            'generation_method', GenerationMethod.AI.value
        ),
        'ai_mode': explicit.get('ai_mode', AIMode.FULL_IMAGE.value),
        'prompt_style': explicit.get('prompt_style', PromptStyle.AUTO.value),
    }
    if history.get('generation_methods'):
        merged['generation_methods'] = dict(history['generation_methods'])
    if history.get('ai_modes'):
        merged['ai_modes'] = dict(history['ai_modes'])

    for key in (
        'ai_model',
        'prompt_model',
        'reference_slots',
        'target_aspect',
    ):
        if key in explicit:
            merged[key] = explicit[key]
        elif key == 'ai_model':
            if 'ai_model' in history:
                merged['ai_model'] = history['ai_model']
            elif history.get('ai_models'):
                merged['ai_models'] = dict(history['ai_models'])

    if explicit_feedback:
        merged['feedback'] = explicit_feedback
    if slot_feedback:
        merged['slot_feedback'] = slot_feedback
    if slot_prev_prompts:
        merged['slot_previous_prompts'] = slot_prev_prompts
    return merged


async def resolve_retry_generation_kwargs(
    db: AsyncSession,
    workbench_item_id: str,
    body: Any = None,
) -> dict[str, Any]:
    """Load candidate history for *workbench_item_id* and merge retry kwargs."""
    rows = list(
        (
            await db.execute(
                select(Main34Candidate)
                .where(Main34Candidate.workbench_item_id == workbench_item_id)
                .order_by(Main34Candidate.created_at.asc())
            )
        ).scalars()
    )
    return merge_retry_generation_kwargs(body, rows)


def build_ai_review_kwargs(
    review_fn: Callable[..., Any], candidate: Any
) -> dict[str, Any]:
    """Pass slot/AI review kwargs when accepted by *review_fn*."""
    method = resolve_candidate_generation_method(candidate)
    desired: dict[str, Any] = {
        'slot_index': parse_candidate_slot_index(candidate),
        'generation_method': method,
        'strict_text_check': method == GenerationMethod.AI.value,
    }
    try:
        sig = inspect.signature(review_fn)
        accepts_kw = any(
            p.kind == inspect.Parameter.VAR_KEYWORD
            for p in sig.parameters.values()
        )
        return {
            k: v
            for k, v in desired.items()
            if k in sig.parameters or accepts_kw
        }
    except (TypeError, ValueError):
        return {}
