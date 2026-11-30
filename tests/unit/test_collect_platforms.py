"""Unit tests for multi-platform URLs, parsers, mojibake repair, and dispatch."""

from __future__ import annotations

import json
from urllib.parse import quote

import pytest

from app.taobao_collect import collect_service, detail, platforms, urls
from app.taobao_collect.urls import ItemUrlError, ParsedItemUrl, parse_item_url

pytestmark = pytest.mark.unit


class _Gate:
    def __init__(self):
        self.calls = []

    async def begin(self):
        self.calls.append('begin')

    def record_success(self):
        self.calls.append('success')

    def record_challenge(self):
        self.calls.append('challenge')

    def record_failure(self):
        self.calls.append('failure')


class _FakePage:
    def __init__(self, html_text: str, *, eval_val=None, url: str = ''):
        self._html = html_text
        self._eval_val = eval_val
        self.url = url
        self.visited: list[str] = []

    async def goto(self, target_url: str, wait_until=None):
        self.visited.append(target_url)
        self.url = target_url

    async def evaluate(self, _expr: str):
        return self._eval_val

    async def content(self) -> str:
        return self._html


class TestMultiPlatformUrls:
    def test_parses_taobao_tmall_1688_and_douyin(self):
        tb = parse_item_url('https://item.taobao.com/item.htm?id=100000000001')
        assert isinstance(tb, ParsedItemUrl)
        assert tb.platform == 'taobao'
        assert tb.item_id == '100000000001'
        assert (
            tb.canonical_url
            == 'https://item.taobao.com/item.htm?id=100000000001'
        )

        bare = parse_item_url('100000000001')
        assert bare.platform == 'taobao'
        assert bare.item_id == '100000000001'

        tm_com = parse_item_url(
            'https://detail.tmall.com/item.htm?id=100000000002'
        )
        assert tm_com.platform == 'tmall'
        assert (
            tm_com.canonical_url
            == 'https://detail.tmall.com/item.htm?id=100000000002'
        )

        tm_hk = parse_item_url(
            'https://detail.tmall.hk/hk/item.htm?id=100000000003'
        )
        assert tm_hk.platform == 'tmall'
        assert (
            tm_hk.canonical_url
            == 'https://detail.tmall.com/item.htm?id=100000000003'
        )

        ali = parse_item_url(
            'https://detail.1688.com/offer/100000000004.html?spm=a261y'
        )
        assert ali.platform == '1688'
        assert (
            ali.canonical_url
            == 'https://detail.1688.com/offer/100000000004.html'
        )

        gd = json.dumps({
            'title': 'widget-006',
            'sales': '100+',
            'min_price': 2990,
            'max_price': 4990,
            'img': {'url_list': ['https://p3-aio.ecombdimg.com/a.jpg']},
        })
        dy_url = (
            'https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html'
            f'?id=3500000000001&goods_detail={quote(gd)}'
        )
        dy = parse_item_url(dy_url)
        assert dy.platform == 'douyin'
        assert dy.item_id == '3500000000001'
        assert 'goods_detail_raw' in dy.extra
        assert dy.extra['goods_detail']['title'] == 'widget-006'

        fxg = parse_item_url(
            'https://fxg.jinritemai.com/ffa/g/detail?product_id=3500000000002'
        )
        assert fxg.platform == 'douyin'
        assert fxg.item_id == '3500000000002'

    def test_short_links_still_reject_and_is_item_url_covers_platforms(self):
        with pytest.raises(ItemUrlError):
            parse_item_url('https://tb.cn/abc')
        with pytest.raises(ItemUrlError):
            parse_item_url('https://v.douyin.com/xyz')
        assert urls.is_item_url('detail.1688.com/offer/100000000004.html')
        assert urls.is_item_url(
            'haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id=123456'
        )


