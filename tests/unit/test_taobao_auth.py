"""Session evidence, bounded CDP observations, and login handoff."""

import ast
import asyncio
from http.server import BaseHTTPRequestHandler, HTTPServer
import pathlib
import threading
from types import SimpleNamespace

from playwright.async_api import Error as PlaywrightError
import pytest

from app.browser import taobao_auth as auth, taobao_login_flow, taobao_slider

pytestmark = pytest.mark.unit


def cookie(name, value='example-value', domain='.taobao.com', **fields):
    return {'name': name, 'value': value, 'domain': domain, **fields}


@pytest.mark.parametrize(
    ('platform', 'role', 'login_host', 'home'),
    [
        (
            'taobao',
            'seller',
            'loginmyseller.taobao.com',
            'qn.taobao.com/home.htm',
        ),
        (
            'tmall',
            'seller',
            'loginmyseller.taobao.com',
            'myseller.taobao.com/home.htm',
        ),
        (
            'ali1688',
            'seller',
            'login.1688.com',
            'work.1688.com/home/page/index.htm',
        ),
        ('taobao', 'buyer', 'login.taobao.com', 'www.taobao.com/'),
        ('tmall', 'buyer', 'login.taobao.com', 'www.tmall.com/'),
        ('ali1688', 'buyer', 'login.1688.com', 'www.1688.com/'),
    ],
)
def test_platform_variants_have_separate_entry_points(
    platform, role, login_host, home
):
    spec = auth.platform_of(platform, role)
    assert spec.login_url.startswith(f'https://{login_host}/')
    assert spec.home_url == f'https://{home}'
    assert auth.looks_like_login_page(spec.login_url, spec)


def test_unrecognized_platform_and_role_do_not_silently_select_seller():
    assert auth.platform_of('example') is None
    assert auth.platform_of('taobao', 'example') is None


def test_site_redirect_to_login_vetoes_even_complete_cookie_evidence():
    spec = auth.platform_of('taobao')
    result = auth.judge_login(
        [cookie('cookie2'), cookie('unb')],
        'https://havanalogin.taobao.com/mini_login.htm',
        spec,
    )
    assert not result.logged_in
    assert result.evidence == 'login-page'


@pytest.mark.parametrize(
    ('cookies', 'expected'),
    [
        ([cookie('cookie2'), cookie('_tb_token_')], 'cookie-weak'),
        ([cookie('cookie2'), cookie('unb', 'undefined')], 'cookie-weak'),
        (
            [cookie('cookie2'), cookie('unb', domain='nottmall.com')],
            'cookie-weak',
        ),
        ([cookie('unb'), cookie('unb', domain='.tmall.com')], 'none'),
        (
            [cookie('unb'), cookie('cookie2', domain='.Login.TMALL.COM')],
            'cookie',
        ),
        ([cookie('sgcookie'), cookie('_tb_token_')], 'cookie'),
    ],
)
def test_cookie_evidence_requires_identity_and_distinct_cookie_names(
    cookies, expected
):
    result = auth.judge_login(
        cookies, 'https://qn.taobao.com/', auth.platform_of('taobao')
    )
    assert result.evidence == expected
    assert result.logged_in == (expected == 'cookie')


@pytest.mark.parametrize(
    ('name', 'value', 'logged_in'),
    [
        ('__cn_logon__', 'false', False),
        ('__cn_logon__', 'true', True),
        ('__cn_logon__', '1', True),
        ('__cn_logon__', '0', False),
        ('_nk_', 'example-member', True),
    ],
)
def test_1688_validates_identity_cookie_values(name, value, logged_in):
    spec = auth.platform_of('ali1688', 'buyer')
    cookies = [cookie('cookie2'), cookie(name, value, '.1688.com')]
    result = auth.judge_login(cookies, spec.home_url, spec)
    assert result.logged_in is logged_in
    assert (name in result.matched) is logged_in


@pytest.mark.parametrize(
    ('url', 'cookie_read_ok', 'evidence'),
    [
        ('https://qn.taobao.com/?next=https://login.taobao.com/', False, 'url'),
        ('https://qn.taobao.com/', True, 'cookie-weak'),
        ('https://taobao.com.example.org/', False, 'none'),
        ('https://nottmall.com/', False, 'none'),
        ('ftp://qn.taobao.com/', False, 'none'),
        ('https://login.taobao.com/', False, 'login-page'),
    ],
)
def test_url_fallback_is_weak_and_only_after_cookie_read_failure(
    url, cookie_read_ok, evidence
):
    result = auth.judge_login(
        [], url, auth.platform_of('taobao'), cookie_read_ok=cookie_read_ok
    )
    assert result.evidence == evidence
    assert result.logged_in == (evidence == 'url')


