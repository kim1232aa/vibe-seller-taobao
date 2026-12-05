"""Exercise encrypted credentials and read-only routes without sockets."""

from types import SimpleNamespace
from urllib.parse import parse_qs

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
import pytest

from app.auth import get_current_user
from app.open_platform import settings
from app.routers import open_platform

pytestmark = pytest.mark.unit
CREDS = {
    'app_key': 'acme-app-key',
    'app_secret': 'example-app-secret',
    'session_key': 'example-session-key',
}


@pytest.fixture
def harness(tmp_path, monkeypatch):
    path = tmp_path / 'open-platform.json'
    monkeypatch.setattr(settings, 'CONFIG_PATH', path)
    role = {'value': 'admin'}
    calls = []
    reply = {'body': {'items_onsale_get_response': {'total_results': 0}}}

    def respond(request):
        calls.append(request)
        return httpx.Response(200, json=reply['body'])

    app = FastAPI()
    app.include_router(open_platform.router)
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id='example-user', role=role['value']
    )

    async def transport():
        client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        try:
            yield client
        finally:
            await client.aclose()

    app.dependency_overrides[open_platform.get_transport] = transport
    with TestClient(app) as client:
        yield client, path, role, calls, reply


def test_credentials_are_encrypted_and_all_responses_are_masked(harness):
    client, path, _role, _calls, _reply = harness
    result = client.put('/api/open-platform/config/taobao', json=CREDS)
    assert result.status_code == 200
    assert result.json()['configured'] is True
    stored = path.read_text(encoding='utf-8')
    for value in CREDS.values():
        assert value not in stored
        assert value not in result.text
    view = client.get('/api/open-platform/config').json()['platforms'][0]
    assert view['fields']['app_secret']['masked'].endswith('cret')
    assert '仅天猫/企业店可用' in view['notice']

    echo = {key: data['masked'] for key, data in view['fields'].items()}
    echo['session_key'] = ''
    again = client.put('/api/open-platform/config/taobao', json=echo)
    assert again.status_code == 200
    credentials = settings.get_credentials('taobao')
    assert credentials.app_key == CREDS['app_key']
    assert credentials.app_secret == CREDS['app_secret']
    assert credentials.session == CREDS['session_key']
    backups = list(path.parent.glob('open-platform.json.*.bak'))
    assert len(backups) == 1
    assert backups[0].read_text(encoding='utf-8') == stored


def test_mask_without_secret_and_unknown_fields_are_refused(harness):
    client, path, _role, _calls, _reply = harness
    for body in (
        {'app_secret': '••••cret'},
        {'gateway': 'https://example.com'},
    ):
        res = client.put('/api/open-platform/config/taobao', json=body)
        assert res.status_code == 400
    assert not path.exists()


def test_corrupt_ciphertext_is_not_silently_replaced(harness):
    client, path, _role, _calls, _reply = harness
    path.write_text('{"version":1,"ciphertext":"invalid"}', encoding='utf-8')
    before = path.read_bytes()
    result = client.put('/api/open-platform/config/taobao', json=CREDS)
    assert result.status_code == 400
    assert path.read_bytes() == before


def test_clear_is_explicit_and_other_platforms_stay_configured(harness):
    client, _path, _role, _calls, _reply = harness
    client.put('/api/open-platform/config/taobao', json=CREDS)
    pdd = client.put(
        '/api/open-platform/config/pdd',
        json={
            'app_key': 'acme-pdd',
            'app_secret': 'example-pdd-secret',
            'access_token': 'example-pdd-token',
        },
    )
    assert pdd.json()['configured'] is True
    clear = client.put(
        '/api/open-platform/config/taobao',
        json={
            'clear_fields': ['session_key'],
        },
    )
    assert clear.json()['configured'] is False
    assert clear.json()['fields']['app_secret']['set'] is True
    assert (
        client.get('/api/open-platform/config').json()['platforms'][1][
            'configured'
        ]
        is True
    )


def test_connectivity_probes_a_real_seller_read_and_annotates_unverified(
    harness,
):
    client, _path, _role, calls, _reply = harness
    client.put('/api/open-platform/config/taobao', json=CREDS)
    result = client.post('/api/open-platform/taobao/test')
    assert result.status_code == 200
    data = result.json()
    assert data['ok'] is True
    assert data['method'] == 'taobao.items.onsale.get'
    assert any('未验证' in warning for warning in data['warnings'])
    sent = parse_qs(calls[0].content.decode())
    assert sent['method'] == ['taobao.items.onsale.get']
    assert sent['page_size'] == ['1']
    assert sent['session'] == [CREDS['session_key']]