class TestCdpMojibakeAndIceCategory:
    def test_repairs_gbk_surrogateescape_mojibake_without_harming_chinese(self):
        broken = '棰勮\udcae″悗澶╅\udc80佽揪'
        assert platforms.repair_cdp_mojibake(broken) == '预计后天送达'

        mixed = f'现货 {broken}'
        assert platforms.repair_cdp_mojibake(mixed) == '现货 预计后天送达'

        normal = '纯棉短袖 T 恤 男 夏季 预计后天送达 测试中文 ✅'
        assert platforms.repair_cdp_mojibake(normal) == normal

        unrecoverable = '损坏\udcad字符\ud800测试'
        cleaned = platforms.repair_cdp_mojibake(unrecoverable)
        assert '损坏' in cleaned and '测试' in cleaned
        cleaned.encode('utf-8')

    def test_normalise_ice_res_completes_category_brand_platform_and_logistics(
        self,
    ):
        res = {
            'item': {
                'itemId': '100000000001',
                'title': '测试纯棉商品',
                'images': ['//img.alicdn.com/imgextra/i1/1/O1_s800.jpg'],
                'categoryId': '50010850',
                'rootCategoryId': '16',
                'categoryName': 'T恤',
                'brandValueId': '20001',
                'pcADescUrl': '//desc.alicdn.com/d.js',
            },
            'seller': {'shopId': '901', 'sellerId': '801', 'shopName': 'acme'},
            'skuBase': {
                'props': [
                    {
                        'pid': '1627207',
                        'name': '颜色',
                        'hasImage': 'true',
                        'values': [
                            {'vid': '28320', 'name': '白色', 'image': ''}
                        ],
                    }
                ],
                'skus': [{'skuId': '101', 'propPath': '1627207:28320'}],
            },
            'skuCore': {
                'sku2info': {
                    '0': {'price': {'priceText': '59.0'}, 'quantity': 100},
                    '101': {
                        'price': {'priceText': '59.0'},
                        'quantity': 50,
                        'logisticsTime': '棰勮\udcae″悗澶╅\udc80佽揪',
                    },
                }
            },
            'componentsVO': {
                'deliveryVO': {'deliveryFromAddr': '浙江 杭州'},
                'extensionInfoVO': {'categoryId': '999999'},
            },
        }
        out = detail.normalise_ice_res(res)
        assert out['platform'] == 'taobao'
        assert out['category_id'] == '50010850'
        assert out['root_category_id'] == '16'
        assert out['category_name'] == 'T恤'
        assert out['brand_value_id'] == '20001'
        assert out['send_city'] == '浙江 杭州'
        assert out['skus'][0]['logistics_time'] == '预计后天送达'
        assert len(out) >= 44
        json.dumps(out, ensure_ascii=False).encode('utf-8')


class TestTmallParser:
    def test_header_and_cat_id_extraction(self):
        headers = {'X-Cat-Id': '50011123', 'X-Brand-Id': '7788'}
        html = (
            '<meta name="microscope-data" '
            'content="shopId=991;userId=881;rootCategoryId=30">'
        )
        parsed = platforms.analysis_header_from_tmall(headers, html)
        assert parsed['category_id'] == '50011123'
        assert parsed['brand_value_id'] == '7788'
        assert parsed['shop_id'] == '991'
        assert parsed['root_category_id'] == '30'
        assert (
            platforms.analysis_cat_id_from_header_from_tmall(headers, html)
            == '50011123'
        )

    async def test_tmall_tshop_setup_and_ice_ssr(self):
        tshop_html = (
            '<html><head>'
            '<meta name="microscope-data" content="catId=50010850;brandId=333">'
            '</head><body><script>'
            'TShop.Setup('
            + json.dumps({
                'itemDO': {
                    'itemId': '700000000002',
                    'title': '天猫示例商品',
                    'categoryId': '50010850',
                    'rootCatId': '16',
                    'brandId': '333',
                    'shopId': '601',
                    'userId': '701',
                    'sellerNickName': 'acme_tmall',
                    'reservePrice': '199.00',
                    'quantity': '50',
                },
                'detail': {'defaultItemPrice': '149.00', 'sellCount': 320},
                'api': {'httpsDescUrl': 'https://desc.tmall.com/x.js'},
                'propertyPics': {
                    'default': ['//img.alicdn.com/imgextra/i1/1/T1_s800.jpg']
                },
                'valItemInfo': {
                    'skuList': [{'skuId': '9001', 'pvs': '1627207:28320'}],
                    'skuMap': {
                        ';1627207:28320;': {
                            'skuId': '9001',
                            'price': '149.00',
                            'stock': 50,
                        }
                    },
                },
            })
            + ');</script></body></html>'
        )
        res = await platforms.analysis_detail_from_tmall(
            tshop_html, '700000000002'
        )
        assert res['platform'] == 'tmall'
        assert res['item_id'] == '700000000002'
        assert res['category_id'] == '50010850'
        assert res['brand_value_id'] == '333'
        assert res['images'] == ['https://img.alicdn.com/imgextra/i1/1/T1.jpg']
        assert res['skus'][0]['skuId'] == '9001'
        assert len(res) >= 44


