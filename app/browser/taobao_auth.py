"""Login evidence for managed Taobao, Tmall, and 1688 browser profiles."""

import asyncio
from collections.abc import Awaitable, Callable, Iterable, Mapping
from contextlib import AsyncExitStack
from dataclasses import dataclass, replace
from datetime import UTC, datetime
import re
from typing import Literal
from urllib.parse import ParseResult, quote, unquote, urlparse

from playwright.async_api import (
    CDPSession,
    Error as PlaywrightError,
    Frame,
    Page,
)

from app.browser import taobao_login_flow as login_flow

Cookie = Mapping[str, object]
CdpSend = Callable[[str, dict], Awaitable[dict]]
Evidence = Literal['login-page', 'cookie-weak', 'cookie', 'url', 'none']
Failure = Literal['bad_credentials', 'needs_human_verification']

_TAOBAO_LOGIN_HOSTS = frozenset({
    'loginmyseller.taobao.com', 'login.taobao.com', 'login.tmall.com',
    'login.alibaba.com', 'login.m.taobao.com', 'havanalogin.taobao.com',
})
_BUYER_LOGIN = 'https://login.taobao.com/havanaone/login/login.htm'
_BUYER_ORDERS = 'https://buyertrade.taobao.com/trade/itemlist/list_bought_items.htm'


@dataclass(frozen=True)
class PlatformSpec:
    id: str
    account_type: str
    login_url: str
    home_url: str
    work_url: str
    cookie_domains: tuple[str, ...]
    session_cookies: tuple[str, ...]
    min_cookie_hits: int
    identity_cookies: tuple[str, ...]


_TAOBAO_DOMAINS = ('taobao.com', 'tmall.com')
_TAOBAO_COOKIES = ('cookie2', 'unb', '_tb_token_', 'sgcookie')
_TAOBAO_IDENTITY = ('unb', 'sgcookie')


def _seller(name: str, home: str) -> PlatformSpec:
    redir = quote(home, safe='')
    login = (
        'https://loginmyseller.taobao.com/'
        f'?from=taobaoindex&f=top&style=&sub=true&redirect_url={redir}'
    )
    return PlatformSpec(
        name,
        'seller',
        login,
        home,
        home,
        _TAOBAO_DOMAINS,
        _TAOBAO_COOKIES,
        2,
        _TAOBAO_IDENTITY,
    )


_SELLERS = {
    'taobao': _seller('taobao', 'https://qn.taobao.com/home.htm'),
    'tmall': _seller('tmall', 'https://myseller.taobao.com/home.htm'),
    'ali1688': PlatformSpec(
        'ali1688',
        'seller',
        'https://login.1688.com/member/signin.htm',
        'https://work.1688.com/home/page/index.htm',
        'https://work.1688.com/home/page/index.htm',
        ('1688.com', 'taobao.com'),
        ('cookie2', '_tb_token_', 't', '_nk_', '__cn_logon__', 'sn'),
        2,
        ('_nk_', '__cn_logon__'),
    ),
}
_BUYER_HOSTS = {
    'taobao': 'https://www.taobao.com/',
    'tmall': 'https://www.tmall.com/',
    'ali1688': 'https://www.1688.com/',
}
_BUYERS = {
    pid: replace(
        spec,
        account_type='buyer',
        login_url=_BUYER_LOGIN if pid != 'ali1688' else spec.login_url,
        home_url=_BUYER_HOSTS[pid],
        work_url=_BUYER_ORDERS if pid != 'ali1688' else _BUYER_HOSTS[pid],
    )
    for pid, spec in _SELLERS.items()
}


def platform_of(
    platform_id: str, account_type: str = 'seller'
) -> PlatformSpec | None:
    """Resolve only supported platform and role combinations."""
    if account_type == 'seller':
        return _SELLERS.get(platform_id)
    if account_type == 'buyer':
        return _BUYERS.get(platform_id)
    return None


