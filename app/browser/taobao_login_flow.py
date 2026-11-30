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
detected and handed back to the human with a login hint. ``solve_drag=None``
(the default) reads :func:`app.utils.captcha.is_captcha_auto_solve_enabled`
(which defaults to ``False`` / manual); ``solve_drag=False`` always turns the
automated drag off -- detection and the hand-off still work, and not a single
mouse event leaves this module.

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
from app.utils.captcha import is_captcha_auto_solve_enabled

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
HINT_SLIDER_OFF = (
    '检测到滑块验证，自动拖拽已关闭 —— 请在弹出的窗口里手动完成验证'
)
HINT_CAPTCHA = (
    '账号密码已填好并提交，但页面有验证码/风控 —— 请在弹出的窗口里手动完成验证'
)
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


LOGIN_DOM = r"""opts => {
  const vis = el => { const s = getComputedStyle(el);
    return el.getClientRects().length > 0 && s.visibility === 'visible' &&
      !el.closest('[hidden],[inert],[aria-hidden="true"]'); };
  const all = sel => [...document.querySelectorAll(sel)].filter(vis);
  const state = () => ({ selector: opts.selectors.find(s => all(s).length) || '',
    errors: all('[role="alert"],.login-error,#error,[class*="error"],'
      + '[class*="err-"],[class*="tips"],[class*="msg"]')
      .slice(0, 20).map(n => n.innerText?.trim().slice(0, 160) || ''),
    body: (document.body?.innerText || '').slice(0, 4000) });
  const inputs = sel => all(sel).filter(el =>
    el instanceof HTMLInputElement && !el.matches(':disabled,[readonly]'));
  const findUser = () => inputs('#fm-login-id,input[name="fm-login-id"],'
    + 'input[name="loginId"],input[id*="login"],input[autocomplete="username"]')
    .find(el => ['text','email','tel'].includes(el.type))
    || inputs('input').find(el => ['text','email','tel'].includes(el.type)
      && el.autocomplete !== 'one-time-code'
      && !/captcha|verify|sms|code|search/i.test(el.name + ' ' + el.id));
  const findPass = () => inputs('#fm-login-password,'
    + 'input[name="fm-login-password"],input[type="password"]')
    .find(el => el.type === 'password');
  const tabNames = ['密码登录', '账号登录', '账号密码登录', '账户登录'];
  const findTab = () => all('a,button,div,span,[role="tab"],[role="button"]')
    .find(el => tabNames.includes((el.innerText || '').trim()));
  let user = findUser(), pass = findPass();
  if (opts.operation === 'inspect') {
    const ok = !!(user && pass && user.form === pass.form);
    return {...state(), form: ok, switchable: !ok && !!findTab()}; }
  if (location.origin !== opts.origin || location.pathname !== opts.path)
    return {status: 'not_login_page'};
  if (!user || !pass) { const tab = findTab();
    if (tab) { tab.click(); user = findUser(); pass = findPass();
      if (!user || !pass) return {status: 'tab_switched'}; } }
  const form = pass?.form;
  if (!user || !pass || user.form !== pass.form) return {status: 'form_unavailable'};
  const challenge = state().selector;
  if (challenge) return {status: 'needs_human_verification', selector: challenge};
  const safeTarget = (action, method) => { if (!form) return true;
    const u = new URL(action || form.action, document.baseURI);
    const m = (method || form.getAttribute('method') || '').toLowerCase();
    return opts.origins.includes(u.origin) && !u.username && !u.password && m !== 'get'; };
  if (form && !safeTarget()) return {status: 'form_unavailable'};
  const area = form || pass.closest('.login-form,.fm-login,#login-form') || document;
  const terms = [...area.querySelectorAll('input[type="checkbox"]')].filter(box => {
    const labels = [...(box.labels || [])].filter(vis);
    if (!vis(box) && !labels.length) return false;
    const txt = labels.map(e => e.innerText).join(' ') + ' ' +
      (box.getAttribute('aria-label') || '') + ' ' + (box.parentElement?.innerText || '');
    return /协议|条款|隐私|守则|terms|privacy/i.test(txt) &&
      !/记住我|营销|remember me|marketing/i.test(txt); });
  for (const box of terms) { if (box.checked) continue;
    if (!opts.acceptTerms || box.matches(':disabled')) return {status: 'terms_required'};
    if (vis(box)) box.click(); else if (box.labels?.length) box.labels[0].click();
    if (!box.checked) return {status: 'terms_required'}; }
  const setVal = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
  for (const [el, val] of [[user, opts.username], [pass, opts.password]]) {
    setVal.call(el, val);
    el.dispatchEvent(new Event('input', {bubbles: true, composed: true}));
    el.dispatchEvent(new Event('change', {bubbles: true}));
    el.dispatchEvent(new KeyboardEvent('keyup', {bubbles: true, key: 'a'})); }
  const afterFill = state().selector;
  if (afterFill) return {status: 'needs_human_verification', selector: afterFill};
  if (user.value !== opts.username || pass.value !== opts.password ||
    !user.isConnected || !pass.isConnected) return {status: 'form_unavailable'};
  const cand = el => vis(el) && (!el.form || el.form === form) &&
    !el.closest('a[href]:not([href="#"]):not([href^="javascript:"]),button:disabled,[aria-disabled="true"]');
  const cssBtn = [...area.querySelectorAll('button.fm-button,button[type="submit"],'
    + 'input[type="submit"],.fm-btn button')].find(cand);
  const txtBtn = [...area.querySelectorAll('button,input[type="button"],'
    + '[role="button"],a:not([href]),a[href="#"],a[href^="javascript:"],div,span')]
    .find(el => cand(el) && (!/^(A|DIV|SPAN)$/.test(el.tagName) || !el.children.length)
      && /^(登录|立即登录|登 录|马上登录|提交|sign in|log in)$/i
        .test((el.value || el.innerText || '').trim()));
  const btn = cssBtn || txtBtn;
  const blockPlainGet = () => window.addEventListener('submit', e => {
    if (!e.defaultPrevented) e.preventDefault(); }, {once: true});
  if (btn) {
    const act = btn.getAttribute('formaction'), met = btn.getAttribute('formmethod');
    if (!safeTarget(act, met)) return {status: 'form_unavailable'};
    if (form && btn.matches('button[type="submit"],button:not([type]),input[type="submit"]')
      && (met || form.method).toLowerCase() !== 'post') blockPlainGet();
    btn.click(); return {status: 'submitted', submit_method: cssBtn ? 'css' : 'text'}; }
  if (form?.querySelector('button:not([type]),button[type="submit"],input[type="submit"]'))
    return {status: 'form_unavailable'};
  if (form && form.method.toLowerCase() === 'post' &&
    typeof HTMLFormElement.prototype.requestSubmit === 'function') {
    if (!safeTarget() || !form.checkValidity()) return {status: 'form_unavailable'};
    HTMLFormElement.prototype.requestSubmit.call(form);
    return {status: 'submitted', submit_method: 'request_submit'}; }
  if (area.querySelector('button:disabled,[aria-disabled="true"]'))
    return {status: 'form_unavailable'};
  pass.focus(); if (document.activeElement !== pass) return {status: 'form_unavailable'};
  if (form && form.method.toLowerCase() !== 'post') blockPlainGet();
  for (const type of ['keydown', 'keypress', 'keyup']) pass.dispatchEvent(
    new KeyboardEvent(type, {key: 'Enter', code: 'Enter', keyCode: 13, which: 13,
      bubbles: true, cancelable: true}));
  return {status: 'submitted', submit_method: 'enter'};
}"""