def test_cookie_read_failure_never_upgrades_partial_data_to_strong_evidence():
    result = auth.judge_login(
        [cookie('unb'), cookie('cookie2')],
        'about:blank',
        auth.platform_of('taobao'),
        cookie_read_ok=False,
    )
    assert result.evidence == 'none'
    assert not result.logged_in


def test_token_expiry_uses_latest_valid_persistent_session_cookie():
    cookies = [
        cookie('unb', expires=-1),
        cookie('sgcookie', expires=1_800_000_000),
        cookie('cookie2', expires=1_700_000_000),
        cookie('cookie2', expires=float('inf')),
        cookie('cookie2', expires=1e100),
        cookie('cna', expires=1_900_000_000),
        cookie('sgcookie', domain='example.org', expires=1_900_000_000),
    ]
    spec = auth.platform_of('taobao')
    assert auth.token_expiry_of(cookies, spec) == '2027-01-15T08:00:00.000Z'
    assert auth.token_expiry_of(cookies[:1], spec) is None


@pytest.mark.parametrize(
    ('prompt', 'code'),
    [
        ('账号或密码不正确', 'bad_credentials'),
        ('Your password is incorrect.', 'bad_credentials'),
        ('拖动滑块完成验证', 'needs_human_verification'),
        ('请完成短信验证', 'needs_human_verification'),
        ('Verify you are human', 'needs_human_verification'),
        ('Wrong password. Complete CAPTCHA.', 'needs_human_verification'),
        ('稍后再试', None),
        (None, None),
    ],
)
def test_classify_login_failure_returns_control_flow_not_page_text(
    prompt, code
):
    assert auth.classify_login_failure(prompt) == code


def page_value(url, ready_state):
    return {'result': {'value': {'href': url, 'readyState': ready_state}}}


async def test_settle_page_waits_for_redirect_after_document_complete():
    home_url = 'https://qn.taobao.com/home.htm'
    login_url = 'https://loginmyseller.taobao.com/'
    responses = iter([page_value(home_url, 'complete')])

    async def send(method, params):
        assert method == 'Runtime.evaluate'
        return next(responses, page_value(login_url, 'complete'))

    result = await auth.settle_page(
        send, timeout=1, poll_interval=0.005, quiet_period=0.02
    )
    assert result.url == login_url
    assert result.ready_state == 'complete'
    assert not result.timed_out


async def test_settle_page_accepts_interactive_after_a_grace_period():
    async def send(method, params):
        return page_value('https://qn.taobao.com/', 'interactive')

    result = await auth.settle_page(
        send, timeout=1, poll_interval=0.005, interactive_grace=0.01
    )
    assert result.ready_state == 'interactive'
    assert not result.timed_out


async def test_settle_page_deadline_bounds_a_stalled_cdp_call():
    async def send(method, params):
        await asyncio.Event().wait()

    result = await asyncio.wait_for(auth.settle_page(send, timeout=0.01), 1)
    assert result.timed_out
    assert not result.url


async def test_wait_for_identity_waits_for_late_second_identity_cookie():
    spec = auth.platform_of('taobao')
    partial = [cookie('sgcookie'), cookie('cookie2')]
    sequence = iter([partial])

    async def read():
        observed = next(sequence, [*partial, cookie('unb')])
        return auth.judge_login(observed, spec.home_url, spec)

    result = await auth.wait_for_identity_cookies(
        read, spec, timeout=1, poll_interval=0.005
    )
    assert result.ok
    assert not result.missing
    assert set(result.live.matched) == {'unb', 'sgcookie', 'cookie2'}


async def test_wait_for_identity_does_not_save_a_login_page():
    spec = auth.platform_of('taobao')
    logged_out = auth.judge_login(
        [cookie('sgcookie'), cookie('unb')], spec.login_url, spec
    )

    async def read():
        return logged_out

    result = await asyncio.wait_for(
        auth.wait_for_identity_cookies(read, spec), 1
    )
    assert not result.ok
    assert result.live.evidence == 'login-page'


async def test_wait_for_identity_rejects_weak_url_when_deadline_expires():
    spec = auth.platform_of('taobao')

    async def read():
        return auth.judge_login([], spec.home_url, spec, cookie_read_ok=False)

    result = await auth.wait_for_identity_cookies(read, spec, timeout=0.02)
    assert not result.ok
    assert set(result.missing) == {'unb', 'sgcookie'}


