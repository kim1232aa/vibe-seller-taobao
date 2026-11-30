"""Offline unit tests for BrowserManager external CDP sessions & workbench wiring."""

from __future__ import annotations

import json
from unittest import mock

import pytest

from app.browser import external_cdp, idle_sweep
from app.browser.base import BrowserSessionInfo
from app.browser.manager import BrowserManager
from app.main_3_4 import session_provider
from app.main_3_4.cdp_driver import CdpSucaiDriver
from app.main_3_4.writeback import VerifiedSession
from app.models.store import Store
from tests.unit.test_main_3_4_wiring_helpers import (
    FakeBrowser,
    FakeContext,
    FakePage,
    FakePlaywright,
)

pytestmark = pytest.mark.unit

_LOGGED_IN_COOKIES = [
    {'name': 'unb', 'value': '123456789', 'domain': '.taobao.com'},
    {'name': 'cookie2', 'value': 'abcd1234', 'domain': '.taobao.com'},
]


def _make_store_obj(
    store_id: str = 'store-tb-1',
    name: str = 'acme-tb',
    *,
    platforms: list[str] | None = None,
    external_cdp_port: int | None = None,
    external_cdp_meta: dict | None = None,
) -> Store:
    pfs = platforms or ['taobao']
    return Store(
        id=store_id,
        name=name,
        browser_backend='chrome',
        browser_config='{}',
        platforms=json.dumps(pfs),
        countries=json.dumps(['CN']),
        platform_countries=json.dumps({p: ['CN'] for p in pfs}),
        external_cdp_port=external_cdp_port,
        external_cdp_meta=(
            json.dumps(external_cdp_meta) if external_cdp_meta else None
        ),
    )


