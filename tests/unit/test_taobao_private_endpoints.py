"""Mock-only regressions for private Taobao endpoint execution."""

from contextlib import asynccontextmanager
import json
import sys
from types import ModuleType, SimpleNamespace
from urllib.parse import urlencode

from fastapi import FastAPI
import httpx
import pytest

from app.item_manage import browser_gateway, service as item_service
from app.item_manage.batch_edit import batch_fast_edit
from app.item_manage.schemas import ActionPreview, ConfirmRequest, ItemSnapshot
from app.item_manage.storage import PlanStore
from app.main_3_4 import http_mtop
from app.open_platform import video_channel
from app.routers import merchant_media
from app.taobao_publish import category_fallback, category_options, video_upload
from app.video_studio import VideoStudioError

pytestmark = pytest.mark.unit


class BatchPage:
    url = 'https://myseller.taobao.com/home.htm/SellManage/on_sale'

    def __init__(self, responses):
        self.responses = iter(responses)
        self.requests = []
        self.listeners = {}

    def on(self, event, callback):
        self.listeners[event] = callback

    def remove_listener(self, event, callback):
        assert self.listeners.pop(event) == callback

    async def evaluate(self, script, arg=None):
        params = json.loads(script.rsplit('})(', 1)[1][:-1])
        self.requests.append(params['data'])
        return next(self.responses)


def batch_response(*, success=True, code='INVALID_PARAMETER'):
    return {
        'status': 200,
        'body': {
            'ret': ['SUCCESS::mock'],
            'data': {
                'success': success,
                **({} if success else {'errorCode': code}),
            },
        },
    }


@pytest.mark.parametrize('key', ['itemIds', 'auctionids'])
async def test_confirmed_batch_executes_observed_page_shape(tmp_path, key):
    page = BatchPage([batch_response()])
    store_id = f'acme-{key}'
    current = ItemSnapshot(
        item_id='100000000001',
        title='widget-006',
        scope='inventory',
    )
    observer = browser_gateway.BrowserItemGateway(page, store_id=store_id)

    async def submit_on_page(_operation, _before):
        page.listeners['request'](
            SimpleNamespace(
                url='https://h5api.m.taobao.com/h5/mtop.taobao.sell.pc.manage.async/1.0/',
                method='POST',
                post_data=urlencode({
                    'data': json.dumps({
                        'url': '/taobao/manager/batchFastEdit.htm?action=submit&optType=batchUpShelf',
                        'jsonBody': json.dumps({key: '100000000008'}),
                    })
                }),
            )
        )

    observer._submit_one = submit_on_page
    await observer.apply('up', [current])
    gateway = browser_gateway.BrowserItemGateway(page, store_id=store_id)

    async def read(_item_id, scope):
        if page.requests:
            return current.model_copy(update={'scope': 'on_sale'})
        return current if scope == 'inventory' else None

    gateway.read_item = read
    service = item_service.ItemManageService(PlanStore(tmp_path / 'plans.db'))
    plan = await service.preview_action(
        store_id,
        'operator',
        ActionPreview(
            operation='up',
            source_scope='inventory',
            item_ids=['100000000001'],
            options={'channel': 'mtop'},
        ),
        gateway,
    )
    result = await service.execute_action(
        store_id,
        'operator',
        plan['id'],
        ConfirmRequest(confirmed=True, confirmation=plan['confirmation']),
        gateway,
    )
    assert result['state'] == 'completed'
    observation = result['private_endpoints']['batch_fast_edit']
    assert observation['status'] == 'accepted'
    assert observation['called'] is True
    assert observation['platform_verified'] is False
    assert len(page.requests) == 1
    assert observation['used_key'] == key
    assert observation['key_source'] == 'page_request'
    assert observation['readback_verified'] is True
    sent = json.loads(page.requests[0]['jsonBody'])
    assert sent == {key: '100000000001'}
    assert 'batchFastEdit.htm' in page.requests[0]['url']