class LoginFixture:
    shell_url = 'https://loginmyseller.taobao.com/'
    login_url = 'https://havanalogin.taobao.com/mini_login.htm?example=1'
    home_url = 'https://qn.taobao.com/home.htm'
    # Logged-in identity+session cookies: the post-submit chain judges the
    # session from these, so a test opts into "not logged in" with `[]`.
    logged_in_cookies = (
        cookie('cookie2'),
        cookie('unb'),
        cookie('sgcookie'),
    )

    def __init__(self, *, shell=None, iframe=None, oopif=False, aliased=False):
        # Real playwright.async_api.Frame has NO ``id`` attribute (verified
        # against the installed client), so the fixture must not invent one.
        self.main_frame = SimpleNamespace(url=shell or self.shell_url)
        self.child = SimpleNamespace(
            url=iframe or self.login_url,
            parent_frame=self.main_frame,
        )
        self.frames = [self.main_frame, self.child]
        self.context = self
        self.oopif = oopif
        self.aliased = aliased
        self.probes = {}
        self.frame_worlds = []
        self.attempts = []
        self.detached = []
        self.submission = {'status': 'submitted'}
        self.after = {}
        self.redirect_on_cookies = False
        # Empty by default: a test opts into "logged in" with
        # ``page.cookies = list(page.logged_in_cookies)``.
        self.cookies = []
        self.scan_frames: list[str] = []
        # 'absent' (never renders), 'clears' (knob gone after release) or
        # 'stuck' (all three drag variants fail and the knob stays).
        self.slider = 'absent'
        self.probe_count = 0
        self.resubmits = 0
        self.scan = {}
        self.mouse_events = 0

    async def new_cdp_session(self, target):
        # Playwright resolves an OOPIF through page.frames and hands back a
        # session that owns it; a same-process child is not addressable this
        # way in the fixture either, mirroring the real constraint measured
        # with --site-per-process: the root session cannot address it.
        if target is self:
            return LoginFixtureSession(self, self.main_frame, 'root')
        if target is self.child:
            return LoginFixtureSession(self, self.child, 'havana')
        raise PlaywrightError('This frame does not have a separate CDP session')


class LoginFixtureSession:
    def __init__(self, fixture, frame, frame_id):
        self.fixture = fixture
        self.frame = frame
        self.frame_id = frame_id

    async def detach(self):
        self.fixture.detached.append(self.frame_id)

    def _probe(self):
        fx = self.fixture
        fx.probe_count += 1
        found = fx.slider == 'stuck' or (
            fx.slider == 'clears' and fx.probe_count < 3
        )
        if not found:
            return {'ok': False, 'found': False, 'reason': 'no-knob'}
        return {
            'ok': True,
            'found': True,
            'knob': {'x': 0, 'y': 0, 'w': 42, 'h': 34},
            'track': {'x': 0, 'y': 0, 'w': 390, 'h': 34},
            'knobSel': '#nc_1_n1z',
            'trackSel': '#nc_1_n1t',
        }

    async def send(self, method, params):
        fx = self.fixture
        if method == 'Page.getFrameTree':
            # The root session's frame tree only knows its own process: an
            # OOPIF runs in another renderer, so it is absent here and only
            # reachable through page.frames / its own CDP session. That
            # separation is exactly what the OOPIF tests assert.
            root = {'frame': {'id': self.frame_id, 'url': self.frame.url}}
            if self.frame_id == 'root' and not fx.oopif:
                child_url = fx.login_url if fx.aliased else fx.child.url
                root['childFrames'] = [
                    {'frame': {'id': 'havana', 'url': child_url}}
                ]
            return {'frameTree': root}
        if method == 'Page.createIsolatedWorld':
            assert params.get('grantUniversalAccess') is False
            # A same-process child shares the page session, but an OOPIF
            # (havana) lives in another renderer: the page session creating a
            # world for it addresses the wrong process, so that must fail.
            if (
                fx.oopif
                and self.frame_id == 'root'
                and (params['frameId'] == 'havana')
            ):
                raise PlaywrightError(
                    'cross-process: root session cannot address OOPIF havana'
                )
            assert params['frameId'] in {'havana', 'root'}
            fx.frame_worlds.append(params['frameId'])
            return {
                'executionContextId': 1 if params['frameId'] == 'root' else 2
            }
        if method == 'Network.enable':
            return {}
        if method == 'Network.getAllCookies':
            if fx.redirect_on_cookies:
                # The site redirects during the settle window, i.e. *after*
                # complete_login_on_page captured url=page.main_frame.url.
                # Only reading location.href live can see the new document.
                fx.main_frame.url = fx.home_url
            return {'cookies': fx.cookies}
        if method == 'Input.dispatchMouseEvent':
            fx.mouse_events += 1
            return {}
        if method == 'Runtime.evaluate':
            expression = params.get('expression') or ''
            if '#nc_1_n1z' in expression:
                return {'result': {'value': self._probe()}}
            if expression == 'location.href':
                # Checked before contextId: _current_url sends no contextId.
                return {'result': {'value': fx.main_frame.url}}
            frame_id = 'root' if params['contextId'] == 1 else 'havana'
            if 'vibe-store-resubmit' in expression:
                fx.resubmits += 1
                return {'result': {'value': {'status': 'submitted'}}}
            if 'vibe-store-scan' in expression:
                fx.scan_frames.append(self.frame_id)
                value = fx.scan.get(frame_id) or fx.after.get(frame_id, {})
                return {
                    'result': {
                        'value': {
                            'ok': True,
                            'hints': value.get('errors', []),
                            'body': value.get('body', ''),
                        }
                    }
                }
            raise AssertionError(f'unexpected expression: {expression[:60]}')
        assert method == 'Runtime.callFunctionOn'
        frame_id = 'root' if params['executionContextId'] == 1 else 'havana'
        (payload,) = params['arguments']
        payload = payload['value']
        if payload['operation'] == 'submit':
            fx.attempts.append((frame_id, payload))
            if isinstance(fx.submission, Exception):
                raise fx.submission
            return {'result': {'value': fx.submission}}
        assert payload['operation'] == 'inspect'
        key = (fx.after if fx.attempts else fx.probes).get(frame_id, {})
        value = {'form': frame_id == 'havana', 'body': '', 'errors': [], **key}
        return {'result': {'value': value}}


