"""Typed writeback gate and mandatory readback verification."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol

from pydantic import BaseModel, ConfigDict

from app.main_3_4.review import MIN_HEIGHT, MIN_WIDTH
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
)
from app.taobao_publish.models import (
    DEFAULT_ASPECT_TOLERANCE,
    ImageAspect,
    image_aspect,
)
from app.taobao_publish.submit_contract import GateResolution

DEFAULT_MANUAL_UPLOAD_URL = (
    'https://myseller.taobao.com/home.htm/SellManage/all_sucai'
)


class WritebackGateCode(StrEnum):
    """Recoverable gate reasons surfaced instead of faking a writeback."""

    UNVERIFIED_WRITEBACK_ROUTE = 'unverified_writeback_route'
    SESSION_UNAVAILABLE = 'session_unavailable'
    STORE_MISMATCH = 'store_mismatch'
    ITEM_MISMATCH = 'item_mismatch'
    ALREADY_HAS_3_4 = 'already_has_3_4'
    HUMAN_APPROVAL_REQUIRED = 'human_approval_required'
    SECURITY_CHECK_REQUIRED = 'security_check_required'
    READBACK_MISMATCH_LOCKED = 'readback_mismatch_locked'


class ReadbackStatus(StrEnum):
    """Explicit readback comparison outcome reported by the gate."""

    NOT_RUN = 'not_run'
    MATCHED = 'matched'
    MISMATCH = 'mismatch'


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
    """One 3:4 slot image observed on Qianniu during scan or readback."""

    model_config = ConfigDict(frozen=True)

    url: str
    width: int | None = None
    height: int | None = None
    image_id: str | None = None


class QianniuItemSnapshot(BaseModel):
    """Readback snapshot of an item's 3:4 slot on Qianniu."""

    model_config = ConfigDict(frozen=True)

    store_name: str
    item_id: str
    title: str = ''
    images_3_4: tuple[MeasuredSlotImage, ...] = ()


@dataclass(frozen=True)
class VerifiedSession:
    """Caller-owned seller session confirmed on a verified route."""

    store_id: str
    store_name: str
    is_logged_in: bool = False
    verified_route: str | None = None


@dataclass(frozen=True)
class WriteExecutionResult:
    """Result returned once by an injected verified writeback transport."""

    uploaded_url: str | None = None
    uploaded_image_id: str | None = None
    submitted: bool = True


class WritebackTransport(Protocol):
    """Injected Qianniu decoration transport; never guesses unverified DOMs."""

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


SessionProvider = Callable[[str], Awaitable[VerifiedSession | None]]


@dataclass(frozen=True)
class WritebackContract:
    """Injected route + session + transport; defaults fail closed."""

    transport: WritebackTransport | None = None
    verified_route: str | None = None
    session_provider: SessionProvider | None = None
    manual_upload_url: str = DEFAULT_MANUAL_UPLOAD_URL
    aspect_tolerance: float = DEFAULT_ASPECT_TOLERANCE


@dataclass(frozen=True)
class WritebackRequest:
    """Inputs for executing or gating a single item's 3:4 writeback."""

    store_id: str
    store_name: str
    item_id: str
    candidate_id: str
    candidate_image_path: str
    state: ItemStateSnapshot
    automatic: bool = False
    auto_reupload_allowed: bool = True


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
    gate: WritebackGate | None = None
    error: str | None = None
    state: ItemStateSnapshot | None = field(default=None, repr=False)


def _human_gate(
    code: WritebackGateCode,
    detail: str,
    request: WritebackRequest,
    contract: WritebackContract,
) -> WritebackGate:
    return WritebackGate(
        code=code,
        resolution=GateResolution.HUMAN_REQUIRED,
        detail=detail,
        download_path=request.candidate_image_path,
        manual_upload_url=contract.manual_upload_url,
    )


def _is_valid_3_4_slot_image(
    image: MeasuredSlotImage,
    *,
    tolerance: float,
) -> bool:
    if not image.url or not image.url.strip():
        return False
    if image.width is None or image.height is None:
        return False
    if image.width < MIN_WIDTH or image.height < MIN_HEIGHT:
        return False
    return image_aspect(image.width, image.height, tolerance) == (
        ImageAspect.PORTRAIT
    )