async def test_batch_retries_alternate_key_only_after_parameter_rejection():
    page = BatchPage([batch_response(success=False), batch_response()])
    result = await batch_fast_edit(
        page,
        'taobao',
        'up',
        ['100000000001'],
        observed_request={'jsonBody': {'auctionids': []}},
    )
    assert result['status'] == 'accepted'
    assert result['used_key'] == 'itemIds'
    assert [r['key'] for r in result['attempts']] == ['auctionids', 'itemIds']
    assert result['fallback_reason'] == 'parameter_rejected'
    assert json.loads(page.requests[0]['jsonBody']) == {
        'auctionids': ['100000000001'],
    }


@pytest.mark.parametrize(
    'responses, count, status',
    [
        (
            [batch_response(success=False), batch_response(success=False)],
            2,
            'failed',
        ),
        ([{'error': 'network_error'}], 1, 'unverified_response'),
        ([{'error': 'human_required'}], 1, 'human_required'),
        (
            [{'status': 200, 'body': {'data': {'itemIds': []}}}],
            1,
            'unverified_response',
        ),
        ([batch_response(success=False, code='NO_PERMISSION')], 1, 'failed'),
        (
            [
                {
                    'status': 200,
                    'body': {
                        'ret': ['SUCCESS::mock'],
                        'data': {
                            'success': True,
                            'errorCode': 'INVALID_PARAMETER',
                        },
                    },
                }
            ],
            1,
            'unverified_response',
        ),
    ],
)
async def test_batch_failure_never_becomes_success(responses, count, status):
    page = BatchPage(responses)
    result = await batch_fast_edit(page, 'taobao', 'up', ['100000000001'])
    assert result['status'] == status
    assert result['unverified'] is True
    assert result['fallback_reason']
    assert len(page.requests) == count
    if responses[0].get('error') == 'network_error':
        assert result['fallback_reason'] == 'network_error'


@pytest.mark.parametrize(
    'raw',
    [
        {'data': {'grantCats': [{'catId': '50000001', 'catName': 'widget'}]}},
        {'result': {'rows': [{'category_id': '50000001', 'name': 'widget'}]}},
        {'data': json.dumps({'list': [{'cid': '50000001', 'name': 'widget'}]})},
    ],
)
def test_category_response_shapes_have_parse_receipts(raw):
    parse = getattr(category_fallback, 'parse_grant_categories_result', None)
    assert callable(parse), 'grant parsing needs an observable result API'
    result = parse(raw, called=True)
    assert result['status'] == 'parsed'
    assert result['called'] is True
    assert result['rows'][0]['cat_id'] == '50000001'
    assert result['shape']
    assert result['unverified'] is False


@pytest.mark.parametrize(
    'raw',
    [
        {'data': {'brands': [{'brandId': '9001', 'brandName': 'acme'}]}},
        {'data': {'result': {'brandList': [{'brand_id': 9001}]}}},
        [{'brandId': '9001'}],
    ],
)
def test_brand_response_shapes_have_parse_receipts(raw):
    parse = getattr(category_fallback, 'parse_grant_brands_result', None)
    assert callable(parse)
    result = parse(raw, called=True)
    assert result['status'] == 'parsed'
    assert result['rows'][0]['brand_id'] == '9001'


def test_unknown_shape_is_not_an_empty_authorization_list():
    parse = getattr(category_fallback, 'parse_grant_categories_result', None)
    assert callable(parse)
    result = parse(
        {
            'unexpected': 'x' * 2000,
            'session_key': 'mock-private-value',
            'headers': {'Cookie': 'example-cookie'},
        },
        called=True,
    )
    assert result['status'] == 'unverified_shape'
    assert result['unverified'] is True
    assert result['fallback_reason']
    assert len(result['response_excerpt']) <= 1000
    assert 'mock-private-value' not in result['response_excerpt']
    assert 'example-cookie' not in result['response_excerpt']
    empty = parse({'data': {'grantCats': []}}, called=True)
    assert empty['status'] == 'empty'
    assert empty['unverified'] is False


