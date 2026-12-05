"""Unit tests for JD passive capture and both ware-VO generations (offline)."""

from __future__ import annotations

import pytest

from app.taobao_collect import jd_capture, platforms
from app.taobao_collect.detail import DetailError
from app.taobao_collect.urls import ItemUrlError

pytestmark = pytest.mark.unit

WARE_2026 = {
    'skuHeadVO': {
        'skuTitle': 'acme widget-006 测试商品', 'skuId': '100000000001',
        'subTitle': 'acme 卖点',
    },
    'price': {'p': '499.00', 'op': '769.00', 'm': '799.00'},
    'itemShopInfo': {'shopId': 1000348081, 'shopName': 'acme 旗舰店'},
    'mainImageVO': {
        'carouselArea': [
            {'imageUrl': 'jfs/t1/a.jpg'},
            {'bigUrl': '//img14.360buyimg.com/n1/jfs/t1/b.jpg'},
        ],
    },
    'colorSizeVO': {
        'colorSizeList': [
            {
                'name': '颜色',
                'buttons': [
                    {'skuId': '100000000002', 'text': '黑色',
                     'fullImageUrl': 'jfs/t1/c.jpg'},
                    {'skuId': '100000000003', 'text': '白色'},
                ],
            },
        ],
    },
    'productAttributeVO': {
        'attributes': [
            {'labelName': '品牌', 'labelValue': 'acme'},
            {'labelName': '产地', 'labelValue': '中国大陆'},
        ],
    },
    'stockVO': {'stockStateName': '有货'},
    'crumbInfoVO': {'crumbs': [{'text': '数码'}, {'text': '存储'}]},
}
WARE_2023 = {
    'price': {'id': '100000000001', 'p': '499.00', 'op': '769.00', 'm': '799.00'},
    'wareInfo': {
        'wareId': '100000000001', 'wname': 'acme 旧版商品',
        'brandId': '755198', 'category': '670;677;11303',
        'shopId': '1000348081', 'venderId': '1000348081',
        'imageurl': 'jfs/t1/old.jpg',
        'wareInfoMap': {
            'main_sku_id': '999',
            'sale_attributes': (
                '[{"skuId":"100000000002","name":"黑色",'
                '"price":"499.00","stock":5}]'
            ),
        },
    },
    'shopInfo': {'shop': {'shopId': 1000348081, 'name': 'acme 老店'}},
    'stockInfo': {'stockState': 33, 'isStock': True},
}


class _FakeResponse:
    def __init__(self, url: str, payload):
        self.url = url
        self._payload = payload

    async def json(self):
        return self._payload


class _FakePage:
    def __init__(self, html: str = '', *, ev=None, url: str = ''):
        self.url = url or 'https://item.jd.com/100000000001.html'
        self._html = html
        self._ev = ev
        self.handlers: dict[str, list] = {}
        self.visited: list[str] = []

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
        self.visited.append(url)
        self.url = url


class TestJdUrls:
    @pytest.mark.parametrize(
        'text',
        [
            'https://item.jd.com/100000000001.html',
            'https://item.m.jd.com/product/100000000001.html',
            'https://npcitem.jd.hk/100000000001.html',
            'https://item.jd.com/100000000001.html?x=1',
            '100000000001',
        ],
    )
    def test_supported_links(self, text):
        ref = jd_capture.parse_jd_item_url(text)
        assert ref.sku_id == '100000000001'
        assert ref.canonical_url == 'https://item.jd.com/100000000001.html'

    def test_sku_from_query(self):
        ref = jd_capture.parse_jd_item_url(
            'https://item.jd.com/product.html?skuId=100000000009'
        )
        assert ref.sku_id == '100000000009'

    @pytest.mark.parametrize(
        'text',
        ['', 'https://example.com/100000000001.html',
         'https://item.jd.com/about.html'],
    )
    def test_unsupported_links_raise(self, text):
        with pytest.raises(ItemUrlError):
            jd_capture.parse_jd_item_url(text)

    def test_function_id_markers(self):
        base = 'https://api.m.jd.com/?body=x&functionId='
        assert jd_capture.is_jd_detail_url(base + 'pc_detailpage_wareBusiness')
        assert jd_capture.is_jd_desc_url(base + 'pc_description_channel')
        assert jd_capture.is_jd_comment_url(base + 'getLegoWareDetailComment')
        assert not jd_capture.is_jd_capture_url(base + 'pc_search_searchWare')
        assert jd_capture.jd_function_id(base + 'wareBusiness') == 'wareBusiness'


