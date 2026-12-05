"""Offline contracts for the TOP read-only surface."""

from datetime import datetime
from types import SimpleNamespace

import pytest

from app.open_platform.base import Credentials, GatewayError
from app.open_platform.taobao_top import GMT8, TaobaoClient

pytestmark = pytest.mark.unit
NOW = datetime(2026, 12, 3, 9, 15, tzinfo=GMT8)


class Gateway:
    def __init__(self):
        self.requests = []

    async def request(self, method, url, **kwargs):
        self.requests.append((method, url, kwargs['data']))
        return SimpleNamespace(
            status_code=200,
            text='',
            json=lambda: {'items_onsale_get_response': {'total_results': 0}},
        )


@pytest.mark.parametrize(
    ('wrapper', 'method', 'params'),
    [
        (
            'trades_sold_get',
            'taobao.trades.sold.get',
            {
                'fields': 'tid,status,payment',
                'status': 'WAIT_SELLER_SEND_GOODS',
            },
        ),
        (
            'items_onsale_get',
            'taobao.items.onsale.get',
            {'fields': 'num_iid,title,num,price', 'q': 'widget-006'},
        ),
        (
            'items_listing_get',
            'taobao.items.listing.get',
            {'fields': 'num_iid,title', 'page_no': 2},
        ),
        (
            'item_get',
            'taobao.item.get',
            {'fields': 'num_iid,title,price', 'num_iid': '100000000001'},
        ),
    ],
)
async def test_read_wrappers_sign_the_requested_method(wrapper, method, params):
    gateway = Gateway()
    client = TaobaoClient(
        Credentials('acme-app', 'example-secret', session='example-session'),
        gateway,
    )
    result = await getattr(client, wrapper)(**params, now=NOW)
    assert result == {'items_onsale_get_response': {'total_results': 0}}
    verb, url, sent = gateway.requests[0]
    assert verb == 'POST'
    assert url == 'https://gw.api.taobao.com/router/rest'
    assert sent['method'] == method
    assert sent['session'] == 'example-session'
    assert len(sent['sign']) == 32
    for key, value in params.items():
        assert sent[key] == str(value)


@pytest.mark.parametrize(
    ('method', 'params'),
    [
        ('taobao.item.add', {'title': 'widget-006'}),
        ('taobao.items.onsale.get', {'method': 'taobao.item.add'}),
        ('taobao.items.onsale.get', {'session': 'another-session'}),
        ('taobao.items.onsale.get', {'page_size': 0}),
        ('taobao.items.onsale.get', {'page_no': True}),
        ('taobao.item.get', {}),
    ],
)
async def test_invalid_read_requests_never_reach_gateway(method, params):
    gateway = Gateway()
    client = TaobaoClient(
        Credentials('acme-app', 'example-secret', session='example-session'),
        gateway,
    )
    with pytest.raises(ValueError):
        await client.read_only(method, params)
    assert gateway.requests == []


async def test_seller_reads_require_session_before_network():
    gateway = Gateway()
    client = TaobaoClient(Credentials('acme-app', 'example-secret'), gateway)
    with pytest.raises(GatewayError) as caught:
        await client.items_onsale_get()
    assert caught.value.code == 'missing_session'
    assert gateway.requests == []