def submit_expression() -> str:
    """The submit-only script (exposed so tests assert it never refills)."""
    return _SUBMIT_JS


def scan_expression() -> str:
    """The page-text scan script."""
    return _SCAN_JS


def _frames_in_order(tree: Any, hints: Iterable[str]) -> list[dict[str, Any]]:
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


def _candidate_ids(tree: Any, frame_id: str, hints: Iterable[str]) -> list[str]:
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
    targets: Iterable[_FrameTarget],
) -> str:
    """collect the login-error text from every frame, error hints first.

    A shell page has body text of its own (``shell``), so stopping at the
    first frame with any text would hide the havana iframe's red error line --
    the exact failure the reference ``evaluateInFrames`` avoids by preferring
    the frame that carries the form. Collecting across frames (keeping hints
    from every frame, bodies after) means an OOPIF error is found no matter
    which frame is the shell.
    """
    hints: list[str] = []
    bodies: list[str] = []
    for target in targets:
        try:
            value = await _evaluate(target.send, target.frame_id, _SCAN_JS)
        except Exception:
            continue
        if not isinstance(value, dict):
            continue
        hints.extend(
            str(h) for h in (value.get('hints') or []) if isinstance(h, str)
        )
        body = value.get('body')
        if isinstance(body, str) and body.strip():
            bodies.append(body.strip())
    text = ' '.join([*hints, *bodies]).strip()
    return text[:4000]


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


