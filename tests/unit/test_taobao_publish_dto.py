import json

import pytest

from app.taobao_collect.platforms import empty_detail
from app.taobao_publish.payload_dto import (
    EditWeight,
    GoodsState,
    collected_detail_to_goods_state,
    compact_weight,
    deserialize_goods_detail,
    serialize_goods_payload,
    serialize_task_config,
    with_dual_3_4_keys,
)

pytestmark = pytest.mark.unit


def test_five_sections_preserve_original_types_and_metadata():
    sku = {
        'path': 'red;XL',
        'price': '39.90',
        'store': 0,
        'skuType': '',
        'skuId': 'sku-example',
        'propPath': '1:11;2:21',
    }
    state = GoodsState(
        sourceId='123',
        platform='taobao',
        title='示例',
        shortTitle='样品',
        notes='甲，乙',
        huoHao='HH-001',
        cateId='1',
        shopCateName='示例类目',
        editWeight=EditWeight(long=0, width='', weight=0.5),
        paramsArr=[
            {'key': '品牌', 'val': 'acme'},
            {'key': '品牌', 'val': '无品牌'},
            {'key': '数字', 'val': 0},
        ],
        sku=[sku],
        saleProp=[{'pid': '1', 'name': '颜色', 'value': [{'vid': '11'}]}],
        mainImage=['//example.com/a.jpg'],
        threeToFourImage=['//example.com/b.jpg'],
        description=[{'type': 'image', 'url': '//example.com/c.jpg'}],
        videoUrl='//example.com/v.mp4',
        price='39.90',
    )
    payload = serialize_goods_payload(state)
    assert payload == {
        'id': '123_taobao',
        'baseInfo': {
            'title': '示例',
            'shortTitle': '样品',
            'keywords': '甲，乙',
            'huoHao': 'HH-001',
            'cateId': '1',
            'shopCateName': '示例类目',
            'editWeight': {'long': 0, 'width': '', 'weight': 0.5},
            'params': '{"品牌":"无品牌","数字":0}',
        },
        'skuInfo': {'saleProp': state.saleProp, 'sku': [sku]},
        'imageInfo': {
            'mainImage': ['//example.com/a.jpg'],
            'threeToFourImage': ['//example.com/b.jpg'],
        },
        'descInfo': {'image': '[{"type":"image","url":"//example.com/c.jpg"}]'},
        'videoInfo': '//example.com/v.mp4',
    }
    dual = with_dual_3_4_keys(payload)
    assert dual['imageInfo']['threeToFourImages'] == state.threeToFourImage
    assert 'threeToFourImages' not in payload['imageInfo']
    dual['imageInfo']['threeToFourImages'].append('another-image')
    assert payload['imageInfo']['threeToFourImage'] == state.threeToFourImage


def test_weight_compaction_keeps_zero_and_empty_string():
    assert compact_weight(EditWeight()) is None
    assert compact_weight(None) is None
    assert compact_weight({'long': None, 'width': 0, 'weight': ''}) == {
        'width': 0,
        'weight': '',
    }


def test_flat_detail_deserialization_uses_only_flat_video_and_json_fields():
    raw = {
        'id': '123_tmall',
        'notes': '',
        'description': '["//example.com/c.jpg"]',
        'params': '{"a":0,"b":null}',
        'video': {'url': '', 'videoId': '55'},
        'editWeight': {'width': 0, 'weight': 0.75},
        'additional': ['kept'],
    }
    state = deserialize_goods_detail(raw)
    assert (state.sourceId, state.platform) == ('123', 'tmall')
    assert state.description == ['//example.com/c.jpg']
    assert state.paramsArr == [
        {'key': 'a', 'val': 0},
        {'key': 'b', 'val': None},
    ]
    assert state.videoUrl == '' and state.videoId == '55'
    assert state.additional == ['kept']
    assert serialize_goods_payload(state)['baseInfo']['editWeight'] == {
        'width': 0,
        'weight': 0.75,
    }
    assert deserialize_goods_detail({'description': 'null'}).description is None
    bad = deserialize_goods_detail({
        'description': 'not json',
        'params': '{',
        'videoInfo': 'not the flat video field',
    })
    assert (
        bad.description == [] and bad.paramsArr == [] and bad.videoUrl is None
    )
    assert bad.editWeight == EditWeight()


