"""The seller edit reader's contract, using an in-memory page stand-in.

The read tests feed ``read_seller_listing`` the shape ``SELLER_LISTING_JS``
emits, and ``test_page_script_reads_the_form_whitelist`` runs that script for
real under Node against a synthetic ``window`` so the two stay in step.
"""

from copy import deepcopy
import json
import shutil
import subprocess

import pytest

from app.taobao_collect.seller_listing import (
    EDIT_PAGE_URL,
    SELLER_LISTING_FIELDS,
    SELLER_LISTING_JS,
    SellerListingError,
    merge_seller_listing,
    read_seller_listing,
)

pytestmark = pytest.mark.unit

_ITEM_ID = '123456789012'
_EDIT_URL = EDIT_PAGE_URL
_ITEM_URL = f'{_EDIT_URL}?itemId={_ITEM_ID}'


class _Page:
    def __init__(self, url=_ITEM_URL, result=None, *, redirect=None):
        self.url = url
        self.result = result
        self.redirect = redirect
        self.evaluations = []

    async def evaluate(self, expression, item_id):
        self.evaluations.append((expression, item_id))
        if isinstance(self.result, Exception):
            raise self.result
        if self.redirect is not None:
            self.url = self.redirect
        return self.result


def _page_result(**fields):
    """What ``SELLER_LISTING_JS`` returns for a minimal valid form."""
    return {
        'status': 'ok',
        'listing': {
            'title': '合成商品',
            'category': {'id': '123', 'name': '测试类目', 'path': []},
            'main_images': [],
            'price': '',
            'quantity': 0,
            'sku': [],
            'sale_prop': None,
            'cat_prop': None,
            'outer_id': '',
            'desc_html': '',
            'wireless_desc': None,
            'shipping_area': {
                'type': '', 'warehouse_type': None, 'text': '', 'value': '',
            },
            'shipping_methods': [],
            'shipping_template': {'id': '', 'text': ''},
            'weight_kg': '',
            'sub_stock': None,
            'tm_delivery_time': '',
            **fields,
        },
    }


