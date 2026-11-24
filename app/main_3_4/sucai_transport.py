"""Verified Qianniu ``all_sucai`` 3:4 writeback transport.

Implements M14's :class:`~app.main_3_4.writeback.WritebackTransport` (and
:class:`~app.main_3_4.writeback.AllSucaiWritebackTransport`) via a single
class :class:`SucaiWritebackTransport`, without defining parallel gate
codes, parallel execution results, or translation bridges.

Multi-slot mapping onto M14's frozen ``WriteExecutionResult``
------------------------------------------------------------
Real Qianniu ``all_sucai`` lets a seller pick up to 5 images inside one
``crs-qn/sucai-selector-ng`` picker session, confirm once to stage them in
``td[3]``, and click row-level ``发布`` + ``提交主图修改`` once to persist
all slots together. Accordingly:

- :meth:`SucaiWritebackTransport.write_main_3_4_many` is the primary
  multi-slot (1..5 images) entrypoint. It returns :class:`SucaiWriteOutcome`,
  pairing M14's ``WriteExecutionResult | WritebackGate`` with a read-only
  :class:`SucaiWriteDetail` containing per-slot URLs, IDs, staging/publish
  flags, and the :class:`~app.main_3_4.sucai_readback.ReadbackCheckResult`.
- Because M14's ``WriteExecutionResult`` is frozen with only scalar
  ``uploaded_url`` / ``uploaded_image_id`` / ``published`` fields, a
  multi-slot success populates ``uploaded_url`` and ``uploaded_image_id``
  from the first uploaded slot while ``SucaiWriteDetail.slots`` preserves
  the full ordered per-slot manifest and ``sucai_readback`` verifies the
  identity of **every** uploaded slot after page reload.
- :meth:`SucaiWritebackTransport.write_main_3_4` satisfies M14's single-path
  ``WritebackTransport`` Protocol by delegating ``[image_path]`` to
  ``write_main_3_4_many`` and returning its M14 ``WriteExecutionResult`` or
  ``WritebackGate`` directly.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
import inspect
from pathlib import Path
from typing import TYPE_CHECKING, Any

from app.main_3_4.qianniu_spec import (
    ALL_SUCAI_ROUTE_SPEC,
    AllSucaiRouteSpec,
)
from app.main_3_4.readback_slots import verify_readback_slots
from app.main_3_4.scanner import ScanErrorCode
from app.main_3_4.sucai_readback import (
    ReadbackCheckResult,
    reload_and_read_item_snapshot,
    reload_and_verify_readback,
    sentinel_snapshot,
    snapshot_from_scanned_item,
)
from app.main_3_4.sucai_steps import (
    DEFAULT_DIALOG_TIMEOUT_MS,
    DEFAULT_UPLOAD_TIMEOUT_MS,
    SucaiPageDriver,
    confirm_row_publish,
    locate_target_row,
    make_gate,
    scan_page_with_scanner,
    stage_images_in_picker,
)
from app.main_3_4.writeback import (
    AllSucaiWritebackTransport,
    ExpectedSlotImage,
    MeasuredSlotImage,
    QianniuItemSnapshot,
    ReadbackStatus,
    VerifiedSession,
    WritebackGate,
    WritebackGateCode,
    WritebackTransport,
    WriteExecutionResult,
)
from app.taobao_publish.models import DEFAULT_ASPECT_TOLERANCE


@dataclass(frozen=True)
class SucaiSlotWriteDetail:
    """Read-only per-slot record for multi-slot ``all_sucai`` writeback."""

    slot_index: int
    local_path: str
    uploaded_url: str | None = None
    uploaded_image_id: str | None = None
    staged: bool = False
    published: bool = False
    readback_verified: bool = False
    matched_by: str = ''
    match_evidence: str = ''


@dataclass(frozen=True)
class SucaiWriteDetail:
    """Read-only multi-slot evidence accompanying a writeback outcome."""

    store_id: str
    item_id: str
    slots: tuple[SucaiSlotWriteDetail, ...] = ()
    confirm_label: str = ''
    published: bool = False
    readback: ReadbackCheckResult | None = None


@dataclass(frozen=True)
class SucaiWriteOutcome:
    """Wrapper pairing M14's result/gate with read-only multi-slot detail."""

    result: WriteExecutionResult | WritebackGate
    detail: SucaiWriteDetail