def test_gateway_errors_and_results_cannot_echo_credentials(harness):
    client, _path, _role, _calls, reply = harness
    client.put('/api/open-platform/config/taobao', json=CREDS)
    reply['body'] = {
        'error_response': {
            'code': 27,
            'sub_msg': 'invalid ' + CREDS['session_key'],
            'session': CREDS['session_key'],
        }
    }
    result = client.post('/api/open-platform/taobao/test')
    assert result.status_code == 502
    assert 'invalid' in result.json()['detail']['message']
    assert CREDS['session_key'] not in result.text
    reply['body'] = {
        'item_get_response': {
            'item': {'title': CREDS['app_secret'], 'num_iid': 100000000001},
            'session': CREDS['session_key'],
            CREDS['app_key']: 'unexpected credential echoed as a key',
        }
    }
    result = client.post(
        '/api/open-platform/taobao/read',
        json={
            'method': 'taobao.item.get',
            'params': {'num_iid': '100000000001'},
        },
    )
    assert result.status_code == 200
    for value in CREDS.values():
        assert value not in result.text


@pytest.mark.parametrize('payload', [{}, {'error_response': 'invalid'}])
def test_unknown_success_shape_is_not_connectivity_success(harness, payload):
    client, _path, _role, _calls, reply = harness
    client.put('/api/open-platform/config/taobao', json=CREDS)
    reply['body'] = payload
    result = client.post('/api/open-platform/taobao/test')
    assert result.status_code == 502
    assert result.json()['detail']['code'] == 'invalid_response'


def test_member_cannot_configure_probe_or_query(harness):
    client, _path, role, calls, _reply = harness
    role['value'] = 'member'
    assert (
        client.put('/api/open-platform/config/taobao', json=CREDS).status_code
        == 403
    )
    assert client.post('/api/open-platform/taobao/test').status_code == 403
    assert (
        client.post(
            '/api/open-platform/taobao/read',
            json={
                'method': 'taobao.items.onsale.get',
                'params': {},
            },
        ).status_code
        == 403
    )
    assert calls == []


@pytest.mark.parametrize(
    'platform,method,param',
    [
        ('pdd', 'pdd.goods.cats.get', {'parent_cat_id': '0'}),
        ('douyin', 'shop.getShopCategory', {'parent_id': '0'}),
    ],
)
def test_other_platforms_use_existing_signed_readers(
    harness, platform, method, param
):
    client, _path, _role, calls, reply = harness
    client.put(
        f'/api/open-platform/config/{platform}',
        json={
            'app_key': 'acme-app',
            'app_secret': 'example-secret',
            'access_token': 'example-token',
        },
    )
    reply['body'] = (
        {'goods_cats_get_response': {'goods_cats_list': []}}
        if platform == 'pdd'
        else {'code': 10000, 'data': []}
    )
    result = client.post(
        f'/api/open-platform/{platform}/read',
        json={
            'method': method,
            'params': param,
        },
    )
    assert result.status_code == 200
    assert result.json()['data'] == []
    assert len(calls) == 1
    assert b'example-token' in calls[0].content


@pytest.mark.parametrize(
    'method,params',
    [
        ('taobao.item.add', {'title': 'widget-006'}),
        ('taobao.items.onsale.get', {'method': 'taobao.item.add'}),
        ('taobao.items.onsale.get', {'app_key': 'acme-other'}),
    ],
)
def test_write_methods_and_signing_overrides_never_reach_network(
    harness, method, params
):
    client, _path, _role, calls, _reply = harness
    client.put('/api/open-platform/config/taobao', json=CREDS)
    res = client.post(
        '/api/open-platform/taobao/read',
        json={
            'method': method,
            'params': params,
        },
    )
    assert res.status_code == 400
    assert calls == []


@pytest.mark.parametrize(
    'method,params,payload,expected',
    [
        (
            'taobao.itemcats.get',
            {'parent_cid': '0'},
            {
                'item_cats_get_response': {
                    'item_cats': {
                        'item_cat': [
                            {
                                'cid': 123,
                                'parent_cid': 0,
                                'name': 'acme',
                                'is_parent': False,
                            },
                        ]
                    }
                }
            },
            [
                {
                    'cat_id': '123',
                    'name': 'acme',
                    'parent_id': '0',
                    'is_leaf': True,
                }
            ],
        ),
        (
            'taobao.itemprops.get',
            {'cid': '123'},
            {
                'item_props_get_response': {
                    'item_props': {
                        'item_prop': [
                            {
                                'pid': 456,
                                'name': 'acme',
                                'must': True,
                                'is_sale_prop': False,
                            },
                        ]
                    }
                }
            },
            [
                {
                    'pid': '456',
                    'name': 'acme',
                    'vid': None,
                    'value': None,
                    'is_sale': False,
                    'is_required': True,
                }
            ],
        ),
    ],
)
def test_top_category_readers_recognize_documented_response_wrappers(
    harness, method, params, payload, expected
):
    client, _path, _role, _calls, reply = harness
    client.put('/api/open-platform/config/taobao', json=CREDS)
    reply['body'] = payload
    res = client.post(
        '/api/open-platform/taobao/read',
        json={
            'method': method,
            'params': params,
        },
    )
    assert res.status_code == 200
    assert res.json()['data'] == expected
