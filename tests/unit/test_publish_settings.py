"""Offline destination listing, SKU, and release image contracts."""

import asyncio
import time
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit

import pytest

from app.taobao_publish import (
    category_options,
    listing_options,
    page_models,
    pipeline,
    sku_matching,
    submit_endpoints,
    url_image_loader as images,
)
from app.taobao_publish.fixes import FixConfig, ReleaseImages, apply_fix_chain
from app.taobao_publish.models import PictureType, PublishDraft, TaoSoftPic
from app.taobao_publish.payload_dto import GoodsState
from app.taobao_publish.release_content import description_input
from app.taobao_publish.upload import ImageRoute

pytestmark = pytest.mark.unit


async def test_listing_writes_verified_template_id_and_destination_choices(
    monkeypatch,
):
    labels = {'selected': '默认'}
    values = {
        'tbExtractWay': {'value': ['express'], 'template': 100},
        'shippingArea': {'value': {'value': '10', 'text': '示例甲'}},
        'startTime': 0,
        'shopcat': ['11'],
        'tmDeliveryTime': 24,
        'subStock': 0,
    }

    class Page:
        def locator(self, selector):
            assert selector == listing_options.warehouse.FREIGHT
            return self

        async def get_attribute(self, attribute):
            assert attribute == 'aria-valuetext'
            return labels['selected']

        async def evaluate(self, script, slots=None):
            if slots is None and 'input[type=radio]' in script:
                return []
            if script == page_models.EXTRACT_MODELS_JS:
                return {'found': True, 'formValues': values}
            if slots == 'tbExtractWay':
                assert 'memoizedProps' in script
                template = labels.get('template', 100)
                return {
                    'found': True,
                    'value': {'value': ['express'], 'template': template},
                    'dataSource': None,
                }
            rows = {
                'delivery': ('pickup', '自提'),
                'ship_from': ('20', '示例乙'),
                'shelf_time': ('1', '放入仓库'),
                'shop_category': ('22', '示例分类'),
                'dispatch_time': ('48', '48 小时'),
                'stock_rule': ('1', '付款减库存'),
            }
            assert set(slots) == set(rows)
            return {
                key: [{'value': val, 'label': label}]
                for key, (val, label) in rows.items()
            }

    async def freight_names(_page, choose=None):
        if choose == '按地区':
            labels['selected'] = choose
            labels['template'] = 200
        return ['默认', '按地区']

    monkeypatch.setattr(
        listing_options.warehouse, 'freight_names', freight_names
    )
    page = Page()
    options = await listing_options.read_listing_options(page, values)
    assert options['freight_template']['current'] == '默认'
    assert options['shelf_time']['options'] == [
        {'value': '1', 'label': '放入仓库'}
    ]
    selected = listing_options.ListingChoices(
        freight_template='按地区',
        delivery=['pickup'],
        ship_from='20',
        shelf_time='1',
        shop_category=['22'],
        dispatch_time='48',
        stock_rule='1',
    )
    merged = await listing_options.apply_listing_choices(page, values, selected)
    assert merged == {
        'tbExtractWay': {'value': ['pickup'], 'template': 200},
        'shippingArea': {'value': {'value': '20', 'text': '示例乙'}},
        'startTime': 1,
        'shopcat': ['22'],
        'tmDeliveryTime': 48,
        'subStock': 1,
    }
    assert values['tbExtractWay']['template'] == 100
    with pytest.raises(listing_options.ListingOptionError, match='ship_from'):
        await listing_options.apply_listing_choices(
            page,
            merged,
            selected.model_copy(update={'ship_from': 'invented'}),
        )
    with pytest.raises(listing_options.ListingOptionError, match='运费模板'):
        await listing_options.apply_listing_choices(page, values, None)