def _normalize_image_paths(
    image_paths: Sequence[str],
    *,
    max_slots: int,
    manual_upload_url: str,
) -> tuple[tuple[str, ...], WritebackGate | None]:
    if isinstance(image_paths, (str, bytes)):
        return (), make_gate(
            WritebackGateCode.UNVERIFIED_WRITEBACK_ROUTE,
            step='validate_request',
            selector='image_paths',
            page_said=repr(image_paths),
            detail='image_paths must be a sequence of paths, not a scalar',
            manual_upload_url=manual_upload_url,
        )
    normalized: list[str] = []
    for raw in image_paths:
        text = str(raw).strip() if raw is not None else ''
        if not text:
            return (), make_gate(
                WritebackGateCode.UNVERIFIED_WRITEBACK_ROUTE,
                step='validate_request',
                selector='image_paths',
                page_said=repr(raw),
                detail='Blank local image path is not allowed',
                manual_upload_url=manual_upload_url,
            )
        normalized.append(Path(text).as_posix())
    if not normalized:
        return (), make_gate(
            WritebackGateCode.UNVERIFIED_WRITEBACK_ROUTE,
            step='validate_request',
            selector='image_paths',
            page_said='[]',
            detail='At least one 3:4 image path is required',
            manual_upload_url=manual_upload_url,
        )
    if len(normalized) > max_slots:
        return (), make_gate(
            WritebackGateCode.UNVERIFIED_WRITEBACK_ROUTE,
            step='validate_request',
            selector='image_paths',
            page_said=f'count={len(normalized)}',
            detail=(
                f'Requested {len(normalized)} slots, exceeding Qianniu max '
                f'of {max_slots}'
            ),
            download_path=normalized[0],
            manual_upload_url=manual_upload_url,
        )
    return tuple(normalized), None