class Test1688Parser:
    async def test_1688_init_data_and_context_model_and_html_fallback(self):
        init_payload = {
            'globalData': {
                'offerBaseInfo': {
                    'offerId': '800000000001',
                    'subject': '1688 纯棉源头厂货',
                    'categoryId': '1031910',
                    'companyName': 'acme工厂',
                    'sellerUserId': '22001',
                    'spuId': '998877',
                    'location': '广东 佛山',
                },
                'images': [
                    {
                        'fullPathImageURI': (
                            'https://cbu01.alicdn.com/img/ibank/O1_s800.jpg'
                        )
                    }
                ],
                'skuModel': {
                    'skuPriceScale': '29.00-35.00',
                    'skuProps': [
                        {
                            'prop': '颜色',
                            'fid': '1',
                            'value': [
                                {
                                    'name': '黑色',
                                    'vid': '10',
                                    'imageUrl': '//cbu01.alicdn.com/img/k.jpg',
                                }
                            ],
                        }
                    ],
                    'skuInfoMap': {
                        '黑色&gt;M': {
                            'skuId': 5001,
                            'price': '35.00',
                            'discountPrice': '29.00',
                            'canBookCount': 120,
                            'saleCount': 15,
                        }
                    },
                },
            },
            'data': {
                'mod1': {
                    'componentType': '@ali/tdmod-pc-od-main-pic',
                    'data': {
                        'offerImgList': [
                            'https://cbu01.alicdn.com/img/ibank/O2.jpg'
                        ]
                    },
                }
            },
        }
        html_init = (
            '<script>window.__INIT_DATA = '
            + json.dumps(init_payload)
            + ';</script>'
        )
        d1 = await platforms.collect_1688_detail(html_init, '800000000001')
        assert d1['platform'] == '1688'
        assert d1['spu_id'] == '998877'
        assert d1['price'] == '29.00-35.00'
        assert d1['stock'] == 120
        assert d1['skus'][0]['propPath'] == '黑色>M'
        assert 'https://cbu01.alicdn.com/img/ibank/O2.jpg' in d1['images']
        assert len(d1) >= 44

        ctx_html = (
            '<script>window.context = '
            + json.dumps({
                'result': {
                    'global': {
                        'globalData': {
                            'model': {
                                'offerDetail': {
                                    'offerId': '800000000002',
                                    'subject': '1688新版上下文',
                                    'imageList': [
                                        'https://cbu01.alicdn.com/img/N1.jpg'
                                    ],
                                },
                                'skuModel': {
                                    'skuPriceScale': '19.8',
                                    'skuInfoMap': {
                                        '均码': {
                                            'skuId': '7001',
                                            'price': '19.8',
                                            'canBookCount': 40,
                                        }
                                    },
                                },
                            }
                        }
                    }
                }
            })
            + ';</script>'
        )
        d2 = await platforms.collect_1688_detail(ctx_html, '800000000002')
        assert d2['source'] == '1688_context_model'
        assert d2['title'] == '1688新版上下文'
        assert d2['skus'][0]['skuId'] == '7001'

        d3 = await platforms.collect_1688_detail(
            '<title>HTML兜底</title>'
            '<img src="https://cbu01.alicdn.com/img/ibank/H1_Q75.jpg">',
            '800000000003',
        )
        assert d3['source'] == '1688_html'
        assert d3['images'] == ['https://cbu01.alicdn.com/img/ibank/H1.jpg']


