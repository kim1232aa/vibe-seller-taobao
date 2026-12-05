"""Pinduoduo seller pages and read-only collection session preflight."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import logging
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

from app.browser.taobao_auth import domain_matches

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.models.store import Store

logger = logging.getLogger(__name__)

PDD_HOME_URL = 'https://mms.pinduoduo.com/home/'
_PDD_SELLER_HOSTS = frozenset({'mms.pinduoduo.com', 'yingxiao.pinduoduo.com'})
_PDD_DOMAINS = ('pinduoduo.com',)
_PDD_CHALLENGE_PATHS = ('/antispider', '/verify', 'captcha')

PddHandoff = Callable[[Any, Callable[[], Awaitable[None]], str], bool]

_PDD_ACCESS_PROBE = r"""(() => {
  const text = document.body?.innerText || '';
  const login = /扫码登录|账户登录|账号登录|手机号登录|验证码登录/;
  const verification = /安全验证|人机验证|访问过于频繁|请完成验证|请拖动滑块/;
  const denied = /没有权限|暂无权限|权限不足|未开通|仅限主账号/;
  return {
    href: location.href,
    login: login.test(text),
    verification: verification.test(text),
    denied: denied.test(text),
    seller: /退出登录|切换店铺|商品管理|订单管理|数据中心|推广概况|明星店铺/.test(text)
      || Boolean(document.querySelector('#mf-mms-sycm-container, [class*="mallName"], [class*="shopName"]')),
  };
})()"""


def _parse_http(url: str) -> tuple[str, str] | None:
    try:
        parts = urlparse(url.strip())
    except ValueError:
        return None
    if parts.scheme not in ('http', 'https') or not parts.hostname:
        return None
    return parts.hostname.rstrip('.').lower(), parts.path.lower()


def _is_pdd_challenge_url(url: str) -> bool:
    parsed = _parse_http(url)
    return bool(parsed and domain_matches(parsed[0], _PDD_DOMAINS) and any(
        mark in parsed[1] for mark in _PDD_CHALLENGE_PATHS
    ))


def is_pdd_login_url(url: str) -> bool:
    """True for Pinduoduo login and verification routes."""
    parsed = _parse_http(url)
    return _is_pdd_challenge_url(url) or bool(
        parsed and domain_matches(parsed[0], _PDD_DOMAINS)
        and (parsed[1].startswith('/login') or parsed[0].startswith('login.'))
    )


def is_pdd_seller_url(url: str) -> bool:
    """True for Pinduoduo merchant-center routes outside login walls."""
    parsed = _parse_http(url)
    return bool(parsed and parsed[0] in _PDD_SELLER_HOSTS and not is_pdd_login_url(url))


def is_pdd_related_url(url: str) -> bool:
    parsed = _parse_http(url)
    return bool(parsed and domain_matches(parsed[0], _PDD_DOMAINS))


async def _page_access_code(driver: Any) -> str:
    page = getattr(driver, 'page', driver)
    for attempt in range(9):
        url = str(getattr(page, 'url', ''))
        if _is_pdd_challenge_url(url):
            return 'VERIFICATION_REQUIRED'
        if is_pdd_login_url(url):
            return 'LOGIN_REQUIRED'
        try:
            probe = await asyncio.wait_for(page.evaluate(_PDD_ACCESS_PROBE), 2)
        except Exception:
            probe = {}
        if isinstance(probe, dict):
            href = str(probe.get('href') or url)
            if probe.get('verification') or _is_pdd_challenge_url(href):
                return 'VERIFICATION_REQUIRED'
            if probe.get('login') or is_pdd_login_url(href):
                return 'LOGIN_REQUIRED'
            if probe.get('denied'):
                return 'RESTRICTED_ACCESS'
            if probe.get('seller') and is_pdd_seller_url(href):
                return ''
        if attempt < 8:
            await asyncio.sleep(0.5)
    return 'LOGIN_REQUIRED'


async def open_pdd_collect_session(
    store: Store,
    *,
    route_url: str,
    db: AsyncSession | None,
    store_selected: bool,
    manager: Any,
    driver_cls: Any,
    login_handoff: PddHandoff | None = None,
) -> tuple[Any, Any]:
    """Open a dedicated PDD tab in the browser assigned to the store."""
    from app.browser.collect_publish_session import (  # noqa: PLC0415
        StoreBrowserStartError,
    )
    from app.main_3_4.cdp_driver import DEFAULT_CDP_TIMEOUT_MS  # noqa: PLC0415

    if not is_pdd_seller_url(route_url):
        return None, None
    await manager.refresh_external_session(store)
    port = manager.get_cdp_port(store.id)
    if (
        port is None
        and store_selected
        and db is not None
        and store.external_cdp_port is None
        and manager.get_external_session(store.id) is None
    ):
        try:
            await manager.start_session(store, db)
        except Exception as exc:
            raise StoreBrowserStartError(
                f'店铺 {store.name} 浏览器启动失败（{type(exc).__name__}）'
            ) from exc
        port = manager.get_cdp_port(store.id)
    if port is None:
        return None, None

    try:
        driver = await driver_cls.connect(
            cdp_port=port, timeout_ms=DEFAULT_CDP_TIMEOUT_MS
        )
    except Exception as exc:
        logger.info('PDD CDP connect failed for %s: %s', store.name, type(exc).__name__)
        return None, None

    async def cleanup() -> None:
        try:
            await driver.close()
        except Exception:
            logger.debug('Closing PDD collection tab failed', exc_info=True)

    retain = False
    try:
        await driver.open_page(route_url)
        code = await _page_access_code(driver)
        if code:
            if login_handoff is not None:
                retain = login_handoff(driver, cleanup, code)
            return None, None
        retain = True
        return SimpleNamespace(driver=driver), cleanup
    except Exception as exc:
        logger.info('PDD tab preflight failed for %s: %s', store.name, type(exc).__name__)
        return None, None
    finally:
        if not retain:
            await cleanup()
