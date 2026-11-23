"""Post-submit half of the Taobao login, ported from ``lib/autologin.mjs``.

``autoLoginViaChrome`` (autologin.mjs:503-568) runs five steps after the
password is submitted, and this module is that sequence unchanged:

1. poll up to 8 times, 800 ms apart, for the ``#nc_1_n1z`` slider;
2. drag it right to the end with ``solveSliderViaChrome`` (three variants,
   stops as soon as the slider is found);
3. click login once more when a drag was attempted, then wait 600 ms;
4. wait 3.2 s, read ``Network.getAllCookies`` and judge the session;
5. when the session did not open, scan the page text and tell
   "account or password is wrong" apart from "a human is needed".

The puzzle / click-select / SMS challenge is never answered here: it is
detected and handed back to the human with a login hint. ``solve_drag=False``
turns the automated drag off for one call -- detection and the hand-off still
work, and not a single mouse event leaves this module.

The drag lives in :mod:`app.browser.taobao_slider` (the faithful port of
``lib/slider.mjs``), the same two-layer split as the reference project.
``send`` and ``sleep`` are injected so tests run without a browser and the
module stays platform-neutral (no paths, no process names, no drive letters).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable
from contextlib import AsyncExitStack
from dataclasses import dataclass, replace
from typing import Any

from playwright.async_api import Error as PlaywrightError

from app.browser.taobao_slider import (
    flatten_frame_tree_with_parents,
    probe_captcha,
    solve_slider,
)

CdpSend = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]
Sleep = Callable[[float], Awaitable[None]]

# autologin.mjs:37 — the havana form and the punish page both live in child
# frames, and the red login error renders there too.
LOGIN_FRAME_HINTS = (
    'havanalogin.taobao.com',
    'mini_login.htm',
    'login.taobao.com',
    'login.tmall.com',
    'login.alibaba.com',
    'login.1688.com',
)

# autologin.mjs:507-511 — the slider renders after the punish redirect.
SLIDER_PROBES = 8
SLIDER_PROBE_MS = 800.0
# autologin.mjs:512-518 — one extra submit after a drag, then let it run.
RESUBMIT_MS = 800.0
AFTER_RESUBMIT_MS = 600.0
# autologin.mjs:521 — some sites redirect at once, some take a few seconds.
SETTLE_MS = 3200.0

HINT_LOGGED_IN = '已代填并登录成功，可以点「检测」复核'
HINT_BAD_CREDENTIALS = (
    '站点提示「账号或密码不正确」—— 去店铺详情里把账号/密码改对后，'
    '再点一次「重新登录（代填）」'
)
HINT_DRAGGED = (
    '滑块已自动滑到底并重新提交，但登录态还没建立 —— '
    '请在窗口里看一下是否有其它验证（短信/点选）'
)
HINT_SLIDER_OFF = '检测到滑块验证，自动拖拽已关闭 —— 请在弹出的窗口里手动完成验证'
HINT_CAPTCHA = '账号密码已填好并提交，但页面有验证码/风控 —— 请在弹出的窗口里手动完成验证'
HINT_UNCONFIRMED = '账号密码已填入并尝试提交，但登录态还没建立 —— 请在那个窗口里确认（可能要滑块/短信）'


async def _sleep_ms(ms: float) -> None:
    """The reference calls ``waitForTimeout(ms)``; ``asyncio.sleep`` wants s."""
    await asyncio.sleep(ms / 1000.0)


@dataclass(frozen=True)
class SliderReport:
    """``dragged`` means a drag happened; ``cleared`` means the knob is gone."""

    found: bool = False
    dragged: bool = False
    cleared: bool = False
    variant: str = ''
    reason: str = ''
    selector: str = ''
    enabled: bool = True
    attempts: int = 0


@dataclass(frozen=True)
class LoginOutcome:
    logged_in: bool
    evidence: str
    matched: tuple[str, ...]
    reason: str
    slider: SliderReport
    failure: str | None
    page_text: str
    hint: str

    def attempt_fields(self) -> dict[str, Any]:
        """Fields to merge into the caller's ``LoginAttempt``."""
        return {
            'status': self.failure or 'submitted',
            'logged_in': self.logged_in,
            'needs_user': not self.logged_in,
            'slider': self.slider,
            'hint': self.hint,
            'page_error_text': self.page_text[:500],
            'selector': self.slider.selector,
        }


