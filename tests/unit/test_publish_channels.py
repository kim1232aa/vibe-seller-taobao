"""Publish channels: page model merge, local wire, channel-2 X5, relay.

Each wire fact asserted here names the disassembly address it came from.
"""

from __future__ import annotations

import asyncio
import base64
import json
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms

try:  # cryptography >= 43 moved CFB to ``decrepit``.
    from cryptography.hazmat.decrepit.ciphers.modes import CFB
except ImportError:  # pragma: no cover - older cryptography only
    from cryptography.hazmat.primitives.ciphers.modes import CFB

from fastapi import HTTPException
import httpx
import pytest

from app.main_3_4.http_qianniu import UploadedImage
from app.routers.publish import (
    PublishExecuteRequest,
    resolve_publish_channel,
)
from app.taobao_publish import (
    cloud_relay as relay,
    form_post,
    page_models,
    submit_endpoints,
    upload_service,
    url_image_loader,
    warehouse,
)
from app.taobao_publish.cloud_relay import (
    CloudRelayClient,
    RelayDecryptError,
    decode_relay_body,
    rx_cfb_decrypt,
)
from app.taobao_publish.descriptions import pc_image_sources
from app.taobao_publish.duotao_channel import (
    DuotaoChannel,
    scan_x5,
    x5_note,
)
from app.taobao_publish.fixes import FixConfig
from app.taobao_publish.listing_options import (
    ListingChoices,
    read_listing_options,
)
from app.taobao_publish.local_channel import LocalQianniuChannel
from app.taobao_publish.payload_dto import GoodsState
from app.taobao_publish.release_content import description_input
from app.taobao_publish.upload_gate import UploadGate
from app.taobao_publish.upload_transport import PAGE_UPLOAD_JS

pytestmark = pytest.mark.unit


def _state(**overrides):
    base = {
        'sourceId': '100000000001',
        'platform': 'taobao',
        'title': '测试商品',
        'cateId': '50010850',
        'mainImage': ['https://img.alicdn.com/a.jpg'],
        'threeToFourImage': ['https://img.alicdn.com/a34.jpg'],
        'saleProp': [
            {
                'pid': '1627207',
                'name': '颜色分类',
                'value': [{'vid': '1', 'text': '白色'}],
            }
        ],
        'stock': 10,
        'sku': [{'skuId': '901', 'price': '36.9', 'store': 10}],
        'description': [{'url': 'https://img.alicdn.com/d1.jpg'}],
        'editWeight': {'long': 200, 'width': 150, 'height': 40, 'weight': 0.3},
    }
    base.update(overrides)
    return GoodsState.model_validate(base)


def test_form_merge_preserves_sku_picture_and_video_slots():
    source_picture = 'https://img.alicdn.com/sku-red.jpg'
    video = 'https://cloud.video.taobao.com/example.mp4'
    state = _state(
        videoUrl=video, videoId='100000000013',
        sku=[{'props': [{'name': 'p-1', 'value': 1}], 'store': 0,
              'price': '36.90', 'image': source_picture}],
    )
    form, applied, unsupported = page_models.merge_form_values(
        {'saleProp': {}, 'sku': [{'props': [], 'skuPicture': []}],
         'threeToFourImages': [],
         'videoInfo': '', 'video': {'url': '', 'videoId': '', 'type': 'main'}},
        state.model_dump(),
    )
    assert form['sku'][0]['skuPicture'] == [{'url': source_picture}]
    assert form['sku'][0]['skuStock'] == 0
    assert form['videoInfo'] == video
    assert form['video'] == {'url': video, 'videoId': '100000000013', 'type': 'main'}
    assert {'videoInfo', 'video'} <= set(applied)
    assert not unsupported


def test_form_merge_reports_dropped_portrait_and_outer_id():
    # Target page has no 3:4 slot and no outerId slot: collected values must be
    # surfaced as unsupported instead of silently dropped.
    state = _state(huoHao='HH-DEMO-001')
    form, applied, unsupported = page_models.merge_form_values(
        {'saleProp': {}, 'sku': [{'props': [], 'skuPicture': []}]},
        state.model_dump(),
    )
    assert 'threeToFourImage' in unsupported
    assert 'outerId' in unsupported
    assert 'threeToFourImages' not in form


def test_native_sku_does_not_copy_another_variant_image_or_attributes():
    red = 'https://img.alicdn.com/red.jpg'
    red_props = [{'id': 'p-1', 'value': '11', 'text': '红色'}]
    blue_props = [{'id': 'p-1', 'value': '22', 'text': '蓝色'}]
    merged, _, _ = page_models.merge_form_values(
        {'saleProp': {}, 'sku': [{
            'props': red_props, 'skuPicture': [{'url': red}],
            'skuParam_p-7': {'value': 'acme'},
        }]},
        {'sku': [
            {'props': red_props, 'image': red, 'price': '10', 'store': 0},
            {'props': blue_props, 'price': '12', 'store': 9},
        ]},
    )
    first, second = merged['sku']
    assert first['skuPicture'] == [{'url': red}]
    assert first['skuParam_p-7'] == {'value': 'acme'}
    assert not second.get('skuPicture')
    assert 'skuParam_p-7' not in second
    assert second['props'] == blue_props


def test_collected_description_value_rows_keep_text_and_image():
    url = 'https://img.alicdn.com/detail.jpg'
    state = _state(description=[
        {'type': 'text', 'value': '部件 A & B'},
        {'type': 'image', 'value': url},
    ])
    description = description_input(state, FixConfig().release_images)
    assert description.pc == f'<p>部件 A &amp; B</p><img src="{url}">'


def test_incomplete_description_html_keeps_all_collected_images_in_order():
    urls = [f'https://img.alicdn.com/description-{i}.jpg' for i in range(1, 4)]
    state = _state(
        pcDescription=f'<p>保留的商品说明</p><img src="{urls[1]}" alt="商品细节">',
        description=urls,
    )
    description = description_input(state, FixConfig().release_images)

    assert pc_image_sources(description.pc) == tuple(urls)
    assert '<p>保留的商品说明</p>' in description.pc
    assert 'alt="商品细节"' in description.pc


class _FakePage:
    def __init__(self, models, reply=None):
        self._models = models
        self._reply = reply or {
            'success': True,
            'data': {'itemNewId': '998877'},
        }
        self.url = 'https://item.upload.taobao.com/sell/v2/publish.htm'
        self.sent = None
        self.native_sent = None
        self.x5 = {'value': '', 'source': ''}

        page = self

        class _Ctx:
            async def cookies(self, _urls=None):
                host = urlsplit(page.url).hostname
                return [
                    {
                        'name': name,
                        'value': value,
                        'domain': host,
                        'path': '/',
                    }
                    for name, value in (
                        ('_tb_token_', 'tb'),
                        ('x-gpf-render-trace-id', 'render'),
                        ('x-xsrf-token', 'xsrf'),
                    )
                ]

        self.context = _Ctx()

    async def goto(self, url, **_kw):
        self.url = url
        return SimpleNamespace(status=200)

    async def content(self):
        return '<html></html>'

    async def evaluate(self, script, arg=None):
        if 'x5secdata' in script:
            return self.x5
        if script == page_models.READ_LIVE_FIELD_JS:
            return {'found': False}
        if script == page_models.NATIVE_SUBMIT_JS:
            if not self._models.get('native_submit'):
                # Mirrors the real script on a page with no GlobalStore.
                return {'available': False, 'reason': 'page_runtime_missing'}
            self.native_sent = arg
            if 'native_response' in self._models:
                return self._models['native_response']
            return {
                'available': True,
                'status': None,
                'body': json.dumps(self._reply),
            }
        if 'formValues' in script:
            return self._models
        self.sent = arg
        return {'status': 200, 'body': json.dumps(self._reply)}


def _models(**extra):
    return {
        'found': True,
        'source': 'test',
        'auctionType': 'b',
        'formValues': {
            'title': '',
            'saleProp': [],
            'sku': [],
            'images': [],
            **extra,
        },
    }


# --- page model -------------------------------------------------------------


def test_merge_only_writes_existing_slots():
    form_values = {
        'title': '',
        'saleProp': [],
        'sku': [],
        'images': [],
        'deliverWeight': {'template': 'keep-me'},
    }
    square = UploadedImage(
        'https://img.alicdn.com/a.jpg',
        '1000x1000',
        1000,
        1000,
        'a.jpg',
        12345,
        '100000000002',
        '0',
    )
    merged, applied, _ = page_models.merge_form_values(
        form_values, _state().model_dump(), square_pictures=(square,)
    )
    assert merged['title'] == '测试商品'
    assert merged['saleProp'] and merged['sku']
    assert merged['images'] == [
        {
            'url': 'https://img.alicdn.com/a.jpg',
            'pix': '1000x1000',
            'name': 'a.jpg',
            'id': '100000000002',
            'size': '12345',
            'folderId': '0',
        }
    ]
    assert merged['deliverWeight']['template'] == 'keep-me'
    assert 'title' in applied


def test_merge_does_not_invent_dimensions_for_url_only_images():
    merged, _, _ = page_models.merge_form_values(
        {'images': [], 'threeToFourImages': []}, _state().model_dump()
    )
    assert merged['images'] == [{'url': 'https://img.alicdn.com/a.jpg'}]
    assert merged['threeToFourImages'] == [
        {'url': 'https://img.alicdn.com/a34.jpg'}
    ]


def test_merge_does_not_create_unknown_slots():
    merged, applied, _ = page_models.merge_form_values(
        {'title': ''}, _state().model_dump()
    )
    assert merged == {'title': '测试商品'}
    assert applied == ['title']


def test_validate_rejects_empty_required_slots():
    report = page_models.validate_form_values({'title': ''})
    assert report['ok'] is False
    assert {e['code'] for e in report['errors']} == {
        'title_missing',
        'sale_prop_missing',
        'sku_missing',
    }


# --- local wire (Submit @0x9a3f20, TfxUnlinkByEdit @0x9a9aa0) ---------------


@pytest.mark.asyncio
async def test_local_submit_uses_page_native_submit_pipeline():
    model = {
        **_models(
            saleProp={},
            mainImagesGroup={'images': []},
            customSaleProp=[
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
        ),
        'native_submit': True,
    }
    del model['formValues']['images']

    class Page(_FakePage):
        async def evaluate(self, script, arg=None):
            if script == page_models.READ_SKU_ATTRIBUTES_JS:
                return {
                    'skuParam_p-20819': {
                        'label': '形状',
                        'uiType': 'skuAsyncSelect',
                        'required': True,
                        'dataSource': [{'name': '多切面', 'value': '37310188'}],
                    }
                }
            return await super().evaluate(script, arg)

    page = Page(model)
    state = _state(
        paramsArr=[{'key': '形状', 'val': ['多切面']}],
        sku=[
            {
                'skuId': '901',
                'propPath': '1627207:1',
                'price': '36.9',
                'store': 10,
            }
        ],
    )
    result = await LocalQianniuChannel().execute_publish(page, state)
    assert result.status == 'published', result.reasons
    assert page.sent is None, 'direct fetch must not bypass pageState.submit'
    assert page.native_sent['expectedUrl'].endswith('/sell/v2/submit.htm')
    values = page.native_sent['values']
    assert values['title'] == '测试商品'
    assert values['mainImagesGroup']['images'][0]['url'].endswith('/a.jpg')
    assert values['customSaleProp'][0]['items'][0]['text'] == '白色'
    assert values['sku'][0]['skuPrice'] == '36.9'
    assert values['sku'][0]['skuParam_p-20819'] == {
        'text': '多切面',
        'value': '37310188',
    }
    assert page.native_sent['extraData'] == {}


@pytest.mark.asyncio
async def test_local_submit_fails_closed_when_global_store_contract_mismatches():
    page = _FakePage({
        **_models(),
        'native_submit': True,
        'native_response': {
            'available': False,
            'reason': 'submit_url_mismatch',
        },
    })
    result = await LocalQianniuChannel().execute_publish(page, _state())
    assert result.status == 'failed'
    assert 'submit_url_mismatch' in result.reasons[0]
    assert page.sent is None


@pytest.mark.asyncio
async def test_local_submit_reports_native_frontend_form_error():
    page = _FakePage({
        **_models(),
        'native_submit': True,
        'native_response': {
            'available': True,
            'status': 422,
            'frontendValidation': True,
            'body': json.dumps({
                'models': {
                    'globalMessage': {'type': 'error'},
                    'formError': {
                        'sku': {'message': [{'msg': '测试A：形状不能为空。'}]}
                    },
                }
            }),
        },
    })
    result = await LocalQianniuChannel().execute_publish(page, _state())
    assert result.status == 'failed'
    assert 'sku: 测试A：形状不能为空。' in result.reasons[0]
    assert page.sent is None


@pytest.mark.asyncio
async def test_local_submit_native_backfill_only_writes_description_and_edit_ids():
    calls = []

    class Page(_FakePage):
        async def evaluate(self, script, arg=None):
            res = await super().evaluate(script, arg)
            if script == page_models.NATIVE_SUBMIT_JS:
                calls.append(arg)
            return res

    page = Page({**_models(desc='', wirelessDesc=[]), 'native_submit': True})

    async def upload(url, *, item_id=None, picture_type=None):
        return f'https://img.alicdn.com/hosted/{item_id}/{picture_type}.jpg'

    result = await LocalQianniuChannel(picture_uploader=upload).execute_publish(
        page,
        _state(
            pcDescription='<p><img src="https://img.alicdn.com/d1.jpg"></p>',
            wirelessDesc=[
                {'type': 'image', 'value': '//img.alicdn.com/d2.jpg'}
            ],
        ),
    )
    assert result.status == 'published', result.reasons
    assert len(calls) == 2
    edit_call = calls[1]
    assert edit_call['extraData'] == {
        'itemId': '998877',
        'copyItemMode': submit_endpoints.COPY_ITEM_MODE_EDIT,
    }
    assert set(edit_call['values']) == {'desc', 'wirelessDesc'}
    assert '998877/pc_desc.jpg' in edit_call['values']['desc']
    assert page.sent is None


@pytest.mark.asyncio
async def test_local_submit_surfaces_native_transport_error():
    page = _FakePage({
        **_models(),
        'native_submit': True,
        'native_response': {
            'available': True,
            'status': 0,
            'body': '',
            'error': 'Network Error',
        },
    })
    result = await LocalQianniuChannel().execute_publish(page, _state())
    assert result.status == 'failed'
    assert 'Network Error' in result.reasons[0]
    assert '不要盲目重试' in result.reasons[0]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'native_response',
    [
        {'available': False},
        'unavailable',
        ['unavailable'],
    ],
)
async def test_local_v2_submit_never_falls_back_to_direct_post(
    native_response,
):
    page = _FakePage({**_models(), 'native_submit': True})
    page._models['native_response'] = native_response
    result = await LocalQianniuChannel().execute_publish(page, _state())
    assert result.status != 'published'
    assert result.item_new_id is None
    assert '原生提交' in result.reasons[0]
    assert page.sent is None, 'v2 must not fall back to a direct fetch'


