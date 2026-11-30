"""Typed writeback gate and mandatory post-reload readback verification.

Verified live route (路线已于 2026-11 实测):
- Page: ``https://myseller.taobao.com/home.htm/SellManage/all_sucai?current=1&pageSize=20``
- Container: ``#icestarkNode``
- Table rows: ``table tbody tr`` with 5 ``td`` cells per row:
  - ``td[1]``: item title + ``ID:xxx``
  - ``td[2]``: 1:1 main images (``img.image-item``)
  - ``td[3]``: 3:4 main images (empty slot ``.image-empty``, filled ``img.image-item``)
  - ``td[4]``: row actions (``发布`` / ``商品装修``)
- Hard rule ``落位 ≠ 生效``: confirming inside the picker only mutates form
  state; inline ``发布`` -> ``提交主图修改 -> 确定`` -> **full page reload**
  and per-slot readback must pass before marking an item ``done``.

This module stays transport-agnostic: no browser code runs here, and when no
verified route + logged-in session + transport are injected, ``execute_writeback``
still fails closed with ``GateResolution.HUMAN_REQUIRED``.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from app.main_3_4.qianniu_spec import (
    ALL_SUCAI_ROUTE_SPEC as ALL_SUCAI_ROUTE_SPEC,
    DEFAULT_MANUAL_UPLOAD_URL as DEFAULT_MANUAL_UPLOAD_URL,
    VERIFIED_ALL_SUCAI_ROUTE as VERIFIED_ALL_SUCAI_ROUTE,
    VERIFIED_MODAL_MAX_BYTES as VERIFIED_MODAL_MAX_BYTES,
    VERIFIED_SELECTOR_IFRAME_ORIGIN as VERIFIED_SELECTOR_IFRAME_ORIGIN,
    VERIFIED_SELECTOR_IFRAME_PATH as VERIFIED_SELECTOR_IFRAME_PATH,
    AllSucaiRouteSpec as AllSucaiRouteSpec,
)
from app.main_3_4.readback_slots import (
    MultiSlotReadbackEvaluation as MultiSlotReadbackEvaluation,
    check_prewrite_slots,
    verify_readback_slots as verify_readback_slots,
)
from app.main_3_4.state import (
    HumanDecision,
    ItemStateSnapshot,
    ReadbackOutcome,
    StateTransitionError,
    WorkbenchItemStatus,
    WritebackStatus,
    apply_readback,
    begin_writeback,
    enter_readback,
    mark_pending_publish,
)
from app.main_3_4.writeback_slots import (
    AutomaticReuploadForbiddenError as AutomaticReuploadForbiddenError,
    ExpectedSlotImage as ExpectedSlotImage,
    MeasuredSlotImage as MeasuredSlotImage,
    QianniuItemSnapshot as QianniuItemSnapshot,
    ReadbackStatus as ReadbackStatus,
    SlotOccupancyEntry as SlotOccupancyEntry,
    SlotReadbackResult as SlotReadbackResult,
    VerifiedSession as VerifiedSession,
    WritebackGate as WritebackGate,
    WritebackGateCode as WritebackGateCode,
    WritebackSlotTarget as WritebackSlotTarget,
    WriteExecutionResult as WriteExecutionResult,
    WriteMode as WriteMode,
    append_manual_fallback,
    build_error_per_slot,
    dispatch_many_transport,
    dispatch_sequential_fallback,
    resolve_ordered_targets,
)
from app.taobao_publish.models import DEFAULT_ASPECT_TOLERANCE
from app.taobao_publish.submit_contract import GateResolution


class WritebackTransport(Protocol):
    """Injected Qianniu transport (see ``AllSucaiRouteSpec``)."""

    async def read_item_snapshot(
        self, store_id: str, item_id: str
    ) -> QianniuItemSnapshot: ...

    async def write_main_3_4(
        self,
        store_id: str,
        item_id: str,
        image_path: str,
        session: VerifiedSession,
    ) -> WriteExecutionResult | WritebackGate: ...


class AllSucaiWritebackTransport(WritebackTransport, Protocol):
    """Verified ``all_sucai`` transport with mandatory reload-and-readback."""

    async def reload_and_read_snapshot(
        self, store_id: str, item_id: str
    ) -> QianniuItemSnapshot: ...


SessionProvider = Callable[[str], Awaitable[VerifiedSession | None]]


class HttpWritebackExecutor(Protocol):
    async def execute(
        self,
        request: WritebackRequest,
        contract: WritebackContract,
        targets: Sequence[WritebackSlotTarget],
    ) -> WritebackOutcome: ...


@dataclass(frozen=True)
class WritebackContract:
    """Injected route + session + transport; defaults fail closed."""

    transport: WritebackTransport | None = None
    verified_route: str | None = None
    session_provider: SessionProvider | None = None
    manual_upload_url: str = DEFAULT_MANUAL_UPLOAD_URL
    aspect_tolerance: float = DEFAULT_ASPECT_TOLERANCE
    _readback_locked_items: set[tuple[str, str]] = field(
        default_factory=set, repr=False, compare=False, hash=False
    )
    channel: str = 'http'
    http_transport: HttpWritebackExecutor | None = None


@dataclass(frozen=True)
class WritebackRequest:
    """Inputs for executing or gating an item's 1..5 slot 3:4 writeback."""

    store_id: str
    store_name: str
    item_id: str
    candidate_id: str
    candidate_image_path: str
    state: ItemStateSnapshot
    automatic: bool = False
    auto_reupload_allowed: bool = True
    readback_locked: bool = False
    manual_unlock_confirmed: bool = False
    candidate_image_paths: tuple[str, ...] = ()
    slot_targets: tuple[WritebackSlotTarget, ...] = ()
    recorded_slot_occupancy: tuple[SlotOccupancyEntry, ...] | None = None
    recorded_occupancy_missing: bool = False

    def __post_init__(self) -> None:
        for attr in (
            'candidate_image_paths',
            'slot_targets',
            'recorded_slot_occupancy',
        ):
            val = getattr(self, attr)
            if val is not None and not isinstance(val, tuple):
                object.__setattr__(self, attr, tuple(val))


