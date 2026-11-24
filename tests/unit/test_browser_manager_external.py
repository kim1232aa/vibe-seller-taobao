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
        self, async_db_session
    ) -> None:
        from app.main_3_4 import wiring  # noqa: PLC0415
        from app.main_3_4.sucai_transport import (  # noqa: PLC0415
            SucaiWritebackTransport,
        )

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
            assert isinstance(contract.transport, SucaiWritebackTransport)
            assert type(contract.transport) is not SucaiWritebackTransport
            await contract.transport.read_item_snapshot(store.id, '100001')
            await contract.transport.reload_and_read_snapshot(
                store.id, '100001'
            )
            for close in closers:
                await close()

        assert seen_actions == [
            'open_tab',
            'navigate_own_tab',
            'reload_own_tab',
            'close_own_tab',
        ]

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