@pytest.mark.asyncio
async def test_read_returns_only_bounded_business_fields():
    html = '<p>详情</p><img src="//img.alicdn.com/demo/detail.jpg">'
    page = _Page(
        f'{_EDIT_URL}?fromAIPublish=true&itemId={_ITEM_ID}',
        _page_result(
            title='合成商品',
            category={
                'id': '123',
                'name': '测试类目',
                'path': ['一级', '测试类目'],
            },
            main_images=[
                {
                    'url': '//img.alicdn.com/demo/main.jpg?resize=small',
                    'width': 800,
                    'height': 800,
                    'pix': '800x800',
                },
                {'url': 'javascript:void(0)', 'width': 0, 'height': 0, 'pix': ''},
            ],
            price='19.90',
            quantity=0,
            sku=[{
                'skuId': '501',
                'props': [{
                    'id': '11',
                    'name': '颜色',
                    'value': '21',
                    'text': '蓝',
                }],
                'skuPrice': '19.90',
                'skuStock': 0,
                'skuOuterId': 'SKU-BLUE',
            }],
            sale_prop={
                '11': [{'value': '21', 'text': '蓝'}],
                '12': {'value': [{'id': '22', 'text': '大'}]},
            },
            cat_prop={'p-13': {'name': '材质', 'value': '涤纶'}},
            outer_id='DEMO-100',
            desc_html=html,
            wireless_desc=[{'type': 'text', 'value': '移动详情'}],
            shipping_area={
                'type': 'area',
                'warehouse_type': 1,
                'text': '浙江省 杭州市',
                'value': '330100',
            },
            shipping_methods=['2'],
            shipping_template={'id': '77', 'text': '测试运费模板'},
            weight_kg='0.45',
            sub_stock=0,
            tm_delivery_time='48',
        ),
    )

    snapshot = await read_seller_listing(page, int(_ITEM_ID))

    assert page.evaluations == [(SELLER_LISTING_JS, _ITEM_ID)]
    assert snapshot == {
        'item_id': _ITEM_ID,
        'title': '合成商品',
        'category': {
            'id': '123',
            'name': '测试类目',
            'path': ['一级', '测试类目'],
        },
        'main_images': [{
            'url': 'https://img.alicdn.com/demo/main.jpg',
            'width': 800,
            'height': 800,
            'pix': '800x800',
        }],
        'price': '19.90',
        'quantity': 0,
        'sku': [{
            'skuId': '501',
            'props': [{
                'id': '11',
                'name': '颜色',
                'value': '21',
                'text': '蓝',
            }],
            'skuPrice': '19.90',
            'skuStock': 0,
            'skuOuterId': 'SKU-BLUE',
        }],
        'sale_prop': {
            '11': [{'value': '21', 'text': '蓝'}],
            '12': {'value': [{'id': '22', 'text': '大'}]},
        },
        'cat_prop': {'p-13': {'name': '材质', 'value': '涤纶'}},
        'outer_id': 'DEMO-100',
        'desc_html': html,
        'wireless_desc': [{'type': 'text', 'value': '移动详情'}],
        'shipping_area': {
            'type': 'area',
            'warehouse_type': 1,
            'text': '浙江省 杭州市',
            'value': '330100',
        },
        'shipping_methods': ['2'],
        'shipping_template': {'id': '77', 'name': '测试运费模板'},
        'weight_kg': '0.45',
        'sub_stock': 0,
        'delivery_time': '48',
    }
    assert set(snapshot) <= set(SELLER_LISTING_FIELDS)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'url',
    [
        _EDIT_URL,
        f'{_EDIT_URL}?itemId=222222',
        f'{_ITEM_URL}&itemId={_ITEM_ID}',
        f'{_ITEM_URL}&%69temId=',
        f'{_ITEM_URL}&copyItem',
        f'{_ITEM_URL}&%63opyItem=0',
        f'{_ITEM_URL}&fromAIPublish=true&fromAIPublish=true',
        f'{_ITEM_URL}&other=true',
        f'{_ITEM_URL}#copyItem=1',
        _ITEM_URL.replace('https:', 'http:'),
        _ITEM_URL.replace('taobao.com/', 'taobao.com:443/'),
        _ITEM_URL.replace('taobao.com/', 'taobao.com.example.org/'),
        _ITEM_URL.replace('https://', 'https://account@'),
        _ITEM_URL.replace('publish.htm', 'copy.htm'),
        _ITEM_URL.replace('/sell/v2/publish.htm', '/sell/v2/publish.htm/'),
        _ITEM_URL + '?itemId=' + _ITEM_ID,
        'https://login.taobao.com/',
        'https://item.upload.taobao.com/_____tmd_____/punish',
        'about:blank',
    ],
)
async def test_read_rejects_unbound_urls_before_evaluating(url):
    page = _Page(url, _page_result())

    with pytest.raises(SellerListingError):
        await read_seller_listing(page, _ITEM_ID)

    assert page.evaluations == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'url',
    [
        _ITEM_URL,
        f'{_EDIT_URL}?fromAIPublish=true&itemId={_ITEM_ID}',
        f'{_EDIT_URL}?itemId={_ITEM_ID}&fromAIPublish=false',
        f'{_ITEM_URL}#',
        f'{_ITEM_URL}#top',
    ],
)
async def test_read_accepts_the_edit_page_for_the_requested_item(url):
    page = _Page(url, _page_result())

    assert (await read_seller_listing(page, _ITEM_ID))['item_id'] == _ITEM_ID
    assert len(page.evaluations) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('item_id', [True, '12&copyItem=1', '１２３', ''])