async def _noop_sleep(_ms: float) -> None:
    """The chain sleeps in milliseconds; tests must not wait for real."""
    return None


async def autofill(fixture, **kwargs):
    kwargs.setdefault('sleep', _noop_sleep)
    return await auth.autofill_login(
        fixture,
        auth.platform_of('taobao'),
        'sample-account',
        'sample-password "甲',
        timeout=0.1,
        observe_for=0.02,
        poll_interval=0.001,
        **kwargs,
    )


@pytest.mark.parametrize('oopif', [False, True])
async def test_autofill_targets_only_the_approved_frame_and_submits_once(oopif):
    page = LoginFixture(oopif=oopif)
    result = await autofill(page, accept_terms=True)
    assert result.status == 'submitted'
    assert result.submitted
    assert result.frame_id == 'havana'
    assert result.frame_origin == 'https://havanalogin.taobao.com'
    ((frame_id, params),) = page.attempts
    assert frame_id == 'havana'
    assert params['origin'] == 'https://havanalogin.taobao.com'
    assert params['path'] == '/mini_login.htm'
    assert params['acceptTerms'] is True
    assert params['password'] == 'sample-password "甲'
    assert 'root' in page.detached
    if oopif:
        assert 'havana' in page.detached


@pytest.mark.parametrize(
    ('shell', 'iframe'),
    [
        ('https://loginmyseller.taobao.com.example.org/', None),
        ('http://loginmyseller.taobao.com/', None),
        (
            None,
            'https://example.org/?frame=havanalogin.taobao.com/mini_login.htm',
        ),
        (None, 'https://havanalogin.taobao.com:444/mini_login.htm'),
        (None, 'https://havanalogin.taobao.com/settings'),
    ],
)
async def test_autofill_never_sends_credentials_to_unapproved_document(
    shell, iframe
):
    page = LoginFixture(shell=shell, iframe=iframe)
    result = await autofill(page)
    assert result.status in {'not_login_page', 'form_unavailable'}
    assert not page.attempts


async def test_preexisting_challenge_does_not_send_credentials():
    page = LoginFixture()
    page.probes['havana'] = {'selector': '#nc_1_n1z'}
    result = await autofill(page)
    assert result.status == 'needs_human_verification'
    assert result.pause_auto_retry
    assert result.frame_id == 'havana'
    assert result.selector == '#nc_1_n1z'
    assert not page.attempts


@pytest.mark.parametrize(
    ('diagnostic', 'expected'),
    [
        ({'errors': ['账号或密码错误']}, 'bad_credentials'),
        ({'body': '请输入短信验证码'}, 'needs_human_verification'),
        ({'selector': 'iframe[src*="punish" i]'}, 'needs_human_verification'),
        ({'body': '扫码登录 密码登录 短信验证码登录'}, 'submitted'),
    ],
)
async def test_autofill_classifies_visible_outcome_without_resubmission(
    diagnostic, expected
):
    page = LoginFixture(oopif=True)
    page.after['root'] = diagnostic
    result = await autofill(page)
    assert result.submitted
    assert result.status == expected
    assert result.pause_auto_retry == (expected != 'submitted')
    assert len(page.attempts) == 1


