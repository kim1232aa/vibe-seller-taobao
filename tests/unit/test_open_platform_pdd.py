"""Pinduoduo client: exact JSON body, sign, OAuth, upload, publish."""

from datetime import UTC, datetime
import hashlib
import json

import pytest

from app.open_platform import credentials, pdd
from app.open_platform.base import (
    Credentials,
    GatewayError,
    PropValue,
    PublishPayload,
    Sku,
)

NOW = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
STAMP = str(int(NOW.timestamp()))
SECRET = 'pddsecret'
JSON_CT = 'application/json; charset=utf-8'


class FakeResponse:
    def __init__(self, body):
        self._body = body
        self.status_code = 200
        self.text = ''

    def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


class Recorder:
    def __init__(self, *bodies):
        self.bodies = list(bodies)
        self.calls = []

    async def request(self, method, url, **kwargs):
        self.calls.append({
            'method': method,
            'url': url,
            'data': kwargs.get('data'),
            'json': kwargs.get('json'),
            'files': kwargs.get('files'),
            'headers': kwargs.get('headers') or {},
        })
        return FakeResponse(self.bodies.pop(0) if self.bodies else {})


def creds(**kwargs):
    base = {
        'app_key': 'client123',
        'app_secret': SECRET,
        'access_token': 'token-abc',
    }
    base.update(kwargs)
    return Credentials(**base)


def expected_sign(params, secret=SECRET):
    body = ''.join(
        key + str(params[key])
        for key in sorted(params)
        if key != 'sign' and params[key] not in ('', None)
    )
    return (
        hashlib
        .md5((secret + body + secret).encode('utf-8'))
        .hexdigest()
        .upper()
    )


async def test_categories_posts_json_with_full_sorted_signature():
    recorder = Recorder({
        'goods_cats_get_response': {
            'goods_cats_list': [
                {
                    'cat_id': 5834,
                    'cat_name': '手机',
                    'level': 1,
                    'parent_cat_id': 0,
                }
            ]
        }
    })
    client = pdd.PddClient(creds(), recorder)
    nodes = await client.categories('0', now=NOW)

    call = recorder.calls[0]
    assert call['method'] == 'POST'
    assert call['url'] == 'https://gw-api.pinduoduo.com/api/router'
    assert call['headers']['Content-Type'] == JSON_CT
    assert call['data'] is None
    body = call['json']
    assert body == {
        'type': 'pdd.goods.cats.get',
        'client_id': 'client123',
        'timestamp': STAMP,
        'data_type': 'JSON',
        'version': 'V1',
        'access_token': 'token-abc',
        'parent_cat_id': '0',
        'sign': expected_sign(body),
    }
    assert [n.cat_id for n in nodes] == ['5834']
    assert nodes[0].name == '手机'


async def test_error_response_keeps_fields_verbatim():
    recorder = Recorder({
        'error_response': {
            'error_code': 10001,
            'error_msg': '公共参数错误:type',
            'sub_code': 'invalid_type',
        }
    })
    client = pdd.PddClient(creds(), recorder)
    with pytest.raises(GatewayError) as caught:
        await client.categories(now=NOW)
    error = caught.value
    assert error.code == '10001'
    assert error.sub_code == 'invalid_type'
    assert error.message == '公共参数错误:type'
    assert error.platform == 'pdd'


async def test_publish_converts_yuan_to_cents_and_maps_fields():
    recorder = Recorder({'goods_add_response': {'goods_id': 100000000001}})
    client = pdd.PddClient(creds(), recorder)
    payload = PublishPayload(
        title='测试商品',
        category_id='8464',
        price='80.00',
        stock=100,
        desc='测试内容',
        images=('https://example.com/1.jpg', 'https://example.com/2.jpg'),
        props=(PropValue('310', '5', name='品牌'),),
        skus=(
            Sku(
                props=(PropValue('310', '5'),),
                price='79.00',
                stock=20,
                outer_id='WIDGET-006',
            ),
        ),
    )
    result = await client.publish(payload, now=NOW)

    sent = recorder.calls[0]['json']
    assert sent['type'] == 'pdd.goods.add'
    assert sent['sign'] == expected_sign(sent)
    assert sent['goods_name'] == '测试商品'
    assert sent['cat_id'] == '8464'
    assert sent['goods_type'] == '1'
    # Money is cents, and every scalar is a string — the same value the
    # signature folded in.
    assert sent['price'] == '8000'
    assert json.loads(sent['carousel_gallery']) == [
        'https://example.com/1.jpg',
        'https://example.com/2.jpg',
    ]
    assert sent['image_url'] == 'https://example.com/1.jpg'
    assert json.loads(sent['detail_gallery']) == ['https://example.com/2.jpg']
    assert json.loads(sent['goods_properties']) == [{'ref_pid': 310, 'vid': 5}]
    sku = json.loads(sent['sku_list'])[0]
    assert sku['price'] == 7900
    assert sku['multi_price'] == 7900
    assert sku['quantity'] == 20
    assert sku['out_sku_sn'] == 'WIDGET-006'
    assert sku['spec_id_list'] == '[5]'
    assert result.item_id == '100000000001'
    assert list(result.unsupported) == []


async def test_publish_without_skus_sends_one_variant():
    recorder = Recorder({'goods_add_response': {'goods_id': 7}})
    client = pdd.PddClient(creds(), recorder)
    payload = PublishPayload('t', '1', '10.50', 7)
    await client.publish(payload, now=NOW)
    sent = recorder.calls[0]['json']
    assert sent['price'] == '1050'
    assert json.loads(sent['sku_list']) == [
        {
            'price': 1050,
            'multi_price': 1050,
            'quantity': 7,
            'is_onsale': 1,
            'limit_quantity': 999,
        }
    ]


