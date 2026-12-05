"""Unit tests for Kuaishou passive capture and tolerant parsing (offline).

The KS response body shape is **unverified**, so these tests pin the tolerant
behaviour we promise (find the product node, keep the raw price, flag the
record, stop on a login/risk envelope) rather than a fixed field contract.
"""

from __future__ import annotations

import pytest

from app.taobao_collect import kuaishou_capture as ks, platforms
from app.taobao_collect.detail import DetailError
from app.taobao_collect.urls import ItemUrlError

pytestmark = pytest.mark.unit

KS_PAYLOAD = {
    'result': 1,
    'data': {
        'itemInfo': {
            'itemId': '16231231243212',
            'title': 'acme 快手测试商品',
            'price': 9900,
            'originalPrice': 19900,
            'imageUrls': ['https://u1-203.ecukwai.com/a.jpg'],
            'detailImageUrls': ['https://u1-203.ecukwai.com/d1.jpg'],
            'sales': 3420,
            'shopName': 'acme 小店',
            'shopId': '88888888',
            'skuList': [
                {'skuId': '88301123', 'price': 9900, 'stock': 250},
            ],
        },
    },
}


class _FakeResponse:
    def __init__(self, url: str, payload):
        self.url = url
        self._payload = payload

    async def json(self):
        return self._payload


class _FakePage:
    def __init__(self, html: str = '', *, ev=None, url: str = ''):
        self.url = url or (
            'https://app.kwaixiaodian.com/merchant/shop/detail'
            '?itemId=16231231243212'
        )
        self._html = html
        self._ev = ev
        self.handlers: dict[str, list] = {}

    def on(self, event, handler):
        self.handlers.setdefault(event, []).append(handler)

    def remove_listener(self, event, handler):
        self.handlers.get(event, []).remove(handler)

    def add_init_script(self, _js):
        return None

    def emit(self, response):
        for handler in self.handlers.get('response', []):
            handler(response)

    async def evaluate(self, _expr):
        return self._ev

    async def content(self):
        return self._html

    async def goto(self, url, **_kw):
        self.url = url


class TestKsUrls:
    def test_full_link_is_kept_verbatim(self):
        url = (
            'https://app.kwaixiaodian.com/merchant/shop/detail'
            '?itemId=16231231243212'
        )
        ref = ks.parse_kuaishou_item_url(url)
        assert ref.item_id == '16231231243212'
        assert ref.canonical_url == url
        assert ref.url_template_used is False

    def test_bare_id_flags_the_unverified_template(self):
        ref = ks.parse_kuaishou_item_url('16231231243212')
        assert ref.url_template_used is True
        assert '16231231243212' in ref.canonical_url

    def test_id_key_variants(self):
        for key in ('itemId', 'item_id', 'productId', 'kwaiItemId'):
            ref = ks.parse_kuaishou_item_url(
                f'https://app.kwaixiaodian.com/x?{key}=16231231243212'
            )
            assert ref.item_id == '16231231243212'

    @pytest.mark.parametrize(
        'text', ['', 'https://example.com/x?itemId=1', 'https://kwaixiaodian.com/x']
    )
    def test_unsupported_links_raise(self, text):
        with pytest.raises(ItemUrlError):
            ks.parse_kuaishou_item_url(text)

    def test_endpoint_markers(self):
        for marker in ks.KS_DETAIL_URL_MARKERS:
            assert ks.is_kuaishou_detail_url(
                f'https://app.kwaixiaodian.com{marker}?__NS_hxfalcon=x'
            )
        assert not ks.is_kuaishou_detail_url(
            'https://app.kwaixiaodian.com/rest/app/other'
        )