@dataclass(frozen=True)
class WritebackOutcome:
    """Typed result of writeback or readback evaluation."""

    resolution: GateResolution
    item_status: WorkbenchItemStatus
    writeback_status: WritebackStatus
    readback_status: ReadbackStatus
    auto_reupload_allowed: bool = True
    before_snapshot: QianniuItemSnapshot | None = None
    after_snapshot: QianniuItemSnapshot | None = None
    expected_url: str | None = None
    expected_image_id: str | None = None
    expected_slots: tuple[ExpectedSlotImage, ...] = ()
    per_slot: tuple[SlotReadbackResult, ...] = ()
    write_mode: str | None = None
    write_mode_detail: str | None = None
    occupancy_note: str | None = None
    gate: WritebackGate | None = None
    error: str | None = None
    state: ItemStateSnapshot | None = field(default=None, repr=False)


def _human_gate(
    code: WritebackGateCode,
    detail: str,
    request: WritebackRequest,
    contract: WritebackContract,
    targets: Sequence[WritebackSlotTarget] = (),
) -> WritebackGate:
    enriched = append_manual_fallback(detail, request.item_id, targets)
    download_path = (
        targets[0].image_path if targets else request.candidate_image_path
    )
    return WritebackGate(
        code=code,
        resolution=GateResolution.HUMAN_REQUIRED,
        detail=enriched,
        download_path=download_path,
        manual_upload_url=contract.manual_upload_url,
    )