def domain_matches(domain: object, domains: Iterable[str]) -> bool:
    if not isinstance(domain, str):
        return False
    host = domain.removeprefix('.').lower()
    return any(host == base or host.endswith('.' + base) for base in domains)


def _web_url(url: str) -> ParseResult | None:
    try:
        parts = urlparse(url)
        if parts.scheme in {'http', 'https'} and parts.hostname:
            return parts
    except ValueError:
        pass
    return None


def looks_like_login_page(url: str, spec: PlatformSpec) -> bool:
    parts = _web_url(url)
    if parts is None:
        return False
    host = parts.hostname.rstrip('.')
    if host in _TAOBAO_LOGIN_HOSTS:
        return True
    return spec.id == 'ali1688' and (
        host == 'login.1688.com'
        or (
            domain_matches(host, ('1688.com',))
            and 'marketsigninjump' in unquote(parts.path).lower()
        )
    )


def _session_cookie_name(cookie: Cookie, spec: PlatformSpec) -> str | None:
    name, value = cookie.get('name'), cookie.get('value')
    if (name not in spec.session_cookies or not isinstance(value, str)
            or not domain_matches(cookie.get('domain'), spec.cookie_domains)):
        return None
    norm = value.strip().lower()
    if name == '__cn_logon__':
        return name if norm in {'true', '1'} else None
    if len(norm) >= 4 and norm not in {'null', 'undefined', 'false', 'none'}:
        return name
    return None


@dataclass(frozen=True)
class LoginState:
    logged_in: bool
    evidence: Evidence
    matched: tuple[str, ...]
    reason: str


def judge_login(
    cookies: Iterable[Cookie],
    url: str,
    spec: PlatformSpec,
    *,
    cookie_read_ok: bool = True,
) -> LoginState:
    """Prefer the site's redirect over hard identity plus cookie quorum.

    A URL-only result is weak, and never authorizes saving credentials or
    cookies. A successfully read empty jar is not a read failure.
    """
    matched = ()
    if cookie_read_ok:
        names = {_session_cookie_name(c, spec) for c in cookies}
        matched = tuple(n for n in spec.session_cookies if n in names)
    if looks_like_login_page(url, spec):
        return LoginState(False, 'login-page', matched, 'Site requires login')
    if cookie_read_ok:
        if not any(n in matched for n in spec.identity_cookies):
            return LoginState(False, 'cookie-weak', matched, 'No identity')
        if len(matched) >= spec.min_cookie_hits:
            return LoginState(True, 'cookie', matched, 'Identity present')
        return LoginState(False, 'none', matched, 'Too few session cookies')
    parts = _web_url(url)
    if parts is not None and domain_matches(parts.hostname, spec.cookie_domains):
        return LoginState(True, 'url', (), 'Cookies unreadable; on site URL')
    return LoginState(False, 'none', (), 'No login evidence')


def token_expiry_of(
    cookies: Iterable[Cookie], spec: PlatformSpec
) -> str | None:
    """Latest declared expiry in UTC, not a guarantee of server validity."""
    latest = None
    for cookie in cookies:
        if _session_cookie_name(cookie, spec) is None:
            continue
        expires = cookie.get('expires')
        if type(expires) not in (int, float) or not expires > 0:
            continue
        try:
            stamp = datetime.fromtimestamp(expires, UTC)
        except (OverflowError, OSError, ValueError):
            continue
        if latest is None or stamp > latest:
            latest = stamp
    if latest is None:
        return None
    return latest.isoformat(timespec='milliseconds').replace('+00:00', 'Z')


_HUMAN_VERIFICATION = re.compile(
    r'验证码|滑块|短信验证|安全验证|人机验证|拖动.{0,12}验证|captcha|'
    r'verify (?:that )?you are human|(?:sms|security) verification|'
    r'(?:enter|input|provide) (?:the |your )?verification code',
    re.IGNORECASE,
)
_BAD_CREDENTIALS = re.compile(
    r'(?:账号|帐号|用户名|登录名|账户名|手机号)(?:或密码)?(?:不正确|错误|有误)|'
    r'密码(?:输入)?(?:错误|不正确|有误)|'
    r'(?:incorrect|wrong|invalid) (?:username|password|account|credentials)|'
    r'(?:password|username) (?:is )?(?:incorrect|wrong|invalid)',
    re.IGNORECASE,
)