# autologin.mjs:271-321 (``buildSubmitExpression``): submit only, never touch
# the inputs, so a password the human already corrected is not overwritten.
_SUBMIT_JS = r"""(() => { /* vibe-store-resubmit */
  const vis = el => { const s = getComputedStyle(el);
    return el.getClientRects().length > 0 && s.visibility === 'visible' &&
      !el.closest('[hidden],[inert],[aria-hidden="true"]'); };
  const all = sel => [...document.querySelectorAll(sel)].filter(vis);
  const pass = all('input[type="password"]')
    .find(el => !el.matches(':disabled,[readonly]'));
  const form = pass?.form || document.querySelector('form');
  const area = form || document;
  const cand = el => vis(el) && (!el.form || el.form === form) &&
    !el.closest('a[href]:not([href="#"]):not([href^="javascript:"]),'
      + 'button:disabled,[aria-disabled="true"]');
  const cssBtn = [...area.querySelectorAll('button.fm-button,'
    + 'button[type="submit"],input[type="submit"],.fm-btn button')].find(cand);
  const txtBtn = [...area.querySelectorAll('button,input[type="button"],'
    + '[role="button"],a:not([href]),a[href="#"],a[href^="javascript:"],div,span')]
    .find(el => cand(el) && (!/^(A|DIV|SPAN)$/.test(el.tagName) || !el.children.length)
      && /^(登录|立即登录|登 录|马上登录|提交|sign in|log in)$/i
        .test((el.value || el.innerText || '').trim()));
  const btn = cssBtn || txtBtn;
  if (btn) { btn.click();
    return {status: 'submitted', submit_method: cssBtn ? 'css' : 'text'}; }
  if (form && form.method.toLowerCase() === 'post' &&
    typeof HTMLFormElement.prototype.requestSubmit === 'function') {
    HTMLFormElement.prototype.requestSubmit.call(form);
    return {status: 'submitted', submit_method: 'request_submit'}; }
  return {status: 'form_unavailable'};
})()"""

# autologin.mjs:687-705 (``buildErrorScanExpression``): the red login error is
# rendered inside the havana iframe, not in the top document.
_SCAN_JS = r"""(() => { /* vibe-store-scan */
  const vis = el => el.getClientRects().length > 0 &&
    getComputedStyle(el).visibility === 'visible';
  const all = sel => [...document.querySelectorAll(sel)].filter(vis);
  const hints = all('[role="alert"],.login-error,#error,[class*="error"],'
      + '[class*="err-"],[class*="tips"],[class*="msg"]')
    .slice(0, 20).map(n => (n.innerText || '').trim())
    .filter(t => t && t.length <= 120);
  return {ok: true, hints,
    body: (document.body?.innerText || '').slice(0, 4000)};
})()"""


def submit_expression() -> str:
    """The submit-only script (exposed so tests assert it never refills)."""
    return _SUBMIT_JS


def scan_expression() -> str:
    """The page-text scan script."""
    return _SCAN_JS


def _frames_in_order(
    tree: Any, hints: Iterable[str]
) -> list[dict[str, Any]]:
    """Frame-chain order for the extra submit and the text scan.

    Mirrors ``frameOrder``: frames whose URL matches the login hints first,
    then the rest, deepest first. Only these two steps need it; the slider
    probe keeps its own ordering inside ``taobao_slider``.
    """
    node = tree.get('frameTree') if isinstance(tree, dict) else None
    flat = flatten_frame_tree_with_parents(node)
    wanted = [str(h or '').lower() for h in hints if h]

    def hinted(frame: dict[str, Any]) -> bool:
        url = frame['url'].lower()
        return any(w in url for w in wanted)

    return sorted(flat, key=lambda f: (not hinted(f), -f['depth']))


async def _evaluate(send: CdpSend, frame_id: str, expression: str) -> Any:
    world = await send(
        'Page.createIsolatedWorld',
        {
            'frameId': frame_id,
            'worldName': 'vibe-store-login-flow',
            'grantUniversalAccess': False,
        },
    )
    context_id = (world or {}).get('executionContextId')
    if type(context_id) is not int:
        return None
    reply = await send(
        'Runtime.evaluate',
        {
            'expression': expression,
            'returnByValue': True,
            'awaitPromise': False,
            'contextId': context_id,
        },
    )
    return ((reply or {}).get('result') or {}).get('value')


def _candidate_ids(
    tree: Any, frame_id: str, hints: Iterable[str]
) -> list[str]:
    ids = [frame_id, *(f['id'] for f in _frames_in_order(tree, hints))]
    return list(dict.fromkeys(fid for fid in ids if fid))