def _enrich_transport_gate(
    gate: WritebackGate,
    request: WritebackRequest,
    targets: Sequence[WritebackSlotTarget],
) -> WritebackGate:
    enriched = append_manual_fallback(gate.detail, request.item_id, targets)
    if enriched == gate.detail:
        return gate
    return WritebackGate(
        code=gate.code,
        resolution=gate.resolution,
        detail=enriched,
        download_path=gate.download_path or request.candidate_image_path,
        manual_upload_url=gate.manual_upload_url,
    )


def verify_readback_snapshot(
    snapshot: QianniuItemSnapshot | None,
    *,
    expected_item_id: str,
    expected_store_name: str | None = None,
    before_snapshot: QianniuItemSnapshot | None = None,
    expected_url: str | None = None,
    expected_image_id: str | None = None,
    expected_slots: Sequence[ExpectedSlotImage | dict[str, Any]] | None = None,
    require_reload: bool = True,
    tolerance: float = DEFAULT_ASPECT_TOLERANCE,
) -> tuple[ReadbackStatus, str | None]:
    """Verify ``td[3] img.image-item`` slot-by-slot after a full page reload."""
    evaluation = verify_readback_slots(
        snapshot,
        expected_item_id=expected_item_id,
        expected_store_name=expected_store_name,
        before_snapshot=before_snapshot,
        expected_url=expected_url,
        expected_image_id=expected_image_id,
        expected_slots=expected_slots,
        require_reload=require_reload,
        tolerance=tolerance,
    )
    return evaluation.status, evaluation.error


async def _read_after_reload(
    transport: WritebackTransport, store_id: str, item_id: str
) -> QianniuItemSnapshot:
    reloader = getattr(transport, 'reload_and_read_snapshot', None)
    if callable(reloader):
        return await reloader(store_id, item_id)
    reload_page = getattr(transport, 'reload_page', None)
    if callable(reload_page):
        await reload_page(store_id)
        snap = await transport.read_item_snapshot(store_id, item_id)
        return snap.model_copy(update={'reloaded': True})
    return await transport.read_item_snapshot(store_id, item_id)


def _pending_gate_outcome(
    request: WritebackRequest,
    gate: WritebackGate,
    *,
    before: QianniuItemSnapshot | None = None,
    write_mode: str | None = None,
    write_mode_detail: str | None = None,
    occupancy_note: str | None = None,
    keep_item_status: bool = False,
) -> WritebackOutcome:
    return WritebackOutcome(
        resolution=gate.resolution,
        item_status=(
            request.state.status
            if keep_item_status
            else WorkbenchItemStatus.PENDING_WRITEBACK
        ),
        writeback_status=WritebackStatus.PENDING_WRITEBACK,
        readback_status=ReadbackStatus.NOT_RUN,
        auto_reupload_allowed=request.auto_reupload_allowed,
        before_snapshot=before,
        write_mode=write_mode,
        write_mode_detail=write_mode_detail,
        occupancy_note=occupancy_note,
        gate=gate,
        error=gate.detail or None,
        state=request.state,
    )


async def _resolve_verified_session(
    request: WritebackRequest,
    contract: WritebackContract,
    targets: Sequence[WritebackSlotTarget],
) -> tuple[VerifiedSession | None, WritebackOutcome | None]:
    def _deny(
        code: WritebackGateCode, detail: str
    ) -> tuple[None, WritebackOutcome]:
        gate = _human_gate(code, detail, request, contract, targets)
        return None, _pending_gate_outcome(request, gate, keep_item_status=True)

    if (
        contract.channel != 'cdp'
        or contract.transport is None
        or not (contract.verified_route and contract.verified_route.strip())
    ):
        return _deny(
            WritebackGateCode.UNVERIFIED_WRITEBACK_ROUTE,
            'Qianniu writeback route is unverified; download candidate image '
            'and upload manually',
        )

    session = (
        await contract.session_provider(request.store_id)
        if contract.session_provider is not None
        else None
    )
    if (
        session is None
        or not session.is_logged_in
        or not session.verified_route
    ):
        return _deny(
            WritebackGateCode.SESSION_UNAVAILABLE,
            'Active verified seller session is required for writeback',
        )

    if (
        request.store_name
        and session.store_name
        and session.store_name != request.store_name
    ):
        return _deny(
            WritebackGateCode.STORE_MISMATCH,
            f'Bound store mismatch: expected {request.store_name}, '
            f'session has {session.store_name}',
        )
    return session, None


