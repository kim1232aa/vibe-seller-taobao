"""Douyin client: path-per-method calls, sign rules, token, publish."""

from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json

import pytest

from app.open_platform import douyin
from app.open_platform.base import (
    Credentials,
    GatewayError,
    PropValue,
    PublishPayload,
    Sku,
)

GMT8 = timezone(timedelta(hours=8))
NOW = datetime(2021, 6, 7, 17, 34, 46, tzinfo=GMT8)
SECRET = 'appsecret'
GW = 'https://openapi-fxg.jinritemai.com'
CT = 'application/x-www-form-urlencoded'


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
            'headers': kwargs.get('headers') or {},
        })
        return FakeResponse(self.bodies.pop(0) if self.bodies else {})


def creds(**kwargs):
    base = {
        'app_key': '7000001',
        'app_secret': SECRET,
        'access_token': 'tok-1',
    }
    base.update(kwargs)
    return Credentials(**base)


def expected_sign(params, secret=SECRET):
    body = ''.join(
        key + params[key]
        for key in sorted(params)
        if key not in ('access_token', 'sign_method', 'sign')
        and params[key] not in ('', None)
    )
    return (
        hashlib
        .md5((secret + body + secret).encode('utf-8'))
        .hexdigest()
        .lower()
    )


async def test_call_puts_method_in_path_and_signs_query_fields():
    recorder = Recorder({'code': 10000, 'data': [{'id': 1, 'name': '女装'}]})
    client = douyin.DouyinClient(creds(), recorder)
    nodes = await client.categories('0', now=NOW)

    call = recorder.calls[0]
    assert call['method'] == 'POST'
    assert call['url'] == f'{GW}/shop/getShopCategory'
    assert call['headers']['Content-Type'] == CT
    params = call['data']
    assert params['method'] == 'shop.getShopCategory'
    assert params['app_key'] == '7000001'
    assert params['access_token'] == 'tok-1'
    assert params['timestamp'] == '2021-06-07 17:34:46'
    assert params['v'] == '2'
    assert params['param_json'] == '{"id":"0"}'
    assert 'sign_method' not in params
    assert params['sign'] == expected_sign(params)
    assert [n.cat_id for n in nodes] == ['1']
    assert nodes[0].name == '女装'


async def test_error_body_is_raised_verbatim():
    recorder = Recorder({
        'code': 40003,
        'sub_code': 'isv.parameter-invalid',
        'sub_msg': '认证失败, 确保app_key, method, param_json 等参数不为空',
        'message': '参数错误',
    })
    client = douyin.DouyinClient(creds(), recorder)
    with pytest.raises(GatewayError) as caught:
        await client.props('20219', now=NOW)
    error = caught.value
    assert error.code == '40003'
    assert error.sub_code == 'isv.parameter-invalid'
    assert error.message.startswith('认证失败')
    assert error.platform == 'douyin'


async def test_token_create_omits_access_token_and_signs():
    recorder = Recorder({
        'code': 10000,
        'data': {
            'access_token': 'at-new',
            'refresh_token': 'rt-new',
            'expires_in': 604800,
        },
    })
    client = douyin.DouyinClient(creds(access_token=None), recorder)
    data = await client.create_token(code='authcode', now=NOW)

    params = recorder.calls[0]['data']
    assert recorder.calls[0]['url'] == f'{GW}/token/create'
    assert params['method'] == 'token.create'
    assert 'access_token' not in params
    assert json.loads(params['param_json']) == {
        'code': 'authcode',
        'grant_type': 'authorization_code',
    }
    assert params['sign'] == expected_sign(params)
    assert data['access_token'] == 'at-new'


async def test_token_create_self_grant_sends_shop_id():
    recorder = Recorder({'code': 10000, 'data': {'access_token': 'x'}})
    client = douyin.DouyinClient(creds(access_token=None), recorder)
    await client.create_token(shop_id='123', now=NOW)
    sent = json.loads(recorder.calls[0]['data']['param_json'])
    assert sent == {
        'code': '',
        'grant_type': 'authorization_self',
        'shop_id': '123',
    }


