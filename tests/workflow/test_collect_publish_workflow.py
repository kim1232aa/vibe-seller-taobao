"""Workflow tests for end-to-end collect -> persist -> publish -> provenance."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app import mcp_server
from app.models.task import Task
from app.routers import (
    collect as collect_router_mod,
    publish as publish_router_mod,
)
from app.taobao_publish import submit_endpoints
from app.taobao_publish.browser_submit import PublishExecutionResult
from app.task_states import TaskStatus

pytestmark = pytest.mark.workflow


@pytest.mark.parametrize('via_task', [False, True])
async def test_full_collect_to_publish_store_provenance_workflow(
    admin_client, ai_bot_client, admin_user, override_async_session,
    monkeypatch, via_task,
):
    s1 = (
        await admin_client.post(
            '/api/stores',
            json={'name': 'Workflow Store One', 'platforms': ['taobao']},
        )
    ).json()
    s2 = (
        await admin_client.post(
            '/api/stores',
            json={'name': 'Workflow Store Two', 'platforms': ['tmall']},
        )
    ).json()

    class _FakePage:
        url = 'https://item.taobao.com/item.htm?id=711222333444'

        async def evaluate(self, _expr):
            return {
                'item': {
                    'itemId': '711222333444',
                    'title': '工作流联调商品',
                    'categoryId': '50010850',
                    'images': ['//img.alicdn.com/imgextra/i1/a/wf_s800.jpg'],
                },
                'seller': {
                    'shopId': '11',
                    'sellerId': '22',
                    'shopName': '源店',
                },
                'skuBase': {
                    'props': [
                        {
                            'pid': '1627207',
                            'name': '颜色',
                            'hasImage': 'true',
                            'values': [{'vid': '10', 'name': '黑色'}],
                        }
                    ],
                    'skus': [{'skuId': '801', 'propPath': '1627207:10'}],
                },
                'skuCore': {
                    'sku2info': {
                        '0': {'price': {'priceText': '49.9'}, 'quantity': 50},
                        '801': {
                            'price': {'priceText': '49.9'},
                            'quantity': 50,
                            'logisticsTime': '预计后天送达',
                        },
                    }
                },
                'componentsVO': {'titleVO': {'title': '工作流联调商品'}},
            }

        async def content(self):
            return ''

    async def _fake_resolve(store, *, route_url=None, failure_reason=None):
        driver = SimpleNamespace(
            page=_FakePage(),
            get_cookies=lambda: [{'name': 'cookie2', 'value': 'v'}],
        )

        async def _cleanup():
            return None

        return SimpleNamespace(driver=driver), _cleanup

    publish_targets = []

    class _FakeAdapter:
        async def execute_publish(self, page, state, **kwargs):
            platform = kwargs['target_platform']
            mode = kwargs['endpoint_mode']
            assert state.platform == platform
            publish_targets.append(submit_endpoints.submit_url(platform, mode))
            return PublishExecutionResult(
                status='published',
                item_new_id='9001002003',
                payload={'id': state.id},
                applied_fixes=('fixTitle',),
            )

    monkeypatch.setattr(
        collect_router_mod, 'resolve_session_for_store', _fake_resolve
    )
    monkeypatch.setattr(
        publish_router_mod, 'resolve_session_for_store', _fake_resolve
    )
    monkeypatch.setattr(
        publish_router_mod, 'LocalQianniuChannel', lambda **_: _FakeAdapter()
    )

    collect_options = {'url': _FakePage.url, 'fetch_desc': False}
    if via_task:
        task_id = 'workflow-collection-task'
        async with override_async_session() as db:
            db.add(Task(id=task_id, title='采集商品', store_id=s1['id'],
                        created_by=admin_user.id, status=TaskStatus.RUNNING))
            await db.commit()
        monkeypatch.setitem(mcp_server._config, 'task_id', task_id)

        async def call_api(method, path, body=None, **_kwargs):
            response = await ai_bot_client.request(method, path, json=body)
            return response.json()

        monkeypatch.setattr(mcp_server, 'call_api', call_api)

        async def collection(action, options):
            return json.loads(await mcp_server.handle_tool_call(
                'vibe_seller_taobao_collection',
                {'action': action, 'options': options},
            ))

        refused = await collection('collect_item', {**collect_options, 'store_id': s2['id']})
        assert 'error' in refused
        c_body = await collection('collect_item', collect_options)
        assert c_body.get('store_id') == s1['id'], c_body
        preview = await collection('preview_publish', {
            'collected_item_id': c_body['record_id'], 'shelf_status': 'instock',
        })
        assert preview.get('passed_filters') is True, preview
        assert not publish_targets
        records = await collection('list_records', {})
        assert [row['id'] for row in records['items']] == [c_body['record_id']]
    else:
        col = await admin_client.post('/api/collect/item', json=collect_options)
        assert col.status_code == 200
        c_body = col.json()
    rec_id = c_body['record_id']
    assert c_body['detail']['skus'][0]['logistics_time'] == '预计后天送达'
    assert c_body['published_stores'] == []

    prev = await admin_client.post(
        '/api/publish/preview',
        json={
            'collected_item_id': rec_id,
            'store_id': s2['id'],
            'target_platform': 'tmall',
            'endpoint_mode': 'tmall_standard',
        },
    )
    assert prev.status_code == 200
    assert prev.json()['passed_filters'] is True

    exe = await admin_client.post(
        '/api/publish/execute',
        json={
            'collected_item_id': rec_id,
            'store_ids': [s1['id'], s2['id']],
            'target_platform': 'taobao',
            'endpoint_mode': 'v2',
        },
    )
    assert exe.status_code == 200
    e_body = exe.json()
    assert len(e_body['published_stores']) == 2
    assert {s['store_name'] for s in e_body['published_stores']} == {
        'Workflow Store One',
        'Workflow Store Two',
    }
    expected_platforms = {s1['id']: 'taobao', s2['id']: 'tmall'}
    assert {r['store_id']: r['target_platform'] for r in e_body['results']} == (
        expected_platforms
    )
    assert publish_targets == [
        submit_endpoints.TAOBAO_V2_SUBMIT_URL,
        submit_endpoints.TMALL_SUBMIT_URL,
    ]

    by_url = await admin_client.get(
        '/api/collect/by-url',
        params={'url': 'https://item.taobao.com/item.htm?id=711222333444'},
    )
    assert by_url.status_code == 200
    stored = by_url.json()
    assert len(stored['published_stores']) == 2
    assert len(stored['publish_records']) == 2
    assert {
        r['store_id']: r['target_platform'] for r in stored['publish_records']
    } == expected_platforms
