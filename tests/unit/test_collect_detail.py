"""Unit tests for the Taobao item-detail payload parser.

Every payload here is hand-built from the field names a real
``mtop.taobao.detail.getdetail`` response carries; nothing is fetched
and no browser is involved. All identifiers are synthetic placeholders.
"""

from __future__ import annotations

import json

import pytest

from app.taobao_collect import detail as taobao_detail
from app.taobao_collect.detail import (
    DETAIL_API,
    PCDETAIL_API,
    DetailError,
    detail_url,
    extract_api_stack,
    normalise_detail,
    normalise_ice_res,
    read_price,
    strip_cdn_suffix,
    unwrap_mtop,
)
from app.taobao_collect.platforms import DETAIL_FIELDS
from app.taobao_collect.urls import ItemUrlError, extract_item_id
from app.taobao_publish.cat_prop_matching import match_cat_prop
from app.taobao_publish.payload_dto import collected_detail_to_goods_state

pytestmark = pytest.mark.unit

ITEM_ID = '700000000001'


def _detail_payload() -> dict:
    """A detail response shaped like the real one, trimmed to the fields."""
    return {
        'itemId': ITEM_ID,
        'title': '纯棉短袖 T 恤 男 夏季',
        'subTitle': '透气 亲肤',
        'images': [
            '//img.alicdn.com/imgextra/i1/acme/O1CN01aaa_!!0-item_pic.jpg',
            '//img.alicdn.com/imgextra/i2/acme/O1CN02bbb_!!0-item_pic.jpg',
        ],
        'Images3to4': [
            '//img.alicdn.com/imgextra/i3/acme/O1CN03ccc_!!0-item_pic.jpg',
            '//img.alicdn.com/imgextra/i4/acme/O1CN04ddd_!!0-item_pic.jpg',
            '//img.alicdn.com/imgextra/i5/acme/O1CN05eee_!!0-item_pic.jpg',
        ],
        'categoryId': '50010850',
        'sellerId': '2200000001',
        'shopId': '990000001',
        'orign_price': '129.00',
        'quantity': '880',
        'soldQuantity': '1234',
        'sendCity': '广东 广州',
        'destinationIds': ['1', '2'],
        'service': {'serviceName': '7 天无理由'},
        'delivery': {'deliveryType': 'express'},
        'skuBase': {
            'props': [
                {
                    'name': '颜色',
                    'values': [{'name': '黑色'}, {'name': '白色'}],
                },
                {'name': '尺码', 'values': [{'name': 'M'}]},
            ],
            'skus': [
                {'skuId': '501', 'propPath': '0:1;1:3'},
                {'skuId': '502', 'propPath': '0:2;1:3'},
            ],
        },
        'skuCore': {
            'sku2Info': {
                '0': {'price': {'priceText': '59.00'}, 'quantity': '880'},
                '501': {'price': {'priceText': '59.00'}, 'quantity': '400'},
                '502': {'price': {'priceText': '69.00'}, 'quantity': '480'},
            },
        },
        'itemProp': [
            {
                'name': '面料',
                'values': [{'name': '棉'}, {'name': '粘胶纤维'}],
            },
        ],
    }


def _envelope(data: dict | None = None, ret: list[str] | None = None) -> dict:
    return {
        'api': DETAIL_API,
        'data': _detail_payload() if data is None else data,
        'ret': ['SUCCESS::调用成功'] if ret is None else ret,
        'v': '1.0',
    }


def _page(payload: object) -> str:
    """An item page with apiStack embedded the way the real one ships it."""
    stack = json.dumps(payload, ensure_ascii=False)
    return (
        '<!DOCTYPE html><html><head><title>detail</title></head><body>'
        '<script>'
        'window.__INITIAL_STATE__ = {'
        f'"apiStack": {stack},'
        '"showShopActivityEntrance": true'
        '};'
        '</script></body></html>'
    )


class TestConstants:
    def test_api_names(self):
        assert DETAIL_API == 'mtop.taobao.detail.getdetail'
        assert PCDETAIL_API == 'mtop.taobao.pcdetail.data.get'