class TestBrowserManagerExternalSessions:
    def test_get_cdp_port_returns_external_port_only_when_alive(self) -> None:
        mgr = BrowserManager()
        assert mgr.attach_external_session('s1', 9222, alive=True) is True
        assert mgr.get_cdp_port('s1') == 9222
        assert mgr.is_external_session('s1') is True
        assert mgr.active_session_source('s1') == 'external'

        # Dead external port -> None (fail-closed)
        assert mgr.attach_external_session('s1', 9222, alive=False) is True
        assert mgr.get_cdp_port('s1') is None
        assert mgr.is_external_session('s1') is False
        assert mgr.active_session_source('s1') == 'none'

        # Dynamic liveness checker works without blocking
        alive_flag = {'ok': True}
        mgr.set_external_alive_checker(lambda _port: alive_flag['ok'])
        assert mgr.get_cdp_port('s1') == 9222
        alive_flag['ok'] = False
        assert mgr.get_cdp_port('s1') is None

    def test_mutex_managed_session_takes_precedence_over_external(self) -> None:
        mgr = BrowserManager()
        # Self-launched session already active on port 9300
        mgr._active_sessions['s1'] = BrowserSessionInfo(cdp_port=9300, pid=100)

        # External attach must refuse to coexist while managed session is live
        assert mgr.attach_external_session('s1', 9222, alive=True) is False
        assert mgr.get_cdp_port('s1') == 9300
        assert mgr.is_external_session('s1') is False
        assert mgr.active_session_source('s1') == 'managed'
        assert mgr.get_external_session('s1') is None
        assert 's1' not in mgr._external_sessions

    def test_cross_store_same_port_refused_in_manager(self) -> None:
        mgr = BrowserManager()
        assert mgr.attach_external_session('store-a', 9222, alive=True) is True
        # Second store cannot attach the same external port
        assert mgr.attach_external_session('store-b', 9222, alive=True) is False
        assert mgr.get_cdp_port('store-a') == 9222
        assert mgr.get_cdp_port('store-b') is None
        assert mgr.find_port_conflict_store('store-b', 9222) == (
            'store-a',
            'external',
        )

        # Another store cannot attach a port used by store-c's managed browser
        mgr._active_sessions['store-c'] = BrowserSessionInfo(cdp_port=9300)
        assert mgr.attach_external_session('store-b', 9300, alive=True) is False
        assert mgr.find_port_conflict_store('store-b', 9300) == (
            'store-c',
            'managed',
        )

        # Detaching store-a frees port 9222 for store-b
        mgr.detach_external_session('store-a')
        assert mgr.attach_external_session('store-b', 9222, alive=True) is True
        assert mgr.get_cdp_port('store-b') == 9222

    async def test_stop_session_unattached_persisted_port_allows_normal_cleanup(
        self,
    ) -> None:
        """P2-3: _guard_stop_external only triggers for active _external_sessions."""
        mgr = BrowserManager()
        store = _make_store_obj('s-unattached', 'tb-u', external_cdp_port=9222)
        fake_db = mock.AsyncMock()
        fake_db.execute = mock.AsyncMock(
            return_value=mock.MagicMock(
                scalar_one_or_none=mock.MagicMock(return_value=None)
            )
        )
        with mock.patch(
            'app.browser.manager.remove_browser_use_wrapper'
        ) as rm_wrap:
            res = await mgr.stop_session(store, fake_db)
        assert res is None
        rm_wrap.assert_called_once_with('tb-u', 's-unattached')

    async def test_stop_session_never_closes_or_kills_external_browser(
        self,
    ) -> None:
        mgr = BrowserManager()
        store = _make_store_obj('s-ext', 'ext-tb', external_cdp_port=9222)
        mgr.attach_external_session('s-ext', 9222, alive=True, pid=5555)

        # Even if a backend mock exists in _backends, stop_session must NOT
        # invoke backend.stop(), remove wrappers, kill processes, or hit DB.
        spy_backend = mock.AsyncMock()
        mgr._backends['s-ext'] = spy_backend
        fake_db = mock.AsyncMock()

        with (
            mock.patch(
                'app.browser.manager.remove_browser_use_wrapper'
            ) as rm_wrap,
            mock.patch('app.browser.manager.kill_process') as kill_proc,
        ):
            res = await mgr.stop_session(store, fake_db)

        assert isinstance(res, dict)
        assert res['stopped'] is False
        assert res['external'] is True
        assert '外部浏览器，请手动关闭' in res['message']
        spy_backend.stop.assert_not_awaited()
        rm_wrap.assert_not_called()
        kill_proc.assert_not_called()
        fake_db.execute.assert_not_awaited()
        fake_db.commit.assert_not_awaited()
        # External session stays intact unless explicitly unbound
        assert mgr.get_cdp_port('s-ext') == 9222

    async def test_open_keepalive_tab_and_idle_sweep_never_touch_external(
        self, monkeypatch
    ) -> None:
        mgr = BrowserManager()
        mgr.attach_external_session('s-ext', 9222, alive=True)

        # Keepalive must never open tabs or read/backup cookies on external browser
        assert (
            await mgr.open_keepalive_tab('s-ext', 'https://myseller.taobao.com')
            is None
        )

        # Idle sweep iterates only _active_sessions -> external session untouched
        monkeypatch.setattr(idle_sweep, 'browser_manager', mgr)
        monkeypatch.setattr(
            idle_sweep,
            '_live_task_bindings',
            mock.AsyncMock(return_value=(set(), False)),
        )
        stopped = await idle_sweep.sweep_idle_browsers()
        assert stopped == 0
        assert mgr.get_cdp_port('s-ext') == 9222

    async def test_refresh_clears_stale_alive_when_external_browser_dies(
        self,
    ) -> None:
        store = _make_store_obj('s-die', 'die-tb', external_cdp_port=9226)
        mgr = BrowserManager()
        assert mgr.attach_external_session(store.id, 9226, alive=True) is True
        assert mgr.get_cdp_port(store.id) == 9226

        class _DeadClient:
            async def get(self, _url: str):
                raise OSError('connection refused')

        ok = await mgr.refresh_external_session(
            store,
            client=_DeadClient(),
            ownership_inspector=lambda _p, _d=None: (
                external_cdp.PortOwnershipInfo(ownership='unknown')
            ),
        )
        assert ok is False
        assert mgr.get_cdp_port(store.id) is None
        assert mgr.is_external_session(store.id) is False
        assert mgr.active_session_source(store.id) == 'none'

    async def test_refresh_and_startup_hydration_from_db(
        self, async_db_session
    ) -> None:
        store = _make_store_obj(
            's-db-ext',
            'db-tb',
            external_cdp_port=9225,
            external_cdp_meta={
                'pid': 8888,
                'user_data_dir': '/tmp/ext-prof',
                'bound_at': '2026-11-24T01:00:00+00:00',
                'ownership': 'other',
            },
        )
        async_db_session.add(store)
        await async_db_session.commit()

        class _OkClient:
            async def get(self, url: str):
                if url.endswith('/json/version'):
                    return mock.MagicMock(
                        status_code=200,
                        json=lambda: {
                            'Browser': 'Chrome/136.0',
                            'Protocol-Version': '1.3',
                            'webSocketDebuggerUrl': (
                                'ws://127.0.0.1:9225/devtools/browser/xyz'
                            ),
                        },
                    )
                return mock.MagicMock(status_code=200, json=lambda: [])

        mgr = BrowserManager()
        count = await mgr.load_persisted_external_sessions(
            async_db_session,
            client=_OkClient(),
            ownership_inspector=lambda _p, _d=None: (
                external_cdp.PortOwnershipInfo(
                    ownership='other', pid=8888, user_data_dir='/tmp/ext-prof'
                )
            ),
        )
        assert count == 1
        assert mgr.get_cdp_port('s-db-ext') == 9225
        assert mgr.is_external_session('s-db-ext') is True