async def test_freight_choice_keeps_the_page_extract_way_from_the_live_field(
    monkeypatch,
):
    # Live page (catId=202030601): the initial model is {"template": null};
    # after 使用物流配送 + a template pick the page's own field holds
    # {"template": "...", "value": ["2"]}. Writing back only the template
    # cleared the extract way and the page answered
    # FE_ERROR_NEW_EXTRACT_WAY_REQUIRED.
    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(listing_options.asyncio, 'sleep', no_sleep)
    state = {'selected': '', 'live': {'template': None}}
    values = {'tbExtractWay': {'template': None}}

    class Page:
        def locator(self, _selector):
            return self

        async def get_attribute(self, _attribute):
            return state['selected']

        async def evaluate(self, _script, name=None):
            assert name == 'tbExtractWay'
            return {'found': True, 'value': dict(state['live']), 'dataSource': None}

    async def choose(_page, choose=None):
        if choose:
            state['selected'] = choose
            state['live'] = {'template': '59402551310', 'value': ['2']}
        return ['示例模板']

    monkeypatch.setattr(listing_options.warehouse, 'freight_names', choose)
    result = await listing_options.apply_listing_choices(
        Page(),
        values,
        listing_options.ListingChoices(freight_template='示例模板'),
    )
    assert result['tbExtractWay'] == {'template': '59402551310', 'value': ['2']}
    assert values['tbExtractWay'] == {'template': None}


async def test_shipping_area_absent_from_initial_model_is_still_committed(
    monkeypatch,
):
    # Live page (catId=202030601): formValues has NO shippingArea key at
    # all, yet the page requires it (FE_ERROR_LOCATION_REQUIRED). The
    # page's own 发货地 control must still be driven.
    committed = {'type': '1', 'value': {'text': '示例市', 'value': '100100'}}

    async def area(_page):
        return dict(committed)

    monkeypatch.setattr(listing_options.warehouse, 'ensure_shipping_area', area)
    result = await listing_options.apply_listing_choices(
        object(),
        {'title': '示例'},
        None,
        submit_schema={'shippingArea': True},
    )
    assert result['shippingArea'] == committed


async def test_undeclared_shipping_area_is_never_touched(monkeypatch):
    async def area(_page):
        raise AssertionError('must not drive an undeclared 发货地')

    monkeypatch.setattr(listing_options.warehouse, 'ensure_shipping_area', area)
    result = await listing_options.apply_listing_choices(
        object(), {'title': '示例'}, None, submit_schema={}
    )
    assert 'shippingArea' not in result


async def test_freight_choice_is_retried_when_init_overwrites_selection(
    monkeypatch,
):
    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(listing_options.asyncio, 'sleep', no_sleep)
    labels = {'template': 100, 'selected': '默认', 'reads': 0}
    values = {'tbExtractWay': {'value': ['express'], 'template': 100}}

    class Page:
        def locator(self, _selector):
            return self

        async def get_attribute(self, _attribute):
            return labels['selected']

        async def evaluate(self, _script, name=None):
            assert name == 'tbExtractWay'
            labels['reads'] += 1
            return {
                'found': True,
                'value': {'value': ['express'], 'template': labels['template']},
                'dataSource': None,
            }

    async def choose(_page, choose=None):
        if choose:
            labels['selected'] = choose
            labels['overwrites'] = labels.get('overwrites', 0) + 1
            labels['template'] = 100 if labels['overwrites'] == 1 else 200
        return ['默认', '按地区']

    monkeypatch.setattr(listing_options.warehouse, 'freight_names', choose)
    result = await listing_options.apply_listing_choices(
        Page(),
        values,
        listing_options.ListingChoices(freight_template='按地区'),
    )
    assert result['tbExtractWay']['template'] == 200
    assert labels['reads'] >= 3


async def test_settled_wait_stays_bounded_when_page_never_idles():
    calls = []

    class Page:
        async def wait_for_load_state(self, state, *, timeout):
            calls.append((state, timeout))
            await asyncio.sleep(timeout / 1000)
            raise TimeoutError

        async def wait_for_selector(self, selector, *, timeout):
            calls.append((selector, timeout))
            await asyncio.sleep(timeout / 1000)
            raise TimeoutError

    started = time.monotonic()
    await listing_options.wait_publish_form_settled(Page(), timeout_ms=600)
    elapsed = time.monotonic() - started
    assert calls[0] == ('networkidle', calls[0][1])
    assert 0 < calls[0][1] <= 600
    assert calls[1][0] == '#sell-field-startTime .sell-shelf-time'
    assert 0 < calls[1][1] <= 600
    assert len(calls) == 2
    assert elapsed < 2.5


