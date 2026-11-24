"""Write-side guards for externally attached browsers (M38).

An externally attached browser is one the product did NOT launch: the user
already has Qianniu open and logged in there. The product therefore has no
profile, no account record and no trusted identity evidence for whoever is
logged in. ``VerifiedSession.store_id`` / ``store_name`` are copied from the
*request*, not read from the page, so they cannot prove which seller account
the browser holds. Writing through such a browser could publish another
store's items under this store's identity.

Until a verified account-identity source exists, every write-side entry point
fails closed with a ``STORE_MISMATCH`` human gate and never reaches the
underlying transport. Read-only snapshot reads and own-tab readback reloads
stay available (operating only on the driver's own tab opened via
``context.new_page()``, never closing or reloading the user's tabs) so manual
uploads and readback checks work without triggering false readback locks.

Uses composition rather than inheriting ``SucaiWritebackTransport`` so any
future write helper added to ``SucaiWritebackTransport`` is never inherited
accidentally by an external session. Preserves the M35 per-slot dispatch
contract (``write_main_3_4_many(..., slot_indices=)``) so multi-slot runs stay
in ``WriteMode.MANY`` instead of degrading to sequential fallback.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from app.main_3_4.qianniu_spec import AllSucaiRouteSpec
from app.main_3_4.sucai_steps import make_gate
from app.main_3_4.sucai_transport import (
    SucaiWritebackTransport,
    SucaiWriteDetail,
    SucaiWriteOutcome,
    assert_writeback_transport_protocol,
)
from app.main_3_4.writeback import (
    QianniuItemSnapshot,
    VerifiedSession,
    WritebackGate,
    WritebackGateCode,
    WriteExecutionResult,
)

#: Why an external session is refused for writes. Surfaced verbatim in the
#: human gate so the UI states the real reason instead of a generic failure.
EXTERNAL_WRITE_IDENTITY_UNVERIFIED = (
    'External browser: the signed-in Qianniu seller account cannot be '
    'verified, so automatic write-back is disabled for this store. Upload '
    'the candidate image manually.'
)


def refusal_gate(step: str, session: Any = None) -> WritebackGate:
    """Build the fail-closed ``STORE_MISMATCH`` gate for an external write."""
    store_id = getattr(session, 'store_id', None)
    return make_gate(
        WritebackGateCode.STORE_MISMATCH,
        step=step,
        selector='external_session.account_identity',
        page_said=(
            'account identity unverifiable on externally attached browser; '
            'store_id=' + (store_id if isinstance(store_id, str) else 'unknown')
        ),
        detail=EXTERNAL_WRITE_IDENTITY_UNVERIFIED,
    )


class ExternalWriteRefusedTransport:
    """Fail-closed write transport for ``VerifiedSession.external`` sessions.

    Wraps ``SucaiWritebackTransport`` via composition (never inheritance) and
    exposes only read-only snapshot reads and own-tab readback reloads; every
    write entry point returns a ``STORE_MISMATCH`` human gate before touching
    the page, so nothing is uploaded, staged or published.
    """

    def __init__(self, driver: Any, *, session: Any, store_name: str = ''):
        self._inner = SucaiWritebackTransport(driver, store_name=store_name)
        self._external_session = session

    @property
    def spec(self) -> AllSucaiRouteSpec:
        return self._inner.spec

    def _guard(self, action: str, session: Any = None) -> Any:
        from app.browser.external_cdp import (  # noqa: PLC0415
            assert_external_action_allowed,
        )

        gate_session = (
            session
            if getattr(session, 'external', False)
            else self._external_session
        )
        assert_external_action_allowed(gate_session, action)
        return gate_session

    async def read_item_snapshot(
        self, store_id: str, item_id: str
    ) -> QianniuItemSnapshot:
        self._guard('navigate_own_tab')
        return await self._inner.read_item_snapshot(store_id, item_id)

    async def reload_and_read_snapshot(
        self, store_id: str, item_id: str
    ) -> QianniuItemSnapshot:
        # Reloads only the driver's own tab (CdpSucaiDriver.connect opens an
        # isolated tab via context.new_page()), preserving post-manual-publish
        # readback without triggering false READBACK_MISMATCH_LOCKED rows.
        self._guard('reload_own_tab')
        return await self._inner.reload_and_read_snapshot(store_id, item_id)

    async def write_main_3_4(
        self,
        store_id: str,
        item_id: str,
        image_path: str,
        session: VerifiedSession,
    ) -> WriteExecutionResult | WritebackGate:
        gate_session = self._guard('upload_file', session)
        return refusal_gate('write_main_3_4', gate_session)

    async def write_main_3_4_many(
        self,
        store_id: str,
        item_id: str,
        image_paths: Sequence[str],
        session: VerifiedSession,
        *,
        slot_indices: Sequence[int] | None = None,
    ) -> SucaiWriteOutcome:
        gate_session = self._guard('upload_file', session)
        return SucaiWriteOutcome(
            result=refusal_gate('write_main_3_4_many', gate_session),
            detail=SucaiWriteDetail(store_id=store_id, item_id=item_id),
        )


assert_writeback_transport_protocol(ExternalWriteRefusedTransport)


def build_writeback_transport(opened: Any, *, store_name: str = '') -> Any:
    """Return the transport for *opened*: fail-closed for external sessions.

    Managed (product-launched) sessions keep the plain M35 transport
    unchanged. External sessions get ``ExternalWriteRefusedTransport``
    regardless of which manager instance opened the session.
    """
    driver = getattr(opened, 'driver', None)
    session = getattr(opened, 'session', None)
    if driver is None or session is None:
        return None
    if getattr(session, 'external', False):
        from app.browser.external_cdp import (  # noqa: PLC0415
            assert_external_action_allowed,
        )

        assert_external_action_allowed(session, 'open_tab')
        return ExternalWriteRefusedTransport(
            driver, session=session, store_name=store_name
        )
    return SucaiWritebackTransport(driver, store_name=store_name)