async def test_submit_transport_failure_is_reported_as_unconfirmed_not_retried():
    page = LoginFixture()
    page.submission = PlaywrightError('sample-password should not be returned')
    result = await autofill(page)
    assert result.status == 'unconfirmed'
    assert result.pause_auto_retry
    assert len(page.attempts) == 1
    assert 'sample-password' not in repr(result)


async def test_read_only_recheck_after_human_verification_does_not_refill():
    page = LoginFixture()
    page.probes['havana'] = {'selector': '#nc_1_n1z'}
    spec = auth.platform_of('taobao')
    assert (
        await auth.inspect_login_failure(page, spec)
    ).status == 'needs_human_verification'
    page.probes.clear()
    assert await auth.inspect_login_failure(page, spec) is None
    assert not page.attempts


async def test_settle_page_tolerates_null_cdp_result():
    responses = iter([{'result': None}])

    async def send(method, params):
        return next(responses, page_value('https://qn.taobao.com/', 'complete'))

    result = await auth.settle_page(
        send, timeout=1, poll_interval=0.005, quiet_period=0.01
    )
    assert result.url == 'https://qn.taobao.com/'
    assert not result.timed_out


@pytest.mark.parametrize(
    'selector',
    [
        '#nc_1_wrapper',
        '[id^="nc_"][id$="_n1z"]',
        'img[src*="captcha" i]',
        'iframe[src*="verify" i]',
    ],
)
async def test_autofill_detects_all_challenge_selector_variants(selector):
    page = LoginFixture()
    page.probes['havana'] = {'selector': selector}
    result = await autofill(page)
    assert result.status == 'needs_human_verification'
    assert result.selector == selector
    assert result.pause_auto_retry
    assert not page.attempts


async def test_autofill_supports_1688_and_buyer_login_pages():
    ali = LoginFixture(
        shell='https://login.1688.com/member/signin.htm',
        iframe='https://havanalogin.taobao.com/mini_login.htm?Done=1688',
    )
    res_1688 = await auth.autofill_login(
        ali,
        auth.platform_of('ali1688'),
        'sample-account',
        'sample-password',
        timeout=0.1,
        observe_for=0.02,
        poll_interval=0.001,
        sleep=_noop_sleep,
    )
    assert res_1688.status == 'submitted'
    assert res_1688.frame_id == 'havana'

    buyer = LoginFixture(
        shell='https://login.taobao.com/havanaone/login/login.htm',
        iframe='https://login.taobao.com/havanaone/login/login.htm',
    )
    buyer.frames = [buyer.main_frame]
    buyer.oopif = True
    buyer.probes['root'] = {'form': True}
    res_buyer = await auth.autofill_login(
        buyer,
        auth.platform_of('taobao', 'buyer'),
        'sample-account',
        'sample-password',
        timeout=0.1,
        observe_for=0.02,
        poll_interval=0.001,
        sleep=_noop_sleep,
    )
    assert res_buyer.status == 'submitted'


async def test_autofill_switches_qr_tab_before_submitting_once():
    page = LoginFixture()
    page.probes['havana'] = {'form': False, 'switchable': True}
    responses = iter([{'status': 'tab_switched'}, {'status': 'submitted'}])

    async def send(self, method, params):
        if method == 'Runtime.callFunctionOn':
            (payload,) = params['arguments']
            if payload['value']['operation'] == 'submit':
                page.attempts.append(('havana', payload['value']))
                reply = next(responses)
                if reply['status'] == 'tab_switched':
                    page.after['havana'] = {'form': True, 'switchable': False}
                return {'result': {'value': reply}}
        return await LoginFixtureSession.send(self, method, params)

    orig_new = page.new_cdp_session

    async def new_session(target):
        sess = await orig_new(target)
        sess.send = lambda m, p: send(sess, m, p)
        return sess

    page.new_cdp_session = new_session
    result = await autofill(page, accept_terms=True)
    assert result.status == 'submitted'
    assert len(page.attempts) == 2


async def test_autofill_pauses_when_terms_required_or_body_reports_bad_creds():
    terms_page = LoginFixture()
    terms_page.submission = {'status': 'terms_required'}
    terms_res = await autofill(terms_page, accept_terms=False)
    assert terms_res.status == 'terms_required'
    assert terms_res.pause_auto_retry

    body_page = LoginFixture(oopif=True)
    body_page.after['root'] = {'body': '用户名或密码不正确，请重试'}
    body_res = await autofill(body_page)
    assert body_res.status == 'bad_credentials'
    assert body_res.submitted
    assert body_res.pause_auto_retry


# -- post-submit chain (autologin.mjs:503-568) ---------------------------------