async def test_read_rejects_invalid_item_ids(item_id):
    page = _Page(result=_page_result())

    with pytest.raises(SellerListingError):
        await read_seller_listing(page, item_id)

    assert page.evaluations == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'result',
    [
        None,
        {'status': 'blocked', 'listing': _page_result()['listing']},
        {'status': 'url'},
        {'status': 'unavailable'},
        {'status': 'too_large'},
        {'listing': _page_result()['listing']},
        _page_result(title='  '),
        _page_result(category={'id': 'unknown', 'name': '测试类目'}),
        _page_result(category={'name': '测试类目'}),
        _page_result(main_images=[{}] * 10_000),
        _page_result(desc_html='文' * 2_100_000),
    ],
)
async def test_read_fails_closed_on_gate_or_unusable_result(result):
    with pytest.raises(SellerListingError):
        await read_seller_listing(_Page(result=result), _ITEM_ID)


@pytest.mark.asyncio
async def test_read_discards_a_stale_result_after_redirect():
    page = _Page(result=_page_result(), redirect='https://login.taobao.com/')

    with pytest.raises(SellerListingError):
        await read_seller_listing(page, _ITEM_ID)


@pytest.mark.asyncio
async def test_read_does_not_forward_browser_error_text():
    page = _Page(result=RuntimeError('example private browser error'))

    with pytest.raises(SellerListingError) as error:
        await read_seller_listing(page, _ITEM_ID)

    assert 'example private browser error' not in str(error.value)
    assert error.value.__suppress_context__


@pytest.mark.asyncio
async def test_read_omits_unusable_optional_fields():
    page = _Page(result=_page_result(
        price='price range',
        quantity=-1,
        main_images=[{'url': 'javascript:void(0)'}],
        shipping_template={'id': '', 'text': '请选择运费模板'},
        weight_kg='-1',
        outer_id='   ',
        tm_delivery_time='  ',
    ))

    assert await read_seller_listing(page, _ITEM_ID) == {
        'item_id': _ITEM_ID,
        'title': '合成商品',
        'category': {'id': '123', 'name': '测试类目'},
    }


def _form():
    """A synthetic ``window.Json.models.formValues`` in the documented shape."""
    return {
        'category': {
            'categorySelect': {
                'id': 123,
                'name': '测试类目',
                'path': ['一级', '测试类目'],
            }
        },
        'title': ' 合成商品 ',
        'mainImagesGroup': {
            'images': [
                {
                    'url': '//img.alicdn.com/demo/main.jpg',
                    'width': 800,
                    'height': 800,
                    'pix': '800x800',
                }
            ]
        },
        'price': '19.90',
        'quantity': 0,
        'sku': [{
            'props': [{
                'id': 11, 'name': '颜色', 'value': 21, 'text': '蓝',
            }],
            'skuPrice': '19.90',
            'skuStock': 0,
            'skuOuterId': 'SKU-BLUE',
            'skuId': 501,
        }],
        'saleProp': {'11': [{'value': '21', 'text': '蓝'}]},
        'catProp': {'p-13': {'name': '材质', 'value': '涤纶'}},
        'outerId': 'DEMO-100',
        'desc': '<p>详情</p>',
        'wirelessDesc': '[{"type":"text","value":"移动详情"}]',
        'shippingArea': {
            'type': 'area',
            'warehouseType': 1,
            'value': {'text': '浙江省 杭州市', 'value': '330100'},
        },
        'tbExtractWay': {
            'value': ['2'],
            'template': 'template-77',
        },
        'deliverWeight': '0.45',
        'subStock': 0,
        'tmDeliveryTime': '48',
        '_tb_token_': 'never-leave-the-page',
        'userId': 9999,
        'descRepublicOfSell': {'secret': 'never-leave-the-page'},
    }


_NODE_RUNNER = r"""
const fs = require('fs');
const vm = require('vm');
const input = JSON.parse(fs.readFileSync(0, 'utf8'));
const box = {
  getAttribute(name) {
    return name === 'aria-valuetext' ? input.valuetext : null;
  },
};
const document = {
  querySelector(selector) {
    return selector === '#sell-field-tbExtractWay [role=combobox]' ? box : null;
  },
};
const window = {
  Json: {models: {formValues: input.form}},
  location: {href: input.href},
};
const sandbox = {
  window, document, URL, JSON, Number, String, Array, Object, Error,
};
vm.createContext(sandbox);
vm.runInContext(
  'globalThis.__read = (' + input.script + ');', sandbox, {filename: 'page.js'}
);
process.stdout.write(JSON.stringify(sandbox.__read(input.itemId)));
"""