@pytest.mark.asyncio
async def test_local_v2_submit_stops_when_page_script_returns_null():
    class Page(_FakePage):
        async def evaluate(self, script, arg=None):
            if script == page_models.NATIVE_SUBMIT_JS:
                self.native_sent = arg
                return None
            return await super().evaluate(script, arg)

    page = Page(_models())
    result = await LocalQianniuChannel().execute_publish(page, _state())
    assert result.status == 'failed'
    assert 'empty_native_result' in result.reasons[0]
    assert page.sent is None, 'a null native result must not trigger a POST'


@pytest.mark.asyncio
@pytest.mark.parametrize('channel_type', [LocalQianniuChannel, DuotaoChannel])
async def test_duotao_never_falls_back_to_direct_post(channel_type):
    page = _FakePage({**_models(), 'native_submit': True})
    page._models['native_response'] = {'available': False}
    result = await channel_type().execute_publish(page, _state())
    assert result.status != 'published'
    assert page.sent is None


@pytest.mark.asyncio
async def test_local_tmall_and_spu_pages_may_still_use_the_direct_post():
    page = _FakePage(_models())
    for platform, mode in (
        ('tmall', 'default'),
        ('taobao', 'spuBased'),
    ):
        page.sent = None
        result = await LocalQianniuChannel().execute_publish(
            page,
            _state(platform=platform),
            target_platform=platform,
            endpoint_mode=mode,
        )
        assert result.status == 'published', (platform, mode, result.reasons)
        assert page.sent is not None, (platform, mode)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'reply',
    [
        {'itemId': '998877', 'success': True},
        {'data': {'itemId': '998877'}, 'ret': ['SUCCESS::调用成功']},
    ],
)
async def test_create_receipt_requires_a_new_item_id_not_a_plain_item_id(reply):
    page = _FakePage({**_models(), 'native_submit': True}, reply=reply)
    result = await LocalQianniuChannel().execute_publish(page, _state())
    assert result.status == 'failed'
    assert result.item_new_id is None
    assert '不要盲目重试' in result.reasons[0]


@pytest.mark.asyncio
async def test_native_success_without_http_status_still_reads_the_receipt():
    page = _FakePage({**_models(), 'native_submit': True})
    page._models['native_response'] = {
        'available': True,
        'status': None,
        'body': json.dumps({
            'success': True,
            'data': {'itemNewId': '998877'},
        }),
    }
    result = await LocalQianniuChannel().execute_publish(page, _state())
    assert result.status == 'published', result.reasons
    assert result.item_new_id == '998877'
    assert result.response_status is None


@pytest.mark.asyncio
async def test_native_success_url_primary_id_is_the_create_receipt():
    # Live tb905764 create (catId=202030601) answered exactly this shape;
    # the item then existed in the backend under that primaryId.
    page = _FakePage({**_models(), 'native_submit': True})
    page._models['native_response'] = {
        'available': True,
        'status': None,
        'body': json.dumps({
            'models': {
                'globalMessage': {
                    'type': 'success',
                    'successUrl': (
                        'success.htm?primaryId=998877&catId=50010850'
                        '&isEdit=false&pageStyle='
                    ),
                }
            }
        }),
    }
    result = await LocalQianniuChannel().execute_publish(page, _state())
    assert result.status == 'published', result.reasons
    assert result.item_new_id == '998877'


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'url',
    [
        'success.htm?primaryId=998877&isEdit=true',
        'success.htm?primaryId=100000000001&isEdit=false',
        'other.htm?primaryId=998877&isEdit=false',
    ],
)
async def test_native_success_url_that_is_not_a_create_receipt_is_refused(url):
    page = _FakePage({**_models(), 'native_submit': True})
    page._models['native_response'] = {
        'available': True,
        'status': None,
        'body': json.dumps({
            'models': {'globalMessage': {'type': 'success', 'successUrl': url}}
        }),
    }
    result = await LocalQianniuChannel().execute_publish(page, _state())
    assert result.status == 'failed'
    assert result.item_new_id is None


@pytest.mark.asyncio
async def test_native_server_rejection_without_http_status_is_not_published():
    page = _FakePage({**_models(), 'native_submit': True})
    page._models['native_response'] = {
        'available': True,
        'status': None,
        'body': json.dumps({'success': False, 'errMsg': '系统异常'}),
    }
    result = await LocalQianniuChannel().execute_publish(page, _state())
    assert result.status == 'failed'
    assert result.item_new_id is None
    assert '系统异常' in result.reasons[0]


@pytest.mark.asyncio
async def test_default_publish_keeps_all_four_square_and_thirteen_detail_images():
    creates, edits = [], []
    class Page(_FakePage):
        async def evaluate(self, script, arg=None):
            if script == form_post.POST_FORM_JS:
                fields = parse_qs(arg['body'])
                (edits if 'itemId' in fields else creates).append(json.loads(fields['jsonBody'][0]))
            return await super().evaluate(script, arg)
    async def upload(url, **_kwargs):
        return url
    squares = [f'https://img.alicdn.com/square{i}.jpg' for i in range(4)]
    details = [f'https://img.alicdn.com/detail{i}.jpg' for i in range(13)]
    state = _state(mainImage=squares, threeToFourImage=[], description=details)
    result = await LocalQianniuChannel(picture_uploader=upload).execute_publish(Page(_models(desc='')), state)
    assert result.status == 'published'
    assert len(creates) == len(edits) == 1
    assert [img['url'] for img in creates[0]['images']] == squares
    assert list(pc_image_sources(edits[0]['desc'])) == details


@pytest.mark.asyncio
async def test_native_global_message_error_is_a_definite_failure_not_uncertain():
    page = _FakePage({**_models(), 'native_submit': True})
    page._models['native_response'] = {
        'available': True,
        'status': None,
        'body': json.dumps({
            'models': {
                'globalMessage': {'type': 'error', 'msg': '材质必填'},
                'formError': {'p-20001': '材质必填'},
            }
        }),
    }
    result = await LocalQianniuChannel().execute_publish(page, _state())
    assert result.status == 'failed'
    assert result.item_new_id is None
    assert result.creation_unconfirmed is False
    assert '材质必填' in result.reasons[0]


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['warning', 'info', 'unrecognised'])
async def test_ambiguous_native_notice_preserves_receipt_and_skips_backfill(kind):
    page = _FakePage({**_models(desc=''), 'native_submit': True}, reply={
        'models': {'globalMessage': {'type': kind, 'msg': '提示'}}, 'data': {'itemNewId': '998877'},
    })
    async def upload(url, **kwargs):
        return url
    result = await LocalQianniuChannel(picture_uploader=upload).execute_publish(page, _state())
    assert result.creation_unconfirmed and result.item_new_id == '998877'
    assert result.status != 'published'
    assert 'itemId=' not in page.url
    assert result.payload['receipt_check']['needs_backfill']
    assert 'd1.jpg' in result.payload['receipt_check']['pc']


@pytest.mark.asyncio
@pytest.mark.parametrize('pc_off,mobile_off', [(True, False), (False, True), (True, True)])
async def test_disabled_description_slots_are_cleared_in_create_body(pc_off, mobile_off):
    page = _FakePage(_models(desc='prefilled-pc', wirelessDesc='[{"value":"prefilled-mobile"}]',
        descForShenbiMobile={'descContainer': {'detail': 'prefilled-pc', 'nativeDetail': '["prefilled-pc"]', 'metadata': 7}}))
    state = _state(description=['https://example.com/source-detail.jpg'])
    result = await LocalQianniuChannel().execute_publish(page, state, fix_config={'release_images': {'NoPcPic': pc_off, 'NoAppPic': mobile_off}})
    assert result.status == 'published'
    data = json.loads(parse_qs(page.sent['body'])['jsonBody'][0])
    native = data['descForShenbiMobile']['descContainer']
    assert native['metadata'] == 7
    if pc_off:
        assert data['desc'] == '' and json.loads(native['nativeDetail']) == [] and native['detail'] == ''
    else:
        assert 'source-detail.jpg' in native['nativeDetail']
    assert json.loads(data['wirelessDesc']) == ([] if mobile_off else [{'value': 'prefilled-mobile'}])


@pytest.mark.asyncio
async def test_no_pc_and_no_app_pic_does_not_leak_source_description():
    page = _FakePage(
        _models(
            descForShenbiMobile={
                'descContainer': {'detail': '', 'nativeDetail': '[]'}
            }
        )
    )

    async def upload(url, **_kwargs):
        return url

    result = await LocalQianniuChannel(picture_uploader=upload).execute_publish(
        page,
        _state(),
        fix_config={'release_images': {'no_pc_pic': True, 'no_app_pic': True}},
    )
    assert result.item_new_id == '998877', (result.reasons, page.sent)
    sent = parse_qs(page.sent['body'])
    created = json.loads(sent['jsonBody'][0])
    native = created['descForShenbiMobile']['descContainer']['nativeDetail']
    assert 'd1.jpg' not in native
    assert json.loads(native) in ([], {})


@pytest.mark.asyncio
async def test_resume_description_edits_existing_item_without_creating():
    page = _FakePage(
        _models(
            descForShenbiMobile={
                'cid': '1102670602916',
                'descContainer': {
                    'detail': '',
                    'nativeDetail': json.dumps({
                        'api': 'com.taobao.wireless.DescTemplate',
                        'data': {
                            'children': [
                                {
                                    'ID': 'original',
                                    'params': {
                                        'picUrl': 'https://img.alicdn.com/original.webp',
                                        'observedOnly': 'keep',
                                    },
                                    'type': 'native',
                                }
                            ]
                        },
                    }),
                },
            }
        )
    )

    async def upload(url, **_kwargs):
        return url

    result = await LocalQianniuChannel(picture_uploader=upload).execute_publish(
        page,
        _state(),
        existing_item_id='1102670602916',
    )
    assert result.status == 'published', (
        result.reasons,
        page.url,
        page.sent,
    )
    assert result.item_new_id == '1102670602916'
    sent = parse_qs(page.sent['body'])
    edited = json.loads(sent['jsonBody'][0])
    container = edited['descForShenbiMobile']['descContainer']
    native = json.loads(container['nativeDetail'])
    assert native['data']['children'][0]['params']['observedOnly'] == ('keep')
    assert native['data']['children'][0]['type'] == 'native'
    assert native['data']['children'][0]['params']['picUrl'].endswith('/d1.jpg')
    assert '<img' in container['detail'] and 'd1.jpg' in container['detail']
    assert sent['itemId'] == ['1102670602916']