@pytest.fixture
def custom_sku_inputs():
    form = {
        'title': '',
        'saleProp': {},
        'sku': [],
        'customSaleProp': [
            {
                'name': 'custom_-1',
                'value': 'custom_-1',
                'text': '商品规格',
                'uiType': 'skuUniqueTitle',
                'maxPropItems': 1,
                'maxValueItems': 1000,
                'maxValueLength': 128,
                'showUploadImage': True,
                'items': [],
            }
        ],
    }
    state = GoodsState(
        title='示例商品',
        saleProp=[
            {
                'pid': '-1',
                'name': '商品规格',
                'value': [
                    {
                        'vid': '-3',
                        'text': '测试A',
                        'image': '//img.alicdn.com/a.jpg',
                    },
                    {'vid': '-6', 'text': '测试B'},
                ],
            }
        ],
        sku=[
            {'propPath': '-1:-6', 'price': '15.50', 'quantity': 0},
            {
                'propPath': '-1:-3',
                'price': '12.34',
                'store': 7,
                'skuType': 'acme',
            },
        ],
    )
    return state, {'formValues': form}


def test_custom_sku_uses_native_items_and_rows(custom_sku_inputs):
    state, model = custom_sku_inputs
    assert not sku_matching.has_target_sku_schema(model)
    match = sku_matching.match_sku(state, model)
    assert match['custom'] is True
    assert match['groups'][0]['dst_pid'] == 'custom_-1'
    dst_vids = [value['dst_vid'] for value in match['groups'][0]['values']]
    assert len(dst_vids) == 2 and len(set(dst_vids)) == 2
    assert all(str(vid).lstrip('-').isdigit() for vid in dst_vids)
    (props,) = sku_matching.build_sku_props(state, model)
    assert props.is_match and all(value.is_match for value in props.values)

    slots = sku_matching.custom_sku_form(state, model)
    merged, applied, _ = page_models.merge_form_values(
        model['formValues'],
        state.model_dump(),
        sku_fields=slots,
    )
    assert merged['saleProp'] == {}
    (custom,) = merged['customSaleProp']
    assert [item['text'] for item in custom['items']] == ['测试A', '测试B']
    assert all(
        isinstance(item['value'], int) and item['value'] < 0
        for item in custom['items']
    )
    assert 'img' not in custom['items'][0]
    assert 'img' not in custom['items'][1]
    assert custom['itemMessage'] == {'0': {'message': []}, '1': {'message': []}}
    expected = {
        'cspuId': None,
        'action': {'selected': True},
        'skuId': None,
        'skuStatus': 1,
        'skuMaterialParamControl': None,
        'disabled': None,
        'errorInfo': {},
        'suggestionInfo': {},
        'readonlyFields': [],
    }
    assert merged['sku'] == [
        {
            **expected,
            'skuPrice': '12.34',
            'skuStock': '7',
            'skuOuterId': 'acme',
            'salePropKey': f"custom_-1--{-custom['items'][0]['value']}",
            'props': [
                {
                    'name': 'custom_-1',
                    'text': custom['items'][0]['text'],
                    'value': custom['items'][0]['value'],
                }
            ],
        },
        {
            **expected,
            'skuPrice': '15.50',
            'skuStock': '0',
            'salePropKey': f"custom_-1--{-custom['items'][1]['value']}",
            'props': [
                {
                    'name': 'custom_-1',
                    'text': custom['items'][1]['text'],
                    'value': custom['items'][1]['value'],
                }
            ],
        },
    ]
    assert {'customSaleProp', 'sku'} <= set(applied)
    assert page_models.validate_form_values(merged)['ok']
    assert model['formValues']['customSaleProp'][0]['items'] == []