@pytest.mark.skipif(shutil.which('node') is None, reason='node is not installed')
@pytest.mark.parametrize(
    'href',
    [
        _ITEM_URL,
        f'{_EDIT_URL}?fromAIPublish=true&itemId={_ITEM_ID}',
        f'{_EDIT_URL}?itemId={_ITEM_ID}&fromAIPublish=false',
    ],
)
def test_page_script_reads_the_form_whitelist(href):
    result = _run_page_script(_form(), href, _ITEM_ID, '测试运费模板')

    assert result['status'] == 'ok'
    assert result['listing'] == {
        'title': '合成商品',
        'category': {
            'id': '123', 'name': '测试类目', 'path': ['一级', '测试类目'],
        },
        'main_images': [{
            'url': '//img.alicdn.com/demo/main.jpg',
            'width': 800, 'height': 800, 'pix': '800x800',
        }],
        'price': '19.90',
        'quantity': 0,
        'sku': [{
            'skuId': '501',
            'skuPrice': '19.90',
            'skuStock': 0,
            'skuOuterId': 'SKU-BLUE',
            'props': [{
                'id': '11', 'name': '颜色', 'value': '21', 'text': '蓝',
            }],
        }],
        'sale_prop': {'11': [{'value': '21', 'text': '蓝'}]},
        'cat_prop': {'p-13': {'name': '材质', 'value': '涤纶'}},
        'outer_id': 'DEMO-100',
        'desc_html': '<p>详情</p>',
        'wireless_desc': [{'type': 'text', 'value': '移动详情'}],
        'shipping_area': {
            'type': 'area',
            'warehouse_type': 1,
            'text': '浙江省 杭州市',
            'value': '330100',
        },
        'shipping_methods': ['2'],
        'shipping_template': {'id': 'template-77', 'text': '测试运费模板'},
        'weight_kg': '0.45',
        'sub_stock': 0,
        'tm_delivery_time': '48',
    }
    assert 'never-leave-the-page' not in json.dumps(result, ensure_ascii=False)
    assert '9999' not in json.dumps(result)


@pytest.mark.skipif(shutil.which('node') is None, reason='node is not installed')
@pytest.mark.parametrize(
    'href',
    [
        f'{_EDIT_URL}?itemId=222222',
        f'{_ITEM_URL}&itemId={_ITEM_ID}',
        f'{_ITEM_URL}&copyItem=1',
        f'{_ITEM_URL}&%63opyItem=1',
        f'{_ITEM_URL}&fromAIPublish=true&fromAIPublish=true',
        f'{_ITEM_URL}&other=true',
        f'{_ITEM_URL}?itemId={_ITEM_ID}',
        f'{_ITEM_URL}#copyItem=1',
        'https://login.taobao.com/',
    ],
)
def test_page_script_refuses_a_page_that_is_not_the_item(href):
    result = _run_page_script(_form(), href, _ITEM_ID, '')

    assert result == {'status': 'url'}


@pytest.mark.skipif(shutil.which('node') is None, reason='node is not installed')
@pytest.mark.parametrize(
    'form',
    [
        None,
        {},
        {'title': '只有标题'},
        {'title': '  ', 'category': {'categorySelect': {'id': 1}}},
        {'title': '标题', 'category': {}},
        {'title': '标题', 'category': {'categorySelect': {'id': ''}}},
    ],
)
def test_page_script_refuses_a_form_with_no_listing(form):
    result = _run_page_script(form, _ITEM_URL, _ITEM_ID, '')

    assert result == {'status': 'unavailable'}


@pytest.mark.skipif(shutil.which('node') is None, reason='node is not installed')
def test_page_script_refuses_an_oversized_form():
    form = _form()
    form['desc'] = '文' * 2_100_000

    assert _run_page_script(form, _ITEM_URL, _ITEM_ID, '') == {
        'status': 'too_large',
    }