def verify_readback_snapshot(
    snapshot: QianniuItemSnapshot,
    *,
    expected_item_id: str,
    expected_store_name: str | None = None,
    expected_url: str | None = None,
    expected_image_id: str | None = None,
    tolerance: float = DEFAULT_ASPECT_TOLERANCE,
) -> tuple[ReadbackStatus, str | None]:
    """Verify whether *snapshot* proves the 3:4 image landed properly."""
    if snapshot.item_id != expected_item_id:
        return (
            ReadbackStatus.MISMATCH,
            (
                f'Readback item_id mismatch: expected {expected_item_id}, '
                f'got {snapshot.item_id}'
            ),
        )
    if (
        expected_store_name
        and snapshot.store_name
        and snapshot.store_name != expected_store_name
    ):
        return (
            ReadbackStatus.MISMATCH,
            (
                f'Readback store mismatch: expected {expected_store_name}, '
                f'got {snapshot.store_name}'
            ),
        )
    valid_images = [
        img
        for img in snapshot.images_3_4
        if _is_valid_3_4_slot_image(img, tolerance=tolerance)
    ]
    if not valid_images:
        return (
            ReadbackStatus.MISMATCH,
            'Readback found no valid 3:4 image >= 750x1000',
        )
    if expected_url and not any(
        img.url == expected_url for img in valid_images
    ):
        return (
            ReadbackStatus.MISMATCH,
            f'Readback 3:4 URLs did not include {expected_url}',
        )
    if expected_image_id and not any(
        img.image_id == expected_image_id for img in valid_images
    ):
        return (
            ReadbackStatus.MISMATCH,
            f'Readback 3:4 image IDs did not include {expected_image_id}',
        )
    return ReadbackStatus.MATCHED, None


