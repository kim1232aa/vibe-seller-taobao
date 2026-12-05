import io
import json
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, call

import httpx
import pytest

from app import mcp_server
from app.ai.workspace_assistant import ASSISTANT_SKILL_TOOLS
from app.auth import create_token
from app.competitor.service import CompetitorService
from app.competitor.store import SnapshotStore
from app.config import AI_BOT_ROLE, AI_BOT_USER_ID
from app.database import get_db
from app.main import app
from app.models.app_settings import AppSettings
from app.models.user import User
from app.routers import competitor, price_watch
from app.taobao_collect.price_watch import PriceWatchRepository
from tests.unit.test_competitor_router import FakePage

pytestmark = pytest.mark.unit

PRICE = 'vibe_seller_taobao_price_watch'
PEER = 'vibe_seller_taobao_competitor_watch'
PRODUCT = 'https://item.taobao.com/item.htm?id=100000000001'
TASK = '/api/tasks/acme-task'
PRICE_PATH = '/api/price-watch'
PEER_PATH = '/api/competitor/shops'
SHOP_KEY = 'acme-shop.tmall.com'
SHOP_PATH = f'{PEER_PATH}/{SHOP_KEY}'


async def invoke(tool, action, **args):
    return json.loads(
        await mcp_server.handle_tool_call(tool, {'action': action, **args})
    )


@pytest.mark.parametrize('restricted', [False, True])
def test_monitoring_tools_in_stdio_list_and_assistant_allowlist(
    monkeypatch, restricted
):
    args = ['mcp_server']
    if restricted:
        args += ['--tools', ASSISTANT_SKILL_TOOLS]
    else:
        args += ['--task-id', 'acme-task']
    requests = [
        {'id': 1, 'method': 'tools/list'},
        *(
            {
                'id': idx,
                'method': 'tools/call',
                'params': {'name': name, 'arguments': {'action': 'list'}},
            }
            for idx, name in enumerate((PRICE, PEER), 2)
            if restricted
        ),
    ]
    stdout = io.StringIO()
    mock = AsyncMock(return_value={'items': []})
    monkeypatch.setattr(mcp_server, 'call_api', mock)
    monkeypatch.setattr(mcp_server, '_ALLOWED_TOOLS', None)
    monkeypatch.setitem(mcp_server._config, 'task_id', None)
    monkeypatch.setattr(mcp_server.vision, 'vision_ready', lambda: False)
    monkeypatch.setattr(sys, 'argv', args)
    monkeypatch.setattr(sys, 'stdin', io.StringIO(
        ''.join(json.dumps(request) + '\n' for request in requests)
    ))
    monkeypatch.setattr(sys, 'stdout', stdout)

    mcp_server.main()

    listed, *calls = map(json.loads, stdout.getvalue().splitlines())
    tools = {tool['name']: tool for tool in listed['result']['tools']}
    if restricted:
        # The assistant allowlist now includes the read-only monitoring
        # queries; generate_image is capability-gated (vision off here).
        assert set(tools) == set(ASSISTANT_SKILL_TOOLS.split(',')) - {
            'vibe_seller_generate_image',
        }
        assert {PRICE, PEER} <= tools.keys()
        assert len(calls) == 2
        for response in calls:
            payload = json.loads(response['result']['content'][0]['text'])
            assert payload == {'items': []}
        assert [c.args for c in mock.await_args_list] == [
            ('GET', PRICE_PATH),
            ('GET', PEER_PATH),
        ]
    else:
        assert {PRICE, PEER} <= tools.keys()
        price_schema = tools[PRICE]['inputSchema']['properties']
        peer_schema = tools[PEER]['inputSchema']['properties']
        assert set(price_schema['action']['enum']) == {
            'list', 'create', 'check', 'alerts', 'history',
        }
        assert set(peer_schema['action']['enum']) == {
            'list', 'scan', 'snapshots', 'snapshot', 'diff',
        }


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setitem(mcp_server._config, 'task_id', 'acme-task')
    mock = AsyncMock(return_value={'store_id': 'acme', 'status': 'running'})
    monkeypatch.setattr(mcp_server, 'call_api', mock)
    return mock