def _run_page_script(form, href, item_id, valuetext):
    payload = json.dumps({
        'script': SELLER_LISTING_JS,
        'form': form,
        'href': href,
        'itemId': item_id,
        'valuetext': valuetext,
    }, ensure_ascii=False)
    proc = subprocess.run(
        ['node', '-e', _NODE_RUNNER],
        input=payload,
        capture_output=True,
        encoding='utf-8',
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_merge_maps_nonempty_fields_without_promoting_square_images():
    existing = {
        'item_id': _ITEM_ID,
        'title': '旧标题',
        'category_id': '25',
        'mainImage': ['https://example.com/old.jpg'],
        'images_3_4': ['https://example.com/vertical.jpg'],
        'stock': 99,
        'sold': 14,
        'source': 'ice_ssr',
        'outer_id': 'OLD-SKU',
        'props': [{'name': '材质', 'values': ['棉']}],
        'desc': {'pc_url': 'https://example.com/detail', 'extra': 'keep'},
        'delivery': {'freight': 'keep'},
    }
    listing = {
        'item_id': _ITEM_ID,
        'title': '新标题',
        'category': {'id': '123', 'name': '测试类目', 'path': ['一级', '二级']},
        'main_images': [{
            'url': 'https://img.alicdn.com/demo/square.jpg',
            'width': 800,
            'height': 800,
        }],
        'quantity': 0,
        'price': '29.00',
        'outer_id': ' ',
        'desc_html': '<img src="//img.alicdn.com/demo/detail.jpg">',
        'shipping_area': {'text': '浙江省 杭州市', 'value': '330100'},
        'shipping_template': {'id': '77', 'name': '测试运费模板'},
        'weight_kg': '0.45',
        'delivery_time': '48',
    }
    old = deepcopy(existing)
    fresh = deepcopy(listing)

    merged = merge_seller_listing(existing, listing)

    assert merged['title'] == '新标题'
    assert merged['category_id'] == '123'
    assert merged['category_name'] == '测试类目'
    assert merged['category_path'] == ['一级', '二级']
    assert merged['mainImage'] == merged['images'] == [
        'https://img.alicdn.com/demo/square.jpg'
    ]
    assert merged['images_3_4'] == ['https://example.com/vertical.jpg']
    assert merged['stock'] == 0
    assert merged['price'] == '29.00'
    assert merged['outer_id'] == 'OLD-SKU'
    assert merged['seller_editable'] is True
    assert merged['send_city'] == '浙江省 杭州市'
    assert merged['desc'] == {
        'pc_url': 'https://example.com/detail',
        'extra': 'keep',
        'html': '<img src="//img.alicdn.com/demo/detail.jpg">',
        'images': ['https://img.alicdn.com/demo/detail.jpg'],
    }
    assert merged['source'] == 'ice_ssr'
    assert merged['sold'] == 14
    assert merged['props'] == [{'name': '材质', 'values': ['棉']}]
    assert merged['delivery'] == {'freight': 'keep'}
    assert merged['seller_listing']['shipping_template'] == {
        'id': '77',
        'name': '测试运费模板',
    }
    assert merged['seller_listing']['weight_kg'] == '0.45'
    assert merged['seller_listing']['delivery_time'] == '48'
    assert existing == old
    assert listing == fresh
    assert 'images_3_4' not in merge_seller_listing({}, listing)


def test_merge_maps_sku_rows_without_losing_legacy_extras():
    existing = {
        'item_id': _ITEM_ID,
        'skus': [{'skuId': '501', 'origin_price': '32.00', 'quantity': 99}],
        'sku': [{'skuId': '501', 'store': 99, 'skuType': 'OLD-SKU'}],
        'sku_props': [{
            'pid': '11',
            'name': '旧颜色',
            'hasImage': 'true',
            'values': [{'vid': '21', 'image': 'https://example.com/blue.jpg'}],
        }],
    }
    listing = {
        'item_id': _ITEM_ID,
        'sku': [{
            'skuId': '501',
            'props': [{'id': '11', 'name': '颜色', 'value': '21', 'text': '蓝'}],
            'skuPrice': '19.90',
            'skuStock': 0,
            'skuOuterId': 'SKU-BLUE',
        }],
        'sale_prop': {'11': [{'value': '21', 'text': '蓝'}]},
        'cat_prop': {'p-13': {'name': '材质', 'value': '涤纶'}},
    }

    merged = merge_seller_listing(existing, listing)

    assert merged['skus'] == [{
        'skuId': '501',
        'origin_price': '32.00',
        'quantity': 0,
        'propPath': '11:21',
        'price': '19.90',
        'outer_id': 'SKU-BLUE',
    }]
    assert merged['sku'][0]['store'] == 0
    assert merged['sku'][0]['skuType'] == 'SKU-BLUE'
    assert merged['sku_props'] == [{
        'pid': '11',
        'name': '颜色',
        'hasImage': 'true',
        'values': [{
            'vid': '21',
            'name': '蓝',
            'image': 'https://example.com/blue.jpg',
        }],
    }]
    assert merged['sale_props'] == [{'name': '颜色', 'values': ['蓝']}]
    assert merged['seller_listing']['sku'] == listing['sku']
    assert merged['seller_listing']['sale_prop'] == listing['sale_prop']
    assert merged['seller_listing']['cat_prop'] == listing['cat_prop']


def test_merge_preserves_existing_nonempty_values_on_partial_reads():
    existing = {
        'item_id': _ITEM_ID,
        'price': '19.90',
        'images': ['https://example.com/main.jpg'],
        'skus': [{'skuId': '501'}],
        'sku_props': [{'pid': '11', 'name': '旧颜色', 'values': []}],
        'desc': {'images': ['https://example.com/detail.jpg']},
        'seller_listing': {
            'item_id': _ITEM_ID,
            'weight_kg': '0.45',
            'shipping_template': {'id': '77', 'name': '旧运费模板'},
        },
    }
    listing = {
        'item_id': _ITEM_ID,
        'main_images': [],
        'sku': [],
        'wireless_desc': [{'type': 'image', 'value': '//example.com/mobile.jpg'}],
        'shipping_template': {'id': '77'},
    }

    merged = merge_seller_listing(existing, listing)

    for key in ('price', 'images', 'skus', 'sku_props', 'desc'):
        assert merged[key] == existing[key]
    assert merged['seller_listing']['weight_kg'] == '0.45'
    assert merged['seller_listing']['shipping_template'] == {
        'id': '77',
        'name': '旧运费模板',
    }
    assert merged['seller_listing']['wireless_desc'] == listing['wireless_desc']
    assert merge_seller_listing(existing, {
        'item_id': _ITEM_ID,
        'shipping_template': {'id': '88', 'name': '新运费模板'},
    })['seller_listing']['shipping_template'] == {
        'id': '88', 'name': '新运费模板',
    }


def test_merge_does_not_mutate_the_nested_values_it_shares():
    existing = {
        'item_id': _ITEM_ID,
        'skus': [{'skuId': '501', 'quantity': 99}],
        'sku_props': [{
            'pid': '11', 'values': [{'vid': '21', 'image': 'https://e.com/b.jpg'}],
        }],
        'desc': {'images': ['https://example.com/detail.jpg']},
    }
    listing = {
        'item_id': _ITEM_ID,
        'sku': [{'skuId': '501', 'skuStock': 0, 'props': [
            {'id': '11', 'value': '21', 'text': '蓝'},
        ]}],
        'desc_html': '<img src="//img.alicdn.com/demo/new.jpg">',
    }
    old = deepcopy(existing)

    merged = merge_seller_listing(existing, listing)

    assert existing == old
    merged['skus'][0]['quantity'] = 1
    merged['desc']['images'].append('https://example.com/x.jpg')
    assert existing == old


def test_merge_rejects_a_different_existing_item():
    with pytest.raises(SellerListingError):
        merge_seller_listing({'itemId': '222222'}, {'item_id': _ITEM_ID})


def test_merge_rejects_a_listing_without_an_item_id():
    with pytest.raises(SellerListingError):
        merge_seller_listing({}, {'title': '无编号'})