class TestDetailUrl:
    def test_builds_item_url(self):
        assert detail_url(ITEM_ID) == (
            f'https://item.taobao.com/item.htm?id={ITEM_ID}&ft=t'
        )

    def test_accepts_int_and_string_alike(self):
        assert detail_url(700000000001) == detail_url(' 700000000001 ')

    def test_quotes_the_id(self):
        url = detail_url('a&b=c')
        assert 'id=a%26b%3Dc&ft=t' in url
        assert url.endswith('&ft=t')

    @pytest.mark.parametrize('bad', [None, '', '   '])
    def test_rejects_empty_id(self, bad):
        with pytest.raises(ValueError):
            detail_url(bad)


class TestExtractApiStack:
    def test_plain_json(self):
        stack = extract_api_stack(_page(_envelope()))
        assert stack['api'] == DETAIL_API
        assert stack['data']['itemId'] == ITEM_ID

    def test_html_escaped_quotes(self):
        page = _page(_envelope())
        start = page.index('apiStack') - 2
        end = page.index('};', start) + 1
        state = page[start:end]
        escaped = state.replace('&', '&amp;').replace('"', '&quot;')
        stack = extract_api_stack(f'<div data-state="{escaped}"></div>')
        assert stack['data']['title'] == '纯棉短袖 T 恤 男 夏季'

    def test_double_encoded_string(self):
        inner = json.dumps(_envelope(), ensure_ascii=False)
        page = _page({'state': inner})
        stack = extract_api_stack(page)
        # The nested string is decoded, so the envelope is reachable.
        assert stack['state']['api'] == DETAIL_API

    def test_double_encoded_without_wrapper(self):
        inner = json.dumps(_envelope(), ensure_ascii=False)
        page = f'{{"apiStack": {json.dumps(inner, ensure_ascii=False)}}}'
        stack = extract_api_stack(page)
        assert stack['data']['shopId'] == '990000001'

    def test_missing_key_returns_none(self):
        assert extract_api_stack('<html><body>no state</body></html>') is None
        assert extract_api_stack('') is None
        assert extract_api_stack(None) is None

    def test_garbage_raises_value_error(self):
        with pytest.raises(ValueError):
            extract_api_stack('{"apiStack": {not json at all}}')

    def test_garbage_after_a_decoy_mention(self):
        page = (
            'var apiStack = null; /* the real one is below */ '
            '<script>window.x = {"apiStack": [1, 2,</script>'
        )
        with pytest.raises(ValueError):
            extract_api_stack(page)

    def test_decoy_text_then_real_value(self):
        real = json.dumps(_envelope(), ensure_ascii=False)
        page = f'/* apiStack is documented here */ {{"apiStack": {real}}}'
        assert extract_api_stack(page)['api'] == DETAIL_API


class TestUnwrapMtop:
    def test_success_returns_data(self):
        data = unwrap_mtop(_envelope())
        assert data['itemId'] == ITEM_ID
        assert data['skuBase']['skus'][1]['skuId'] == '502'

    def test_ret_as_single_string(self):
        envelope = _envelope()
        envelope['ret'] = 'SUCCESS::调用成功'
        assert unwrap_mtop(envelope)['itemId'] == ITEM_ID

    @pytest.mark.parametrize(
        'ret',
        [
            ['FAIL_SYS_TOKEN_EXOIRED::令牌过期'],
            ['FAIL_BIZ_ITEM_NOT_FOUND::宝贝不存在'],
            ['FAIL_SYS_TOKEN_EXOIRED::令牌过期', 'SUCCESS::调用成功'],
        ],
    )
    def test_fail_raises_with_ret_preserved(self, ret):
        with pytest.raises(DetailError) as excinfo:
            unwrap_mtop(_envelope(ret=ret))
        assert excinfo.value.ret == tuple(ret)

    def test_fail_message_names_the_reason(self):
        with pytest.raises(DetailError, match='FAIL_BIZ_'):
            unwrap_mtop(_envelope(ret=['FAIL_BIZ_ITEM_NOT_FOUND::x']))

    @pytest.mark.parametrize(
        'mutate',
        [
            lambda env: env.pop('api'),
            lambda env: env.update(api=''),
            lambda env: env.pop('v'),
            lambda env: env.pop('ret'),
            lambda env: env.update(ret=[]),
            lambda env: env.update(data=None),
            lambda env: env.update(data=['not', 'a', 'mapping']),
        ],
    )
    def test_malformed_envelope_raises_detail_error(self, mutate):
        envelope = _envelope()
        mutate(envelope)
        with pytest.raises(DetailError):
            unwrap_mtop(envelope)

    @pytest.mark.parametrize('bad', [None, [], 'envelope', 42])
    def test_non_mapping_envelope_raises_detail_error(self, bad):
        with pytest.raises(DetailError):
            unwrap_mtop(bad)