class SucaiWritebackTransport:
    """Verified ``all_sucai`` writeback transport backed by ``SucaiPageDriver``.

    Structurally satisfies M14's ``WritebackTransport`` and
    ``AllSucaiWritebackTransport`` Protocols. Every failure returns a typed
    M14 ``WritebackGate`` (or a fail-closed sentinel ``QianniuItemSnapshot``
    from snapshot reads) without leaking bare exceptions.
    """

    def __init__(
        self,
        driver: SucaiPageDriver,
        *,
        store_name: str = '',
        spec: AllSucaiRouteSpec = ALL_SUCAI_ROUTE_SPEC,
        upload_timeout_ms: int = DEFAULT_UPLOAD_TIMEOUT_MS,
        dialog_timeout_ms: int = DEFAULT_DIALOG_TIMEOUT_MS,
        aspect_tolerance: float = DEFAULT_ASPECT_TOLERANCE,
        allow_order_fallback: bool = False,
    ) -> None:
        if driver is None:
            raise ValueError('A SucaiPageDriver instance is required')
        self._driver = driver
        self._store_name = store_name
        self._spec = spec
        self._upload_timeout_ms = upload_timeout_ms
        self._dialog_timeout_ms = dialog_timeout_ms
        self._aspect_tolerance = aspect_tolerance
        self._allow_order_fallback = allow_order_fallback

    @property
    def spec(self) -> AllSucaiRouteSpec:
        return self._spec

    async def read_item_snapshot(
        self, store_id: str, item_id: str
    ) -> QianniuItemSnapshot:
        """Read ``td[3]`` snapshot via M17 scanner without raising on failures.

        Intentionally returns an unmatchable sentinel ``QianniuItemSnapshot``
        (e.g. ``item_id='<unresolved:login_wall>'`` with human-readable
        evidence in ``title``) on login walls, missing ``#icestarkNode``,
        non-5-td rows, or missing item rows. M14's ``execute_writeback``
        compares ``before.item_id != request.item_id`` without a ``try/except``
        and naturally gates to ``WritebackGateCode.ITEM_MISMATCH`` with the
        evidence preserved.
        """
        try:
            await self._driver.open_page(self._spec.page_url)
        except Exception as exc:
            return sentinel_snapshot(
                'open_page_failed',
                f'OPEN_PAGE_FAILED: {type(exc).__name__}: {exc}',
            )

        scan_result, id_map, gate = await scan_page_with_scanner(
            self._driver, page_url=self._spec.page_url
        )
        if gate is not None or scan_result is None or not scan_result.ok:
            err = scan_result.error if scan_result else None
            if err is not None and err.code == ScanErrorCode.LOGIN_REQUIRED:
                return sentinel_snapshot(
                    'login_wall',
                    f'LOGIN_WALL: {err.message} ({err.evidence})',
                )
            detail = gate.detail if gate is not None else 'scan failed'
            return sentinel_snapshot(
                'page_shape_unexpected',
                f'PAGE_SHAPE_UNEXPECTED: {detail}',
            )

        matched_item = next(
            (entry for entry in scan_result.items if entry.item_id == item_id),
            None,
        )
        if matched_item is None:
            return sentinel_snapshot(
                'item_not_found',
                f'ITEM_NOT_FOUND: ID:{item_id} not found on store {store_id}',
            )
        return snapshot_from_scanned_item(
            matched_item,
            store_name=self._store_name,
            image_ids=id_map.get(item_id, ()),
            reloaded=False,
        )

    async def reload_and_read_snapshot(
        self, store_id: str, item_id: str
    ) -> QianniuItemSnapshot:
        """Reload ``all_sucai`` and re-read ``td[3]`` via M17 scanner.

        Satisfies M14's ``AllSucaiWritebackTransport`` and returns a
        fail-closed sentinel ``QianniuItemSnapshot`` on any failure.
        """
        _ = store_id
        try:
            return await reload_and_read_item_snapshot(
                self._driver,
                store_name=self._store_name,
                item_id=item_id,
                spec=self._spec,
            )
        except Exception as exc:
            return sentinel_snapshot(
                'reload_failed',
                f'PAGE_SHAPE_UNEXPECTED: {type(exc).__name__}: {exc}',
                reloaded=False,
            )

    async def write_main_3_4(
        self,
        store_id: str,
        item_id: str,
        image_path: str,
        session: VerifiedSession,
    ) -> WriteExecutionResult | WritebackGate:
        """M14 ``WritebackTransport`` entrypoint for a single 3:4 image."""
        outcome = await self.write_main_3_4_many(
            store_id, item_id, [image_path], session
        )
        return outcome.result

    async def write_main_3_4_many(
        self,
        store_id: str,
        item_id: str,
        image_paths: Sequence[str],
        session: VerifiedSession,
        *,
        slot_indices: Sequence[int] | None = None,
    ) -> SucaiWriteOutcome:
        """Upload 1..5 3:4 images, publish row, reload, and verify identity.

        Enforces ``落位 ≠ 生效``: confirming inside the picker only stages slots
        in form state; this method never returns ``published=True`` unless both
        row-level ``发布`` + ``提交主图修改`` confirmation and post-reload
        identity readback pass.
        """
        empty_detail = SucaiWriteDetail(store_id=store_id, item_id=item_id)
        try:
            return await self._write_many_inner(
                store_id,
                item_id,
                image_paths,
                session,
                slot_indices=slot_indices,
            )
        except Exception as exc:
            first_path = (
                str(image_paths[0])
                if not isinstance(image_paths, (str, bytes)) and image_paths
                else None
            )
            gate = make_gate(
                WritebackGateCode.UNVERIFIED_WRITEBACK_ROUTE,
                step='unexpected_transport_error',
                selector=self._spec.container_selector,
                page_said=f'{type(exc).__name__}: {exc}',
                detail='Transport aborted fail-closed on unexpected error',
                download_path=first_path,
                manual_upload_url=self._spec.page_url,
            )
            return SucaiWriteOutcome(result=gate, detail=empty_detail)

    def _validate_session(
        self,
        store_id: str,
        session: VerifiedSession | None,
        download_path: str | None,
    ) -> WritebackGate | None:
        if session is None or not session.is_logged_in:
            return make_gate(
                WritebackGateCode.SESSION_UNAVAILABLE,
                step='validate_session',
                selector='session',
                page_said='is_logged_in=False',
                detail='Active logged-in VerifiedSession is required',
                download_path=download_path,
                manual_upload_url=self._spec.page_url,
            )
        if not (session.verified_route and session.verified_route.strip()):
            return make_gate(
                WritebackGateCode.SESSION_UNAVAILABLE,
                step='validate_session',
                selector='session.verified_route',
                page_said='verified_route=None',
                detail='Verified route is missing from session',
                download_path=download_path,
                manual_upload_url=self._spec.page_url,
            )
        if session.verified_route != self._spec.route_id:
            return make_gate(
                WritebackGateCode.UNVERIFIED_WRITEBACK_ROUTE,
                step='validate_session',
                selector='session.verified_route',
                page_said=session.verified_route,
                detail=(
                    f'Expected verified route {self._spec.route_id!r}, '
                    f'got {session.verified_route!r}'
                ),
                download_path=download_path,
                manual_upload_url=self._spec.page_url,
            )
        if session.store_id and session.store_id != store_id:
            return make_gate(
                WritebackGateCode.STORE_MISMATCH,
                step='validate_session',
                selector='session.store_id',
                page_said=session.store_id,
                detail=(
                    f'Session store_id {session.store_id!r} != '
                    f'target {store_id!r}'
                ),
                download_path=download_path,
                manual_upload_url=self._spec.page_url,
            )
        if (
            self._store_name
            and session.store_name
            and session.store_name != self._store_name
        ):
            return make_gate(
                WritebackGateCode.STORE_MISMATCH,
                step='validate_session',
                selector='session.store_name',
                page_said=session.store_name,
                detail=(
                    f'Session store_name {session.store_name!r} != '
                    f'target {self._store_name!r}'
                ),
                download_path=download_path,
                manual_upload_url=self._spec.page_url,
            )
        return None

    async def _write_many_inner(
        self,
        store_id: str,
        item_id: str,
        image_paths: Sequence[str],
        session: VerifiedSession | None,
        *,
        slot_indices: Sequence[int] | None = None,
    ) -> SucaiWriteOutcome:
        paths, path_gate = _normalize_image_paths(
            image_paths,
            max_slots=self._spec.max_slots,
            manual_upload_url=self._spec.page_url,
        )
        if path_gate is not None:
            return SucaiWriteOutcome(
                result=path_gate,
                detail=SucaiWriteDetail(store_id=store_id, item_id=item_id),
            )

        first_path = paths[0]
        session_gate = self._validate_session(store_id, session, first_path)
        if session_gate is not None:
            return SucaiWriteOutcome(
                result=session_gate,
                detail=SucaiWriteDetail(store_id=store_id, item_id=item_id),
            )

        try:
            await self._driver.open_page(self._spec.page_url)
        except Exception as exc:
            gate = make_gate(
                WritebackGateCode.UNVERIFIED_WRITEBACK_ROUTE,
                step='open_page',
                selector=self._spec.page_url,
                page_said=f'{type(exc).__name__}: {exc}',
                detail='Driver failed to open all_sucai page',
                download_path=first_path,
                manual_upload_url=self._spec.page_url,
            )
            return SucaiWriteOutcome(
                result=gate,
                detail=SucaiWriteDetail(store_id=store_id, item_id=item_id),
            )

        scan_result, id_map, scan_gate = await scan_page_with_scanner(
            self._driver,
            page_url=self._spec.page_url,
            download_path=first_path,
        )
        if scan_gate is not None or scan_result is None:
            assert scan_gate is not None
            return SucaiWriteOutcome(
                result=scan_gate,
                detail=SucaiWriteDetail(store_id=store_id, item_id=item_id),
            )

        scanned_item, row, row_gate = await locate_target_row(
            self._driver,
            item_id,
            scan_result,
            spec=self._spec,
            download_path=first_path,
        )
        if row_gate is not None or scanned_item is None or row is None:
            assert row_gate is not None
            return SucaiWriteOutcome(
                result=row_gate,
                detail=SucaiWriteDetail(store_id=store_id, item_id=item_id),
            )

        if scanned_item.empty_slot_count <= 0:
            gate = make_gate(
                WritebackGateCode.ALREADY_HAS_3_4,
                step='check_empty_slots',
                selector=self._spec.empty_slot_selector,
                page_said=f'empty_slot_count={scanned_item.empty_slot_count}',
                detail=f'Item ID:{item_id} has no empty 3:4 slots left',
                download_path=first_path,
                manual_upload_url=self._spec.page_url,
            )
            return SucaiWriteOutcome(
                result=gate,
                detail=SucaiWriteDetail(store_id=store_id, item_id=item_id),
            )
        if scanned_item.empty_slot_count < len(paths):
            gate = make_gate(
                WritebackGateCode.ITEM_MISMATCH,
                step='check_empty_slots',
                selector=self._spec.empty_slot_selector,
                page_said=f'empty_slot_count={scanned_item.empty_slot_count}',
                detail=(
                    f'Requested {len(paths)} slot(s) for ID:{item_id}, but '
                    f'only {scanned_item.empty_slot_count} empty slot(s) exist'
                ),
                download_path=first_path,
                manual_upload_url=self._spec.page_url,
            )
            return SucaiWriteOutcome(
                result=gate,
                detail=SucaiWriteDetail(store_id=store_id, item_id=item_id),
            )

        before_snap = snapshot_from_scanned_item(
            scanned_item,
            store_name=self._store_name,
            image_ids=id_map.get(item_id, ()),
            reloaded=False,
        )
        expected_empty_after = scanned_item.empty_slot_count - len(paths)

        staged, stage_gate = await stage_images_in_picker(
            self._driver,
            row,
            paths,
            spec=self._spec,
            upload_timeout_ms=self._upload_timeout_ms,
            dialog_timeout_ms=self._dialog_timeout_ms,
            download_path=first_path,
            allow_order_fallback=self._allow_order_fallback,
        )
        if stage_gate is not None or staged is None:
            assert stage_gate is not None
            return SucaiWriteOutcome(
                result=stage_gate,
                detail=SucaiWriteDetail(store_id=store_id, item_id=item_id),
            )

        resolved_slots = (
            tuple(slot_indices)
            if slot_indices is not None and len(slot_indices) == len(paths)
            else tuple(range(1, len(paths) + 1))
        )
        staged_slots = tuple(
            SucaiSlotWriteDetail(
                slot_index=resolved_slots[idx],
                local_path=path,
                uploaded_url=img.url or None,
                uploaded_image_id=img.image_id,
                staged=True,
                published=False,
                readback_verified=False,
                matched_by=match_ev.matched_by,
                match_evidence=(
                    f'matched_by={match_ev.matched_by} '
                    f'dom_index={match_ev.matched_dom_index} '
                    f'expected={match_ev.compared_expected!r} '
                    f'candidate={match_ev.compared_candidate!r}'
                ),
            )
            for idx, (path, img, match_ev) in enumerate(
                zip(paths, staged.uploaded_images, staged.matches, strict=True)
            )
        )

        # Hard invariant (落位 ≠ 生效): staged slots are NOT persisted yet.
        publish_gate = await confirm_row_publish(
            self._driver,
            row,
            item_id,
            spec=self._spec,
            dialog_timeout_ms=self._dialog_timeout_ms,
            download_path=first_path,
        )
        if publish_gate is not None:
            return SucaiWriteOutcome(
                result=publish_gate,
                detail=SucaiWriteDetail(
                    store_id=store_id,
                    item_id=item_id,
                    slots=staged_slots,
                    confirm_label=staged.confirm_label,
                    published=False,
                ),
            )

        expected_measured = tuple(
            MeasuredSlotImage(
                url=img.url,
                image_id=img.image_id,
                slot_index=resolved_slots[idx],
            )
            for idx, img in enumerate(staged.uploaded_images)
        )
        expected_slot_objs = tuple(
            ExpectedSlotImage(
                slot_index=slot.slot_index,
                expected_url=slot.uploaded_url,
                expected_image_id=slot.uploaded_image_id,
                local_path=slot.local_path,
            )
            for slot in staged_slots
        )
        readback = await reload_and_verify_readback(
            self._driver,
            store_name=self._store_name,
            item_id=item_id,
            expected_images=expected_measured,
            before_images=before_snap.images_3_4,
            expected_empty_slot_count=expected_empty_after,
            spec=self._spec,
            tolerance=self._aspect_tolerance,
        )
        slot_eval = verify_readback_slots(
            readback.snapshot,
            expected_item_id=item_id,
            expected_store_name=self._store_name,
            before_snapshot=before_snap,
            expected_slots=expected_slot_objs,
            require_reload=True,
            tolerance=self._aspect_tolerance,
        )
        readback = replace(readback, per_slot=slot_eval.per_slot)
        if not readback.matched or slot_eval.status != ReadbackStatus.MATCHED:
            rb_gate = readback.to_writeback_gate(
                download_path=first_path,
                manual_upload_url=self._spec.page_url,
            ) or make_gate(
                WritebackGateCode.READBACK_MISMATCH_LOCKED,
                step='readback',
                selector=self._spec.filled_image_selector,
                page_said=slot_eval.error or 'readback mismatch',
                detail=slot_eval.error or 'Per-slot readback mismatch',
                download_path=first_path,
                manual_upload_url=self._spec.page_url,
            )
            slot_ok = {r.slot_index: r.matched for r in slot_eval.per_slot}
            published_unverified_slots = tuple(
                replace(
                    slot,
                    published=True,
                    readback_verified=slot_ok.get(slot.slot_index, False),
                )
                for slot in staged_slots
            )
            return SucaiWriteOutcome(
                result=rb_gate,
                detail=SucaiWriteDetail(
                    store_id=store_id,
                    item_id=item_id,
                    slots=published_unverified_slots,
                    confirm_label=staged.confirm_label,
                    published=True,
                    readback=readback,
                ),
            )

        verified_slots = tuple(
            replace(slot, published=True, readback_verified=True)
            for slot in staged_slots
        )
        first_slot = verified_slots[0]
        return SucaiWriteOutcome(
            result=WriteExecutionResult(
                uploaded_url=first_slot.uploaded_url,
                uploaded_image_id=first_slot.uploaded_image_id,
                published=True,
                uploaded_slots=expected_slot_objs,
            ),
            detail=SucaiWriteDetail(
                store_id=store_id,
                item_id=item_id,
                slots=verified_slots,
                confirm_label=staged.confirm_label,
                published=True,
                readback=readback,
            ),
        )


