"""Shared multi-slot writeback data models, ordering, and manual fallback helpers.

Kept free of browser/driver imports so ``sucai_steps``, ``sucai_readback``,
``readback_slots``, ``writeback``, and ``sucai_transport`` share one set of
frozen domain types without circular imports.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
import inspect
import json
from pathlib import Path
import re
from typing import Any

from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from app.main_3_4.qianniu_spec import (
    DEFAULT_MANUAL_UPLOAD_URL,
    MAX_MAIN_3_4_SLOTS,
    candidate_filename,
)
from app.main_3_4.state import StateTransitionError
from app.taobao_publish.submit_contract import GateResolution

_SLOT_FILENAME_RE = re.compile(
    r'^1_.+_([1-5])(?:_[A-Za-z0-9_]+)?\.[A-Za-z0-9]+$', re.IGNORECASE
)
READBACK_UNLOCK_GATE_CODE = 'readback_unlock_confirmed'


class WritebackGateCode(StrEnum):
    """Recoverable gate reasons surfaced instead of faking a writeback."""

    UNVERIFIED_WRITEBACK_ROUTE = 'unverified_writeback_route'
    SESSION_UNAVAILABLE = 'session_unavailable'
    STORE_MISMATCH = 'store_mismatch'
    ITEM_MISMATCH = 'item_mismatch'
    ALREADY_HAS_3_4 = 'already_has_3_4'
    HUMAN_APPROVAL_REQUIRED = 'human_approval_required'
    PUBLISH_CONFIRMATION_REQUIRED = 'publish_confirmation_required'
    SECURITY_CHECK_REQUIRED = 'security_check_required'
    READBACK_MISMATCH_LOCKED = 'readback_mismatch_locked'
    READBACK_UNAVAILABLE = 'readback_unavailable'


class ReadbackStatus(StrEnum):
    """Explicit readback comparison outcome reported by the gate."""

    NOT_RUN = 'not_run'
    MATCHED = 'matched'
    MISMATCH = 'mismatch'


class WriteMode(StrEnum):
    """How writeback dispatched slots to the transport."""

    MANY = 'many'
    SEQUENTIAL_FALLBACK = 'sequential_fallback'
    READBACK_ONLY = 'readback_only'


class AutomaticReuploadForbiddenError(StateTransitionError):
    """Raised when an automatic re-upload is attempted after mismatch."""


@dataclass(frozen=True)
class WritebackGate:
    """Data-only recoverable gate mirroring submit_contract.RecoverableGate."""

    code: WritebackGateCode
    resolution: GateResolution = GateResolution.HUMAN_REQUIRED
    detail: str = ''
    download_path: str | None = None
    manual_upload_url: str | None = DEFAULT_MANUAL_UPLOAD_URL


class MeasuredSlotImage(BaseModel):
    """One ``img.image-item`` inside ``td[3]`` observed on scan or readback."""

    model_config = ConfigDict(frozen=True, populate_by_name=True)

    url: str = Field(validation_alias=AliasChoices('url', 'src'))
    width: int | None = None
    height: int | None = None
    image_id: str | None = None
    slot_index: int | None = None


class SlotOccupancyEntry(BaseModel):
    """One of the 5 ordered ``td[3]`` slots observed on Qianniu."""

    model_config = ConfigDict(frozen=True)

    slot_index: int
    occupied: bool
    url: str | None = None
    width: int | None = None
    height: int | None = None


class QianniuItemSnapshot(BaseModel):
    """DOM snapshot of an item's ``td[3]`` 3:4 slots on ``all_sucai``."""

    model_config = ConfigDict(frozen=True)

    store_name: str
    item_id: str
    title: str = ''
    images_3_4: tuple[MeasuredSlotImage, ...] = ()
    images_1_1: tuple[MeasuredSlotImage, ...] | None = None
    empty_slot_count: int | None = None
    reloaded: bool = False
    slot_occupancy: tuple[SlotOccupancyEntry, ...] = ()


class ExpectedSlotImage(BaseModel):
    """Per-slot identity expected after publish and full-page reload."""

    model_config = ConfigDict(frozen=True)

    slot_index: int
    expected_url: str | None = None
    expected_image_id: str | None = None
    candidate_id: str | None = None
    local_path: str | None = None
    target_aspect: str = '3:4'
    expected_pix: str | None = None