@pytest.mark.parametrize(
    ('tool', 'action', 'arguments', 'request_call'),
    [
        (PRICE, 'list', {}, call('GET', PRICE_PATH)),
        (
            PRICE, 'create',
            {'options': {'url': PRODUCT, 'interval_minutes': 30}},
            call('POST', PRICE_PATH, {'url': PRODUCT, 'interval_minutes': 30}),
        ),
        (
            PRICE, 'check', {'watch_id': 'acme-watch'},
            call('POST', f'{PRICE_PATH}/acme-watch/check', {}, timeout=180),
        ),
        (PRICE, 'alerts', {}, call('GET', f'{PRICE_PATH}/alerts')),
        (
            PRICE, 'history', {'watch_id': 'acme-watch'},
            call('GET', f'{PRICE_PATH}/acme-watch/history'),
        ),
        (PEER, 'list', {}, call('GET', PEER_PATH)),
        (
            PEER, 'scan', {'shop_key': SHOP_KEY, 'options': {'max_pages': 2}},
            call('POST', f'{SHOP_PATH}/scan', {
                'store_id': 'acme', 'max_pages': 2,
            }, timeout=600),
        ),
        (
            PEER, 'snapshots', {'shop_key': SHOP_KEY},
            call('GET', f'{SHOP_PATH}/snapshots'),
        ),
        (
            PEER, 'snapshot', {'shop_key': SHOP_KEY, 'snapshot_id': 'sample'},
            call('GET', f'{SHOP_PATH}/snapshots/sample'),
        ),
        (
            PEER, 'diff', {'shop_key': SHOP_KEY, 'options': {
                'base': 'scan-a', 'target': 'scan-b',
            }},
            call('GET', f'{SHOP_PATH}/diff?base=scan-a&target=scan-b'),
        ),
    ],
)
async def test_monitoring_actions_use_the_existing_rest_routes(
    api, tool, action, arguments, request_call
):
    await invoke(tool, action, **arguments)
    assert api.await_args_list == [call('GET', TASK), request_call]


@pytest.mark.parametrize(
    ('tool', 'action', 'args', 'invalid_field'),
    [
        (PRICE, 'create', {}, 'url'),
        (PRICE, 'check', {}, 'watch_id'),
        (PRICE, 'history', {}, 'watch_id'),
        (PRICE, 'human-page', {'watch_id': 'acme-watch'}, 'action'),
        (PEER, 'scan', {}, 'shop_key'),
        (PEER, 'scan', {'shop_key': '../policy'}, 'shop_key'),
        (PEER, 'scan', {'shop_key': SHOP_KEY, 'store_id': 'other'}, 'store_id'),
        (PEER, 'scan', {'shop_key': SHOP_KEY, 'options': {
            'store_id': 'other',
        }}, 'store_id'),
        (PEER, 'scan', {'shop_key': SHOP_KEY, 'options': {
            'human_takeover': True,
        }}, 'human_takeover'),
        (PEER, 'scan', {'shop_key': SHOP_KEY, 'options': {
            'max_pages': 0,
        }}, 'max_pages'),
        (PEER, 'snapshot', {'shop_key': SHOP_KEY}, 'snapshot_id'),
        (PEER, 'resume', {'shop_key': SHOP_KEY}, 'action'),
    ],
)
async def test_invalid_monitoring_arguments_do_not_reach_rest(
    api, tool, action, args, invalid_field
):
    result = await invoke(tool, action, **args)
    if 'issues' in result:
        fields = [issue['path'][-1] for issue in result['issues']]
        assert invalid_field in fields
    else:
        assert invalid_field in result['error']
    api.assert_not_awaited()


@pytest.mark.parametrize(
    ('tool', 'action', 'args'),
    [
        (PRICE, 'create', {'options': {'url': PRODUCT}}),
        (PRICE, 'check', {'watch_id': 'acme-watch'}),
        (PEER, 'scan', {'shop_key': SHOP_KEY}),
    ],
)
async def test_monitoring_mutations_require_bound_running_task(
    api, tool, action, args
):
    api.return_value = {'status': 'running', 'store_id': None}
    assert '绑定' in (await invoke(tool, action, **args))['error']
    api.return_value = {'status': 'designing', 'store_id': 'acme'}
    assert '执行阶段' in (await invoke(tool, action, **args))['error']
    assert api.await_args_list == [call('GET', TASK), call('GET', TASK)]


@pytest.fixture
async def rest(
    async_db_session, override_get_db, test_task, test_store,
    tmp_path, monkeypatch,
):
    async_db_session.add_all([
        AppSettings(key='auth_required', value='true'),
        User(
            id=AI_BOT_USER_ID, username='ai-bot', email='bot@example.com',
            password_hash='x', role=AI_BOT_ROLE, is_active=True,
        ),
    ])
    test_task.status = 'running'
    test_store.platforms = '["taobao"]'
    await async_db_session.commit()
    repository = PriceWatchRepository(tmp_path / 'prices.sqlite3')
    requests = []

    async def record_response(response):
        requests.append((response.request.url.path, response.status_code))

    def client(**kwargs):
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            event_hooks={'response': [record_response]},
            **kwargs,
        )

    monkeypatch.setitem(app.dependency_overrides, get_db, override_get_db)
    monkeypatch.setitem(
        app.dependency_overrides, price_watch.get_repository, lambda: repository
    )
    collect = AsyncMock(return_value={'status': 'error'})
    monkeypatch.setitem(
        app.dependency_overrides, price_watch.get_collector, lambda: collect
    )
    monkeypatch.setattr(
        mcp_server, 'httpx', SimpleNamespace(AsyncClient=client)
    )
    monkeypatch.setitem(mcp_server._config, 'api_base', 'http://testserver')
    monkeypatch.setitem(mcp_server._config, 'task_id', test_task.id)
    monkeypatch.setitem(
        mcp_server._config,
        'auth_token',
        create_token(AI_BOT_USER_ID, AI_BOT_ROLE),
    )
    return repository, requests


