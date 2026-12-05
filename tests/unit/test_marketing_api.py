"""F3 /api/marketing 路由的离线 API 测试（假店铺库，不触网）。"""

from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from app.auth import get_current_user
from app.database import get_db
from app.marketing.store import MarketingStore
from app.routers.marketing import get_marketing_store, router

pytestmark = pytest.mark.unit


class _FakeDb:
    def __init__(self, stores: dict) -> None:
        self._stores = stores

    async def get(self, _model, key):
        return self._stores.get(key)


@pytest.fixture
def env(tmp_path: Path):
    store = MarketingStore(tmp_path / 'drafts.json')
    db = _FakeDb({'store-1': SimpleNamespace(id='store-1', name='acme')})
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id='u-1', username='tester', role='admin'
    )
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_marketing_store] = lambda: store
    with TestClient(app) as client:
        yield client


def _coupon_body(**extra) -> dict:
    base = {
        'store_id': 'store-1',
        'kind': 'coupon',
        'name': '示例满减券',
        'start_at': '2026-12-10T00:00:00+08:00',
        'end_at': '2026-12-12T00:00:00+08:00',
        'scope': {'mode': 'include', 'item_ids': ['100000000001']},
        'coupon': {'amount_off': '10', 'threshold': '100', 'total_count': 100},
    }
    return {**base, **extra}


def test_create_requires_existing_store(env) -> None:
    res = env.post('/api/marketing/drafts', json=_coupon_body(store_id='nope'))
    assert res.status_code == 404


def test_business_validation_returns_400(env) -> None:
    body = _coupon_body(
        kind='item_discount', coupon=None, discount={'discount_rate': '0.05'}
    )
    res = env.post('/api/marketing/drafts', json=body)
    assert res.status_code == 400


def test_full_preview_confirm_execute_flow(env) -> None:
    created = env.post('/api/marketing/drafts', json=_coupon_body())
    assert created.status_code == 200
    draft = created.json()['draft']
    draft_id = draft['id']
    assert draft['status'] == 'draft'

    listed = env.get('/api/marketing/drafts?store_id=store-1')
    assert listed.status_code == 200
    assert len(listed.json()['drafts']) == 1

    before = env.get(f'/api/marketing/drafts/{draft_id}/task-prompt')
    assert before.status_code == 409

    previewed = env.post(
        f'/api/marketing/drafts/{draft_id}/preview',
        json={'items': [
            {'item_id': '100000000001', 'title': '示例商品', 'price': '199'},
        ]},
    )
    assert previewed.status_code == 200
    preview = previewed.json()['preview']
    assert preview['estimated_max_cost'] == '1000.00'

    wrong = env.post(
        f'/api/marketing/drafts/{draft_id}/confirm',
        json={'preview_hash': 'wrong-hash'},
    )
    assert wrong.status_code == 409

    confirmed = env.post(
        f'/api/marketing/drafts/{draft_id}/confirm',
        json={'preview_hash': preview['draft_hash']},
    )
    assert confirmed.status_code == 200
    assert confirmed.json()['draft']['status'] == 'confirmed'
    assert confirmed.json()['draft']['confirmed_by'] == 'tester'

    prompt = env.get(f'/api/marketing/drafts/{draft_id}/task-prompt')
    assert prompt.status_code == 200
    assert 'qianniu-marketing' in prompt.json()['prompt']
    assert 'acme' in prompt.json()['prompt']

    executing = env.post(
        f'/api/marketing/drafts/{draft_id}/execution',
        json={'task_id': 'task-1'},
    )
    assert executing.status_code == 200
    assert executing.json()['draft']['status'] == 'executing'

    results = env.post(
        f'/api/marketing/drafts/{draft_id}/results',
        json={
            'results': [
                {'item_id': '100000000001', 'ok': True, 'message': '已创建'},
            ],
            'finished': True,
        },
    )
    assert results.status_code == 200
    assert results.json()['draft']['status'] == 'completed'

    late = env.post(
        f'/api/marketing/drafts/{draft_id}/results',
        json={'results': [], 'finished': True},
    )
    assert late.status_code == 409


def test_update_resets_preview_and_cancel(env) -> None:
    draft_id = env.post(
        '/api/marketing/drafts', json=_coupon_body()
    ).json()['draft']['id']
    env.post(f'/api/marketing/drafts/{draft_id}/preview', json={'items': []})
    updated = env.put(
        f'/api/marketing/drafts/{draft_id}', json={'notes': '补充'}
    )
    assert updated.status_code == 200
    assert updated.json()['draft']['status'] == 'draft'
    assert updated.json()['draft']['preview'] is None
    cancelled = env.post(f'/api/marketing/drafts/{draft_id}/cancel')
    assert cancelled.status_code == 200
    assert cancelled.json()['draft']['status'] == 'cancelled'
    again = env.post(f'/api/marketing/drafts/{draft_id}/cancel')
    assert again.status_code == 409


def test_missing_draft_404(env) -> None:
    assert env.get('/api/marketing/drafts/missing').status_code == 404
    assert env.post(
        '/api/marketing/drafts/missing/preview', json={'items': []}
    ).status_code == 404
