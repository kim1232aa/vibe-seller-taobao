"""Transport-free 3:4 main-image generation orchestrator.

Bridges ``Main34Item.source_images`` -> injected fetcher -> deterministic
``generate_main_3_4_image`` -> ordered ``Main34Candidate`` persistence ->
``AI_REVIEWING`` state, enforcing max 5 slots, 1:1-to-3:4 index parity,
honest partial-failure reporting, and idempotent/conflict guards.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime
from enum import StrEnum
import inspect
import json
from pathlib import Path
import tempfile
from typing import Any, NamedTuple, Protocol

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.browser.wrapper import (
    store_slug as derive_store_slug,
    validate_store_slug,
)
from app.config import VIBE_SELLER_DIR
from app.main_3_4.generator import (
    MAX_MAIN_3_4_SLOTS,
    TARGET_HEIGHT,
    TARGET_WIDTH,
    ExtensionMethod,
    GeneratedImageResult,
    GenerationError,
    GenerationFailureReason,
    candidate_filename,
    generate_main_3_4_image,
)
from app.main_3_4.repository import (
    is_supported_store,
    parse_json_list,
    snapshot_from_records,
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

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SKIP_TASK_NAMES = frozenset({'.claude', '.mcp.json', 'CLAUDE.md'})
_PRE_GENERATION_STATUSES = frozenset({
    WorkbenchItemStatus.UNSCANNED,
    WorkbenchItemStatus.MISSING_3_4,
})
_RETRYABLE_STATUSES = frozenset({
    WorkbenchItemStatus.AI_REJECTED,
    WorkbenchItemStatus.HUMAN_REJECTED,
    WorkbenchItemStatus.SKIPPED,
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


def _resolve_now_iso(clock: Clock | None) -> str:
    if clock is None:
        return datetime.now(UTC).isoformat()
    value = clock()
    if isinstance(value, datetime):
        dt = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
        return dt.isoformat()
    if isinstance(value, str) and value.strip():
        return value.strip()
    raise OrchestrationError(
        _R.INVALID_REQUEST,
        f'clock() must return datetime or ISO str; got {type(value).__name__}',
    )


def _ensure_outside_repo(target_dir: Path) -> Path:
    resolved, repo_resolved = target_dir.resolve(), _REPO_ROOT.resolve()
    if resolved == repo_resolved or resolved.is_relative_to(repo_resolved):
        raise OrchestrationError(
            _R.OUTPUT_DIR_INSIDE_REPO,
            f'Output dir must be outside repo ({resolved})',
        )
    return target_dir


def _validate_task_id(task_id: str | None) -> str | None:
    if task_id is None or not task_id.strip():
        return None
    tid = task_id.strip()
    if (
        any(tok in tid for tok in ('/', '\\', '..'))
        or tid.startswith('.')
        or tid in _SKIP_TASK_NAMES
    ):
        raise OrchestrationError(
            _R.INVALID_REQUEST, f'Invalid task_id: {task_id!r}'
        )
    return tid


def _resolve_output_dir(
    output_dir: str | Path | None,
    downloads_root: str | Path | None,
    store_slug: str | None,
    store: Store | None,
    store_id: str,
    task_id: str | None,
) -> Path:
    if output_dir is not None:
        return _ensure_outside_repo(Path(output_dir))
    if store_slug is not None:
        try:
            slug = validate_store_slug(store_slug)
        except ValueError as exc:
            raise OrchestrationError(_R.INVALID_REQUEST, str(exc)) from exc
    else:
        slug = (
            derive_store_slug(store.name, store.id)
            if store is not None
            else derive_store_slug(store_id, store_id)
        )
    if downloads_root is not None:
        return _ensure_outside_repo(Path(downloads_root) / slug)
    if task_id is not None:
        return _ensure_outside_repo(
            VIBE_SELLER_DIR / 'tasks' / task_id / 'main_3_4'
        )
    return _ensure_outside_repo(VIBE_SELLER_DIR / 'main_3_4' / slug)


def _extract_source_url(entry: Any) -> str | None:
    if isinstance(entry, str):
        return entry.strip() or None
    if isinstance(entry, dict):
        for key in ('url', 'src', 'picture_path', 'image_url'):
            raw = entry.get(key)
            if isinstance(raw, str) and raw.strip():
                return raw.strip()
    return None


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


def _probe_existing_candidate(image_path: Path) -> tuple[int, int, int] | None:
    """Return ``(width, height, size_bytes)`` when a valid 3:4 JPEG exists."""
    if not image_path.is_file() or image_path.stat().st_size <= 0:
        return None
    size_bytes = image_path.stat().st_size
    try:
        from PIL import Image  # noqa: PLC0415 -- lazy: Pillow is optional
    except ImportError:
        return (TARGET_WIDTH, TARGET_HEIGHT, size_bytes)
    try:
        with Image.open(image_path) as im:
            im.load()
            if (im.format or '').upper() != 'JPEG' or im.size != (
                TARGET_WIDTH,
                TARGET_HEIGHT,
            ):
                return None
            return (TARGET_WIDTH, TARGET_HEIGHT, size_bytes)
    except Exception:
        return None


def _generate_slot_from_bytes(
    raw_bytes: bytes,
    item_id: str,
    slot_index: int,
    output_dir: Path,
    staging_dir: Path | None,
) -> GeneratedImageResult:
    if staging_dir is not None:
        staging_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix='main34_src_', dir=staging_dir
    ) as tmp_dir:
        src_path = Path(tmp_dir) / f'slot_{slot_index}.img'
        src_path.write_bytes(raw_bytes)
        return generate_main_3_4_image(
            src_path, item_id, slot_index, output_dir=output_dir
        )


def _enter_generation_snapshot(
    snap: ItemStateSnapshot, item_id: str, allow_retry: bool, automatic: bool
) -> ItemStateSnapshot:
    if snap.status == WorkbenchItemStatus.GENERATING:
        return snap
    if snap.status in _PRE_GENERATION_STATUSES or (
        allow_retry and snap.status in _RETRYABLE_STATUSES
    ):
        return start_generation(snap, automatic=automatic)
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
        else f'{prefix}: item {item.item_id!r} has 0 source_images'
    )
    if snap.status == WorkbenchItemStatus.MISSING_3_4:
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


async def _load_active_unreviewed(
    db: AsyncSession, workbench_item_id: str, selected_filenames: set[str]
) -> tuple[dict[str, Main34Candidate], int, int]:
    stmt = (
        select(Main34Candidate)
        .where(Main34Candidate.workbench_item_id == workbench_item_id)
        .order_by(Main34Candidate.created_at.asc())
    )
    rows = list((await db.execute(stmt)).scalars())
    reviewed_times = [
        r.created_at
        for r in rows
        if r.ai_review is not None or r.human_review is not None
    ]
    latest_reviewed = max(reviewed_times) if reviewed_times else None
    unreviewed = [
        r
        for r in rows
        if r.ai_review is None
        and r.human_review is None
        and (latest_reviewed is None or r.created_at > latest_reviewed)
    ]
    by_filename: dict[str, Main34Candidate] = {}
    for row in unreviewed:
        by_filename.setdefault(Path(row.image_path).name, row)
    unmatched = sum(
        1
        for r in unreviewed
        if Path(r.image_path).name not in selected_filenames
    )
    return by_filename, len(unreviewed), unmatched


async def _process_source_slot(
    slot_index: int,
    raw_entry: Any,
    item_id: str,
    cfg: _RunConfig,
    fetcher: FetcherLike,
    existing_by_name: dict[str, Main34Candidate],
) -> ProducedCandidate | SlotFailure:
    source_url = _extract_source_url(raw_entry)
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
    existing = existing_by_name.get(expected_name)
    if (
        existing is not None
        and existing.reference_images == expected_ref
        and Path(existing.image_path) == expected_path
    ):
        probed = await asyncio.to_thread(
            _probe_existing_candidate, expected_path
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

    try:
        gen_res = await asyncio.to_thread(
            _generate_slot_from_bytes,
            raw_bytes,
            item_id,
            slot_index,
            cfg.target_dir,
            cfg.staging_dir,
        )
    except GenerationError as exc:
        mapped = _map_gen_reason(exc.reason)
        if exc.reason in _FATAL_GEN_REASONS:
            raise OrchestrationError(mapped, exc.detail, item_id=item_id)
        return _slot_failure(slot_index, source_url, mapped, exc.detail)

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
    )


async def _load_context(
    db: AsyncSession,
    store_id: str,
    item_id: str,
    allow_retry: bool,
    automatic: bool,
) -> tuple[Store | None, Main34Item, ItemStateSnapshot, ItemStateSnapshot]:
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
    latest = (
        await db.execute(
            select(Main34Candidate)
            .where(Main34Candidate.workbench_item_id == item.id)
            .order_by(Main34Candidate.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    snap = snapshot_from_records(item, latest)
    gen_snap = _enter_generation_snapshot(
        snap, item.item_id, allow_retry, automatic
    )
    return store, item, snap, gen_snap


async def _persist_batch_and_advance(
    db: AsyncSession,
    item: Main34Item,
    gen_snap: ItemStateSnapshot,
    productions: Sequence[ProducedCandidate],
    existing_by_name: dict[str, Main34Candidate],
    failures: Sequence[SlotFailure],
    cfg: _RunConfig,
    source_count: int,
    attempted_count: int,
) -> OrchestrationResult:
    persisted: list[Main34Candidate] = []
    for prod in productions:
        ref_json = json.dumps([prod.source_url], ensure_ascii=False)
        existing = existing_by_name.get(prod.filename)
        if existing is not None:
            if not prod.reused_existing:
                existing.image_path = str(prod.image_path)
                existing.reference_images = ref_json
                existing.task_id = cfg.task_id
                existing.prompt_version = cfg.prompt_version
                existing.model = cfg.model
            persisted.append(existing)
            continue
        cand = Main34Candidate(
            workbench_item_id=item.id,
            store_id=item.store_id,
            item_id=item.item_id,
            task_id=cfg.task_id,
            image_path=str(prod.image_path),
            prompt_version=cfg.prompt_version,
            model=cfg.model,
            reference_images=ref_json,
            created_at=cfg.now_iso,
        )
        db.add(cand)
        persisted.append(cand)

    review_snap = submit_for_ai_review(gen_snap)
    last_error = (
        _format_failures_error(
            'partial_generation',
            produced=len(productions),
            attempted=attempted_count,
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
    for cand in persisted:
        await db.refresh(cand)

    candidates_out = tuple(
        prod.model_copy(update={'candidate_id': cand.candidate_id})
        for prod, cand in zip(productions, persisted, strict=True)
    )
    return OrchestrationResult(
        workbench_item_id=item.id,
        store_id=item.store_id,
        item_id=item.item_id,
        status=review_snap.status,
        output_dir=cfg.target_dir,
        source_count=source_count,
        attempted_count=attempted_count,
        produced_count=len(candidates_out),
        partial_success=bool(failures),
        is_complete=not failures,
        candidates=candidates_out,
        failures=tuple(failures),
        failed_indices=tuple(f.source_index for f in failures),
        failed_slots=tuple(f.slot_index for f in failures),
        last_error=last_error,
    )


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
) -> OrchestrationResult:
    """Orchestrate 1:1 fetch -> deterministic 3:4 generation -> DB candidates."""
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

    clean_task_id = _validate_task_id(task_id)
    now_iso = _resolve_now_iso(clock)
    store, item, snap, gen_snap = await _load_context(
        db, store_id, item_id, allow_retry, automatic
    )
    cfg = _RunConfig(
        target_dir=_resolve_output_dir(
            output_dir,
            downloads_root,
            store_slug,
            store,
            store_id,
            clean_task_id,
        ),
        staging_dir=_ensure_outside_repo(Path(staging_dir))
        if staging_dir
        else None,
        now_iso=now_iso,
        task_id=clean_task_id,
        prompt_version=prompt_version,
        model=model,
    )

    raw_sources = parse_json_list(item.source_images)
    selected = raw_sources[:max_candidates]
    by_name: dict[str, Main34Candidate] = {}
    existing_unreviewed = 0
    if selected:
        selected_names = {
            candidate_filename(item.item_id, i)
            for i in range(1, len(selected) + 1)
        }
        by_name, existing_unreviewed, unmatched = await _load_active_unreviewed(
            db, item.id, selected_names
        )
        if unmatched >= MAX_MAIN_3_4_SLOTS:
            raise OrchestrationConflictError(
                _R.CONFLICT_STATE,
                f'Item {item.item_id!r} already has {existing_unreviewed} '
                'unreviewed candidates',
                item_id=item.item_id,
                status=snap.status,
            )

    productions: list[ProducedCandidate] = []
    failures: list[SlotFailure] = []
    new_budget = max(0, MAX_MAIN_3_4_SLOTS - existing_unreviewed)

    for slot_index, raw_entry in enumerate(selected, start=1):
        expected_name = candidate_filename(item.item_id, slot_index)
        if expected_name not in by_name and new_budget <= 0:
            break
        outcome = await _process_source_slot(
            slot_index, raw_entry, item.item_id, cfg, fetcher, by_name
        )
        if isinstance(outcome, SlotFailure):
            failures.append(outcome)
        else:
            if expected_name not in by_name:
                new_budget -= 1
            productions.append(outcome)

    if not productions:
        reason = _R.NO_SOURCE_IMAGES if not raw_sources else _R.NO_USABLE_IMAGES
        prefix = 'no_source_images' if not raw_sources else 'no_usable_images'
        await _persist_zero_usable_failure(
            db, item, snap, len(selected), failures, reason, prefix, now_iso
        )

    return await _persist_batch_and_advance(
        db,
        item,
        gen_snap,
        productions,
        by_name,
        failures,
        cfg,
        len(raw_sources),
        len(selected),
    )
