"""Read-only CDP probing, ownership checks, and safety guards for external browsers.

Enforces loopback-only ``127.0.0.1`` + ``ws://127.0.0.1:<port>/devtools/...``,
read-only ``/json/version`` + ``/json/list`` probes (no cookies/navigation/
``--remote-allow-origins``), no-kill/no-close external session lifecycle, and
sanitized metadata (``pid``, ``user_data_dir``, ``bound_at``, ``ownership``).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
import inspect
import json
import logging
from pathlib import Path
import sys
from typing import Any, Literal
from urllib.parse import urlparse

import httpx
import psutil
from sqlalchemy import select

from app.browser import port_ownership as po, taobao_auth
from app.config import LOCALHOST

logger = logging.getLogger(__name__)

LOOPBACK_HOST = LOCALHOST
_PORT_MIN, _PORT_MAX = 1, 65535
_FORBIDDEN_ORIGIN_FLAG = '--remote-allow-origins'
_ALLOWED_META_KEYS = frozenset({
    'pid',
    'user_data_dir',
    'bound_at',
    'ownership',
})
_VALID_OWNERSHIP = frozenset({'mine', 'other', 'unknown'})
_TAOBAO_PLATFORMS = frozenset({'taobao', 'tmall'})

EXTERNAL_BROWSER_MANUAL_CLOSE_MSG = (
    '外部浏览器，请手动关闭'
    '（外部接入的浏览器不会自动关闭、重启或清理配置，请直接在浏览器中关闭）'
)

ProbeStatus = Literal[
    'ready',
    'login_wall',
    'no_qianniu_page',
    'not_browser',
    'unreachable',
    'unsafe_endpoint',
]

TAOBAO_SELLER_HOSTS = frozenset({
    'myseller.taobao.com',
    'qn.taobao.com',
    'subway.simba.taobao.com',
    'sycm.taobao.com',
    'one.alimama.com',
    'sell.publish.tmall.com',
    'item.publish.taobao.com',
    'sucai.wangpu.taobao.com',
    'trade.taobao.com',
    'wuliu.taobao.com',
    'rate.taobao.com',
    'fuwu.taobao.com',
    'sell.taobao.com',
})
TAOBAO_SELLER_SUFFIXES = (
    '.myseller.taobao.com',
    '.qn.taobao.com',
    '.simba.taobao.com',
    '.sycm.taobao.com',
    '.alimama.com',
)
TAOBAO_RELATED_DOMAINS = ('taobao.com', 'tmall.com', 'alimama.com')
EXTERNAL_FORBIDDEN_ACTIONS = frozenset({
    'browser_close',
    'kill_process',
    'restart_browser',
    'stop_session',
    'clear_profile',
    'close_user_tab',
    'read_cookie_values',
    'write_cookies',
    'export_cookies',
})


class ExternalBrowserSafetyError(RuntimeError):
    """Raised when a destructive or unsafe action targets an external browser."""


@dataclass(frozen=True)
class ExternalPageInfo:
    title: str
    url: str
    is_seller_page: bool
    is_login_wall: bool


@dataclass(frozen=True)
class PortOwnershipInfo:
    ownership: po.PortOwner = 'unknown'
    pid: int | None = None
    user_data_dir: str | None = None
    listen_address: str | None = None
    non_loopback_only: bool = False
    remote_allow_origins_warning: bool = False
    checked_at: str = ''


@dataclass(frozen=True)
class ExternalCdpProbeResult:
    port: int
    host: str
    alive: bool
    is_cdp_browser: bool
    status: ProbeStatus
    ownership: PortOwnershipInfo
    browser: str | None = None
    protocol_version: str | None = None
    ws_url_valid: bool = False
    total_pages: int = 0
    taobao_pages: tuple[ExternalPageInfo, ...] = ()
    has_qianniu_page: bool = False
    login_wall_detected: bool = False
    error: str | None = None


@dataclass(frozen=True)
class ExternalBrowserBinding:
    store_id: str
    cdp_port: int
    host: str = LOOPBACK_HOST
    alive: bool = False
    pid: int | None = None
    user_data_dir: str | None = None
    ownership: po.PortOwner = 'unknown'
    bound_at: str | None = None


OwnershipInspector = Callable[
    ..., PortOwnershipInfo | Awaitable[PortOwnershipInfo]
]


def _valid_port(raw: Any) -> int | None:
    if isinstance(raw, bool) or not isinstance(raw, int):
        return None
    return raw if _PORT_MIN <= raw <= _PORT_MAX else None


def _clean_str(val: Any) -> str | None:
    return val.strip() if isinstance(val, str) and val.strip() else None


def _clean_int(val: Any) -> int | None:
    return val if isinstance(val, int) and not isinstance(val, bool) else None


def validate_loopback_host(host: Any) -> str:
    """Accept only the exact IPv4 loopback literal ``127.0.0.1``."""
    if not isinstance(host, str) or host != LOOPBACK_HOST:
        raise ValueError('External CDP host must be 127.0.0.1')
    return LOOPBACK_HOST


def validate_cdp_port(port: Any) -> int:
    """Validate a TCP port integer in ``1..65535`` (rejecting booleans)."""
    valid = _valid_port(port)
    if valid is None:
        raise ValueError(f'CDP port must be 1..65535; got {port!r}')
    return valid


def validate_cdp_ws_url(ws_url: Any, expected_port: int) -> str | None:
    """Require ``ws://127.0.0.1:<expected_port>/devtools/...`` with no creds."""
    raw = _clean_str(ws_url)
    if not raw:
        return None
    try:
        p = urlparse(raw)
        port = p.port
    except ValueError:
        return None
    ok = (
        p.scheme == 'ws'
        and p.hostname == LOOPBACK_HOST
        and port == expected_port
        and p.username is None
        and p.password is None
        and p.path.startswith('/devtools/')
    )
    return raw if ok else None