def test_collector_fields_remain_lossless_and_editable():
    raw = empty_detail('taobao', '123')
    raw.update({
        'title': '样品',
        'video_url': '//example.com/v.mp4',
        'videos': [{'videoId': '55', 'url': '//example.com/v.mp4'}],
        'category_id': '1',
        'spu_id': '7',
        'send_city': '杭州',
        'price': '16',
        'orign_price': '20',
        'delivery': {'mode': 'test', 'fee': 0},
        'service': {'keep': True},
        'props': [{'name': '品牌', 'values': ['acme']}],
        'group_props': [{'name': '分组', 'values': ['示例']}],
        'images': ['//example.com/a.jpg', '//example.com/a.jpg'],
        'images_3_4': ['//example.com/p.jpg'],
        'desc': {'images': ['//example.com/d.jpg'], 'html': '<p>x</p>'},
        'sku_props': [
            {
                'pid': '1',
                'name': '颜色',
                'values': [{'vid': '11', 'name': '红色', 'image': 'color.jpg'}],
            }
        ],
        'skus': [
            {
                'skuId': '42',
                'propPath': '1:11',
                'quantity': 0,
                'price': '16.00',
                'orign_price': '20',
            }
        ],
        'future_field': {'extra': ['retained']},
    })
    state = collected_detail_to_goods_state(raw, source_item_id='456')
    assert state.source_detail == raw
    assert set(raw) <= set(state.model_dump())
    assert state.origin_price == '20' and state.videoId == '55'
    assert state.sourceId == '456' and state.item_id == '123'
    payload = serialize_goods_payload(state)
    assert payload['id'] == '456_taobao'
    assert payload['imageInfo']['mainImage'] == raw['images']
    assert payload['skuInfo']['sku'][0] == {
        **raw['skus'][0],
        'path': '红色',
        'store': 0,
        'skuType': None,
        'origin_price': '20',
    }
    prop = payload['skuInfo']['saleProp'][0]
    assert prop['pid'] == '1'
    assert prop['value'][0]['vid'] == '11'
    assert prop['value'][0]['image'] == 'color.jpg'
    assert json.loads(payload['descInfo']['image']) == raw['desc']['images']
    assert json.loads(payload['baseInfo']['params']) == {
        '分组': ['示例'],
        '品牌': ['acme'],
    }
    state.source_detail['delivery']['fee'] = 88
    assert raw['delivery']['fee'] == 0 and state.delivery['fee'] == 0


def test_ice_ssr_props_skip_sale_props_and_keep_group_props():
    raw = empty_detail('taobao', '123')
    raw.update({
        'sale_props': [{'name': '颜色分类', 'values': ['白']}],
        'props': [{'name': '颜色分类', 'values': ['白']}],
        'group_props': [{'name': '品牌', 'values': ['示例品牌']}],
    })
    state = collected_detail_to_goods_state(raw)
    assert state.paramsArr == [{'key': '品牌', 'val': ['示例品牌']}]


def test_task_config_ie_transformations_preserve_the_other_known_fields():
    raw = {
        'syncCloud': False,
        'filter': {'cat': ['甲', '乙'], 'skuOption': 'goods', 'black': ['x']},
        'siteCatRadio': 'use',
        'sellerCat': ['一', '二'],
        'watermark': {'content': '  示例  ', 'use': True},
        'brandName': '强制设置为无品牌',
        'tbCuoFang': [{'id': 10, 'catPath': 'x', 'rootCatName': 'y', 'ui': 1}],
        'tbCuoFangMod': 0,
        'formatTitle': {'prefix': 'A'},
        'yunFei': {'name': None, 'create': {'faHuo': None}},
        'multiplePoint': 9,
        'tfxSwitch': False,
    }
    wire = serialize_task_config(raw)
    assert wire['syncCloud'] == 2 and wire['multiplePoint'] == 1
    assert wire['filter'] == {**raw['filter'], 'cat': '甲 乙'}
    assert wire['sellerCat'] == 'use{一,二}'
    assert wire['watermark'] == {'content': '示例', 'use': True}
    assert raw['watermark']['content'] == '  示例  '
    assert wire['taobaoNoBrand'] == 1
    assert wire['tbCuoFang'] == [{'id': 10, 'catPath': 'x', 'rootCatName': 'y'}]
    assert wire['formatTitle'] == raw['formatTitle']
    assert wire['yunFei'] == {'name': '', 'create': {'faHuo': ''}}
    assert wire['tfxSwitch'] is False and wire['black'] == []
    assert serialize_task_config(wire) == wire
    assert serialize_task_config(raw, platform='tmall')['taobaoNoBrand'] == 0


def test_existing_origin_price_is_not_overwritten_by_compatibility_alias():
    detail = {
        'item_id': '123',
        'origin_price': '12',
        'orign_price': '15',
        'skus': [{'sku_id': '7', 'orign_price': '12', 'origin_price': '11'}],
    }
    state = collected_detail_to_goods_state(detail)
    assert (state.origin_price, state.orign_price) == ('12', '15')
    assert state.sku[0]['origin_price'] == '11'
    assert state.sku[0]['skuId'] == state.sku[0]['sku_id'] == '7'


@pytest.mark.parametrize(
    ('record', 'stock'),
    [
        ({'stock': 0, 'quantity': 11, 'seller_listing': {'quantity': 12}}, 0),
        ({'stock': None, 'quantity': 11}, 11),
        ({'stock': None, 'seller_listing': {'quantity': 12}}, 12),
        ({'skus': [{'skuId': '1', 'quantity': 9}]}, None),
    ],
)
def test_dto_keeps_recorded_stock_sources_without_summing_skus(record, stock):
    assert collected_detail_to_goods_state(record).stock == stock


def test_serializer_does_not_pad_missing_sku_keys():
    state = GoodsState(sku=[{'price': 0, 'skuId': '7', 'extra': None}])
    assert serialize_goods_payload(state)['skuInfo']['sku'] == state.sku
