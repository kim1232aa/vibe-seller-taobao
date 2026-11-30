"""Contracts for the punish challenge recovery built on the slider solver."""

import pytest

from app.main_3_4 import x5sec

pytestmark = pytest.mark.unit

CHALLENGE = (
    'https://stream-upload.taobao.com//api/upload.api%22/_____tmd_____/punish'
    '?x5secdata=xg78d4725&x5step=2&action=captcha&pureCaptcha='
)


class _Session:
    async def send(self, method, params):
        return {}


class _Context:
    def __init__(self, values):
        self.values = list(values)
        self.session = _Session()
        self.cdp_sessions = 0

    async def cookies(self, url=None):
        value = self.values.pop(0) if len(self.values) > 1 else self.values[0]
        return [] if value is None else [{'name': 'x5sec', 'value': value}]

    async def new_cdp_session(self, page):
        self.cdp_sessions += 1
        return self.session


class _Page:
    def __init__(self, values, *, content=''):
        self.context = _Context(values)
        self.url = 'about:blank'
        self.frames = []
        self.visited = []
        self._content = content

    async def goto(self, url):
        self.visited.append(url)

    async def content(self):
        return self._content


def test_find_punish_url_reads_absolute_iframe_src():
    markup = f'<iframe src="{CHALLENGE.replace("&", "&amp;")}"></iframe>'

    assert x5sec.find_punish_url(markup) == CHALLENGE


def test_find_punish_url_ignores_ordinary_text():
    assert x5sec.find_punish_url('商品装修 <div>ok</div>') is None
    assert x5sec.find_punish_url('') is None


def test_find_punish_url_resolves_relative_path_with_origin():
    found = x5sec.find_punish_url(
        '/_____tmd_____/punish?x5secdata=abc&x5step=2',
        origin='https://stream-upload.taobao.com',
    )

    assert found == (
        'https://stream-upload.taobao.com/_____tmd_____/punish'
        '?x5secdata=abc&x5step=2'
    )


def test_find_punish_url_uses_origin_root_for_endpoint_url():
    found = x5sec.find_punish_url(
        '/_____tmd_____/punish?x5secdata=abc&x5step=2',
        origin=(
            'https://stream-upload.taobao.com/api/upload.api'
            '?_input_charset=utf-8&appkey=tu'
        ),
    )

    assert found == (
        'https://stream-upload.taobao.com/_____tmd_____/punish'
        '?x5secdata=abc&x5step=2'
    )


@pytest.mark.asyncio
async def test_clear_punish_requires_a_new_x5sec_cookie(monkeypatch):
    monkeypatch.setenv('CAPTCHA_AUTO_SOLVE', 'true')
    page = _Page(['old-cookie', 'new-cookie'])
    calls = []

    async def solve(send):
        calls.append('solve')
        return {'cleared': True}

    result = await x5sec.clear_punish(page, CHALLENGE, solve=solve)

    assert result['cleared'] is True
    assert result['x5sec_changed'] is True
    assert page.visited == [CHALLENGE]
    assert calls == ['solve']


@pytest.mark.asyncio
async def test_clear_punish_reports_failure_when_cookie_is_unchanged(
    monkeypatch,
):
    monkeypatch.setenv('CAPTCHA_AUTO_SOLVE', 'true')
    page = _Page(['same-cookie'])

    async def solve(send):
        return {'cleared': True}

    result = await x5sec.clear_punish(page, CHALLENGE, solve=solve)

    assert result['cleared'] is False
    assert result['reason'] == 'no new x5sec cookie'


@pytest.mark.asyncio
async def test_recover_punish_reads_the_challenge_out_of_page_html(monkeypatch):
    monkeypatch.setenv('CAPTCHA_AUTO_SOLVE', 'true')
    page = _Page(['old', 'new'], content=f'<iframe src="{CHALLENGE}"></iframe>')

    async def solve(send):
        return {'cleared': True}

    result = await x5sec.recover_punish(page, solve=solve)

    assert result['cleared'] is True
    assert page.visited == [CHALLENGE]