async def test_price_watch_lifecycle_and_human_required_over_rest(
    rest, monkeypatch,
):
    collect = AsyncMock(side_effect=[
        {'status': 'ok', 'price_text': '100', 'basis': 'public'},
        {'status': 'ok', 'price_text': '90', 'basis': 'public'},
        {'status': 'human_required', 'message': '请人工验证'},
    ])
    monkeypatch.setitem(
        app.dependency_overrides, price_watch.get_collector, lambda: collect
    )
    created = await invoke(PRICE, 'create', options={'url': PRODUCT})
    assert created['owner_id'] == AI_BOT_USER_ID
    watch_id = created['id']
    assert (await invoke(PRICE, 'list'))['items'] == [created]
    for expected in ('100', '90'):
        checked = await invoke(PRICE, 'check', watch_id=watch_id)
        assert checked['status'] == 'ok'
        assert checked['last_price'] == expected
    history = await invoke(PRICE, 'history', watch_id=watch_id)
    assert len(history['items']) == 2
    alerts = (await invoke(PRICE, 'alerts'))['items']
    assert [(row['watch_id'], row['direction']) for row in alerts] == [
        (watch_id, 'down'),
    ]
    blocked = await invoke(PRICE, 'check', watch_id=watch_id)
    assert blocked['status'] == 'human_required'
    assert blocked['paused'] is True
    assert blocked['last_error'] == '请人工验证'
    await invoke(PRICE, 'check', watch_id=watch_id)
    assert collect.await_count == 3


async def test_price_watch_uses_backend_auth_and_owner_checks(
    rest, test_user, monkeypatch,
):
    repository, requests = rest
    foreign = repository.create(test_user.id, {'url': PRODUCT})
    assert await invoke(PRICE, 'list') == {'items': []}
    for action in ('history', 'check'):
        assert await invoke(PRICE, action, watch_id=foreign['id']) == {
            'detail': '价格监控记录不存在',
        }
        assert requests[-1] == (f'{PRICE_PATH}/{foreign["id"]}/{action}', 404)
    monkeypatch.setitem(mcp_server._config, 'auth_token', None)
    assert 'error' in await invoke(PRICE, 'list')
    assert requests[-1] == (f'/api/tasks/{mcp_server._config["task_id"]}', 401)


async def test_competitor_scan_and_snapshots_over_rest(
    rest, test_store, tmp_path, monkeypatch,
):
    async def open_page(store, url):
        assert store.id == test_store.id
        if 'blocked-shop' in url:
            return FakePage('<html>安全验证 拖动滑块</html>', url=url), None
        return FakePage(url=url), None

    service = CompetitorService(
        store=SnapshotStore(tmp_path / 'competitors'),
        opener=open_page, settle_s=0, xhr_wait_s=0,
    )
    monkeypatch.setattr(competitor, '_service', service)
    observed = await service.add_shop(f'https://{SHOP_KEY}/search.htm')
    blocked = await service.add_shop(
        'https://blocked-shop.tmall.com/search.htm'
    )
    listed = await invoke(PEER, 'list')
    keys = {row['key'] for row in listed['items']}
    assert keys == {observed.key, blocked.key}
    scan = await invoke(
        PEER, 'scan', shop_key=observed.key, options={'max_pages': 1}
    )
    assert scan['ok'] is True
    assert scan['diff']['counts']['added'] == 1
    sid = scan['snapshot']['snapshot_id']
    snapshots = await invoke(PEER, 'snapshots', shop_key=observed.key)
    assert [row['snapshot_id'] for row in snapshots['items']] == [sid]
    snapshot = await invoke(
        PEER, 'snapshot', shop_key=observed.key, snapshot_id=sid
    )
    assert snapshot['items'][0]['item_id'] == '100000000001'
    diff = await invoke(
        PEER, 'diff', shop_key=observed.key, options={'target': sid}
    )
    assert diff == scan['diff']

    refused = await invoke(PEER, 'scan', shop_key=blocked.key)
    assert refused['kind'] == 'paused'
    assert refused['snapshot']['truncated'] is True
    still_paused = await invoke(PEER, 'scan', shop_key=blocked.key)
    assert still_paused['kind'] == 'paused'
    assert still_paused['pages'] == 0
    assert '人工' in still_paused['error']