async def test_publish_reports_unsupported_fields():
    recorder = Recorder({'goods_add_response': {'goods_id': 7}})
    client = pdd.PddClient(creds(), recorder)
    payload = PublishPayload(
        't',
        '1',
        '1.00',
        1,
        location_state='浙江',
        approve_status='onsale',
        extra={'video': 'x'},
    )
    result = await client.publish(payload, now=NOW)
    assert list(result.unsupported) == [
        'location',
        'approve_status',
        'video',
    ]
    assert 'location.state' not in recorder.calls[0]['json']


async def test_publish_rejects_fractional_cents():
    client = pdd.PddClient(creds(), Recorder())
    with pytest.raises(ValueError):
        await client.publish(PublishPayload('t', '1', '1.005', 1), now=NOW)


async def test_oauth_token_exchange_shape():
    recorder = Recorder({'access_token': 'new-token', 'expires_in': 86400})
    client = pdd.PddClient(creds(), recorder)
    body = await client.exchange_token('thecode', redirect_uri='https://x.y/cb')

    call = recorder.calls[0]
    assert call['url'] == 'https://open-api.pinduoduo.com/oauth/token'
    assert call['method'] == 'POST'
    assert call['data'] == {
        'client_id': 'client123',
        'client_secret': SECRET,
        'grant_type': 'authorization_code',
        'code': 'thecode',
        'redirect_uri': 'https://x.y/cb',
    }
    assert body['access_token'] == 'new-token'


async def test_oauth_refresh_shape():
    recorder = Recorder({'access_token': 'fresh'})
    client = pdd.PddClient(creds(), recorder)
    await client.refresh_token('refresh-1')
    assert recorder.calls[0]['data']['grant_type'] == 'refresh_token'
    assert recorder.calls[0]['data']['refresh_token'] == 'refresh-1'


async def test_upload_image_uses_multipart_and_returns_url():
    recorder = Recorder({
        'goods_image_upload_response': {'url': 'https://img/x.jpg'}
    })
    client = pdd.PddClient(creds(), recorder)
    url = await client.upload_image('a/b.jpg', b'\x89PNG', filename='b.jpg')

    call = recorder.calls[0]
    assert call['url'] == 'https://gw-upload.pinduoduo.com/api/upload'
    assert call['method'] == 'POST'
    assert call['files'] == {'file': ('b.jpg', b'\x89PNG')}
    signed = call['data']
    assert signed['type'] == 'pdd.goods.image.upload'
    assert signed['sign'] == expected_sign(signed)
    assert 'file' not in signed
    assert url == 'https://img/x.jpg'


async def test_specs_and_template_parse():
    recorder = Recorder(
        {
            'goods_spec_get_response': {
                'goods_spec_list': [
                    {
                        'parent_spec_id': 1216,
                        'parent_name': '尺寸',
                        'spec_id': 765,
                        'spec_name': '小号',
                    }
                ]
            }
        },
        {
            'goods_cat_template_get_response': {
                'properties': [{'id': 310, 'name': '品牌', 'required': True}]
            }
        },
    )
    client = pdd.PddClient(creds(), recorder)
    specs = await client.specs('8464', now=NOW)
    props = await client.props('8464', now=NOW)

    assert recorder.calls[0]['json']['type'] == 'pdd.goods.spec.get'
    assert specs[0].pid == '1216'
    assert specs[0].vid == '765'
    assert specs[0].is_sale is True
    assert props[0].pid == '310'
    assert props[0].is_required is True


async def test_missing_access_token_names_the_env_var():
    client = pdd.PddClient(creds(access_token=None), Recorder())
    with pytest.raises(GatewayError) as caught:
        await client.categories(now=NOW)
    assert caught.value.code == 'missing_access_token'
    assert '拼多多' in caught.value.message


async def test_signature_covers_nested_json_as_compact_string():
    recorder = Recorder({'goods_add_response': {'goods_id': 1}})
    client = pdd.PddClient(creds(), recorder)
    await client.publish(
        PublishPayload(
            't',
            '1',
            '1.00',
            1,
            skus=(Sku(props=(PropValue('1', '2'),), price='1.00', stock=1),),
        ),
        now=NOW,
    )
    sent = recorder.calls[0]['json']
    assert sent['sign'] == expected_sign(sent)
    # sku_list is serialised compactly so the signed value is unambiguous.
    assert json.loads(sent['sku_list'])[0]['quantity'] == 1


async def test_resolve_reads_env_then_settings_read_only(monkeypatch):
    monkeypatch.setenv('VIBE_PDD_CLIENT_ID', 'env-client')
    monkeypatch.setenv('VIBE_PDD_CLIENT_SECRET', 'env-secret')
    monkeypatch.delenv('VIBE_PDD_ACCESS_TOKEN', raising=False)

    class Rows:
        def all(self):
            return [('open_platform_pdd_access_token', 'stored-token')]

    class Db:
        async def execute(self, _statement):
            return Rows()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return False

    class Factory:
        def __call__(self):
            return Db()

    resolved = await credentials.resolve('pdd', Factory())
    assert resolved.app_key == 'env-client'
    assert resolved.access_token == 'stored-token'
    assert 'env-secret' not in repr(resolved)
    assert 'stored-token' not in repr(resolved)

    monkeypatch.delenv('VIBE_PDD_CLIENT_SECRET')
    try:
        await credentials.resolve('pdd', Factory())
    except credentials.CredentialError as error:
        assert 'VIBE_PDD_CLIENT_SECRET' in str(error)
    else:
        raise AssertionError('missing secret must raise')


pytestmark = pytest.mark.unit
