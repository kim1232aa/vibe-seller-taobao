"""Taobao TOP client: exact request shape, sign, parsing, errors."""

from datetime import datetime, timedelta, timezone
import hashlib

import pytest

from app.open_platform import taobao_top
from app.open_platform.base import (
    Credentials,
    GatewayError,
    PropOption,
    PropValue,
    PublishPayload,
    Sku,
)

GMT8 = timezone(timedelta(hours=8))
NOW = datetime(2021, 6, 7, 17, 34, 46, tzinfo=GMT8)
SECRET = 'topsecret'
FORM = 'application/x-www-form-urlencoded; charset=utf-8'
ROOT = 'https://gw.api.taobao.com/router/rest'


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
    """Takes httpx-shaped calls, replays canned bodies, records shape."""

    def __init__(self, *bodies):
        self.bodies = list(bodies)
        self.calls = []

    async def request(self, method, url, **kwargs):
        self.calls.append({
            'method': method,
            'url': url,
            'params': kwargs.get('params'),
            'data': kwargs.get('data'),
            'json': kwargs.get('json'),
            'files': kwargs.get('files'),
            'headers': kwargs.get('headers') or {},
        })
        body = self.bodies.pop(0) if self.bodies else {}
        return FakeResponse(body)


def creds(**kwargs):
    base = {'app_key': '12345678', 'app_secret': SECRET}
    if 'session' not in kwargs:
        base['session'] = 'session-token'
    base.update(kwargs)
    return Credentials(**base)


def signed_data(call):
    return dict(call['data'])


def expected_md5(params, secret):
    body = ''.join(
        key + params[key]
        for key in sorted(params)
        if key != 'sign' and params[key] not in ('', None)
    )
    return (
        hashlib
        .md5((secret + body + secret).encode('utf-8'))
        .hexdigest()
        .upper()
    )


async def test_categories_request_is_exact_and_signed():
    recorder = Recorder({
        'item_cats_get_response': {
            'item_cats': {
                'item_cat': [
                    {
                        'cid': 16,
                        'parent_cid': 0,
                        'name': '女装',
                        'is_parent': True,
                    },
                    {
                        'cid': 50000671,
                        'parent_cid': 16,
                        'name': 'T恤',
                        'is_parent': False,
                    },
                ]
            }
        }
    })
    client = taobao_top.TaobaoClient(creds(), recorder)
    nodes = await client.categories('16', now=NOW)

    call = recorder.calls[0]
    assert call['method'] == 'POST'
    assert call['url'] == ROOT
    assert call['headers']['Content-Type'] == FORM
    params = signed_data(call)
    assert params['method'] == 'taobao.itemcats.get'
    assert params['app_key'] == '12345678'
    assert params['parent_cid'] == '16'
    assert params['fields'] == taobao_top.CAT_FIELDS
    assert params['format'] == 'json'
    assert params['v'] == '2.0'
    assert params['sign_method'] == 'md5'
    assert params['timestamp'] == '2021-06-07 17:34:46'
    assert params['session'] == 'session-token'
    assert params['sign'] == expected_md5(params, SECRET)
    assert set(params) == {
        'method',
        'app_key',
        'parent_cid',
        'fields',
        'format',
        'v',
        'sign_method',
        'timestamp',
        'session',
        'sign',
    }

    assert [node.cat_id for node in nodes] == ['16', '50000671']
    assert nodes[0].is_leaf is False
    assert nodes[1].is_leaf is True
    assert nodes[1].parent_id == '16'


async def test_props_and_values_parse():
    recorder = Recorder(
        {
            'item_props_get_response': {
                'item_props': {
                    'item_prop': [
                        {
                            'pid': 20000,
                            'name': '品牌',
                            'must': True,
                            'is_sale_prop': False,
                        },
                        {
                            'pid': 1627207,
                            'name': '颜色',
                            'must': False,
                            'is_sale_prop': True,
                        },
                    ]
                }
            }
        },
        {
            'item_propvalues_get_response': {
                'prop_values': {
                    'prop_value': [
                        {
                            'cid': 50000671,
                            'pid': 1627207,
                            'prop_name': '颜色',
                            'vid': 28321,
                            'name': '红色',
                        }
                    ]
                }
            }
        },
    )
    client = taobao_top.TaobaoClient(creds(), recorder)
    props = await client.props('50000671', now=NOW)
    values = await client.prop_values('50000671', '1627207', now=NOW)

    first = recorder.calls[0]['data']
    assert first['method'] == 'taobao.itemprops.get'
    assert first['cid'] == '50000671'
    assert first['sign'] == expected_md5(first, SECRET)

    second = recorder.calls[1]['data']
    assert second['method'] == 'taobao.itempropvalues.get'
    assert second['pvs'] == '1627207'
    assert second['fields'] == taobao_top.VALUE_FIELDS
    assert second['sign'] == expected_md5(second, SECRET)

    assert [p.pid for p in props] == ['20000', '1627207']
    assert props[0].is_required is True
    assert props[1].is_sale is True
    assert values == [
        PropOption(
            pid='1627207',
            vid='28321',
            name='颜色',
            value='红色',
        )
    ]