def _finalize_readback_outcome(
    request: WritebackRequest,
    contract: WritebackContract,
    targets: Sequence[WritebackSlotTarget],
    *,
    matched: bool,
    readback_state: ItemStateSnapshot,
    before: QianniuItemSnapshot | None,
    after: QianniuItemSnapshot | None,
    expected_url: str | None,
    expected_image_id: str | None,
    expected_slots: tuple[ExpectedSlotImage, ...],
    per_slot: tuple[SlotReadbackResult, ...],
    detail: str | None = None,
    write_mode: str | None = None,
    write_mode_detail: str | None = None,
    occupancy_note: str | None = None,
) -> WritebackOutcome:
    lock_key = (request.store_id, request.item_id)
    if matched:
        final_state = apply_readback(readback_state, ReadbackOutcome.MATCHED)
        contract._readback_locked_items.discard(lock_key)
        return WritebackOutcome(
            resolution=GateResolution.RESOLVED,
            item_status=final_state.status,
            writeback_status=WritebackStatus.DONE,
            readback_status=ReadbackStatus.MATCHED,
            auto_reupload_allowed=False,
            before_snapshot=before,
            after_snapshot=after,
            expected_url=expected_url,
            expected_image_id=expected_image_id,
            expected_slots=expected_slots,
            per_slot=per_slot,
            write_mode=write_mode,
            write_mode_detail=write_mode_detail,
            occupancy_note=occupancy_note,
            state=final_state,
        )
    err_detail = detail or 'Readback mismatch'
    final_state = apply_readback(readback_state, ReadbackOutcome.MISMATCH)
    contract._readback_locked_items.add(lock_key)
    gate = _human_gate(
        WritebackGateCode.READBACK_MISMATCH_LOCKED,
        err_detail,
        request,
        contract,
        targets,
    )
    return WritebackOutcome(
        resolution=GateResolution.HUMAN_REQUIRED,
        item_status=final_state.status,
        writeback_status=WritebackStatus.READBACK_FAILED,
        readback_status=ReadbackStatus.MISMATCH,
        auto_reupload_allowed=False,
        before_snapshot=before,
        after_snapshot=after,
        expected_url=expected_url,
        expected_image_id=expected_image_id,
        expected_slots=expected_slots,
        per_slot=per_slot,
        write_mode=write_mode,
        write_mode_detail=write_mode_detail,
        occupancy_note=occupancy_note,
        gate=gate,
        error=err_detail,
        state=final_state,
    )