@pytest.mark.asyncio
async def test_checked_receipt_resumes_with_original_description_after_recollect():
    from app.taobao_publish.release_content import DescriptionInput
    async def upload(url, **kwargs):
        return url
    page = _FakePage(_models(desc='', wirelessDesc=[]))
    saved = DescriptionInput('<p>Original</p><img src="https://img.alicdn.com/first.jpg">', None)
    result = await LocalQianniuChannel(picture_uploader=upload).execute_publish(
        page, _state(description=['https://img.alicdn.com/changed.jpg']),
        existing_item_id='100000000009', saved_description=saved,
    )
    assert result.status == 'published'
    fields = parse_qs(page.sent['body'])
    assert fields['itemId'] == ['100000000009']
    assert json.loads(fields['jsonBody'][0])['desc'] == saved.pc


@pytest.mark.asyncio
async def test_resume_writes_republic_desc_and_skips_editor_redraw():
    sample = {
        'descPageCommitParam': {
            'templateContent': json.dumps({
                'groups': [
                    {
                        'groupId': 'group-old',
                        'id': 'group-old',
                        'type': 'group',
                        'boxStyle': {'width': 620, 'height': 620},
                        'components': [
                            {
                                'componentType': 'pic',
                                'componentId': 'component-old',
                                'groupId': 'group-old',
                                'imgStyle': {'width': 620, 'height': 620},
                                'boxStyle': {
                                    'width': 620,
                                    'height': 620,
                                    'background-image': 'https://img.alicdn.com/old.webp',
                                },
                                'picMeta': {
                                    'width': 620,
                                    'height': 620,
                                    'size': 10,
                                    'id': 7,
                                },
                            }
                        ],
                    }
                ],
                'sellergroups': [],
            }),
            'detailParam': json.dumps({
                'params': [
                    {
                        'groupId': 'group-old',
                        'imageIds': ['-1'],
                        'imageUrls': ['//img.alicdn.com/old.webp'],
                        'width': 620,
                        'height': 620,
                        'size': 10,
                        'splitHeight': 960,
                        'originImg': True,
                        'kept': 'page-field',
                    }
                ]
            }),
            'changed': False,
            'commitAdescDigest': 'keep-me',
        }
    }
    page = _FakePage(
        _models(
            descForShenbiMobile={
                'cid': '1102670602916',
                'descContainer': {'detail': '', 'nativeDetail': '{}'},
            },
            descRepublicOfSell=sample,
        )
    )
    page._models['native_submit'] = True

    async def upload(url, **_kwargs):
        return url

    result = await LocalQianniuChannel(picture_uploader=upload).execute_publish(
        page,
        _state(
            description=[
                {'url': 'https://img.alicdn.com/d1.jpg'},
                {'url': 'https://img.alicdn.com/d2.jpg'},
            ]
        ),
        existing_item_id='1102670602916',
    )
    assert result.status == 'published', result.reasons
    written = page.native_sent['values']['descRepublicOfSell']
    detail = json.loads(written['descPageCommitParam']['detailParam'])
    assert [row['imageUrls'][0] for row in detail['params']] == [
        'https://img.alicdn.com/d1.jpg',
        'https://img.alicdn.com/d2.jpg',
    ]
    assert all(row['imageIds'] == ['-1'] for row in detail['params'])
    assert all(row['kept'] == 'page-field' for row in detail['params'])
    assert all(row['splitHeight'] == 960 for row in detail['params'])
    assert written['descPageCommitParam']['commitAdescDigest'] == 'keep-me'
    template = json.loads(written['descPageCommitParam']['templateContent'])
    assert len(template['groups']) == 2
    assert template['groups'][1]['components'][0]['picMeta']['id'] == 7
    assert (
        'd2.jpg'
        in template['groups'][1]['components'][0]['boxStyle'][
            'background-image'
        ]
    )
    assert 'itemId=1102670602916' in page.url
    assert page.url.count('/publish.htm') == 1


@pytest.mark.asyncio
async def test_resume_builds_all_picture_groups_in_empty_new_editor():
    page = _FakePage(
        _models(
            descRepublicOfSell={
                'descPageRenderModel': {'wholeConfigBO': {'splitHeight': 1240}},
                'descPageCommitParam': {
                    'templateContent': '{"groups":[],"sellergroups":[],"layout":"keep"}',
                    'detailParam': '',
                    'commitAdescDigest': 'keep-me',
                },
            }
        )
    )
    page._models['native_submit'] = True
    photos = {
        'a.jpg': UploadedImage(
            '//img.alicdn.com/a-new.jpg',
            '1000x800',
            1000,
            800,
            'a-new.jpg',
            32000,
            '100000000002',
            '29',
        ),
        'b.jpg': UploadedImage(
            '//img.alicdn.com/b-new.jpg',
            '600x900',
            600,
            900,
            'b-new.jpg',
            42000,
            '100000000000000003',
            '29',
        ),
    }

    async def upload(url, **_kwargs):
        return photos[url.rsplit('/', 1)[1]]

    result = await LocalQianniuChannel(picture_uploader=upload).execute_publish(
        page,
        _state(
            pcDescription=(
                '<div><img src=https://img.alicdn.com/a.jpg>'
                '<img src="https://img.alicdn.com/b.jpg">'
                '<img src="https://img.alicdn.com/a.jpg"></div>'
            )
        ),
        existing_item_id='100000000005',
    )
    assert result.status == 'published', result.reasons
    params = page.native_sent['values']['descRepublicOfSell'][
        'descPageCommitParam'
    ]
    groups = json.loads(params['templateContent'])
    assert groups['layout'] == 'keep'
    assert params['commitAdescDigest'] == 'keep-me'
    pictures = [group['components'][0] for group in groups['groups']]
    assert [pic['boxStyle']['background-image'] for pic in pictures] == [
        '//img.alicdn.com/a-new.jpg',
        '//img.alicdn.com/b-new.jpg',
        '//img.alicdn.com/a-new.jpg',
    ]
    assert len({pic['componentId'] for pic in pictures}) == 3
    assert [pic['picMeta'] for pic in pictures] == [
        {'width': 1000, 'height': 800, 'size': 32000, 'id': 100000000002},
        {
            'width': 600,
            'height': 900,
            'size': 42000,
            'id': '100000000000000003',
        },
        {'width': 1000, 'height': 800, 'size': 32000, 'id': 100000000002},
    ]
    rows = json.loads(params['detailParam'])['params']
    assert [row['groupId'] for row in rows] == [
        group['groupId'] for group in groups['groups']
    ]
    assert [row['height'] for row in rows] == [496, 930, 496]
    assert [row['splitHeight'] for row in rows] == [1240, 1240, 1240]


@pytest.mark.asyncio
async def test_resume_refuses_empty_new_editor_without_image_dimensions():
    page = _FakePage(
        _models(
            descRepublicOfSell={
                'descPageCommitParam': {
                    'templateContent': '{"groups":[],"sellergroups":[]}',
                    'detailParam': '',
                },
            }
        )
    )
    page._models['native_submit'] = True

    async def upload(url, **_kwargs):
        return url

    result = await LocalQianniuChannel(picture_uploader=upload).execute_publish(
        page,
        _state(pcDescription='<img src="https://img.alicdn.com/a.jpg">'),
        existing_item_id='100000000005',
    )
    assert result.status == 'needs_desc_backfill'
    assert page.native_sent is None


@pytest.mark.asyncio
async def test_resume_splits_tall_detail_image_with_cdn_crop_when_enabled():
    page = _FakePage(
        _models(
            descRepublicOfSell={
                'descPageRenderModel': {
                    'wholeConfigBO': {
                        'width': 620,
                        'splitHeight': 1240,
                        'useCdnCrop': True,
                    },
                },
                'descPageCommitParam': {
                    'templateContent': '{"groups":[],"sellergroups":[]}',
                    'detailParam': '',
                    'detailHeight': 0,
                },
            }
        )
    )
    page._models['native_submit'] = True

    async def upload(_url, **_kwargs):
        return UploadedImage(
            'https://img.alicdn.com/imgextra/i1/123/O1CN01tall_!!123.jpg',
            '750x2500',
            750,
            2500,
            'tall.jpg',
            180000,
            '100000000009',
            '0',
        )

    result = await LocalQianniuChannel(picture_uploader=upload).execute_publish(
        page,
        _state(pcDescription='<img src="https://img.alicdn.com/tall.jpg">'),
        existing_item_id='100000000006',
    )
    assert result.status == 'published', result.reasons
    commit = page.native_sent['values']['descRepublicOfSell'][
        'descPageCommitParam'
    ]
    groups = json.loads(commit['templateContent'])['groups']
    assert len(groups) == 1
    group_id = groups[0]['groupId']
    assert groups[0]['boxStyle'] == {
        'background-color': '#ffffff',
        'width': 620,
        'height': 2067,
    }
    assert commit['detailHeight'] == 2067
    params = json.loads(commit['detailParam'])['params']
    assert len(params) == 2
    assert [row['groupId'] for row in params] == [group_id, group_id]
    assert [row['imageUrls'][0] for row in params] == [
        'https://img.alicdn.com/imgextra/i1/123/'
        'O1CN01tall~crop,0,0,750,1500~_!!123.jpg',
        'https://img.alicdn.com/imgextra/i1/123/'
        'O1CN01tall~crop,0,1500,750,1000~_!!123.jpg',
    ]
    assert [row['height'] for row in params] == [1240, 827]
    assert all(row['imageIds'] == [-1] for row in params)
    assert all(row['originImg'] is True for row in params)


@pytest.mark.asyncio
async def test_resume_sample_group_uses_each_uploaded_image_metadata():
    sample = {
        'descPageRenderModel': {
            'wholeConfigBO': {'width': 620, 'splitHeight': 1240}
        },
        'descPageCommitParam': {
            'templateContent': json.dumps({
                'groups': [
                    {
                        'groupId': 'group-old',
                        'id': 'group-old',
                        'type': 'group',
                        'boxStyle': {'width': 620, 'height': 620},
                        'components': [
                            {
                                'componentType': 'pic',
                                'componentId': 'component-old',
                                'groupId': 'group-old',
                                'imgStyle': {'width': 620, 'height': 620},
                                'boxStyle': {
                                    'width': 620,
                                    'height': 620,
                                    'background-image': 'https://img.alicdn.com/old.webp',
                                },
                                'picMeta': {
                                    'width': 620,
                                    'height': 620,
                                    'size': 10,
                                    'id': 7,
                                },
                            }
                        ],
                    }
                ],
                'sellergroups': [],
            }),
            'detailParam': json.dumps({
                'params': [
                    {
                        'groupId': 'group-old',
                        'imageIds': ['-1'],
                        'imageUrls': ['//img.alicdn.com/old.webp'],
                        'width': 620,
                        'height': 620,
                        'size': 10,
                        'splitHeight': 960,
                        'originImg': True,
                        'kept': 'page-field',
                    }
                ]
            }),
        },
    }
    page = _FakePage(_models(descRepublicOfSell=sample))
    page._models['native_submit'] = True
    receipts = {
        'd1.jpg': UploadedImage(
            'https://img.alicdn.com/new-1.jpg',
            '1000x800',
            1000,
            800,
            'new-1.jpg',
            31000,
            '100000000011',
            '0',
        ),
        'd2.jpg': UploadedImage(
            'https://img.alicdn.com/new-2.jpg',
            '600x900',
            600,
            900,
            'new-2.jpg',
            49000,
            '100000000012',
            '0',
        ),
    }

    async def upload(url, **_kwargs):
        return receipts[url.rsplit('/', 1)[1]]

    result = await LocalQianniuChannel(picture_uploader=upload).execute_publish(
        page,
        _state(
            description=[
                {'url': 'https://img.alicdn.com/d1.jpg'},
                {'url': 'https://img.alicdn.com/d2.jpg'},
            ]
        ),
        existing_item_id='100000000007',
    )
    assert result.status == 'published', result.reasons
    commit = page.native_sent['values']['descRepublicOfSell'][
        'descPageCommitParam'
    ]
    groups = json.loads(commit['templateContent'])['groups']
    assert [g['components'][0]['picMeta'] for g in groups] == [
        {'width': 1000, 'height': 800, 'size': 31000, 'id': 100000000011},
        {'width': 600, 'height': 900, 'size': 49000, 'id': 100000000012},
    ]
    assert [g['boxStyle']['height'] for g in groups] == [496, 930]
    assert [g['components'][0]['imgStyle']['height'] for g in groups] == [
        496,
        930,
    ]
    params = json.loads(commit['detailParam'])['params']
    assert [row['height'] for row in params] == [496, 930]
    assert [row['size'] for row in params] == [31000, 49000]
    assert all(row['kept'] == 'page-field' for row in params)
    assert all(row['splitHeight'] == 1240 for row in params)