async def _resolve_verified_session(
    request: WritebackRequest,
    contract: WritebackContract,
) -> tuple[VerifiedSession | None, WritebackOutcome | None]:
    if contract.transport is None or not (
        contract.verified_route and contract.verified_route.strip()
    ):
        detail = (
            'Qianniu writeback route is unverified; download candidate image '
            'and upload manually'
        )
        gate = _human_gate(
            WritebackGateCode.UNVERIFIED_WRITEBACK_ROUTE,
            detail,
            request,
            contract,
        )
        return None, WritebackOutcome(
            resolution=GateResolution.HUMAN_REQUIRED,
            item_status=request.state.status,
            writeback_status=WritebackStatus.PENDING_WRITEBACK,
            readback_status=ReadbackStatus.NOT_RUN,
            auto_reupload_allowed=request.auto_reupload_allowed,
            gate=gate,
            error=detail,
            state=request.state,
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
        detail = 'Active verified seller session is required for writeback'
        gate = _human_gate(
            WritebackGateCode.SESSION_UNAVAILABLE,
            detail,
            request,
            contract,
        )
        return None, WritebackOutcome(
            resolution=GateResolution.HUMAN_REQUIRED,
            item_status=request.state.status,
            writeback_status=WritebackStatus.PENDING_WRITEBACK,
            readback_status=ReadbackStatus.NOT_RUN,
            auto_reupload_allowed=request.auto_reupload_allowed,
            gate=gate,
            error=detail,
            state=request.state,
        )

    if (
        request.store_name
        and session.store_name
        and session.store_name != request.store_name
    ):
        detail = (
            f'Bound store mismatch: expected {request.store_name}, '
            f'session has {session.store_name}'
        )
        gate = _human_gate(
            WritebackGateCode.STORE_MISMATCH,
            detail,
            request,
            contract,
        )
        return None, WritebackOutcome(
            resolution=GateResolution.HUMAN_REQUIRED,
            item_status=request.state.status,
            writeback_status=WritebackStatus.PENDING_WRITEBACK,
            readback_status=ReadbackStatus.NOT_RUN,
            auto_reupload_allowed=request.auto_reupload_allowed,
            gate=gate,
            error=detail,
            state=request.state,
        )
    return session, None


async def execute_writeback(
    request: WritebackRequest,
    contract: WritebackContract | None = None,
) -> WritebackOutcome:
    """Execute writeback through a verified gate, then re-read to confirm.

    Without a verified route + logged-in session + transport, returns
    ``GateResolution.HUMAN_REQUIRED`` and keeps the item at
    ``PENDING_WRITEBACK`` with download/manual fallback metadata.
    """
    contract = contract or WritebackContract()

    if request.state.status == WorkbenchItemStatus.READBACK_FAILED:
        if request.automatic or not request.auto_reupload_allowed:
            raise AutomaticReuploadForbiddenError(
                'Automatic re-upload is forbidden after readback mismatch'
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

    session, gate_outcome = await _resolve_verified_session(request, contract)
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
        detail = (
            f'Pre-write item check mismatch for {request.item_id} '
            f'(observed {before.item_id} on {before.store_name})'
        )
        return WritebackOutcome(
            resolution=GateResolution.HUMAN_REQUIRED,
            item_status=WorkbenchItemStatus.PENDING_WRITEBACK,
            writeback_status=WritebackStatus.PENDING_WRITEBACK,
            readback_status=ReadbackStatus.NOT_RUN,
            before_snapshot=before,
            gate=_human_gate(
                WritebackGateCode.ITEM_MISMATCH,
                detail,
                request,
                contract,
            ),
            error=detail,
            state=request.state,
        )

    if before.images_3_4:
        detail = (
            'Item already has 3:4 main image(s) on Qianniu; stopping writeback'
        )
        return WritebackOutcome(
            resolution=GateResolution.HUMAN_REQUIRED,
            item_status=WorkbenchItemStatus.PENDING_WRITEBACK,
            writeback_status=WritebackStatus.PENDING_WRITEBACK,
            readback_status=ReadbackStatus.NOT_RUN,
            before_snapshot=before,
            gate=_human_gate(
                WritebackGateCode.ALREADY_HAS_3_4,
                detail,
                request,
                contract,
            ),
            error=detail,
            state=request.state,
        )

    writing_state = begin_writeback(request.state)
    write_error: str | None = None
    write_result: WriteExecutionResult | None = None
    try:
        outcome = await contract.transport.write_main_3_4(
            request.store_id,
            request.item_id,
            request.candidate_image_path,
            session,
        )
    except Exception as exc:
        write_error = f'Writeback transport error: {exc}'
        outcome = None

    if isinstance(outcome, WritebackGate):
        return WritebackOutcome(
            resolution=outcome.resolution,
            item_status=WorkbenchItemStatus.PENDING_WRITEBACK,
            writeback_status=WritebackStatus.PENDING_WRITEBACK,
            readback_status=ReadbackStatus.NOT_RUN,
            before_snapshot=before,
            gate=outcome,
            error=outcome.detail or None,
            state=request.state,
        )
    if isinstance(outcome, WriteExecutionResult):
        write_result = outcome

    readback_state = enter_readback(writing_state)
    after: QianniuItemSnapshot | None = None
    try:
        after = await contract.transport.read_item_snapshot(
            request.store_id, request.item_id
        )
    except Exception as exc:
        err = write_error or f'Readback failed after write attempt: {exc}'
        failed_state = apply_readback(readback_state, ReadbackOutcome.MISMATCH)
        return WritebackOutcome(
            resolution=GateResolution.HUMAN_REQUIRED,
            item_status=failed_state.status,
            writeback_status=WritebackStatus.READBACK_FAILED,
            readback_status=ReadbackStatus.MISMATCH,
            auto_reupload_allowed=False,
            before_snapshot=before,
            after_snapshot=None,
            gate=_human_gate(
                WritebackGateCode.READBACK_MISMATCH_LOCKED,
                err,
                request,
                contract,
            ),
            error=err,
            state=failed_state,
        )

    rb_status, rb_error = verify_readback_snapshot(
        after,
        expected_item_id=request.item_id,
        expected_store_name=request.store_name,
        expected_url=write_result.uploaded_url if write_result else None,
        expected_image_id=(
            write_result.uploaded_image_id if write_result else None
        ),
        tolerance=contract.aspect_tolerance,
    )
    if rb_status == ReadbackStatus.MATCHED and write_error is None:
        done_state = apply_readback(readback_state, ReadbackOutcome.MATCHED)
        return WritebackOutcome(
            resolution=GateResolution.RESOLVED,
            item_status=done_state.status,
            writeback_status=WritebackStatus.DONE,
            readback_status=ReadbackStatus.MATCHED,
            auto_reupload_allowed=False,
            before_snapshot=before,
            after_snapshot=after,
            state=done_state,
        )

    mismatch_detail = rb_error or write_error or 'Readback mismatch'
    failed_state = apply_readback(readback_state, ReadbackOutcome.MISMATCH)
    return WritebackOutcome(
        resolution=GateResolution.HUMAN_REQUIRED,
        item_status=failed_state.status,
        writeback_status=WritebackStatus.READBACK_FAILED,
        readback_status=ReadbackStatus.MISMATCH,
        auto_reupload_allowed=False,
        before_snapshot=before,
        after_snapshot=after,
        gate=_human_gate(
            WritebackGateCode.READBACK_MISMATCH_LOCKED,
            mismatch_detail,
            request,
            contract,
        ),
        error=mismatch_detail,
        state=failed_state,
    )


async def execute_readback(
    request: WritebackRequest,
    contract: WritebackContract | None = None,
    *,
    expected_url: str | None = None,
    expected_image_id: str | None = None,
) -> WritebackOutcome:
    """Re-read Qianniu 3:4 slot without performing any upload/writeback."""
    contract = contract or WritebackContract()
    if request.state.human_decision != HumanDecision.APPROVE:
        raise StateTransitionError(
            'Readback requires a prior human-approved candidate'
        )
    if request.state.status not in (
        WorkbenchItemStatus.PENDING_WRITEBACK,
        WorkbenchItemStatus.READBACK_CHECKING,
        WorkbenchItemStatus.READBACK_FAILED,
    ):
        raise StateTransitionError(
            f'Readback not valid from status {request.state.status.value}'
        )

    session, gate_outcome = await _resolve_verified_session(request, contract)
    if gate_outcome is not None:
        wb_status = (
            WritebackStatus.READBACK_FAILED
            if request.state.status == WorkbenchItemStatus.READBACK_FAILED
            else WritebackStatus.PENDING_WRITEBACK
        )
        return WritebackOutcome(
            resolution=GateResolution.HUMAN_REQUIRED,
            item_status=request.state.status,
            writeback_status=wb_status,
            readback_status=ReadbackStatus.NOT_RUN,
            auto_reupload_allowed=False,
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
    after = await contract.transport.read_item_snapshot(
        request.store_id, request.item_id
    )
    rb_status, rb_error = verify_readback_snapshot(
        after,
        expected_item_id=request.item_id,
        expected_store_name=request.store_name,
        expected_url=expected_url,
        expected_image_id=expected_image_id,
        tolerance=contract.aspect_tolerance,
    )
    if rb_status == ReadbackStatus.MATCHED:
        done_state = apply_readback(checking_state, ReadbackOutcome.MATCHED)
        return WritebackOutcome(
            resolution=GateResolution.RESOLVED,
            item_status=done_state.status,
            writeback_status=WritebackStatus.DONE,
            readback_status=ReadbackStatus.MATCHED,
            auto_reupload_allowed=False,
            after_snapshot=after,
            state=done_state,
        )

    failed_state = apply_readback(checking_state, ReadbackOutcome.MISMATCH)
    return WritebackOutcome(
        resolution=GateResolution.HUMAN_REQUIRED,
        item_status=failed_state.status,
        writeback_status=WritebackStatus.READBACK_FAILED,
        readback_status=ReadbackStatus.MISMATCH,
        auto_reupload_allowed=False,
        after_snapshot=after,
        gate=_human_gate(
            WritebackGateCode.READBACK_MISMATCH_LOCKED,
            rb_error or 'Readback mismatch',
            request,
            contract,
        ),
        error=rb_error or 'Readback mismatch',
        state=failed_state,
    )