@pytest.mark.asyncio
async def test_recover_punish_reports_when_no_challenge_is_present():
    page = _Page(['old'], content='<div>no challenge</div>')

    result = await x5sec.recover_punish(page, solve=lambda send: None)

    assert result['cleared'] is False
    assert result['reason'] == 'no punish challenge on page'


def test_auto_solve_enabled_defaults_false_and_reads_env(monkeypatch):
    monkeypatch.delenv('CAPTCHA_AUTO_SOLVE', raising=False)
    assert x5sec.auto_solve_enabled() is False
    monkeypatch.setenv('CAPTCHA_AUTO_SOLVE', 'false')
    assert x5sec.auto_solve_enabled() is False
    monkeypatch.setenv('CAPTCHA_AUTO_SOLVE', 'true')
    assert x5sec.auto_solve_enabled() is True


def test_auto_solve_enabled_delegates_to_shared_helper(monkeypatch):
    from app.utils import captcha as captcha_utils  # noqa: PLC0415

    calls = []

    def fake_helper():
        calls.append('called')
        return True

    monkeypatch.setattr(
        captcha_utils, 'is_captcha_auto_solve_enabled', fake_helper
    )
    assert x5sec.auto_solve_enabled() is True
    assert calls == ['called']


@pytest.mark.asyncio
@pytest.mark.parametrize('setting', [None, 'false'])
async def test_clear_and_recover_punish_refuse_drag_when_disabled(
    monkeypatch, setting
):
    if setting is None:
        monkeypatch.delenv('CAPTCHA_AUTO_SOLVE', raising=False)
    else:
        monkeypatch.setenv('CAPTCHA_AUTO_SOLVE', setting)

    drag_calls = []

    async def forbid_solve(send):
        drag_calls.append(send)
        return {'cleared': True}

    page1 = _Page(['old-cookie', 'new-cookie'])
    clear_res = await x5sec.clear_punish(page1, CHALLENGE, solve=forbid_solve)
    assert clear_res['cleared'] is False
    assert clear_res['x5sec_changed'] is False
    assert clear_res['human_required'] is True
    assert clear_res['opened'] is True
    assert clear_res['url'] == CHALLENGE
    assert page1.visited == [CHALLENGE]
    assert page1.context.cdp_sessions == 0
    assert drag_calls == []

    page2 = _Page(
        ['old-cookie', 'new-cookie'],
        content=f'<iframe src="{CHALLENGE}"></iframe>',
    )
    rec_res = await x5sec.recover_punish(page2, solve=forbid_solve)
    assert rec_res['cleared'] is False
    assert rec_res['x5sec_changed'] is False
    assert rec_res['human_required'] is True
    assert rec_res['opened'] is True
    assert rec_res['url'] == CHALLENGE
    assert page2.visited == [CHALLENGE]
    assert page2.context.cdp_sessions == 0
    assert drag_calls == []


@pytest.mark.asyncio
async def test_manual_open_challenge_and_status_work_when_auto_solve_off(
    monkeypatch,
):
    monkeypatch.setenv('CAPTCHA_AUTO_SOLVE', 'false')
    page = _Page(
        ['old-cookie', 'new-cookie'],
        content=f'<iframe src="{CHALLENGE}"></iframe>',
    )

    opened = await x5sec.open_challenge(page)
    assert opened == {
        'opened': True,
        'url': CHALLENGE,
        'x5sec_before': 'old-cookie',
        'reason': None,
    }
    assert page.visited == [CHALLENGE]
    assert page.context.cdp_sessions == 0

    status = await x5sec.challenge_status(
        page, url=opened['url'], before=opened['x5sec_before']
    )
    assert status['challenged'] is True
    assert status['cleared'] is True
    assert status['x5sec_changed'] is True