@pytest.mark.asyncio
async def test_local_submit_keeps_picture_space_receipts_in_source_order(
    monkeypatch,
):
    fixtures = {
        'second.jpg': ('100000000002', '740x740', '10234'),
        'first.jpg': ('100000000003', '1280x1280', '21876'),
        'portrait.jpg': ('100000000004', '1080x1440', '30712'),
    }

    class Page(_FakePage):
        async def evaluate(self, script, arg=None):
            if script != PAGE_UPLOAD_JS:
                return await super().evaluate(script, arg)
            name = arg['name']
            picture_id, pix, size = fixtures[name]
            return {
                'status': 200,
                'body': json.dumps({
                    'success': True,
                    'status': 0,
                    'object': {
                        'fileId': picture_id,
                        'folderId': '29',
                        'fileName': f'hosted-{name}',
                        'url': f'//img.alicdn.com/hosted-{name}',
                        'pix': pix,
                        'size': size,
                    },
                }),
            }

    async def download(_url):
        return b'fixture', 'image/jpeg'

    monkeypatch.setattr(url_image_loader, '_download', download)
    monkeypatch.setattr(
        upload_service, 'upload_gate', UploadGate(min_interval_s=0)
    )
    page = Page(_models(mainImagesGroup={'images': []}, threeToFourImages=[]))
    uploader = await url_image_loader.url_picture_uploader(page, folder_id=12)
    result = await LocalQianniuChannel(
        picture_uploader=uploader
    ).execute_publish(
        page,
        _state(
            mainImage=[
                'https://img.alicdn.com/second.jpg',
                'https://img.alicdn.com/first.jpg',
            ],
            threeToFourImage=['https://img.alicdn.com/portrait.jpg'],
            description=[],
        ),
    )
    assert result.status == 'published', result.reasons
    body = json.loads(parse_qs(page.sent['body'])['jsonBody'][0])
    assert body['images'] == [
        {
            'id': '100000000002',
            'folderId': '29',
            'url': '//img.alicdn.com/hosted-second.jpg',
            'name': 'hosted-second.jpg',
            'size': '10234',
            'pix': '740x740',
        },
        {
            'id': '100000000003',
            'folderId': '29',
            'url': '//img.alicdn.com/hosted-first.jpg',
            'name': 'hosted-first.jpg',
            'size': '21876',
            'pix': '1280x1280',
        },
    ]
    assert body['mainImagesGroup']['images'] == body['images']
    assert body['threeToFourImages'] == [
        {
            'id': '100000000004',
            'folderId': '29',
            'url': '//img.alicdn.com/hosted-portrait.jpg',
            'name': 'hosted-portrait.jpg',
            'size': '30712',
            'pix': '1080x1440',
        },
    ]


@pytest.mark.asyncio
async def test_local_submit_carries_catid_jsonbody_and_headers():
    page = _FakePage(_models())
    result = await LocalQianniuChannel().execute_publish(page, _state())
    assert result.status == 'published'
    assert result.item_new_id == '998877'
    sent = page.sent
    body = parse_qs(sent['body'])
    assert body['catId'] == ['50010850']
    assert 'itemId' not in body, 'create must not send itemId'
    assert json.loads(body['jsonBody'][0])['title'] == '测试商品'
    # x-gpf-renderid comes from the x-gpf-render-trace-id cookie (0x9a4678).
    assert sent['headers']['x-gpf-renderid'] == 'render'
    assert sent['headers']['x-xsrf-token'] == 'xsrf'
    assert sent['headers']['Content-Type'] == submit_endpoints.FORM_CONTENT_TYPE
    assert sent['url'].endswith('/sell/v2/submit.htm')


class _ShelfPage(_FakePage):
    def __init__(self, *, fail_verification=False, **form):
        super().__init__(_models(startTime={'type': 0}, **form))
        self.actions = []
        self.checked_label = '立刻上架'
        self.live_start_time = {'type': 0, 'shelfTime': None}
        self.fail_verification = fail_verification
        self.read_count = 0
        self._reads_by_click = {}

    async def goto(self, url, **kwargs):
        self.checked_label = '立刻上架'
        self.live_start_time = {'type': 0, 'shelfTime': None}
        return await super().goto(url, **kwargs)

    def locator(self, selector):
        assert (
            selector == '#sell-field-startTime label:has-text("放入仓库") input'
        )

        async def click(js):
            assert js == 'e => { e.click(); }'
            self.actions.append('click')
            self._reads_by_click[self.actions.count('click')] = 0

        return SimpleNamespace(evaluate=click)

    async def wait_for_function(self, js, *, timeout):
        assert 'sell-field-startTime' in js
        assert 'input:checked' in js
        assert 'on.length === 1' in js and '放入仓库' in js
        assert timeout == 5000
        self.actions.append('verify')
        if self.fail_verification:
            raise TimeoutError
        self.checked_label = '放入仓库'
        self.live_start_time = self._live_after_click()

    def _live_after_click(self):
        return {'type': 2, 'shelfTime': None}

    async def evaluate(self, script, arg=None):
        if arg == 'startTime':
            assert '__reactFiber$' in script
            assert '__reactInternalInstance$' in script
            self.read_count += 1
            clicks = self.actions.count('click')
            self._reads_by_click[clicks] = (
                self._reads_by_click.get(clicks, 0) + 1
            )
            if self.live_start_time is None:
                return {'found': False}
            return {
                'found': True,
                'value': self.live_start_time.copy(),
                'dataSource': [
                    {'value': 0, 'text': '立刻上架'},
                    {'value': 1, 'text': '定时上架'},
                    {'value': 2, 'text': '放入仓库'},
                ],
            }
        if 'input[type=radio]' in script and arg is None:
            return [
                {'label': label, 'checked': label == self.checked_label}
                for label in ('立刻上架', '放入仓库', '定时上架')
            ]
        if 'input[type=radio]' in script:
            return {}
        if script == form_post.POST_FORM_JS:
            self.actions.append('post')
        return await super().evaluate(script, arg)


@pytest.mark.asyncio
async def test_create_uses_declared_native_slots_missing_from_snapshot(
    monkeypatch,
):
    template = '示例运费'

    class Page(_ShelfPage):
        async def evaluate(self, script, arg=None):
            if arg == 'tbExtractWay':
                return {'found': True, 'value': {'template': '201'}}
            return await super().evaluate(script, arg)

        def locator(self, selector):
            if selector == warehouse.FREIGHT:

                async def get_attribute(name):
                    assert name == 'aria-valuetext'
                    return template

                return SimpleNamespace(get_attribute=get_attribute)
            return super().locator(selector)

    async def freight_names(_page):
        return [template]

    monkeypatch.setattr(warehouse, 'freight_names', freight_names)
    page = Page(tbExtractWay={'template': '200'}, mainImagesGroup={})
    values = page._models['formValues']
    del values['title'], values['images']
    page._models['submitSchema'] = {
        'endpoint': submit_endpoints.TAOBAO_V2_SUBMIT_URL,
        'title': True,
        'mainImagesGroupImages': True,
        'threeToFourImages': True,
    }
    result = await LocalQianniuChannel().execute_publish(
        page,
        _state(paramsArr=[{'key': '材料', 'val': '样例'}]),
        listing=ListingChoices(
            freight_template=template, shelf_status='instock'
        ),
    )
    assert result.status == 'published', result.reasons
    fields = parse_qs(page.sent['body'])
    wire = json.loads(fields['jsonBody'][0])
    assert fields['catId'] == ['50010850']
    assert wire['title'] == '测试商品'
    assert wire['mainImagesGroup']['images'][0]['url'].endswith('/a.jpg')
    assert wire['threeToFourImages'][0]['url'].endswith('/a34.jpg')
    assert wire['startTime'] == {'type': 2, 'shelfTime': None}
    assert wire['tbExtractWay']['template'] == '201'
    assert (
        not {'baseInfo', 'skuInfo', 'imageInfo', 'descInfo', 'listing'}
        & wire.keys()
    )
    assert result.payload['listing']['shelf_status'] == 'instock'
    assert result.payload['baseInfo']['title'] == wire['title']
    assert json.loads(result.payload['baseInfo']['params']) == {'材料': '样例'}
    assert json.loads(result.payload['descInfo']['image']) == [
        {'url': 'https://img.alicdn.com/d1.jpg'}
    ]
    assert 'title' not in values and values['mainImagesGroup'] == {}
    assert values['startTime'] == {'type': 0}
    assert values['tbExtractWay']['template'] == '200'


@pytest.mark.asyncio
@pytest.mark.parametrize('channel', [LocalQianniuChannel, DuotaoChannel])
async def test_instock_clicks_verifies_and_submits_page_model(channel):
    page = _ShelfPage()
    result = await channel().execute_publish(
        page,
        _state(),
        listing=ListingChoices(shelf_status='instock'),
    )
    assert result.status == 'published', result.reasons
    assert page.actions == ['click', 'verify', 'post']
    body = json.loads(parse_qs(page.sent['body'])['jsonBody'][0])
    assert body['startTime'] == {'type': 2, 'shelfTime': None}
    assert page._models['formValues']['startTime'] == {'type': 0}
    assert result.payload['listing']['shelf_status'] == 'instock'


@pytest.mark.asyncio
async def test_instock_is_preserved_during_description_edit():
    page = _ShelfPage(desc='')

    async def upload(url, **_kwargs):
        return url

    result = await LocalQianniuChannel(picture_uploader=upload).execute_publish(
        page,
        _state(),
        listing=ListingChoices(shelf_status='instock'),
    )
    assert result.status == 'published', result.reasons
    assert page.actions == ['click', 'verify', 'post'] * 2
    fields = parse_qs(page.sent['body'])
    assert fields['itemId'] == ['998877']
    assert json.loads(fields['jsonBody'][0])['startTime'] == {
        'type': 2,
        'shelfTime': None,
    }


class _RacingShelfPage(_ShelfPage):
    def _live_after_click(self):
        clicks = self.actions.count('click')
        reads = self._reads_by_click.get(clicks, 0)
        reverted = clicks == 1 and reads < 2
        return {'type': 0 if reverted else 2, 'shelfTime': None}


@pytest.mark.asyncio
async def test_instock_transient_reset_is_retried_until_stable():
    page = _RacingShelfPage()
    result = await LocalQianniuChannel().execute_publish(
        page,
        _state(),
        listing=ListingChoices(shelf_status='instock'),
    )
    assert result.status == 'published', result.reasons
    assert page.actions.count('click') == 2
    assert page._reads_by_click[2] >= 3
    assert json.loads(parse_qs(page.sent['body'])['jsonBody'][0])[
        'startTime'
    ] == {
        'type': 2,
        'shelfTime': None,
    }


@pytest.mark.asyncio
async def test_instock_never_stable_refuses_after_three_clicks():
    class UnstablePage(_RacingShelfPage):
        def _live_after_click(self):
            return {'type': 0, 'shelfTime': None}

    page = UnstablePage()
    result = await LocalQianniuChannel().execute_publish(
        page,
        _state(),
        listing=ListingChoices(shelf_status='instock'),
    )
    assert result.status == 'failed'
    assert page.actions.count('click') == 3
    assert page.sent is None


@pytest.mark.asyncio
async def test_instock_failed_verification_does_not_submit():
    page = _ShelfPage(fail_verification=True)
    result = await LocalQianniuChannel().execute_publish(
        page,
        _state(),
        listing=ListingChoices(shelf_status='instock'),
    )
    assert result.status == 'failed'
    assert '放入仓库' in result.reasons[0]
    assert page.actions == ['click', 'verify']
    assert page.sent is None