class TestReadPrice:
    def test_misspelt_key_wins_when_both_present(self):
        raw = {'orign_price': '129.00', 'origin_price': '199.00'}
        assert read_price(raw) == '129.00'

    def test_origin_price_alone_still_reads(self):
        assert read_price({'origin_price': '199.00'}) == '199.00'

    def test_neither_key_returns_none(self):
        assert read_price({}) is None
        assert read_price({'price': '59.00'}) is None

    @pytest.mark.parametrize('bad', [None, [], 'raw', 42])
    def test_non_mapping_returns_none(self, bad):
        assert read_price(bad) is None

    def test_unusable_value_returns_none(self):
        assert read_price({'orign_price': None}) is None
        assert read_price({'orign_price': {'nested': 1}}) is None


class TestNormaliseDetail:
    def test_maps_every_field(self):
        detail = normalise_detail(_detail_payload())
        assert detail['item_id'] == ITEM_ID
        assert detail['title'] == '纯棉短袖 T 恤 男 夏季'
        assert detail['sub_title'] == '透气 亲肤'
        assert len(detail['images']) == 2
        assert detail['price'] == '59.00'
        assert detail['origin_price'] == '129.00'
        assert detail['stock'] == 880
        assert detail['sold'] == 1234
        assert detail['category_id'] == '50010850'
        assert detail['shop_id'] == '990000001'
        assert detail['seller_id'] == '2200000001'
        assert detail['send_city'] == '广东 广州'
        assert detail['destination_ids'] == ['1', '2']
        assert detail['service'] == {'serviceName': '7 天无理由'}
        assert detail['delivery'] == {'deliveryType': 'express'}

    def test_images_3_4_comes_from_camel_cased_key(self):
        detail = normalise_detail(_detail_payload())
        assert len(detail['images_3_4']) == 3
        assert detail['images_3_4'][0].endswith('O1CN03ccc_!!0-item_pic.jpg')
        # Item photos stay separate from the 3:4 images.
        assert detail['images'][0].endswith('O1CN01aaa_!!0-item_pic.jpg')

    def test_skus_join_prop_path_and_price(self):
        detail = normalise_detail(_detail_payload())
        # SKU rows carry their own orign_price / quantity; sku2Info fills
        # price and stock. origin_price is None when the fixture row lacks
        # the misspelt key and sku2Info has no extra price.
        assert detail['skus'] == [
            {
                'skuId': '501',
                'propPath': '0:1;1:3',
                'price': '59.00',
                'origin_price': None,
                'quantity': 400,
            },
            {
                'skuId': '502',
                'propPath': '0:2;1:3',
                'price': '69.00',
                'origin_price': None,
                'quantity': 480,
            },
        ]

    def test_props_and_sale_props(self):
        detail = normalise_detail(_detail_payload())
        assert detail['props'] == [
            {'name': '面料', 'values': ['棉', '粘胶纤维']},
        ]
        assert detail['sale_props'] == [
            {'name': '颜色', 'values': ['黑色', '白色']},
            {'name': '尺码', 'values': ['M']},
        ]

    def test_origin_price_falls_back_to_correct_spelling(self):
        raw = _detail_payload()
        raw.pop('orign_price')
        raw['origin_price'] = '199.00'
        assert normalise_detail(raw)['origin_price'] == '199.00'

    def test_null_quantity_falls_back_to_stock(self):
        detail = normalise_detail({'quantity': None, 'stock': '42'})
        assert detail['stock'] == 42
        assert detail['sold'] is None

    @pytest.mark.parametrize('aggregate', [0, 27])
    def test_reads_published_aggregate_stock_from_sku_core(self, aggregate):
        raw = _detail_payload()
        raw.pop('quantity')
        raw['skuCore']['sku2Info']['0']['quantity'] = aggregate
        raw['skuCore']['sku2Info']['0']['quantityText'] = str(aggregate)

        detail = normalise_detail(raw)

        assert detail['stock'] == aggregate
        assert detail['stock_text'] == str(aggregate)
        assert [sku['quantity'] for sku in detail['skus']] == [400, 480]

    def test_sku_zero_stock_is_not_replaced_by_row_fallback(self):
        raw = _detail_payload()
        raw['skuBase']['skus'][0]['quantity'] = 8
        raw['skuCore']['sku2Info']['501']['quantity'] = 0

        detail = normalise_detail(raw)

        assert [(row['skuId'], row['quantity']) for row in detail['skus']] == [
            ('501', 0),
            ('502', 480),
        ]

    def test_skus_fall_back_to_sku2_info_order(self):
        raw = _detail_payload()
        raw['skuBase'].pop('skus')
        raw['skuBase']['skus'] = None
        skus = normalise_detail(raw)['skus']
        # ``0`` is the aggregate row, not a selectable sku.
        assert [sku['skuId'] for sku in skus] == ['501', '502']
        assert skus[1]['price'] == '69.00'

    def test_empty_payload_is_all_empty(self):
        detail = normalise_detail({})
        assert detail['item_id'] is None
        assert detail['title'] is None
        assert detail['sub_title'] is None
        assert detail['images'] == []
        assert detail['images_3_4'] == []
        assert detail['price'] is None
        assert detail['origin_price'] is None
        assert detail['stock'] is None
        assert detail['sold'] is None
        assert detail['category_id'] is None
        assert detail['shop_id'] is None
        assert detail['seller_id'] is None
        assert detail['skus'] == []
        assert detail['props'] == []
        assert detail['sale_props'] == []
        assert detail['service'] == {}
        assert detail['delivery'] == {}
        assert detail['send_city'] is None
        assert detail['destination_ids'] == []

    @pytest.mark.parametrize('bad', [None, [], 'raw', 42, ()])
    def test_non_mapping_input_does_not_raise(self, bad):
        detail = normalise_detail(bad)
        assert detail['images'] == []
        assert detail['skus'] == []

    def test_wrongly_typed_fields_degrade_to_none(self):
        detail = normalise_detail({
            'itemId': {'nested': 'mapping'},
            'title': ['list', 'of', 'words'],
            'images': 42,
            'Images3to4': {'not': 'a list'},
            'quantity': 'many',
            'soldQuantity': True,
            'skuBase': 'nope',
            'skuCore': ['nope'],
            'itemProp': 'nope',
            'saleProp': [1, 2, 3],
            'categoryId': None,
            'shopId': 0,
            'sellerId': 12.5,
            'orign_price': ['nope'],
            'destinationIds': {'a': 'b'},
        })
        assert detail['item_id'] is None
        assert detail['title'] is None
        assert detail['images'] == []
        assert detail['images_3_4'] == []
        assert detail['stock'] is None
        assert detail['sold'] is None
        assert detail['skus'] == []
        assert detail['props'] == []
        assert detail['sale_props'] == []
        assert detail['category_id'] is None
        assert detail['shop_id'] == '0'
        assert detail['seller_id'] == '12.5'
        assert detail['origin_price'] is None
        assert detail['destination_ids'] == []

    def test_end_to_end_from_page_text(self):
        stack = extract_api_stack(_page(_envelope()))
        detail = normalise_detail(unwrap_mtop(stack))
        assert detail['item_id'] == ITEM_ID
        assert detail['origin_price'] == '129.00'
        assert len(detail['skus']) == 2
        assert len(detail['images_3_4']) == 3


