"""F1 端到端：真实 /api/publish/preview 带出核对结论（离线）。"""

from __future__ import annotations

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, AsyncHTTPTransport
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app import models  # noqa: F401
from app.auth import get_current_user
from app.collect_publish_repo import upsert_collected_item
from app.database import get_db
from app.models.base import Base
from app.models.store import Store
from app.models.user import User
from app.routers.publish import publish_router

pytestmark = pytest.mark.unit


@pytest_asyncio.fixture
async def client(monkeypatch):
    async def refuse_external(_transport, request):
        pytest.fail(f'Unexpected external HTTP request: {request.url.host}')

    monkeypatch.setattr(
        AsyncHTTPTransport, 'handle_async_request', refuse_external
    )
    engine = create_async_engine('sqlite+aiosqlite:///:memory:')
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(
        engine, class_=AsyncSession, expire_on_commit=False
    )
    app = FastAPI()
    app.include_router(publish_router)

    async def _db():
        session = maker()
        try:
            yield session
        finally:
            await session.close()

    async def _user():
        return User(
            id='u-1', username='tester', email='tester@example.com',
            password_hash='x', role='admin',
        )

    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[get_current_user] = _user
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url='http://testserver'
    ) as ac:
        yield ac, maker
    await engine.dispose()


async def _seed(maker, title='示例纯棉半身裙') -> str:
    async with maker() as db:
        db.add(Store(id='store-1', name='acme', platforms='["taobao"]'))
        await db.commit()
        item = await upsert_collected_item(
            db,
            platform='taobao',
            item_id='100000000001',
            source_url='https://example.com/item?id=100000000001',
            canonical_url='https://example.com/item?id=100000000001',
            detail={
                'item_id': '100000000001',
                'platform': 'taobao',
                'title': title,
                'price': '39.9',
                'category_id': '50012345',
                'images': ['https://img.alicdn.com/example.jpg'],
            },
            collect_store_id='store-1',
            collect_store_name='acme',
        )
        return item.id


def _body(record_id: str, fix_config: dict) -> dict:
    return {
        'collected_item_id': record_id,
        'store_id': 'store-1',
        'target_platform': 'taobao',
        'endpoint_mode': 'v2',
        'fix_config': fix_config,
    }


def _whitelist() -> list[dict]:
    return [
        {'cat_id': '50008888', 'cat_name': '半身裙', 'leaf': True},
        {'cat_id': '50009999', 'cat_name': '女包', 'leaf': True},
    ]


@pytest.mark.asyncio
async def test_preview_suggests_without_rewriting(client):
    ac, maker = client
    record_id = await _seed(maker)
    res = await ac.post('/api/publish/preview', json=_body(record_id, {
        'categoryFallback': {'enabled': True, 'whitelist': _whitelist()},
    }))
    assert res.status_code == 200
    data = res.json()
    decision = data['goods_state']['categoryFallback']
    assert decision['rule'] == 'suggest'
    assert decision['suggested'] is True
    assert decision['applied'] is False
    assert decision['replacement_cat_id'] == '50008888'
    assert decision['reason']
    assert data['payload']['baseInfo']['cateId'] == '50012345'


@pytest.mark.asyncio
async def test_preview_default_off_has_no_decision(client):
    ac, maker = client
    record_id = await _seed(maker)
    res = await ac.post('/api/publish/preview', json=_body(record_id, {}))
    assert res.status_code == 200
    data = res.json()
    assert 'categoryFallback' not in data['goods_state']
    assert data['payload']['baseInfo']['cateId'] == '50012345'


@pytest.mark.asyncio
async def test_preview_confirmed_selection_is_used(client):
    ac, maker = client
    record_id = await _seed(maker)
    res = await ac.post('/api/publish/preview', json=_body(record_id, {
        'categoryFallback': {
            'enabled': True,
            'selected_cat_id': '50008888',
            'whitelist': _whitelist(),
        },
    }))
    assert res.status_code == 200
    data = res.json()
    decision = data['goods_state']['categoryFallback']
    assert decision['rule'] == 'confirmed'
    assert data['payload']['baseInfo']['cateId'] == '50008888'


@pytest.mark.asyncio
async def test_preview_no_match_gives_guidance(client):
    ac, maker = client
    record_id = await _seed(maker, title='示例不锈钢螺丝')
    res = await ac.post('/api/publish/preview', json=_body(record_id, {
        'categoryFallback': {'enabled': True, 'whitelist': _whitelist()},
    }))
    assert res.status_code == 200
    decision = res.json()['goods_state']['categoryFallback']
    assert decision['rule'] == 'no_match'
    assert decision['replacement_cat_id'] is None
    assert '申请' in decision['guidance']
    assert res.json()['payload']['baseInfo']['cateId'] == '50012345'