@pytest.mark.asyncio
@pytest.mark.parametrize('live', [None, {'type': 0, 'shelfTime': None}])
async def test_instock_checked_but_live_value_unconfirmed_does_not_post(live):
    class UnconfirmedPage(_ShelfPage):
        async def wait_for_function(self, js, *, timeout):
            await super().wait_for_function(js, timeout=timeout)
            self.live_start_time = live

    page = UnconfirmedPage()
    result = await LocalQianniuChannel().execute_publish(
        page,
        _state(),
        listing=ListingChoices(shelf_status='instock'),
    )
    assert result.status == 'failed'
    assert '未读到「放入仓库」对应的发布值' in result.reasons[0]
    assert page.actions == ['click', 'verify'] * 3
    assert page.sent is None


@pytest.mark.asyncio
async def test_onsale_keeps_page_control_and_wire_value_unchanged():
    page = _ShelfPage()
    result = await LocalQianniuChannel().execute_publish(
        page,
        _state(),
        listing=ListingChoices(shelf_status='onsale'),
    )
    assert result.status == 'published', result.reasons
    assert page.actions == ['post']
    body = json.loads(parse_qs(page.sent['body'])['jsonBody'][0])
    assert body['startTime'] == {'type': 0, 'shelfTime': None}
    assert result.payload['listing']['shelf_status'] == 'onsale'


@pytest.mark.asyncio
async def test_listing_options_report_current_shelf_without_clicking():
    page = _ShelfPage()
    options = await read_listing_options(page, page._models['formValues'])
    assert options['shelf_status'] == {
        'options': [
            {'value': 'instock', 'label': '放入仓库'},
            {'value': 'onsale', 'label': '立刻上架'},
        ],
        'current': 'onsale',
    }
    assert not page.actions


@pytest.mark.asyncio
async def test_local_custom_sku_submit_reuses_rehosted_images():
    model = _models(
        customSaleProp=[
            {
                'name': 'custom_-1',
                'value': 'custom_-1',
                'text': '商品规格',
                'uiType': 'skuUniqueTitle',
                'showUploadImage': True,
                'maxPropItems': 1,
                'maxValueItems': 1000,
                'maxValueLength': 128,
                'items': [],
            }
        ],
        saleProp={},
    )
    page = _FakePage(model)

    async def upload(url, **_kwargs):
        return url.replace('/a.jpg', '/rehosted.jpg')

    state = _state(
        saleProp=[
            {
                'pid': '-1',
                'name': '商品规格',
                'value': [
                    {
                        'vid': '-4',
                        'text': '测试A',
                        'image': 'https://img.alicdn.com/a.jpg',
                    },
                    {'vid': '-5', 'text': '测试B'},
                ],
            }
        ],
        sku=[
            {'propPath': '-1:-4', 'price': '12.34', 'quantity': 7},
            {'propPath': '-1:-5', 'price': '15.50', 'quantity': 0},
        ],
        description=[],
    )
    result = await LocalQianniuChannel(picture_uploader=upload).execute_publish(
        page,
        state,
        sku_mapping={},
    )
    assert result.status == 'published', result.reasons
    wire = json.loads(parse_qs(page.sent['body'])['jsonBody'][0])
    assert wire['saleProp'] == {}
    items = wire['customSaleProp'][0]['items']
    assert 'img' not in items[0]
    assert wire['sku'][0]['props'] == [
        {
            'name': 'custom_-1',
            'text': items[0]['text'],
            'value': items[0]['value'],
        }
    ]
    assert wire['sku'][0]['salePropKey'] == (f'custom_-1--{-items[0]["value"]}')
    assert wire['sku'][1]['skuStock'] == '0'


def _publish_cookie(name, value, *, path='/', **flags):
    return {
        'name': name,
        'value': value,
        'domain': 'item.upload.taobao.com',
        'path': path,
        **flags,
    }


@pytest.mark.asyncio
async def test_local_headers_map_scoped_render_cookie_and_csrf_html():
    page = _FakePage(_models())

    async def cookies(urls=None):
        assert urls is None
        return [
            _publish_cookie('x-gpf-render-trace-id', 'example-root'),
            _publish_cookie(
                'x-gpf-render-trace-id', 'example-render', path='/sell/v2'
            ),
            _publish_cookie(
                'x-gpf-render-trace-id',
                'example-other-path',
                path='/sell/v20',
            ),
            _publish_cookie(
                'x-gpf-render-trace-id',
                'example-other-host',
                path='/sell/v2',
                domain='example.com',
            ),
            _publish_cookie('XSRF-TOKEN', 'example-cookie', httpOnly=True),
        ]

    async def content():
        return (
            "<script>var sample = {tokenValue: 'example-other-slot'}; "
            "window.csrfToken = { tokenName: 'X-XSRF-TOKEN', "
            "tokenValue: 'example-page' };</script>"
        )

    page.context.cookies = cookies
    page.content = content
    result = await LocalQianniuChannel().execute_publish(page, _state())
    assert result.status == 'published'
    headers = page.sent['headers']
    assert headers['x-gpf-renderid'] == 'example-render'
    assert headers['x-xsrf-token'] == 'example-page'
    assert not {'cookie', 'tokenValue', 'XSRF-TOKEN'} & headers.keys()


@pytest.mark.asyncio
async def test_local_headers_use_httponly_xsrf_cookie_without_html():
    page = _FakePage(_models())

    async def cookies(_urls=None):
        return [
            _publish_cookie(
                'x-gpf-render-trace-id', 'example-render', path='/sell/v2'
            ),
            _publish_cookie('XSRF-TOKEN', 'example-cookie', httpOnly=True),
            _publish_cookie(
                'XSRF-TOKEN', 'example-other', domain='example.com'
            ),
        ]

    page.context.cookies = cookies
    result = await LocalQianniuChannel().execute_publish(page, _state())
    assert result.status == 'published'
    assert page.sent['headers']['x-xsrf-token'] == 'example-cookie'


@pytest.mark.parametrize(
    'html',
    [
        '<meta name="x-xsrf-token" content="example-legacy">',
        '<script>var settings = {tokenValue: "example-legacy"};</script>',
    ],
)
def test_local_headers_keep_legacy_html_sources(html):
    headers = submit_endpoints.resolve_local_submit_headers(
        html,
        (),
        page_url=submit_endpoints.TAOBAO_V2_PUBLISH_URL,
        endpoint=submit_endpoints.TAOBAO_V2_SUBMIT_URL,
    )
    assert headers['x-xsrf-token'] == 'example-legacy'


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'present, missing',
    [
        (None, 'x-gpf-renderid、x-xsrf-token'),
        ('x-gpf-render-trace-id', 'x-xsrf-token'),
        ('XSRF-TOKEN', 'x-gpf-renderid'),
    ],
)
async def test_missing_headers_require_operator_before_post(present, missing):
    page = _FakePage(_models())

    async def cookies(_urls=None):
        return [_publish_cookie(present, 'example-value')] if present else []

    page.context.cookies = cookies
    result = await LocalQianniuChannel().execute_publish(page, _state())
    assert result.status == 'gate_required'
    assert result.gate_code.value == 'header_unavailable'
    assert result.response_status == 419
    assert result.reasons == (
        f'提交需要人工处理：header_unavailable（缺少请求头：{missing}）',
    )
    assert result.response_body == (
        f'失败: TbSubmitHeaders（缺少请求头：{missing}）'
    )
    assert page.sent is None


@pytest.mark.asyncio
async def test_tmall_flags_are_the_literal_null_not_true():
    # Submit writes length 0x4 and the pointer to "null" at 0x123e091 for
    # each of the five flags (0x9a4109, 0x9a41c1, 0x9a4276, 0x9a4330,
    # 0x9a43e7).
    page = _FakePage(_models())
    await LocalQianniuChannel().execute_publish(
        page,
        _state(platform='tmall'),
        target_platform='tmall',
        endpoint_mode='default',
    )
    body = parse_qs(page.sent['body'])
    for flag in (
        'isLightCombine',
        'isSetsCombine',
        'combineToNormal',
        'tmSpuPublishType',
        'spu_qf_param',
    ):
        assert body[flag] == ['null'], flag
    assert page.sent['url'].endswith('/tmall/submit.htm')


def test_edit_fields_copy_item_mode_is_ascii_zero():
    # TfxUnlinkByEdit: mapassign("copyItemMode") then a 1-byte value whose
    # pointer is runtime staticuint64s[0x30] (0x9aa51b..0x9aa54d).
    fields = LocalQianniuChannel._fields(
        {'title': 't'}, _state(), 'taobao', item_id='123'
    )
    assert ('itemId', '123') in fields
    assert ('copyItemMode', '0') in fields
    assert submit_endpoints.COPY_ITEM_MODE_EDIT == '0'
    assert submit_endpoints.GLOBAL_EXTEND_INFO_TEMPLATE == (
        '{"startTraceId":"%s"}'
    )


@pytest.mark.asyncio
@pytest.mark.parametrize('auction_type', ['b', 'example-type'])
async def test_create_sends_initial_auction_type_without_draft_fields(
    auction_type,
):
    model = _models()
    model['auctionType'] = auction_type
    page = _FakePage(model)
    result = await LocalQianniuChannel().execute_publish(page, _state())
    assert result.status == 'published', result.reasons
    fields = parse_qs(page.sent['body'])
    assert set(fields) == {'catId', 'jsonBody'}
    wire = json.loads(fields['jsonBody'][0])
    assert wire['auctionType'] == auction_type
    assert 'copyItemMode' not in wire
    assert 'auctionType' not in model['formValues']


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'auction_type', [None, '', '  ', False, {'value': 'b'}]
)
async def test_create_requires_initial_auction_type_before_upload(auction_type):
    model = _models()
    if auction_type is None:
        del model['auctionType']
    else:
        model['auctionType'] = auction_type
    page = _FakePage(model)

    async def upload(*_args, **_kwargs):
        pytest.fail('missing auctionType must not reach image upload')

    result = await LocalQianniuChannel(picture_uploader=upload).execute_publish(
        page, _state()
    )
    assert result.status == 'failed'
    assert result.reasons == ('发布页未提供 auctionType，未提交。',)
    assert page.sent is None


@pytest.mark.asyncio
async def test_local_channel_gates_when_page_has_no_model():
    page = _FakePage({'found': False, 'source': '', 'formValues': None})
    result = await LocalQianniuChannel().execute_publish(page, _state())
    assert result.status == 'gate_required'
    assert 'models.formValues' in result.reasons[0]
    assert page.sent is None, 'nothing may be posted without a model'


@pytest.mark.asyncio
async def test_local_channel_gates_when_required_slot_is_empty():
    page = _FakePage(_models(title='', saleProp=[], sku=[]))
    result = await LocalQianniuChannel().execute_publish(page, _state())
    # The DTO fills title/saleProp/sku, so this passes; a page without the
    # slots at all is the one that must stop.
    assert result.status == 'published'
    bare = _FakePage(_models())
    bare._models['formValues'] = {'foo': 1}
    stopped = await LocalQianniuChannel().execute_publish(bare, _state())
    assert stopped.status == 'gate_required'
    assert '必填槽位' in stopped.reasons[0]
    assert bare.sent is None


@pytest.mark.asyncio
@pytest.mark.parametrize('schema', [None, {'endpoint': 'https://example.com'}])
async def test_create_does_not_invent_an_unbound_title_slot(schema):
    model = _models()
    del model['formValues']['title']
    if schema is not None:
        model['submitSchema'] = {**schema, 'title': True}
    page = _FakePage(model)
    result = await LocalQianniuChannel().execute_publish(page, _state())
    assert result.status == 'gate_required'
    assert result.reasons == ('发布页模型缺少必填槽位：title',)
    assert page.sent is None


@pytest.mark.asyncio
async def test_create_requires_an_outgoing_main_image_slot():
    model = _models(mainImagesGroup={})
    del model['formValues']['images']
    page = _FakePage(model)
    result = await LocalQianniuChannel().execute_publish(page, _state())
    assert result.status == 'gate_required'
    assert 'mainImagesGroup.images / images' in result.reasons[0]
    assert page.sent is None


@pytest.mark.asyncio
@pytest.mark.parametrize('title', [None, '', '   '])
async def test_create_cannot_reuse_a_title_from_the_page_snapshot(title):
    page = _FakePage(_models(title='不应使用的旧标题'))
    result = await LocalQianniuChannel().execute_publish(
        page, _state(title=title)
    )
    assert result.status == 'gate_required'
    assert 'title' in result.reasons[0]
    assert page.sent is None