async def test_grant_query_executes_and_parses_both_responses(monkeypatch):
    seen = []

    async def call(api, _version, _data, cookies, **_kwargs):
        assert cookies == {'_m_h5_tk': 'example-mock-only'}
        seen.append(api)
        rows = (
            {'grantCats': [{'catId': '50000001'}]}
            if '.grantcat.' in api
            else {'brands': [{'brandId': '9001'}]}
        )
        return http_mtop.MtopResponse(ret=('SUCCESS::mock',), data=rows)

    async def cookies(_urls):
        return [{'name': '_m_h5_tk', 'value': 'example-mock-only'}]

    monkeypatch.setattr(http_mtop, 'call_mtop', call)
    result = await category_options.read_grant_status(
        SimpleNamespace(context=SimpleNamespace(cookies=cookies)),
    )
    assert len(seen) == 2
    assert result['status'] == 'parsed'
    assert result['called'] is True
    assert result['unverified'] is False
    assert result['categories']['rows'][0]['cat_id'] == '50000001'
    assert result['brands']['rows'][0]['brand_id'] == '9001'


async def test_grant_query_surfaces_unknown_shape_from_mtop(monkeypatch):
    mock_session = 'example-mock-only'

    async def call(api, _version, _data, _cookies, **_kwargs):
        data = (
            {'grantCats': []}
            if '.grantcat.' in api
            else {'unexpected': {'response_nonce': mock_session, 'other': 1}}
        )
        return http_mtop.MtopResponse(ret=('SUCCESS::mock',), data=data)

    async def cookies(_urls):
        return [{'name': '_m_h5_tk', 'value': mock_session}]

    monkeypatch.setattr(http_mtop, 'call_mtop', call)
    result = await category_options.read_grant_status(
        SimpleNamespace(context=SimpleNamespace(cookies=cookies)),
    )
    assert result['status'] == 'unverified_shape'
    assert result['unverified'] is True
    assert result['platform_verified'] is False
    assert result['categories']['status'] == 'empty'
    assert result['brands']['called'] is True
    assert result['brands']['status'] == 'unverified_shape'
    excerpt = result['brands']['response_excerpt']
    assert 'unexpected' in excerpt
    assert mock_session not in excerpt


def test_grant_parser_rejects_failure_envelope_with_rows():
    result = category_fallback.parse_grant_categories_result(
        {
            'data': json.dumps({
                'success': False,
                'grantCats': [{'catId': '50000001'}],
            }),
        },
        called=True,
    )
    assert result['status'] == 'api_rejected'
    assert result['unverified'] is True
    assert result['rows'] == []


@pytest.fixture
def video_config(monkeypatch):
    monkeypatch.setattr(video_channel, '_adapter_factory', None)
    monkeypatch.delenv('TAOBAO_DIRECT_VIDEO_ADAPTER_FACTORY', raising=False)
    module = ModuleType('example_direct_video')
    events = []

    class Wire:
        async def init(self, _url, source):
            events.append(('init', source.size))
            policy = SimpleNamespace(
                slice_size=3,
                slice_num=2,
                concurrent_slice_num=1,
                slice_retry_count=0,
                support_second_transfer=False,
                syn_compute_md5=True,
            )
            return video_upload.VideoInit(
                'example-upload',
                'example-file',
                'example-public',
                'example-request',
                tuple(
                    video_upload.PresignedPart(n, f'https://example.com/{n}')
                    for n in (1, 2)
                ),
                policy,
            )

        async def query(self, _url, _file_id):
            events.append(('query',))
            return video_upload.VideoQuery(
                'done',
                play_url='https://example.com/play',
                has_music_risk=False,
                operate_security_status='approved',
            )

    async def put(_url, data):
        events.append(('put', data))
        return video_upload.PutReceipt(200)

    async def finalize(_url, _init, _parts):
        events.append(('finalize',))

    @asynccontextmanager
    async def factory(_store, _manager):
        yield video_channel.DirectVideoAdapter(
            endpoints=video_upload.VideoEndpointConfig(
                init_url='https://example.com/init',
                query_url='https://example.com/query',
                slice_origins=frozenset({'https://example.com'}),
            ),
            wire=Wire(),
            put=put,
            finalize=finalize,
            status_mapping=video_upload.VideoStatusMapping(
                {'done': video_upload.VideoState.READY},
                {'approved': 'approved'},
            ),
            video_id_for_result=lambda _result: '900000000001',
            interval=0,
        )

    module.factory = factory
    monkeypatch.setitem(sys.modules, module.__name__, module)
    yield events