class TestKsParsing:
    def test_nested_product_node_is_found(self):
        out = platforms.parse_kuaishou_detail(
            '', '16231231243212', detail_payload=KS_PAYLOAD
        )
        assert out['platform'] == 'kuaishou'
        assert out['title'] == 'acme 快手测试商品'
        assert out['images'] == ['https://u1-203.ecukwai.com/a.jpg']
        assert out['desc']['images'] == ['https://u1-203.ecukwai.com/d1.jpg']
        assert out['sold'] == 3420
        assert out['shop_name'] == 'acme 小店'
        assert out['source'] == 'kuaishou_componentized'

    def test_price_unit_is_explicit_and_flagged(self):
        yuan = platforms.parse_kuaishou_detail('', detail_payload=KS_PAYLOAD)
        assert yuan['price'] == '9900'
        provenance = yuan['extension_info']['kuaishou_price']
        assert provenance == {
            'raw': '9900', 'unit_assumed': 'yuan', 'verified': False,
        }
        assert yuan['extension_info']['kuaishou_unverified'] is True
        fen = platforms.parse_kuaishou_detail(
            '', detail_payload=KS_PAYLOAD, price_unit='fen'
        )
        assert fen['price'] == '99'
        assert fen['extension_info']['kuaishou_price']['unit_assumed'] == 'fen'

    def test_sku_rows_are_extracted(self):
        out = platforms.parse_kuaishou_detail('', detail_payload=KS_PAYLOAD)
        assert out['skus'][0]['skuId'] == '88301123'
        assert out['skus'][0]['quantity'] == 250

    def test_sku_prop_tree_when_present(self):
        payload = {
            'result': 1,
            'data': {
                'title': 'acme', 'price': 10,
                'skuProps': [
                    {'propName': '颜色', 'values': [
                        {'valueId': '1', 'valueName': '黑色'},
                    ]},
                ],
                'skuList': [{'skuId': 's1', 'price': 10}],
            },
        }
        out = platforms.parse_kuaishou_detail('', detail_payload=payload)
        assert out['sku_props'][0]['name'] == '颜色'
        assert out['sale_props'][0]['values'] == ['黑色']

    def test_login_envelope_stops_for_a_human(self):
        with pytest.raises(DetailError) as exc:
            platforms.parse_kuaishou_detail('', detail_payload={'result': 109})
        assert '人工' in str(exc.value)
        assert '109' in str(exc.value)

    def test_other_failure_envelope_raises(self):
        with pytest.raises(DetailError) as exc:
            platforms.parse_kuaishou_detail(
                '', detail_payload={'result': 0, 'error_msg': '参数错误'}
            )
        assert '参数错误' in str(exc.value)

    def test_html_fallback(self):
        out = ks.parse_kuaishou_detail(
            '<html><head><title>acme 快手标题</title></head>'
            '<body><img src="https://u1-203.ecukwai.com/h.jpg"></body></html>'
        )
        assert out['title'] == 'acme 快手标题'
        assert out['source'] == 'kuaishou_html'

    def test_empty_html_is_rejected_by_the_guard(self):
        with pytest.raises(DetailError):
            platforms.parse_kuaishou_detail('<html></html>')


class TestKsCapture:
    async def test_only_detail_endpoints_are_captured(self):
        page = _FakePage()
        capture = ks.KuaishouDetailCapture().attach(page)
        page.emit(_FakeResponse(
            'https://app.kwaixiaodian.com'
            '/rest/app/kwaishop/product/c/detail/h5/componentized',
            KS_PAYLOAD,
        ))
        page.emit(_FakeResponse(
            'https://app.kwaixiaodian.com/rest/app/other', {'x': 1}
        ))
        best = await capture.wait(timeout_s=0.2)
        assert best is not None
        assert best['result'] == 1
        assert len(capture.payloads) == 1
        capture.detach()
        assert page.handlers['response'] == []

    async def test_best_payload_prefers_a_product_node(self):
        page = _FakePage()
        capture = ks.KuaishouDetailCapture().attach(page)
        url = (
            'https://app.kwaixiaodian.com'
            '/rest/app/kwaishop/product/c/snapshot/detail'
        )
        page.emit(_FakeResponse(url, {'result': 1, 'data': {}}))
        page.emit(_FakeResponse(url, KS_PAYLOAD))
        best = await capture.wait(timeout_s=0.2)
        assert best is not None
        assert 'itemInfo' in best['data']
        capture.detach()

    async def test_collect_uses_the_live_capture(self):
        page = _FakePage('<html>acme</html>')
        capture = ks.KuaishouDetailCapture().attach(page)
        page.emit(_FakeResponse(
            'https://app.kwaixiaodian.com'
            '/rest/app/kwaishop/product/c/detail/h5/componentized',
            KS_PAYLOAD,
        ))
        out = await ks.collect_kuaishou_detail(page, '16231231243212')
        assert out['title'] == 'acme 快手测试商品'
        assert out['extension_info']['kuaishou_unverified'] is True
        capture.detach()

    async def test_collect_accepts_static_html(self):
        out = await ks.collect_kuaishou_detail(
            '<html><head><title>acme</title></head><body>'
            '<img src="https://u1-203.ecukwai.com/z.jpg"></body></html>'
        )
        assert out['source'] == 'kuaishou_html'

    async def test_wait_without_listener_returns_none(self):
        capture = ks.KuaishouDetailCapture()
        assert await capture.wait(timeout_s=0.1) is None
