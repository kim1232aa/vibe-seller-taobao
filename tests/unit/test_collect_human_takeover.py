"""Local ASGI coverage for human takeover without a real browser."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.auth import create_token
from app.competitor.policy import ScanPolicy, ShopPacer
from app.competitor.service import CompetitorService
from app.competitor.store import SnapshotStore
from app.database import get_db
from app.main_3_4 import session_provider
from app.main_3_4.cdp_driver import CdpSucaiDriver
from app.models.app_settings import AppSettings
from app.models.base import Base
from app.models.store import Store
from app.models.user import User
from app.routers import collect, competitor
from app.taobao_collect import human_takeover, models, rpa, selection

pytestmark = pytest.mark.unit

RUN = '/api/collect/recipes/run'
ITEM = '/api/collect/item'
CROSS = '/api/collect/cross-platform/item'
PEERS = '/api/competitor/shops'
TAKEOVERS = '/api/collect/takeovers'
REPORT = 'https://example.com/report'
VERIFICATION = 'https://example.com/verification'
STORE_ID = 'store-acme'
RECIPE_ID = 'acme-demo-recipe'
RECIPE = {
    'recipe_id': RECIPE_ID,
    'store_id': STORE_ID,
    'start': '2026-01-03',
    'end': '2026-01-05',
}


class BrowserPage:
    def __init__(self):
        self.url = VERIFICATION
        self.html = '安全验证'
        self.bring_to_front = AsyncMock()
        self.goto = AsyncMock()
        self.close = AsyncMock()
        self.send = AsyncMock()

    async def content(self):
        return self.html

    async def evaluate(self, _expr):
        return []

    def on(self, _event, _handler):
        pass

    def remove_listener(self, _event, _handler):
        pass


@pytest.fixture
async def env(tmp_path, monkeypatch):
    engine = create_async_engine('sqlite+aiosqlite:///:memory:')
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with sessions() as db:
        for uid, role in (
            ('alice', 'admin'),
            ('bob', 'admin'),
            ('bot', 'ai_bot'),
        ):
            db.add(
                User(
                    id=uid,
                    username=uid,
                    email=f'{uid}@example.com',
                    password_hash='x',
                    role=role,
                    is_active=True,
                )
            )
        db.add_all([
            AppSettings(key='auth_required', value='true'),
            Store(id=STORE_ID, name='Acme', platforms='["taobao"]'),
        ])
        await db.commit()

    app = FastAPI()
    app.include_router(collect.collect_router)
    app.include_router(competitor.competitor_router)
    app.include_router(competitor.cross_platform_collect_router)

    async def db_override():
        db = sessions()
        try:
            yield db
        finally:
            await db.close()

    app.dependency_overrides[get_db] = db_override
    page, next_page = BrowserPage(), BrowserPage()
    open_session = AsyncMock(
        side_effect=[
            (SimpleNamespace(driver=page), page.close),
            (SimpleNamespace(driver=next_page), next_page.close),
        ]
    )
    original_opener = collect._open_collect_session
    monkeypatch.setattr(collect, '_open_collect_session', open_session)
    monkeypatch.setattr(
        selection,
        'load_recipe',
        lambda *_a, **_kw: {
            'meta': {'platform': 'taobao'},
            'raw': {
                'id': RECIPE_ID,
                'platform': 'taobao',
                'template': {
                    'steps': [{'action': 'goto', 'url': REPORT}],
                },
            },
        },
    )
    run = AsyncMock(
        side_effect=[
            models.RpaResult(
                ok=False,
                recipe_id=RECIPE_ID,
                code='STEP_FAILED',
                error='安全验证',
                final_url=VERIFICATION,
            ),
            models.RpaResult(
                ok=True, recipe_id=RECIPE_ID, code='', final_url=REPORT
            ),
        ]
    )
    monkeypatch.setattr(rpa, 'run_ops', run)

    async def sleep(_seconds):
        pass

    def get_clock():
        return 1000.0

    async def open_peer(_store, url):
        page.url = url
        return page, page.close

    service = CompetitorService(
        store=SnapshotStore(tmp_path),
        pacer=ShopPacer(ScanPolicy(max_pages=1), clock=get_clock, sleep=sleep),
        opener=open_peer,
        settle_s=0,
        xhr_wait_s=0,
        sleep=sleep,
    )
    monkeypatch.setattr(competitor, '_service', service)

    def cookie(uid='alice', role='admin'):
        return {'Cookie': f'auth_token={create_token(uid, role)}'}

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url='http://testserver',
        headers={'Content-Type': 'application/json'},
    ) as client:
        yield SimpleNamespace(
            client=client,
            cookie=cookie,
            page=page,
            next_page=next_page,
            run=run,
            open_session=open_session,
            service=service,
            app=app,
            original_opener=original_opener,
        )
    await engine.dispose()


async def test_recipe_keeps_its_page_for_explicit_human_retry(env):
    response = await env.client.post(
        RUN, json={**RECIPE, 'human_takeover': True}, headers=env.cookie()
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body['human_required'] is True
    assert body['access_status'] == 'verification_required'
    assert '绝不自动绕过' in body['human_action_hint']
    assert body['verification_url'] == VERIFICATION
    assert body['final_url'] == VERIFICATION
    handoff = f'{TAKEOVERS}/{body["takeover_id"]}'
    env.page.close.assert_not_awaited()
    env.page.bring_to_front.assert_not_awaited()

    wrong_user = await env.client.post(
        f'{handoff}/human-page', headers=env.cookie('bob')
    )
    assert wrong_user.status_code == 404
    wrong_retry = await env.client.post(
        f'{handoff}/retry', headers=env.cookie('bob')
    )
    assert wrong_retry.status_code == 404
    env.page.bring_to_front.assert_not_awaited()
    assert env.run.await_count == 1

    shown = await env.client.post(f'{handoff}/human-page', headers=env.cookie())
    assert shown.status_code == 200
    env.page.bring_to_front.assert_awaited_once_with()
    env.page.goto.assert_not_awaited()
    env.open_session.assert_awaited_once()
    env.run.assert_awaited_once()

    retried = await env.client.post(f'{handoff}/retry', headers=env.cookie())
    assert retried.status_code == 200, retried.text
    assert retried.json()['access_status'] == 'ok'
    assert retried.json()['takeover_id'] is None
    assert [call.args[0].id for call in env.open_session.await_args_list] == [
        STORE_ID,
        STORE_ID,
    ]
    assert [call.args[0]['window'] for call in env.run.await_args_list] == [
        {'start': '2026-01-03', 'end': '2026-01-05'},
        {'start': '2026-01-03', 'end': '2026-01-05'},
    ]
    env.page.close.assert_awaited_once()
    env.next_page.close.assert_awaited_once()
    assert (
        await env.client.post(f'{handoff}/human-page', headers=env.cookie())
    ).status_code == 404


@pytest.mark.parametrize('action', ['human-page', 'retry'])
@pytest.mark.parametrize('credential', ['ai_bot', 'bearer'])
async def test_takeover_actions_reject_machine_callers(env, action, credential):
    headers = env.cookie('bot', 'ai_bot')
    if credential == 'bearer':
        token = create_token('alice', 'admin')
        headers = {'Authorization': f'Bearer {token}'}
    response = await env.client.post(
        f'{TAKEOVERS}/not-owned/{action}', headers=headers
    )
    assert response.status_code == 403
    env.page.bring_to_front.assert_not_awaited()
    env.open_session.assert_not_awaited()


async def test_ai_recipe_run_keeps_existing_cleanup_and_cannot_opt_in(env):
    headers = env.cookie('bot', 'ai_bot')
    denied = await env.client.post(
        RUN, json={**RECIPE, 'human_takeover': True}, headers=headers
    )
    assert denied.status_code == 403
    env.open_session.assert_not_awaited()

    old = await env.client.post(RUN, json=RECIPE, headers=headers)
    assert old.status_code == 200
    assert old.json()['human_required'] is True
    assert old.json().get('takeover_id') is None
    env.page.close.assert_awaited_once()
    env.page.bring_to_front.assert_not_awaited()


async def test_recipe_preflight_login_redirect_is_not_given_to_runner(
    env,
    monkeypatch,
):
    monkeypatch.setattr(collect, '_open_collect_session', env.original_opener)
    env.page.url = 'https://login.example.com/sign-in'
    env.page.open_page = AsyncMock()
    monkeypatch.setattr(
        CdpSucaiDriver,
        'connect',
        AsyncMock(
            return_value=env.page,
        ),
    )
    monkeypatch.setattr(
        collect.browser_manager,
        'refresh_external_session',
        AsyncMock(),
    )
    monkeypatch.setattr(collect.browser_manager, 'get_cdp_port', lambda _: 1234)
    monkeypatch.setattr(
        collect.browser_manager,
        'get_external_session',
        lambda _: None,
    )
    monkeypatch.setattr(
        session_provider,
        'is_login_redirect',
        lambda url, _platform: url == env.page.url,
    )
    response = await env.client.post(
        RUN,
        headers=env.cookie(),
        json={**RECIPE, 'human_takeover': True},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body['access_status'] == 'login_required'
    assert body['verification_url'] == env.page.url
    env.run.assert_not_awaited()
    env.page.close.assert_not_awaited()
    shown = await env.client.post(
        f'{TAKEOVERS}/{body["takeover_id"]}/human-page',
        headers=env.cookie(),
    )
    assert shown.status_code == 200
    env.page.bring_to_front.assert_awaited_once()


async def test_takeover_expiry_closes_its_page(env, monkeypatch):
    monkeypatch.setattr(human_takeover, 'TAKEOVER_TTL_S', 0)
    closed = asyncio.Event()
    env.page.close.side_effect = closed.set
    response = await env.client.post(
        RUN,
        json={**RECIPE, 'human_takeover': True},
        headers=env.cookie(),
    )
    handoff = f'{TAKEOVERS}/{response.json()["takeover_id"]}'
    await closed.wait()
    assert (
        await env.client.post(
            f'{handoff}/human-page',
            headers=env.cookie(),
        )
    ).status_code == 404
    env.page.close.assert_awaited_once()
    env.page.bring_to_front.assert_not_awaited()


@pytest.mark.parametrize('action', ['human-page', 'retry'])
async def test_takeover_refuses_non_json_posts(env, action):
    response = await env.client.post(
        RUN,
        json={**RECIPE, 'human_takeover': True},
        headers=env.cookie(),
    )
    handoff = f'{TAKEOVERS}/{response.json()["takeover_id"]}'
    refused = await env.client.post(
        f'{handoff}/{action}',
        headers={**env.cookie(), 'Content-Type': 'text/plain'},
        content='web form',
    )
    assert refused.status_code == 415
    env.page.bring_to_front.assert_not_awaited()
    env.run.assert_awaited_once()


async def test_verification_url_omits_query_and_fragment(env):
    env.page.url = f'{VERIFICATION}?tracking=fixture#fragment'
    response = await env.client.post(
        RUN,
        json={**RECIPE, 'human_takeover': True},
        headers=env.cookie(),
    )
    assert response.json()['verification_url'] == VERIFICATION


async def test_bot_cannot_release_competitor_pause(env):
    shop = await env.service.add_shop('100000001', label='Acme Peer')
    await env.service.store.set_pause(shop.key, '示例验证')
    response = await env.client.post(
        f'{PEERS}/{shop.key}/resume',
        headers=env.cookie('bot', 'ai_bot'),
    )
    assert response.status_code == 403
    assert (await env.service.store.get_shop(shop.key)).paused is True


async def test_competitor_retry_uses_existing_resume_and_scan(env):
    shop = await env.service.add_shop('100000001', label='Acme Peer')
    response = await env.client.post(
        f'{PEERS}/{shop.key}/scan',
        headers=env.cookie(),
        json={'store_id': STORE_ID, 'max_pages': 1, 'human_takeover': True},
    )
    assert response.status_code == 200
    body = response.json()
    assert body['kind'] == 'paused'
    assert body['access_status'] == 'verification_required'
    handoff = f'{TAKEOVERS}/{body["takeover_id"]}'
    env.page.close.assert_not_awaited()

    shown = await env.client.post(f'{handoff}/human-page', headers=env.cookie())
    assert shown.status_code == 200
    assert (await env.service.store.get_shop(shop.key)).paused is True
    env.page.bring_to_front.assert_awaited_once()

    env.page.html = 'Acme public listing'
    retry = await env.client.post(f'{handoff}/retry', headers=env.cookie())
    assert retry.status_code == 200, retry.text
    assert retry.json()['kind'] == 'ok'
    assert len(await env.service.store.list_snapshots(shop.key)) == 2
    assert (await env.service.store.get_shop(shop.key)).paused is False


async def test_item_challenge_retains_page_without_persisting_success(
    env,
    monkeypatch,
):
    monkeypatch.setattr(
        collect.CollectService,
        'detail',
        AsyncMock(
            return_value=SimpleNamespace(
                ok=False,
                kind='api_error',
                detail=None,
                error='安全验证',
            ),
        ),
    )
    response = await env.client.post(
        ITEM,
        headers=env.cookie(),
        json={
            'item_id': '100000000001',
            'store_id': STORE_ID,
            'human_takeover': True,
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body['access_status'] == 'verification_required'
    assert body.get('record_id') is None
    env.page.close.assert_not_awaited()
    assert (
        await env.client.get('/api/collect/records', headers=env.cookie())
    ).json()['total'] == 0
    handoff = f'{TAKEOVERS}/{body["takeover_id"]}'
    assert (
        await env.client.post(f'{handoff}/human-page', headers=env.cookie())
    ).status_code == 200
    env.page.bring_to_front.assert_awaited_once()


async def test_cross_platform_login_block_keeps_the_read_only_page(
    env,
    monkeypatch,
):
    monkeypatch.setattr(
        competitor,
        '_open_cross_session',
        AsyncMock(
            return_value=(env.page, env.page.close),
        ),
    )
    monkeypatch.setattr(
        competitor.platforms,
        'collect_kuaishou_detail',
        AsyncMock(
            side_effect=competitor.DetailError('需要登录，请人工登录后重试'),
        ),
    )
    response = await env.client.post(
        CROSS,
        headers=env.cookie(),
        json={
            'item_id': '100000000001',
            'platform': 'kuaishou',
            'human_takeover': True,
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body['access_status'] == 'login_required'
    assert body.get('record_id') is None
    handoff = f'{TAKEOVERS}/{body["takeover_id"]}'
    assert (
        await env.client.post(f'{handoff}/human-page', headers=env.cookie())
    ).status_code == 200
    env.page.bring_to_front.assert_awaited_once()