class SlotReadbackResult(BaseModel):
    """Structured per-slot verification outcome written into readback ledger."""

    model_config = ConfigDict(frozen=True)

    slot_index: int
    matched: bool
    target_aspect: str = '3:4'
    reason: str | None = None
    expected_url: str | None = None
    expected_image_id: str | None = None
    observed_url: str | None = None
    observed_image_id: str | None = None
    observed_width: int | None = None
    observed_height: int | None = None
    detail: str = ''


@dataclass(frozen=True)
class WritebackSlotTarget:
    """One confirmed candidate assigned to a target 3:4 slot (1..5)."""

    slot_index: int
    candidate_id: str
    image_path: str
    filename: str = ''
    source_index: int | None = None
    source_image_url: str | None = None
    slot_inferred: bool = False
    target_aspect: str = '3:4'


@dataclass(frozen=True)
class ReadbackLockState:
    """Fact-based readback lock derived from persisted Main34Writeback rows."""

    locked: bool = False
    manual_unlock_confirmed: bool = False
    locked_writeback_id: str | None = None
    unlocked_by: str | None = None
    unlocked_at: str | None = None
    unlock_note: str = ''


@dataclass(frozen=True)
class VerifiedSession:
    """Caller-owned seller session confirmed on a verified route."""

    store_id: str
    store_name: str
    is_logged_in: bool = False
    verified_route: str | None = None
    external: bool = False


@dataclass(frozen=True)
class WriteExecutionResult:
    """Result returned once by an injected verified writeback transport."""

    uploaded_url: str | None = None
    uploaded_image_id: str | None = None
    published: bool = True
    uploaded_slots: tuple[ExpectedSlotImage, ...] = ()


def parse_slot_index_from_filename(image_path: str) -> int | None:
    """Extract 1..5 slot index from ``1_<itemId>_<n>.<ext>`` filenames."""
    name = Path(image_path.strip()).name if image_path else ''
    match = _SLOT_FILENAME_RE.match(name)
    if match is None:
        return None
    return int(match.group(1))


def safe_slot_filename(
    item_id: str,
    slot_index: int,
    *,
    fallback_path: str = '',
    target_aspect: str = '3:4',
) -> str:
    """Name a slot download without colliding with the other aspect."""
    path = Path(fallback_path.replace('\\', '/'))
    if not 1 <= slot_index <= MAX_MAIN_3_4_SLOTS:
        return path.name or f'1_{item_id}_{slot_index}.jpg'
    ext = path.suffix.lower()
    if ext not in ('.jpg', '.jpeg', '.png', '.webp'):
        ext = 'jpg'
    return candidate_filename(item_id, slot_index, ext, target_aspect=target_aspect)