class TestJdImages:
    @pytest.mark.parametrize(
        ('raw', 'expected'),
        [
            ('jfs/t1/a.jpg', 'https://img14.360buyimg.com/n1/jfs/t1/a.jpg'),
            ('//img14.360buyimg.com/n1/jfs/t1/a.jpg',
             'https://img14.360buyimg.com/n1/jfs/t1/a.jpg'),
            ('https://img14.360buyimg.com/n1/jfs/t1/a.jpg',
             'https://img14.360buyimg.com/n1/jfs/t1/a.jpg'),
            ('data:image/png;base64,xx', ''),
            (None, ''),
        ],
    )
    def test_normalization(self, raw, expected):
        assert jd_capture.jd_image_url(raw) == expected


class TestParseJd2026:
    def test_core_fields(self):
        out = platforms.parse_jd_detail(
            '', '100000000001', ware_payload=WARE_2026
        )
        assert out['platform'] == 'jd'
        assert out['title'] == 'acme widget-006 测试商品'
        assert out['price'] == '499.00'
        assert out['origin_price'] == '769.00'
        assert out['shop_name'] == 'acme 旗舰店'
        assert out['shop_id'] == '1000348081'
        assert out['stock_text'] == '有货'
        assert out['on_sale'] is True
        assert out['category_name'] == '存储'
        assert out['category_path'] == ['数码', '存储']
        assert out['source'] == 'jd_ware_vo_2026'

    def test_images_and_manifest(self):
        out = platforms.parse_jd_detail('', ware_payload=WARE_2026)
        assert out['images'] == [
            'https://img14.360buyimg.com/n1/jfs/t1/a.jpg',
            'https://img14.360buyimg.com/n1/jfs/t1/b.jpg',
        ]
        assert out['image_list_sources'] == {'images': 'carouselArea'}

    def test_sku_tree(self):
        out = platforms.parse_jd_detail('', ware_payload=WARE_2026)
        assert len(out['skus']) == 2
        assert out['skus'][0]['skuId'] == '100000000002'
        assert out['sku_props'][0]['name'] == '颜色'
        assert out['sku_props'][0]['values'][0]['image'] == (
            'https://img14.360buyimg.com/n1/jfs/t1/c.jpg'
        )
        assert out['sale_props'][0]['values'] == ['黑色', '白色']

    def test_attributes_become_props_and_brand(self):
        out = platforms.parse_jd_detail('', ware_payload=WARE_2026)
        assert out['props']
        assert out['extension_info']['brand_name'] == 'acme'

    def test_out_of_stock(self):
        payload = {**WARE_2026, 'stockVO': {'stockStateName': '无货'}}
        out = platforms.parse_jd_detail('', ware_payload=payload)
        assert out['on_sale'] is False


class TestParseJd2023:
    def test_legacy_fields_and_source(self):
        out = platforms.parse_jd_detail('', ware_payload=WARE_2023)
        assert out['source'] == 'jd_ware_vo_2023'
        assert out['title'] == 'acme 旧版商品'
        assert out['category_id'] == '11303'
        assert out['root_category_id'] == '670'
        assert out['brand_value_id'] == '755198'
        assert out['shop_name'] == 'acme 老店'
        assert out['spu_id'] == '999'
        assert out['on_sale'] is True
        assert out['images'] == ['https://img14.360buyimg.com/n1/jfs/t1/old.jpg']

    def test_sale_attributes_skus(self):
        out = platforms.parse_jd_detail('', ware_payload=WARE_2023)
        assert out['skus'] == [{
            'skuId': '100000000002', 'propPath': None,
            'spec_names': '黑色', 'price': '499.00', 'quantity': 5,
        }]

    def test_malformed_sale_attributes_is_tolerated(self):
        payload = {
            **WARE_2023,
            'wareInfo': {
                **WARE_2023['wareInfo'],
                'wareInfoMap': {'sale_attributes': 'not json'},
            },
        }
        out = platforms.parse_jd_detail('', ware_payload=payload)
        assert out['skus'] == []


