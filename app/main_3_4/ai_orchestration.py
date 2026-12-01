"""Per-slot AI orchestration bridge, retry history memory, and review wiring.

Keeps ``app/main_3_4/orchestrator.py`` minimal (<= 800 lines, single call site)
and conflict-free with M34 by encapsulating:
- Scoped async ContextVar passing per-slot AI options into ``ai_slot(...)``.
- Honest per-slot AI error mapping to ``SlotFailure`` without modifying
  ``OrchestrationFailureReason`` or ``ProducedCandidate``.
- Post-orchestration persistence of AI model/method/note/risk on
  ``Main34Candidate`` records.
- Retry history inheritance so auto-retry after AI rejection and parameterless
  ``POST /retry`` preserve each slot's previous ``generation_method``,
  ``ai_mode``, and ``ai_model`` instead of silently switching to ``extend``.
"""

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
    AIGeneratedImageResult,
    AIGenerationError,
    AIGenerationFailureReason,
    AIMode,
    GenerationMethod,
    SlotGenerationOptions,
    build_slot_options,
    extract_generation_request_kwargs,
    generate_ai_3_4_image,
    parse_ai_mode,
    requested_method_for_slot,
    requested_model_for_slot,
)
from app.models.main_3_4 import Main34Candidate, Main34Item

_SLOT_PATH_RE = re.compile(r'_(\d+)(?:_ai)?\.[^.]+$')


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


def _has_any_ai_slot(opts: SlotGenerationOptions | None) -> bool:
    if opts is None:
        return False
    if opts.generation_method is GenerationMethod.AI:
        return True
    return any(
        m is GenerationMethod.AI for m in opts.generation_methods.values()
    )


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
    """Single-call-site hook invoked by ``orchestrator._process_source_slot``.

    Returns ``None`` when the active run does not request AI for *slot_index*,
    leaving deterministic border-extension untouched.
    """
    ctx = _ACTIVE_AI_CTX.get()
    if ctx is None:
        return None
    if (
        requested_method_for_slot(slot_index, ctx.opts)
        is not GenerationMethod.AI
    ):
        return None

    orch = _orchestrator_module()
    resolved_src_idx = slot_index - 1 if source_index is None else source_index
    ai_mode = ctx.opts.ai_modes.get(slot_index, ctx.opts.ai_mode)
    ai_model = requested_model_for_slot(slot_index, ctx.opts)
    resolved_aspect = target_aspect or ctx.opts.target_aspect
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
            generate_image_fn=ctx.opts.ai_generate_fn,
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
        method=None,
        model_used=None,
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
    ai_model: str | None = None,
    ai_models: Mapping[str | int, str] | None = None,
    ai_generate_fn: Callable[..., Awaitable[bytes]] | None = None,
    orchestrate_fn: Callable[..., Awaitable[Any]] | None = None,
    **orchestrator_kwargs: Any,
) -> AIOrchestrationResult:
    """Run ``orchestrator.generate_candidates_for_item`` with per-slot AI."""
    orch = _orchestrator_module()
    runner = orchestrate_fn or orch.generate_candidates_for_item
    try:
        opts = build_slot_options(
            generation_method=generation_method,
            generation_methods=generation_methods,
            ai_mode=ai_mode,
            ai_modes=ai_modes,
            ai_model=ai_model,
            ai_models=ai_models,
            prompt_style=prompt_style,
            ai_generate_fn=ai_generate_fn,
        )
    except AIGenerationError as exc:
        raise orch.OrchestrationError(
            _map_ai_reason_to_orchestration(orch, exc.reason),
            exc.detail,
            item_id=item_id,
        )

    if not _has_any_ai_slot(opts):
        res = await runner(db, store_id, item_id, **orchestrator_kwargs)
        return AIOrchestrationResult(result=res)

    assert opts is not None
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
    """Invoke *orchestrate* with scoped AI context and signature-safe forwarding."""
    gen_kw = dict(generation_kwargs or {})
    orch = _orchestrator_module()
    try:
        opts = build_slot_options(**gen_kw) if gen_kw else None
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
            if key in sig.parameters or accepts_kw:
                call_kwargs[key] = value
    except (TypeError, ValueError):
        pass

    if not _has_any_ai_slot(opts):
        return await orchestrate(db, store_id, item_id, **call_kwargs)

    assert opts is not None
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
    return GenerationMethod.EXTEND.value