class TestDouyinParser:
    async def test_douyin_goods_detail_pack_payload_and_ssr(self):
        gd = json.dumps({
            'title': '抖音分享商品',
            'sales': '2500',
            'min_price': 3900,
            'max_price': 5900,
            'img': {'url_list': ['https://p3.ecombdimg.com/main.jpg']},
        })
        url = (
            'https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html'
            f'?id=3500000000001&goods_detail={quote(gd)}'
        )
        pack = {
            'promotion_h5': {
                'page_meta': {
                    'common_meta': {
                        'sku_spec_info': [
                            {
                                'name': '颜色',
                                'spec_ids': ['11', '12'],
                                'spec_names': ['米白', '炭黑'],
                            },
                            {
                                'name': '尺码',
                                'spec_ids': ['21'],
                                'spec_names': ['L'],
                            },
                        ]
                    },
                    'sku_meta': {
                        'sku_mappings': {
                            '11_21': 'sku_dy_1',
                            '12_21': {
                                'sku_id': 'sku_dy_2',
                                'price': 4200,
                                'stock_num': 88,
                            },
                        }
                    },
                }
            }
        }
        d1 = await platforms.collect_douyin_detail(
            '', '3500000000001', source_url=url, pack_payload=pack
        )
        assert d1['platform'] == 'douyin'
        assert d1['title'] == '抖音分享商品'
        assert d1['price'] == '39'
        assert d1['origin_price'] == '59'
        assert len(d1['skus']) == 2
        assert d1['skus'][0]['spec_names'] == '米白 / L'
        assert d1['skus'][1]['price'] == '42'
        assert d1['skus'][1]['quantity'] == 88
        assert len(d1) >= 44

        rd_json = quote(
            json.dumps({
                'product_info': {
                    'title': 'RENDER解码标题',
                    'min_price': 1990,
                    'images': ['https://p3.ecombdimg.com/r1.jpg'],
                }
            })
        )
        d2 = await platforms.collect_douyin_detail(
            f'<script id="RENDER_DATA">{rd_json}</script>', '3500000000002'
        )
        assert d2['title'] == 'RENDER解码标题'
        assert d2['price'] == '19.9'

        with pytest.raises(detail.DetailError, match='11001'):
            await platforms.collect_douyin_detail(
                '',
                '3500000000003',
                pack_payload={'code': 11001, 'data': None, 'msg': '网络不稳定'},
            )


class TestCollectServiceMultiPlatform:
    async def test_dispatches_tmall_1688_and_douyin(self):
        gate = _Gate()
        svc = collect_service.CollectService(gate=gate)

        page_1688 = _FakePage(
            '<script>window.__INIT_DATA = '
            + json.dumps({
                'globalData': {
                    'offerBaseInfo': {'offerId': '8001', 'subject': '货源A'},
                    'images': ['https://cbu01.alicdn.com/a.jpg'],
                }
            })
            + ';</script>'
        )
        out_1688 = await svc.detail(page_1688, '8001', platform='1688')
        assert out_1688.ok is True
        assert out_1688.detail['platform'] == '1688'
        assert out_1688.detail['title'] == '货源A'

        out_auto = await svc.detail(
            page_1688,
            '8001',
            source_url='https://detail.1688.com/offer/8001.html',
        )
        assert out_auto.ok is True
        assert out_auto.detail['platform'] == '1688'

        gd = quote(json.dumps({'title': '抖音路由商品', 'min_price': 1500}))
        dy_page = _FakePage('<html></html>')
        out_dy = await svc.detail(
            dy_page,
            '35001',
            platform='douyin',
            source_url=(
                'https://haohuo.jinritemai.com/ecommerce/trade/detail/'
                f'index.html?id=35001&goods_detail={gd}'
            ),
        )
        assert out_dy.ok is True
        assert out_dy.detail['platform'] == 'douyin'
        assert out_dy.detail['price'] == '15'


