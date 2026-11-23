"""Typed writeback gate and mandatory post-reload readback verification.

Verified live route (路线已于 2026-11 实测):
- Page: ``https://myseller.taobao.com/home.htm/SellManage/all_sucai?current=1&pageSize=20``
- Container: ``#icestarkNode``
- Table rows: ``table tbody tr`` with 5 ``td`` cells per row:
  - ``td[1]``: item title + ``ID:xxx``
  - ``td[2]``: 1:1 main images (``img.image-item``)
  - ``td[3]``: 3:4 main images (empty slot ``.image-empty``, filled ``img.image-item``)
  - ``td[4]``: row actions (``发布`` / ``商品装修``)
- Picker modal: clicking ``td[3] .image-empty`` opens a cross-origin iframe at
  ``https://market.m.taobao.com/app/crs-qn/sucai-selector-ng/index?type=pic&...``
  (correcting upstream docs that named ``sucai.wangpu.taobao.com``).
- Upload & publish flow inside the verified route:
  1. Click ``本地上传`` in iframe to open file chooser (``multiple=true``)
     -> wait for ``N 个文件上传成功`` -> click ``完成``;
  2. Click the image card body itself (clicking filename has no effect)
     -> selection check appears and button changes to ``确定（1）`` -> click ``确定``;
  3. Modal hard rule displayed: ``比例为3:4，图片大小不超过20MB``;
  4. Image lands in ``td[3]`` as ``img.image-item`` (thumbnail observed at
     240x320, exact 3:4) and ``.image-empty`` count decrements (e.g. 5 -> 4);
  5. Click inline ``发布`` -> confirm ``提交主图修改 / 提交后，前台商详页及商品发布页
     主图信息将同步修改`` -> click ``确定`` -> **full page reload** and
     re-read ``td[3] img.image-item`` ``src`` and count before marking done.

This module stays transport-agnostic: no browser code runs here, and when no
verified route + logged-in session + transport are injected, ``execute_writeback``
still fails closed with ``GateResolution.HUMAN_REQUIRED``.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol

from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from app.main_3_4.qianniu_spec import (
    ALL_SUCAI_ROUTE_SPEC as ALL_SUCAI_ROUTE_SPEC,
    DEFAULT_MANUAL_UPLOAD_URL as DEFAULT_MANUAL_UPLOAD_URL,
    VERIFIED_ALL_SUCAI_ROUTE as VERIFIED_ALL_SUCAI_ROUTE,
    VERIFIED_MODAL_MAX_BYTES as VERIFIED_MODAL_MAX_BYTES,
    VERIFIED_SELECTOR_IFRAME_ORIGIN as VERIFIED_SELECTOR_IFRAME_ORIGIN,
    VERIFIED_SELECTOR_IFRAME_PATH as VERIFIED_SELECTOR_IFRAME_PATH,
    AllSucaiRouteSpec as AllSucaiRouteSpec,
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
from app.taobao_publish.models import (
    DEFAULT_ASPECT_TOLERANCE,
    ImageAspect,
    image_aspect,
)
from app.taobao_publish.submit_contract import GateResolution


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
    """One ``img.image-item`` inside ``td[3]`` observed on scan or readback."""

    model_config = ConfigDict(frozen=True, populate_by_name=True)

    url: str = Field(validation_alias=AliasChoices('url', 'src'))
    width: int | None = None
    height: int | None = None
    image_id: str | None = None


class QianniuItemSnapshot(BaseModel):
    """DOM snapshot of an item's ``td[3]`` 3:4 slot on ``all_sucai``."""

    model_config = ConfigDict(frozen=True)

    store_name: str
    item_id: str
    title: str = ''
    images_3_4: tuple[MeasuredSlotImage, ...] = ()
    empty_slot_count: int | None = None
    reloaded: bool = False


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
    published: bool = True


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
    expected_url: str | None = None
    expected_image_id: str | None = None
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
    """Validate ``td[3] img.image-item`` src and optional thumbnail ratio.

    Live ``all_sucai`` list thumbnails measure 240x320 (exact 3:4), so
    positive 3:4 dimensions are accepted here while non-3:4 images (e.g.
    1:1) are rejected. Minimum 750x1000 is enforced on the source file in
    ``app.main_3_4.review``.
    """
    if not image.url or not image.url.strip():
        return False
    if image.width is not None or image.height is not None:
        if (
            image.width is None
            or image.height is None
            or image.width <= 0
            or image.height <= 0
        ):
            return False
        return image_aspect(image.width, image.height, tolerance) == (
            ImageAspect.PORTRAIT
        )
    return True