def resolve_ordered_targets(
    *,
    item_id: str,
    candidate_id: str,
    candidate_image_path: str,
    candidate_image_paths: Sequence[str] = (),
    slot_targets: Sequence[WritebackSlotTarget] = (),
) -> tuple[WritebackSlotTarget, ...]:
    """Resolve writeback targets in ascending ``slot_index`` order."""
    if slot_targets:
        normalized: list[WritebackSlotTarget] = []
        for target in slot_targets:
            fname = target.filename.strip() or safe_slot_filename(
                item_id, target.slot_index, fallback_path=target.image_path,
                target_aspect=target.target_aspect,
            )
            src_idx = (
                target.source_index
                if target.source_index is not None
                else target.slot_index
            )
            normalized.append(
                WritebackSlotTarget(
                    slot_index=target.slot_index,
                    candidate_id=target.candidate_id or candidate_id,
                    image_path=target.image_path,
                    filename=fname,
                    source_index=src_idx,
                    source_image_url=target.source_image_url,
                    slot_inferred=target.slot_inferred,
                    target_aspect=target.target_aspect,
                )
            )
        normalized.sort(
            key=lambda item: (
                item.slot_index,
                0 if item.target_aspect == '1:1' else 1,
            )
        )
        return tuple(normalized)

    raw_paths = [
        str(p).strip()
        for p in candidate_image_paths
        if p is not None and str(p).strip()
    ]
    if raw_paths:
        parsed_indices = [
            parse_slot_index_from_filename(path) for path in raw_paths
        ]
        all_unique_slots = all(
            idx is not None for idx in parsed_indices
        ) and len(set(parsed_indices)) == len(parsed_indices)
        if all_unique_slots:
            pairs = sorted(
                zip(parsed_indices, raw_paths, strict=True),
                key=lambda pair: pair[0] or 0,
            )
            return tuple(
                WritebackSlotTarget(
                    slot_index=slot_idx,
                    candidate_id=candidate_id,
                    image_path=path,
                    filename=safe_slot_filename(
                        item_id, slot_idx, fallback_path=path
                    ),
                    source_index=slot_idx,
                    slot_inferred=False,
                )
                for slot_idx, path in pairs
                if slot_idx is not None
            )
        return tuple(
            WritebackSlotTarget(
                slot_index=idx,
                candidate_id=candidate_id,
                image_path=path,
                filename=safe_slot_filename(item_id, idx, fallback_path=path),
                source_index=idx,
                slot_inferred=True,
            )
            for idx, path in enumerate(raw_paths, start=1)
        )

    single_path = candidate_image_path.strip()
    parsed_single = parse_slot_index_from_filename(single_path)
    slot_idx = parsed_single if parsed_single is not None else 1
    return (
        WritebackSlotTarget(
            slot_index=slot_idx,
            candidate_id=candidate_id,
            image_path=single_path,
            filename=safe_slot_filename(
                item_id, slot_idx, fallback_path=single_path
            ),
            source_index=slot_idx,
            slot_inferred=parsed_single is None,
        ),
    )


def format_manual_fallback_summary(
    item_id: str,
    targets: Sequence[WritebackSlotTarget],
) -> str:
    """Format concise human fallback banner listing slot count, filenames, sources."""
    if not targets:
        return ''
    parts: list[str] = []
    for target in targets:
        fname = target.filename or safe_slot_filename(
            item_id, target.slot_index, fallback_path=target.image_path,
            target_aspect=target.target_aspect,
        )
        src_num = (
            target.source_index
            if target.source_index is not None and target.source_index > 0
            else target.slot_index
        )
        parts.append(
            f'第{target.slot_index}格 {fname}（对应第{src_num}张原图）'
        )
    return f'本次需补 {len(targets)} 格：' + '、'.join(parts)


def append_manual_fallback(
    detail: str,
    item_id: str,
    targets: Sequence[WritebackSlotTarget],
) -> str:
    """Append manual fallback slot summary to gate detail without dropping evidence."""
    summary = format_manual_fallback_summary(item_id, targets)
    if not summary or summary in detail:
        return detail
    base = detail.strip()
    return f'{base} | {summary}' if base else summary


def build_error_per_slot(
    expected_slots: Sequence[ExpectedSlotImage],
    *,
    reason: str,
    detail_prefix: str,
) -> tuple[SlotReadbackResult, ...]:
    """Build explicit failed ``SlotReadbackResult`` rows for every expected slot."""
    return tuple(
        SlotReadbackResult(
            slot_index=exp.slot_index,
            matched=False,
            reason=reason,
            expected_url=exp.expected_url,
            expected_image_id=exp.expected_image_id,
            detail=f'Slot {exp.slot_index}: {detail_prefix}',
        )
        for exp in expected_slots
    )


@dataclass(frozen=True)
class TransportDispatchResult:
    """Normalized outcome of dispatching 1..5 slots to a writeback transport."""

    write_mode: str
    write_mode_detail: str | None
    expected_slots: tuple[ExpectedSlotImage, ...] = ()
    published: bool = True
    pre_stage_gate: WritebackGate | None = None
    pending_publish_gate: WritebackGate | None = None
    write_error: str | None = None
    preloaded_after: QianniuItemSnapshot | None = None