async def test_slider_appears_and_clears_then_resubmits_once():
    """Drag -> cleared -> one extra submit -> cookies open the session."""
    page = LoginFixture()
    page.slider = 'clears'
    page.cookies = list(page.logged_in_cookies)
    page.redirect_on_cookies = True
    result = await autofill(page, solve_slider=True)
    assert result.logged_in
    assert result.status == 'submitted'
    assert page.mouse_events > 0
    assert page.resubmits == 1
    assert result.hint == auth.login_flow.HINT_LOGGED_IN


async def test_slider_never_clears_is_not_reported_as_a_pass():
    """Three variants, knob stays: logged_in False, dragged, no fake success."""
    page = LoginFixture()
    page.slider = 'stuck'
    result = await autofill(page, solve_slider=True)
    assert not result.logged_in
    assert result.status == 'submitted'
    assert page.mouse_events > 0
    assert page.resubmits == 1
    assert result.hint == auth.login_flow.HINT_DRAGGED


async def test_slider_absent_dispatches_no_mouse_event_and_no_resubmit():
    page = LoginFixture()
    page.slider = 'absent'
    result = await autofill(page)
    assert not result.logged_in
    assert page.mouse_events == 0
    assert page.resubmits == 0
    assert len(page.attempts) == 1
    assert result.hint == auth.login_flow.HINT_UNCONFIRMED


async def test_captcha_human_verification_sends_zero_drag_events():
    """A non-slider captcha is detected after submit with no drag at all."""
    page = LoginFixture()
    page.slider = 'absent'
    page.after['havana'] = {'selector': 'iframe[src*="captcha" i]'}
    result = await autofill(page)
    assert result.submitted
    assert result.status == 'needs_human_verification'
    assert result.pause_auto_retry
    assert page.mouse_events == 0
    assert page.resubmits == 0
    assert result.hint == auth.login_flow.HINT_CAPTCHA


async def test_bad_credentials_are_classified_separately_from_challenges():
    page = LoginFixture()
    page.after['root'] = {'errors': ['账号或密码不正确']}
    result = await autofill(page)
    assert result.status == 'bad_credentials'
    assert result.pause_auto_retry
    assert result.hint == auth.login_flow.HINT_BAD_CREDENTIALS
    assert result.page_error_text


async def test_solve_slider_off_detects_and_hands_off_with_no_mouse_events():
    """The owner's switch: detection only, zero mouse events, no resubmit."""
    page = LoginFixture()
    page.slider = 'stuck'
    result = await autofill(page, solve_slider=False)
    assert result.status == 'needs_human_verification'
    assert result.pause_auto_retry
    assert page.mouse_events == 0
    assert page.resubmits == 0
    assert result.hint == auth.login_flow.HINT_SLIDER_OFF


async def test_solve_slider_off_without_a_slider_still_judges_cookies():
    page = LoginFixture()
    page.cookies = list(page.logged_in_cookies)
    page.redirect_on_cookies = True
    result = await autofill(page, solve_slider=False)
    assert result.logged_in
    assert page.mouse_events == 0
    assert result.hint == auth.login_flow.HINT_LOGGED_IN


async def test_cookie_read_failure_yields_weak_url_evidence_not_quorum():
    """An unreadable jar falls back to weak URL evidence, never the quorum."""
    page = LoginFixture(oopif=True)
    page.main_frame.url = 'https://qn.taobao.com/home.htm'
    page.cookies = list(page.logged_in_cookies)
    session = await page.new_cdp_session(page)
    orig = session.send

    async def send(method, params):
        if method == 'Network.getAllCookies':
            raise PlaywrightError('no Network domain')
        return await orig(method, params)

    session.send = send
    targets = [
        taobao_login_flow._FrameTarget(
            page.main_frame, 'root', page.main_frame.url, send, 'main'
        )
    ]
    outcome = await taobao_login_flow.complete_login(
        send=send,
        url=page.main_frame.url,
        judge=auth._judge(auth.platform_of('taobao')),
        classify=auth._failure_of,
        targets=targets,
        hints=taobao_login_flow.LOGIN_FRAME_HINTS,
        sleep=_noop_sleep,
    )
    assert outcome.logged_in is True
    assert outcome.evidence == 'url'
    assert outcome.matched == ()


def test_flow_module_never_imports_the_auth_module():
    """The flow takes judge/classify injected, so there is no import cycle."""
    tree = ast.parse(
        pathlib.Path(taobao_login_flow.__file__).read_text(encoding='utf-8')
    )
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    assert not {m for m in imported if 'taobao_auth' in m}