@dataclass(frozen=True)
class _FrameTarget:
    """A Playwright frame plus the CDP session that owns it.

    ``frame_id`` comes from *that session's own* ``Page.getFrameTree``: the
    root session's tree does not contain an out-of-process iframe, and the
    Playwright client ``Frame`` has no ``id`` attribute at all (verified
    against the real ``playwright.async_api.Frame``). Asking the root session
    to run an isolated world for an OOPIF frame id fails with "No frame for
    given id found", so the id must always be paired with its own send.
    """

    frame: Any
    frame_id: str
    url: str
    send: CdpSend
    kind: str  # 'main' | 'child' | 'oopif'


async def _own_root_id(send: CdpSend) -> str:
    """The frame id this CDP session's own frame tree starts from."""
    tree = await _tree(send)
    node = tree.get('frameTree') if isinstance(tree, dict) else None
    return str((node or {}).get('frame', {}).get('id') or '')


async def _targets(
    page: Any,
    stack: AsyncExitStack,
    *,
    root_send: CdpSend,
    frame_id: str,
    hints: Iterable[str],
) -> list[_FrameTarget]:
    """Every candidate frame in hint order, each with a session that owns it.

    Frames are enumerated with ``page.frames`` — Playwright resolves OOPIFs
    there and hands back a Frame whose session can address it. The main frame
    reuses ``root_send``; every other frame gets ``new_cdp_session(frame)``
    and its own ``Page.getFrameTree`` to learn the frame id that session
    actually owns. Ordering puts hinted frames first, then same-process
    children, then OOPIFs (so the cheap path stays cheap), with
    ``frame_id`` (the frame the form lived in) first of all.
    """
    hints_l = [str(h or '').lower() for h in hints if h]

    def hinted(frame: Any) -> int:
        url = str(getattr(frame, 'url', '') or '').lower()
        return 0 if any(h in url for h in hints_l) else 1

    frames = list(getattr(page, 'frames', ()) or ())
    frames.sort(key=lambda f: (f is not page.main_frame, hinted(f)))
    targets: list[_FrameTarget] = []
    seen_ids: set[str] = set()
    for frame in frames:
        url = str(getattr(frame, 'url', '') or '')
        if frame is page.main_frame:
            fid = await _own_root_id(root_send)
            kind = 'main'
            send = root_send
        else:
            send = None
            try:
                session = await page.context.new_cdp_session(frame)
            except (OSError, PlaywrightError):
                session = None
            if session is None:
                continue
            stack.push_async_callback(_detach, session)
            fid = await _own_root_id(session.send)
            send = session.send
            kind = 'oopif' if _runs_elsewhere(frame) else 'child'
        if not fid or fid in seen_ids:
            continue
        seen_ids.add(fid)
        targets.append(_FrameTarget(frame, fid, url, send, kind))
    if frame_id:
        targets.sort(key=lambda t: 0 if t.frame_id == frame_id else 1)
    return targets


def _runs_elsewhere(frame: Any) -> bool:
    """Best-effort OOPIF signal; only used to label a target, never to route."""
    return str(getattr(frame, 'name', '') or '') == '' and bool(
        getattr(frame, 'parent_frame', None)
    )


async def _resubmit_targets(targets: Iterable[_FrameTarget]) -> bool:
    for target in targets:
        try:
            value = await _evaluate(target.send, target.frame_id, _SUBMIT_JS)
        except Exception:  # a frame can vanish between submit and drag
            continue
        if isinstance(value, dict) and value.get('status') == 'submitted':
            return True
    return False