class TestWorkbenchExternalSessionWiring:
    async def test_default_http_contract_does_not_export_external_session(
        self, async_db_session, monkeypatch
    ) -> None:
        from app.main_3_4 import wiring  # noqa: PLC0415

        monkeypatch.delenv('VIBE_MAIN_3_4_WRITEBACK_CHANNEL', raising=False)
        store = _make_store_obj(
            's-http-ext', 'http-ext', external_cdp_port=9222
        )
        async_db_session.add(store)
        await async_db_session.commit()
        manager = BrowserManager()
        connect = mock.Mock(
            side_effect=AssertionError('unexpected CDP connect')
        )
        contract = await wiring.get_writeback_contract(
            store_id=store.id,
            db=async_db_session,
            manager=manager,
            connector=connect,
        )
        assert contract.channel == 'http'
        assert contract.http_transport is not None
        assert await contract.http_transport.cookies_provider() == {}
        connect.assert_not_called()

    async def test_open_verified_session_marks_external_true_and_closes_only_own_tab(
        self,
    ) -> None:
        store = _make_store_obj('s-wb-ext', 'wb-tb', external_cdp_port=9222)
        mgr = BrowserManager()
        mgr.set_external_alive_checker(lambda p: p == 9222)

        user_tab = FakePage(url='https://myseller.taobao.com/home.htm')

        def _eval(script: str):
            if 'has_login_form' in script:
                return {
                    'href': 'https://myseller.taobao.com/home.htm/SellManage/all_sucai',
                    'has_login_form': False,
                    'has_login_text': False,
                }
            return ''

        ctx = FakeContext(pages=[user_tab], cookies_list=_LOGGED_IN_COOKIES)

        async def _new_page():
            own_tab = FakePage(
                url='about:blank', context=ctx, eval_handler=_eval
            )
            ctx.pages.append(own_tab)
            return own_tab

        ctx.new_page = _new_page  # type: ignore[assignment]
        browser = FakeBrowser(contexts=[ctx])
        pw = FakePlaywright(browser)

        async def _connect(port: int):
            return await CdpSucaiDriver.connect(
                cdp_port=port,
                playwright_factory=lambda: pw,
                timeout_ms=500,
                settle_timeout_ms=0,
            )

        opened, cleanup = await session_provider.resolve_session_for_store(
            store, manager=mgr, connector=_connect
        )
        assert opened is not None
        assert cleanup is not None
        assert opened.session.external is True
        assert opened.session.is_logged_in is True
        assert pw.endpoints == ['http://127.0.0.1:9222']

        # Destructive actions forbidden when VerifiedSession.external=True
        for forbidden in (
            'browser_close',
            'kill_process',
            'restart_browser',
            'stop_session',
            'clear_profile',
            'close_user_tab',
            'export_cookies',
        ):
            with pytest.raises(external_cdp.ExternalBrowserSafetyError):
                external_cdp.assert_external_action_allowed(
                    opened.session, forbidden
                )
        # Non-destructive own-tab reload/close remains allowed
        external_cdp.assert_external_action_allowed(
            opened.session, 'reload_own_tab'
        )
        external_cdp.assert_external_action_allowed(
            opened.session, 'close_own_tab'
        )

        # Cleanup closes ONLY the driver's own opened tab, never the user's tab
        await cleanup()
        assert opened.driver.page.closed is True
        assert user_tab.closed is False

    async def test_managed_session_sets_external_false(self) -> None:
        store = _make_store_obj('s-wb-mgd', 'wb-mgd')
        mgr = BrowserManager()
        mgr._active_sessions['s-wb-mgd'] = BrowserSessionInfo(cdp_port=9301)

        ctx = FakeContext(cookies_list=_LOGGED_IN_COOKIES)
        page = FakePage(
            context=ctx,
            eval_handler=lambda s: (
                {
                    'href': 'https://myseller.taobao.com/home.htm/SellManage/all_sucai',
                    'has_login_form': False,
                    'has_login_text': False,
                }
                if 'has_login_form' in s
                else ''
            ),
        )
        drv = CdpSucaiDriver(page, owns_page=True, settle_timeout_ms=0)
        opened = await session_provider.open_verified_session(
            store, manager=mgr, connector=lambda _p: drv
        )
        assert opened is not None
        assert isinstance(opened.session, VerifiedSession)
        assert opened.session.external is False

    async def test_wiring_invokes_assert_external_action_allowed_on_external_transport(
        self, async_db_session, monkeypatch
    ) -> None:
        from app.browser.external_writeback import (  # noqa: PLC0415
            ExternalWriteRefusedTransport,
        )
        from app.main_3_4 import wiring  # noqa: PLC0415
        from app.main_3_4.sucai_transport import (  # noqa: PLC0415
            SucaiWritebackTransport,
            assert_writeback_transport_protocol,
        )
        from app.main_3_4.writeback import (  # noqa: PLC0415
            WritebackGate,
            WritebackGateCode,
        )
        from app.taobao_publish.submit_contract import (  # noqa: PLC0415
            GateResolution,
        )

        assert_writeback_transport_protocol(ExternalWriteRefusedTransport)
        monkeypatch.setenv('VIBE_MAIN_3_4_WRITEBACK_CHANNEL', 'cdp')

        store = _make_store_obj('s-wire-ext', 'wire-tb', external_cdp_port=9222)
        async_db_session.add(store)
        await async_db_session.commit()

        mgr = BrowserManager()
        mgr.set_external_alive_checker(lambda p: p == 9222)
        ctx = FakeContext(cookies_list=_LOGGED_IN_COOKIES)
        page = FakePage(
            context=ctx,
            eval_handler=lambda s: (
                {
                    'href': 'https://myseller.taobao.com/home.htm/SellManage/all_sucai',
                    'has_login_form': False,
                    'has_login_text': False,
                }
                if 'has_login_form' in s
                else ''
            ),
        )
        drv = CdpSucaiDriver(page, owns_page=True, settle_timeout_ms=0)

        seen_actions: list[str] = []
        orig = external_cdp.assert_external_action_allowed

        def _spy(sess, action):
            seen_actions.append(action)
            return orig(sess, action)

        closers: list = []
        with mock.patch.object(
            external_cdp, 'assert_external_action_allowed', side_effect=_spy
        ):
            contract = await wiring.get_writeback_contract(
                store_id=store.id,
                db=async_db_session,
                manager=mgr,
                connector=lambda _p: drv,
                _closers=closers,
            )
            assert isinstance(contract.transport, ExternalWriteRefusedTransport)
            assert not isinstance(contract.transport, SucaiWritebackTransport)
            await contract.transport.read_item_snapshot(store.id, '100001')
            await contract.transport.reload_and_read_snapshot(
                store.id, '100001'
            )
            sess = VerifiedSession(
                store_id=store.id,
                store_name=store.name,
                is_logged_in=True,
                verified_route='qianniu_all_sucai_v1',
                external=True,
            )
            single_gate = await contract.transport.write_main_3_4(
                store.id, '100001', '/tmp/1_100001_1.jpg', sess
            )
            assert isinstance(single_gate, WritebackGate)
            assert single_gate.code == WritebackGateCode.STORE_MISMATCH
            assert single_gate.resolution == GateResolution.HUMAN_REQUIRED

            many_out = await contract.transport.write_main_3_4_many(
                store.id,
                '100001',
                ['/tmp/1_100001_2.jpg', '/tmp/1_100001_4.jpg'],
                sess,
                slot_indices=[2, 4],
            )
            assert isinstance(many_out.result, WritebackGate)
            assert many_out.result.code == WritebackGateCode.STORE_MISMATCH
            assert many_out.result.resolution == GateResolution.HUMAN_REQUIRED

            scan_drv = await wiring.get_scan_driver(
                store_id=store.id,
                db=async_db_session,
                manager=mgr,
                connector=lambda _p: drv,
                _closers=closers,
            )
            assert scan_drv is drv
            for close in closers:
                await close()

        assert seen_actions == [
            'open_tab',
            'navigate_own_tab',
            'reload_own_tab',
            'upload_file',
            'upload_file',
            'open_tab',
            'close_own_tab',
            'close_own_tab',
        ]

    async def test_external_writeback_refuses_multi_slot_without_false_lock_even_with_minimal_manager(
        self, async_db_session, monkeypatch
    ) -> None:
        from app.browser.external_writeback import (  # noqa: PLC0415
            EXTERNAL_WRITE_IDENTITY_UNVERIFIED,
            ExternalWriteRefusedTransport,
        )
        from app.main_3_4 import wiring  # noqa: PLC0415
        from app.main_3_4.state import (  # noqa: PLC0415
            HumanDecision,
            ItemStateSnapshot,
            WorkbenchItemStatus,
        )
        from app.main_3_4.writeback import (  # noqa: PLC0415
            ExpectedSlotImage,
            ReadbackStatus,
            WritebackGateCode,
            WritebackRequest,
            WritebackSlotTarget,
            WriteMode,
            execute_readback,
            execute_writeback,
        )
        from app.taobao_publish.submit_contract import (  # noqa: PLC0415
            GateResolution,
        )
        from tests.unit.test_main_3_4_wiring_helpers import (  # noqa: PLC0415
            CDN_BASE,
            ITEM_1,
            make_writeback_cdp_driver,
        )

        monkeypatch.setenv('VIBE_MAIN_3_4_WRITEBACK_CHANNEL', 'cdp')
        store = _make_store_obj(
            's-ext-min', 'ext-min-tb', external_cdp_port=9222
        )
        async_db_session.add(store)
        await async_db_session.commit()

        # Minimal manager without build_writeback_transport must STILL fail
        # closed (never fall back to plain SucaiWritebackTransport).
        class _MinimalExternalManager:
            def get_cdp_port(self, store_id: str) -> int | None:
                return 9222 if store_id == store.id else None

            def is_external_session(self, store_id: str) -> bool:
                return store_id == store.id

        drv, page, chooser = make_writeback_cdp_driver(
            item_id=ITEM_1,
            uploaded_src=f'{CDN_BASE}/O1CN01slot1_!!{ITEM_1}.jpg',
            empty_after=4,
        )
        closers: list = []
        contract = await wiring.get_writeback_contract(
            store_id=store.id,
            db=async_db_session,
            manager=_MinimalExternalManager(),
            connector=lambda _p: drv,
            _closers=closers,
        )
        assert isinstance(contract.transport, ExternalWriteRefusedTransport)

        req = WritebackRequest(
            store_id=store.id,
            store_name=store.name,
            item_id=ITEM_1,
            candidate_id='cand-2',
            candidate_image_path=f'/tmp/1_{ITEM_1}_2.jpg',
            state=ItemStateSnapshot(
                status=WorkbenchItemStatus.PENDING_WRITEBACK,
                human_decision=HumanDecision.APPROVE,
            ),
            candidate_image_paths=(
                f'/tmp/1_{ITEM_1}_2.jpg',
                f'/tmp/1_{ITEM_1}_4.jpg',
            ),
            slot_targets=(
                WritebackSlotTarget(
                    slot_index=2,
                    candidate_id='cand-2',
                    image_path=f'/tmp/1_{ITEM_1}_2.jpg',
                ),
                WritebackSlotTarget(
                    slot_index=4,
                    candidate_id='cand-4',
                    image_path=f'/tmp/1_{ITEM_1}_4.jpg',
                ),
            ),
        )
        outcome = await execute_writeback(req, contract)
        assert outcome.resolution == GateResolution.HUMAN_REQUIRED
        assert outcome.gate is not None
        assert outcome.gate.code == WritebackGateCode.STORE_MISMATCH
        assert EXTERNAL_WRITE_IDENTITY_UNVERIFIED in outcome.gate.detail
        assert '第2格' in outcome.gate.detail and '第4格' in outcome.gate.detail
        assert outcome.write_mode == WriteMode.MANY.value
        assert outcome.readback_status == ReadbackStatus.NOT_RUN
        assert outcome.item_status == WorkbenchItemStatus.PENDING_WRITEBACK
        assert outcome.auto_reupload_allowed is True
        assert contract._readback_locked_items == set()
        assert chooser.files == []
        assert page.row_clicks == []
        assert 'reload' not in page.events

        # Own-tab readback reload still works for manually published images
        # without falsely triggering READBACK_MISMATCH_LOCKED.
        rb_req = WritebackRequest(
            store_id=store.id,
            store_name=store.name,
            item_id=ITEM_1,
            candidate_id='cand-1',
            candidate_image_path=f'/tmp/1_{ITEM_1}_1.jpg',
            state=ItemStateSnapshot(
                status=WorkbenchItemStatus.PENDING_PUBLISH,
                human_decision=HumanDecision.APPROVE,
            ),
        )
        rb_outcome = await execute_readback(
            rb_req,
            contract,
            before_snapshot=outcome.before_snapshot,
            expected_slots=(
                ExpectedSlotImage(
                    slot_index=1,
                    expected_url=f'{CDN_BASE}/O1CN01slot1_!!{ITEM_1}.jpg',
                    expected_image_id='img-1',
                    candidate_id='cand-1',
                    local_path=f'/tmp/1_{ITEM_1}_1.jpg',
                ),
            ),
        )
        assert rb_outcome.resolution == GateResolution.RESOLVED
        assert rb_outcome.readback_status == ReadbackStatus.MATCHED
        assert rb_outcome.item_status == WorkbenchItemStatus.DONE
        assert rb_outcome.after_snapshot is not None
        assert rb_outcome.after_snapshot.reloaded is True
        assert 'reload' in page.events
        assert contract._readback_locked_items == set()

        for close in closers:
            await close()
        assert page.closed is True

    async def test_managed_session_writeback_still_executes_normally(
        self, async_db_session, monkeypatch
    ) -> None:
        from app.main_3_4 import wiring  # noqa: PLC0415
        from app.main_3_4.state import (  # noqa: PLC0415
            HumanDecision,
            ItemStateSnapshot,
            WorkbenchItemStatus,
        )
        from app.main_3_4.sucai_transport import (  # noqa: PLC0415
            SucaiWritebackTransport,
        )
        from app.main_3_4.writeback import (  # noqa: PLC0415
            ReadbackStatus,
            WritebackRequest,
            execute_writeback,
        )
        from app.taobao_publish.submit_contract import (  # noqa: PLC0415
            GateResolution,
        )
        from tests.unit.test_main_3_4_wiring_helpers import (  # noqa: PLC0415
            ITEM_1,
            make_writeback_cdp_driver,
        )

        monkeypatch.setenv('VIBE_MAIN_3_4_WRITEBACK_CHANNEL', 'cdp')
        store = _make_store_obj('s-mgd-wb', 'mgd-wb-tb')
        async_db_session.add(store)
        await async_db_session.commit()

        mgr = BrowserManager()
        mgr._active_sessions[store.id] = BrowserSessionInfo(cdp_port=9302)
        drv, page, chooser = make_writeback_cdp_driver(item_id=ITEM_1)

        closers: list = []
        contract = await wiring.get_writeback_contract(
            store_id=store.id,
            db=async_db_session,
            manager=mgr,
            connector=lambda _p: drv,
            _closers=closers,
        )
        assert type(contract.transport) is SucaiWritebackTransport

        req = WritebackRequest(
            store_id=store.id,
            store_name=store.name,
            item_id=ITEM_1,
            candidate_id='cand-1',
            candidate_image_path=f'/tmp/1_{ITEM_1}_1.jpg',
            state=ItemStateSnapshot(
                status=WorkbenchItemStatus.PENDING_WRITEBACK,
                human_decision=HumanDecision.APPROVE,
            ),
        )
        outcome = await execute_writeback(req, contract)
        assert outcome.resolution == GateResolution.RESOLVED
        assert outcome.item_status == WorkbenchItemStatus.DONE
        assert outcome.readback_status == ReadbackStatus.MATCHED
        assert chooser.files == [f'/tmp/1_{ITEM_1}_1.jpg']
        assert 'reload' in page.events
        for close in closers:
            await close()
        assert page.closed is True

    async def test_router_writeback_external_refuses_and_readback_succeeds_offline(
        self, authenticated_client, async_db_session, tmp_path, monkeypatch
    ) -> None:
        from sqlalchemy import select  # noqa: PLC0415

        from app.main import app  # noqa: PLC0415
        from app.main_3_4 import repository as repo, wiring  # noqa: PLC0415
        from app.main_3_4.state import WorkbenchItemStatus  # noqa: PLC0415
        from app.models.main_3_4 import (  # noqa: PLC0415
            Main34Candidate,
            Main34Item,
            Main34Writeback,
        )
        from tests.unit.test_main_3_4_wiring_helpers import (  # noqa: PLC0415
            CDN_BASE,
            ITEM_1,
            make_writeback_cdp_driver,
        )

        monkeypatch.setenv('VIBE_MAIN_3_4_WRITEBACK_CHANNEL', 'cdp')
        ws_root = tmp_path / 'ws'
        (ws_root / 'main_3_4' / 'router-ext-tb').mkdir(
            parents=True, exist_ok=True
        )
        monkeypatch.setattr(repo, 'VIBE_SELLER_DIR', ws_root)

        store = _make_store_obj(
            's-rtr-ext', 'router-ext-tb', external_cdp_port=9222
        )
        async_db_session.add(store)
        await async_db_session.flush()

        item = Main34Item(
            store_id=store.id,
            item_id=ITEM_1,
            title='External Item',
            source_images=json.dumps([f'{CDN_BASE}/src_1.jpg']),
            current_3_4_images='[]',
            status=WorkbenchItemStatus.PENDING_WRITEBACK.value,
        )
        async_db_session.add(item)
        await async_db_session.flush()

        img_path = ws_root / 'main_3_4' / 'router-ext-tb' / f'1_{ITEM_1}_1.jpg'
        img_path.write_bytes(b'jpeg-slot-1')
        cand = Main34Candidate(
            workbench_item_id=item.id,
            store_id=store.id,
            item_id=ITEM_1,
            image_path=str(img_path),
            reference_images=json.dumps([f'{CDN_BASE}/src_1.jpg']),
            ai_review=json.dumps({'verdict': 'pass'}),
            human_review=json.dumps({'decision': 'approve', 'note': 'ok'}),
        )
        async_db_session.add(cand)
        await async_db_session.commit()

        mgr = BrowserManager()
        mgr.set_external_alive_checker(lambda p: p == 9222)
        mgr.attach_external_session(store.id, 9222, alive=True)
        user_tab = FakePage(url='https://myseller.taobao.com/home.htm')
        drv, own_page, chooser = make_writeback_cdp_driver(
            item_id=ITEM_1,
            uploaded_src=f'{CDN_BASE}/O1CN01slot1_!!{ITEM_1}.jpg',
        )
        own_page.context.pages = [user_tab, own_page]

        app.dependency_overrides[wiring.get_browser_manager] = lambda: mgr
        app.dependency_overrides[wiring.get_session_connector] = lambda: (
            lambda _port: drv
        )
        try:
            wb_resp = await authenticated_client.post(
                f'/api/stores/{store.id}/main-3-4/items/{item.item_id}/writeback',
                json={'candidate_id': cand.candidate_id},
            )
            assert wb_resp.status_code == 200, wb_resp.text
            wb_body = wb_resp.json()
            assert wb_body['gate_resolution'] == 'human_required'
            assert wb_body['gate']['code'] == 'store_mismatch'
            assert wb_body['readback_status'] == 'not_run'
            assert wb_body['auto_reupload_allowed'] is True
            assert chooser.files == []
            assert own_page.row_clicks == []
            assert own_page.closed is True
            assert user_tab.closed is False

            rows = list(
                (
                    await async_db_session.execute(
                        select(Main34Writeback).where(
                            Main34Writeback.workbench_item_id == item.id
                        )
                    )
                ).scalars()
            )
            assert len(rows) == 1
            assert rows[0].status == 'pending_writeback'
            assert rows[0].gate_code == 'store_mismatch'

            # Re-open fresh own-tab driver for manual post-publish readback on a
            # pending_publish item carrying recorded expected slot identity.
            item_rb = Main34Item(
                store_id=store.id,
                item_id='100000000002',
                title='External Pending Publish Item',
                source_images=json.dumps([f'{CDN_BASE}/src_1.jpg']),
                current_3_4_images='[]',
                status=WorkbenchItemStatus.PENDING_PUBLISH.value,
            )
            async_db_session.add(item_rb)
            await async_db_session.flush()
            cand_rb_path = (
                ws_root / 'main_3_4' / 'router-ext-tb' / '1_100000000002_1.jpg'
            )
            cand_rb_path.write_bytes(b'jpeg-slot-1')
            cand_rb = Main34Candidate(
                workbench_item_id=item_rb.id,
                store_id=store.id,
                item_id='100000000002',
                image_path=str(cand_rb_path),
                reference_images=json.dumps([f'{CDN_BASE}/src_1.jpg']),
                ai_review=json.dumps({'verdict': 'pass'}),
                human_review=json.dumps({'decision': 'approve', 'note': 'ok'}),
            )
            async_db_session.add(cand_rb)
            await async_db_session.flush()
            wb_pub = Main34Writeback(
                workbench_item_id=item_rb.id,
                store_id=store.id,
                item_id='100000000002',
                candidate_id=cand_rb.candidate_id,
                before_snapshot=json.dumps({
                    'store_name': store.name,
                    'item_id': '100000000002',
                    'images_3_4': [],
                    'empty_slot_count': 5,
                }),
                after_snapshot=json.dumps({
                    'expected_slots': [
                        {
                            'slot_index': 1,
                            'expected_url': (
                                f'{CDN_BASE}/O1CN01slot1_!!100000000002.jpg'
                            ),
                            'expected_image_id': 'img-1',
                            'candidate_id': cand_rb.candidate_id,
                            'local_path': str(cand_rb_path),
                        }
                    ],
                }),
                status='pending_publish',
                gate_resolution='human_required',
                gate_code='publish_confirmation_required',
                expected_url=f'{CDN_BASE}/O1CN01slot1_!!100000000002.jpg',
                expected_image_id='img-1',
                auto_reupload_allowed=False,
            )
            async_db_session.add(wb_pub)
            await async_db_session.commit()

            drv_rb, own_page_rb, _ = make_writeback_cdp_driver(
                item_id='100000000002',
                uploaded_src=f'{CDN_BASE}/O1CN01slot1_!!100000000002.jpg',
            )
            own_page_rb.context.pages = [user_tab, own_page_rb]
            app.dependency_overrides[wiring.get_session_connector] = lambda: (
                lambda _port: drv_rb
            )
            rb_resp = await authenticated_client.post(
                f'/api/stores/{store.id}/main-3-4/items/100000000002/readback',
                json={'candidate_id': cand_rb.candidate_id},
            )
            assert rb_resp.status_code == 200, rb_resp.text
            rb_body = rb_resp.json()
            assert rb_body['readback_status'] == 'matched'
            assert rb_body['item']['status'] == 'done'
            assert own_page_rb.closed is True
            assert user_tab.closed is False
        finally:
            app.dependency_overrides.pop(wiring.get_browser_manager, None)
            app.dependency_overrides.pop(wiring.get_session_connector, None)

    async def test_keepalive_tick_skips_external_browser_without_aborting_tick(
        self, async_db_session, tmp_path, monkeypatch
    ) -> None:
        """P2-2: external browser store must not raise OSError or skip later stores."""
        from datetime import UTC, datetime  # noqa: PLC0415

        from app.scheduler import taobao_keepalive as tk  # noqa: PLC0415

        monkeypatch.setattr(tk, '_KEEPALIVE_DIR', tmp_path / 'keepalive')

        ext_store = _make_store_obj(
            'store-01-ext', 'ext-tb', external_cdp_port=9222
        )
        mgd_store = _make_store_obj('store-02-mgd', 'mgd-tb')
        async_db_session.add_all([ext_store, mgd_store])
        await async_db_session.commit()

        mgr = BrowserManager()
        mgr.attach_external_session(ext_store.id, 9222, alive=True)
        mgr._active_sessions[mgd_store.id] = BrowserSessionInfo(cdp_port=9300)

        opened_tabs: list[str] = []

        async def _fake_open_keepalive_tab(store_id: str, url: str):
            opened_tabs.append(store_id)
            if store_id == mgd_store.id:

                async def _send(method, params):
                    return {
                        'result': {
                            'value': {'href': url, 'readyState': 'complete'}
                        }
                    }

                async def _close():
                    return None

                return _send, _close
            return None

        monkeypatch.setattr(mgr, 'open_keepalive_tab', _fake_open_keepalive_tab)
        monkeypatch.setattr('app.browser.manager.browser_manager', mgr)

        class _DbCtx:
            async def __aenter__(self):
                return async_db_session

            async def __aexit__(self, *a):
                return False

        monkeypatch.setattr('app.database.async_session', lambda: _DbCtx())
        # Force both stores due in this single tick and avoid sleep/cookie I/O.
        monkeypatch.setattr(tk, 'slot_due', lambda *_a, **_kw: True)
        monkeypatch.setattr(
            tk, 'check_store_login', mock.AsyncMock(return_value=False)
        )
        monkeypatch.setattr(
            tk.cookie_vault, 'CookieVault', lambda *_a, **_kw: None
        )

        # Should process both stores cleanly: ext_store skipped without OSError,
        # mgd_store still runs keepalive in the same tick!
        orig_sweep = tk.sweep_due_stores
        now = datetime(2026, 11, 24, 10, 0, 10, tzinfo=UTC)

        async def _sweep_now(*args, **kwargs):
            kwargs['now'] = now
            return await orig_sweep(*args, **kwargs)

        monkeypatch.setattr(tk, 'sweep_due_stores', _sweep_now)

        count = await tk.keepalive_tick(timezone=UTC)
        assert count == 2
        assert opened_tabs == [mgd_store.id]