async def test_solve_slider_defaults_off_when_setting_disabled(monkeypatch):
    """Default follows CAPTCHA_AUTO_SOLVE (false): never drag, hand off."""
    monkeypatch.delenv('CAPTCHA_AUTO_SOLVE', raising=False)
    page = LoginFixture()
    page.slider = 'clears'
    result = await auth.autofill_login(
        page,
        auth.platform_of('taobao'),
        'sample-account',
        'sample-password',
        timeout=0.1,
        observe_for=0.02,
        poll_interval=0.001,
        sleep=_noop_sleep,
    )
    assert page.mouse_events == 0
    assert page.resubmits == 0
    assert result.status == 'needs_human_verification'
    assert result.hint == auth.login_flow.HINT_SLIDER_OFF

    monkeypatch.setenv('CAPTCHA_AUTO_SOLVE', 'false')
    page2 = LoginFixture()
    page2.slider = 'clears'
    session = await page2.new_cdp_session(page2)
    targets = [
        taobao_login_flow._FrameTarget(
            page2.main_frame, 'root', page2.main_frame.url, session.send, 'main'
        )
    ]
    outcome = await taobao_login_flow.complete_login(
        send=session.send,
        url=page2.main_frame.url,
        judge=auth._judge(auth.platform_of('taobao')),
        classify=auth._failure_of,
        targets=targets,
        hints=taobao_login_flow.LOGIN_FRAME_HINTS,
        sleep=_noop_sleep,
    )
    assert page2.mouse_events == 0
    assert outcome.failure == 'needs_human_verification'
    assert outcome.hint == taobao_login_flow.HINT_SLIDER_OFF


async def test_solve_slider_follows_captcha_auto_solve_setting(monkeypatch):
    """When CAPTCHA_AUTO_SOLVE=true, default call runs the slider solver."""
    monkeypatch.setenv('CAPTCHA_AUTO_SOLVE', 'true')
    page = LoginFixture()
    page.slider = 'clears'
    page.cookies = list(page.logged_in_cookies)
    page.redirect_on_cookies = True
    result = await auth.autofill_login(
        page,
        auth.platform_of('taobao'),
        'sample-account',
        'sample-password',
        timeout=0.1,
        observe_for=0.02,
        poll_interval=0.001,
        sleep=_noop_sleep,
    )
    assert page.mouse_events > 0
    assert result.logged_in


async def test_judge_uses_the_url_after_the_redirect_not_the_stale_snapshot():
    """The redirect lands during settle, after the URL snapshot is captured.

    The fixture only rewrites ``main_frame.url`` when cookies are read, so a
    passing result can only come from reading ``location.href`` live.
    """
    page = LoginFixture()
    page.redirect_on_cookies = True
    page.cookies = list(page.logged_in_cookies)
    stale = page.main_frame.url
    result = await autofill(page)
    assert page.main_frame.url != stale, 'redirect must happen after snapshot'
    assert result.logged_in
    assert result.status == 'submitted'


async def test_oopif_captcha_scan_uses_the_frames_own_cdp_session():
    """A challenge rendered inside an OOPIF is read from its own session.

    The scan must not be silently routed from the page session: an OOPIF is
    a different renderer, and the page session answering for its frameId is
    exactly the wrong-process addressing this blocks.
    """
    page = LoginFixture(oopif=True)
    page.slider = 'absent'
    page.after['havana'] = {'body': '请完成短信验证码'}
    result = await autofill(page)
    assert result.status == 'needs_human_verification'
    assert result.hint == auth.login_flow.HINT_CAPTCHA
    assert page.mouse_events == 0
    # The scan must be served by the frame's own CDP session, not answered
    # from the page session after the OOPIF session failed.
    assert 'havana' in page.scan_frames
    # A session was opened for the OOPIF and detached with the stack.
    assert 'havana' in page.detached


# -- OOPIF against a real Chromium (--site-per-process) -----------------------
#
# The fake CDP cannot prove the two constraints that broke this chain twice:
# playwright.async_api.Frame has no ``id`` attribute, and the root session's
# Page.getFrameTree does not list an out-of-process iframe. These tests use
# a real headless Chromium with two origins (localhost shell + 127.0.0.1
# child) so the iframe really is cross-process. Skipped without Chromium.

_pwapi = pytest.importorskip('playwright.async_api')

_OOPIF_SHELL = """<!doctype html><html><body>
<div id="shell">shell</div>
<iframe id="loginbox" src="http://127.0.0.1:{port}/child.html"
        style="position:absolute;left:0;top:0;width:390px;height:300px">
</iframe></body></html>"""

_OOPIF_CHILD_SLIDER = """<!doctype html><html><body>
<div id="nc_1_wrapper"><div id="nc_1_n1t" style="width:390px;height:34px">
<div id="nc_1_n1z" style="width:42px;height:34px">x</div></div></div>
<div class="login-error">账号或密码不正确</div>
</body></html>"""

_OOPIF_CHILD_ERROR = """<!doctype html><html><body>
<div class="login-error">账号或密码不正确</div>
</body></html>"""