def test_normalise_picks_up_video_and_extra_price_and_desc():
    raw = {
        'itemId': '1001',
        'videoUrl': 'https://cloud.video.taobao.com/v.mp4',
        'extraPrice': {'priceMoney': '3990'},
        'managerPrice': {'currentPrice': '2990'},
        'soldQuantity_m': 555,
        'quantityText': '库存紧张',
        'vagueSellCount': '已售1万+',
        'sellerEditable': True,
        'catId': '50010850',
        'categoryId': None,
        'groupProps': [{'name': '品牌', 'values': [{'name': 'X'}]}],
        'propPath': '0:1',
        'pcDescUrl': 'https://desc.taobao.com/x',
        'descInfo': {
            'image': '[{"type":"image","url":"//img.alicdn.com/d1.jpg"}]',
        },
        'threeToFourImage': ['//img.alicdn.com/34_1.jpg'],
        'threeToFourImages': ['//img.alicdn.com/34_2.jpg'],
        'images': ['//img.alicdn.com/main_s800.jpg'],
    }
    d = normalise_detail(raw)
    assert d['video_url'] == 'https://cloud.video.taobao.com/v.mp4'
    assert d['origin_price'] == '3990'
    assert d['price'] == '2990'
    assert d['sold'] == 555
    assert d['stock_text'] == '库存紧张'
    assert d['sold_vague'] == '已售1万+'
    assert d['seller_editable'] is True
    assert d['category_id'] == '50010850'
    assert d['pc_desc_url'] == 'https://desc.taobao.com/x'
    assert d['group_props'] == [{'name': '品牌', 'values': ['X']}]
    assert d['prop_path'] == '0:1'
    # Double-JSON descInfo.image is unwrapped and CDN-stripped.
    assert d['desc']['images'] == ['https://img.alicdn.com/d1.jpg']
    # Both threeToFour spellings read; images get CDN suffix stripped and
    # protocol completed.
    assert d['images_3_4'] == ['https://img.alicdn.com/34_2.jpg']
    assert d['images'] == ['https://img.alicdn.com/main.jpg']


