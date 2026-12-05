"""Contracts for the punish challenge recovery built on the slider solver."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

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


async def test_front_restores_only_a_minimized_chromium_window():
    events = []

    async def send(method, params):
        events.append((method, params))
        return {'windowId': 14, 'bounds': {'windowState': 'minimized'}}

    session = SimpleNamespace(send=send, detach=AsyncMock())
    page = SimpleNamespace(
        context=SimpleNamespace(new_cdp_session=AsyncMock(return_value=session)),
        bring_to_front=AsyncMock(),
    )
    await x5sec.bring_page_to_front(page)

    page.bring_to_front.assert_awaited_once()
    page.context.new_cdp_session.assert_awaited_once_with(page)
    session.detach.assert_awaited_once()
    assert events == [
        ('Browser.getWindowForTarget', {}),
        ('Browser.setWindowBounds', {
            'windowId': 14,
            'bounds': {'windowState': 'normal'},
        }),
    ]


@pytest.mark.parametrize('mode', ['manual', 'auto'])
async def test_challenge_opens_pending_url_when_page_has_none(monkeypatch, mode):
    monkeypatch.setenv('CAPTCHA_AUTO_SOLVE', 'false')
    page = _Page(['before'])
    page.bring_to_front = AsyncMock()
    open_or_recover = (
        x5sec.open_challenge if mode == 'manual' else x5sec.recover_punish
    )

    result = await open_or_recover(page, fallback_url=CHALLENGE)

    assert result['opened'] is True
    assert result['url'] == CHALLENGE
    assert result['x5sec_before'] == 'before'
    assert page.visited == [CHALLENGE]
    page.bring_to_front.assert_awaited_once()


async def test_failed_slider_leaves_challenge_in_front(monkeypatch):
    monkeypatch.setenv('CAPTCHA_AUTO_SOLVE', 'true')
    page = _Page(['unchanged'])
    page.bring_to_front = AsyncMock()
    solve = AsyncMock(return_value={'found': True, 'cleared': False})

    result = await x5sec.clear_punish(page, CHALLENGE, solve=solve)

    assert not result['cleared']
    assert page.visited == [CHALLENGE]
    page.bring_to_front.assert_awaited_once()


def test_pending_challenge_is_store_scoped_and_expires(monkeypatch):
    now = 42.0
    monkeypatch.setattr(
        x5sec, 'time', SimpleNamespace(monotonic=lambda: now), raising=False
    )
    a, b = 'x5sec-ttl-a', 'x5sec-ttl-b'
    try:
        x5sec.record_pending_challenge(a, CHALLENGE)
        assert x5sec.get_pending_challenge(a) == CHALLENGE
        assert x5sec.get_pending_challenge(b) is None
        now += 599
        x5sec.record_pending_challenge(b, CHALLENGE)
        assert x5sec.get_pending_challenge(a) == CHALLENGE
        now += 1
        assert x5sec.get_pending_challenge(a) is None
        assert x5sec.get_pending_challenge(b) == CHALLENGE
        x5sec.clear_pending_challenge(b)
        assert x5sec.get_pending_challenge(b) is None
    finally:
        if hasattr(x5sec, 'clear_pending_challenge'):
            x5sec.clear_pending_challenge(a)
            x5sec.clear_pending_challenge(b)


async def test_captcha_routes_reuse_pending_challenge_and_clear_cooldown(
    monkeypatch,
):
    from app.routers import browser  # noqa: PLC0415
    from app.taobao_publish.upload_gate import (  # noqa: PLC0415
        UploadCooldown,
        UploadGate,
    )

    class SellerPage(_Page):
        def is_closed(self):
            return False

        async def goto(self, url):
            await super().goto(url)
            self.url = url

    store_id = 'x5sec-routes'
    home = SellerPage(['old-cookie', 'old-cookie', 'new-cookie'])
    home.url = 'https://myseller.taobao.com/home.htm'
    challenge_tab = SellerPage(['old-cookie', 'old-cookie', 'new-cookie'])
    challenge_tab.context = home.context
    challenge_tab.bring_to_front = AsyncMock()
    home.context.pages = [home]

    async def new_page():
        home.context.pages.append(challenge_tab)
        return challenge_tab

    home.context.new_page = new_page
    manager = SimpleNamespace(get_context=lambda _id: home.context)
    monkeypatch.setattr(browser, 'browser_manager', manager)
    gate = UploadGate(min_interval_s=0, challenge_cooldown_s=600)
    monkeypatch.setattr(browser, 'upload_gate', gate, raising=False)
    db = SimpleNamespace(get=AsyncMock(return_value=SimpleNamespace()))
    gate.record_challenge()

    try:
        x5sec.record_pending_challenge(store_id, CHALLENGE)
        opened = await browser.solve_captcha(store_id, 'manual', db, None)
        assert opened['opened'] is True
        assert opened['url'] == CHALLENGE
        assert challenge_tab.visited == [CHALLENGE]
        challenge_tab.bring_to_front.assert_awaited()
        assert not home.visited
        assert not (await browser.captcha_state(store_id, db, None))['cleared']
        assert x5sec.get_pending_challenge(store_id) == CHALLENGE
        with pytest.raises(UploadCooldown):
            await gate.begin()
        assert (await browser.captcha_state(store_id, db, None))['cleared']
        assert x5sec.get_pending_challenge(store_id) is None
        await gate.begin()
    finally:
        if hasattr(x5sec, 'clear_pending_challenge'):
            x5sec.clear_pending_challenge(store_id)


async def test_start_browser_open_home_focuses_existing_qianniu_tab(
    monkeypatch,
):
    from app.routers import stores  # noqa: PLC0415

    store = SimpleNamespace(platforms='["taobao"]', platform_countries='')
    home = _Page([None])
    home.url = 'https://myseller.taobao.com/home.htm'
    home.bring_to_front = AsyncMock()
    other_tab = _Page([None])
    other_tab.url = 'https://example.com/edit'
    manager = SimpleNamespace(
        get_context=lambda _id: SimpleNamespace(pages=[other_tab, home]),
        start_session=AsyncMock(),
    )
    monkeypatch.setattr(stores, 'browser_manager', manager)
    db = SimpleNamespace(get=AsyncMock(return_value=store))

    assert await stores.start_browser('x5sec-home', True, db, None) == {
        'ok': True,
    }
    home.bring_to_front.assert_awaited_once()
    assert not home.visited
    assert not other_tab.visited


async def test_captcha_route_reopens_closed_challenge_tab_and_keeps_baseline(
    monkeypatch,
):
    from app.routers import browser  # noqa: PLC0415

    class SellerPage(_Page):
        def __init__(self, values):
            super().__init__(values)
            self.closed = False
            self.bring_to_front = AsyncMock()

        def is_closed(self):
            return self.closed

        async def goto(self, url):
            await super().goto(url)
            self.url = url

    store_id = 'x5sec-reopen'
    home = SellerPage(['old-cookie', 'old-cookie', 'new-cookie'])
    home.url = 'https://myseller.taobao.com/home.htm'
    tabs = []
    home.context.pages = [home]

    async def new_page():
        tab = SellerPage(['old-cookie', 'old-cookie', 'new-cookie'])
        tab.context = home.context
        tabs.append(tab)
        home.context.pages.append(tab)
        return tab

    home.context.new_page = new_page
    monkeypatch.setattr(
        browser, 'browser_manager', SimpleNamespace(get_context=lambda _id: home.context)
    )
    db = SimpleNamespace(get=AsyncMock(return_value=SimpleNamespace()))

    try:
        x5sec.record_pending_challenge(store_id, CHALLENGE)
        first = await browser.solve_captcha(store_id, 'manual', db, None)
        assert first['opened'] is True
        assert first['url'] == CHALLENGE
        assert len(tabs) == 1
        assert tabs[0].visited == [CHALLENGE]

        second = await browser.solve_captcha(store_id, 'manual', db, None)
        assert second == first
        assert len(tabs) == 1
        assert tabs[0].visited == [CHALLENGE]
        assert tabs[0].bring_to_front.await_count == 2

        tabs[0].closed = True
        home.context.pages = [home]
        reopened = await browser.solve_captcha(store_id, 'manual', db, None)
        assert reopened['opened'] is True
        assert reopened['url'] == CHALLENGE
        assert len(tabs) == 2
        assert tabs[1].visited == [CHALLENGE]
        assert not home.visited
    finally:
        x5sec.clear_pending_challenge(store_id)