class _CategoryPage(_FakePage):
    def __init__(self, rows, *, cat_prop=None, price_slot=True):
        model = _models(catProp={})
        model['formValues']['quantity'] = 1
        model['submitSchema'] = {
            'endpoint': submit_endpoints.TAOBAO_V2_SUBMIT_URL,
            'price': price_slot,
            'quantity': True,
        }
        super().__init__(model)
        self.rows = rows
        self.cat_prop = cat_prop
        self.live = []

    async def evaluate(self, script, arg=None):
        if script == page_models.READ_LIVE_FIELD_JS:
            self.live.append(arg)
            if arg == 'catProp':
                return {
                    'found': True,
                    'dataSource': self.rows,
                    'value': self.cat_prop or {},
                }
            if arg == 'price':
                return {'found': True, 'value': ''}
            return {'found': False}
        return await super().evaluate(script, arg)


@pytest.mark.asyncio
async def test_publish_preserves_unedited_native_category_attributes():
    page = _CategoryPage([
        {'name': 'p-1', 'label': '材质', 'uiType': 'select', 'required': True,
         'dataSource': [{'text': '棉', 'value': 11}]},
        {'name': 'p-2', 'label': '边缘', 'uiType': 'input', 'required': False},
        {'name': 'p-3', 'label': '品牌', 'uiType': 'select', 'required': True,
         'readonly': True},
    ], cat_prop={'p-3': {'text': 'acme', 'value': 31}})
    page._models['formValues']['catProp'] = {'p-2': '圆角'}
    result = await LocalQianniuChannel().execute_publish(page, _state(
        price='17.6', stock=0, paramsArr=[{'key': '材质', 'val': '棉'}],
    ))
    assert result.status == 'published', result.reasons
    sent = json.loads(parse_qs(page.sent['body'])['jsonBody'][0])
    assert sent['catProp'] == {
        'p-1': {'text': '棉', 'value': 11}, 'p-2': '圆角',
        'p-3': {'text': 'acme', 'value': 31},
    }
    assert sent['quantity'] == 0


@pytest.mark.asyncio
async def test_publish_uses_source_total_even_when_sku_stock_sum_differs():
    page = _CategoryPage([])
    state = _state(price='17.6', stock=4, sku=[
        {'skuId': '901', 'price': '36.9', 'store': 0},
        {'skuId': '902', 'price': '36.9', 'store': 9},
    ])
    result = await LocalQianniuChannel().execute_publish(page, state)
    assert result.status == 'published', result.reasons
    sent = json.loads(parse_qs(page.sent['body'])['jsonBody'][0])
    assert sent['quantity'] == 4
    assert [sku['store'] for sku in sent['sku']] == [0, 9]


@pytest.mark.asyncio
@pytest.mark.parametrize('second_stock', [None, 9])
async def test_publish_does_not_invent_missing_source_stock(second_stock):
    page = _CategoryPage([])
    state = _state(price='17.6', stock=None, sku=[
        {'skuId': '901', 'price': '36.9', 'store': 0},
        {'skuId': '902', 'price': '36.9', 'store': second_stock},
    ])
    result = await LocalQianniuChannel().execute_publish(page, state)
    assert result.status == 'failed'
    assert '库存 (quantity)' in result.reasons[0]
    assert page.sent is None


@pytest.mark.asyncio
async def test_create_merges_live_category_options_price_and_quantity():
    page = _CategoryPage([
        {
            'name': 'p-1',
            'label': '品牌',
            'required': True,
            'uiType': 'combobox',
            'dataSource': [{'name': 'acme', 'value': 11}],
        },
        {
            'name': 'p-2',
            'label': '是否干湿两用',
            'required': True,
            'uiType': 'select',
            'dataSource': [{'text': '干湿两用', 'value': 22}],
        },
        {
            'name': 'p-3',
            'label': '适用场景',
            'required': True,
            'uiType': 'checkbox',
            'multiple': True,
            'dataSource': [
                {'text': '出行', 'value': 31},
                {'text': '家用', 'value': 32},
            ],
        },
        {'name': 'p-4', 'label': '品名', 'required': False, 'uiType': 'input'},
        {
            'name': 'p-5',
            'label': '保质期',
            'required': False,
            'uiType': 'taoSirProp',
        },
        {
            'name': 'p-6',
            'label': '可选款式',
            'required': False,
            'uiType': 'select',
            'dataSource': [{'text': '圆形', 'value': 66}],
        },
    ])
    state = _state(
        price='17.6',
        stock='12',
        paramsArr=[
            {'key': '品牌', 'val': ['ＡＣＭＥ']},
            {'key': '是否干湿两用', 'val': ['干湿两用']},
            {'key': 'p-3', 'val': ['出行', '家庭家用']},
            {'key': '品名', 'val': ['acme']},
            {'key': '保质期', 'val': '12个月'},
            {'key': '可选款式', 'val': ['方形']},
            {'key': '不是页面字段', 'val': 'acme'},
        ],
    )
    result = await LocalQianniuChannel().execute_publish(page, state)
    assert result.status == 'published', result.reasons
    wire = json.loads(parse_qs(page.sent['body'])['jsonBody'][0])
    assert wire['catProp'] == {
        'p-1': {'text': 'acme', 'value': 11},
        'p-2': {'text': '干湿两用', 'value': 22},
        'p-3': [{'text': '出行', 'value': 31}, {'text': '家用', 'value': 32}],
        'p-4': 'acme',
        'p-5': '12个月',
    }
    assert wire['price'] == '17.6'
    assert wire['quantity'] == 12
    assert 'catProp.可选款式 (p-6)' in result.unsupported
    assert set(page.live) == {'catProp'}
    assert page._models['formValues']['catProp'] == {}
    assert 'price' not in page._models['formValues']
    assert page._models['formValues']['quantity'] == 1


@pytest.mark.asyncio
async def test_create_refuses_every_unmatched_required_category_prop():
    """Collected values that match no option never fall back to a default."""
    page = _CategoryPage([
        {
            'name': 'p-1',
            'label': '品名',
            'required': True,
            'uiType': 'select',
            'dataSource': [
                {'text': 'acme', 'value': 11},
                {'text': '其他', 'value': 12},
            ],
        },
        {
            'name': 'p-2',
            'label': '适用人群',
            'required': True,
            'uiType': 'select',
            'dataSource': [
                {'text': '成人', 'value': 21},
                {'text': '成人及儿童', 'value': 22},
            ],
        },
        {
            'name': 'p-3',
            'label': '主体材质',
            'required': True,
            'uiType': 'select',
            'dataSource': [{'text': '样例', 'value': 31}],
        },
    ])
    state = _state(
        price='17.6',
        paramsArr=[
            {'key': '品名', 'val': ['unknown']},
            {'key': '适用人群', 'val': ['成人及']},
        ],
    )
    uploads = []

    async def upload(url, **_kwargs):
        uploads.append(url)
        return url

    result = await LocalQianniuChannel(picture_uploader=upload).execute_publish(
        page, state
    )
    assert result.status == 'failed'
    assert all(label in result.reasons[0] for label in ('品名', '适用人群'))
    assert '主体材质' not in result.reasons[0]
    assert '默认值：主体材质=样例' not in result.reasons[0]
    assert page.sent is None
    assert not uploads


_REQUIRED_ROWS = [
    {
        'name': 'p-10',
        'label': '是否一次性',
        'required': True,
        'uiType': 'select',
        'dataSource': [
            {'text': '一次性', 'value': 101},
            {'text': '可重复使用', 'value': 102},
        ],
    },
    {
        'name': 'p-11',
        'label': '适用场景',
        'required': True,
        'uiType': 'checkbox',
        'multiple': True,
        'dataSource': [
            {'text': '日常通勤', 'value': 111},
            {'text': '旅行出差', 'value': 112},
        ],
    },
    {
        'name': 'p-13',
        'label': '主体材质',
        'required': True,
        'uiType': 'select',
        'dataSource': [
            {'text': '样例材质', 'value': 131},
            {'text': '另一材质', 'value': 132},
        ],
    },
]


@pytest.mark.asyncio
async def test_create_uses_the_only_page_option_as_a_recorded_default():
    page = _CategoryPage([
        *_REQUIRED_ROWS,
        {
            'name': 'p-12',
            'label': '原料成分',
            'required': True,
            'uiType': 'select',
            'dataSource': [{'text': '样例成分', 'value': 121}],
        },
        {
            'name': 'p-14',
            'label': '可选产地',
            'required': False,
            'uiType': 'select',
            'dataSource': [{'text': '样例产地', 'value': 141}],
        },
    ])
    state = _state(
        price='17.6',
        paramsArr=[
            {'key': '是否一次性', 'val': ['一次性']},
            {'key': '适用场景', 'val': ['日常通勤', '旅行出差']},
            {'key': '主体材质', 'val': ['样例材质']},
        ],
    )
    result = await LocalQianniuChannel().execute_publish(page, state)
    assert result.status == 'published', result.reasons
    wire = json.loads(parse_qs(page.sent['body'])['jsonBody'][0])
    assert wire['catProp'] == {
        'p-10': {'text': '一次性', 'value': 101},
        'p-11': [
            {'text': '日常通勤', 'value': 111},
            {'text': '旅行出差', 'value': 112},
        ],
        'p-12': {'text': '样例成分', 'value': 121},
        'p-13': {'text': '样例材质', 'value': 131},
    }
    assert '默认值：原料成分=样例成分' in result.reasons
    assert '可选产地' not in result.reasons[0], (
        'optional props are not defaulted'
    )


@pytest.mark.asyncio
async def test_create_refuses_multi_option_required_props_with_counts():
    rows = [
        *_REQUIRED_ROWS,
        {
            'name': 'p-12',
            'label': '原料成分',
            'required': True,
            'uiType': 'select',
        },
        {
            'name': 'p-15',
            'label': '适用人群',
            'required': True,
            'uiType': 'checkbox',
            'multiple': True,
            'dataSource': [
                {'text': '成人', 'value': 151},
                {'text': '儿童', 'value': 152},
                {'text': '通用', 'value': 153},
            ],
        },
    ]
    page = _CategoryPage(rows)
    state = _state(price='17.6')
    result = await LocalQianniuChannel().execute_publish(page, state)
    assert result.status == 'failed'
    reasons = result.reasons[0]
    assert '是否一次性 (p-10)（页面可选 2 项，请人工选择）' in reasons
    assert '适用场景 (p-11)（页面可选 2 项，请人工选择）' in reasons
    assert '主体材质 (p-13)（页面可选 2 项，请人工选择）' in reasons
    assert '适用人群 (p-15)（页面可选 3 项，请人工选择）' in reasons
    assert '原料成分 (p-12)' in reasons, 'no options: no count, still refused'
    assert '默认值' not in reasons
    assert page.sent is None


@pytest.mark.asyncio
async def test_create_uses_store_defaults_only_for_absent_fields():
    page = _CategoryPage(_REQUIRED_ROWS)
    state = _state(price='17.6', paramsArr=[
        {'key': '是否一次性', 'val': '一次性'},
        {'key': 'p-11', 'val': ['日常通勤', '旅行出差']},
    ])
    result = await LocalQianniuChannel().execute_publish(
        page, state,
        cat_prop_defaults={
            'p-10': '可重复使用', '适用场景': ['旅行出差'],
            'p-13': '另一材质', '已下线属性': '旧值',
        },
    )
    assert result.status == 'published', result.reasons
    native = json.loads(parse_qs(page.sent['body'])['jsonBody'][0])['catProp']
    assert native == {
        'p-10': {'text': '一次性', 'value': 101},
        'p-11': [
            {'text': '日常通勤', 'value': 111},
            {'text': '旅行出差', 'value': 112},
        ],
        'p-13': {'text': '另一材质', 'value': 132},
    }


@pytest.mark.asyncio
async def test_unmatched_collected_material_returns_page_choices():
    page = _CategoryPage([_REQUIRED_ROWS[-1]])
    state = _state(price='17.6', paramsArr=[{'key': '主体材质', 'val': '待核对'}])
    result = await LocalQianniuChannel().execute_publish(
        page, state, cat_prop_defaults={'p-13': '另一材质'},
    )
    assert result.status == 'failed'
    assert page.sent is None
    assert [(p['name'], p['options']) for p in result.missing_props] == [
        ('p-13', _REQUIRED_ROWS[-1]['dataSource'])
    ]