def _parse_http_url(url: str) -> tuple[str, str] | None:
    raw = _clean_str(url)
    if not raw:
        return None
    try:
        p = urlparse(raw)
    except ValueError:
        return None
    if p.scheme not in ('http', 'https') or not p.hostname:
        return None
    return p.hostname.rstrip('.').lower(), p.path.lower()


def is_taobao_login_wall_url(url: str) -> bool:
    """True when *url* points at a Taobao/Qianniu login or challenge page."""
    spec = taobao_auth.platform_of('taobao', 'seller')
    if spec is None or not _clean_str(url):
        return False
    if taobao_auth.looks_like_login_page(url, spec):
        return True
    parsed = _parse_http_url(url)
    if not parsed:
        return False
    host, path = parsed
    domains = (*TAOBAO_RELATED_DOMAINS, 'alibaba.com')
    return taobao_auth.domain_matches(host, domains) and any(
        m in path for m in ('/punish', '/captcha', '__x5sec', '/verify')
    )


def is_taobao_seller_url(url: str) -> bool:
    """True when *url* is an active Taobao/Tmall/Qianniu seller center URL."""
    parsed = None if is_taobao_login_wall_url(url) else _parse_http_url(url)
    if not parsed:
        return False
    host, path = parsed
    return (
        host in TAOBAO_SELLER_HOSTS
        or any(host.endswith(s) for s in TAOBAO_SELLER_SUFFIXES)
        or (host == 'market.m.taobao.com' and '/crs-qn/' in path)
    )


def is_taobao_related_url(url: str) -> bool:
    """True for Qianniu seller pages, Taobao login pages, and Taobao domains."""
    if is_taobao_seller_url(url) or is_taobao_login_wall_url(url):
        return True
    parsed = _parse_http_url(url)
    return bool(
        parsed and taobao_auth.domain_matches(parsed[0], TAOBAO_RELATED_DOMAINS)
    )


def is_taobao_store(store: Any) -> bool:
    """True when *store* targets Taobao or Tmall."""
    if store is None:
        return False
    platforms: list[str] = []
    for attr in ('platform_countries', 'platforms'):
        raw = _clean_str(getattr(store, attr, None))
        if not raw:
            continue
        try:
            parsed = json.loads(raw)
        except (ValueError, TypeError):
            continue
        if attr == 'platform_countries' and isinstance(parsed, dict) and parsed:
            platforms = [str(k).strip().lower() for k in parsed]
            break
        if attr == 'platforms' and isinstance(parsed, list):
            platforms = [str(p).strip().lower() for p in parsed]
    return bool(_TAOBAO_PLATFORMS & set(platforms))


