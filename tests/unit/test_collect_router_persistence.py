"""Unit/integration tests for persisted collect routes and store provenance."""

from __future__ import annotations

import json
from types import SimpleNamespace
from urllib.parse import quote

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app import models  # noqa: F401
from app.auth import get_current_user
from app.collect_publish_repo import create_publish_record, get_collected_item
from app.database import get_db
from app.models.base import Base
from app.models.store import Store
from app.models.user import User
from app.routers import collect as collect_router_mod
from app.routers.collect import collect_router

pytestmark = pytest.mark.unit


@pytest_asyncio.fixture
async def collect_client():
    engine = create_async_engine('sqlite+aiosqlite:///:memory:')
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_maker = async_sessionmaker(
        engine, class_=AsyncSession, expire_on_commit=False
    )

    test_app = FastAPI()
    test_app.include_router(collect_router)

    async def _db_override():
        session = session_maker()
        try:
            yield session
        finally:
            await session.close()

    async def _user_override():
        return User(
            id='u-admin',
            username='admin',
            email='admin@example.com',
            password_hash='x',
            role='admin',
        )

    test_app.dependency_overrides[get_db] = _db_override
    test_app.dependency_overrides[get_current_user] = _user_override

    transport = ASGITransport(app=test_app)
    async with AsyncClient(
        transport=transport, base_url='http://testserver'
    ) as client:
        yield client, session_maker

    await engine.dispose()