async def test_publish_maps_documented_fields():
    recorder = Recorder({
        'code': 10000,
        'data': {'product_id': 3600000000000000000},
    })
    client = douyin.DouyinClient(creds(), recorder)
    payload = PublishPayload(
        title='测试商品',
        category_id='20219',
        price='33.00',
        stock=11,
        images=('https://example.com/a.jpg', 'https://example.com/b.jpg'),
        desc='这是一个好商品',
        props=(PropValue('1687', '0', name='无品牌'),),
        extra={'freight_id': '0'},
    )
    result = await client.publish(payload, now=NOW)

    call = recorder.calls[0]
    assert call['url'] == f'{GW}/product/addV2'
    params = call['data']
    assert params['method'] == 'product.addV2'
    assert params['sign'] == expected_sign(params)
    biz = json.loads(params['param_json'])
    assert biz['name'] == '测试商品'
    assert biz['category_leaf_id'] == '20219'
    assert biz['price'] == 3300
    assert biz['stock_num'] == 11
    assert biz['product_type'] == 0
    assert biz['pay_type'] == 1
    assert biz['reduce_type'] == 1
    assert biz['freight_id'] == '0'
    assert biz['pic'] == ('https://example.com/a.jpg|https://example.com/b.jpg')
    assert biz['description'] == (
        'https://example.com/a.jpg|https://example.com/b.jpg'
    )
    assert json.loads(biz['product_format_new']) == {
        '1687': [{'diy_type': 0, 'name': '无品牌', 'value': 0}]
    }
    assert result.item_id == '3600000000000000000'
    assert list(result.unsupported) == []
    assert result.warnings


async def test_publish_reports_variants_and_missing_freight():
    recorder = Recorder({'code': 10000, 'data': {'product_id': 1}})
    client = douyin.DouyinClient(creds(), recorder)
    payload = PublishPayload(
        't',
        '1',
        '1.00',
        1,
        skus=(Sku(price='1.00', stock=1),),
        location_state='浙江',
    )
    result = await client.publish(payload, now=NOW)
    assert 'skus' in result.unsupported
    assert 'location' in result.unsupported
    assert 'freight_id' in result.unsupported
    sent = json.loads(recorder.calls[0]['data']['param_json'])
    assert 'spec_prices_v2' not in sent
    assert 'location.state' not in sent


async def test_publish_requires_access_token():
    recorder = Recorder()
    client = douyin.DouyinClient(creds(access_token=None), recorder)
    with pytest.raises(GatewayError) as caught:
        await client.publish(PublishPayload('t', '1', '1', 1), now=NOW)
    assert caught.value.code == 'missing_access_token'
    assert recorder.calls == []


async def test_props_flatten_options():
    recorder = Recorder({
        'code': 10000,
        'data': [
            {
                'property_id': 1687,
                'property_name': '品牌',
                'required': 1,
                'options': [{'id': 0, 'name': '无品牌'}],
            }
        ],
    })
    client = douyin.DouyinClient(creds(), recorder)
    options = await client.props('20219', now=NOW)
    assert options[0].pid == '1687'
    assert options[0].is_required is True
    assert options[1].vid == '0'
    assert options[1].value == '无品牌'


async def test_upload_image_sends_url_not_bytes():
    recorder = Recorder({
        'code': 10000,
        'data': {'material_id': 'm1', 'byte_url': 'u'},
    })
    client = douyin.DouyinClient(creds(), recorder)
    data = await client.upload_image(
        'https://example.com/a.jpg',
        material_name='a.jpg',
        folder_id='f1',
        now=NOW,
    )
    call = recorder.calls[0]
    assert call['url'] == f'{GW}/material/uploadImageSync'
    sent = json.loads(call['data']['param_json'])
    assert sent == {
        'url': 'https://example.com/a.jpg',
        'material_name': 'a.jpg',
        'folder_id': 'f1',
    }
    assert data['material_id'] == 'm1'


async def test_hmac_sha256_mode_is_declared_and_signed():
    recorder = Recorder({'code': 10000, 'data': []})
    client = douyin.DouyinClient(creds(), recorder, sign_method='hmac-sha256')
    await client.categories(now=NOW)
    params = recorder.calls[0]['data']
    assert params['sign_method'] == 'hmac-sha256'
    body = ''.join(
        key + params[key]
        for key in sorted(params)
        if key not in ('access_token', 'sign_method', 'sign')
    )
    expected = (
        hmac
        .new(SECRET.encode(), body.encode(), hashlib.sha256)
        .hexdigest()
        .lower()
    )
    assert params['sign'] == expected
    # The declared method must not feed the digest.
    without = {k: v for k, v in params.items() if k != 'sign_method'}
    assert without['sign'] == expected


pytestmark = pytest.mark.unit