def sanitize_external_cdp_meta(raw: Any) -> dict[str, Any] | None:
    """Keep only allowlisted ownership fields (never cookies/tokens/cmdline)."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (ValueError, TypeError):
            return None
    if not isinstance(raw, dict) or not (_ALLOWED_META_KEYS & raw.keys()):
        return None
    return {
        'pid': _clean_int(raw.get('pid')),
        'user_data_dir': _clean_str(raw.get('user_data_dir')),
        'bound_at': _clean_str(raw.get('bound_at')),
        'ownership': (
            raw.get('ownership')
            if raw.get('ownership') in _VALID_OWNERSHIP
            else 'unknown'
        ),
    }


def build_external_cdp_meta(
    *,
    ownership: po.PortOwner,
    pid: int | None,
    user_data_dir: str | None,
    bound_at: str | None = None,
) -> dict[str, Any]:
    """Build sanitized persistence metadata."""
    return {
        'pid': _clean_int(pid),
        'user_data_dir': _clean_str(user_data_dir),
        'bound_at': _clean_str(bound_at) or datetime.now(UTC).isoformat(),
        'ownership': ownership if ownership in _VALID_OWNERSHIP else 'unknown',
    }


def assert_external_action_allowed(session: Any, action: str) -> None:
    """Guard against destructive actions on external browser sessions."""
    if getattr(session, 'external', False) and (
        action in EXTERNAL_FORBIDDEN_ACTIONS
    ):
        raise ExternalBrowserSafetyError(
            f'Action {action!r} forbidden: {EXTERNAL_BROWSER_MANUAL_CLOSE_MSG}'
        )


def _has_forbidden_origin_flag(argv: list[str]) -> bool:
    for arg in argv[1:]:
        if arg == '--':
            return False
        if arg == _FORBIDDEN_ORIGIN_FLAG or arg.startswith(
            f'{_FORBIDDEN_ORIGIN_FLAG}='
        ):
            return True
    return False


def _ownership_from_argv(
    argv: list[str],
    pid: int,
    addr: str | None,
    port: int,
    expected_dir: Path | None,
    platform: str,
    now: str,
) -> PortOwnershipInfo:
    warn = _has_forbidden_origin_flag(argv)
    if po._switch(argv, po._PORT_SWITCH) != str(port):
        return PortOwnershipInfo('unknown', pid, None, addr, False, warn, now)
    raw_dir = po._switch(argv, po._PROFILE_SWITCH)
    norm_dir = po._normalized_dir(raw_dir, platform)
    owner: po.PortOwner = 'unknown'
    if norm_dir is not None:
        exp = (
            po._normalized_dir(expected_dir, platform) if expected_dir else None
        )
        owner = 'mine' if (exp and norm_dir == exp) else 'other'
    return PortOwnershipInfo(owner, pid, raw_dir, addr, False, warn, now)


def _inspect_scoped_processes(
    port: int, expected_dir: Path | None, platform: str, now: str
) -> PortOwnershipInfo:
    matches: list[PortOwnershipInfo] = []
    for proc in psutil.process_iter():
        try:
            argv = proc.cmdline()
            if po._switch(argv, po._PORT_SWITCH) != str(port):
                continue
            conns = getattr(proc, 'net_connections', None) or proc.connections
            local = [
                c for c in conns(kind='tcp') if po._local_listener(c, port)
            ]
            if local:
                addr = getattr(local[0].laddr, 'ip', None)
                matches.append(
                    _ownership_from_argv(
                        argv, proc.pid, addr, port, expected_dir, platform, now
                    )
                )
        except po._ERRORS:
            continue
    return (
        matches[0] if len(matches) == 1 else PortOwnershipInfo(checked_at=now)
    )


def _inspect_port_ownership_sync(
    port: int, expected_dir: Path | None, platform: str
) -> PortOwnershipInfo:
    now = datetime.now(UTC).isoformat()
    try:
        all_tcp = psutil.net_connections(kind='tcp')
    except psutil.AccessDenied:
        try:
            return _inspect_scoped_processes(port, expected_dir, platform, now)
        except po._ERRORS:
            return PortOwnershipInfo(checked_at=now)
    except po._ERRORS:
        return PortOwnershipInfo(checked_at=now)

    listeners = [
        c
        for c in all_tcp
        if c.status == psutil.CONN_LISTEN and c.laddr and c.laddr.port == port
    ]
    if not listeners:
        return PortOwnershipInfo(checked_at=now)
    local = [c for c in listeners if po._local_listener(c, port)]
    if not local:
        addr0 = getattr(listeners[0].laddr, 'ip', None)
        return PortOwnershipInfo(
            listen_address=addr0, non_loopback_only=True, checked_at=now
        )
    ips = [getattr(c.laddr, 'ip', '') for c in local]
    addr = LOOPBACK_HOST if LOOPBACK_HOST in ips else (ips[0] or None)
    pids = {c.pid for c in local}
    if len(pids) != 1 or None in pids:
        return PortOwnershipInfo(listen_address=addr, checked_at=now)
    pid = next(iter(pids))
    try:
        argv = psutil.Process(pid).cmdline()
    except po._ERRORS:
        return PortOwnershipInfo(pid=pid, listen_address=addr, checked_at=now)
    return _ownership_from_argv(
        argv, pid, addr, port, expected_dir, platform, now
    )


async def inspect_port_ownership(
    port: int,
    expected_profile_dir: Path | None = None,
    *,
    platform: str | None = None,
) -> PortOwnershipInfo:
    """Read-only check of local listener and process ownership for *port*."""
    validate_cdp_port(port)
    return await asyncio.to_thread(
        _inspect_port_ownership_sync,
        port,
        expected_profile_dir,
        platform or sys.platform,
    )


async def _run_ownership_inspector(
    inspector: OwnershipInspector | None, port: int, expected_dir: Path | None
) -> PortOwnershipInfo:
    if inspector is None:
        return await inspect_port_ownership(port, expected_dir)
    try:
        res = inspector(port, expected_dir)
    except TypeError:
        res = inspector(port)
    return await res if inspect.isawaitable(res) else res


async def _http_get_json(client: Any, url: str) -> tuple[bool, Any, str | None]:
    try:
        resp = await client.get(url)
    except Exception as exc:
        return False, None, f'{type(exc).__name__}: {exc}'
    code = getattr(resp, 'status_code', None)
    if code != 200:
        return True, None, f'HTTP {code} from {url}'
    try:
        return True, resp.json(), None
    except Exception as exc:
        return True, None, f'Non-JSON response from {url}: {exc}'


def _parse_page_targets(raw: Any) -> tuple[int, tuple[ExternalPageInfo, ...]]:
    if not isinstance(raw, list):
        return 0, ()
    total, pages = 0, []
    for e in raw:
        if not isinstance(e, dict) or e.get('type', 'page') != 'page':
            continue
        url, title = (
            str(e.get('url') or '').strip(),
            str(e.get('title') or '').strip(),
        )
        total += 1
        if url and is_taobao_related_url(url):
            pages.append(
                ExternalPageInfo(
                    title,
                    url,
                    is_taobao_seller_url(url),
                    is_taobao_login_wall_url(url),
                )
            )
    return total, tuple(pages)


def _validate_version_payload(
    ver: Any, clean_port: int, err: str | None
) -> tuple[str | None, str | None, ProbeStatus | None, str | None]:
    if not isinstance(ver, dict):
        return None, None, 'not_browser', err or 'Invalid /json/version JSON'
    browser = _clean_str(ver.get('Browser'))
    proto = _clean_str(ver.get('Protocol-Version'))
    ws_raw = _clean_str(ver.get('webSocketDebuggerUrl'))
    if not browser or not ws_raw:
        miss = 'Browser' if not browser else 'webSocketDebuggerUrl'
        return browser, proto, 'not_browser', f'Missing {miss}'
    if validate_cdp_ws_url(ws_raw, clean_port) is None:
        return (
            browser,
            proto,
            'unsafe_endpoint',
            f'CDP WS must target ws://127.0.0.1:{clean_port}/devtools/...',
        )
    return browser, proto, None, None


async def probe_external_cdp(
    port: int,
    *,
    host: str = LOOPBACK_HOST,
    expected_profile_dir: Path | None = None,
    timeout: float = 2.5,
    client: Any = None,
    ownership_inspector: OwnershipInspector | None = None,
) -> ExternalCdpProbeResult:
    """Read-only probe of ``http://127.0.0.1:<port>/json/version`` & ``/json/list``."""
    clean_host, clean_port = (
        validate_loopback_host(host),
        validate_cdp_port(port),
    )
    own = await _run_ownership_inspector(
        ownership_inspector, clean_port, expected_profile_dir
    )

    def _fail(
        st: ProbeStatus,
        err_msg: str,
        alive: bool = False,
        browser: str | None = None,
        proto: str | None = None,
    ) -> ExternalCdpProbeResult:
        return ExternalCdpProbeResult(
            clean_port,
            clean_host,
            alive,
            False,
            st,
            own,
            browser,
            proto,
            error=err_msg,
        )

    if own.non_loopback_only:
        return _fail(
            'unsafe_endpoint',
            f'Port {clean_port} listens only on {own.listen_address!r}',
        )

    base = f'http://{clean_host}:{clean_port}'
    http = client or httpx.AsyncClient(
        timeout=timeout, follow_redirects=False, trust_env=False
    )
    try:
        reached, ver, err = await _http_get_json(http, f'{base}/json/version')
        if not reached:
            return _fail('unreachable', err or f'Port {clean_port} unreachable')
        browser, proto, bad, bad_err = _validate_version_payload(
            ver, clean_port, err
        )
        if bad is not None:
            return _fail(bad, bad_err or '', True, browser, proto)
        _ok, list_data, list_err = await _http_get_json(
            http, f'{base}/json/list'
        )
        total, tb_pages = _parse_page_targets(list_data)
        has_qn = any(p.is_seller_page and not p.is_login_wall for p in tb_pages)
        login_wall = any(p.is_login_wall for p in tb_pages)
        status: ProbeStatus = (
            'ready'
            if (has_qn and not login_wall)
            else 'login_wall'
            if login_wall
            else 'no_qianniu_page'
        )
        return ExternalCdpProbeResult(
            clean_port,
            clean_host,
            True,
            True,
            status,
            own,
            browser,
            proto,
            True,
            total,
            tb_pages,
            has_qn,
            login_wall,
            list_err if list_data is None else None,
        )
    finally:
        if client is None:
            await http.aclose()