class TestReviewFixesPlatforms:
    def test_rejects_unknown_hosts_and_parses_case_insensitive_query(self):
        for bad in (
            'https://example.com/not/item/123456.html',
            'https://fake-taobao.com/item.htm?id=100000000001',
        ):
            with pytest.raises(ItemUrlError):
                parse_item_url(bad)
            assert not urls.is_item_url(bad)

        upper = parse_item_url(
            'https://item.taobao.com/item.htm?ID=100000000003'
        )
        assert upper.platform == 'taobao'
        assert upper.item_id == '100000000003'

    async def test_mismatched_page_url_forces_navigation_before_reading(self):
        class RedirectingPage:
            def __init__(self):
                self.url = 'https://item.taobao.com/item.htm?id=111111'
                self.visited = []

            async def goto(self, target_url: str, wait_until=None):
                self.visited.append(target_url)
                self.url = target_url

            async def evaluate(self, _expr: str):
                return None

            async def content(self) -> str:
                if '800002' in self.url:
                    return '<title>目标1688商品</title><img src="https://cbu01.alicdn.com/a.jpg">'
                return '<title>旧淘宝页面</title>'

        page = RedirectingPage()
        out = await platforms.collect_1688_detail(page, '800002')
        assert page.visited == ['https://detail.1688.com/offer/800002.html']
        assert out['title'] == '目标1688商品'

    async def test_empty_or_blocked_html_fallback_raises_detail_error(self):
        for bad_html in (
            '',
            '<html><body></body></html>',
            '<title>请登录</title><img src="https://img.alicdn.com/logo.jpg">',
        ):
            with pytest.raises(detail.DetailError):
                await platforms.analysis_detail_from_tmall(bad_html, '7001')
            with pytest.raises(detail.DetailError):
                await platforms.collect_1688_detail(bad_html, '8001')
            with pytest.raises(detail.DetailError):
                await platforms.collect_douyin_detail(bad_html, '35001')

        svc = collect_service.CollectService(gate=_Gate())
        outcome = await svc.detail(
            _FakePage('<html><body>请登录</body></html>'),
            '8001',
            platform='1688',
        )
        assert outcome.ok is False

    async def test_douyin_nested_data_promotion_h5_and_empty_page_meta_error(
        self,
    ):
        nested_pack = {
            'code': 0,
            'data': {
                'promotion_h5': {
                    'page_meta': {
                        'common_meta': {
                            'title': '嵌套data商品',
                            'min_price': 2500,
                        },
                        'sku_meta': {'sku_mappings': {'1_2': 'sku_n_1'}},
                    }
                }
            },
        }
        d = await platforms.collect_douyin_detail(
            '', '35009', pack_payload=nested_pack
        )
        assert d['title'] == '嵌套data商品'
        assert d['price'] == '25'
        assert d['skus'][0]['skuId'] == 'sku_n_1'

        with pytest.raises(detail.DetailError, match='missing page_meta'):
            await platforms.collect_douyin_detail(
                '',
                '35010',
                pack_payload={'code': 0, 'data': {'promotion_h5': {}}},
            )

    def test_1688_module_suffix_match_and_tmall_header_with_angle_brackets(
        self,
    ):
        init_payload = {
            'globalData': {
                'offerBaseInfo': {'offerId': '8009', 'subject': '后缀模块'}
            },
            'data': {
                'custom_tdmod_key': {
                    'componentType': '@ali/tdmod-pc-od-main-pic-v2',
                    'data': {
                        'offerImgList': ['https://cbu01.alicdn.com/m1.jpg']
                    },
                }
            },
        }
        out = platforms.parse_1688_detail('', '8009', init_data=init_payload)
        assert out['images'] == ['https://cbu01.alicdn.com/m1.jpg']

        raw_headers = 'Link: <https://detail.tmall.com/item.htm?id=1>; rel="canonical"\nX-Cat-Id: 50019999'
        hdr = platforms.analysis_header_from_tmall(raw_headers)
        assert hdr['category_id'] == '50019999'
        meta = platforms.analysis_meta_from_tmall_html(
            '<meta name="microscope-data" content="catId=50018888;shopId=77">'
        )
        assert meta['category_id'] == '50018888'
        assert meta['shop_id'] == '77'

    def test_empty_structured_payloads_rejected(self):
        with pytest.raises(detail.DetailError, match='empty'):
            platforms.parse_tmall_detail('', '9001', ice_res={'item': {}})
        with pytest.raises(detail.DetailError, match='empty'):
            platforms.parse_1688_detail('', '9002', init_data={})