def test_strip_cdn_suffix_variants():
    cases = {
        '//img.alicdn.com/imgextra/i1/a/O1.jpg': (
            'https://img.alicdn.com/imgextra/i1/a/O1.jpg'
        ),
        'https://img.alicdn.com/imgextra/i1/a/O1_s800.jpg': (
            'https://img.alicdn.com/imgextra/i1/a/O1.jpg'
        ),
        'https://img.alicdn.com/imgextra/i1/a/O1_Q75.jpg': (
            'https://img.alicdn.com/imgextra/i1/a/O1.jpg'
        ),
        'https://img.alicdn.com/imgextra/i1/a/O1.jpg?x-oss-process=image/resize': (
            'https://img.alicdn.com/imgextra/i1/a/O1.jpg'
        ),
        'i4/873993240/O1.jpg': 'https://img.alicdn.com/i4/873993240/O1.jpg',
        'https://gd1.alicdn.com/imgextra/i1/a/O1.jpg': (
            'https://gd1.alicdn.com/imgextra/i1/a/O1.jpg'
        ),
        'https://img.alicdn.com/imgextra/i1/a/O1.png': (
            'https://img.alicdn.com/imgextra/i1/a/O1.png'
        ),
    }
    for raw, want in cases.items():
        assert strip_cdn_suffix(raw) == want, raw


def test_extract_item_id_from_common_link_forms():
    cases = [
        'https://item.taobao.com/item.htm?id=100000000001&ft=t',
        'https://detail.tmall.com/item.htm?id=100000000001',
        'https://item.taobao.com/item.htm?ft=t&id=100000000001',
        '100000000001',
        '看这个 https://item.taobao.com/item.htm?id=100000000001',
        'https://item.taobao.com/item/100000000001.html',
        'https://detail.1688.com/offer/100000000001.html',
    ]
    for raw in cases:
        assert extract_item_id(raw) == '100000000001', raw


def test_extract_item_id_rejects_junk_and_short_links():
    with pytest.raises(ItemUrlError):
        extract_item_id('hello')
    with pytest.raises(ItemUrlError):
        extract_item_id('')
    with pytest.raises(ItemUrlError):
        extract_item_id('https://t.tb.cn/abc')