def _expected_from_detail_slots(
    targets: Sequence[WritebackSlotTarget],
    detail_slots: Sequence[Any],
    raw_result: Any,
) -> tuple[ExpectedSlotImage, ...]:
    if detail_slots and len(detail_slots) == len(targets):
        return tuple(
            ExpectedSlotImage(
                slot_index=target.slot_index,
                expected_url=getattr(slot, 'uploaded_url', None),
                expected_image_id=getattr(slot, 'uploaded_image_id', None),
                candidate_id=target.candidate_id,
                local_path=target.image_path,
            )
            for target, slot in zip(targets, detail_slots, strict=True)
        )
    if (
        isinstance(raw_result, (list, tuple))
        and raw_result
        and all(isinstance(r, WriteExecutionResult) for r in raw_result)
        and len(raw_result) == len(targets)
    ):
        return tuple(
            ExpectedSlotImage(
                slot_index=target.slot_index,
                expected_url=res.uploaded_url,
                expected_image_id=res.uploaded_image_id,
                candidate_id=target.candidate_id,
                local_path=target.image_path,
            )
            for target, res in zip(targets, raw_result, strict=True)
        )
    if isinstance(raw_result, WriteExecutionResult):
        if raw_result.uploaded_slots and len(raw_result.uploaded_slots) == len(
            targets
        ):
            return tuple(
                ExpectedSlotImage(
                    slot_index=target.slot_index,
                    expected_url=slot.expected_url,
                    expected_image_id=slot.expected_image_id,
                    candidate_id=slot.candidate_id or target.candidate_id,
                    local_path=slot.local_path or target.image_path,
                )
                for target, slot in zip(
                    targets, raw_result.uploaded_slots, strict=True
                )
            )
        if raw_result.uploaded_slots:
            return raw_result.uploaded_slots
        if len(targets) == 1:
            return (
                ExpectedSlotImage(
                    slot_index=targets[0].slot_index,
                    expected_url=raw_result.uploaded_url,
                    expected_image_id=raw_result.uploaded_image_id,
                    candidate_id=targets[0].candidate_id,
                    local_path=targets[0].image_path,
                ),
            )
        # Multi-slot scalar result without per-slot identities: never copy
        # slot 0's URL to sibling slots; missing identities fail closed as
        # ``identity_unknown`` during readback verification.
        return tuple(
            ExpectedSlotImage(
                slot_index=target.slot_index,
                expected_url=raw_result.uploaded_url if idx == 0 else None,
                expected_image_id=(
                    raw_result.uploaded_image_id if idx == 0 else None
                ),
                candidate_id=target.candidate_id,
                local_path=target.image_path,
            )
            for idx, target in enumerate(targets)
        )
    return tuple(
        ExpectedSlotImage(
            slot_index=target.slot_index,
            candidate_id=target.candidate_id,
            local_path=target.image_path,
        )
        for target in targets
    )


def _accepts_kwarg(fn: Callable[..., Any], name: str) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    return name in sig.parameters or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
    )