def test_custom_sku_preserves_each_rows_native_material(custom_sku_inputs):
    state, model = custom_sku_inputs
    state.saleProp.append({
        'pid': '7', 'name': '刷毛材质', 'value': [
            {'vid': '31', 'text': '人造纤维'}, {'vid': '32', 'text': '尼龙'},
        ],
    })
    state.sku[0]['propPath'] = '-1:-6;7:32'
    state.sku[1]['propPath'] = '7:31;-1:-3'
    state.paramsArr = [{'key': '刷毛材质', 'val': '羊毛'}]
    defs = [
        {
            'key': 'skuParam_p-7', 'name': 'p-7', 'label': '刷毛材质',
            'ui_type': 'skuAsyncSelect', 'multiple': False, 'required': True,
            'options': [
                {'text': '人造纤维', 'value': '31'},
                {'text': '尼龙', 'value': '32'},
                {'text': '羊毛', 'value': '33'},
            ],
        },
        {
            'key': 'skuParam_p--1', 'name': 'p--1', 'label': '颜色分类',
            'ui_type': 'combobox', 'multiple': False, 'required': False,
            'options': [{'text': '白色', 'value': '41'}],
        },
    ]

    form = sku_matching.custom_sku_form(state, model, sku_param_defs=defs)
    assert [row['skuParam_p-7'] for row in form['sku']] == [
        {'text': '人造纤维', 'value': '31'}, {'text': '尼龙', 'value': '32'},
    ]
    assert [(row['skuPrice'], row['skuStock']) for row in form['sku']] == [
        ('12.34', '7'), ('15.50', '0'),
    ]
    assert form['sku'][0]['skuOuterId'] == 'acme'
    assert [item['text'] for item in form['customSaleProp'][0]['items']] == [
        '测试A', '测试B',
    ]
    match = sku_matching.match_sku(state, model, sku_param_defs=defs)
    assert [(group['pid'], group['dst_pid']) for group in match['groups']] == [
        ('-1', 'custom_-1'), ('7', 'skuParam_p-7'),
    ]
    assert [row['dst_vid'] for row in match['groups'][1]['values']] == ['31', '32']

    state.sku[0]['propPath'] = '-1:-3;7:32'
    with pytest.raises(listing_options.ListingOptionError, match='不能保留'):
        sku_matching.custom_sku_form(state, model, sku_param_defs=defs)


@pytest.mark.parametrize(
    'case, message',
    [
        ('length', '超过长度限制'),
        ('count', '数量超过'),
        ('missing_row', '规格与 SKU 组合不一致'),
    ],
)
def test_custom_sku_fails_closed_on_invalid_input(
    custom_sku_inputs, case, message
):
    state, model = custom_sku_inputs
    if case == 'length':
        state.saleProp[0]['value'][0]['text'] = '测' * 65
    elif case == 'count':
        model['formValues']['customSaleProp'][0]['maxValueItems'] = 1
    else:
        state.sku.pop()
    with pytest.raises(listing_options.ListingOptionError, match=message):
        sku_matching.custom_sku_form(state, model)
    assert message in sku_matching.match_sku(state, model)['error']


def test_custom_sku_length_counts_two_bytes_for_han_and_four_for_astral(
    custom_sku_inputs,
):
    state, model = custom_sku_inputs
    for text, valid in [
        ('测' * 64, True),
        ('测' * 65, False),
        ('😀' * 32, True),
        ('😀' * 33, False),
    ]:
        state.saleProp[0]['value'][0]['text'] = text
        if valid:
            assert len(sku_matching.custom_sku_form(state, model)['sku']) == 2
        else:
            with pytest.raises(
                listing_options.ListingOptionError, match='超过长度限制'
            ):
                sku_matching.custom_sku_form(state, model)