class TestDescAndComments:
    def test_description_html_images_merge(self):
        desc = {
            'data': {
                'content': (
                    '<div><img src="//img14.360buyimg.com/n1/jfs/t1/d.jpg">'
                    '</div>'
                ),
            },
        }
        out = platforms.parse_jd_detail(
            '', '100000000001', ware_payload=WARE_2026, desc_payload=desc
        )
        assert out['desc']['images'] == [
            'https://img14.360buyimg.com/n1/jfs/t1/d.jpg',
        ]
        assert out['desc']['source'] == 'jd_pc_description_channel'

    def test_description_image_list(self):
        out = platforms.parse_jd_detail(
            '<html><head><title>acme</title></head></html>',
            desc_payload={'data': {'images': ['jfs/t1/x.jpg']}}
        )
        assert out['desc']['images'] == [
            'https://img14.360buyimg.com/n1/jfs/t1/x.jpg',
        ]

    def test_comment_summary_is_provenance_not_sales(self):
        comments = {
            'allCntStr': '2万+', 'goodRate': '98%',
            'semanticTagList': [{'name': '好用', 'count': 12}],
        }
        out = platforms.parse_jd_detail(
            '', ware_payload=WARE_2026, comment_payload=comments
        )
        assert out['sold'] is None
        assert out['extension_info']['jd_comment']['all_count_text'] == '2万+'
        assert out['extension_info']['jd_comment']['tags'][0]['count'] == 12


class TestHtmlFallback:
    def test_page_config_js_object_ids(self):
        html = (
            '<html><head><title>acme 静态标题</title></head><body>'
            '<img src="//img14.360buyimg.com/n1/jfs/t1/h.jpg">'
            '<script>var pageConfig = {compatible:true, product:'
            '{skuid:100000000001,name:"acme",venderId:123,shopId:456}};'
            '</script></body></html>'
        )
        out = platforms.parse_jd_detail(html)
        assert out['item_id'] == '100000000001'
        assert out['shop_id'] == '456'
        assert out['seller_id'] == '123'
        assert out['source'] == 'jd_page_config'
        assert out['images'] == ['https://img14.360buyimg.com/n1/jfs/t1/h.jpg']

    def test_login_page_is_rejected(self):
        with pytest.raises(DetailError):
            platforms.parse_jd_detail(
                '<html>passport.jd.com 请登录</html>'
            )

    def test_empty_html_is_rejected(self):
        with pytest.raises(DetailError):
            platforms.parse_jd_detail('<html></html>')


class TestJdCapture:
    async def test_passive_capture_splits_payload_kinds(self):
        page = _FakePage()
        capture = jd_capture.JdDetailCapture().attach(page)
        base = 'https://api.m.jd.com/?functionId='
        page.emit(_FakeResponse(base + 'pc_detailpage_wareBusiness', WARE_2026))
        page.emit(_FakeResponse(
            base + 'pc_description_channel', {'data': {'images': []}}
        ))
        page.emit(_FakeResponse(
            base + 'getLegoWareDetailComment', {'allCntStr': '10'}
        ))
        page.emit(_FakeResponse(base + 'pc_search_searchWare', {'x': 1}))
        best = await capture.wait(timeout_s=0.2)
        assert best is not None
        assert best['skuHeadVO']['skuId'] == '100000000001'
        assert len(capture.desc_payloads) == 1
        assert len(capture.comment_payloads) == 1
        assert len(capture.ware_payloads) == 1
        capture.detach()
        assert page.handlers['response'] == []

    async def test_collect_uses_the_live_capture(self):
        page = _FakePage('<html>acme</html>')
        capture = jd_capture.JdDetailCapture().attach(page)
        page.emit(_FakeResponse(
            'https://api.m.jd.com/?functionId=pc_detailpage_wareBusiness',
            WARE_2026,
        ))
        out = await jd_capture.collect_jd_detail(page, '100000000001')
        assert out['title'] == 'acme widget-006 测试商品'
        assert out['price'] == '499.00'
        capture.detach()

    async def test_collect_accepts_static_html(self):
        out = await jd_capture.collect_jd_detail(
            '<html><head><title>acme 标题</title></head>'
            '<body><img src="//img14.360buyimg.com/n1/jfs/t1/z.jpg"></body>'
            '</html>'
        )
        assert out['title'] == 'acme 标题'
        assert out['source'] == 'jd_html'

    def test_pick_best_prefers_a_ware_node(self):
        best = jd_capture.pick_best_jd_payload([{'x': 1}, WARE_2026])
        assert best is not None and 'skuHeadVO' in best
        assert jd_capture.pick_best_jd_payload([]) is None