def test_normalise_detail_populates_all_47_fields_and_sku_props():
    raw = {
        'itemId': '700000000009',
        'title': '完整字段测试',
        'rootCategoryId': '16',
        'categoryName': '男装',
        'brandValueId': '555',
        'spuId': '8899',
        'pcDescription': '<div><img src="//img.alicdn.com/imgextra/i1/1/P1_s800.jpg"></div>',
        'seller': {
            'shopId': '301',
            'sellerId': '401',
            'sellerNick': 'acme_nick',
            'shopName': 'acme_shop',
        },
        'skuBase': {
            'props': [
                {
                    'pid': '1627207',
                    'name': '颜色',
                    'hasImage': 'true',
                    'values': [
                        {
                            'vid': '28320',
                            'name': '白色',
                            'image': '//img.alicdn.com/c1_s800.jpg',
                        }
                    ],
                }
            ]
        },
    }
    out = normalise_detail(raw)
    assert set(DETAIL_FIELDS) <= set(out)
    assert out['platform'] == 'taobao'
    assert out['root_category_id'] == '16'
    assert out['category_name'] == '男装'
    assert out['brand_value_id'] == '555'
    assert out['spu_id'] == '8899'
    assert out['shop_name'] == 'acme_shop'
    assert out['seller_nick'] == 'acme_nick'
    assert out['sku_props'] == [
        {
            'pid': '1627207',
            'name': '颜色',
            'hasImage': 'true',
            'values': [
                {
                    'vid': '28320',
                    'name': '白色',
                    'image': 'https://img.alicdn.com/c1.jpg',
                }
            ],
        }
    ]
    assert out['desc']['images'] == [
        'https://img.alicdn.com/imgextra/i1/1/P1.jpg'
    ]


def test_normalise_ice_res_leaves_origin_price_none_without_sub_price():
    res = {
        'item': {'itemId': '700000000010', 'title': '无划线价商品'},
        'seller': {'shopId': '1'},
        'skuBase': {'skus': [{'skuId': '99', 'propPath': '0:1'}]},
        'skuCore': {
            'sku2info': {
                '0': {'price': {'priceText': '59.00', 'priceMoney': '5900'}},
                '99': {'price': {'priceText': '59.00', 'priceMoney': '5900'}},
            }
        },
    }
    out = normalise_ice_res(res)
    assert out['price'] == '59.00'
    assert out['origin_price'] is None
    assert out['skus'][0]['origin_price'] is None


def test_explicit_merchant_code_and_product_property_survive_independently():
    raw = {'itemId': '100000000001', 'outerId': 'SELLER-006', 'itemProp': {'货号': 'STYLE-8'}}
    detail = normalise_detail(raw)
    assert detail['outer_id'] == 'SELLER-006'
    assert any(p['name'] == '货号' and 'STYLE-8' in p['values'] for p in detail['props'])
    assert collected_detail_to_goods_state(detail).huoHao == 'SELLER-006'


def test_normalise_detail_surfaces_huohao_property_into_outer_id():
    raw = {
        'itemId': '100000000001',
        'title': '货号测试商品',
        'itemProp': {'货号': 'HH-DEMO-001', '材质': '棉'},
    }
    out = normalise_detail(raw)
    assert out['outer_id'] == 'HH-DEMO-001'
    state = collected_detail_to_goods_state(out, source_item_id='100000000001')
    assert state.huoHao == 'HH-DEMO-001'
    assert taobao_detail._outer_id_from_props(
        [{'name': '货号', 'values': ['HH-X']}]
    ) == 'HH-X'
    assert taobao_detail._outer_id_from_props(
        [{'name': '材质', 'values': ['棉']}]
    ) is None


def test_getdetail_nested_group_properties_reach_publish():
    raw = {
        'itemId': ITEM_ID,
        'itemProp': {'面料': '纯棉'},
        'props': {
            'groupProps': [{'基本信息': [{'适用人群': '成人'}]}],
        },
    }
    detail = normalise_detail(unwrap_mtop(_envelope(raw)))
    state = collected_detail_to_goods_state(detail)
    match = match_cat_prop(state.paramsArr, [{
        'name': 'p-1',
        'label': '适用人群',
        'uiType': 'checkbox',
        'required': True,
        'dataSource': [
            {'text': '成人', 'value': '1'},
            {'text': '儿童', 'value': '2'},
        ],
    }], strict=False)

    assert match.values == {'p-1': [{'text': '成人', 'value': '1'}]}
    assert not match.missing
    assert state.paramsArr == [
        {'key': '适用人群', 'val': ['成人']},
        {'key': '面料', 'val': ['纯棉']},
    ]


@pytest.mark.parametrize('parser', [normalise_detail, normalise_ice_res])
def test_grouped_style_code_reaches_huohao_when_merchant_code_is_absent(parser):

    raw = {
        'props': {'groupProps': [{'基本信息': [{'货号': 'STYLE-006'}]}]},
    }
    collected = parser(raw)

    assert collected['outer_id'] == 'STYLE-006'
    assert collected['outer_id_source'] == 'property'
    assert collected_detail_to_goods_state(collected).huoHao == 'STYLE-006'
