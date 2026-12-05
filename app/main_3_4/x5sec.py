"""Clear an Alibaba punish challenge with the existing slider solver.

The publisher tools in this space do not stop at ``_____tmd_____/punish``:
they open the challenge page in their own browser, drag the slider, and keep
the freshly issued ``x5sec`` cookie. This module is the same loop for us, built
on :mod:`app.browser.taobao_slider` instead of a second solver.

Two rules matter, and both come from observed behaviour rather than from the
widget itself:

1. A slide only counts when the server issues a **new** ``x5sec`` cookie. The
   widget's "verified" label and the ``/_____tmd_____/report`` beacon answer
   2xx even for rejected slides.
2. ``x5sec`` cookies are scoped to the endpoint that raised the challenge, so a
   challenge on ``stream-upload.taobao.com`` is cleared on that host, not
   globally.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
import html
import re
import time
from typing import Any
from urllib.parse import urljoin

from app.browser.taobao_slider import CdpSend, solve_slider
from app.utils import captcha as captcha_config

PUNISH_PATH = '_____tmd_____/punish'
PUNISH_ATTEMPTS = 8
PUNISH_RETRY_DELAY_S = 0.6
X5SEC_COOKIE = 'x5sec'
PENDING_CHALLENGE_TTL_S = 600

_PUNISH_URL = re.compile(
    r'(?:(?:https?:)?//[^/\s"\'<>]+)?'
    r'(?:/[^/\s"\'<>]*)*/_____tmd_____/punish\?[^\s"\'<>\\]+'
)

Solve = Callable[..., Awaitable[dict[str, Any]]]


@dataclass
class _PendingChallenge:
    url: str
    expires: float
    page: Any = None
    before: str | None = None


_pending_challenges: dict[str, _PendingChallenge] = {}


def _pending_challenge(store_id: str) -> _PendingChallenge | None:
    entry = _pending_challenges.get(store_id)
    if entry is not None and entry.expires <= time.monotonic():
        clear_pending_challenge(store_id)
        return None
    return entry


def record_pending_challenge(store_id: str, url: str) -> None:
    now = time.monotonic()
    for key in tuple(_pending_challenges):
        if _pending_challenges[key].expires <= now:
            clear_pending_challenge(key)
    _pending_challenges[store_id] = _PendingChallenge(
        url, now + PENDING_CHALLENGE_TTL_S
    )


def get_pending_challenge(store_id: str) -> str | None:
    entry = _pending_challenge(store_id)
    return entry.url if entry is not None else None


def clear_pending_challenge(store_id: str) -> None:
    _pending_challenges.pop(store_id, None)


def remember_challenge_opened(
    store_id: str, page: Any, url: str, before: str | None
) -> None:
    entry = _pending_challenge(store_id)
    if entry is None or entry.url != url:
        record_pending_challenge(store_id, url)
        entry = _pending_challenges[store_id]
    entry.page = page
    entry.before = before


def get_opened_challenge(
    store_id: str,
) -> tuple[Any, str, str | None] | None:
    entry = _pending_challenge(store_id)
    if entry is not None and entry.page is not None:
        return entry.page, entry.url, entry.before
    return None


async def challenge_tab(page: Any, url: str) -> Any:
    context = getattr(page, 'context', None)
    for candidate in getattr(context, 'pages', ()) or ():
        if getattr(candidate, 'url', None) == url and not getattr(
            candidate, 'is_closed', lambda: False
        )():
            return candidate
    new_page = getattr(context, 'new_page', None)
    return await new_page() if callable(new_page) else page


def auto_solve_enabled() -> bool:
    """Whether the UI asked challenges to be cleared without a click."""
    return captcha_config.is_captcha_auto_solve_enabled()


def find_punish_url(text: str, *, origin: str | None = None) -> str | None:
    """Return the punish URL embedded in a body, header or iframe ``src``."""
    if not text:
        return None
    cleaned = html.unescape(text).replace(r'\/', '/')
    match = _PUNISH_URL.search(cleaned)
    if not match:
        return None
    url = match.group(0)
    if url.startswith(('https://', 'http://')):
        return url
    return urljoin(origin, url) if origin else None


async def bring_page_to_front(page: Any) -> None:
    bring = getattr(page, 'bring_to_front', None)
    if not callable(bring):
        return
    with suppress(Exception):
        await bring()
    with suppress(Exception):
        session = await page.context.new_cdp_session(page)
        try:
            window = await session.send('Browser.getWindowForTarget', {})
            if window.get('bounds', {}).get('windowState') == 'minimized':
                await session.send(
                    'Browser.setWindowBounds',
                    {
                        'windowId': window['windowId'],
                        'bounds': {'windowState': 'normal'},
                    },
                )
        finally:
            with suppress(Exception):
                await session.detach()


async def cookie_value(
    context: Any, name: str, *, url: str | None = None
) -> str | None:
    """Read one cookie, optionally scoped to the challenge URL's origin.

    ``x5sec`` is issued per endpoint, so an unscoped read can return a stale
    cookie from a different host and hide the one we just earned.
    """
    jar = await context.cookies([url]) if url else await context.cookies()
    for cookie in jar:
        if cookie.get('name') == name:
            return cookie.get('value')
    return None


async def page_send(page: Any) -> CdpSend:
    """Adapt a Playwright page to the ``send(method, params)`` shape."""
    session = await page.context.new_cdp_session(page)

    async def send(method: str, params: dict[str, Any]) -> dict[str, Any]:
        return await session.send(method, params)

    return send


def _manual_challenge_required(opened: dict[str, Any]) -> dict[str, Any]:
    return {
        'cleared': False,
        'slider': None,
        'x5sec_changed': False,
        'human_required': True,
        'opened': bool(opened.get('opened')),
        'url': opened.get('url'),
        'x5sec_before': opened.get('x5sec_before'),
        'reason': (
            'human_required: auto-solve slider is disabled; '
            'complete verification manually'
        ),
    }


async def clear_punish(
    page: Any,
    punish_url: str,
    *,
    solve: Solve = solve_slider,
) -> dict[str, Any]:
    """Open ``punish_url``, drag the slider, and report whether x5sec changed."""
    if not auto_solve_enabled():
        opened = await open_challenge(page, punish_url=punish_url)
        return _manual_challenge_required(opened)
    context = page.context
    before = await cookie_value(context, X5SEC_COOKIE, url=punish_url)
    cleared = False
    try:
        await page.goto(punish_url)
        send = await page_send(page)
        slider: dict[str, Any] = {}
        for attempt in range(PUNISH_ATTEMPTS):
            slider = await solve(send)
            if slider.get('found') or slider.get('cleared'):
                break
            if attempt + 1 < PUNISH_ATTEMPTS:
                await asyncio.sleep(PUNISH_RETRY_DELAY_S)
        after = await cookie_value(context, X5SEC_COOKIE, url=punish_url)
        cleared = bool(after) and after != before
    finally:
        if not cleared:
            await bring_page_to_front(page)
    return {
        'cleared': cleared,
        'slider': slider,
        'x5sec_changed': cleared,
        'reason': None if cleared else 'no new x5sec cookie',
    }


async def recover_punish(
    page: Any,
    *,
    punish_url: str | None = None,
    fallback_url: str | None = None,
    solve: Solve = solve_slider,
) -> dict[str, Any]:
    """Clear the response challenge, one on the page, or the pending URL."""
    found = punish_url or await _find_on_page(page) or fallback_url
    if not found:
        return {
            'cleared': False,
            'slider': None,
            'x5sec_changed': False,
            'reason': 'no punish challenge on page',
        }
    return await clear_punish(page, found, solve=solve)


async def open_challenge(
    page: Any,
    *,
    punish_url: str | None = None,
    fallback_url: str | None = None,
) -> dict[str, Any]:
    """Open the challenge and leave the drag to a human."""
    found = punish_url or await _find_on_page(page) or fallback_url
    if not found:
        await bring_page_to_front(page)
        return {
            'opened': False,
            'url': None,
            'x5sec_before': None,
            'reason': 'no punish challenge on page',
        }
    context = page.context
    before = await cookie_value(context, X5SEC_COOKIE, url=found)
    try:
        if getattr(page, 'url', None) != found:
            await page.goto(found)
    finally:
        await bring_page_to_front(page)
    return {
        'opened': True,
        'url': found,
        'x5sec_before': before,
        'reason': None,
    }


async def challenge_status(
    page: Any,
    *,
    url: str | None = None,
    before: str | None = None,
) -> dict[str, Any]:
    """Report whether a human-cleared challenge produced a new cookie."""
    target = url or await _find_on_page(page)
    challenged = bool(target)
    now = (
        await cookie_value(page.context, X5SEC_COOKIE, url=target)
        if target
        else None
    )
    cleared = bool(now) and now != before
    return {
        'challenged': challenged,
        'cleared': cleared,
        'x5sec_changed': cleared,
        'reason': None if cleared else 'no new x5sec cookie',
    }


async def _find_on_page(page: Any) -> str | None:
    try:
        found = find_punish_url(page.url)
    except Exception:
        found = None
    if found:
        return found
    try:
        found = find_punish_url(await page.content(), origin=page.url)
    except Exception:
        found = None
    if found:
        return found
    for frame in getattr(page, 'frames', []):
        found = find_punish_url(getattr(frame, 'url', '') or '')
        if found:
            return found
    return None
