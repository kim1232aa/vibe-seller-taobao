"""Offline unit tests for external CDP probing, ownership, safety gates, and routes."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import psutil
import pytest
from sqlalchemy import create_engine, text

from app.auth import create_token
from app.browser import external_cdp
from app.browser.manager import BrowserManager
from app.config import AI_BOT_ROLE, AI_BOT_USER_ID
from app.database import _ensure_added_columns  # noqa: PLC2701
from app.main import app
from app.models.store import Store
from app.models.user import User
from app.routers import external_browser as ext_router

pytestmark = pytest.mark.unit


class FakeResp:
    def __init__(
        self,
        status_code: int = 200,
        json_data: object = None,
        json_error: Exception | None = None,
    ) -> None:
        self.status_code = status_code
        self._json_data = json_data
        self._json_error = json_error

    def json(self) -> object:
        if self._json_error is not None:
            raise self._json_error
        return self._json_data


class FakeHttpClient:
    def __init__(self, responses: dict[str, FakeResp | Exception]) -> None:
        self._responses = responses
        self.calls: list[tuple[str, str]] = []

    async def get(self, url: str) -> FakeResp:
        self.calls.append(('GET', url))
        item = self._responses.get(url)
        if item is None:
            raise httpx.ConnectError(f'connection refused: {url}')
        if isinstance(item, Exception):
            raise item
        return item


def _own(
    ownership: str = 'other',
    *,
    pid: int | None = 4242,
    user_data_dir: str | None = '/tmp/user-chrome-profile',
    listen_address: str | None = '127.0.0.1',
    non_loopback_only: bool = False,
    remote_allow_origins_warning: bool = False,
) -> external_cdp.PortOwnershipInfo:
    return external_cdp.PortOwnershipInfo(
        ownership=ownership,  # type: ignore[arg-type]
        pid=pid,
        user_data_dir=user_data_dir,
        listen_address=listen_address,
        non_loopback_only=non_loopback_only,
        remote_allow_origins_warning=remote_allow_origins_warning,
        checked_at='2026-11-24T00:00:00+00:00',
    )


def _version_ok(port: int = 9222) -> FakeResp:
    return FakeResp(
        200,
        {
            'Browser': 'Chrome/136.0.7103.93',
            'Protocol-Version': '1.3',
            'webSocketDebuggerUrl': (
                f'ws://127.0.0.1:{port}/devtools/browser/fake-guid'
            ),
        },
    )


async def _mk_store(
    db, *, name: str, platforms: list[str], countries: list[str]
) -> Store:
    pc = {p: countries for p in platforms}
    store = Store(
        name=name,
        browser_backend='chrome',
        browser_config='{}',
        platforms=json.dumps(platforms),
        countries=json.dumps(countries),
        platform_countries=json.dumps(pc),
    )
    db.add(store)
    await db.commit()
    await db.refresh(store)
    return store


class TestValidationAndSanitization:
    @pytest.mark.parametrize(
        'bad_host',
        ['localhost', '0.0.0.0', '::1', '192.168.1.10', 'example.com', '', 127],
    )
    def test_rejects_non_loopback_and_hostnames(self, bad_host) -> None:
        with pytest.raises(ValueError):
            external_cdp.validate_loopback_host(bad_host)

    def test_accepts_only_exact_127_0_0_1(self) -> None:
        assert external_cdp.validate_loopback_host('127.0.0.1') == '127.0.0.1'

    @pytest.mark.parametrize(
        'bad_port', [0, -1, 65536, 99999, True, False, '9222']
    )
    def test_rejects_invalid_ports(self, bad_port) -> None:
        with pytest.raises(ValueError):
            external_cdp.validate_cdp_port(bad_port)

    def test_ws_url_requires_loopback_and_exact_port(self) -> None:
        ok = 'ws://127.0.0.1:9222/devtools/browser/abc'
        assert external_cdp.validate_cdp_ws_url(ok, 9222) == ok
        assert external_cdp.validate_cdp_ws_url(ok, 9223) is None
        assert (
            external_cdp.validate_cdp_ws_url(
                'ws://localhost:9222/devtools/browser/abc', 9222
            )
            is None
        )
        assert (
            external_cdp.validate_cdp_ws_url(
                'ws://192.168.1.5:9222/devtools/browser/abc', 9222
            )
            is None
        )
        assert (
            external_cdp.validate_cdp_ws_url(
                'http://127.0.0.1:9222/devtools/browser/abc', 9222
            )
            is None
        )
        assert (
            external_cdp.validate_cdp_ws_url(
                'ws://user:pass@127.0.0.1:9222/devtools/browser/abc', 9222
            )
            is None
        )

    def test_meta_sanitizer_drops_cookies_tokens_and_cmdline(self) -> None:
        dirty = {
            'pid': 1234,
            'user_data_dir': '/tmp/profile',
            'bound_at': '2026-11-24T00:00:00+00:00',
            'ownership': 'other',
            'cookies': [{'name': 'cookie2', 'value': 'secret'}],
            'token': 'vst_secret',
            'cmdline': ['chrome', '--proxy-server=http://u:p@1.2.3.4:8080'],
        }
        cleaned = external_cdp.sanitize_external_cdp_meta(dirty)
        assert cleaned == {
            'pid': 1234,
            'user_data_dir': '/tmp/profile',
            'bound_at': '2026-11-24T00:00:00+00:00',
            'ownership': 'other',
        }
        assert set(cleaned.keys()) == {
            'pid',
            'user_data_dir',
            'bound_at',
            'ownership',
        }


class TestProbeExternalCdp:
    async def test_unreachable_port(self) -> None:
        client = FakeHttpClient({})
        res = await external_cdp.probe_external_cdp(
            9222,
            client=client,
            ownership_inspector=lambda _p: _own(
                'unknown', pid=None, user_data_dir=None
            ),
        )
        assert res.alive is False
        assert res.is_cdp_browser is False
        assert res.status == 'unreachable'
        assert client.calls == [('GET', 'http://127.0.0.1:9222/json/version')]

    async def test_not_a_browser_non_json_and_missing_fields(self) -> None:
        html_client = FakeHttpClient({
            'http://127.0.0.1:9222/json/version': FakeResp(
                200, json_error=ValueError('<html>hi</html>')
            )
        })
        r1 = await external_cdp.probe_external_cdp(
            9222,
            client=html_client,
            ownership_inspector=lambda _p: _own('unknown'),
        )
        assert r1.alive is True
        assert r1.is_cdp_browser is False
        assert r1.status == 'not_browser'

        bad_json_client = FakeHttpClient({
            'http://127.0.0.1:9222/json/version': FakeResp(200, {'ok': True})
        })
        r2 = await external_cdp.probe_external_cdp(
            9222,
            client=bad_json_client,
            ownership_inspector=lambda _p: _own('unknown'),
        )
        assert r2.alive is True
        assert r2.is_cdp_browser is False
        assert r2.status == 'not_browser'

    async def test_unsafe_ws_url_and_non_loopback_listener_rejected(
        self,
    ) -> None:
        bad_ws_client = FakeHttpClient({
            'http://127.0.0.1:9222/json/version': FakeResp(
                200,
                {
                    'Browser': 'Chrome/136.0',
                    'Protocol-Version': '1.3',
                    'webSocketDebuggerUrl': (
                        'ws://192.168.1.9:9222/devtools/browser/abc'
                    ),
                },
            )
        })
        res = await external_cdp.probe_external_cdp(
            9222,
            client=bad_ws_client,
            ownership_inspector=lambda _p: _own('other'),
        )
        assert res.is_cdp_browser is False
        assert res.ws_url_valid is False
        assert res.status == 'unsafe_endpoint'

        never_called = FakeHttpClient({})
        res_nl = await external_cdp.probe_external_cdp(
            9222,
            client=never_called,
            ownership_inspector=lambda _p: _own(
                'unknown', listen_address='192.168.1.20', non_loopback_only=True
            ),
        )
        assert res_nl.status == 'unsafe_endpoint'
        assert never_called.calls == []

    async def test_no_qianniu_page_open(self) -> None:
        client = FakeHttpClient({
            'http://127.0.0.1:9222/json/version': _version_ok(9222),
            'http://127.0.0.1:9222/json/list': FakeResp(
                200,
                [
                    {'type': 'page', 'title': 'Blank', 'url': 'about:blank'},
                    {
                        'type': 'page',
                        'title': 'Docs',
                        'url': 'https://example.com/',
                    },
                    {
                        'type': 'service_worker',
                        'title': 'SW',
                        'url': 'https://myseller.taobao.com/sw.js',
                    },
                ],
            ),
        })
        res = await external_cdp.probe_external_cdp(
            9222, client=client, ownership_inspector=lambda _p: _own('other')
        )
        assert res.alive is True
        assert res.is_cdp_browser is True
        assert res.browser == 'Chrome/136.0.7103.93'
        assert res.protocol_version == '1.3'
        assert res.total_pages == 2
        assert res.taobao_pages == ()
        assert res.has_qianniu_page is False
        assert res.login_wall_detected is False
        assert res.status == 'no_qianniu_page'
        assert client.calls == [
            ('GET', 'http://127.0.0.1:9222/json/version'),
            ('GET', 'http://127.0.0.1:9222/json/list'),
        ]

    async def test_login_wall_detected(self) -> None:
        client = FakeHttpClient({
            'http://127.0.0.1:9222/json/version': _version_ok(9222),
            'http://127.0.0.1:9222/json/list': FakeResp(
                200,
                [
                    {
                        'type': 'page',
                        'title': '千牛登录',
                        'url': (
                            'https://loginmyseller.taobao.com/'
                            '?redirect_url=https%3A%2F%2Fmyseller.taobao.com'
                        ),
                    }
                ],
            ),
        })
        res = await external_cdp.probe_external_cdp(
            9222, client=client, ownership_inspector=lambda _p: _own('other')
        )
        assert res.is_cdp_browser is True
        assert res.login_wall_detected is True
        assert res.has_qianniu_page is False
        assert res.status == 'login_wall'
        assert len(res.taobao_pages) == 1
        assert res.taobao_pages[0].is_login_wall is True
        assert res.taobao_pages[0].is_seller_page is False

    async def test_ready_with_qianniu_seller_pages(self) -> None:
        client = FakeHttpClient({
            'http://127.0.0.1:9222/json/version': _version_ok(9222),
            'http://127.0.0.1:9222/json/list': FakeResp(
                200,
                [
                    {
                        'type': 'page',
                        'title': '千牛素材中心',
                        'url': 'https://myseller.taobao.com/home.htm/SellManage/all_sucai',
                    },
                    {
                        'type': 'page',
                        'title': '直通车',
                        'url': 'https://subway.simba.taobao.com/index.jsp',
                    },
                ],
            ),
        })
        res = await external_cdp.probe_external_cdp(
            9222, client=client, ownership_inspector=lambda _p: _own('other')
        )
        assert res.status == 'ready'
        assert res.has_qianniu_page is True
        assert res.login_wall_detected is False
        assert len(res.taobao_pages) == 2
        assert all(p.is_seller_page for p in res.taobao_pages)


class TestPortOwnershipInspection:
    def test_classifies_mine_other_unknown_and_remote_allow_origins(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        mine_dir = (tmp_path / 'store-a').resolve()
        other_dir = (tmp_path / 'user-chrome').resolve()
        mine_dir.mkdir()
        other_dir.mkdir()

        def _fake_conns(kind='tcp'):
            return [
                SimpleNamespace(
                    status=psutil.CONN_LISTEN,
                    laddr=SimpleNamespace(ip='127.0.0.1', port=9222),
                    pid=777,
                )
            ]

        monkeypatch.setattr(psutil, 'net_connections', _fake_conns)

        # 1. mine
        monkeypatch.setattr(
            psutil,
            'Process',
            lambda _pid: SimpleNamespace(
                cmdline=lambda: [
                    'chrome',
                    '--remote-debugging-port=9222',
                    f'--user-data-dir={mine_dir}',
                ]
            ),
        )
        r_mine = external_cdp._inspect_port_ownership_sync(
            9222, mine_dir, 'linux'
        )
        assert r_mine.ownership == 'mine'
        assert r_mine.pid == 777
        assert r_mine.remote_allow_origins_warning is False

        # 2. other + --remote-allow-origins warning
        monkeypatch.setattr(
            psutil,
            'Process',
            lambda _pid: SimpleNamespace(
                cmdline=lambda: [
                    'chrome',
                    '--remote-debugging-port=9222',
                    f'--user-data-dir={other_dir}',
                    '--remote-allow-origins=*',
                ]
            ),
        )
        r_other = external_cdp._inspect_port_ownership_sync(
            9222, mine_dir, 'linux'
        )
        assert r_other.ownership == 'other'
        assert r_other.pid == 777
        assert r_other.remote_allow_origins_warning is True

        # 3. unknown when AccessDenied on Process.cmdline
        def _deny(_pid):
            raise psutil.AccessDenied(_pid)

        monkeypatch.setattr(psutil, 'Process', _deny)
        r_unk = external_cdp._inspect_port_ownership_sync(
            9222, mine_dir, 'linux'
        )
        assert r_unk.ownership == 'unknown'
        assert r_unk.pid == 777

    @pytest.mark.parametrize(
        'listen_ips,expected_addr',
        [
            (['0.0.0.0'], '0.0.0.0'),
            (['::'], '::'),
            (['127.0.0.1', '192.168.1.5'], '192.168.1.5'),
            (['192.168.1.5'], '192.168.1.5'),
        ],
    )
    async def test_rejects_wildcard_and_dual_non_loopback_listeners(
        self, listen_ips, expected_addr, tmp_path: Path, monkeypatch
    ) -> None:
        other_dir = (tmp_path / 'ext').resolve()
        other_dir.mkdir()
        monkeypatch.setattr(
            psutil,
            'net_connections',
            lambda kind='tcp': [
                SimpleNamespace(
                    status=psutil.CONN_LISTEN,
                    laddr=SimpleNamespace(ip=ip, port=9222),
                    pid=777,
                )
                for ip in listen_ips
            ],
        )
        monkeypatch.setattr(
            psutil,
            'Process',
            lambda _pid: SimpleNamespace(
                cmdline=lambda: [
                    'chrome',
                    '--remote-debugging-port=9222',
                    f'--user-data-dir={other_dir}',
                ]
            ),
        )
        own = external_cdp._inspect_port_ownership_sync(9222, None, 'linux')
        assert own.non_loopback_exposed is True
        assert own.listen_address == expected_addr

        never_called = FakeHttpClient({})
        res = await external_cdp.probe_external_cdp(
            9222,
            client=never_called,
            ownership_inspector=lambda _p, _d=None: own,
        )
        assert res.status == 'unsafe_endpoint'
        assert res.is_cdp_browser is False
        assert never_called.calls == []

    def test_accepts_strict_loopback_dual_stack(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        other_dir = (tmp_path / 'ext').resolve()
        other_dir.mkdir()
        monkeypatch.setattr(
            psutil,
            'net_connections',
            lambda kind='tcp': [
                SimpleNamespace(
                    status=psutil.CONN_LISTEN,
                    laddr=SimpleNamespace(ip=ip, port=9222),
                    pid=777,
                )
                for ip in ('127.0.0.1', '::1')
            ],
        )
        monkeypatch.setattr(
            psutil,
            'Process',
            lambda _pid: SimpleNamespace(
                cmdline=lambda: [
                    'chrome',
                    '--remote-debugging-port=9222',
                    f'--user-data-dir={other_dir}',
                ]
            ),
        )
        own = external_cdp._inspect_port_ownership_sync(9222, None, 'linux')
        assert own.non_loopback_exposed is False
        assert own.non_loopback_only is False
        assert own.listen_address == '127.0.0.1'
        assert own.ownership == 'other'


class TestExternalBrowserRoutes:
    async def test_requires_auth(
        self, async_client: httpx.AsyncClient, async_db_session
    ) -> None:
        tb = await _mk_store(
            async_db_session,
            name='tb-unauth',
            platforms=['taobao'],
            countries=['CN'],
        )
        unauth_put = await async_client.put(
            f'/api/stores/{tb.id}/external-browser', json={'cdp_port': 9222}
        )
        assert unauth_put.status_code == 401
        unauth_probe = await async_client.post(
            f'/api/stores/{tb.id}/external-browser/probe',
            json={'cdp_port': 9222},
        )
        assert unauth_probe.status_code == 401

    async def test_bind_validation_and_ai_bot_403_and_probe_no_save(
        self,
        authenticated_client: httpx.AsyncClient,
        async_db_session,
    ) -> None:
        tb = await _mk_store(
            async_db_session,
            name='tb-ext',
            platforms=['taobao'],
            countries=['CN'],
        )
        amz = await _mk_store(
            async_db_session,
            name='amz-ext',
            platforms=['amazon'],
            countries=['US'],
        )

        mgr = BrowserManager()
        client = FakeHttpClient({
            'http://127.0.0.1:9222/json/version': _version_ok(9222),
            'http://127.0.0.1:9222/json/list': FakeResp(
                200,
                [
                    {
                        'type': 'page',
                        'title': '千牛工作台',
                        'url': 'https://myseller.taobao.com/home.htm',
                    }
                ],
            ),
        })
        app.dependency_overrides[ext_router.get_external_browser_manager] = (
            lambda: mgr
        )
        app.dependency_overrides[ext_router.get_external_cdp_client] = lambda: (
            client
        )
        app.dependency_overrides[ext_router.get_ownership_inspector] = lambda: (
            lambda _p, _d=None: _own('unknown', pid=None, user_data_dir=None)
        )
        try:
            # Seed ai_bot user in test DB so JWT resolves to role='ai_bot' -> 403
            if await async_db_session.get(User, AI_BOT_USER_ID) is None:
                async_db_session.add(
                    User(
                        id=AI_BOT_USER_ID,
                        username='ai_bot',
                        email='ai@vibe-seller.local',
                        password_hash='disabled',
                        role=AI_BOT_ROLE,
                    )
                )
                await async_db_session.commit()

            # Fresh client carrying ONLY ai_bot Bearer token -> 403 on PUT/DELETE/probe
            bot_token = create_token(AI_BOT_USER_ID, AI_BOT_ROLE)
            bot_headers = {'Authorization': f'Bearer {bot_token}'}
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url='http://test',
            ) as bot_client:
                r_bot_put = await bot_client.put(
                    f'/api/stores/{tb.id}/external-browser',
                    json={'cdp_port': 9222},
                    headers=bot_headers,
                )
                assert r_bot_put.status_code == 403
                r_bot_del = await bot_client.delete(
                    f'/api/stores/{tb.id}/external-browser',
                    headers=bot_headers,
                )
                assert r_bot_del.status_code == 403
                r_bot_probe = await bot_client.post(
                    f'/api/stores/{tb.id}/external-browser/probe',
                    json={'cdp_port': 9222},
                    headers=bot_headers,
                )
                assert r_bot_probe.status_code == 403

            # Non-Taobao store -> 400
            r_amz = await authenticated_client.put(
                f'/api/stores/{amz.id}/external-browser',
                json={'cdp_port': 9222},
            )
            assert r_amz.status_code == 400
            r_amz_probe = await authenticated_client.post(
                f'/api/stores/{amz.id}/external-browser/probe',
                json={'cdp_port': 9222},
            )
            assert r_amz_probe.status_code == 400

            # Non-loopback host & out-of-range / boolean ports rejected
            for payload in (
                {'cdp_port': 9222, 'host': 'localhost'},
                {'cdp_port': 9222, 'host': '192.168.1.5'},
                {'cdp_port': 9222, 'host': '0.0.0.0'},
                {'cdp_port': 0},
                {'cdp_port': 65536},
                {'cdp_port': -5},
                {'cdp_port': True},
            ):
                bad = await authenticated_client.put(
                    f'/api/stores/{tb.id}/external-browser', json=payload
                )
                assert bad.status_code in (400, 422), (payload, bad.text)

            # POST /probe succeeds WITHOUT persisting external_cdp_port
            r_probe = await authenticated_client.post(
                f'/api/stores/{tb.id}/external-browser/probe',
                json={'cdp_port': 9222},
            )
            assert r_probe.status_code == 200
            pbody = r_probe.json()
            assert pbody['status'] == 'ready'
            assert pbody['browser'] == 'Chrome/136.0.7103.93'
            assert pbody['has_qianniu_page'] is True
            assert pbody['login_wall_detected'] is False
            assert pbody['ownership'] == 'unknown'

            await async_db_session.refresh(tb)
            assert tb.external_cdp_port is None
            assert mgr.get_cdp_port(tb.id) is None

            # PUT binds port even with ownership='unknown' and exposes ownership
            r_bind = await authenticated_client.put(
                f'/api/stores/{tb.id}/external-browser',
                json={'cdp_port': 9222},
            )
            assert r_bind.status_code == 200, r_bind.text
            bbody = r_bind.json()
            assert bbody['external_cdp_port'] == 9222
            assert bbody['host'] == '127.0.0.1'
            assert bbody['ownership'] == 'unknown'
            assert bbody['active_session_source'] == 'external'
            assert set(bbody['meta'].keys()) == {
                'pid',
                'user_data_dir',
                'bound_at',
                'ownership',
            }
            assert mgr.get_cdp_port(tb.id) == 9222

            # GET /api/stores/{id} surfaces external_cdp_port & sanitized meta
            r_store = await authenticated_client.get(f'/api/stores/{tb.id}')
            assert r_store.status_code == 200
            assert r_store.json()['external_cdp_port'] == 9222
            assert r_store.json()['external_cdp_meta']['ownership'] == 'unknown'

            # DELETE unbinds cleanly and returns manual-close notice
            r_unbind = await authenticated_client.delete(
                f'/api/stores/{tb.id}/external-browser'
            )
            assert r_unbind.status_code == 200
            ubody = r_unbind.json()
            assert ubody['ok'] is True
            assert ubody['external_cdp_port'] is None
            assert '外部浏览器，请手动关闭' in ubody['message']
            assert mgr.get_cdp_port(tb.id) is None
        finally:
            app.dependency_overrides.pop(
                ext_router.get_external_browser_manager, None
            )
            app.dependency_overrides.pop(
                ext_router.get_external_cdp_client, None
            )
            app.dependency_overrides.pop(
                ext_router.get_ownership_inspector, None
            )

    async def test_bind_conflict_returns_409_for_cross_store_and_managed_session(
        self,
        authenticated_client: httpx.AsyncClient,
        async_db_session,
    ) -> None:
        from app.browser.base import BrowserSessionInfo  # noqa: PLC0415

        store_a = await _mk_store(
            async_db_session,
            name='tb-shop-a',
            platforms=['taobao'],
            countries=['CN'],
        )
        store_b = await _mk_store(
            async_db_session,
            name='tb-shop-b',
            platforms=['taobao'],
            countries=['CN'],
        )
        store_c = await _mk_store(
            async_db_session,
            name='tb-shop-c',
            platforms=['tmall'],
            countries=['CN'],
        )

        mgr = BrowserManager()
        client = FakeHttpClient({
            'http://127.0.0.1:9222/json/version': _version_ok(9222),
            'http://127.0.0.1:9222/json/list': FakeResp(200, []),
            'http://127.0.0.1:9300/json/version': _version_ok(9300),
            'http://127.0.0.1:9300/json/list': FakeResp(200, []),
            'http://127.0.0.1:9225/json/version': _version_ok(9225),
            'http://127.0.0.1:9225/json/list': FakeResp(200, []),
        })
        app.dependency_overrides[ext_router.get_external_browser_manager] = (
            lambda: mgr
        )
        app.dependency_overrides[ext_router.get_external_cdp_client] = lambda: (
            client
        )
        app.dependency_overrides[ext_router.get_ownership_inspector] = lambda: (
            lambda _p, _d=None: _own('other')
        )
        try:
            # 1. Store A binds 9222 -> 200
            r_a = await authenticated_client.put(
                f'/api/stores/{store_a.id}/external-browser',
                json={'cdp_port': 9222},
            )
            assert r_a.status_code == 200
            assert mgr.get_cdp_port(store_a.id) == 9222

            # Idempotent re-bind by Store A on its own port -> 200
            r_a2 = await authenticated_client.put(
                f'/api/stores/{store_a.id}/external-browser',
                json={'cdp_port': 9222},
            )
            assert r_a2.status_code == 200

            # 2. Store B tries to bind Store A's port 9222 -> 409 naming Store A
            r_b = await authenticated_client.put(
                f'/api/stores/{store_b.id}/external-browser',
                json={'cdp_port': 9222},
            )
            assert r_b.status_code == 409
            assert 'tb-shop-a' in r_b.json()['detail']
            await async_db_session.refresh(store_b)
            assert store_b.external_cdp_port is None
            assert mgr.get_cdp_port(store_b.id) is None

            # 3. Store C has an active managed browser on 9300
            mgr._active_sessions[store_c.id] = BrowserSessionInfo(cdp_port=9300)

            # 3a. Store C itself trying to bind any external port -> 409
            r_c_self = await authenticated_client.put(
                f'/api/stores/{store_c.id}/external-browser',
                json={'cdp_port': 9225},
            )
            assert r_c_self.status_code == 409
            await async_db_session.refresh(store_c)
            assert store_c.external_cdp_port is None

            # 3b. Store B trying to bind Store C's managed port 9300 -> 409
            r_b_managed = await authenticated_client.put(
                f'/api/stores/{store_b.id}/external-browser',
                json={'cdp_port': 9300},
            )
            assert r_b_managed.status_code == 409
            assert 'tb-shop-c' in r_b_managed.json()['detail']
            await async_db_session.refresh(store_b)
            assert store_b.external_cdp_port is None

            # 4. Wildcard 0.0.0.0 listener -> probe warns & PUT returns 400
            app.dependency_overrides[ext_router.get_ownership_inspector] = (
                lambda: (
                    lambda _p, _d=None: external_cdp.PortOwnershipInfo(
                        ownership='other',
                        pid=4242,
                        user_data_dir='/tmp/ext',
                        listen_address='0.0.0.0',
                        non_loopback_only=True,
                        non_loopback_exposed=True,
                        checked_at='2026-11-24T00:00:00+00:00',
                    )
                )
            )
            r_probe_nl = await authenticated_client.post(
                f'/api/stores/{store_b.id}/external-browser/probe',
                json={'cdp_port': 9225},
            )
            assert r_probe_nl.status_code == 200
            assert r_probe_nl.json()['status'] == 'unsafe_endpoint'
            assert (
                r_probe_nl.json()['ownership_detail']['non_loopback_warning']
                is True
            )
            r_bind_nl = await authenticated_client.put(
                f'/api/stores/{store_b.id}/external-browser',
                json={'cdp_port': 9225},
            )
            assert r_bind_nl.status_code == 400
        finally:
            app.dependency_overrides.pop(
                ext_router.get_external_browser_manager, None
            )
            app.dependency_overrides.pop(
                ext_router.get_external_cdp_client, None
            )
            app.dependency_overrides.pop(
                ext_router.get_ownership_inspector, None
            )


def test_database_migration_adds_external_cdp_columns_idempotently() -> None:
    eng = create_engine('sqlite:///:memory:')
    with eng.begin() as conn:
        conn.execute(
            text(
                'CREATE TABLE stores (id TEXT PRIMARY KEY, name TEXT NOT NULL)'
            )
        )
        conn.execute(text('CREATE TABLE schedules (id TEXT PRIMARY KEY)'))
        conn.execute(text('CREATE TABLE tasks (id TEXT PRIMARY KEY)'))
        conn.execute(text('CREATE TABLE users (id TEXT PRIMARY KEY)'))
        conn.execute(text('CREATE TABLE wecom_bots (id TEXT PRIMARY KEY)'))
        conn.execute(text('CREATE TABLE email_accounts (id TEXT PRIMARY KEY)'))
        # M34/M35 (merged before M38) also ALTER these two tables on boot.
        conn.execute(text('CREATE TABLE main_3_4_items (id TEXT PRIMARY KEY)'))
        conn.execute(
            text(
                'CREATE TABLE main_3_4_candidates ('
                'candidate_id TEXT PRIMARY KEY, item_id TEXT, image_path TEXT,'
                ' generation_note TEXT)'
            )
        )
        _ensure_added_columns(conn)
        _ensure_added_columns(conn)  # idempotent second run
        cols = {
            row[1]
            for row in conn.exec_driver_sql(
                'PRAGMA table_info(stores)'
            ).fetchall()
        }
        assert 'external_cdp_port' in cols
        assert 'external_cdp_meta' in cols
    eng.dispose()
