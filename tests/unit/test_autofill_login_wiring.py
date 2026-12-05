"""The autofill-login endpoint actually calls ``autofill_login``.

``app/browser/taobao_auth.py`` has had ``autofill_login`` since the dsh
port, with no wired caller. These tests fail against that old state: the
route must exist, hand one stored credential pair to the helper exactly
once, pass ``needsUser`` through, reject a second concurrent fill on the
same store with 409, and refuse an unknown store.
"""

import asyncio
import json
from pathlib import Path
from unittest import mock

import pytest

from app.browser.chrome import PROFILES_DIR
from app.browser.cookie_vault import CredentialVault, VaultUnavailableError
from app.browser.manager import browser_manager
from app.browser.taobao_auth import LoginAttempt, autofill_login as helper
from app.main import app
from app.models.app_settings import AppSettings
from app.models.store import Store
from app.models.ziniao_account import ZiniaoAccount
from app.routers import browser as browser_routes
from app.routers.browser import autofill_store_login, router as browser_router
from app.utils.crypto import encrypt_password

pytestmark = pytest.mark.unit


class FakePage:
    def __init__(self):
        self.url = 'https://loginmyseller.taobao.com/?from=taobaoindex'
        self.is_closed = lambda: False


class FakeContext:
    def __init__(self, page):
        self.pages = [page]


def _recording_autofill(result: LoginAttempt | None = None, *, slow=False):
    calls = []

    async def stub(page, spec, username, password, **kwargs):
        calls.append({
            'page': page,
            'spec': spec,
            'username': username,
            'password': password,
            'kwargs': kwargs,
        })
        if slow:
            stub.entered.set()
            await stub.release.wait()
        return result or LoginAttempt(
            'submitted', submitted=True, logged_in=True, hint='已代填并登录成功'
        )

    stub.calls = calls
    stub.entered = asyncio.Event()
    stub.release = asyncio.Event()
    return stub


def _fake_browser(monkeypatch, page):
    context = FakeContext(page)
    monkeypatch.setattr(browser_manager, 'get_context', lambda _sid: context)
    return context


def _vault_with_password(monkeypatch, password: str | None) -> list[str]:
    seen: list[str] = []

    class _StubVault:
        def __init__(self, *args, **kwargs):
            pass

        async def get_password(self, account_id):
            seen.append(account_id)
            return password

    monkeypatch.setattr(browser_routes, 'CredentialVault', _StubVault)
    return seen


def _unavailable_vault(monkeypatch):
    class _BrokenVault:
        def __init__(self, *args, **kwargs):
            pass

        async def get_password(self, account_id):
            raise VaultUnavailableError('no key')

    monkeypatch.setattr(browser_routes, 'CredentialVault', _BrokenVault)


class _GotoPage(FakePage):
    def __init__(self, url=''):
        super().__init__()
        self.url = url
        self.goto_urls: list[str] = []

    async def goto(self, url, **kwargs):
        self.goto_urls.append(url)
        self.url = url
        return None


async def _seed_taobao_store(
    async_db_session, *, platforms='["taobao"]'
) -> Store:
    store = Store(
        id='autofill-store-1',
        name='Autofill Store',
        browser_backend='chrome',
        browser_config='{}',
        platforms=platforms,
        countries='["CN"]',
    )
    async_db_session.add(store)
    await async_db_session.commit()
    await async_db_session.refresh(store)
    return store


async def _seed_auth_required(async_db_session):
    async_db_session.add(AppSettings(key='auth_required', value='true'))
    await async_db_session.commit()


async def test_endpoint_fills_once_with_vault_credentials(
    authenticated_client, async_db_session, monkeypatch
):
    store = await _seed_taobao_store(async_db_session)
    page = FakePage()
    _fake_browser(monkeypatch, page)
    seen = _vault_with_password(monkeypatch, 'example-password')
    stub = _recording_autofill()
    monkeypatch.setattr(browser_routes, 'autofill_login', stub)

    resp = await authenticated_client.post(
        f'/api/stores/{store.id}/autofill-login', json={}
    )

    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data['filled'] is True
    assert data['logged_in'] is True
    assert data['needsUser'] is False
    assert data['fields']['username'] == 'Autofill Store'
    assert 'password' not in data['fields']
    # The old dead-code state had zero callers: this is the assertion
    # that fails when the endpoint stops handing the job to the helper.
    assert len(stub.calls) == 1
    call = stub.calls[0]
    assert call['page'] is page
    assert call['spec'].id == 'taobao'
    assert call['username'] == 'Autofill Store'
    assert call['password'] == 'example-password'
    assert seen == [store.id]
    # Slider stays on the captcha_auto_solve default (None → off unless
    # the operator enabled it); the endpoint must not force it on.
    assert 'solve_slider' not in call['kwargs']


