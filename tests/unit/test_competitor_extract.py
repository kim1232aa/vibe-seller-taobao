"""Unit tests for passive shop-list extraction and challenge detection."""

from __future__ import annotations

import pytest

from app.competitor.extract import (
    SHOP_ITEMS_DOM_JS,
    ShopListCapture,
    detect_challenge,
    item_from_row,
    items_from_dom,
    items_from_payload,
    merge_items,
)
from app.competitor.snapshot import ShopItem

pytestmark = pytest.mark.unit


class _FakeResponse:
    def __init__(self, url: str, payload):
        self.url = url
        self._payload = payload

    async def json(self):
        return self._payload


class _FakePage:
    def __init__(self):
        self.handlers: dict[str, list] = {}
        self.url = 'https://shop123456.taobao.com/search.htm'

    def on(self, event, handler):
        self.handlers.setdefault(event, []).append(handler)

    def remove_listener(self, event, handler):
        self.handlers.get(event, []).remove(handler)

    def emit(self, response):
        for handler in self.handlers.get('response', []):
            handler(response)


class TestDetectChallenge:
    @pytest.mark.parametrize(
        'text',
        [
            'https://h5api.m.taobao.com/h5/mtop.x/1.0/_____tmd_____/punish',
            '<html>安全验证</html>',
            '<html>请拖动滑块完成验证</html>',
            'https://login.taobao.com/member/login.jhtml',
            '<html>x5secdata=abc</html>',
        ],
    )
    def test_markers_are_detected(self, text):
        assert detect_challenge(url=text, html=text) is not None

    def test_clean_page_is_not_a_challenge(self):
        assert detect_challenge(
            url='https://shop123456.taobao.com/search.htm',
            html='<html>所有宝贝 acme widget-006</html>',
        ) is None

    def test_mtop_risk_ret_is_detected(self):
        payload = {'ret': ['FAIL_SYS_USER_VALIDATE::需要验证']}
        assert detect_challenge(payload=payload) is not None

    def test_normal_mtop_ret_is_not_a_challenge(self):
        assert detect_challenge(payload={'ret': ['SUCCESS::调用成功']}) is None


class TestItemRows:
    def test_row_maps_public_fields_only(self):
        row = {
            'itemId': '100000000001', 'title': 'acme widget-006',
            'price': '129.00', 'vagueSellCount': '月销 200+',
            'pic': '//img.alicdn.com/a.jpg',
            'url': 'https://item.taobao.com/item.htm?id=100000000001',
            'upShelfTime': '2026-11-20',
        }
        item = item_from_row(row, source='page_xhr')
        assert item is not None
        assert item.item_id == '100000000001'
        assert item.image == 'https://img.alicdn.com/a.jpg'
        assert item.sold_text == '月销 200+'
        assert item.sold is None
        assert item.listed_at == '2026-11-20'
        assert item.extra == {'source': 'page_xhr'}

    def test_non_numeric_id_is_rejected(self):
        assert item_from_row({'id': 'abc', 'title': 'x'}, source='dom') is None

    def test_numeric_sold_is_parsed(self):
        item = item_from_row(
            {'id': '100000000001', 'title': 'x', 'sold': 200}, source='dom'
        )
        assert item is not None and item.sold == 200

    def test_nested_unverified_payload_shape_is_walked(self):
        payload = {
            'data': {
                'mods': {
                    'list': {
                        'data': {
                            'items': [
                                {'itemId': '1', 'title': 'acme a',
                                 'priceWap': '10.00'},
                                {'itemId': '2', 'title': 'acme b',
                                 'priceWap': '20.00'},
                            ],
                        },
                    },
                },
            },
        }
        items = items_from_payload(payload)
        assert {i.item_id for i in items} == {'1', '2'}

    def test_payload_without_titles_yields_nothing(self):
        assert items_from_payload({'data': [{'id': '1'}]}) == []

    def test_merge_keeps_the_richest_fields(self):
        thin = ShopItem(item_id='1', title=None, price='10.00')
        rich = ShopItem(item_id='1', title='acme', price=None, image='u')
        merged = merge_items([thin], [rich])
        assert len(merged) == 1
        assert merged[0].title == 'acme'
        assert merged[0].price == '10.00'
        assert merged[0].image == 'u'

    def test_dom_rows_are_normalized(self):
        rows = [
            {'item_id': '100000000001', 'title': 'acme', 'price': '¥129.00',
             'sold_text': '月销 200+', 'image': '//img.alicdn.com/a.jpg'},
            {'item_id': 'bad'},
            'not-a-row',
        ]
        items = items_from_dom(rows)
        assert len(items) == 1
        assert items[0].extra['source'] == 'dom'

    def test_dom_script_targets_item_links(self):
        assert 'item.htm' in SHOP_ITEMS_DOM_JS
        assert 'detail.tmall.com' in SHOP_ITEMS_DOM_JS
        assert '月销' in SHOP_ITEMS_DOM_JS


class TestShopListCapture:
    async def test_captures_only_shop_hosts(self):
        page = _FakePage()
        capture = ShopListCapture().attach(page)
        page.emit(_FakeResponse(
            'https://shop123456.taobao.com/i/asynSearch.htm',
            {'data': {'items': [{'itemId': '1', 'title': 'acme'}]}},
        ))
        page.emit(_FakeResponse(
            'https://example.com/other', {'items': [{'itemId': '2', 'title': 'x'}]}
        ))
        await capture.wait(timeout_s=0.1)
        assert len(capture.payloads) == 1
        assert [i.item_id for i in capture.items()] == ['1']
        capture.detach()
        assert page.handlers['response'] == []

    async def test_challenge_in_payload_is_reported(self):
        page = _FakePage()
        capture = ShopListCapture().attach(page)
        page.emit(_FakeResponse(
            'https://shop123456.taobao.com/x', {'ret': ['RGV587_ERROR::x']}
        ))
        await capture.wait(timeout_s=0.1)
        assert capture.challenge() is not None
        capture.detach()

    async def test_wait_returns_without_listener(self):
        capture = ShopListCapture()
        await capture.wait(timeout_s=0.1)
        assert capture.payloads == []
        assert capture.items() == []

    async def test_list_payload_is_wrapped(self):
        page = _FakePage()
        capture = ShopListCapture().attach(page)
        page.emit(_FakeResponse(
            'https://shop123456.taobao.com/x',
            [{'itemId': '1', 'title': 'acme'}],
        ))
        await capture.wait(timeout_s=0.1)
        assert [i.item_id for i in capture.items()] == ['1']
        capture.detach()