def test_sku_matching_retains_image_binding_and_requires_ambiguous_choice():
    state = GoodsState(
        title='示例商品',
        saleProp=[
            {
                'pid': '11',
                'name': ' Ｓｉｚｅ',
                'value': [
                    {
                        'vid': '21',
                        'text': 'L',
                        'image': 'https://img.alicdn.com/sku.jpg',
                    },
                ],
            }
        ],
        sku=[
            {'skuId': '901', 'propPath': '11:21', 'price': '2.50', 'store': 0}
        ],
    )
    model = {
        'formValues': {'title': '', 'sku': [], 'saleProp': {}},
        'saleProps': [
            {
                'pid': 12,
                'name': 'Size',
                'values': [
                    {'vid': 22, 'name': 'Ｌ'},
                    {'vid': 23, 'name': 'ｌ'},
                ],
            },
        ],
    }
    first = sku_matching.match_sku(state, model)['groups'][0]
    assert first['dst_pid'] == '12'
    assert first['values'][0]['dst_vid'] is None
    with pytest.raises(listing_options.ListingOptionError, match='尚未匹配'):
        sku_matching.apply_sku_mapping(state, model, {})
    mapped = sku_matching.apply_sku_mapping(
        state, model, {'11': {'vid:21': '23'}}
    )
    merged, _, _ = page_models.merge_form_values(
        model['formValues'], mapped.model_dump()
    )
    assert merged['saleProp'] == {
        '12': [
            {
                'value': '23',
                'text': 'ｌ',
                'image': 'https://img.alicdn.com/sku.jpg',
            }
        ],
    }
    assert merged['sku'] == [
        {
            'props': [
                {'id': '12', 'value': '23', 'name': 'Size', 'text': 'ｌ'}
            ],
            'skuPrice': '2.50',
            'skuStock': 0,
        }
    ]
    assert page_models.validate_form_values(merged)['ok']
    assert state.sku[0]['propPath'] == '11:21'


def test_release_settings_choose_images_and_trim_preserving_text():
    state = GoodsState(
        description='<p>A</p><img src="a"><img src="b"/><img src="c"><p>Z</p>',
        wirelessDesc=[
            {'type': 'text', 'value': 'A'},
            *[{'type': 'image', 'value': url} for url in ('a', 'b', 'c')],
        ],
        mainImage=['https://img.alicdn.com/main.jpg'],
        threeToFourImage=['https://img.alicdn.com/vertical.jpg'],
    )
    config = FixConfig(
        release_images=ReleaseImages(
            IsCustomMainImage=True,
            CustomMainImages=['https://img.alicdn.com/custom.jpg'],
            IsThreeFourImage=False,
            ReleaseHeaderImgRemove=1,
            ReleaseFooterImgRemove=1,
            ReleaseDownloadImgCount=1,
        )
    )
    fixed = apply_fix_chain(state, config).state
    assert fixed.mainImage == ['https://img.alicdn.com/custom.jpg']
    assert fixed.threeToFourImage == []
    assert (
        description_input(fixed, config.release_images).pc
        == '<p>A</p><img src="b"/><p>Z</p>'
    )
    assert description_input(fixed, config.release_images).mobile == [
        {'type': 'text', 'value': 'A'},
        {'type': 'image', 'value': 'b'},
    ]


async def test_category_routes_read_same_origin_children_and_tmall_props():
    class Page:
        url = 'https://sell.publish.tmall.com/tmall/publish.htm'

        async def evaluate(self, _script, url):
            query = parse_qs(urlsplit(url).query)
            if query['optType'] == ['categorySelectChildren']:
                assert query['parent_cid'] == ['123']
                return {
                    'data': {
                        'dataSource': [
                            {'value': '124', 'text': '示例类目', 'leaf': True},
                        ]
                    }
                }
            assert query == {'optType': ['selectProp'], 'catId': ['124']}
            return {
                'data': {
                    'saleProp': {'dataSource': [{'pid': 1, 'name': '颜色'}]}
                }
            }

    page = Page()
    assert await category_options.category_children(page, 'tmall', '123') == [
        {'id': '124', 'name': '示例类目', 'leaf': True},
    ]
    assert await category_options.category_children(page, 'taobao', '123') == []
    model = await category_options.target_property_model(
        page, 'tmall', '124', {}
    )
    assert model['saleProps'] == [{'pid': 1, 'name': '颜色'}]