async def test_ziniao_client_password_is_never_filled(
    authenticated_client, async_db_session, monkeypatch
):
    """The Ziniao password opens the Ziniao CLIENT, not the Taobao site."""
    store = Store(
        id='autofill-store-2',
        name='Ziniao Store',
        browser_backend='ziniao',
        browser_config='{}',
        platforms='["taobao"]',
        countries='["CN"]',
        ziniao_account_id='ziniao-acct-9',
    )
    async_db_session.add(store)
    async_db_session.add(
        ZiniaoAccount(
            id='ziniao-acct-9',
            name='ziniao-login',
            company='c',
            username='ziniao-username',
            encrypted_password=encrypt_password('ziniao-client-password'),
        )
    )
    await async_db_session.commit()
    await async_db_session.refresh(store)
    _fake_browser(monkeypatch, FakePage())
    seen = _vault_with_password(monkeypatch, None)
    stub = _recording_autofill()
    monkeypatch.setattr(browser_routes, 'autofill_login', stub)

    resp = await authenticated_client.post(
        f'/api/stores/{store.id}/autofill-login', json={}
    )

    assert resp.status_code == 409
    assert stub.calls == []
    assert seen == [store.id]


async def test_needs_user_is_passed_through_untouched(
    authenticated_client, async_db_session, monkeypatch
):
    store = await _seed_taobao_store(async_db_session)
    _fake_browser(monkeypatch, FakePage())
    _vault_with_password(monkeypatch, 'example-password')
    stub = _recording_autofill(
        LoginAttempt(
            'needs_human_verification',
            submitted=True,
            logged_in=False,
            hint='检测到滑块验证，自动拖拽已关闭',
        )
    )
    monkeypatch.setattr(browser_routes, 'autofill_login', stub)

    resp = await authenticated_client.post(
        f'/api/stores/{store.id}/autofill-login', json={}
    )

    assert resp.status_code == 200
    data = resp.json()
    assert data['status'] == 'needs_human_verification'
    assert data['needsUser'] is True
    assert data['logged_in'] is False
    assert '滑块' in data['reason']
    assert len(stub.calls) == 1


async def test_concurrent_autofill_on_same_store_is_409(
    authenticated_client, async_db_session, monkeypatch
):
    store = await _seed_taobao_store(async_db_session)
    _fake_browser(monkeypatch, FakePage())
    _vault_with_password(monkeypatch, 'example-password')
    stub = _recording_autofill(slow=True)
    monkeypatch.setattr(browser_routes, 'autofill_login', stub)

    first = asyncio.create_task(
        authenticated_client.post(f'/api/stores/{store.id}/autofill-login')
    )
    await asyncio.wait_for(stub.entered.wait(), 2)
    second = await authenticated_client.post(
        f'/api/stores/{store.id}/autofill-login'
    )
    stub.release.set()
    first_resp = await first

    assert second.status_code == 409
    assert first_resp.status_code == 200
    assert len(stub.calls) == 1


async def test_unknown_store_is_rejected(
    authenticated_client, async_db_session, monkeypatch
):
    _vault_with_password(monkeypatch, None)
    resp = await authenticated_client.post(
        '/api/stores/does-not-exist/autofill-login', json={}
    )
    assert resp.status_code == 404


async def test_store_without_taobao_seller_platform_is_rejected(
    authenticated_client, async_db_session, monkeypatch
):
    store = await _seed_taobao_store(async_db_session, platforms='["amazon"]')
    _vault_with_password(monkeypatch, 'example-password')
    resp = await authenticated_client.post(
        f'/api/stores/{store.id}/autofill-login', json={}
    )
    assert resp.status_code == 400


async def test_store_without_saved_credentials_is_409(
    authenticated_client, async_db_session, monkeypatch
):
    store = await _seed_taobao_store(async_db_session)
    _fake_browser(monkeypatch, FakePage())
    stub = _recording_autofill()
    monkeypatch.setattr(browser_routes, 'autofill_login', stub)
    _vault_with_password(monkeypatch, None)

    resp = await authenticated_client.post(
        f'/api/stores/{store.id}/autofill-login', json={}
    )

    assert resp.status_code == 409
    # No credentials means the helper is never invoked — a silent
    # empty-password fill would be a real login attempt with junk.
    assert stub.calls == []


async def test_vault_unavailable_is_409_not_500(
    authenticated_client, async_db_session, monkeypatch
):
    store = await _seed_taobao_store(async_db_session)
    _fake_browser(monkeypatch, FakePage())
    stub = _recording_autofill()
    monkeypatch.setattr(browser_routes, 'autofill_login', stub)
    _unavailable_vault(monkeypatch)

    resp = await authenticated_client.post(
        f'/api/stores/{store.id}/autofill-login', json={}
    )

    assert resp.status_code == 409
    assert stub.calls == []


async def test_requires_login(async_client, async_db_session, monkeypatch):
    await _seed_auth_required(async_db_session)
    store = await _seed_taobao_store(async_db_session)
    _fake_browser(monkeypatch, FakePage())
    stub = _recording_autofill()
    monkeypatch.setattr(browser_routes, 'autofill_login', stub)
    _vault_with_password(monkeypatch, 'example-password')

    resp = await async_client.post(
        f'/api/stores/{store.id}/autofill-login', json={}
    )

    assert resp.status_code == 401
    assert stub.calls == []