def classify_login_failure(text: str | None) -> Failure | None:
    """A challenge requires a human; incorrect credentials pause retries."""
    if text and _HUMAN_VERIFICATION.search(text):
        return 'needs_human_verification'
    if text and _BAD_CREDENTIALS.search(text):
        return 'bad_credentials'
    return None


@dataclass(frozen=True)
class SettledPage:
    url: str
    ready_state: str
    waited: float
    timed_out: bool


async def settle_page(
    send: CdpSend,
    *,
    timeout: float = 12,
    poll_interval: float = 0.2,
    quiet_period: float = 1.5,
    interactive_grace: float = 4,
) -> SettledPage:
    """Observe the caller's specific page, never another restored tab."""
    now = asyncio.get_running_loop().time
    started = changed_at = now()
    url = state = ''
    probe = {
        'expression': '({href:location.href,readyState:document.readyState})',
        'returnByValue': True,
    }
    try:
        async with asyncio.timeout_at(started + timeout):
            while True:
                try:
                    raw = await send('Runtime.evaluate', probe)
                    res = raw.get('result') if isinstance(raw, dict) else None
                    val = res.get('value') if isinstance(res, dict) else None
                    href = val.get('href', '') if isinstance(val, dict) else ''
                except (OSError, PlaywrightError):
                    href = ''
                if isinstance(href, str) and _web_url(href):
                    if href != url or not state:
                        changed_at = now()
                    url, state = href, val.get('readyState', '')
                    quiet = now() - changed_at
                    if (state == 'complete' and quiet >= quiet_period) or (
                        state == 'interactive' and quiet >= interactive_grace):
                        return SettledPage(url, state, now() - started, False)
                else:
                    changed_at = now()
                await asyncio.sleep(poll_interval)
    except TimeoutError:
        return SettledPage(url, state, now() - started, True)


@dataclass(frozen=True)
class IdentityWait:
    ok: bool
    live: LoginState | None
    missing: tuple[str, ...]
    waited: float


async def wait_for_identity_cookies(
    read: Callable[[], Awaitable[LoginState]],
    spec: PlatformSpec,
    *,
    timeout: float = 20,
    poll_interval: float = 1,
) -> IdentityWait:
    """Wait for all identity cookies before backup; never navigate or retry."""
    now = asyncio.get_running_loop().time
    started = now()
    live = None
    missing = spec.identity_cookies
    try:
        async with asyncio.timeout_at(started + timeout):
            while True:
                live = await read()
                missing = tuple(
                    n for n in spec.identity_cookies if n not in live.matched
                )
                if live.evidence == 'login-page':
                    break
                if live.logged_in and live.evidence == 'cookie' and not missing:
                    return IdentityWait(True, live, (), now() - started)
                await asyncio.sleep(poll_interval)
    except TimeoutError:
        pass
    return IdentityWait(False, live, missing, now() - started)


