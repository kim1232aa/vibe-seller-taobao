"""CDP session resolution and Qianniu login check for 3:4 workbench."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
import inspect
import logging
from typing import Any, Literal

from app.main_3_4.cdp_driver import DEFAULT_CDP_TIMEOUT_MS, CdpSucaiDriver
from app.main_3_4.qianniu_spec import (
    ALL_SUCAI_ROUTE_SPEC,
    VERIFIED_ALL_SUCAI_ROUTE,
)
from app.main_3_4.repository import is_supported_store, store_platforms
from app.main_3_4.writeback import SessionProvider, VerifiedSession
from app.models.store import Store

logger = logging.getLogger(__name__)

CdpConnector = Callable[[int], Any]
SessionFailure = Literal[
    'no_port',
    'connect_failed',
    'navigation_failed',
    'login_redirect',
    'login_unverified',
]
LoginHandoff = Callable[[Any, Callable[[], Awaitable[None]]], bool]


def is_login_redirect(url: str, platform_id: str) -> bool:
    from app.browser import taobao_auth  # noqa: PLC0415

    spec = taobao_auth.platform_of(platform_id, 'seller')
    return spec is not None and taobao_auth.looks_like_login_page(url, spec)


_LOGIN_WALL_PROBE_JS = (
    '(() => {'
    '  const href = window.location.href || "";'
    '  const body = document.body ? (document.body.innerText || "") : "";'
    '  const form = document.querySelector('
    '    "#login, #login-box, .login-box, #baxia-dialog-content, #nc_1_wrapper"'
    '  );'
    '  return {'
    '    href,'
    '    has_login_form: !!form,'
    '    has_login_text: ('
    '      body.includes("亲，请登录")'
    '      || body.includes("密码登录")'
    '      || body.includes("扫码登录")'
    '    ),'
    '  };'
    '})()'
)


@dataclass(frozen=True)
class OpenedSucaiSession:
    """Verified logged-in Qianniu ``all_sucai`` session paired with driver."""

    driver: Any
    session: VerifiedSession


def _resolve_taobao_platform(store: Store | None) -> str | None:
    if store is None or not is_supported_store(store):
        return None
    for platform in store_platforms(store):
        if platform in ('taobao', 'tmall'):
            return platform
    return None


def _valid_port(raw: Any) -> int | None:
    if isinstance(raw, bool) or not isinstance(raw, int):
        return None
    if 1 <= raw <= 65535:
        return raw
    return None


async def _keep_login_page_visible(
    manager: Any, store_id: str, login_url: str
) -> None:
    if not login_url or manager is None:
        return
    get_ctx = getattr(manager, 'get_context', None)
    ctx = get_ctx(store_id) if callable(get_ctx) else None
    pages = list(getattr(ctx, 'pages', None) or ()) if ctx is not None else []
    if pages and str(getattr(pages[0], 'url', '') or '') in (
        '',
        'about:blank',
    ):
        try:
            await pages[0].goto(login_url, wait_until='commit', timeout=5000)
        except Exception:
            logger.debug('Keeping login redirect page visible failed', exc_info=True)


async def _safe_close_driver(driver: Any) -> None:
    close_fn = getattr(driver, 'close', None)
    if not callable(close_fn):
        return
    try:
        res = close_fn()
        if inspect.isawaitable(res):
            await res
    except Exception:
        logger.debug('Closing unverified CDP driver failed', exc_info=True)


async def _read_current_url(driver: Any) -> str:
    current_url_fn = getattr(driver, 'current_url', None)
    if callable(current_url_fn):
        res = current_url_fn()
        url = await res if inspect.isawaitable(res) else res
        if isinstance(url, str) and url.strip() and url != 'about:blank':
            return url.strip()
    page = getattr(driver, 'page', None)
    raw_url = getattr(page, 'url', None) if page is not None else None
    if (
        isinstance(raw_url, str)
        and raw_url.strip()
        and raw_url != 'about:blank'
    ):
        return raw_url.strip()
    try:
        eval_res = driver.evaluate('(() => window.location.href || "")()')
        val = await eval_res if inspect.isawaitable(eval_res) else eval_res
        if isinstance(val, str):
            return val.strip()
    except Exception:
        return ''
    return ''


async def _read_cookies(driver: Any) -> list[dict[str, Any]] | None:
    get_cookies_fn = getattr(driver, 'get_cookies', None)
    if callable(get_cookies_fn):
        try:
            res = get_cookies_fn()
            cookies = await res if inspect.isawaitable(res) else res
            if cookies is None:
                return None
            return [dict(c) for c in cookies]
        except Exception:
            return None
    page = getattr(driver, 'page', None)
    ctx = getattr(page, 'context', None) if page is not None else None
    cookies_fn = getattr(ctx, 'cookies', None) if ctx is not None else None
    if callable(cookies_fn):
        try:
            cookies = await cookies_fn()
            return [dict(c) for c in cookies] if cookies is not None else []
        except Exception:
            return None
    return None


async def is_driver_logged_in(
    driver: Any,
    *,
    platform_id: str = 'taobao',
) -> bool:
    """Confirm *driver* holds an authenticated Qianniu session (fail-closed)."""
    from app.browser import taobao_auth  # noqa: PLC0415

    spec = taobao_auth.platform_of(platform_id, 'seller')
    if spec is None:
        return False

    try:
        probe_raw = driver.evaluate(_LOGIN_WALL_PROBE_JS)
        probe = await probe_raw if inspect.isawaitable(probe_raw) else probe_raw
    except Exception:
        return False

    if isinstance(probe, dict):
        if (
            probe.get('has_login_form')
            or probe.get('has_login_text')
            or probe.get('error') == 'LOGIN_REQUIRED'
            or probe.get('login_detected')
            or probe.get('is_login')
        ):
            return False

    url = await _read_current_url(driver)
    if isinstance(probe, dict) and isinstance(probe.get('href'), str):
        href = probe['href'].strip()
        if href and href != 'about:blank':
            url = href

    if not url or taobao_auth.looks_like_login_page(url, spec):
        return False

    cookies = await _read_cookies(driver)
    if cookies is not None:
        state = taobao_auth.judge_login(cookies, url, spec, cookie_read_ok=True)
        return bool(state.logged_in)

    state = taobao_auth.judge_login([], url, spec, cookie_read_ok=False)
    return bool(state.logged_in)


async def open_verified_session(
    store: Store | None,
    *,
    manager: Any = None,
    connector: CdpConnector | None = None,
    route_url: str = ALL_SUCAI_ROUTE_SPEC.page_url,
    verified_route: str = VERIFIED_ALL_SUCAI_ROUTE,
    timeout_ms: int = DEFAULT_CDP_TIMEOUT_MS,
    failure_reason: Callable[[SessionFailure], None] | None = None,
    login_handoff: LoginHandoff | None = None,
) -> OpenedSucaiSession | None:
    """Connect to *store*'s CDP port, open Qianniu, and verify login state.

    Returns ``None`` (fail-closed, never launching or guessing) when:
    - *store* is missing or not Taobao/Tmall,
    - ``BrowserManager.get_cdp_port(store.id)`` returns no active port,
    - CDP connection or navigation fails, or
    - ``taobao_auth`` / page redirect / DOM login check finds no login.
    """

    def fail(reason: SessionFailure) -> None:
        if failure_reason is not None:
            failure_reason(reason)

    platform_id = _resolve_taobao_platform(store)
    if store is None or platform_id is None:
        fail('no_port')
        return None

    if manager is None:
        from app.browser.manager import browser_manager  # noqa: PLC0415

        manager = browser_manager

    refresh_ext = getattr(manager, 'refresh_external_session', None)
    if callable(refresh_ext):
        refresh_res = refresh_ext(store)
        if inspect.isawaitable(refresh_res):
            await refresh_res

    get_port = getattr(manager, 'get_cdp_port', None)
    port = _valid_port(get_port(store.id)) if callable(get_port) else None
    if port is None:
        logger.info(
            'Verified session unavailable for store %s: no_port', store.id
        )
        fail('no_port')
        return None
    is_ext_fn = getattr(manager, 'is_external_session', None)
    is_external = bool(is_ext_fn(store.id)) if callable(is_ext_fn) else False

    driver: Any = None
    try:
        if connector is not None:
            res = connector(port)
            driver = await res if inspect.isawaitable(res) else res
        else:
            driver = await CdpSucaiDriver.connect(
                cdp_port=port, timeout_ms=timeout_ms
            )
    except Exception as exc:
        logger.info(
            'Verified session unavailable for store %s: connect_failed (%s)',
            store.id,
            type(exc).__name__,
        )
        fail('connect_failed')
        return None

    if driver is None:
        fail('connect_failed')
        return None

    async def close_driver() -> None:
        await _safe_close_driver(driver)

    async def reject_login(reason: SessionFailure, url: str = '') -> None:
        if login_handoff is not None and login_handoff(driver, close_driver):
            fail(reason)
            return
        if url and not is_external:
            await _keep_login_page_visible(manager, store.id, url)
        await close_driver()
        fail(reason)

    try:
        open_res = driver.open_page(route_url)
        if inspect.isawaitable(open_res):
            await open_res
        current_url = await _read_current_url(driver)
        if is_login_redirect(current_url, platform_id):
            logger.info(
                'Verified session unavailable for store %s: login_redirect',
                store.id,
            )
            await reject_login('login_redirect', current_url)
            return None
        if not await is_driver_logged_in(driver, platform_id=platform_id):
            logger.info(
                'Verified session unavailable for store %s: login_unverified',
                store.id,
            )
            await reject_login('login_unverified')
            return None
    except Exception as exc:
        current_url = await _read_current_url(driver) or str(
            getattr(exc, 'url', '') or ''
        )
        if is_login_redirect(current_url, platform_id):
            logger.info(
                'Verified session unavailable for store %s: login_redirect (%s)',
                store.id,
                type(exc).__name__,
            )
            await reject_login('login_redirect', current_url)
            return None
        logger.info(
            'Verified session unavailable for store %s: navigation_failed (%s)',
            store.id,
            type(exc).__name__,
        )
        await _safe_close_driver(driver)
        fail('navigation_failed')
        return None

    if not is_external:
        try:
            cookies = await _read_cookies(driver)
            if cookies:
                from app.browser import cookie_vault, taobao_auth  # noqa: PLC0415
                from app.browser.chrome import PROFILES_DIR  # noqa: PLC0415
                from app.browser.wrapper import store_slug  # noqa: PLC0415

                spec = taobao_auth.platform_of(platform_id, 'seller')
                if spec is not None:
                    vault = cookie_vault.CookieVault(PROFILES_DIR)
                    profile = PROFILES_DIR / store_slug(store.name, store.id)
                    await vault.save(profile, spec, cookies)
        except Exception:
            logger.debug(
                'Best-effort cookie vault snapshot after session check skipped',
                exc_info=True,
            )

    return OpenedSucaiSession(
        driver=driver,
        session=VerifiedSession(
            store_id=store.id,
            store_name=store.name,
            is_logged_in=True,
            verified_route=verified_route,
            external=is_external,
        ),
    )


def make_session_provider(
    opened: OpenedSucaiSession,
    *,
    manager: Any = None,
    platform_id: str = 'taobao',
) -> SessionProvider:
    """Build M14 ``SessionProvider`` bound to *opened*'s store and live state."""

    async def _provide(store_id: str) -> VerifiedSession | None:
        if store_id != opened.session.store_id:
            return None
        if manager is not None:
            get_port = getattr(manager, 'get_cdp_port', None)
            port = (
                _valid_port(get_port(store_id)) if callable(get_port) else None
            )
            if port is None:
                return None
            is_ext_fn = getattr(manager, 'is_external_session', None)
            if (
                callable(is_ext_fn)
                and bool(is_ext_fn(store_id)) != opened.session.external
            ):
                return None
        if not await is_driver_logged_in(
            opened.driver, platform_id=platform_id
        ):
            return None
        return opened.session

    return _provide


async def resolve_session_for_store(
    store: Store | None,
    *,
    manager: Any = None,
    connector: CdpConnector | None = None,
    route_url: str = ALL_SUCAI_ROUTE_SPEC.page_url,
    verified_route: str = VERIFIED_ALL_SUCAI_ROUTE,
    timeout_ms: int = DEFAULT_CDP_TIMEOUT_MS,
    failure_reason: Callable[[SessionFailure], None] | None = None,
    login_handoff: LoginHandoff | None = None,
) -> tuple[OpenedSucaiSession | None, Callable[[], Awaitable[None]] | None]:
    """Resolve an ``OpenedSucaiSession`` alongside an async cleanup hook."""
    opened = await open_verified_session(
        store,
        manager=manager,
        connector=connector,
        route_url=route_url,
        verified_route=verified_route,
        timeout_ms=timeout_ms,
        failure_reason=failure_reason,
        login_handoff=login_handoff,
    )
    if opened is None:
        return None, None

    async def _cleanup() -> None:
        if opened.session.external:
            from app.browser.external_cdp import (  # noqa: PLC0415
                assert_external_action_allowed,
            )

            assert_external_action_allowed(opened.session, 'close_own_tab')
        await _safe_close_driver(opened.driver)

    return opened, _cleanup