async def test_picture_route_keeps_folder_item_and_multipart_contract(
    monkeypatch,
):
    download = AsyncMock(return_value=(b'image-bytes', 'image/jpeg'))
    monkeypatch.setattr(images, '_download', download)
    seen = []

    class FakeTransport:
        def __init__(self, *args, **kwargs):
            seen.append((args, kwargs))

    class FakeService:
        def __init__(self, **_kwargs):
            pass

        async def upload(self):
            return type(
                'Uploaded', (), {'url': 'https://img.alicdn.com/hosted.jpg'}
            )()

    monkeypatch.setattr(images, 'PageUploadTransport', FakeTransport)
    monkeypatch.setattr(images, 'UploadService', FakeService)
    regular = await images.url_picture_uploader(
        None, route=ImageRoute.REGULAR, folder_id=12
    )
    assert await regular('https://img.alicdn.com/a.jpg', item_id='100000000002')
    args, opts = seen[0]
    assert parse_qs(urlsplit(args[4]).query)['folderId'] == ['12']
    assert opts['fields']['item_id'] == '100000000002'
    assert opts['bytes_field_name'] == 'file'
    unavailable = await images.url_picture_uploader(
        None, route=ImageRoute.MEDIA
    )
    with pytest.raises(ValueError, match='MEDIA'):
        await unavailable('https://img.alicdn.com/a.jpg')
    assert len(seen) == 1
    download.assert_awaited_once()


async def test_build_sku_props_and_grant_status_wire_pipeline(monkeypatch):
    state = GoodsState(
        title='示例商品',
        saleProp=[
            {
                'pid': '11',
                'name': '颜色',
                'hasImage': True,
                'value': [
                    {
                        'vid': '21',
                        'text': '白色',
                        'image': 'https://img.alicdn.com/c.jpg',
                    }
                ],
            }
        ],
    )
    model = {
        'saleProps': [
            {
                'pid': '911',
                'name': '颜色',
                'values': [{'vid': '921', 'name': '白'}],
            }
        ]
    }
    unmatched_props = sku_matching.build_sku_props(state, model)
    assert unmatched_props[0].dst_pid == '911'
    assert unmatched_props[0].is_match is True
    assert unmatched_props[0].values[0].is_match is False
    report_fail = pipeline.validate_publish(
        PublishDraft(
            main_images={
                'main_1_1': (
                    TaoSoftPic(
                        picture_type=PictureType.MAIN_1_1,
                        picture_path='https://img.alicdn.com/m.jpg',
                    ),
                )
            },
            sku_props=unmatched_props,
        )
    )
    assert not report_fail.ok
    assert any(
        issue.code == 'unmatched_sku_value' for issue in report_fail.errors
    )

    matched_props = sku_matching.build_sku_props(
        state, model, {'11': {'vid:21': '921'}}
    )
    assert matched_props[0].values[0].dst_vid == '921'
    assert matched_props[0].values[0].is_match is True
    report_ok = pipeline.validate_publish(
        PublishDraft(
            main_images={
                'main_1_1': (
                    TaoSoftPic(
                        picture_type=PictureType.MAIN_1_1,
                        picture_path='https://img.alicdn.com/m.jpg',
                    ),
                )
            },
            sku_props=matched_props,
        )
    )
    assert report_ok.ok

    seen = []

    async def fake_cats(cookies, **_kw):
        seen.append(('cats', cookies))
        return type('R', (), {'ok': True, 'error': ''})()

    async def fake_brands(cookies, **_kw):
        seen.append(('brands', cookies))
        return type('R', (), {'ok': True, 'error': ''})()

    monkeypatch.setattr(submit_endpoints, 'fetch_grant_categories', fake_cats)
    monkeypatch.setattr(submit_endpoints, 'fetch_grant_brands', fake_brands)

    class _Ctx:
        async def cookies(self, _urls):
            return [{'name': '_m_h5_tk', 'value': 'tok_1'}]

    page = type('P', (), {'context': _Ctx()})()
    status = await category_options.read_grant_status(page)
    assert status['verified'] is True
    assert [tag for tag, _ in seen] == ['cats', 'brands']