async def dispatch_many_transport(
    many_fn: Callable[..., Awaitable[Any]],
    *,
    store_id: str,
    item_id: str,
    session: VerifiedSession,
    targets: Sequence[WritebackSlotTarget],
) -> TransportDispatchResult:
    """Invoke ``transport.write_main_3_4_many`` with ordered paths and slots."""
    ordered_paths = [t.image_path for t in targets]
    ordered_slots = [t.slot_index for t in targets]
    kwargs: dict[str, Any] = {}
    if _accepts_kwarg(many_fn, 'slot_indices'):
        kwargs['slot_indices'] = ordered_slots

    try:
        outcome = await many_fn(
            store_id, item_id, ordered_paths, session, **kwargs
        )
    except Exception as exc:
        return TransportDispatchResult(
            write_mode=WriteMode.MANY.value,
            write_mode_detail=None,
            expected_slots=_expected_from_detail_slots(targets, (), None),
            write_error=f'Writeback transport error: {exc}',
        )

    detail = getattr(outcome, 'detail', None)
    raw_result = getattr(outcome, 'result', outcome)
    detail_slots = tuple(getattr(detail, 'slots', ()) or ())
    detail_published = bool(getattr(detail, 'published', False))
    detail_readback = getattr(detail, 'readback', None)
    preloaded_after = (
        getattr(detail_readback, 'snapshot', None)
        if detail_readback is not None
        else None
    )
    expected_slots = _expected_from_detail_slots(
        targets, detail_slots, raw_result
    )

    if isinstance(raw_result, WritebackGate):
        if (
            detail_published
            or raw_result.code == WritebackGateCode.READBACK_MISMATCH_LOCKED
        ):
            return TransportDispatchResult(
                write_mode=WriteMode.MANY.value,
                write_mode_detail=None,
                expected_slots=expected_slots,
                published=True,
                write_error=raw_result.detail or 'Readback mismatch',
                preloaded_after=preloaded_after,
            )
        if (
            not detail_published
            and any(getattr(s, 'staged', False) for s in detail_slots)
            and raw_result.code
            == WritebackGateCode.PUBLISH_CONFIRMATION_REQUIRED
        ):
            return TransportDispatchResult(
                write_mode=WriteMode.MANY.value,
                write_mode_detail=None,
                expected_slots=expected_slots,
                published=False,
                pending_publish_gate=raw_result,
            )
        return TransportDispatchResult(
            write_mode=WriteMode.MANY.value,
            write_mode_detail=None,
            expected_slots=expected_slots,
            pre_stage_gate=raw_result,
        )

    if (
        isinstance(raw_result, (list, tuple))
        and raw_result
        and all(isinstance(r, WriteExecutionResult) for r in raw_result)
    ):
        return TransportDispatchResult(
            write_mode=WriteMode.MANY.value,
            write_mode_detail=None,
            expected_slots=expected_slots,
            published=all(r.published for r in raw_result),
            preloaded_after=preloaded_after,
        )

    if isinstance(raw_result, WriteExecutionResult):
        return TransportDispatchResult(
            write_mode=WriteMode.MANY.value,
            write_mode_detail=None,
            expected_slots=expected_slots,
            published=raw_result.published,
            preloaded_after=preloaded_after,
        )

    return TransportDispatchResult(
        write_mode=WriteMode.MANY.value,
        write_mode_detail=None,
        expected_slots=expected_slots,
        write_error='Writeback transport returned no execution result',
    )


def _remaining_placeholders(
    targets: Sequence[WritebackSlotTarget],
) -> list[ExpectedSlotImage]:
    return [
        ExpectedSlotImage(
            slot_index=t.slot_index,
            candidate_id=t.candidate_id,
            local_path=t.image_path,
        )
        for t in targets
    ]


async def dispatch_sequential_fallback(
    transport: Any,
    *,
    store_id: str,
    item_id: str,
    session: VerifiedSession,
    targets: Sequence[WritebackSlotTarget],
) -> TransportDispatchResult:
    """Fallback to ordered single-image ``write_main_3_4`` calls when no many API exists."""
    mode_detail = (
        f'Transport {type(transport).__name__} does not implement '
        'write_main_3_4_many; fell back to sequential per-slot write_main_3_4 '
        f'for {len(targets)} slot(s)'
    )
    collected: list[ExpectedSlotImage] = []
    all_published = True

    for idx, target in enumerate(targets):
        try:
            res = await transport.write_main_3_4(
                store_id, item_id, target.image_path, session
            )
        except Exception as exc:
            return TransportDispatchResult(
                write_mode=WriteMode.SEQUENTIAL_FALLBACK.value,
                write_mode_detail=mode_detail,
                expected_slots=tuple([
                    *collected,
                    *_remaining_placeholders(targets[idx:]),
                ]),
                write_error=(
                    f'Slot {target.slot_index} writeback transport error '
                    f'(sequential fallback): {exc}'
                ),
            )

        if isinstance(res, WritebackGate):
            if (
                res.code == WritebackGateCode.READBACK_MISMATCH_LOCKED
                or idx > 0
            ):
                return TransportDispatchResult(
                    write_mode=WriteMode.SEQUENTIAL_FALLBACK.value,
                    write_mode_detail=mode_detail,
                    expected_slots=tuple([
                        *collected,
                        *_remaining_placeholders(targets[idx:]),
                    ]),
                    write_error=res.detail or f'Slot {target.slot_index} gated',
                )
            return TransportDispatchResult(
                write_mode=WriteMode.SEQUENTIAL_FALLBACK.value,
                write_mode_detail=mode_detail,
                pre_stage_gate=res,
            )

        if isinstance(res, WriteExecutionResult):
            collected.append(
                ExpectedSlotImage(
                    slot_index=target.slot_index,
                    expected_url=res.uploaded_url,
                    expected_image_id=res.uploaded_image_id,
                    candidate_id=target.candidate_id,
                    local_path=target.image_path,
                )
            )
            all_published = all_published and res.published
            continue

        return TransportDispatchResult(
            write_mode=WriteMode.SEQUENTIAL_FALLBACK.value,
            write_mode_detail=mode_detail,
            expected_slots=tuple([
                *collected,
                *_remaining_placeholders(targets[idx:]),
            ]),
            write_error='Writeback transport returned no execution result',
        )

    return TransportDispatchResult(
        write_mode=WriteMode.SEQUENTIAL_FALLBACK.value,
        write_mode_detail=mode_detail,
        expected_slots=tuple(collected),
        published=all_published,
    )