class _OopifHandler(BaseHTTPRequestHandler):
    child_html = _OOPIF_CHILD_SLIDER

    def do_GET(self):  # noqa: N802
        port = self.server.server_address[1]
        body = (
            _OOPIF_SHELL.format(port=port)
            if self.path == '/'
            else self.child_html
        )
        raw = body.encode()
        self.send_response(200)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *_args):
        pass


@pytest.fixture
def oopif_server():
    server = HTTPServer(('127.0.0.1', 0), _OopifHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server, server.server_address[1]
    server.shutdown()


async def _oopif_open(server_info, child_html):
    _OopifHandler.child_html = child_html
    _server, port = server_info
    pw = await _pwapi.async_playwright().start()
    browser = await pw.chromium.launch(
        headless=True, args=['--site-per-process']
    )
    context = await browser.new_context()
    page = await context.new_page()
    await page.goto(f'http://localhost:{port}/')
    await page.wait_for_timeout(900)
    return pw, browser, context, page


def _oopif_child(page):
    return next(f for f in page.frames if f is not page.main_frame)


def _oopif_logged_out(cookies, url, *, cookie_read_ok):
    return auth.judge_login(
        [], url, auth.platform_of('ali1688'), cookie_read_ok=False
    )


async def test_real_playwright_frame_has_no_id_attribute(oopif_server):
    pw, browser, _ctx, page = await _oopif_open(
        oopif_server, _OOPIF_CHILD_ERROR
    )
    try:
        assert not hasattr(_pwapi.Frame, 'id')
        for frame in page.frames:
            assert not hasattr(frame, 'id')
    finally:
        await browser.close()
        await pw.stop()


async def test_root_frame_tree_omits_the_oopif(oopif_server):
    pw, browser, context, page = await _oopif_open(
        oopif_server, _OOPIF_CHILD_ERROR
    )
    try:
        root = await context.new_cdp_session(page.main_frame)
        tree = await root.send('Page.getFrameTree', {})
        urls = ' '.join(_oopif_tree_urls(tree))
        assert 'child.html' not in urls, urls
        await root.detach()
    finally:
        await browser.close()
        await pw.stop()


async def test_oopif_slider_needs_the_frames_own_session(oopif_server):
    """The reviewer's measurement: root session says no-knob, child finds it."""
    pw, browser, context, page = await _oopif_open(
        oopif_server, _OOPIF_CHILD_SLIDER
    )
    try:
        child = _oopif_child(page)
        root = await context.new_cdp_session(page.main_frame)
        child_session = await context.new_cdp_session(child)
        try:
            via_root = await taobao_slider.probe_captcha(
                root.send, ['child.html']
            )
            via_child = await taobao_slider.probe_captcha(
                child_session.send, []
            )
        finally:
            await root.detach()
            await child_session.detach()
        assert via_root['has_captcha'] is False
        assert via_child['has_captcha'] is True
        assert via_child['probe']['knobSel'] == '#nc_1_n1z'
    finally:
        await browser.close()
        await pw.stop()


async def test_login_chain_finds_the_oopif_slider(oopif_server):
    pw, browser, _ctx, page = await _oopif_open(
        oopif_server, _OOPIF_CHILD_SLIDER
    )
    try:
        outcome = await taobao_login_flow.complete_login_on_page(
            page,
            judge=_oopif_logged_out,
            classify=auth._failure_of,
            solve_drag=False,
            settle_ms=10.0,
        )
        assert outcome is not None
        assert outcome.slider.found is True
        assert outcome.failure == 'needs_human_verification'
        assert outcome.hint == taobao_login_flow.HINT_SLIDER_OFF
    finally:
        await browser.close()
        await pw.stop()


async def test_login_chain_reads_oopif_bad_credentials(oopif_server):
    pw, browser, _ctx, page = await _oopif_open(
        oopif_server, _OOPIF_CHILD_ERROR
    )
    try:
        outcome = await taobao_login_flow.complete_login_on_page(
            page,
            judge=_oopif_logged_out,
            classify=auth._failure_of,
            solve_drag=False,
            settle_ms=10.0,
        )
        assert outcome is not None
        assert outcome.failure == 'bad_credentials'
        assert '账号或密码不正确' in outcome.page_text
        assert outcome.hint == taobao_login_flow.HINT_BAD_CREDENTIALS
    finally:
        await browser.close()
        await pw.stop()


def _oopif_tree_urls(tree):
    out = []

    def walk(node):
        if not node or not node.get('frame'):
            return
        out.append(str(node['frame'].get('url')))
        for child in node.get('childFrames') or []:
            walk(child)

    walk(tree.get('frameTree'))
    return out