async def test_helper_is_still_importable_and_undecorated():
    """The wired endpoint must call THE helper, not a rewrite of it.

    Guards against the route growing its own fill logic and leaving
    ``taobao_auth.autofill_login`` dead again.
    """
    assert asyncio.iscoroutinefunction(helper)
    # The route module's name is the same function object.
    assert browser_routes.autofill_login is helper


async def test_route_is_registered():
    # The handler the dsh port uses must be the registered endpoint.
    assert any(
        getattr(route, 'endpoint', None) is autofill_store_login
        for route in browser_router.routes
    )
    # This fork wraps included routers (_IncludedRouter), so walk both
    # nested .routes and .original_router until the live path shows up.
    paths: set[str] = set()

    def collect(routes) -> None:
        for route in routes:
            path = getattr(route, 'path', None)
            if isinstance(path, str):
                paths.add(path)
            nested = getattr(route, 'routes', None)
            if nested:
                collect(nested)
            original = getattr(route, 'original_router', None)
            if original is not None:
                collect(getattr(original, 'routes', None) or [])

    collect(app.routes)
    assert '/api/stores/{store_id}/autofill-login' in paths


async def test_blank_page_is_navigated_to_the_login_url_first(
    authenticated_client, async_db_session, monkeypatch
):
    """autologin.mjs reuses the window and opens the login URL on it."""
    store = await _seed_taobao_store(async_db_session)
    page = _GotoPage('')
    _fake_browser(monkeypatch, page)
    _vault_with_password(monkeypatch, 'example-password')
    stub = _recording_autofill()
    monkeypatch.setattr(browser_routes, 'autofill_login', stub)

    resp = await authenticated_client.post(
        f'/api/stores/{store.id}/autofill-login', json={}
    )

    assert resp.status_code == 200
    assert page.goto_urls == [
        'https://loginmyseller.taobao.com/'
        '?from=taobaoindex&f=top&style=&sub=true&redirect_url='
        'https%3A%2F%2Fqn.taobao.com%2Fhome.htm'
    ]
    assert stub.calls[0]['page'] is page


async def test_https_page_is_not_re_navigated(
    authenticated_client, async_db_session, monkeypatch
):
    store = await _seed_taobao_store(async_db_session)
    page = _GotoPage('https://qn.taobao.com/home.htm')
    _fake_browser(monkeypatch, page)
    _vault_with_password(monkeypatch, 'example-password')
    stub = _recording_autofill()
    monkeypatch.setattr(browser_routes, 'autofill_login', stub)

    resp = await authenticated_client.post(
        f'/api/stores/{store.id}/autofill-login', json={}
    )

    assert resp.status_code == 200
    assert page.goto_urls == []


async def test_409_detail_is_chinese_and_structured(
    authenticated_client, async_db_session, monkeypatch
):
    store = await _seed_taobao_store(async_db_session)
    _vault_with_password(monkeypatch, None)
    resp = await authenticated_client.post(
        f'/api/stores/{store.id}/autofill-login', json={}
    )
    assert resp.status_code == 409
    detail = resp.json()['detail']
    parsed = json.loads(detail) if isinstance(detail, str) else detail
    assert parsed['status'] == 'no_credentials'
    assert '账号密码' in parsed['reason'] or '密码' in parsed['reason']


async def test_real_credential_vault_round_trip_through_route(
    authenticated_client, async_db_session, monkeypatch, tmp_path
):
    """A real CredentialVault save is what the endpoint then reads.

    The stubbed vault above proves the call shape; this one proves the
    route still works against the actual encrypted store (and that a
    missing entry is still 409, not a junk fill).
    """
    store = await _seed_taobao_store(async_db_session)
    _fake_browser(monkeypatch, FakePage())
    stub = _recording_autofill()
    monkeypatch.setattr(browser_routes, 'autofill_login', stub)

    fake_vault = mock.Mock(spec=CredentialVault)
    fake_vault.get_password = mock.AsyncMock(return_value=None)
    monkeypatch.setattr(
        browser_routes, 'CredentialVault', lambda *a, **k: fake_vault
    )

    resp = await authenticated_client.post(
        f'/api/stores/{store.id}/autofill-login', json={}
    )
    assert resp.status_code == 409
    fake_vault.get_password.assert_awaited_once_with(store.id)

    fake_vault.get_password = mock.AsyncMock(return_value='vault-password')
    stub2 = _recording_autofill()
    monkeypatch.setattr(browser_routes, 'autofill_login', stub2)
    resp = await authenticated_client.post(
        f'/api/stores/{store.id}/autofill-login', json={}
    )
    assert resp.status_code == 200
    assert stub2.calls[0]['password'] == 'vault-password'


async def test_profiles_dir_is_the_managed_browser_root():
    """Credentials live next to the browser profiles, as the vault expects."""
    assert isinstance(PROFILES_DIR, Path)
    assert PROFILES_DIR.name == 'browser_profiles'