def verify_readback_snapshot(
    snapshot: QianniuItemSnapshot,
    *,
    expected_item_id: str,
    expected_store_name: str | None = None,
    before_snapshot: QianniuItemSnapshot | None = None,
    expected_url: str | None = None,
    expected_image_id: str | None = None,
    require_reload: bool = True,
    tolerance: float = DEFAULT_ASPECT_TOLERANCE,
) -> tuple[ReadbackStatus, str | None]:
    """Verify ``td[3] img.image-item`` src/count after a full page reload."""
    if (
        before_snapshot is None
        and not (expected_url and expected_url.strip())
        and not (expected_image_id and expected_image_id.strip())
    ):
        return (
            ReadbackStatus.MISMATCH,
            'Readback requires a baseline before_snapshot or expected '
            'uploaded image identity',
        )
    if require_reload and not snapshot.reloaded:
        return (
            ReadbackStatus.MISMATCH,
            'Readback requires a full page reload after publish',
        )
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
            'Readback found no valid td[3] img.image-item 3:4 image',
        )
    if before_snapshot is not None:
        before_urls = {img.url for img in before_snapshot.images_3_4}
        if len(valid_images) <= len(before_snapshot.images_3_4):
            return (
                ReadbackStatus.MISMATCH,
                'Readback td[3] img.image-item count did not increase',
            )
        if not ({img.url for img in valid_images} - before_urls):
            return (
                ReadbackStatus.MISMATCH,
                'Readback td[3] img.image-item src did not change',
            )
        if (
            before_snapshot.empty_slot_count is not None
            and snapshot.empty_slot_count is not None
            and snapshot.empty_slot_count >= before_snapshot.empty_slot_count
        ):
            return (
                ReadbackStatus.MISMATCH,
                'Readback td[3] .image-empty slot count did not decrease',
            )
    if expected_url and not any(
        img.url == expected_url for img in valid_images
    ):
        return (
            ReadbackStatus.MISMATCH,
            f'Readback td[3] img.image-item src did not include {expected_url}',
        )
    if expected_image_id and not any(
        img.image_id == expected_image_id for img in valid_images
    ):
        return (
            ReadbackStatus.MISMATCH,
            f'Readback 3:4 image IDs did not include {expected_image_id}',
        )
    return ReadbackStatus.MATCHED, None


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
    """Execute writeback through a verified gate, then reload and re-read.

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
        if not outcome.published:
            # Slotted in td[3] form state only; refreshing without inline
            # 发布 -> 提交主图修改 -> 确定 discards the change.
            pending_pub = mark_pending_publish(writing_state)
            detail = (
                'Image slotted in td[3] form state only; click inline 发布 '
                'and confirm 提交主图修改 to persist'
            )
            return WritebackOutcome(
                resolution=GateResolution.HUMAN_REQUIRED,
                item_status=pending_pub.status,
                writeback_status=WritebackStatus.PENDING_PUBLISH,
                readback_status=ReadbackStatus.NOT_RUN,
                auto_reupload_allowed=False,
                before_snapshot=before,
                expected_url=outcome.uploaded_url,
                expected_image_id=outcome.uploaded_image_id,
                gate=_human_gate(
                    WritebackGateCode.PUBLISH_CONFIRMATION_REQUIRED,
                    detail,
                    request,
                    contract,
                ),
                error=detail,
                state=pending_pub,
            )
    elif write_error is None:
        write_error = 'Writeback transport returned no execution result'

    readback_state = enter_readback(writing_state)
    after: QianniuItemSnapshot | None = None
    expected_url = write_result.uploaded_url if write_result else None
    expected_image_id = write_result.uploaded_image_id if write_result else None
    try:
        after = await _read_after_reload(
            contract.transport, request.store_id, request.item_id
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
            expected_url=expected_url,
            expected_image_id=expected_image_id,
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
        before_snapshot=before,
        expected_url=expected_url,
        expected_image_id=expected_image_id,
        require_reload=True,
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
            expected_url=expected_url,
            expected_image_id=expected_image_id,
            state=done_state,
        )

    mismatch_detail = write_error or rb_error or 'Readback mismatch'
    failed_state = apply_readback(readback_state, ReadbackOutcome.MISMATCH)
    return WritebackOutcome(
        resolution=GateResolution.HUMAN_REQUIRED,
        item_status=failed_state.status,
        writeback_status=WritebackStatus.READBACK_FAILED,
        readback_status=ReadbackStatus.MISMATCH,
        auto_reupload_allowed=False,
        before_snapshot=before,
        after_snapshot=after,
        expected_url=expected_url,
        expected_image_id=expected_image_id,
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
    before_snapshot: QianniuItemSnapshot | None = None,
    expected_url: str | None = None,
    expected_image_id: str | None = None,
) -> WritebackOutcome:
    """Reload and re-read Qianniu ``td[3]`` without re-uploading."""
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
    ):
        raise StateTransitionError(
            f'Readback not valid from status {request.state.status.value}'
        )

    session, gate_outcome = await _resolve_verified_session(request, contract)
    if gate_outcome is not None:
        wb_status = (
            WritebackStatus.READBACK_FAILED
            if request.state.status == WorkbenchItemStatus.READBACK_FAILED
            else WritebackStatus.PENDING_PUBLISH
            if request.state.status == WorkbenchItemStatus.PENDING_PUBLISH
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
    after = await _read_after_reload(
        contract.transport, request.store_id, request.item_id
    )
    rb_status, rb_error = verify_readback_snapshot(
        after,
        expected_item_id=request.item_id,
        expected_store_name=request.store_name,
        before_snapshot=before_snapshot,
        expected_url=expected_url,
        expected_image_id=expected_image_id,
        require_reload=True,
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
            before_snapshot=before_snapshot,
            after_snapshot=after,
            expected_url=expected_url,
            expected_image_id=expected_image_id,
            state=done_state,
        )

    failed_state = apply_readback(checking_state, ReadbackOutcome.MISMATCH)
    return WritebackOutcome(
        resolution=GateResolution.HUMAN_REQUIRED,
        item_status=failed_state.status,
        writeback_status=WritebackStatus.READBACK_FAILED,
        readback_status=ReadbackStatus.MISMATCH,
        auto_reupload_allowed=False,
        before_snapshot=before_snapshot,
        after_snapshot=after,
        expected_url=expected_url,
        expected_image_id=expected_image_id,
        gate=_human_gate(
            WritebackGateCode.READBACK_MISMATCH_LOCKED,
            rb_error or 'Readback mismatch',
            request,
            contract,
        ),
        error=rb_error or 'Readback mismatch',
        state=failed_state,
    )
