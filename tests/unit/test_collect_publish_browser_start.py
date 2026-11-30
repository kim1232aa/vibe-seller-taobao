"""Offline collect/publish API coverage for managed store browser startup."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import pytest
import pytest_asyncio

from app.auth import get_current_user
from app.browser.base import BrowserSessionInfo
from app.browser.manager import browser_manager
from app.collect_publish_repo import upsert_collected_item
from app.database import get_db
from app.main_3_4 import session_provider
from app.models.store import Store
from app.routers import collect, publish
from app.taobao_collect.collect_service import CollectOutcome
from app.taobao_publish.browser_submit import PublishExecutionResult

pytestmark = pytest.mark.unit

ITEM_ID = '100000000001'
ITEM_URL = f'https://item.taobao.com/item.htm?id={ITEM_ID}'
TMALL_URL = f'https://detail.tmall.com/item.htm?id={ITEM_ID}'


@pytest_asyncio.fixture
async def offline_api(async_db_session, override_get_db):
    store = Store(id='target', name='Target', platforms='["tmall"]')
    async_db_session.add_all([
        store,
        Store(id='other', name='Other', platforms='["taobao"]'),
    ])
    await async_db_session.commit()
    record = await upsert_collected_item(
        async_db_session,
        platform='taobao',
        item_id=ITEM_ID,
        source_url=ITEM_URL,
        canonical_url=ITEM_URL,
        detail={'title': 'Offline item', 'category_id': '50010850'},
    )
    app = FastAPI()
    app.include_router(collect.collect_router)
    app.include_router(publish.publish_router)
    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = lambda: None
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url='http://testserver'
    ) as client:
        yield client, store, record.id


@pytest.fixture
def offline_browser(monkeypatch):
    manager = browser_manager
    active = {}
    alive_ports = set()
    port_owners = {19221: 'target', 19222: 'other'}
    drivers = []
    published_pages: list[str] = []
    start_errors = set()

    class Driver:
        def __init__(self, store_id):
            self.page = SimpleNamespace(store_id=store_id, url='about:blank')
            self.closed = False

        async def open_page(self, url):
            self.page.url = url

        async def close(self):
            self.closed = True

    def activate(store_id):
        port = next(p for p, owner in port_owners.items() if owner == store_id)
        active[store_id] = BrowserSessionInfo(cdp_port=port)

    async def start_session(store, db):
        assert await db.get(Store, store.id) is store
        if store.id in start_errors:
            raise RuntimeError('offline start failure')
        activate(store.id)

    async def connect(*, cdp_port, timeout_ms):
        driver = Driver(port_owners[cdp_port])
        drivers.append(driver)
        return driver

    async def collect_detail(_service, page, item_id, *, source_url, **kwargs):
        assert page.url == source_url
        return CollectOutcome(
            ok=True,
            kind='ok',
            detail={'item_id': item_id, 'title': f'From {page.store_id}'},
        )

    async def execute_publish(self, page, state, **kwargs):
        assert state is not None
        published_pages.append(page.store_id)
        return PublishExecutionResult(status='published', item_new_id='2001')

    class FakeAdapter:
        pass

    FakeAdapter.execute_publish = execute_publish

    start = AsyncMock(side_effect=start_session)
    monkeypatch.setattr(manager, '_active_sessions', active)
    monkeypatch.setattr(manager, '_external_sessions', {})
    monkeypatch.setattr(
        manager, '_external_alive_checker', alive_ports.__contains__
    )
    monkeypatch.setattr(manager, 'start_session', start)
    monkeypatch.setattr(session_provider.CdpSucaiDriver, 'connect', connect)
    monkeypatch.setattr(
        session_provider, 'is_driver_logged_in', AsyncMock(return_value=True)
    )
    monkeypatch.setattr(collect.CollectService, 'detail', collect_detail)
    monkeypatch.setattr(publish, 'url_picture_uploader', AsyncMock())
    monkeypatch.setattr(publish, 'url_image_loader', AsyncMock())
    for channel in (publish.LocalQianniuChannel, publish.DuotaoChannel):
        monkeypatch.setattr(channel, 'execute_publish', execute_publish)
    monkeypatch.setattr(
        publish,
        '_build_submit_adapter',
        lambda *_args, **_kwargs: FakeAdapter(),
    )
    return SimpleNamespace(
        activate=activate,
        alive_ports=alive_ports,
        drivers=drivers,
        published_pages=published_pages,
        start=start,
        start_errors=start_errors,
    )


@pytest.mark.parametrize('url', [ITEM_URL, TMALL_URL])
async def test_selected_collection_starts_only_the_target_once(
    offline_api, offline_browser, url
):
    client, store, _ = offline_api
    offline_browser.activate('other')
    request = {'url': url, 'store_id': store.id, 'fetch_desc': False}
    for _ in range(2):
        response = await client.post('/api/collect/item', json=request)
        assert response.status_code == 200, response.text
        assert response.json()['store_id'] == 'target'
        assert response.json()['detail']['title'] == 'From target'
    offline_browser.start.assert_awaited_once()
    assert offline_browser.start.await_args.args[0].id == 'target'
    assert [d.page.url for d in offline_browser.drivers] == [url, url]
    assert all(d.closed for d in offline_browser.drivers)


async def test_local_publish_starts_only_the_target_once(
    offline_api, offline_browser, async_db_session
):
    client, store, record_id = offline_api
    second = await upsert_collected_item(
        async_db_session,
        platform='taobao',
        item_id='100000000002',
        source_url='https://item.taobao.com/item.htm?id=100000000002',
        canonical_url='https://item.taobao.com/item.htm?id=100000000002',
        detail={'title': 'Second offline item', 'category_id': '50010850'},
    )
    offline_browser.activate('other')
    publish_ids = []
    for source_record in (record_id, second.id, record_id):
        response = await client.post(
            '/api/publish/execute',
            json={
                'collected_item_id': source_record,
                'store_ids': [store.id, store.id],
                'target_platform': 'tmall',
            },
        )
        assert response.status_code == 200, response.text
        (result,) = response.json()['results']
        assert result['store_id'] == 'target'
        assert result['status'] == 'published'
        publish_ids.append(result['id'])
    assert publish_ids[0] == publish_ids[2] != publish_ids[1]
    offline_browser.start.assert_awaited_once()
    assert offline_browser.start.await_args.args[0].id == 'target'
    assert [d.page.store_id for d in offline_browser.drivers] == ['target'] * 2
    assert all(d.closed for d in offline_browser.drivers)


async def test_publish_routes_surface_login_redirect_without_sensitive_logs(
    offline_api,
    offline_browser,
    monkeypatch,
    caplog,
):
    client, store, record_id = offline_api

    class LoginDriver:
        page = SimpleNamespace(url='about:blank')
        closed = False

        async def open_page(self, _url):
            self.page.url = 'https://login.taobao.com/?example=do-not-log'

        async def close(self):
            self.closed = True

    drivers = []

    async def connect(**_kwargs):
        driver = LoginDriver()
        drivers.append(driver)
        return driver

    monkeypatch.setattr(session_provider.CdpSucaiDriver, 'connect', connect)
    caplog.set_level('INFO', logger=session_provider.__name__)
    message = '店铺浏览器未登录（已跳转登录页），请先在店铺浏览器登录'
    options = await client.post(
        '/api/publish/listing-options',
        json={
            'collected_item_id': record_id,
            'store_id': store.id,
            'target_platform': 'tmall',
        },
    )
    assert options.status_code == 409
    assert options.json()['detail'] == message
    execution = await client.post(
        '/api/publish/execute',
        json={
            'collected_item_id': record_id,
            'store_ids': [store.id],
        },
    )
    assert execution.status_code == 200
    (result,) = execution.json()['results']
    assert result['status'] == 'failed'
    assert result['error'] == message
    assert len(drivers) == 2 and all(driver.closed for driver in drivers)
    assert offline_browser.published_pages == []
    assert (
        sum(
            'login_redirect' in rec.message and store.id in rec.message
            for rec in caplog.records
        )
        == 2
    )
    assert 'do-not-log' not in caplog.text


@pytest.mark.parametrize('persisted', [True, False])
async def test_collection_does_not_replace_a_dead_external_binding(
    offline_api, offline_browser, persisted
):
    client, store, _ = offline_api
    if persisted:
        store.external_cdp_port = 19221
    else:
        assert browser_manager.attach_external_session(
            store.id, 19221, alive=False
        )
    response = await client.post(
        '/api/collect/item', json={'url': ITEM_URL, 'store_id': store.id}
    )
    assert response.status_code == 502
    offline_browser.start.assert_not_called()
    assert browser_manager.get_cdp_port(store.id) is None


async def test_collection_reuses_a_live_external_binding(
    offline_api, offline_browser
):
    client, store, _ = offline_api
    store.external_cdp_port = 19221
    offline_browser.alive_ports.add(19221)
    response = await client.post(
        '/api/collect/item',
        json={'url': ITEM_URL, 'store_id': store.id, 'fetch_desc': False},
    )
    assert response.status_code == 200, response.text
    assert response.json()['detail']['title'] == 'From target'
    offline_browser.start.assert_not_called()
    assert browser_manager.is_external_session(store.id)


@pytest.mark.parametrize(
    'selection',
    [{}, {'url': 'https://detail.1688.com/offer/100000000001.html'}],
)
async def test_collection_without_a_selected_taobao_request_stays_passive(
    offline_api, offline_browser, selection
):
    client, store, _ = offline_api
    request = {
        'url': ITEM_URL,
        **({'store_id': store.id, **selection} if selection else {}),
    }
    assert (
        await client.post('/api/collect/item', json=request)
    ).status_code == 502
    offline_browser.start.assert_not_called()


@pytest.mark.parametrize('router', [collect, publish])
async def test_an_injected_empty_resolver_does_not_start_the_browser(
    offline_api, offline_browser, monkeypatch, router
):
    client, store, record_id = offline_api
    resolver = AsyncMock(return_value=(None, None))
    monkeypatch.setattr(router, 'resolve_session_for_store', resolver)
    if router is collect:
        response = await client.post(
            '/api/collect/item', json={'url': ITEM_URL, 'store_id': store.id}
        )
        assert response.status_code == 502
    else:
        response = await client.post(
            '/api/publish/execute',
            json={'collected_item_id': record_id, 'store_ids': [store.id]},
        )
        assert response.json()['results'][0]['status'] == 'failed'
    resolver.assert_awaited_once()
    offline_browser.start.assert_not_called()


@pytest.mark.parametrize(
    ('channel', 'dry_run', 'status', 'starts'),
    [
        ('local', True, 'draft', 0),
        ('cloud', False, 'published', 0),
        ('duotao', False, 'published', 1),
        ('legacy', False, 'published', 1),
    ],
)
async def test_publish_starts_only_for_live_page_requests(
    offline_api, offline_browser, monkeypatch, channel, dry_run, status, starts
):
    client, store, record_id = offline_api
    if channel == 'cloud':
        adapter = SimpleNamespace(
            execute_publish=AsyncMock(
                return_value=PublishExecutionResult(status='published')
            )
        )
        monkeypatch.setattr(
            publish, 'resolve_publish_channel', lambda *_: ('cloud', adapter)
        )
    response = await client.post(
        '/api/publish/execute',
        json={
            'collected_item_id': record_id,
            'store_ids': [store.id],
            'channel': channel,
            'dry_run': dry_run,
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()['results'][0]['status'] == status
    assert offline_browser.start.await_count == starts
    assert len(offline_browser.drivers) == starts
    assert offline_browser.published_pages == ['target'] * starts


async def test_collect_reports_manager_start_error(
    offline_api, offline_browser
):
    client, store, _ = offline_api
    offline_browser.start_errors.add(store.id)
    response = await client.post(
        '/api/collect/item', json={'url': ITEM_URL, 'store_id': store.id}
    )
    assert response.status_code == 502
    assert '浏览器启动失败' in response.json()['detail']
    assert 'Target' in response.json()['detail']
    assert not offline_browser.drivers


async def test_publish_records_start_failure_and_continues_to_next_store(
    offline_api, offline_browser
):
    client, store, record_id = offline_api
    offline_browser.start_errors.add(store.id)
    response = await client.post(
        '/api/publish/execute',
        json={'collected_item_id': record_id, 'store_ids': [store.id, 'other']},
    )
    assert response.status_code == 200, response.text
    failed, published = response.json()['results']
    assert (failed['store_id'], failed['status']) == ('target', 'failed')
    assert '浏览器启动失败' in failed['error']
    assert (published['store_id'], published['status']) == (
        'other',
        'published',
    )
    assert [d.page.store_id for d in offline_browser.drivers] == ['other']