async def _tree(send: CdpSend) -> Any:
    try:
        return await send('Page.getFrameTree', {})
    except Exception:  # no frame tree means "try the known frame only"
        return {}


async def _resubmit(
    send: CdpSend, *, frame_id: str, hints: Iterable[str]
) -> bool:
    """``buildSubmitExpression`` across candidate frames; first click wins."""
    for fid in _candidate_ids(await _tree(send), frame_id, hints):
        try:
            value = await _evaluate(send, fid, _SUBMIT_JS)
        except Exception:  # a frame can vanish between submit and drag
            continue
        if isinstance(value, dict) and value.get('status') == 'submitted':
            return True
    return False


async def _scan_page_text(
    send: CdpSend, *, frame_id: str, hints: Iterable[str]
) -> str:
    """First candidate frame that reports text wins, as ``evaluateInFrames``."""
    for fid in _candidate_ids(await _tree(send), frame_id, hints):
        try:
            value = await _evaluate(send, fid, _SCAN_JS)
        except Exception:
            continue
        if not isinstance(value, dict):
            continue
        parts = [
            str(h) for h in (value.get('hints') or []) if isinstance(h, str)
        ]
        body = value.get('body')
        if isinstance(body, str):
            parts.append(body)
        text = ' '.join(p for p in parts if p).strip()
        if text:
            return text[:4000]
    return ''


async def _read_cookies(
    send: CdpSend,
) -> tuple[list[dict[str, Any]], bool]:
    """autologin.mjs:522-524 — getAllCookies, with the read state reported."""
    try:
        await send('Network.enable', {})
    except Exception:
        pass
    try:
        reply = await send('Network.getAllCookies', {})
    except Exception:
        return [], False
    cookies = reply.get('cookies') if isinstance(reply, dict) else None
    if not isinstance(cookies, list):
        return [], False
    return [c for c in cookies if isinstance(c, dict)], True


async def _current_url(send: CdpSend, fallback: str) -> str:
    """Read ``location.href`` after the redirect, not the pre-submit snapshot.

    A stale login URL would make ``judge_login``'s login-page veto reject a
    session that really opened, so the URL is read from the live document.
    """
    try:
        reply = await send(
            'Runtime.evaluate',
            {
                'expression': 'location.href',
                'returnByValue': True,
                'awaitPromise': False,
            },
        )
    except Exception:
        return fallback
    value = ((reply or {}).get('result') or {}).get('value')
    return value if isinstance(value, str) and value else fallback


async def _await_slider(
    send: CdpSend,
    *,
    hints: Iterable[str],
    solve_drag: bool,
    sleep: Sleep,
) -> SliderReport:
    """autologin.mjs:507-511 — up to 8 probes, 800 ms apart, stop when found."""
    list_hints = list(hints)
    pause = sleep or _sleep_ms
    report = SliderReport(enabled=solve_drag)
    for attempt in range(SLIDER_PROBES):
        if attempt:
            await pause(SLIDER_PROBE_MS)
        if solve_drag:
            raw: dict[str, Any] = await solve_slider(
                send, list_hints, sleep=pause
            )
        else:
            probed = await probe_captcha(send, list_hints)
            raw = {
                'found': probed.get('has_captcha'),
                'dragged': False,
                'cleared': False,
                'variant': None,
                'reason': probed.get('reason'),
                'attempts': [],
                'probe': probed.get('probe'),
            }
        probe = raw.get('probe') if isinstance(raw.get('probe'), dict) else {}
        report = SliderReport(
            found=bool(raw.get('found')),
            dragged=bool(raw.get('dragged')),
            cleared=bool(raw.get('cleared')),
            variant=str(raw.get('variant') or ''),
            reason=str(raw.get('reason') or ''),
            selector=str(probe.get('knobSel') or ''),
            enabled=solve_drag,
            attempts=len(raw.get('attempts') or []),
        )
        if report.found:
            break
    return report