async def execute_writeback(
    request: WritebackRequest,
    contract: WritebackContract | None = None,
) -> WritebackOutcome:
    """Execute 1..5 slot writeback through a verified gate, then reload and verify."""
    contract = contract or WritebackContract()
    fact_locked = any((
        request.readback_locked,
        (request.store_id, request.item_id) in contract._readback_locked_items,
        request.state.status == WorkbenchItemStatus.READBACK_FAILED,
        not request.auto_reupload_allowed,
    ))
    if fact_locked:
        if request.automatic:
            raise AutomaticReuploadForbiddenError(
                'Automatic re-upload is forbidden after readback mismatch'
            )
        if not request.manual_unlock_confirmed:
            raise AutomaticReuploadForbiddenError(
                'Item is locked after readback mismatch; explicit human '
                'readback-unlock and re-approval are required before manual '
                're-upload'
            )

    if request.state.human_decision != HumanDecision.APPROVE:
        raise StateTransitionError(
            'Writeback requires an explicit recorded human approval'
        )
    if request.state.status != WorkbenchItemStatus.PENDING_WRITEBACK:
        raise StateTransitionError(
            'Writeback requires item status pending_writeback; '
            f'got {request.state.status.value}'
        )

    targets = resolve_ordered_targets(
        item_id=request.item_id,
        candidate_id=request.candidate_id,
        candidate_image_path=request.candidate_image_path,
        candidate_image_paths=request.candidate_image_paths,
        slot_targets=request.slot_targets,
    )

    if contract.channel == 'http' and contract.http_transport is not None:
        return await contract.http_transport.execute(request, contract, targets)

    session, gate_outcome = await _resolve_verified_session(
        request, contract, targets
    )
    if gate_outcome is not None:
        return gate_outcome
    assert session is not None
    assert contract.transport is not None

    before = await contract.transport.read_item_snapshot(
        request.store_id, request.item_id
    )
    if before.item_id != request.item_id or (
        request.store_name
        and before.store_name
        and before.store_name != request.store_name
    ):
        gate = _human_gate(
            WritebackGateCode.ITEM_MISMATCH,
            f'Pre-write item check mismatch for {request.item_id} '
            f'(observed {before.item_id} on {before.store_name})',
            request,
            contract,
            targets,
        )
        return _pending_gate_outcome(request, gate, before=before)

    slot_check = check_prewrite_slots(
        before,
        targets,
        recorded_slot_occupancy=request.recorded_slot_occupancy,
        recorded_occupancy_missing=request.recorded_occupancy_missing,
    )
    if not slot_check.ok:
        assert slot_check.gate_code is not None
        gate = _human_gate(
            slot_check.gate_code,
            slot_check.detail or 'Pre-write slot check failed',
            request,
            contract,
            targets,
        )
        return _pending_gate_outcome(
            request,
            gate,
            before=before,
            occupancy_note=slot_check.occupancy_note,
        )
    if slot_check.resolved_targets:
        targets = slot_check.resolved_targets

    writing_state = begin_writeback(request.state)
    many_fn = getattr(contract.transport, 'write_main_3_4_many', None)
    if callable(many_fn):
        dispatch = await dispatch_many_transport(
            many_fn,
            store_id=request.store_id,
            item_id=request.item_id,
            session=session,
            targets=targets,
        )
    else:
        dispatch = await dispatch_sequential_fallback(
            contract.transport,
            store_id=request.store_id,
            item_id=request.item_id,
            session=session,
            targets=targets,
        )

    if dispatch.pre_stage_gate is not None:
        gate = _enrich_transport_gate(dispatch.pre_stage_gate, request, targets)
        return _pending_gate_outcome(
            request,
            gate,
            before=before,
            write_mode=dispatch.write_mode,
            write_mode_detail=dispatch.write_mode_detail,
            occupancy_note=slot_check.occupancy_note,
        )

    expected_slots = dispatch.expected_slots
    head = expected_slots[0] if expected_slots else None
    expected_url = head.expected_url if head else None
    expected_image_id = head.expected_image_id if head else None

    if not dispatch.published and dispatch.write_error is None:
        # Slotted in td[3] form state only; refreshing without inline
        # 发布 -> 提交主图修改 -> 确定 discards the change. Never mark done,
        # and never treat form state as reload readback (per_slot stays empty).
        pending_pub = mark_pending_publish(writing_state)
        base_detail = (
            dispatch.pending_publish_gate.detail
            if dispatch.pending_publish_gate is not None
            and dispatch.pending_publish_gate.detail
            else (
                'Image slotted in td[3] form state only; click inline 发布 '
                'and confirm 提交主图修改 to persist'
            )
        )
        gate = (
            _enrich_transport_gate(
                dispatch.pending_publish_gate, request, targets
            )
            if dispatch.pending_publish_gate is not None
            else _human_gate(
                WritebackGateCode.PUBLISH_CONFIRMATION_REQUIRED,
                base_detail,
                request,
                contract,
                targets,
            )
        )
        return WritebackOutcome(
            resolution=GateResolution.HUMAN_REQUIRED,
            item_status=pending_pub.status,
            writeback_status=WritebackStatus.PENDING_PUBLISH,
            readback_status=ReadbackStatus.NOT_RUN,
            auto_reupload_allowed=False,
            before_snapshot=before,
            expected_url=expected_url,
            expected_image_id=expected_image_id,
            expected_slots=expected_slots,
            per_slot=(),
            write_mode=dispatch.write_mode,
            write_mode_detail=dispatch.write_mode_detail,
            occupancy_note=slot_check.occupancy_note,
            gate=gate,
            error=gate.detail,
            state=pending_pub,
        )

    readback_state = enter_readback(writing_state)
    after: QianniuItemSnapshot | None = None
    if (
        dispatch.preloaded_after is not None
        and dispatch.preloaded_after.reloaded
    ):
        after = dispatch.preloaded_after
    else:
        try:
            after = await _read_after_reload(
                contract.transport, request.store_id, request.item_id
            )
        except Exception as exc:
            err = (
                dispatch.write_error
                or f'Readback failed after write attempt: {exc}'
            )
            return _finalize_readback_outcome(
                request,
                contract,
                targets,
                matched=False,
                readback_state=readback_state,
                detail=err,
                before=before,
                after=None,
                expected_url=expected_url,
                expected_image_id=expected_image_id,
                expected_slots=expected_slots,
                per_slot=build_error_per_slot(
                    expected_slots, reason='readback_error', detail_prefix=err
                ),
                write_mode=dispatch.write_mode,
                write_mode_detail=dispatch.write_mode_detail,
                occupancy_note=slot_check.occupancy_note,
            )

    evaluation = verify_readback_slots(
        after,
        expected_item_id=request.item_id,
        expected_store_name=request.store_name,
        before_snapshot=before,
        expected_slots=expected_slots,
        require_reload=True,
        tolerance=contract.aspect_tolerance,
    )
    matched = (
        evaluation.status == ReadbackStatus.MATCHED
        and dispatch.write_error is None
    )
    return _finalize_readback_outcome(
        request,
        contract,
        targets,
        matched=matched,
        readback_state=readback_state,
        detail=evaluation.error or dispatch.write_error or 'Readback mismatch',
        before=before,
        after=after,
        expected_url=expected_url,
        expected_image_id=expected_image_id,
        expected_slots=expected_slots,
        per_slot=evaluation.per_slot,
        write_mode=dispatch.write_mode,
        write_mode_detail=dispatch.write_mode_detail,
        occupancy_note=slot_check.occupancy_note,
    )


