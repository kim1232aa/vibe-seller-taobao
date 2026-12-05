"""Unit tests for proxy port probing and ChromeBackend/BrowserManager cleanup."""

import asyncio
from contextlib import ExitStack
import socket
from unittest import mock

import pytest

from app.browser import chrome
from app.browser.base import BrowserSessionInfo
from app.browser.chrome import ChromeBackend
from app.browser.manager import BrowserManager
from app.config import LOCALHOST
from app.models.app_settings import AppSettings

pytestmark = pytest.mark.unit


def _bind_localhost(port: int) -> socket.socket:
    """Bind a listening socket on LOCALHOST without SO_REUSEADDR."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind((LOCALHOST, port))
    sock.listen(1)
    return sock


def _find_consecutive_free_ports(count: int, start: int = 44000) -> list[int]:
    """Find *count* consecutive free ports on LOCALHOST."""
    port = start
    while port + count <= 65535:
        held: list[socket.socket] = []
        try:
            for offset in range(count):
                s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                s.bind((LOCALHOST, port + offset))
                held.append(s)
            return [port + offset for offset in range(count)]
        except OSError:
            port += len(held) + 1
        finally:
            for s in held:
                s.close()
    raise AssertionError('Could not find consecutive free ports for test')


def _make_store(store_id: str = 'store-1', name: str = 'Test Store'):
    store = mock.MagicMock()
    store.id = store_id
    store.name = name
    store.browser_backend = 'chrome'
    store.browser_config = '{}'
    store.ziniao_account_id = None
    store.browser_oauth = None
    store.platforms = '[]'
    return store


def _make_empty_db():
    db = mock.AsyncMock()
    db.execute = mock.AsyncMock(
        return_value=mock.MagicMock(
            scalar_one_or_none=mock.MagicMock(return_value=None)
        )
    )
    db.get = mock.AsyncMock(return_value=None)
    return db


class TestAllocateProxyPort:
    """Port probing and exhaustion handling in BrowserManager."""

    def test_proxy_port_skips_occupied_port_on_localhost(self):
        p0, p1 = _find_consecutive_free_ports(2)
        mgr = BrowserManager()
        mgr._next_proxy_port = p0

        with _bind_localhost(p0):
            allocated = mgr._allocate_proxy_port('store-a')

        assert allocated == p1
        assert mgr._proxy_ports['store-a'] == p1
        assert mgr._next_proxy_port == p1 + 1

    def test_proxy_port_skips_permission_error_port(self, monkeypatch):
        p0, p1 = _find_consecutive_free_ports(2)
        mgr = BrowserManager()
        mgr._next_proxy_port = p0

        real_socket = socket.socket

        class _PortSocket:
            def __init__(self, *args, **kwargs):
                self._sock = real_socket(*args, **kwargs)

            def __enter__(self):
                self._sock.__enter__()
                return self

            def __exit__(self, *exc):
                return self._sock.__exit__(*exc)

            def bind(self, addr):
                if addr == (LOCALHOST, p0):
                    raise PermissionError(13, 'Port excluded')
                return self._sock.bind(addr)

        monkeypatch.setattr(socket, 'socket', _PortSocket)
        allocated = mgr._allocate_proxy_port('store-a')

        assert allocated == p1

    def test_proxy_port_existing_port_occupied_allocates_new_port(self):
        occupied_port, free_port = _find_consecutive_free_ports(2)
        mgr = BrowserManager()
        mgr._next_proxy_port = free_port

        with _bind_localhost(occupied_port):
            allocated = mgr._allocate_proxy_port(
                'store-a', existing_port=occupied_port
            )

        assert allocated == free_port
        assert allocated != occupied_port
        assert mgr._proxy_ports['store-a'] == free_port

    def test_proxy_port_existing_port_reused_when_free(self):
        (free_port,) = _find_consecutive_free_ports(1, start=44500)
        mgr = BrowserManager()
        allocated = mgr._allocate_proxy_port('store-a', existing_port=free_port)
        assert allocated == free_port
        assert mgr._next_proxy_port == free_port + 1

    def test_proxy_port_exhaustion_raises_clear_error(self):
        base = 45000
        mgr = BrowserManager()
        mgr._next_proxy_port = base

        with ExitStack() as stack:
            for port in range(base, base + 50):
                try:
                    stack.enter_context(_bind_localhost(port))
                except OSError:
                    # Already bound externally — still counts as occupied.
                    pass

            with pytest.raises(RuntimeError) as exc_info:
                mgr._allocate_proxy_port('store-exhaust')

        msg = str(exc_info.value)
        assert LOCALHOST in msg
        assert str(base) in msg
        assert '50' in msg
        assert 'store-exhaust' not in mgr._proxy_ports
        assert mgr._next_proxy_port == base

    def test_proxy_port_rechecks_inactive_cached_port(self):
        p0, p1 = _find_consecutive_free_ports(2)
        mgr = BrowserManager()
        mgr._next_proxy_port = p0
        assert mgr._allocate_proxy_port('store-a') == p0

        # Another process grabs p0 before store-a actually starts.
        with _bind_localhost(p0):
            reallocated = mgr._allocate_proxy_port('store-a')

        assert reallocated == p1

        # Once active, our own proxy holds p1 so re-reading keeps p1.
        mgr._active_sessions['store-a'] = BrowserSessionInfo(cdp_port=12345)
        with _bind_localhost(p1):
            assert mgr._allocate_proxy_port('store-a') == p1

    def test_proxy_port_exhaustion_near_max_and_above_limit(self):
        mgr = BrowserManager()
        mgr._next_proxy_port = 65532

        with ExitStack() as stack:
            for port in range(65532, 65536):
                try:
                    stack.enter_context(_bind_localhost(port))
                except OSError:
                    pass

            with pytest.raises(RuntimeError) as exc_info:
                mgr._allocate_proxy_port('store-near-max')

        msg = str(exc_info.value)
        assert LOCALHOST in msg
        assert '65532' in msg
        assert '4' in msg
        assert '50' not in msg

        mgr._next_proxy_port = 65536
        with pytest.raises(RuntimeError) as exc_over:
            mgr._allocate_proxy_port('store-over-max')

        over_msg = str(exc_over.value)
        assert LOCALHOST in over_msg
        assert '65536' in over_msg
        assert '65535' in over_msg


class TestChromeBackendCleanup:
    """ChromeBackend.start cleans up resources on proxy bind OSError."""

    @pytest.mark.asyncio
    async def test_chrome_backend_start_cleans_up_on_proxy_oserror(
        self, monkeypatch, tmp_path
    ):
        monkeypatch.setattr(chrome, 'PROFILES_DIR', tmp_path / 'profiles')
        monkeypatch.setattr(
            chrome.chromium_engine,
            'ensure_ready_for_launch',
            mock.AsyncMock(),
        )
        monkeypatch.setattr(
            chrome, 'prepare_download_dir', lambda _slug: tmp_path / 'dl'
        )

        fake_browser = mock.MagicMock()
        fake_browser.process = mock.MagicMock(pid=9999)
        fake_context = mock.MagicMock()
        fake_context.browser = fake_browser
        fake_context.pages = []
        fake_context.close = mock.AsyncMock()

        fake_pw = mock.MagicMock()
        fake_pw.chromium = mock.MagicMock()
        fake_pw.chromium.launch_persistent_context = mock.AsyncMock(
            return_value=fake_context
        )
        fake_pw.stop = mock.AsyncMock()

        fake_pw_cm = mock.MagicMock()
        fake_pw_cm.start = mock.AsyncMock(return_value=fake_pw)
        monkeypatch.setattr(chrome, 'async_playwright', lambda: fake_pw_cm)
        monkeypatch.setattr(ChromeBackend, '_wait_for_cdp', mock.AsyncMock())

        fake_proxy = mock.MagicMock()
        fake_proxy.has_active_clients = mock.Mock(return_value=False)
        fake_proxy.start = mock.AsyncMock(
            side_effect=OSError(10048, 'Address already in use')
        )
        fake_proxy.stop = mock.AsyncMock()
        monkeypatch.setattr(chrome, 'CDPMuxProxy', lambda **_kw: fake_proxy)

        backend = ChromeBackend()
        with pytest.raises(OSError) as exc_info:
            await backend.start({
                'proxy_port': 9224,
                'store_slug': 'demo-store',
                'headless': True,
            })

        msg = str(exc_info.value)
        assert '9224' in msg
        assert '端口被占用' in msg
        fake_proxy.stop.assert_awaited_once()
        fake_context.close.assert_awaited_once()
        fake_pw.stop.assert_awaited_once()
        assert backend._proxy is None
        assert backend._context is None
        assert backend._browser is None
        assert backend._pw is None

        # Repeated stop() after failed start is safe and a no-op.
        await backend.stop()
        assert fake_context.close.await_count == 1
        assert fake_pw.stop.await_count == 1

    @pytest.mark.asyncio
    async def test_chrome_backend_start_cleans_up_on_post_launch_error(
        self, monkeypatch, tmp_path
    ):
        monkeypatch.setattr(chrome, 'PROFILES_DIR', tmp_path / 'profiles')
        monkeypatch.setattr(
            chrome.chromium_engine,
            'ensure_ready_for_launch',
            mock.AsyncMock(),
        )
        monkeypatch.setattr(
            chrome, 'prepare_download_dir', lambda _slug: tmp_path / 'dl'
        )
        monkeypatch.setattr(
            chrome,
            'restore_taobao_cookies',
            mock.AsyncMock(side_effect=RuntimeError('cookie restore boom')),
        )

        fake_browser = mock.MagicMock()
        fake_browser.process = mock.MagicMock(pid=9999)
        fake_context = mock.MagicMock()
        fake_context.browser = fake_browser
        fake_context.pages = []
        fake_context.close = mock.AsyncMock()

        fake_pw = mock.MagicMock()
        fake_pw.chromium = mock.MagicMock()
        fake_pw.chromium.launch_persistent_context = mock.AsyncMock(
            return_value=fake_context
        )
        fake_pw.stop = mock.AsyncMock()

        fake_pw_cm = mock.MagicMock()
        fake_pw_cm.start = mock.AsyncMock(return_value=fake_pw)
        monkeypatch.setattr(chrome, 'async_playwright', lambda: fake_pw_cm)
        monkeypatch.setattr(ChromeBackend, '_wait_for_cdp', mock.AsyncMock())

        fake_proxy = mock.MagicMock()
        fake_proxy.has_active_clients = mock.Mock(return_value=False)
        fake_proxy.start = mock.AsyncMock()
        fake_proxy.stop = mock.AsyncMock()
        monkeypatch.setattr(chrome, 'CDPMuxProxy', lambda **_kw: fake_proxy)

        (proxy_port,) = _find_consecutive_free_ports(1, start=44600)
        backend = ChromeBackend()
        with pytest.raises(RuntimeError, match='cookie restore boom'):
            await backend.start({
                'proxy_port': proxy_port,
                'store_slug': 'demo-store',
                'headless': True,
            })

        fake_proxy.stop.assert_awaited_once()
        fake_context.close.assert_awaited_once()
        fake_pw.stop.assert_awaited_once()
        assert backend._proxy is None
        assert backend._context is None
        assert backend._browser is None
        assert backend._pw is None

    @pytest.mark.asyncio
    async def test_chrome_backend_stop_resets_attributes_even_on_errors(self):
        backend = ChromeBackend()
        fake_proxy = mock.MagicMock()
        fake_proxy.has_active_clients = mock.Mock(return_value=False)
        fake_proxy.stop = mock.AsyncMock(side_effect=RuntimeError('proxy err'))
        fake_context = mock.MagicMock()
        fake_context.pages = []
        fake_context.close = mock.AsyncMock(
            side_effect=RuntimeError('context err')
        )
        fake_pw = mock.MagicMock()
        fake_pw.stop = mock.AsyncMock(side_effect=RuntimeError('pw err'))

        backend._proxy = fake_proxy
        backend._context = fake_context
        backend._browser = mock.MagicMock()
        backend._pw = fake_pw

        await backend.stop()
        assert backend._proxy is None
        assert backend._context is None
        assert backend._browser is None
        assert backend._pw is None

        # Second call does not touch failed handles again.
        await backend.stop()
        assert fake_proxy.stop.await_count == 1
        assert fake_context.close.await_count == 1
        assert fake_pw.stop.await_count == 1

    @pytest.mark.asyncio
    async def test_chrome_backend_start_cleans_up_when_task_cancelled(
        self, monkeypatch, tmp_path
    ):
        monkeypatch.setattr(chrome, 'PROFILES_DIR', tmp_path / 'profiles')
        monkeypatch.setattr(
            chrome.chromium_engine,
            'ensure_ready_for_launch',
            mock.AsyncMock(),
        )
        monkeypatch.setattr(
            chrome, 'prepare_download_dir', lambda _slug: tmp_path / 'dl'
        )

        fake_browser = mock.MagicMock()
        fake_browser.process = mock.MagicMock(pid=9999)
        fake_context = mock.MagicMock()
        fake_context.browser = fake_browser
        fake_context.pages = []

        async def _slow_close():
            await asyncio.sleep(0)

        fake_context.close = mock.AsyncMock(side_effect=_slow_close)

        fake_pw = mock.MagicMock()
        fake_pw.chromium = mock.MagicMock()
        fake_pw.chromium.launch_persistent_context = mock.AsyncMock(
            return_value=fake_context
        )

        async def _slow_pw_stop():
            await asyncio.sleep(0)

        fake_pw.stop = mock.AsyncMock(side_effect=_slow_pw_stop)

        fake_pw_cm = mock.MagicMock()
        fake_pw_cm.start = mock.AsyncMock(return_value=fake_pw)
        monkeypatch.setattr(chrome, 'async_playwright', lambda: fake_pw_cm)
        monkeypatch.setattr(ChromeBackend, '_wait_for_cdp', mock.AsyncMock())

        entered_proxy_start = asyncio.Event()
        stop_cancelling_counts: list[int] = []

        async def _blocking_proxy_start():
            entered_proxy_start.set()
            await asyncio.sleep(10)

        async def _slow_proxy_stop():
            current = asyncio.current_task()
            stop_cancelling_counts.append(
                current.cancelling() if current else -1
            )
            await asyncio.sleep(0)

        fake_proxy = mock.MagicMock()
        fake_proxy.has_active_clients = mock.Mock(return_value=False)
        fake_proxy.start = mock.AsyncMock(side_effect=_blocking_proxy_start)
        fake_proxy.stop = mock.AsyncMock(side_effect=_slow_proxy_stop)
        monkeypatch.setattr(chrome, 'CDPMuxProxy', lambda **_kw: fake_proxy)

        backend = ChromeBackend()
        task = asyncio.create_task(
            backend.start({
                'proxy_port': 9224,
                'store_slug': 'demo-store',
                'headless': True,
            })
        )
        await entered_proxy_start.wait()
        task.cancel()

        with pytest.raises(asyncio.CancelledError):
            await task

        assert stop_cancelling_counts == [0]
        fake_proxy.stop.assert_awaited_once()
        fake_context.close.assert_awaited_once()
        fake_pw.stop.assert_awaited_once()
        assert backend._proxy is None
        assert backend._context is None
        assert backend._browser is None
        assert backend._pw is None

    @pytest.mark.asyncio
    async def test_chrome_backend_stop_continues_on_cancelled_error(
        self, monkeypatch
    ):
        backend = ChromeBackend()
        fake_proxy = mock.MagicMock()
        fake_proxy.has_active_clients = mock.Mock(return_value=False)
        fake_proxy.stop = mock.AsyncMock(side_effect=asyncio.CancelledError())
        fake_context = mock.MagicMock()
        fake_context.pages = []
        fake_context.close = mock.AsyncMock()
        fake_pw = mock.MagicMock()
        fake_pw.stop = mock.AsyncMock()

        monkeypatch.setattr(
            chrome,
            'snapshot_taobao_cookies',
            mock.AsyncMock(side_effect=RuntimeError('snapshot err')),
        )

        backend._proxy = fake_proxy
        backend._context = fake_context
        backend._browser = mock.MagicMock()
        backend._pw = fake_pw
        backend._last_browser_config = {'taobao_platforms': ['taobao']}

        with pytest.raises(asyncio.CancelledError):
            await backend.stop()

        fake_proxy.stop.assert_awaited_once()
        fake_context.close.assert_awaited_once()
        fake_pw.stop.assert_awaited_once()
        assert backend._proxy is None
        assert backend._context is None
        assert backend._browser is None
        assert backend._pw is None


class TestBrowserManagerStartFailureCleanup:
    """BrowserManager cleans up _backends when backend.start raises OSError."""

    @pytest.mark.asyncio
    async def test_browser_manager_drops_backend_when_start_raises_oserror(
        self, monkeypatch
    ):
        class _FailingBackend:
            async def start(self, _cfg):
                raise OSError(10048, 'CDP proxy 端口被占用 (9224)')

            async def stop(self, _info=None):
                return None

        mgr = BrowserManager()
        store = _make_store()
        fake_db = _make_empty_db()

        monkeypatch.setattr(
            'app.browser.manager.registered_browser_backends',
            lambda: {'chrome': _FailingBackend},
        )
        monkeypatch.setattr(
            'app.browser.manager.write_browser_use_wrapper',
            mock.MagicMock(),
        )
        monkeypatch.setattr(
            'app.browser.manager.create_token',
            lambda *_a: 'tok',
        )

        with pytest.raises(OSError, match='端口被占用'):
            await mgr._start_session_locked(store, fake_db)

        assert store.id not in mgr._backends
        assert store.id not in mgr._active_sessions
        assert store.id not in mgr._proxy_ports

    @pytest.mark.asyncio
    async def test_browser_manager_relaunch_budget_semantics_preserved(
        self, monkeypatch
    ):
        class _FailingBackend:
            async def start(self, _cfg):
                raise RuntimeError('start failed')

            async def stop(self, _info=None):
                return None

        mgr = BrowserManager()
        store = _make_store()
        fake_db = _make_empty_db()

        monkeypatch.setenv('VIBE_BROWSER_RELAUNCH_MAX', '2')
        monkeypatch.setenv('VIBE_BROWSER_RELAUNCH_WINDOW_S', '60')
        monkeypatch.setattr(
            'app.browser.manager.registered_browser_backends',
            lambda: {'chrome': _FailingBackend},
        )
        monkeypatch.setattr(
            'app.browser.manager.write_browser_use_wrapper',
            mock.MagicMock(),
        )
        monkeypatch.setattr(
            'app.browser.manager.create_token',
            lambda *_a: 'tok',
        )

        # Failed start_backend_bounded drops backend and does NOT clear budget.
        mgr._relaunches.note(store.id, store.name)
        with pytest.raises(RuntimeError, match='start failed'):
            await mgr._start_session_locked(store, fake_db)
        assert store.id not in mgr._backends

        # Second note succeeds; third note exceeds budget=2 and raises RuntimeError.
        mgr._relaunches.note(store.id, store.name)
        with pytest.raises(RuntimeError, match='relaunched 2 times'):
            mgr._relaunches.note(store.id, store.name)

    @pytest.mark.asyncio
    async def test_browser_manager_start_web_session_rewrites_wrapper(
        self, monkeypatch
    ):
        occupied_port, free_port = _find_consecutive_free_ports(2)
        mgr = BrowserManager()
        mgr._next_proxy_port = free_port

        port_row = AppSettings(
            key='web_browser_proxy_port', value=str(occupied_port)
        )

        async def _db_get(model, key):
            if model is AppSettings and key == 'web_browser_proxy_port':
                return port_row
            return None

        fake_db = mock.AsyncMock()
        fake_db.get = mock.AsyncMock(side_effect=_db_get)
        fake_db.commit = mock.AsyncMock()

        started_configs: list[dict] = []

        class _FakeWebBackend:
            async def start(self, cfg):
                started_configs.append(dict(cfg))
                return BrowserSessionInfo(cdp_port=54321)

            async def stop(self, _info=None):
                return None

        wrap_mock = mock.MagicMock()
        monkeypatch.setattr(
            'app.browser.manager.registered_browser_backends',
            lambda: {'chrome': _FakeWebBackend},
        )
        monkeypatch.setattr(
            'app.browser.manager.write_web_browser_use_wrapper', wrap_mock
        )
        monkeypatch.setattr(
            'app.browser.manager.create_token', lambda *_a: 'tok'
        )
        monkeypatch.delenv('CI', raising=False)

        with _bind_localhost(occupied_port):
            await mgr.start_web_session(fake_db)

        assert port_row.value == str(free_port)
        assert started_configs and started_configs[0]['proxy_port'] == free_port
        wrap_mock.assert_called_once_with(
            free_port, api_token='tok', headless=False
        )