def extract_candidate_ai_mode(candidate: Any) -> str | None:
    """Parse ``ai_mode`` from ``candidate.generation_note`` JSON when present."""
    raw = getattr(candidate, 'generation_note', None)
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        parsed = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(parsed, Mapping):
        return None
    mode_val = parsed.get('ai_mode')
    if not isinstance(mode_val, str) or not mode_val.strip():
        return None
    try:
        return parse_ai_mode(mode_val).value
    except AIGenerationError:
        return None


def infer_history_generation_kwargs(
    candidates: Sequence[Any],
) -> dict[str, Any]:
    """Derive per-slot generation_methods/ai_modes/ai_models from prior runs.

    Expects *candidates* ordered oldest-to-newest so each slot reflects its
    latest attempt. Returns empty dict when no prior slot used ``'ai'``.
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
        method = resolve_candidate_generation_method(fallback_latest)
        if method != GenerationMethod.AI.value:
            return {}
        out: dict[str, Any] = {'generation_method': GenerationMethod.AI.value}
        mode = extract_candidate_ai_mode(fallback_latest)
        if mode:
            out['ai_mode'] = mode
        model = (getattr(fallback_latest, 'model', '') or '').strip()
        # kie catalog ids carry no '/' (e.g. nano-banana-pro-2k); the stored
        # value is the model that actually produced the slot — inherit it.
        if model:
            out['ai_model'] = model
        return out

    methods: dict[str, str] = {}
    modes: dict[str, str] = {}
    models: dict[str, str] = {}
    any_ai = False
    for slot in sorted(latest_by_slot):
        cand = latest_by_slot[slot]
        method = resolve_candidate_generation_method(cand)
        methods[str(slot)] = method
        if method == GenerationMethod.AI.value:
            any_ai = True
            mode = extract_candidate_ai_mode(cand)
            if mode:
                modes[str(slot)] = mode
            model = (getattr(cand, 'model', '') or '').strip()
            # kie catalog ids carry no '/' (e.g. nano-banana-pro-2k).
            if model:
                models[str(slot)] = model

    if not any_ai:
        return {}
    out = {'generation_methods': methods}
    if modes:
        out['ai_modes'] = modes
    if models:
        out['ai_models'] = models
    return out


def merge_retry_generation_kwargs(
    body: Any,
    previous_candidates: Sequence[Any],
) -> dict[str, Any]:
    """Combine explicit retry overrides with each slot's prior generation mode.

    - Explicit ``generation_method`` / ``generation_methods`` always win.
    - When omitted, each slot preserves its previous ``generation_method``,
      ``ai_mode``, and ``ai_model`` rather than silently reverting to extend.
    - Slots with no history default to ``'extend'``.
    """
    explicit = extract_generation_request_kwargs(body)
    if 'generation_method' in explicit:
        return explicit

    history = infer_history_generation_kwargs(previous_candidates)
    if not history:
        return explicit

    merged: dict[str, Any] = {}
    if 'generation_method' in history:
        merged['generation_method'] = history['generation_method']
    merged_methods = dict(history.get('generation_methods') or {})
    merged_methods.update(explicit.get('generation_methods') or {})
    if merged_methods:
        merged['generation_methods'] = merged_methods

    if 'ai_mode' in explicit:
        merged['ai_mode'] = explicit['ai_mode']
    elif 'ai_mode' in history:
        merged['ai_mode'] = history['ai_mode']
    merged_modes = dict(history.get('ai_modes') or {})
    merged_modes.update(explicit.get('ai_modes') or {})
    if merged_modes:
        merged['ai_modes'] = merged_modes

    for key in (
        'ai_model',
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
    """Pass M34 slot/AI review kwargs when accepted by *review_fn*."""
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