@pytest.mark.asyncio
async def test_collect_persists_record_and_lists_published_stores(
    collect_client, monkeypatch
):
    client, session_maker = collect_client
    async with session_maker() as db:
        db.add_all([
            Store(id='store-a', name='淘宝店铺A', platforms='["taobao"]'),
            Store(id='store-b', name='淘宝店铺B', platforms='["taobao"]'),
        ])
        await db.commit()

    cleanup_calls = []

    class _FakePage:
        url = 'https://item.taobao.com/item.htm?id=100000000001'

        async def evaluate(self, _expr):
            return {
                'item': {
                    'itemId': '100000000001',
                    'title': '测试全量采集商品',
                    'categoryId': '50010850',
                    'images': ['//img.alicdn.com/imgextra/i1/a/main_s800.jpg'],
                },
                'seller': {
                    'shopId': '1001',
                    'sellerId': '2002',
                    'shopName': '源头店',
                    'sellerNick': 'source_nick',
                },
                'skuBase': {
                    'props': [
                        {
                            'pid': '1627207',
                            'name': '颜色分类',
                            'hasImage': 'true',
                            'values': [{'vid': '1', 'name': '白色'}],
                        }
                    ],
                    'skus': [{'skuId': '901', 'propPath': '1627207:1'}],
                },
                'skuCore': {
                    'sku2info': {
                        '0': {
                            'price': {'priceText': '36.9'},
                            'quantity': 100,
                        },
                        '901': {
                            'price': {'priceText': '36.9'},
                            'quantity': 100,
                            'logisticsTime': '预计后天送达',
                        },
                    }
                },
                'componentsVO': {'titleVO': {'title': '测试全量采集商品'}},
            }

        async def content(self):
            return ''

    class _FakeDriver:
        page = _FakePage()

        async def get_cookies(self):
            return [{'name': 'cookie2', 'value': 'v'}]

    async def _fake_resolve(store, *, route_url=None):
        async def _cleanup():
            cleanup_calls.append(store.id)

        return SimpleNamespace(driver=_FakeDriver()), _cleanup

    monkeypatch.setattr(
        collect_router_mod, 'resolve_session_for_store', _fake_resolve
    )

    resp = await client.post(
        '/api/collect/item',
        json={
            'url': 'https://item.taobao.com/item.htm?id=100000000001&ft=t',
            'fetch_desc': False,
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    record_id = body['record_id']
    assert body['item_id'] == '100000000001'
    assert body['platform'] == 'taobao'
    assert body['detail']['category_id'] == '50010850'
    assert body['detail']['skus'][0]['logistics_time'] == '预计后天送达'
    assert body['published_stores'] == []
    assert cleanup_calls == ['store-a']

    # Record a publish to store-b and verify list/get/by-url show it.
    async with session_maker() as db:
        rec = await get_collected_item(db, record_id)
        assert rec is not None
        await create_publish_record(
            db,
            collected_item=rec,
            store_id='store-b',
            store_name='淘宝店铺B',
            target_platform='taobao',
            endpoint_mode='v2',
            status='published',
            payload={'id': '100000000001_taobao'},
            target_item_id='777666555',
        )

    listed = (await client.get('/api/collect/records')).json()
    assert listed['total'] == 1
    assert (
        listed['items'][0]['published_stores'][0]['store_name'] == '淘宝店铺B'
    )
    assert (
        listed['items'][0]['published_stores'][0]['target_item_id']
        == '777666555'
    )

    by_url = (
        await client.get(
            '/api/collect/by-url',
            params={'url': 'https://item.taobao.com/item.htm?id=100000000001'},
        )
    ).json()
    assert by_url['id'] == record_id
    assert by_url['published_stores'][0]['store_id'] == 'store-b'
    assert len(by_url['publish_records']) == 1

    filtered = (
        await client.get(
            '/api/collect/records', params={'published_store_id': 'store-b'}
        )
    ).json()
    assert filtered['total'] == 1


@pytest.mark.asyncio
async def test_collect_douyin_share_url_works_without_browser(collect_client):
    client, _session_maker = collect_client
    gd = json.dumps({
        'promotion_id': '3555666777888',
        'title': '抖音分享内嵌商品',
        'min_price': 2990,
        'img': {'url_list': ['https://p3.douyinpic.com/a.jpg']},
    })
    share_url = (
        'https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html'
        f'?id=3555666777888&goods_detail={quote(gd)}'
    )
    resp = await client.post('/api/collect/item', json={'url': share_url})
    assert resp.status_code == 200
    body = resp.json()
    assert body['platform'] == 'douyin'
    assert body['item_id'] == '3555666777888'
    assert body['detail']['title'] == '抖音分享内嵌商品'
    assert body['detail']['price'] == '29.9'


@pytest.mark.asyncio
async def test_collect_1688_uses_direct_cdp_without_taobao_login_gate(
    collect_client, monkeypatch
):
    client, session_maker = collect_client
    async with session_maker() as db:
        db.add(Store(id='store-tb', name='淘宝店', platforms='["taobao"]'))
        await db.commit()

    closed = []

    class _Fake1688Page:
        url = 'https://detail.1688.com/offer/739240146617.html'

        async def evaluate(self, _expr):
            return {
                'initData': {
                    'globalData': {
                        'images': [
                            'https://cbu01.alicdn.com/img/ibank/a_s800.jpg'
                        ],
                        'offerBaseInfo': {
                            'offerId': '739240146617',
                            'subject': '1688测试货源',
                            'categoryId': '1031910',
                        },
                        'skuModel': {'skuProps': [], 'skuInfoMap': {}},
                    }
                },
                'contextModel': None,
            }

        async def content(self):
            return ''

    class _FakeCdpDriver:
        page = _Fake1688Page()

        async def open_page(self, _url):
            return None

        async def get_cookies(self):
            return []

        async def close(self):
            closed.append(True)

    async def _fake_refresh(_store):
        return None

    async def _fake_connect(*, cdp_port, timeout_ms):
        assert cdp_port == 19222
        return _FakeCdpDriver()

    monkeypatch.setattr(
        collect_router_mod.browser_manager,
        'refresh_external_session',
        _fake_refresh,
    )
    monkeypatch.setattr(
        collect_router_mod.browser_manager,
        'get_cdp_port',
        lambda _sid: 19222,
    )
    monkeypatch.setattr(
        collect_router_mod.CdpSucaiDriver, 'connect', _fake_connect
    )

    resp = await client.post(
        '/api/collect/item',
        json={
            'url': 'https://detail.1688.com/offer/739240146617.html',
            'fetch_desc': False,
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body['platform'] == '1688'
    assert body['item_id'] == '739240146617'
    assert body['detail']['title'] == '1688测试货源'
    assert closed == [True]