async def _await_slider(
    targets: Iterable[_FrameTarget],
    *,
    solve_drag: bool,
    sleep: Sleep,
) -> SliderReport:
    """autologin.mjs:507-511 -- up to 8 probes, 800 ms apart, stop.

    Probes every candidate frame through its *own* session: an OOPIF the
    root session cannot address is only reachable this way (real Chromium
    answers "No frame for given id found" otherwise). The drag then runs on
    that same session, so coordinates live in the frame's viewport, which
    ``slider.mjs``'s frame-chain math reduces to zero offset for the frame
    itself.
    """
    list_targets = list(targets)
    pause = sleep or _sleep_ms
    report = SliderReport(enabled=solve_drag)
    for attempt in range(SLIDER_PROBES):
        if attempt:
            await pause(SLIDER_PROBE_MS)
        for target in list_targets:
            if solve_drag:
                try:
                    raw: dict[str, Any] = await solve_slider(
                        target.send, [], sleep=pause
                    )
                except Exception:
                    continue
            else:
                try:
                    probed = await probe_captcha(target.send, [])
                except Exception:
                    continue
                raw = {
                    'found': probed.get('has_captcha'),
                    'dragged': False,
                    'cleared': False,
                    'variant': None,
                    'reason': probed.get('reason'),
                    'attempts': [],
                    'probe': probed.get('probe'),
                }
            if not raw.get('found'):
                continue
            probe = (
                raw.get('probe') if isinstance(raw.get('probe'), dict) else {}
            )
            report = SliderReport(
                found=True,
                dragged=bool(raw.get('dragged')),
                cleared=bool(raw.get('cleared')),
                variant=str(raw.get('variant') or ''),
                reason=str(raw.get('reason') or ''),
                selector=str(probe.get('knobSel') or ''),
                enabled=solve_drag,
                attempts=len(raw.get('attempts') or []),
            )
            return report
    return report


async def complete_login(
    *,
    send: CdpSend,
    url: str,
    judge: Callable[..., Any],
    classify: Callable[[str | None], str | None],
    targets: Iterable[_FrameTarget],
    hints: Iterable[str] = (),
    frame_id: str = '',
    solve_drag: bool | None = None,
    settle_ms: float = SETTLE_MS,
    sleep: Sleep | None = None,
    recheck: Callable[[], Awaitable[Any]] | None = None,
    resubmit_fn: Callable[[], Awaitable[bool]] | None = None,
    scan_fn: Callable[[], Awaitable[str]] | None = None,
) -> LoginOutcome:
    """Run the post-submit chain and report what the site actually shows.

    ``judge(cookies, url, *, cookie_read_ok)`` and ``classify(text)`` are
    injected so this module never imports ``taobao_auth`` (no import cycle).
    ``targets`` pairs every candidate frame with the CDP session that owns
    it; the slider drag and the text scan run through those sessions so an
    OOPIF is driven by its own renderer. ``recheck`` is the read-only DOM
    inspection the caller already has: it catches a challenge that only
    shows up as a selector with no matching page text.
    """
    pause = sleep or _sleep_ms
    effective_drag = (
        is_captcha_auto_solve_enabled() if solve_drag is None else solve_drag
    )
    slider = await _await_slider(
        targets, solve_drag=effective_drag, sleep=pause
    )
    if not effective_drag and slider.found:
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
        if resubmit_fn is not None:
            await resubmit_fn()
        else:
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
    page_text = (
        await scan_fn()
        if scan_fn is not None
        else await _scan_page_text(targets)
    )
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
    solve_drag: bool | None = None,
    settle_ms: float = SETTLE_MS,
    sleep: Sleep | None = None,
) -> LoginOutcome | None:
    """``complete_login`` against a Playwright page's own CDP session.

    ``None`` means the session could not be opened or the chain timed out;
    the caller then reports ``unconfirmed`` rather than a guess. The page is
    never navigated and the window is never closed, so a human can finish a
    challenge and the tab keeps its session. Frames that live in another
    renderer (OOPIF) get their own CDP session, so the isolated world for
    the havana iframe is always created in the process that owns it.
    """
    try:
        async with (
            asyncio.timeout(30 + settle_ms / 1000.0),
            AsyncExitStack() as stack,
        ):
            session = await page.context.new_cdp_session(page)
            stack.push_async_callback(_detach, session)
            targets = await _targets(
                page,
                stack,
                root_send=session.send,
                frame_id=frame_id,
                hints=LOGIN_FRAME_HINTS,
            )
            return await complete_login(
                send=session.send,
                url=page.main_frame.url,
                judge=judge,
                classify=classify,
                targets=targets,
                hints=LOGIN_FRAME_HINTS,
                frame_id=frame_id,
                solve_drag=solve_drag,
                settle_ms=settle_ms,
                sleep=sleep,
                recheck=recheck,
                resubmit_fn=lambda: _resubmit_targets(targets),
                scan_fn=lambda: _scan_page_text(targets),
            )
    except (OSError, PlaywrightError, TimeoutError):
        return None


async def _detach(session: Any) -> None:
    try:
        async with asyncio.timeout(0.5):
            await session.detach()
    except (OSError, PlaywrightError):
        pass