_CHALLENGE_SELECTORS = (
    '#nc_1_n1z', '[id^="nc_"][id$="_n1z"]', '#nc_1_wrapper', '.nc-container',
    'iframe[src*="punish" i]', 'iframe[src*="captcha" i]',
    'iframe[src*="verify" i]', 'img[src*="captcha" i]',
    'input[autocomplete="one-time-code"]', '[id*="captcha" i]',
    '[class*="captcha" i]',
)
_CHALLENGE_URL = re.compile(r'(?:punish|captcha|__x5sec|\/verify(?:/|$))', re.I)
_LOGIN_MODE_TEXT = re.compile(
    r'(?:短信(?:验证码)?|手机验证码|验证码|扫码|密码|账号)(?:方式)?登录|'
    r'(?:sms|verification code|qr code|password) (?:sign[- ]in|log[- ]?in)',
    re.I,
)
_LOGIN_DOM = r"""opts => {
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

LoginAttemptStatus = Literal[
    'submitted', 'bad_credentials', 'needs_human_verification',
    'not_login_page', 'form_unavailable', 'terms_required', 'unconfirmed',
]


@dataclass(frozen=True)
class LoginAttempt:
    status: LoginAttemptStatus
    submitted: bool = False
    frame_id: str = ''
    frame_origin: str = ''
    selector: str = ''
    submit_method: str = ''
    logged_in: bool = False
    hint: str = ''
    page_error_text: str = ''

    @property
    def pause_auto_retry(self) -> bool:
        return self.status != 'submitted'

    @property
    def message(self) -> str:
        if self.hint:
            return self.hint
        if self.status == 'needs_human_verification':
            return (
                'Complete verification in the open browser; '
                'it is intentionally not automated.'
            )
        if self.status == 'bad_credentials':
            return 'Credentials rejected; check them before trying again.'
        return ''


def _trusted_origin(url: str) -> str:
    parts = _web_url(url)
    if not parts or parts.scheme != 'https' or parts.username or parts.password:
        return ''
    try:
        port = parts.port
    except ValueError:
        return ''
    return 'https://' + parts.hostname if port in (None, 443) else ''


def _is_login_document(url: str, spec: PlatformSpec) -> bool:
    if not _trusted_origin(url) or not looks_like_login_page(url, spec):
        return False
    parts = urlparse(url)
    if parts.hostname == 'havanalogin.taobao.com':
        return parts.path == '/mini_login.htm'
    if parts.hostname == 'login.1688.com':
        return parts.path in {'/', '/member/signin.htm', '/member/jump.htm'}
    return True


def _challenge_url(url: str, spec: PlatformSpec) -> bool:
    parts = _web_url(url)
    return bool(
        parts
        and _trusted_origin(url)
        and domain_matches(
            parts.hostname, (*spec.cookie_domains, 'alibaba.com')
        )
        and _CHALLENGE_URL.search(unquote(parts.path))
    )


@dataclass(frozen=True)
class _LoginFrame:
    session: CDPSession
    id: str
    url: str
    depth: int


async def _detach(session: CDPSession) -> None:
    try:
        async with asyncio.timeout(0.5):
            await session.detach()
    except (OSError, PlaywrightError):
        pass


async def _session_frames(
    page: Page, target: Page | Frame, depth: int, stack: AsyncExitStack
) -> list[_LoginFrame]:
    try:
        async with asyncio.timeout(1):
            session = await page.context.new_cdp_session(target)
            stack.push_async_callback(_detach, session)
            tree = (await session.send('Page.getFrameTree', {})).get(
                'frameTree'
            )
    except (OSError, PlaywrightError):
        return []
    todo = [(tree, depth)]
    frames = []
    while todo:
        node, level = todo.pop()
        if not node or not (frame := node.get('frame')):
            continue
        frame_id, url = frame.get('id'), frame.get('url')
        if isinstance(frame_id, str) and frame_id and isinstance(url, str):
            frames.append(_LoginFrame(session, frame_id, url, level))
        todo.extend((child, level + 1) for child in node.get('childFrames', []))
    return frames


async def _login_frames(
    page: Page, spec: PlatformSpec, stack: AsyncExitStack
) -> list[_LoginFrame]:
    root = page.main_frame
    frames = await _session_frames(page, page, 0, stack)
    seen = {f.url for f in frames}
    for frame in page.frames:
        if frame is root or frame.url in seen:
            continue
        if not (
            _is_login_document(frame.url, spec)
            or _challenge_url(frame.url, spec)
        ):
            continue
        depth = 1
        ancestor = frame.parent_frame
        while ancestor is not None and ancestor is not root:
            depth += 1
            ancestor = ancestor.parent_frame
        hinted = await _session_frames(page, frame, depth, stack)
        frames.extend(hinted)
        seen.update(f.url for f in hinted)
    return sorted(frames, key=lambda f: -f.depth)


async def _frame_call(frame: _LoginFrame, op: str, **arguments) -> dict:
    world_args = {
        'frameId': frame.id,
        'worldName': 'vibe-store-login',
        'grantUniveralAccess': False,
    }
    world = await frame.session.send('Page.createIsolatedWorld', world_args)
    ctx = world.get('executionContextId')
    if type(ctx) is not int:
        raise PlaywrightError('No login document execution context')
    arg = {
        'operation': op,
        'selectors': list(_CHALLENGE_SELECTORS),
        **arguments,
    }
    eval_args = {
        'functionDeclaration': _LOGIN_DOM,
        'executionContextId': ctx,
        'arguments': [{'value': arg}],
        'returnByValue': True,
    }
    reply = await frame.session.send('Runtime.callFunctionOn', eval_args)
    result = reply.get('result', {}).get('value')
    if 'exceptionDetails' in reply or not isinstance(result, dict):
        raise PlaywrightError('Login document could not be inspected')
    return result


def _attempt(
    status: LoginAttemptStatus, frame: _LoginFrame, **options
) -> LoginAttempt:
    selector = options.pop('selector', '')
    return LoginAttempt(
        status,
        frame_id=frame.id,
        frame_origin=_trusted_origin(frame.url),
        selector=selector if selector in _CHALLENGE_SELECTORS else '',
        **options,
    )


def _visible_failure(observation: dict) -> Failure | None:
    hints = [*observation.get('errors', []), observation.get('body', '')]
    codes = {
        classify_login_failure(_LOGIN_MODE_TEXT.sub('', hint))
        for hint in hints
        if isinstance(hint, str)
    }
    if 'needs_human_verification' in codes:
        return 'needs_human_verification'
    return 'bad_credentials' if 'bad_credentials' in codes else None


async def _inspect_frames(
    frames: list[_LoginFrame], spec: PlatformSpec
) -> tuple[LoginAttempt | None, _LoginFrame | None]:
    form = switchable = failure = None
    for frame in frames:
        if _challenge_url(frame.url, spec):
            return _attempt('needs_human_verification', frame), None
        if not _is_login_document(frame.url, spec):
            continue
        try:
            async with asyncio.timeout(1):
                obs = await _frame_call(frame, 'inspect')
        except (OSError, PlaywrightError):
            continue
        selector, code = obs.get('selector'), _visible_failure(obs)
        if selector in _CHALLENGE_SELECTORS or code == 'needs_human_verification':
            return _attempt(
                'needs_human_verification', frame, selector=selector
            ), None
        if obs.get('form') is True and form is None:
            form = frame
        elif obs.get('switchable') is True and switchable is None:
            switchable = frame
        if code == 'bad_credentials' and failure is None:
            failure = _attempt(code, frame)
    return failure, form or switchable


async def inspect_login_failure(
    page: Page, spec: PlatformSpec, *, timeout: float = 5
) -> LoginAttempt | None:
    """Read-only recheck after a person completes verification in the browser."""
    try:
        async with asyncio.timeout(timeout), AsyncExitStack() as stack:
            failure, _ = await _inspect_frames(
                await _login_frames(page, spec, stack), spec
            )
            return failure
    except TimeoutError:
        return None


_STOP_STATUSES = frozenset({
    'needs_human_verification', 'terms_required', 'not_login_page',
    'form_unavailable',
})


async def _submit_login(
    page: Page,
    spec: PlatformSpec,
    username: str,
    password: str,
    accept_terms: bool,
    poll_interval: float,
    timeout: float,
) -> LoginAttempt:
    now = asyncio.get_running_loop().time
    deadline = now() + timeout
    origins = {'https://' + h for h in _TAOBAO_LOGIN_HOSTS}
    if spec.id == 'ali1688':
        origins.add('https://login.1688.com')
    while _is_login_document(page.main_frame.url, spec):
        async with AsyncExitStack() as stack:
            try:
                async with asyncio.timeout_at(deadline):
                    frames = await _login_frames(page, spec, stack)
                    failure, form = await _inspect_frames(frames, spec)
            except TimeoutError:
                return LoginAttempt('form_unavailable')
            if failure:
                return failure
            root = next((f for f in frames if f.depth == 0), None)
            if form and root and _is_login_document(root.url, spec):
                if not _is_login_document(page.main_frame.url, spec):
                    return LoginAttempt('not_login_page')
                args = {
                    'origin': _trusted_origin(form.url),
                    'path': urlparse(form.url).path or '/',
                    'origins': sorted(origins),
                    'username': username,
                    'password': password,
                    'acceptTerms': accept_terms,
                }
                try:
                    async with asyncio.timeout_at(deadline):
                        observed = await _frame_call(form, 'submit', **args)
                except (OSError, PlaywrightError):
                    return _attempt('unconfirmed', form)
                status = observed.get('status')
                if status == 'submitted':
                    method = observed.get('submit_method', '')
                    return _attempt(
                        'submitted', form, submitted=True, submit_method=method
                    )
                if status in _STOP_STATUSES:
                    sel = observed.get('selector')
                    return _attempt(status, form, selector=sel)
                if status != 'tab_switched':
                    return _attempt('unconfirmed', form)
        remaining = deadline - now()
        if remaining <= 0:
            return LoginAttempt('form_unavailable')
        await asyncio.sleep(min(poll_interval, remaining))
    recheck = await inspect_login_failure(page, spec)
    return recheck or LoginAttempt('not_login_page')


def _failure_of(text: str | None) -> Failure | None:
    """Classify page text after dropping login-mode labels.

    "扫码登录 / 密码登录 / 短信验证码登录" are tab names, not a challenge, so
    they are stripped first — the filter in-page inspection has always used.
    """
    return classify_login_failure(_LOGIN_MODE_TEXT.sub('', text or ''))


def _judge(spec: PlatformSpec) -> Callable[..., LoginState]:
    return lambda cookies, url, *, cookie_read_ok: judge_login(
        cookies, url, spec, cookie_read_ok=cookie_read_ok
    )


async def autofill_login(
    page: Page,
    spec: PlatformSpec,
    username: str,
    password: str,
    *,
    accept_terms: bool = False,
    timeout: float = 10,
    observe_for: float = 6,
    poll_interval: float = 0.2,
    solve_slider: bool = True,
    settle_ms: float | None = None,
    sleep: login_flow.Sleep | None = None,
) -> LoginAttempt:
    """Fill the normal HTTPS login form and try one legitimate submit action.

    After submit this runs the reference chain: wait up to 8 times for the
    ``#nc_1_n1z`` slider, drag it to the end, click login again when a drag
    was attempted, then judge the session from cookies and tell bad
    credentials apart from a challenge a human must finish. ``solve_slider``
    is the owner's switch: ``False`` only detects the slider and hands it
    over, dispatching no mouse event. Puzzle, click-select and SMS are never
    answered -- they are reported as ``needs_human_verification`` and the
    window stays open. A submitted result does not imply login success.
    """
    if not username.strip() or not password:
        return LoginAttempt('form_unavailable')
    result = await _submit_login(
        page, spec, username, password, accept_terms, poll_interval, timeout
    )
    if not result.submitted:
        return result
    outcome = await login_flow.complete_login_on_page(
        page,
        judge=_judge(spec),
        classify=_failure_of,
        recheck=lambda: inspect_login_failure(page, spec),
        frame_id=result.frame_id,
        solve_drag=solve_slider,
        settle_ms=observe_for * 1000.0 if settle_ms is None else settle_ms,
        sleep=sleep,
    )
    return login_flow.merge_attempt(result, outcome)