async def complete_login(
    *,
    send: CdpSend,
    url: str,
    judge: Callable[..., Any],
    classify: Callable[[str | None], str | None],
    hints: Iterable[str] = (),
    frame_id: str = '',
    solve_drag: bool = True,
    settle_ms: float = SETTLE_MS,
    sleep: Sleep | None = None,
    recheck: Callable[[], Awaitable[Any]] | None = None,
) -> LoginOutcome:
    """Run the post-submit chain and report what the site actually shows.

    ``judge(cookies, url, *, cookie_read_ok)`` and ``classify(text)`` are
    injected so this module never imports ``taobao_auth`` (no import cycle).
    ``recheck`` is the read-only DOM inspection the caller already has: it
    catches a challenge that only shows up as a selector (``#nc_1_n1z``,
    ``iframe[src*=punish]``, ...) with no matching page text, which a text
    scan alone would miss.
    """
    pause = sleep or _sleep_ms
    slider = await _await_slider(
        send, hints=hints, solve_drag=solve_drag, sleep=pause
    )
    if not solve_drag and slider.found:
        return LoginOutcome(
            logged_in=False,
            evidence='none',
            matched=(),
            reason='Slider needs a human',
            slider=slider,
            failure='needs_human_verification',
            page_text='',
            hint=HINT_SLIDER_OFF,
        )
    if slider.dragged:
        await pause(RESUBMIT_MS)
        await _resubmit(send, frame_id=frame_id, hints=hints)
        await pause(AFTER_RESUBMIT_MS)
    await pause(settle_ms)
    cookies, read_ok = await _read_cookies(send)
    state = judge(
        cookies, await _current_url(send, url), cookie_read_ok=read_ok
    )
    if state.logged_in:
        return LoginOutcome(
            logged_in=True,
            evidence=str(state.evidence),
            matched=tuple(state.matched),
            reason=str(state.reason),
            slider=slider,
            failure=None,
            page_text='',
            hint=HINT_LOGGED_IN,
        )
    page_text = await _scan_page_text(send, frame_id=frame_id, hints=hints)
    failure = classify(page_text)
    selector = ''
    if recheck is not None:
        try:
            observed = await recheck()
        except Exception:  # the DOM inspection is best-effort, never fatal
            observed = None
        status = getattr(observed, 'status', '')
        if status in {'needs_human_verification', 'bad_credentials'}:
            failure = status
            selector = str(getattr(observed, 'selector', '') or '')
            page_text = page_text or str(
                getattr(observed, 'page_error_text', '') or ''
            )
    if failure == 'bad_credentials':
        hint = HINT_BAD_CREDENTIALS
    elif failure == 'needs_human_verification':
        hint = HINT_CAPTCHA
    elif slider.dragged:
        hint = HINT_DRAGGED
    else:
        hint = HINT_UNCONFIRMED
    return LoginOutcome(
        logged_in=False,
        evidence=str(state.evidence),
        matched=tuple(state.matched),
        reason=str(state.reason),
        slider=replace(slider, selector=selector or slider.selector),
        failure=failure,
        page_text=page_text,
        hint=hint,
    )


def merge_attempt(attempt: Any, outcome: LoginOutcome | None) -> Any:
    """Fold the chain's result into the caller's frozen ``LoginAttempt``.

    ``None`` means the CDP session or the chain timed out: report
    ``unconfirmed`` rather than guessing a pass.
    """
    if outcome is None:
        return replace(attempt, status='unconfirmed')
    return replace(
        attempt,
        status=outcome.failure or 'submitted',
        logged_in=outcome.logged_in,
        hint=outcome.hint,
        page_error_text=outcome.page_text[:500],
        selector=outcome.slider.selector or attempt.selector,
    )


async def complete_login_on_page(
    page: Any,
    *,
    judge: Callable[..., Any],
    classify: Callable[[str | None], str | None],
    recheck: Callable[[], Awaitable[Any]] | None = None,
    frame_id: str = '',
    solve_drag: bool = True,
    settle_ms: float = SETTLE_MS,
    sleep: Sleep | None = None,
) -> LoginOutcome | None:
    """``complete_login`` against a Playwright page's own CDP session.

    ``None`` means the session could not be opened or the chain timed out;
    the caller then reports ``unconfirmed`` rather than a guess. The page is
    never navigated and the window is never closed, so a human can finish a
    challenge and the tab keeps its session.
    """
    try:
        async with (
            asyncio.timeout(30 + settle_ms / 1000.0),
            AsyncExitStack() as stack,
        ):
            session = await page.context.new_cdp_session(page)
            stack.push_async_callback(_detach, session)
            return await complete_login(
                send=session.send,
                url=page.main_frame.url,
                judge=judge,
                classify=classify,
                hints=LOGIN_FRAME_HINTS,
                frame_id=frame_id,
                solve_drag=solve_drag,
                settle_ms=settle_ms,
                sleep=sleep,
                recheck=recheck,
            )
    except (OSError, PlaywrightError, TimeoutError):
        return None


async def _detach(session: Any) -> None:
    try:
        async with asyncio.timeout(0.5):
            await session.detach()
    except (OSError, PlaywrightError):
        pass