async def test_publish_maps_documented_fields_only():
    recorder = Recorder({
        'item_add_response': {'item': {'num_iid': 100000000001}}
    })
    client = taobao_top.TaobaoClient(creds(), recorder)
    payload = PublishPayload(
        title='测试商品请不要拍',
        category_id='50000671',
        price='33.00',
        stock=999,
        desc='这是一个好商品',
        props=(PropValue(pid='20000', vid='105255'),),
        skus=(
            Sku(
                props=(PropValue(pid='1627207', vid='28321'),),
                price='33.00',
                stock=11,
                outer_id='WIDGET-006',
            ),
        ),
        images=('https://example.com/a.jpg',),
        location_state='浙江',
        location_city='杭州',
    )
    result = await client.publish(payload, now=NOW)

    params = recorder.calls[0]['data']
    assert params['method'] == 'taobao.item.add'
    assert params['type'] == 'fixed'
    assert params['stuff_status'] == 'new'
    assert params['cid'] == '50000671'
    assert params['num'] == '999'
    assert params['price'] == '33.00'
    assert params['props'] == '20000:105255'
    assert params['sku_properties'] == '1627207:28321'
    assert params['sku_prices'] == '33.00'
    assert params['sku_quantities'] == '11'
    assert params['sku_outer_ids'] == 'WIDGET-006'
    assert params['location.state'] == '浙江'
    assert params['sign'] == expected_md5(params, SECRET)
    # pic_path must live in the seller's image space, so the plain URL
    # is reported, not sent.
    assert 'pic_path' not in params
    assert 'image' not in params

    assert result.item_id == '100000000001'
    assert result.platform == 'taobao'
    assert list(result.unsupported) == ['images']
    assert result.request['title'] == '测试商品请不要拍'


async def test_publish_without_session_fails_before_network():
    recorder = Recorder()
    client = taobao_top.TaobaoClient(creds(session=None), recorder)
    with pytest.raises(GatewayError) as caught:
        await client.publish(PublishPayload('t', '1', '1', 1))
    assert caught.value.code == 'missing_session'
    assert 'session' in caught.value.message
    assert recorder.calls == []


async def test_error_response_is_raised_verbatim():
    recorder = Recorder({
        'error_response': {
            'code': 50,
            'msg': 'Remote service error',
            'sub_code': 'isv.invalid-parameter',
            'sub_msg': '非法参数',
        }
    })
    client = taobao_top.TaobaoClient(creds(), recorder)
    with pytest.raises(GatewayError) as caught:
        await client.categories('0', now=NOW)
    error = caught.value
    assert error.platform == 'taobao'
    assert error.code == '50'
    assert error.sub_code == 'isv.invalid-parameter'
    assert error.message == '非法参数'
    assert error.payload['msg'] == 'Remote service error'


async def test_non_json_body_becomes_gateway_error():
    recorder = Recorder(ValueError('bad json'))
    client = taobao_top.TaobaoClient(creds(), recorder)
    with pytest.raises(GatewayError):
        await client.categories('0', now=NOW)


async def test_publish_skips_reported_extras():
    recorder = Recorder({'item_add_response': {'item': {'num_iid': 1}}})
    client = taobao_top.TaobaoClient(creds(), recorder)
    payload = PublishPayload(
        't',
        '1',
        '9.90',
        5,
        skus=(Sku(price='9.90', stock=5),),
        extra={'postage_id': '23333333', 'video': 'x'},
    )
    result = await client.publish(payload, now=NOW)
    params = recorder.calls[0]['data']
    assert list(result.unsupported) == ['video']
    assert params['sku_prices'] == '9.90'
    assert params['sku_barcode'] == '0'


pytestmark = pytest.mark.unit