async def execute_readback(
    request: WritebackRequest,
    contract: WritebackContract | None = None,
    *,
    before_snapshot: QianniuItemSnapshot | None = None,
    expected_url: str | None = None,
    expected_image_id: str | None = None,
    expected_slots: Sequence[ExpectedSlotImage | dict[str, Any]] | None = None,
) -> WritebackOutcome:
    """Reload and re-read Qianniu ``td[3]`` slot-by-slot without re-uploading."""
    contract = contract or WritebackContract()
    if request.state.human_decision != HumanDecision.APPROVE:
        raise StateTransitionError(
            'Readback requires a prior human-approved candidate'
        )
    if request.state.status not in (
        WorkbenchItemStatus.PENDING_WRITEBACK,
        WorkbenchItemStatus.PENDING_PUBLISH,
        WorkbenchItemStatus.READBACK_CHECKING,
        WorkbenchItemStatus.READBACK_FAILED,
        WorkbenchItemStatus.DONE,
    ):
        raise StateTransitionError(
            f'Readback not valid from status {request.state.status.value}'
        )

    targets = resolve_ordered_targets(
        item_id=request.item_id,
        candidate_id=request.candidate_id,
        candidate_image_path=request.candidate_image_path,
        candidate_image_paths=request.candidate_image_paths,
        slot_targets=request.slot_targets,
    )
    normalized_expected: tuple[ExpectedSlotImage, ...] = (
        tuple(ExpectedSlotImage.model_validate(e) for e in expected_slots)
        if expected_slots
        else ()
    )

    http_readback = getattr(contract.http_transport, 'readback', None)
    if contract.channel == 'http' and callable(http_readback):
        return await http_readback(
            request, contract, normalized_expected, before_snapshot
        )

    session, gate_outcome = await _resolve_verified_session(
        request, contract, targets
    )
    if gate_outcome is not None:
        current = request.state.status
        wb_status = (
            WritebackStatus.READBACK_FAILED
            if current is WorkbenchItemStatus.READBACK_FAILED
            else WritebackStatus.PENDING_PUBLISH
            if current is WorkbenchItemStatus.PENDING_PUBLISH
            else WritebackStatus.DONE
            if current is WorkbenchItemStatus.DONE
            else WritebackStatus.PENDING_WRITEBACK
        )
        return WritebackOutcome(
            resolution=GateResolution.HUMAN_REQUIRED,
            item_status=request.state.status,
            writeback_status=wb_status,
            readback_status=ReadbackStatus.NOT_RUN,
            auto_reupload_allowed=False,
            before_snapshot=before_snapshot,
            expected_url=expected_url,
            expected_image_id=expected_image_id,
            expected_slots=normalized_expected,
            per_slot=(),
            write_mode=WriteMode.READBACK_ONLY.value,
            gate=gate_outcome.gate,
            error=gate_outcome.error,
            state=request.state,
        )
    assert session is not None
    assert contract.transport is not None

    checking_state = (
        request.state
        if request.state.status == WorkbenchItemStatus.READBACK_CHECKING
        else enter_readback(request.state)
    )
    try:
        after = await _read_after_reload(
            contract.transport, request.store_id, request.item_id
        )
    except Exception as exc:
        err = f'Readback failed: {exc}'
        fallback_slots = normalized_expected or tuple(
            ExpectedSlotImage(
                slot_index=t.slot_index,
                expected_url=expected_url if idx == 0 else None,
                expected_image_id=expected_image_id if idx == 0 else None,
                candidate_id=t.candidate_id,
                local_path=t.image_path,
            )
            for idx, t in enumerate(targets)
        )
        return _finalize_readback_outcome(
            request,
            contract,
            targets,
            matched=False,
            readback_state=checking_state,
            detail=err,
            before=before_snapshot,
            after=None,
            expected_url=expected_url,
            expected_image_id=expected_image_id,
            expected_slots=fallback_slots,
            per_slot=build_error_per_slot(
                fallback_slots, reason='readback_error', detail_prefix=err
            ),
            write_mode=WriteMode.READBACK_ONLY.value,
        )

    evaluation = verify_readback_slots(
        after,
        expected_item_id=request.item_id,
        expected_store_name=request.store_name,
        before_snapshot=before_snapshot,
        expected_url=expected_url,
        expected_image_id=expected_image_id,
        expected_slots=normalized_expected or None,
        require_reload=True,
        tolerance=contract.aspect_tolerance,
    )
    return _finalize_readback_outcome(
        request,
        contract,
        targets,
        matched=evaluation.status == ReadbackStatus.MATCHED,
        readback_state=checking_state,
        detail=evaluation.error or 'Readback mismatch',
        before=before_snapshot,
        after=after,
        expected_url=expected_url,
        expected_image_id=expected_image_id,
        expected_slots=normalized_expected,
        per_slot=evaluation.per_slot,
        write_mode=WriteMode.READBACK_ONLY.value,
    )