@pytest.mark.asyncio
async def test_create_applies_operator_cat_prop_overrides_by_label():
    page = _CategoryPage([
        *_REQUIRED_ROWS,
        {
            'name': 'p-12',
            'label': '品名',
            'required': True,
            'uiType': 'input',
        },
    ])
    state = _state(
        price='17.6',
        paramsArr=[
            {'key': '是否一次性', 'val': ['采集值不匹配']},
        ],
    )
    result = await LocalQianniuChannel().execute_publish(
        page,
        state,
        cat_prop_overrides={
            '是否一次性': '可重复使用',
            '适用场景': ['日常通勤'],
            'p-12': '样例品名',
            '主体材质': '另一材质',
        },
    )
    assert result.status == 'published', result.reasons
    wire = json.loads(parse_qs(page.sent['body'])['jsonBody'][0])
    assert wire['catProp'] == {
        'p-10': {'text': '可重复使用', 'value': 102},
        'p-11': [{'text': '日常通勤', 'value': 111}],
        'p-12': '样例品名',
        'p-13': {'text': '另一材质', 'value': 132},
    }
    assert '人工覆盖：是否一次性 (p-10)=可重复使用' in result.reasons
    assert '默认值' not in result.reasons[0]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'overrides, fragment',
    [
        ({'主体材质': '不存在的选项'}, '覆盖的选项不在页面可选项内'),
        ({'不存在的属性': '任意'}, '不在目标页类目属性内'),
    ],
)
async def test_create_refuses_overrides_that_the_page_cannot_honor(
    overrides, fragment
):
    page = _CategoryPage([
        *_REQUIRED_ROWS,
        {
            'name': 'p-12',
            'label': '原料成分',
            'required': True,
            'uiType': 'select',
        },
    ])
    result = await LocalQianniuChannel().execute_publish(
        page, _state(price='17.6'), cat_prop_overrides=overrides
    )
    assert result.status == 'failed'
    assert fragment in result.reasons[0]
    assert page.sent is None


@pytest.mark.asyncio
@pytest.mark.parametrize('price', [None, '', 0, '1.234', 'not a price'])
async def test_create_refuses_missing_or_invalid_bound_price(price):
    page = _CategoryPage([])
    result = await LocalQianniuChannel().execute_publish(
        page, _state(price=price)
    )
    assert result.status == 'failed'
    assert '一口价' in result.reasons[0]
    assert page.sent is None


@pytest.mark.asyncio
async def test_create_does_not_add_price_from_a_different_submit_binding():
    page = _CategoryPage([])
    page._models['submitSchema']['endpoint'] = 'https://example.com/submit'
    result = await LocalQianniuChannel().execute_publish(
        page, _state(price=17.6)
    )
    assert result.status == 'failed'
    assert '一口价 (price)：未验证出站绑定' in result.reasons[0]
    assert page.sent is None


@pytest.mark.asyncio
async def test_create_refuses_ambiguous_normalized_option_ids():
    page = _CategoryPage(
        [
            {
                'name': 'p-1',
                'label': '品牌',
                'required': True,
                'uiType': 'combobox',
                'dataSource': [
                    {'text': 'acme', 'value': 11},
                    {'text': 'ＡＣＭＥ', 'value': 12},
                ],
            }
        ],
        cat_prop={'p-1': {'text': 'acme', 'value': 11}},
    )
    result = await LocalQianniuChannel().execute_publish(
        page, _state(price='17.6', paramsArr=[{'key': '品牌', 'val': ['acme']}])
    )
    assert result.status == 'failed'
    assert '品牌' in result.reasons[0]
    assert page.sent is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'resolved, provide_child',
    [(True, True), (True, False), (False, False)],
)
async def test_create_only_uses_a_brand_verified_by_the_page(
    resolved, provide_child, monkeypatch
):
    class BrandInput:
        def __init__(self, page):
            self.page = page
            self.fills = 0

        async def count(self):
            return 1

        async def fill(self, text, *, timeout):
            assert 0 < timeout <= 5000
            assert text == 'acme'
            self.fills += 1
            if not resolved:
                return
            self.page.cat_prop = {
                'p-1': {'text': text, 'value': 11 if resolved else -1}
            }
            self.page.rows = [
                *self.page.rows,
                {
                    'name': 'p-1~1',
                    'label': '品名',
                    'required': True,
                    'uiType': 'input',
                },
            ]

    class Page(_CategoryPage):
        def locator(self, selector):
            assert (
                selector
                == '#sell-field-catProp #struct-p-1 input[role=combobox]'
            )
            if not hasattr(self, 'brand_input'):
                self.brand_input = BrandInput(self)
            return self.brand_input

    real_sleep = asyncio.sleep
    real_timeout = asyncio.timeout

    async def yield_loop(*_args, **_kwargs):
        await real_sleep(0)

    monkeypatch.setattr(
        'app.taobao_publish.cat_prop_matching.asyncio.sleep', yield_loop
    )
    monkeypatch.setattr(
        'app.taobao_publish.cat_prop_matching.asyncio.timeout',
        lambda _seconds: real_timeout(0.05),
    )
    page = Page([
        {
            'name': 'p-1',
            'label': '品牌',
            'required': True,
            'uiType': 'combobox',
            'async': {'childrenUrl': 'asyncOpt.htm?optType=taobaoCatProp'},
            'dataSource': [{'text': 'different', 'value': 9}],
        },
    ])
    params = [{'key': '品牌', 'val': ['acme']}]
    if provide_child:
        params.append({'key': '品名', 'val': ['acme 样例']})
    result = await LocalQianniuChannel().execute_publish(
        page, _state(price=17.6, paramsArr=params)
    )
    if resolved and provide_child:
        assert result.status == 'published', result.reasons
        wire = json.loads(parse_qs(page.sent['body'])['jsonBody'][0])
        assert wire['catProp'] == {
            'p-1': {'text': 'acme', 'value': 11},
            'p-1~1': 'acme 样例',
        }
    else:
        assert result.status == 'failed'
        assert ('品名' if resolved else '品牌选项未在页面返回') in (
            result.reasons[0]
        )
        assert page.sent is None
        assert [prop['name'] for prop in result.missing_props] == [
            'p-1~1' if resolved else 'p-1'
        ]
    if resolved:
        assert page.brand_input.fills == 1
    else:
        assert page.brand_input.fills == 1, 'a timeout must not retry'


@pytest.mark.asyncio
async def test_local_channel_reports_submit_error_without_retrying():
    page = _FakePage(
        _models(), reply={'success': False, 'errMsg': '类目属性缺失'}
    )
    result = await LocalQianniuChannel().execute_publish(page, _state())
    assert result.status == 'failed'
    assert '类目属性缺失' in result.reasons[0]
    assert page.url.endswith('/sell/v2/publish.htm?catId=50010850')


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'reply, expected',
    [
        ('<html>acme</html>', ('JSON 解析=否', '成功/错误字段=无')),
        ('null', ('JSON 解析=是', '成功/错误字段=无')),
        (
            '{"success":true,"data":{"itemNewId":"100000000001"}}',
            ('JSON 解析=是', '成功/错误字段=success', '等于源商品 ID=是'),
        ),
        (
            '{"result":{"itemId":100000000001},"ret":["SUCCESS::acme"]}',
            ('成功/错误字段=ret', 'ID 字段=itemId', '等于源商品 ID=是'),
        ),
        (
            '{"success":false,"errorCode":"acme","error":"invalid"}',
            ('提交返回失败', '成功/错误字段=error、errorCode、success'),
        ),
        (
            '{"models":{"globalMessage":{"type":"error"}}}',
            ('成功/错误字段=models.globalMessage', 'ID 字段=无'),
        ),
    ],
)
async def test_local_2xx_without_new_id_diagnoses_response_without_guessing(
    reply, expected
):
    class Page(_FakePage):
        async def evaluate(self, script, arg=None):
            response = await super().evaluate(script, arg)
            if script == form_post.POST_FORM_JS:
                return {'status': 202, 'body': reply}
            return response

    page = Page(_models())
    result = await LocalQianniuChannel().execute_publish(page, _state())
    assert result.status == 'failed'
    assert result.item_new_id is None
    assert result.response_status == 202
    assert 'HTTP 202' in result.reasons[0]
    assert '不要盲目重试' in result.reasons[0]
    assert '100000000001' not in result.reasons[0]
    assert all(part in result.reasons[0] for part in expected)
    assert page.sent is not None


@pytest.mark.asyncio
async def test_local_response_redacts_echoes_before_building_diagnostics():
    class Page(_FakePage):
        async def evaluate(self, script, arg=None):
            response = await super().evaluate(script, arg)
            if script == form_post.POST_FORM_JS:
                return {
                    'status': 200,
                    'body': json.dumps({
                        'success': False,
                        'errMsg': 'echo example-xsrf-value and example-tb-value',
                        'cookie': {'example_session': 'example-cookie-body'},
                    }),
                }
            return response

    page = Page(_models())

    async def cookies(_urls=None):
        return [
            _publish_cookie('x-gpf-render-trace-id', 'example-render-value'),
            _publish_cookie('XSRF-TOKEN', 'example-xsrf-value'),
            _publish_cookie('_tb_token_', 'example-tb-value'),
        ]

    page.context.cookies = cookies
    result = await LocalQianniuChannel().execute_publish(page, _state())
    assert result.status == 'failed'
    assert result.response_status == 200
    for sensitive in (
        'example-xsrf-value',
        'example-tb-value',
        'example-cookie-body',
    ):
        assert sensitive not in result.response_body
        assert sensitive not in result.reasons[0]
    assert 'echo' in result.reasons[0]


@pytest.mark.asyncio
async def test_main_rehost_failure_blocks_create_and_names_the_image():
    page = _FakePage(_models())

    async def upload(_url, **_kwargs):
        return None

    result = await LocalQianniuChannel(picture_uploader=upload).execute_publish(
        page, _state()
    )
    assert result.status == 'failed'
    assert page.sent is None
    assert any(
        'https://img.alicdn.com/a.jpg' in reason for reason in result.reasons
    )


@pytest.mark.asyncio
@pytest.mark.parametrize('channel', [LocalQianniuChannel, DuotaoChannel])
async def test_description_upload_is_bound_to_new_item_then_edited(channel):
    calls = []

    class Page(_FakePage):
        async def evaluate(self, script, arg=None):
            if script == form_post.POST_FORM_JS:
                sent = parse_qs(arg['body'])
                calls.append(('edit' if sent.get('itemId') else 'create', sent))
            return await super().evaluate(script, arg)

    page = Page(_models(desc='', wirelessDesc=[]))

    async def upload(url, *, item_id=None, picture_type=None):
        calls.append(('upload', url, item_id, picture_type))
        return 'https://img.alicdn.com/hosted/' + url.rsplit('/', 1)[1]

    result = await channel(picture_uploader=upload).execute_publish(
        page,
        _state(
            pcDescription='<p>内容<img src="https://img.alicdn.com/d1.jpg"></p>',
            wirelessDesc=[
                {'type': 'image', 'value': '//img.alicdn.com/d2.jpg'}
            ],
        ),
    )
    assert result.status == 'published', result.reasons
    assert [call[0] for call in calls] == [
        'upload',
        'upload',
        'create',
        'upload',
        'upload',
        'edit',
    ]
    assert calls[3][2:] == ('998877', 'pc_desc')
    assert calls[4][2:] == ('998877', 'mobile_desc')
    assert json.loads(calls[2][1]['jsonBody'][0])['desc'] == ''
    assert calls[5][1]['itemId'] == ['998877']
    edited = json.loads(calls[5][1]['jsonBody'][0])
    assert edited['desc'] == (
        '<p>内容<img src="https://img.alicdn.com/hosted/d1.jpg"></p>'
    )
    assert edited['wirelessDesc'] == [
        {'type': 'image', 'value': 'https://img.alicdn.com/hosted/d2.jpg'},
    ]


@pytest.mark.asyncio
async def test_description_rehosts_picture_space_receipt_without_losing_html():
    page = _FakePage(_models(desc='', wirelessDesc=[]))

    async def upload(url, **_kwargs):
        name = url.rsplit('/', 1)[1]
        return UploadedImage(
            f'//img.alicdn.com/hosted/{name}',
            '900x1200',
            900,
            1200,
            name,
            12345,
            '100000000002',
            '29',
        )

    result = await LocalQianniuChannel(picture_uploader=upload).execute_publish(
        page,
        _state(
            pcDescription='<p>内容<img src="https://img.alicdn.com/d1.jpg"></p>',
            wirelessDesc=[
                {'type': 'image', 'value': '//img.alicdn.com/d2.jpg'}
            ],
        ),
        existing_item_id='100000000003',
    )
    assert result.status == 'published', result.reasons
    edited = json.loads(parse_qs(page.sent['body'])['jsonBody'][0])
    assert edited['desc'] == (
        '<p>内容<img src="//img.alicdn.com/hosted/d1.jpg"></p>'
    )
    assert edited['wirelessDesc'] == [
        {'type': 'image', 'value': '//img.alicdn.com/hosted/d2.jpg'},
    ]


