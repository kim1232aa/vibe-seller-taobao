"""Transport-free 3:4 main-image generation orchestrator.

Bridges ``Main34Item.source_images`` + per-slot Qianniu occupancy -> injected
fetcher -> deterministic zero-edit 3:4 generation -> ordered ``Main34Candidate``
persistence (per-slot durable commits) -> ``AI_REVIEWING`` state.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import datetime
from enum import StrEnum
import inspect
import json
from pathlib import Path
from typing import Any, NamedTuple, Protocol

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import VIBE_SELLER_DIR
from app.main_3_4.ai_orchestration import ai_slot
from app.main_3_4.generator import (
    MAX_MAIN_3_4_SLOTS,
    ExtensionMethod,
    GenerationError,
    GenerationFailureReason,
    candidate_filename,
    generate_main_3_4_image as generate_main_3_4_image,
)
from app.main_3_4.repository import (
    is_supported_store,
    parse_json_list,
    snapshot_from_records,
)
from app.main_3_4.slot_state import (
    build_reusable_candidates_by_slot,
    parse_slot_occupancy,
    plan_generation_slots,
    select_active_candidates_by_slot,
    select_primary_candidate,
)
from app.main_3_4.slot_utils import (
    clean_optional_task_id,
    effective_slot_index,
    ensure_dir_outside_repo,
    extract_extension_method_from_note,
    extract_source_url,
    format_extend_generation_note,
    generate_slot_from_bytes,
    probe_existing_candidate,
    resolve_now_iso,
    resolve_orchestrator_output_dir,
)
from app.main_3_4.state import (
    ItemStateSnapshot,
    StateTransitionError,
    WorkbenchItemStatus,
    start_generation,
    submit_for_ai_review,
    transition,
)
from app.models.main_3_4 import Main34Candidate, Main34Item
from app.models.store import Store

_PRE_GENERATION_STATUSES = frozenset({
    WorkbenchItemStatus.UNSCANNED,
    WorkbenchItemStatus.MISSING_3_4,
})
_RETRYABLE_STATUSES = frozenset({
    WorkbenchItemStatus.AI_REJECTED,
    WorkbenchItemStatus.HUMAN_REJECTED,
    WorkbenchItemStatus.SKIPPED,
})
_RESUME_MISSING_STATUSES = frozenset({
    WorkbenchItemStatus.AI_REVIEWING,
    WorkbenchItemStatus.PENDING_HUMAN_REVIEW,
})
_FATAL_GEN_REASONS = frozenset({
    GenerationFailureReason.OUTPUT_DIR_INSIDE_REPO,
    GenerationFailureReason.PILLOW_UNAVAILABLE,
    GenerationFailureReason.INVALID_REQUEST,
})


class OrchestrationFailureReason(StrEnum):
    """Typed rejection and failure codes for 3:4 orchestration."""

    ITEM_NOT_FOUND = 'item_not_found'
    UNSUPPORTED_STORE = 'unsupported_store'
    CONFLICT_STATE = 'conflict_state'
    FETCHER_NOT_CONFIGURED = 'fetcher_not_configured'
    INVALID_REQUEST = 'invalid_request'
    REQUESTED_COUNT_EXCEEDS_MAX = 'requested_count_exceeds_max'
    OUTPUT_DIR_INSIDE_REPO = 'output_dir_inside_repo'
    PILLOW_UNAVAILABLE = 'pillow_unavailable'
    NO_SOURCE_IMAGES = 'no_source_images'
    NO_USABLE_IMAGES = 'no_usable_images'
    INVALID_SOURCE_ENTRY = 'invalid_source_entry'
    FETCH_FAILED = 'fetch_failed'
    EMPTY_SOURCE_BYTES = 'empty_source_bytes'
    SOURCE_UNDECODABLE = 'source_undecodable'
    SOURCE_TOO_SMALL = 'source_too_small'
    SOURCE_NOT_SQUARE = 'source_not_square'
    OUTPUT_DIMENSIONS_INVALID = 'output_dimensions_invalid'
    OUTPUT_TOO_LARGE = 'output_too_large'
    GENERATION_FAILED = 'generation_failed'


_R = OrchestrationFailureReason


class SlotFailure(BaseModel):
    """Typed per-slot download or generation failure."""

    model_config = ConfigDict(frozen=True)

    slot_index: int
    source_index: int
    source_url: str | None = None
    reason: OrchestrationFailureReason
    detail: str


class ProducedCandidate(BaseModel):
    """Summary of one persisted 3:4 candidate derived from a 1:1 source."""

    model_config = ConfigDict(frozen=True)

    candidate_id: str = ''
    slot_index: int
    source_index: int
    source_url: str
    image_path: Path
    filename: str
    width: int
    height: int
    size_bytes: int
    method: ExtensionMethod | None = None
    switched_from: ExtensionMethod | None = None
    retry_count: int = 0
    model_used: None = None
    reused_existing: bool = False


class OrchestrationResult(BaseModel):
    """Ordered, honest result of orchestrating 3:4 candidates for one item."""

    model_config = ConfigDict(frozen=True)

    workbench_item_id: str
    store_id: str
    item_id: str
    status: WorkbenchItemStatus
    output_dir: Path
    source_count: int
    attempted_count: int
    produced_count: int
    partial_success: bool
    is_complete: bool
    candidates: tuple[ProducedCandidate, ...]
    failures: tuple[SlotFailure, ...] = ()
    failed_indices: tuple[int, ...] = ()
    failed_slots: tuple[int, ...] = ()
    last_error: str | None = None


class OrchestrationError(ValueError):
    """Typed orchestration failure carrying reason and per-slot details."""

    def __init__(
        self,
        reason: OrchestrationFailureReason,
        detail: str,
        *,
        item_id: str | None = None,
        status: WorkbenchItemStatus | None = None,
        failed_slots: Sequence[SlotFailure] = (),
    ) -> None:
        self.reason = reason
        self.detail = detail
        self.item_id = item_id
        self.status = status
        self.failed_slots = tuple(failed_slots)
        super().__init__(f'{reason.value}: {detail}')


class OrchestrationConflictError(OrchestrationError, StateTransitionError):
    """Raised when an item is already in AI_REVIEWING or a later state."""


class SourceImageFetcher(Protocol):
    """Injected transport-free fetcher returning raw source-image bytes."""

    async def fetch(self, url: str) -> bytes: ...


FetcherLike = SourceImageFetcher | Callable[[str], bytes | Awaitable[bytes]]
Clock = Callable[[], datetime | str]


class _RunConfig(NamedTuple):
    target_dir: Path
    staging_dir: Path | None
    now_iso: str
    task_id: str | None
    prompt_version: str
    model: str


def _map_gen_reason(
    reason: GenerationFailureReason,
) -> OrchestrationFailureReason:
    try:
        return OrchestrationFailureReason(reason.value)
    except ValueError:
        return _R.GENERATION_FAILED


def _slot_failure(
    slot: int, url: str | None, reason: OrchestrationFailureReason, detail: str
) -> SlotFailure:
    return SlotFailure(
        slot_index=slot,
        source_index=slot - 1,
        source_url=url,
        reason=reason,
        detail=detail,
    )


def _format_failures_error(
    prefix: str,
    *,
    produced: int,
    attempted: int,
    failures: Sequence[SlotFailure],
) -> str:
    details = '; '.join(
        f'slot {f.slot_index} (source[{f.source_index}]): '
        f'{f.reason.value}: {f.detail}'
        for f in failures
    )
    return f'{prefix} ({produced}/{attempted} produced): {details}'


async def _invoke_fetcher(fetcher: FetcherLike, url: str) -> bytes:
    fetch_attr = getattr(fetcher, 'fetch', None)
    if callable(fetch_attr):
        result = fetch_attr(url)
    elif callable(fetcher):
        result = fetcher(url)
    else:
        raise TypeError('fetcher must be callable or define fetch(url)')
    if inspect.isawaitable(result):
        result = await result
    if isinstance(result, (bytearray, memoryview)):
        return bytes(result)
    if not isinstance(result, bytes):
        raise TypeError(
            f'fetcher must return bytes, got {type(result).__name__}'
        )
    return result


def _enter_generation_snapshot(
    snap: ItemStateSnapshot,
    item_id: str,
    allow_retry: bool,
    automatic: bool,
    *,
    target_slots: Sequence[int] | None = None,
    resume_missing_slots: bool = False,
) -> ItemStateSnapshot:
    if snap.status == WorkbenchItemStatus.GENERATING:
        return snap
    if snap.status in _PRE_GENERATION_STATUSES:
        return start_generation(snap, automatic=automatic)
    if allow_retry and snap.status in _RETRYABLE_STATUSES:
        return start_generation(snap, automatic=automatic)
    if (
        allow_retry
        and not automatic
        and target_slots is not None
        and snap.status == WorkbenchItemStatus.PENDING_HUMAN_REVIEW
    ):
        return start_generation(snap, automatic=False)
    if (
        resume_missing_slots
        and not automatic
        and snap.status in _RESUME_MISSING_STATUSES
    ):
        return ItemStateSnapshot(
            status=WorkbenchItemStatus.GENERATING,
            auto_retry_count=snap.auto_retry_count,
            max_auto_retries=snap.max_auto_retries,
        )
    raise OrchestrationConflictError(
        _R.CONFLICT_STATE,
        f'Cannot generate candidates for item {item_id!r} in status '
        f'{snap.status.value!r}',
        item_id=item_id,
        status=snap.status,
    )


async def _persist_zero_usable_failure(
    db: AsyncSession,
    item: Main34Item,
    snap: ItemStateSnapshot,
    attempted_count: int,
    failures: Sequence[SlotFailure],
    reason: OrchestrationFailureReason,
    prefix: str,
    now_iso: str,
) -> None:
    detail = (
        _format_failures_error(
            prefix, produced=0, attempted=attempted_count, failures=failures
        )
        if failures
        else f'{prefix}: item {item.item_id!r} has 0 eligible slots to generate'
    )
    if snap.status in (
        WorkbenchItemStatus.MISSING_3_4,
        *_RETRYABLE_STATUSES,
        *_RESUME_MISSING_STATUSES,
    ):
        target_status = snap.status
    else:
        base = (
            snap
            if snap.status == WorkbenchItemStatus.GENERATING
            else start_generation(snap, automatic=False)
        )
        target_status = transition(base, WorkbenchItemStatus.MISSING_3_4).status
    item.status = target_status.value
    item.last_error = detail
    item.updated_at = now_iso
    await db.commit()
    await db.refresh(item)
    raise OrchestrationError(
        reason,
        detail,
        item_id=item.item_id,
        status=target_status,
        failed_slots=failures,
    )


async def _process_source_slot(
    slot_index: int,
    raw_entry: Any,
    item_id: str,
    cfg: _RunConfig,
    fetcher: FetcherLike,
    reusable_by_slot: Mapping[int, Main34Candidate],
    *,
    forced_method: ExtensionMethod | None,
    prev_method: ExtensionMethod | None,
    slot_retry_count: int,
) -> ProducedCandidate | SlotFailure:
    source_url = extract_source_url(raw_entry)
    if source_url is None:
        return _slot_failure(
            slot_index,
            None,
            _R.INVALID_SOURCE_ENTRY,
            'Source entry missing URL',
        )
    expected_name = candidate_filename(item_id, slot_index)
    expected_path = cfg.target_dir / expected_name
    expected_ref = json.dumps([source_url], ensure_ascii=False)
    existing = reusable_by_slot.get(slot_index)
    if (
        existing is not None
        and existing.reference_images == expected_ref
        and Path(existing.image_path) == expected_path
    ):
        probed = await asyncio.to_thread(
            probe_existing_candidate, expected_path
        )
        if probed is not None:
            w, h, size_bytes = probed
            return ProducedCandidate(
                candidate_id=existing.candidate_id,
                slot_index=slot_index,
                source_index=slot_index - 1,
                source_url=source_url,
                image_path=expected_path,
                filename=expected_name,
                width=w,
                height=h,
                size_bytes=size_bytes,
                method=extract_extension_method_from_note(
                    existing.generation_note
                ),
                retry_count=int(existing.retry_count or 0),
                reused_existing=True,
            )

    try:
        raw_bytes = await _invoke_fetcher(fetcher, source_url)
    except Exception as exc:
        detail = str(exc).strip() or type(exc).__name__
        return _slot_failure(slot_index, source_url, _R.FETCH_FAILED, detail)
    if not raw_bytes:
        return _slot_failure(
            slot_index,
            source_url,
            _R.EMPTY_SOURCE_BYTES,
            'Fetcher returned 0 bytes',
        )

    if out := await ai_slot(slot_index, raw_bytes, item_id, source_url, cfg):
        return out
    try:
        gen_res = await asyncio.to_thread(
            generate_slot_from_bytes,
            raw_bytes,
            item_id,
            slot_index,
            cfg.target_dir,
            cfg.staging_dir,
            forced_method,
        )
    except GenerationError as exc:
        mapped = _map_gen_reason(exc.reason)
        if exc.reason in _FATAL_GEN_REASONS:
            raise OrchestrationError(mapped, exc.detail, item_id=item_id)
        return _slot_failure(slot_index, source_url, mapped, exc.detail)

    switched = (
        prev_method
        if prev_method is not None and prev_method is not gen_res.method
        else None
    )
    return ProducedCandidate(
        slot_index=slot_index,
        source_index=slot_index - 1,
        source_url=source_url,
        image_path=gen_res.output_path,
        filename=gen_res.filename,
        width=gen_res.width,
        height=gen_res.height,
        size_bytes=gen_res.size_bytes,
        method=gen_res.method,
        switched_from=switched,
        retry_count=slot_retry_count,
    )


async def _load_context(
    db: AsyncSession,
    store_id: str,
    item_id: str,
    allow_retry: bool,
    automatic: bool,
    *,
    target_slots: Sequence[int] | None,
    resume_missing_slots: bool,
) -> tuple[
    Store | None,
    Main34Item,
    ItemStateSnapshot,
    ItemStateSnapshot,
    list[Main34Candidate],
]:
    store = await db.get(Store, store_id)
    if store is not None and not is_supported_store(store):
        raise OrchestrationError(
            _R.UNSUPPORTED_STORE,
            '3:4 main-image workbench is only supported for taobao or tmall stores',
            item_id=item_id,
        )
    item = (
        await db.execute(
            select(Main34Item).where(
                Main34Item.store_id == store_id,
                (Main34Item.id == item_id) | (Main34Item.item_id == item_id),
            )
        )
    ).scalar_one_or_none()
    if item is None:
        raise OrchestrationError(
            _R.ITEM_NOT_FOUND,
            f'Workbench item {item_id!r} not found for store {store_id!r}',
            item_id=item_id,
        )
    try:
        candidate_filename(item.item_id, 1)
    except GenerationError as exc:
        raise OrchestrationError(
            _map_gen_reason(exc.reason), exc.detail, item_id=item.item_id
        )
    all_rows = list(
        (
            await db.execute(
                select(Main34Candidate)
                .where(Main34Candidate.workbench_item_id == item.id)
                .order_by(Main34Candidate.created_at.asc())
            )
        ).scalars()
    )
    primary = select_primary_candidate(
        select_active_candidates_by_slot(all_rows)
    )
    snap = snapshot_from_records(item, primary)
    gen_snap = _enter_generation_snapshot(
        snap,
        item.item_id,
        allow_retry,
        automatic,
        target_slots=target_slots,
        resume_missing_slots=resume_missing_slots,
    )
    return store, item, snap, gen_snap, all_rows


async def _persist_one_slot_candidate(
    db: AsyncSession,
    item: Main34Item,
    prod: ProducedCandidate,
    reusable_by_slot: Mapping[int, Main34Candidate],
    cfg: _RunConfig,
) -> ProducedCandidate:
    existing = reusable_by_slot.get(prod.slot_index)
    if existing is not None and prod.reused_existing:
        if existing.slot_index is None:
            existing.slot_index = prod.slot_index
            await db.commit()
            await db.refresh(existing)
        return prod.model_copy(update={'candidate_id': existing.candidate_id})

    method = prod.method or ExtensionMethod.FLAT_GRADIENT
    note = format_extend_generation_note(
        method, switched_from=prod.switched_from, retry_count=prod.retry_count
    )
    cand = Main34Candidate(
        workbench_item_id=item.id,
        store_id=item.store_id,
        item_id=item.item_id,
        slot_index=prod.slot_index,
        task_id=cfg.task_id,
        image_path=str(prod.image_path),
        prompt_version=cfg.prompt_version,
        model=cfg.model,
        generation_method='extend',
        generation_note=note,
        risk='none',
        retry_count=prod.retry_count,
        reference_images=json.dumps([prod.source_url], ensure_ascii=False),
        created_at=cfg.now_iso,
    )
    db.add(cand)
    await db.commit()
    await db.refresh(cand)
    return prod.model_copy(update={'candidate_id': cand.candidate_id})


async def generate_candidates_for_item(
    db: AsyncSession,
    store_id: str,
    item_id: str,
    *,
    fetcher: FetcherLike | None = None,
    output_dir: str | Path | None = None,
    downloads_root: str | Path | None = None,
    store_slug: str | None = None,
    staging_dir: str | Path | None = None,
    clock: Clock | None = None,
    max_candidates: int = MAX_MAIN_3_4_SLOTS,
    allow_retry: bool = False,
    automatic: bool = False,
    task_id: str | None = None,
    prompt_version: str = 'v1',
    model: str = '',
    target_slots: Sequence[int] | None = None,
    slot_method_overrides: Mapping[int, ExtensionMethod] | None = None,
    slot_retry_counts: Mapping[int, int] | None = None,
    resume_missing_slots: bool = False,
) -> OrchestrationResult:
    """Orchestrate per-slot 1:1 fetch -> zero-edit 3:4 generation -> DB."""
    if fetcher is None:
        raise OrchestrationError(
            _R.FETCHER_NOT_CONFIGURED,
            'Injected source fetcher is required (direct network is disabled)',
            item_id=item_id,
        )
    if not 1 <= max_candidates <= MAX_MAIN_3_4_SLOTS:
        reason = (
            _R.INVALID_REQUEST
            if max_candidates < 1
            else _R.REQUESTED_COUNT_EXCEEDS_MAX
        )
        raise OrchestrationError(
            reason,
            f'max_candidates must be 1..{MAX_MAIN_3_4_SLOTS}; got {max_candidates}',
            item_id=item_id,
        )

    try:
        clean_task_id = clean_optional_task_id(task_id)
        now_iso = resolve_now_iso(clock)
    except ValueError as exc:
        raise OrchestrationError(_R.INVALID_REQUEST, str(exc), item_id=item_id)

    store, item, snap, gen_snap, all_rows = await _load_context(
        db,
        store_id,
        item_id,
        allow_retry,
        automatic,
        target_slots=target_slots,
        resume_missing_slots=resume_missing_slots,
    )
    try:
        target_dir = resolve_orchestrator_output_dir(
            output_dir,
            downloads_root,
            store_slug,
            store,
            store_id,
            clean_task_id,
            vibe_seller_dir=VIBE_SELLER_DIR,
        )
        safe_staging = (
            ensure_dir_outside_repo(Path(staging_dir)) if staging_dir else None
        )
    except PermissionError as exc:
        raise OrchestrationError(
            _R.OUTPUT_DIR_INSIDE_REPO, str(exc), item_id=item_id
        )
    except ValueError as exc:
        raise OrchestrationError(_R.INVALID_REQUEST, str(exc), item_id=item_id)

    cfg = _RunConfig(
        target_dir, safe_staging, now_iso, clean_task_id, prompt_version, model
    )
    raw_sources = parse_json_list(item.source_images)
    occupancy = parse_slot_occupancy(item.slot_occupancy)
    try:
        planned_slots = plan_generation_slots(
            raw_sources,
            occupancy,
            max_candidates=max_candidates,
            target_slots=target_slots,
        )
    except ValueError as exc:
        raise OrchestrationError(
            _R.INVALID_REQUEST, str(exc), item_id=item.item_id
        )
    reusable_by_slot, existing_unreviewed, unmatched = (
        build_reusable_candidates_by_slot(
            all_rows,
            set(planned_slots),
            allow_retry=allow_retry,
            target_slots=target_slots,
        )
    )
    if (
        planned_slots
        and not allow_retry
        and target_slots is None
        and unmatched >= MAX_MAIN_3_4_SLOTS
    ):
        raise OrchestrationConflictError(
            _R.CONFLICT_STATE,
            f'Item {item.item_id!r} already has {existing_unreviewed} '
            'unreviewed candidates',
            item_id=item.item_id,
            status=snap.status,
        )

    prev_active = {
        effective_slot_index(c): c
        for c in select_active_candidates_by_slot(all_rows)
        if effective_slot_index(c) is not None
    }
    productions: list[ProducedCandidate] = []
    failures: list[SlotFailure] = []
    new_budget = (
        MAX_MAIN_3_4_SLOTS
        if allow_retry or target_slots is not None
        else max(0, MAX_MAIN_3_4_SLOTS - existing_unreviewed)
    )

    for slot_index in planned_slots:
        if slot_index not in reusable_by_slot and new_budget <= 0:
            break
        raw_entry = raw_sources[slot_index - 1]
        prev_cand = prev_active.get(slot_index)
        prev_method = (
            extract_extension_method_from_note(prev_cand.generation_note)
            if prev_cand is not None
            else None
        )
        forced = (
            slot_method_overrides.get(slot_index)
            if slot_method_overrides
            else None
        )
        retry_num = (
            int(slot_retry_counts.get(slot_index, 0))
            if slot_retry_counts
            else (
                int(prev_cand.retry_count or 0) + (1 if automatic else 0)
                if allow_retry and prev_cand is not None
                else 0
            )
        )
        outcome = await _process_source_slot(
            slot_index,
            raw_entry,
            item.item_id,
            cfg,
            fetcher,
            reusable_by_slot,
            forced_method=forced,
            prev_method=prev_method,
            slot_retry_count=retry_num,
        )
        if isinstance(outcome, SlotFailure):
            failures.append(outcome)
        else:
            if slot_index not in reusable_by_slot:
                new_budget -= 1
            productions.append(
                await _persist_one_slot_candidate(
                    db, item, outcome, reusable_by_slot, cfg
                )
            )

    if not productions:
        reason = _R.NO_SOURCE_IMAGES if not raw_sources else _R.NO_USABLE_IMAGES
        prefix = 'no_source_images' if not raw_sources else 'no_usable_images'
        await _persist_zero_usable_failure(
            db,
            item,
            snap,
            len(planned_slots),
            failures,
            reason,
            prefix,
            now_iso,
        )

    review_snap = submit_for_ai_review(gen_snap)
    last_error = (
        _format_failures_error(
            'partial_generation',
            produced=len(productions),
            attempted=len(planned_slots),
            failures=failures,
        )
        if failures
        else None
    )
    item.status = review_snap.status.value
    item.auto_retry_count = review_snap.auto_retry_count
    item.last_error = last_error
    item.updated_at = cfg.now_iso
    await db.commit()
    await db.refresh(item)

    return OrchestrationResult(
        workbench_item_id=item.id,
        store_id=item.store_id,
        item_id=item.item_id,
        status=review_snap.status,
        output_dir=cfg.target_dir,
        source_count=len(raw_sources),
        attempted_count=len(planned_slots),
        produced_count=len(productions),
        partial_success=bool(failures),
        is_complete=not failures,
        candidates=tuple(productions),
        failures=tuple(failures),
        failed_indices=tuple(f.source_index for f in failures),
        failed_slots=tuple(f.slot_index for f in failures),
        last_error=last_error,
    )