async def test_env_factory_is_assembled_and_runs_real_slice_engine(
    video_config,
    monkeypatch,
    tmp_path,
):
    monkeypatch.setenv(
        'TAOBAO_DIRECT_VIDEO_ADAPTER_FACTORY', 'example_direct_video:factory'
    )
    capability = video_channel.direct_video_capability()
    assert capability['available'] is True
    assert capability['adapter_configured'] is True
    assert capability['status'] == 'configured'
    assert capability['called'] is False
    path = tmp_path / 'example.mp4'
    path.write_bytes(b'abcdef')
    transport = video_channel.default_direct_video_transport_factory(
        SimpleNamespace(id='example-store'),
        None,
    )
    async with transport:
        await transport._attach_video_file(None, None, path)
        assert transport.uploaded_video_id == '900000000001'
    assert video_config == [
        ('init', 6),
        ('put', b'abc'),
        ('put', b'def'),
        ('finalize',),
        ('query',),
    ]
    assert video_channel.direct_video_capability()['called'] is True


def test_unconfigured_video_errors_with_observable_reason(video_config):
    status = video_channel.direct_video_capability()
    assert status['available'] is False
    assert status['status'] == 'unconfigured'
    assert status['called'] is False
    assert status['unverified'] is True
    assert status['fallback_reason'] == 'adapter_unconfigured'
    with pytest.raises(VideoStudioError) as caught:
        video_channel.default_direct_video_transport_factory(
            SimpleNamespace(id='example-store'),
            None,
        )
    assert caught.value.code == 'DIRECT_VIDEO_UNCONFIGURED'
    assert caught.value.detail_extra['called'] is False


async def test_media_capability_reports_environment_assembly(
    video_config,
    monkeypatch,
):
    monkeypatch.setenv(
        'TAOBAO_DIRECT_VIDEO_ADAPTER_FACTORY', 'example_direct_video:factory'
    )
    app = FastAPI()
    app.include_router(merchant_media.router)
    app.dependency_overrides[merchant_media.get_store] = lambda: (
        SimpleNamespace(
            id='example-store',
        )
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url='http://test',
    ) as client:
        result = await client.get(
            '/api/stores/example-store/merchant-media/capabilities',
        )
    assert result.status_code == 200
    direct = result.json()['direct_video']
    assert direct['adapter_configured'] is True
    assert direct['called'] is False
    assert direct['unverified'] is True
    assert direct['platform_verified'] is False


@pytest.mark.parametrize(
    'reference, reason',
    [
        ('', 'adapter_unconfigured'),
        ('example_direct_video', 'adapter_invalid_reference'),
        ('example_direct_video:missing', 'adapter_load_failed'),
    ],
)
async def test_media_reuse_check_reports_unavailable_adapter(
    video_config,
    monkeypatch,
    reference,
    reason,
):
    monkeypatch.setenv('TAOBAO_DIRECT_VIDEO_ADAPTER_FACTORY', reference)
    app = FastAPI()
    app.include_router(merchant_media.router)
    app.dependency_overrides[merchant_media.get_store] = lambda: (
        SimpleNamespace(
            id='example-store',
        )
    )
    app.dependency_overrides[merchant_media.get_browser_manager] = lambda: None
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url='http://test',
    ) as client:
        result = await client.post(
            '/api/stores/example-store/merchant-media/video/reuse-check',
            files={'file': ('example.mp4', b'abcdef', 'video/mp4')},
        )
    assert result.status_code == 503
    detail = result.json()['detail']
    assert detail['code'] == 'DIRECT_VIDEO_UNCONFIGURED'
    assert detail['direct_video']['fallback_reason'] == reason
    assert detail['direct_video']['called'] is False
    assert video_config == []