def store_managed_profile_dir(store: Any) -> Path | None:
    """Resolve the store's managed Chrome profile path for ownership matching."""
    from app.browser.chrome import PROFILES_DIR  # noqa: PLC0415
    from app.browser.wrapper import store_slug  # noqa: PLC0415

    name = _clean_str(getattr(store, 'name', None))
    if not name:
        return None
    try:
        return PROFILES_DIR / store_slug(
            name, _clean_str(getattr(store, 'id', None))
        )
    except ValueError:
        return None


class ExternalBrowserMixin:
    """External CDP session tracking mixed into ``BrowserManager``."""

    _active_sessions: dict[str, Any]
    _external_sessions: dict[str, ExternalBrowserBinding]
    _external_alive_checker: Callable[[int], bool] | None

    def _init_external_sessions(self) -> None:
        self._external_sessions, self._external_alive_checker = {}, None

    def set_external_alive_checker(
        self, checker: Callable[[int], bool] | None
    ) -> None:
        self._external_alive_checker = checker

    def attach_external_session(
        self,
        store_id: str,
        cdp_port: int,
        *,
        host: str = LOOPBACK_HOST,
        alive: bool = True,
        pid: int | None = None,
        user_data_dir: str | None = None,
        ownership: po.PortOwner = 'unknown',
        bound_at: str | None = None,
    ) -> bool:
        """Bind *cdp_port* externally; returns False when a managed session wins."""
        h, p = validate_loopback_host(host), validate_cdp_port(cdp_port)
        if store_id in self._active_sessions:
            return False
        own: po.PortOwner = (
            ownership if ownership in _VALID_OWNERSHIP else 'unknown'
        )
        self._external_sessions[store_id] = ExternalBrowserBinding(
            store_id,
            p,
            h,
            bool(alive),
            _clean_int(pid),
            _clean_str(user_data_dir),
            own,
            _clean_str(bound_at),
        )
        return True

    def detach_external_session(
        self, store_id: str
    ) -> ExternalBrowserBinding | None:
        return self._external_sessions.pop(store_id, None)

    def get_external_session(
        self, store_id: str
    ) -> ExternalBrowserBinding | None:
        return (
            None
            if store_id in self._active_sessions
            else self._external_sessions.get(store_id)
        )

    def _get_external_cdp_port(self, store_id: str) -> int | None:
        ext = self.get_external_session(store_id)
        if ext is None:
            return None
        ok = (
            self._external_alive_checker(ext.cdp_port)
            if self._external_alive_checker
            else ext.alive
        )
        return ext.cdp_port if ok else None

    def is_external_session(self, store_id: str) -> bool:
        return self._get_external_cdp_port(store_id) is not None

    def active_session_source(
        self, store_id: str
    ) -> Literal['managed', 'external', 'none']:
        if store_id in self._active_sessions:
            return 'managed'
        return 'external' if self.is_external_session(store_id) else 'none'

    def _guard_stop_external(self, store: Any) -> dict[str, Any] | None:
        """Refuse closing/killing/cleaning an external browser on stop_session."""
        sid = getattr(store, 'id', None)
        if not isinstance(sid, str) or sid in self._active_sessions:
            return None
        if (
            sid not in self._external_sessions
            and _valid_port(getattr(store, 'external_cdp_port', None)) is None
        ):
            return None
        logger.info('Skipping stop_session for external store %s', sid)
        return {
            'stopped': False,
            'external': True,
            'message': EXTERNAL_BROWSER_MANUAL_CLOSE_MSG,
        }

    async def refresh_external_session(
        self,
        store: Any,
        *,
        client: Any = None,
        ownership_inspector: OwnershipInspector | None = None,
    ) -> bool:
        """Refresh external binding liveness for *store* without blocking."""
        sid = getattr(store, 'id', None) if store is not None else None
        if not isinstance(sid, str):
            return False
        if sid in self._active_sessions:
            self._external_sessions.pop(sid, None)
            return False
        port = _valid_port(getattr(store, 'external_cdp_port', None))
        if port is None:
            return self.is_external_session(sid)
        if not is_taobao_store(store):
            self._external_sessions.pop(sid, None)
            return False

        meta = (
            sanitize_external_cdp_meta(
                getattr(store, 'external_cdp_meta', None)
            )
            or {}
        )
        pid, user_dir = meta.get('pid'), meta.get('user_data_dir')
        raw_own = meta.get('ownership')
        owner: po.PortOwner = (
            raw_own if raw_own in _VALID_OWNERSHIP else 'unknown'
        )
        if self._external_alive_checker is not None:
            alive = bool(self._external_alive_checker(port))
        else:
            probe = await probe_external_cdp(
                port,
                expected_profile_dir=store_managed_profile_dir(store),
                client=client,
                ownership_inspector=ownership_inspector,
            )
            alive = probe.alive and probe.is_cdp_browser and probe.ws_url_valid
            pid = probe.ownership.pid or pid
            user_dir = probe.ownership.user_data_dir or user_dir
            if probe.ownership.ownership != 'unknown':
                owner = probe.ownership.ownership
        self.attach_external_session(
            sid,
            port,
            alive=alive,
            pid=pid,
            user_data_dir=user_dir,
            ownership=owner,
            bound_at=meta.get('bound_at'),
        )
        return alive

    async def load_persisted_external_sessions(
        self,
        db: Any,
        *,
        client: Any = None,
        ownership_inspector: OwnershipInspector | None = None,
    ) -> int:
        """Hydrate persisted Store.external_cdp_port bindings on startup."""
        from app.models.store import Store  # noqa: PLC0415

        stmt = select(Store).where(Store.external_cdp_port.is_not(None))
        loaded = 0
        for store in (await db.execute(stmt)).scalars().all():
            if _valid_port(
                store.external_cdp_port
            ) is None or not is_taobao_store(store):
                continue
            try:
                await self.refresh_external_session(
                    store,
                    client=client,
                    ownership_inspector=ownership_inspector,
                )
                loaded += 1
            except Exception:
                logger.debug('External CDP hydrate failed for %s', store.id)
        return loaded
