"""Recipe auto-parameters through the collection route with local fakes."""

from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import parse_qs

from fastapi import FastAPI
import httpx
import pytest

from app.auth import get_current_user
from app.database import get_db
from app.models.store import Store
from app.open_platform import settings
from app.open_platform.base import Credentials
from app.routers import collect
from app.taobao_collect import product_params, selection
from tests.unit.collect_recipe_support import FakeCdpPage

pytestmark = pytest.mark.unit
RECIPE = 'tb_acme_product_report'
STORE_ID = 'store-acme'
SELLER_ID = '10001'
TOP_ITEM = '100000000001'
BROWSER_ITEM = '100000000002'
REPORT_URL = 'https://example.com/report'


class ProductPage(FakeCdpPage):
    async def send(self, method, params):
        if params.get('expression') == product_params.COLLECT_PRODUCT_IDS:
            self.calls.append((method, params))
            return {
                'result': {
                    'value': {
                        'found': True,
                        'ids': [BROWSER_ITEM],
                        'href': self.url,
                    }
                }
            }
        return await super().send(method, params)


@pytest.fixture
async def recipe_env(monkeypatch):
    monkeypatch.setenv('MERCHANT_MEDIA_TOP_STORE_ID', STORE_ID)
    monkeypatch.setenv('MERCHANT_MEDIA_TOP_SELLER_ID', SELLER_ID)
    credentials = Credentials(
        'example-app', 'example-secret', 'example-session'
    )
    calls = []
    identity = {'user_id': SELLER_ID}
    items = {'item': [{'num_iid': int(TOP_ITEM)}, {'num_iid': False}]}

    def fake_credentials(platform):
        assert platform == 'taobao'
        calls.append('settings')
        return credentials

    async def fake_gateway(_transport, request):
        body = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        method = body['method']
        calls.append(method)
        if method == 'taobao.user.seller.get':
            assert body['fields'] == 'user_id'
            result = {'user_seller_get_response': {'user': identity}}
        else:
            assert method == 'taobao.items.onsale.get'
            assert body['fields'] == 'num_iid'
            assert body['page_size'] == '1'
            assert body['page_no'] == '1'
            result = {'items_onsale_get_response': {'items': items}}
        return httpx.Response(200, json=result)

    monkeypatch.setattr(settings, 'get_credentials', fake_credentials)
    monkeypatch.setattr(
        httpx.AsyncHTTPTransport, 'handle_async_request', fake_gateway
    )
    meta = {'platform': 'taobao', 'needsParams': True, 'origin': 'builtin'}
    raw = {
        'id': RECIPE,
        'platform': 'taobao',
        'conditions': {
            'filter': {
                'kind': 'required',
                'fields': {
                    'productIds': {'type': 'stringArray', 'maxItems': 1}
                },
                'bindings': {'{productId}': '$filter.productIdsComma'},
            }
        },
        'template': {
            'steps': [
                {'action': 'goto', 'url': REPORT_URL + '?item={productId}'},
            ]
        },
    }
    monkeypatch.setattr(
        selection, 'load_recipe', lambda *_a, **_kw: {'meta': meta, 'raw': raw}
    )
    page = ProductPage()
    cleanup = AsyncMock()
    opener = AsyncMock(return_value=(SimpleNamespace(driver=page), cleanup))
    monkeypatch.setattr(collect, '_open_collect_session', opener)
    store = Store(id=STORE_ID, name='Acme', platforms='["taobao"]')
    database = SimpleNamespace(get=AsyncMock(return_value=store))
    app = FastAPI()
    app.include_router(collect.collect_router)
    app.dependency_overrides[get_db] = lambda: database
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id='test-user', role='admin'
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url='http://testserver'
    ) as client:
        yield SimpleNamespace(
            client=client,
            calls=calls,
            identity=identity,
            items=items,
            meta=meta,
            page=page,
            opener=opener,
            cleanup=cleanup,
            db=database,
        )


async def _run(env, **request):
    return await env.client.post(
        '/api/collect/recipes/run',
        json={'recipe_id': RECIPE, 'store_id': STORE_ID, **request},
    )


def _navigations(page):
    return [
        params['url']
        for method, params in page.calls
        if method == 'Page.navigate'
    ]


async def test_bound_top_supplies_ids_to_the_normal_recipe_runner(recipe_env):
    response = await _run(recipe_env)
    assert response.status_code == 200, response.text
    assert response.json()['ok'] is True
    assert recipe_env.calls == [
        'settings',
        'taobao.user.seller.get',
        'taobao.items.onsale.get',
    ]
    assert _navigations(recipe_env.page) == [f'{REPORT_URL}?item={TOP_ITEM}']
    assert recipe_env.opener.await_args.kwargs['route_url'] == (
        f'{REPORT_URL}?item={TOP_ITEM}'
    )
    recipe_env.cleanup.assert_awaited_once()


@pytest.mark.parametrize('reason', ['mismatch', 'empty', 'unbound', 'external'])
async def test_unavailable_top_leaves_browser_parameter_resolution_in_place(
    recipe_env, monkeypatch, reason
):
    if reason == 'mismatch':
        recipe_env.identity['user_id'] = '10002'
        expected_calls = ['settings', 'taobao.user.seller.get']
    elif reason == 'empty':
        recipe_env.items['item'] = [{'num_iid': 'not-an-id'}]
        expected_calls = [
            'settings',
            'taobao.user.seller.get',
            'taobao.items.onsale.get',
        ]
    elif reason == 'unbound':
        monkeypatch.setenv('MERCHANT_MEDIA_TOP_STORE_ID', 'store-other')
        expected_calls = []
    else:
        recipe_env.meta['origin'] = 'external'
        expected_calls = []
    response = await _run(recipe_env)
    assert response.status_code == 200, response.text
    assert response.json()['ok'] is True
    assert recipe_env.calls == expected_calls
    assert _navigations(recipe_env.page) == [
        product_params.PRODUCT_LIST_PAGES['taobao'],
        f'{REPORT_URL}?item={BROWSER_ITEM}',
    ]


async def test_manual_product_ids_and_dry_run_do_not_read_top(recipe_env):
    dry_run = await _run(
        recipe_env, dry_run=True, params={'productIds': [BROWSER_ITEM]}
    )
    assert dry_run.status_code == 200, dry_run.text
    assert (
        dry_run.json()['ops'][0]['url'] == f'{REPORT_URL}?item={BROWSER_ITEM}'
    )
    recipe_env.db.get.assert_not_awaited()
    recipe_env.opener.assert_not_awaited()
    result = await _run(recipe_env, params={'productIds': [BROWSER_ITEM]})
    assert result.json()['ok'] is True
    assert recipe_env.calls == []
    assert _navigations(recipe_env.page) == [
        f'{REPORT_URL}?item={BROWSER_ITEM}'
    ]