def _parse_after_snapshot_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except (ValueError, TypeError):
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def evaluate_readback_lock(records: Sequence[Any]) -> ReadbackLockState:
    """Compute fact-based readback lock from persisted ``Main34Writeback`` rows.

    Orders records deterministically by ``(created_at, writeback_id)``. A
    ``readback_failed`` / ``readback_mismatch_locked`` record locks the scope
    until a subsequent ``done`` (MATCHED) record supersedes it. Pure gate rows
    (default ``auto_reupload_allowed=True``) never clear a lock. An explicit
    human ``readback_unlock_confirmed`` record sets ``manual_unlock_confirmed``
    while keeping ``locked=True`` so automatic re-upload stays forbidden until
    a verified MATCHED readback succeeds.
    """
    ordered = sorted(
        records,
        key=lambda r: (
            str(getattr(r, 'created_at', '') or ''),
            str(getattr(r, 'writeback_id', '') or ''),
        ),
    )
    locked = False
    manual_unlock = False
    locked_wb_id: str | None = None
    unlocked_by: str | None = None
    unlocked_at: str | None = None
    unlock_note = ''

    for row in ordered:
        status = str(getattr(row, 'status', '') or '')
        gate_code = str(getattr(row, 'gate_code', '') or '')
        wb_id = str(getattr(row, 'writeback_id', '') or '') or None

        if (
            status == 'readback_failed'
            or gate_code == WritebackGateCode.READBACK_MISMATCH_LOCKED.value
        ):
            locked = True
            manual_unlock = False
            locked_wb_id = wb_id
            unlocked_by = None
            unlocked_at = None
            unlock_note = ''
        elif status == 'done':
            locked = False
            manual_unlock = False
            locked_wb_id = None
            unlocked_by = None
            unlocked_at = None
            unlock_note = ''
        elif locked and gate_code == READBACK_UNLOCK_GATE_CODE:
            after = _parse_after_snapshot_dict(
                getattr(row, 'after_snapshot', None)
            )
            unlock_info = after.get('readback_unlock')
            actor = (
                str(unlock_info.get('unlocked_by') or '').strip()
                if isinstance(unlock_info, dict)
                else ''
            )
            if actor:
                manual_unlock = True
                unlocked_by = actor
                unlocked_at = str(
                    unlock_info.get('unlocked_at')
                    or getattr(row, 'created_at', '')
                    or ''
                )
                unlock_note = str(unlock_info.get('note') or '')

    return ReadbackLockState(
        locked=locked,
        manual_unlock_confirmed=manual_unlock,
        locked_writeback_id=locked_wb_id,
        unlocked_by=unlocked_by,
        unlocked_at=unlocked_at,
        unlock_note=unlock_note,
    )


def combine_readback_locks(*states: ReadbackLockState) -> ReadbackLockState:
    """Combine item-level and candidate-level lock states without short-circuiting."""
    locked_states = [st for st in states if st.locked]
    if not locked_states:
        return ReadbackLockState(locked=False)
    all_unlocked = all(st.manual_unlock_confirmed for st in locked_states)
    first = locked_states[0]
    return ReadbackLockState(
        locked=True,
        manual_unlock_confirmed=all_unlocked,
        locked_writeback_id=first.locked_writeback_id,
        unlocked_by=first.unlocked_by if all_unlocked else None,
        unlocked_at=first.unlocked_at if all_unlocked else None,
        unlock_note=first.unlock_note if all_unlocked else '',
    )