@pytest.mark.asyncio
async def test_description_edit_reports_its_missing_header_and_does_not_post():
    page = _FakePage(_models(desc=''))

    async def cookies(_urls=None):
        if 'itemId=' in page.url:
            return [_publish_cookie('x-gpf-render-trace-id', 'example-render')]
        return [
            _publish_cookie('x-gpf-render-trace-id', 'example-render'),
            _publish_cookie('XSRF-TOKEN', 'example-cookie', httpOnly=True),
        ]

    async def upload(url, **_kwargs):
        return url

    page.context.cookies = cookies
    result = await LocalQianniuChannel(picture_uploader=upload).execute_publish(
        page, _state()
    )
    assert result.status == 'needs_desc_backfill'
    assert result.item_new_id == '998877'
    assert result.gate_code.value == 'header_unavailable'
    assert result.reasons == (
        '商品已创建，详情编辑未确认；请勿重复发布（缺少请求头：x-xsrf-token）',
    )
    assert 'itemId' not in parse_qs(page.sent['body'])


@pytest.mark.asyncio
async def test_description_gate_keeps_created_item_and_never_repeats_create():
    page = _FakePage(_models(desc=''))

    async def upload(url, **_kwargs):
        return (
            None
            if url.endswith('d1.jpg')
            else ('https://img.alicdn.com/hosted/' + url.rsplit('/', 1)[1])
        )

    result = await LocalQianniuChannel(picture_uploader=upload).execute_publish(
        page, _state()
    )
    assert result.status == 'needs_desc_backfill'
    assert result.item_new_id == '998877'
    assert 'itemId' not in parse_qs(page.sent['body'])
    assert 'd1.jpg' in str(result.reasons)


# --- channel 2: X5 provenance (field name NOT recovered) --------------------


@pytest.mark.asyncio
async def test_duotao_reports_x5_source_and_adds_no_form_field():
    # The reference X5 carrier is the x5sec cookie (doX5SecV1/V3). 店淘's
    # form field name is inside a DNGuard-stripped body, so none is sent.
    page = _FakePage(_models())
    result = await _duotao(page, _state())
    assert result.status == 'published'
    body = parse_qs(page.sent['body'])
    assert not ({'x5secdata', 'x5', 'x5sec'} & set(body))
    assert result.reasons[-1] == '页面未提供 X5（x5sec）值'


async def _duotao(page, state):
    return await DuotaoChannel().execute_publish(page, state)


@pytest.mark.asyncio
async def test_duotao_names_the_x5_source_when_present():
    page = _FakePage(_models())
    page.x5 = {'value': 'abc', 'source': 'cookie:x5sec'}
    result = await _duotao(page, _state())
    assert result.reasons[-1] == 'X5 来源：cookie:x5sec'
    assert 'x5secdata' not in parse_qs(page.sent['body'])


@pytest.mark.asyncio
async def test_scan_x5_is_empty_on_page_error():
    class _Broken:
        async def evaluate(self, _script):
            raise RuntimeError('detached')

    assert await scan_x5(_Broken()) == ('', '')
    assert x5_note('', '') == '页面未提供 X5（x5sec）值'


# --- relay (GetReq @0x86ef80, WithSession @0x8895c0, RxApiDecrypt @0x870400)


def test_rx_cfb_roundtrip_and_short_ciphertext():
    key = b'RXWHKJ_API_KEY_1'
    iv = b'\x01' * 16
    plain = b'{"success":true,"itemId":"123"}'
    enc = Cipher(algorithms.AES(key), CFB(iv)).encryptor()
    blob = base64.b64encode(iv + enc.update(plain) + enc.finalize())
    assert rx_cfb_decrypt(blob.decode(), 1) == {
        'success': True,
        'itemId': '123',
    }
    with pytest.raises(RelayDecryptError, match='ciphertext too short'):
        rx_cfb_decrypt('AAAA', 1)
    # Undecodable output and non-JSON output are both refused; neither is
    # ever handed back as if it were a payload.
    with pytest.raises(RelayDecryptError, match='RxApiDecrypt failed'):
        rx_cfb_decrypt(
            base64.b64encode(b'\x01' * 16 + b'\xff' * 32).decode(), 2
        )
    key3 = b'RXWHKJ_SPI_TIT_3'
    enc3 = Cipher(algorithms.AES(key3), CFB(b'\x02' * 16)).encryptor()
    plain3 = b'this is readable text but not a payload'
    blob3 = base64.b64encode(
        b'\x02' * 16 + enc3.update(plain3) + enc3.finalize()
    ).decode()
    with pytest.raises(RelayDecryptError, match='neither JSON nor HTML'):
        rx_cfb_decrypt(blob3, 3)
    # A b64encode() result (bytes) is refused instead of being mistaken for
    # ciphertext — the mistake that produced garbage during development.
    with pytest.raises(RelayDecryptError, match='expects Base64 text'):
        rx_cfb_decrypt(blob3.encode(), 3)
    with pytest.raises(RelayDecryptError, match='unknown RxApiDecrypt'):
        rx_cfb_decrypt(blob.decode(), 9)


def test_decode_relay_body_prefers_plain_json():
    assert decode_relay_body('{"a":1}') == {'a': 1}
    assert decode_relay_body('') is None
    assert decode_relay_body('not json at all') is None


def test_cloud_relay_refuses_without_configuration(monkeypatch):
    for name in ('VIBE_RELAY_BASE', 'VIBE_RELAY_SESSION'):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(ValueError, match='未配置'):
        CloudRelayClient.from_env()


def test_relay_presets_match_the_binary():
    preset = CloudRelayClient(
        'http://relay.example.com', 's', provider='yike'
    )._preset
    assert preset.create_path == '/submit/submitGoodsSimpleV2'
    assert preset.create_tmall_path == '/submit/submitGoodsSimpleT'
    assert preset.get_data_path == '/api/submit/getSimpleData'
    assert preset.hosts == (
        'http://sh-api.178pay.net',
        'http://sh-api-ty.178pay.net',
    )
    assert preset.hosts_stale is True
    assert preset.server_info_url == relay.DEFAULT_SERVER_INFO_URL
    assert '/v2/user/login' in preset.live_v2_paths


@pytest.mark.asyncio
async def test_relay_404_reports_stale_address_and_server_info_refresh():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == 'sh-oss.178pay.net':
            return httpx.Response(
                200,
                json={
                    'http://sh-data.178pay.net': [
                        'http://198.51.100.10:42176',
                        'http://198.51.100.11:42176',
                    ]
                },
            )
        if request.url.host == '198.51.100.10':
            raise httpx.ConnectError('unreachable', request=request)
        if request.url.host == '198.51.100.11':
            return httpx.Response(200, text='ok')
        if request.url.host == 'sh-api.178pay.net':
            return httpx.Response(404, text='Not Found')
        raise AssertionError(f'Unexpected URL: {request.url}')

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), trust_env=False
    ) as http:
        chosen, candidates = await relay.refresh_relay_hosts(client=http)
        assert candidates == [
            'http://198.51.100.10:42176',
            'http://198.51.100.11:42176',
            'http://sh-data.178pay.net',
        ]
        assert chosen == 'http://198.51.100.11:42176'

        stale_client = CloudRelayClient('http://sh-api.178pay.net', 'sess')
        assert stale_client.is_stale_host() is True
        dry = relay.CloudRelayChannel(stale_client).dry_run_publish(_state())
        assert dry.status == 'draft'
        assert relay.STALE_HOST_NOTE in dry.unsupported

        assert (
            await stale_client.refresh_base_url(client=http)
            == 'http://198.51.100.11:42176'
        )
        assert stale_client.is_stale_host() is False

    # Verify HTTP 404 from a stale preset produces the clear Chinese error.
    class _404Client:
        def __init__(self, **_kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

        async def post(self, *_a, **_k):
            return SimpleNamespace(status_code=404, text='404 Not Found')

    original = relay.httpx.AsyncClient
    relay.httpx.AsyncClient = _404Client
    try:
        res = await CloudRelayClient(
            'http://sh-api.178pay.net', 'sess'
        ).submit({})
    finally:
        relay.httpx.AsyncClient = original
    assert res.ok is False
    assert res.status == 404
    assert '厂商中转地址已失效' in res.message


@pytest.mark.asyncio
async def test_relay_posts_json_with_session_on_url_and_no_bearer(monkeypatch):
    seen = {}

    class _Resp:
        status_code = 200
        text = '{"itemId": "777"}'

    class _Client:
        def __init__(self, **_kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

        async def post(self, url, **kw):
            seen['url'] = url
            seen.update(kw)
            return _Resp()

    monkeypatch.setattr(httpx, 'AsyncClient', _Client)
    client = CloudRelayClient('http://relay.example.com/', 'sess-1')
    result = await client.submit({'baseInfo': {'title': 't'}})
    assert result.ok and result.item_id == '777'
    assert seen['url'] == (
        'http://relay.example.com/submit/submitGoodsSimpleV2?session=sess-1'
    )
    assert seen['headers'] == {'Content-Type': 'application/json'}
    assert 'Authorization' not in seen['headers']
    assert json.loads(seen['content']) == {'data': {'baseInfo': {'title': 't'}}}


@pytest.mark.asyncio
async def test_relay_get_submit_data_uses_goodsid_and_seller(monkeypatch):
    seen = {}

    class _Resp:
        status_code = 200
        text = '{}'

    class _Client:
        def __init__(self, **_kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

        async def post(self, url, **kw):
            seen['url'] = url
            seen['content'] = kw['content']
            return _Resp()

    monkeypatch.setattr(httpx, 'AsyncClient', _Client)
    await CloudRelayClient('http://r.example.com', 's').get_submit_data(
        '100000000001', 'acme-shop'
    )
    assert seen['url'].startswith(
        'http://r.example.com/api/submit/getSimpleData?session=s'
    )
    assert json.loads(seen['content']) == {
        'goodsId': '100000000001',
        'seller': 'acme-shop',
    }


@pytest.mark.asyncio
async def test_cloud_receipt_does_not_prove_store_provenance(monkeypatch):
    client = CloudRelayClient('https://relay.example.com', 'example-session')

    async def submit(_payload, **_kwargs):
        return relay.RelayResult(ok=True, item_id='100000000002')

    monkeypatch.setattr(client, 'submit', submit)
    result = await relay.CloudRelayChannel(client).execute_publish(
        None, _state()
    )
    assert result.status == 'awaiting_verification'
    assert result.item_new_id == '100000000002'


@pytest.mark.asyncio
async def test_relay_reports_an_invalid_session(monkeypatch):
    class _Resp:
        status_code = 200
        text = json.dumps({'msg': '验证失败'}, ensure_ascii=False)

    class _Client:
        def __init__(self, **_kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

        async def post(self, *_a, **_k):
            return _Resp()

    monkeypatch.setattr(relay.httpx, 'AsyncClient', _Client)
    result = await CloudRelayClient('http://r.example.com', 'bad').submit({})
    assert result.ok is False
    assert 'session 无效' in result.message


# --- route level -----------------------------------------------------------


def test_unknown_channel_is_400():
    body = PublishExecuteRequest(
        collected_item_id='r', store_ids=['s'], channel='nope'
    )
    with pytest.raises(HTTPException) as excinfo:
        resolve_publish_channel(body, 'v2')
    assert excinfo.value.status_code == 400


def test_cloud_channel_without_config_is_400(monkeypatch):
    for name in ('VIBE_RELAY_BASE', 'VIBE_RELAY_SESSION'):
        monkeypatch.delenv(name, raising=False)
    body = PublishExecuteRequest(
        collected_item_id='r', store_ids=['s'], channel='cloud'
    )
    with pytest.raises(HTTPException) as excinfo:
        resolve_publish_channel(body, 'v2')
    assert excinfo.value.status_code == 400
    assert '未配置' in str(excinfo.value.detail)


def test_submit_header_allowlist_matches_the_binary():
    allowed = set(submit_endpoints.SUBMIT_HEADER_NAMES)
    assert {'x-gpf-renderid', 'x-xsrf-token', 'referer'} <= allowed
    assert not ({'cookie', 'authorization'} & allowed)
    headers = submit_endpoints.build_local_submit_headers({
        'x-gpf-renderid': 'r1',
        'Cookie': 'secret',
        'X-Other': 'x',
    })
    assert headers == {'x-gpf-renderid': 'r1'}