def assert_writeback_transport_protocol(
    cls: type[Any] = SucaiWritebackTransport,
) -> None:
    """Runtime structural check against M14's ``WritebackTransport`` Protocols."""
    required = {
        'read_item_snapshot': ('store_id', 'item_id'),
        'write_main_3_4': ('store_id', 'item_id', 'image_path', 'session'),
        'reload_and_read_snapshot': ('store_id', 'item_id'),
    }
    for proto in (WritebackTransport, AllSucaiWritebackTransport):
        for name, expected_params in required.items():
            proto_fn = getattr(proto, name, None)
            if proto_fn is None:
                continue
            impl_fn = getattr(cls, name, None)
            assert impl_fn is not None, f'{cls.__name__} missing {name}'
            assert inspect.iscoroutinefunction(impl_fn), (
                f'{cls.__name__}.{name} must be async def'
            )
            params = tuple(inspect.signature(impl_fn).parameters)[1:]
            assert params == expected_params, (
                f'{cls.__name__}.{name} params {params} != {expected_params}'
            )


assert_writeback_transport_protocol(SucaiWritebackTransport)

if TYPE_CHECKING:

    def _static_protocol_check(
        transport: SucaiWritebackTransport,
    ) -> tuple[WritebackTransport, AllSucaiWritebackTransport]:
        return transport, transport
