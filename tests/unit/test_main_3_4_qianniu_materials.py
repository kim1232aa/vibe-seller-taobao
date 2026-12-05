import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from app.auth import get_current_user
from app.database import get_db
from app.main_3_4 import (
    qianniu_material_browser as browser_module,
    qianniu_materials,
)
from app.main_3_4.cdp_driver import CdpDriverError
from app.main_3_4.qianniu_spec import ALL_SUCAI_ROUTE_SPEC
from app.main_3_4.session_provider import OpenedSucaiSession
from app.main_3_4.vision_models_export import (
    default_generation_model,
    generation_model_ids,
    review_model_ids,
)
from app.main_3_4.wiring import get_browser_manager
from app.main_3_4.writeback import VerifiedSession
from app.models.store import Store
from app.routers.main_3_4_materials import materials_router

STORE_ID = 'store-example'
ITEM_ID = '100000000001'
ITEM_ID_2 = '100000000002'
ROOT = f'/api/stores/{STORE_ID}/main-3-4'
SELLER = 'https://qn.taobao.com/home.htm'
YINHE = 'https://sale.taobao.com/dpss/yinhe/list/query.do'
IMAGE = 'https://img.alicdn.com/example/widget.jpg'
IMAGE_2 = 'https://img.alicdn.com/example/white.jpg'
IMAGE_3 = 'https://img.alicdn.com/example/m34.jpg'
RENDER = 'mtop.com.alibaba.yinhe.itemMainImage.render'
FEEDS = 'mtop.taobao.feeds.material.item.list'
TESTS = 'mtop.taobao.qn.copilot.framework.listmodel.data.search'

pytestmark = pytest.mark.unit


def _make_frame(url, *, has_mtop=True, has_tb_token=True, blocked=None):
    evaluate = AsyncMock()

    async def side_effect(script, *args):
        if not args:
            return {
                'origin': url.split('/home')[0].split('/dpss')[0],
                'blocked': blocked,
                'hasMtop': has_mtop,
                'hasTbToken': has_tb_token,
            }
        return await evaluate(script, *args)

    frame = SimpleNamespace(
        url=url,
        evaluate=AsyncMock(side_effect=side_effect),
        query_mock=evaluate,
    )
    return frame


@pytest.fixture
def bound_client(monkeypatch):
    seller_frame = _make_frame(SELLER, has_mtop=True, has_tb_token=True)
    sale_frame = _make_frame(YINHE, has_mtop=False, has_tb_token=True)
    foreign_frame = _make_frame('https://example.com/?host=qn.taobao.com')
    own_page = SimpleNamespace(url=SELLER, frames=[seller_frame])
    user_page = SimpleNamespace(frames=[sale_frame, foreign_frame])
    context = SimpleNamespace(pages=[user_page, own_page])
    own_page.context = context
    user_page.context = context
    driver = SimpleNamespace(
        page=own_page,
        open_page=AsyncMock(),
        close=AsyncMock(),
    )
    session = VerifiedSession(
        store_id=STORE_ID,
        store_name='Example store',
        is_logged_in=True,
        verified_route='qianniu_all_sucai_v1',
        external=True,
    )
    cleanup = AsyncMock()
    opened = OpenedSucaiSession(driver=driver, session=session)
    resolve_mock = AsyncMock(return_value=(opened, cleanup))
    monkeypatch.setattr(
        browser_module, 'resolve_session_for_store', resolve_mock
    )

    store = Store(id=STORE_ID, name='Example store', platforms='["taobao"]')
    db = SimpleNamespace(get=AsyncMock(return_value=store))
    manager = SimpleNamespace(
        refresh_external_session=AsyncMock(),
        get_cdp_port=lambda store_id: 62000 if store_id == STORE_ID else None,
    )
    app = FastAPI()
    app.include_router(
        materials_router, prefix='/api/stores/{store_id}/main-3-4'
    )
    app.dependency_overrides.update({
        get_db: lambda: db,
        get_current_user: lambda: SimpleNamespace(id='user-example'),
        get_browser_manager: lambda: manager,
    })
    with TestClient(app) as client:
        yield SimpleNamespace(
            client=client,
            seller=seller_frame,
            sale=sale_frame,
            foreign=foreign_frame,
            context=context,
            own_page=own_page,
            user_page=user_page,
            driver=driver,
            session=session,
            cleanup=cleanup,
            resolve_mock=resolve_mock,
            manager=manager,
            db=db,
        )


def _mtop(data):
    return {'status': 200, 'body': {'ret': ['SUCCESS::example'], 'data': data}}


def _yinhe_page(items, *, current=2, size=10, total=21):
    return {
        'success': True,
        'data': {
            'currentPage': current,
            'pageSize': size,
            'total': total,
            'list': items,
        },
    }


def test_material_list_parses_yinhe_form_and_server_page_size(bound_client):
    bound = bound_client
    bound.sale.query_mock.return_value = {
        'status': 200,
        'body': _yinhe_page(
            [
                {
                    'domainInfo': {
                        'domainId': ITEM_ID,
                        'info': {
                            'itemId': int(ITEM_ID),
                            'itemName': 'Example widget',
                            'itemPic': 'i1/example/cover.jpg',
                            'itemStatus': 1,
                            'itemStatusName': '出售中',
                        },
                    },
                    'material': [
                        {
                            'groupName': '素材表单',
                            'formVOList': [
                                {
                                    'title': '素材表单',
                                    'form': {
                                        'items': [
                                            {
                                                'name': 'sellPoint1',
                                                'title': '卖点1',
                                                'defaultValue': 'Breathable cotton',
                                                'componentProps': {
                                                    'materialStatusName': '审核通过'
                                                },
                                            }
                                        ]
                                    },
                                }
                            ],
                        },
                        {
                            'groupName': '主图',
                            'formVOList': [
                                {
                                    'form': {
                                        'items': [
                                            {
                                                'name': 'itemPic',
                                                'title': '主图',
                                                'defaultValue': {
                                                    'count': 10,
                                                    'cover': IMAGE,
                                                },
                                            }
                                        ]
                                    }
                                }
                            ],
                        },
                        {
                            'groupName': '白底图',
                            'formVOList': [
                                {
                                    'form': {
                                        'items': [
                                            {
                                                'name': 'itemWhiteImg',
                                                'title': '白底图',
                                                'defaultValue': {
                                                    'picUrl': IMAGE_2,
                                                },
                                                'componentProps': {
                                                    'materialStatusName': '审核通过'
                                                },
                                            }
                                        ]
                                    }
                                }
                            ],
                        },
                    ],
                },
                {
                    'domainInfo': {
                        'domainId': ITEM_ID_2,
                        'info': {
                            'itemName': 'Example widget 2',
                            'itemPic': 'invalid relative?',
                            'itemStatusName': '仓库中',
                        },
                    },
                    'material': [],
                },
            ],
            current=2,
            size=10,
            total=21,
        ),
    }
    response = bound.client.get(f'{ROOT}/materials?page=2&page_size=20')
    assert response.status_code == 200
    assert response.headers['Cache-Control'] == 'no-store'
    assert response.json() == {
        'current_page': 2,
        'page_size': 10,
        'total': 21,
        'items': [
            {
                'item_id': ITEM_ID,
                'title': 'Example widget',
                'status': '出售中',
                'cover_url': (
                    'https://img.alicdn.com/bao/upload/i1/example/cover.jpg'
                ),
                'price': None,
                'materials': [
                    {'url': IMAGE, 'kind': '主图', 'status': None},
                    {'url': IMAGE_2, 'kind': '白底图', 'status': '审核通过'},
                ],
                'summaries': [
                    {
                        'group': '素材表单',
                        'name': 'sellPoint1',
                        'label': '卖点1',
                        'status': '审核通过',
                        'text': 'Breathable cotton',
                        'count': None,
                        'image_url': None,
                    },
                    {
                        'group': '主图',
                        'name': 'itemPic',
                        'label': '主图',
                        'status': None,
                        'text': None,
                        'count': 10,
                        'image_url': IMAGE,
                    },
                    {
                        'group': '白底图',
                        'name': 'itemWhiteImg',
                        'label': '白底图',
                        'status': '审核通过',
                        'text': None,
                        'count': None,
                        'image_url': IMAGE_2,
                    },
                ],
                'tags': [],
            },
            {
                'item_id': ITEM_ID_2,
                'title': 'Example widget 2',
                'status': '仓库中',
                'cover_url': None,
                'price': None,
                'materials': [],
                'summaries': [],
                'tags': [],
            },
        ],
    }
    params = bound.sale.query_mock.await_args.args[1]
    assert params == {
        'url': YINHE,
        'method': 'GET',
        'data': {
            'code': 'sellerMaterialDataListV2',
            'useNewForm': 'true',
            'sceneId': 24,
            'productionConfigId': 46,
            'currentPage': 2,
            'pageSize': 20,
        },
        'isMtop': False,
        'includeTbToken': True,
    }
    bound.resolve_mock.assert_awaited_once()
    bound.cleanup.assert_awaited_once()
    bound.seller.query_mock.assert_not_awaited()
    bound.foreign.evaluate.assert_not_awaited()


def test_main_image_render_decodes_value_array_and_pads_slots(bound_client):
    bound = bound_client
    bound.seller.query_mock.return_value = _mtop({
        'errorCode': 0,
        'value': json.dumps([
            {'name': 'icmp_global', 'value': {'example': True}},
            {'name': 'id', 'value': int(ITEM_ID)},
            {
                'name': 'images',
                'value': [
                    {'url': '//img.alicdn.com/example/s1.jpg'},
                    {'url': IMAGE},
                ],
            },
            {'name': 'threeToFourImages', 'value': [{'url': IMAGE_3}]},
        ]),
    })
    response = bound.client.get(f'{ROOT}/materials/{ITEM_ID}/slots')
    assert response.status_code == 200
    assert response.json() == {
        'item_id': ITEM_ID,
        'square': [
            'https://img.alicdn.com/example/s1.jpg',
            IMAGE,
            None,
            None,
            None,
        ],
        'portrait': [IMAGE_3, None, None, None, None],
    }
    params = bound.seller.query_mock.await_args.args[1]
    assert params['url'].endswith(f'/{RENDER}/1.0/')
    assert params['api'] == RENDER
    assert params['method'] == 'POST'
    assert params['isMtop'] is True
    assert params['data'] == {'itemId': int(ITEM_ID)}


def test_slots_accepts_zero_length_and_refuses_overflow_or_bad_id(
    bound_client,
):
    bound = bound_client
    bound.seller.query_mock.return_value = _mtop({
        'errorCode': 0,
        'value': json.dumps([
            {'name': 'id', 'value': ITEM_ID},
            {'name': 'images', 'value': []},
            {'name': 'threeToFourImages', 'value': []},
        ]),
    })
    response = bound.client.get(f'{ROOT}/materials/{ITEM_ID}/slots')
    assert response.status_code == 200
    assert response.json() == {
        'item_id': ITEM_ID,
        'square': [None] * 5,
        'portrait': [None] * 5,
    }

    bound.seller.query_mock.return_value = _mtop({
        'errorCode': 0,
        'value': json.dumps([
            {'name': 'id', 'value': ITEM_ID},
            {'name': 'images', 'value': [{'url': IMAGE}] * 6},
            {'name': 'threeToFourImages', 'value': []},
        ]),
    })
    overflow = bound.client.get(f'{ROOT}/materials/{ITEM_ID}/slots')
    assert overflow.status_code == 502
    assert overflow.json()['detail']['code'] == 'parse_error'

    bound.seller.query_mock.return_value = _mtop({
        'errorCode': 0,
        'value': json.dumps([
            {'name': 'id', 'value': ITEM_ID_2},
            {'name': 'images', 'value': []},
            {'name': 'threeToFourImages', 'value': []},
        ]),
    })
    mismatch = bound.client.get(f'{ROOT}/materials/{ITEM_ID}/slots')
    assert mismatch.status_code == 502
    assert mismatch.json()['detail']['code'] == 'parse_error'


def test_feeds_materials_uses_get_mtop_and_parses_model(bound_client):
    bound = bound_client
    bound.seller.query_mock.return_value = _mtop({
        'model': {
            # The feed API echoes pageIndex as pageNo + 1 (measured live).
            'pageIndex': 3,
            'pageSize': 10,
            'pageCount': 3,
            'totalCount': 25,
            'hasNext': True,
            'data': [
                {
                    'itemId': ITEM_ID,
                    'title': 'Example feed widget',
                    'mainImg': IMAGE,
                    'upShelf': True,
                    'itemPrice': '10.8',
                    'defaultContents': [
                        {
                            'baseInfo': {
                                'cover': {'url': IMAGE},
                                'pictures': [{'url': IMAGE_2}],
                            }
                        }
                    ],
                    'itemTags': [{'flagName': 'New Arrival'}],
                }
            ],
        }
    })
    response = bound.client.get(f'{ROOT}/materials/feeds?page=2&page_size=20')
    assert response.status_code == 200
    assert response.json() == {
        'current_page': 2,
        'page_size': 10,
        'total': 25,
        'items': [
            {
                'item_id': ITEM_ID,
                'title': 'Example feed widget',
                'status': '上架',
                'cover_url': IMAGE,
                'price': '10.8',
                'materials': [
                    {'url': IMAGE, 'kind': '封面', 'status': None},
                    {'url': IMAGE_2, 'kind': '搜推图', 'status': None},
                ],
                'summaries': [],
                'tags': ['New Arrival'],
            }
        ],
    }
    params = bound.seller.query_mock.await_args.args[1]
    assert params['url'].endswith(f'/{FEEDS}/1.0/')
    assert params['method'] == 'GET'
    assert params['isMtop'] is True
    assert params['data'] == {
        'pageNo': 2,
        'pageSize': 20,
        'scene': 'material_center',
        'condition': '{}',
        'orderBys': '',
        'statWindow': '30d',
        'source': 'qn_material_center',
    }


def test_material_test_reads_all_tab_and_allows_empty_datalist(bound_client):
    bound = bound_client
    bound.seller.query_mock.return_value = _mtop({
        'result': {
            'currentPage': 2,
            'pageSize': 10,
            'total': 31,
            'list': [
                {
                    'domainId': ITEM_ID,
                    'head': {
                        'itemTitle': 'Example widget test',
                        'itemStatusName': '出售中',
                        'originSourcePic11': 'i1/example/o11.jpg',
                        'originSourcePic34': IMAGE_3,
                    },
                    'columns': {
                        'test_data': {
                            'dataList': [
                                {
                                    'experimentTaskId': 90000001,
                                    'imageTestSource': 'common_search',
                                    'testStatus': -1,
                                    'originImageMetrics': {
                                        '1:1': [{'imageUrl': IMAGE}],
                                        '3:4': [{'imageUrl': IMAGE_3}],
                                    },
                                }
                            ]
                        }
                    },
                },
                {
                    'domainId': ITEM_ID_2,
                    'head': {
                        'itemTitle': 'Untested widget',
                        'itemStatusName': '出售中',
                    },
                    'columns': {'test_data': {}},
                },
            ],
        }
    })
    response = bound.client.get(f'{ROOT}/material-tests?page=2&page_size=10')
    assert response.status_code == 200
    assert response.json() == {
        'current_page': 2,
        'page_size': 10,
        'total': 31,
        'items': [
            {
                'task_id': '90000001',
                'item_id': ITEM_ID,
                'title': 'Example widget test',
                'item_status': '出售中',
                'status': '-1',
                'origin_1_1_url': (
                    'https://img.alicdn.com/bao/upload/i1/example/o11.jpg'
                ),
                'origin_3_4_url': IMAGE_3,
                'materials': [
                    {'url': IMAGE, 'kind': '1:1', 'status': '-1'},
                    {'url': IMAGE_3, 'kind': '3:4', 'status': '-1'},
                ],
                'experiments': [
                    {
                        'task_id': '90000001',
                        'source': 'common_search',
                        'status': '-1',
                        'images_1_1': [IMAGE],
                        'images_3_4': [IMAGE_3],
                    }
                ],
            },
            {
                'task_id': None,
                'item_id': ITEM_ID_2,
                'title': 'Untested widget',
                'item_status': '出售中',
                'status': None,
                'origin_1_1_url': None,
                'origin_3_4_url': None,
                'materials': [],
                'experiments': [],
            },
        ],
    }
    params = bound.seller.query_mock.await_args.args[1]
    assert params['url'].endswith(f'/{TESTS}/1.0/')
    assert params['method'] == 'GET'
    assert params['data'] == {
        'modelCode': 'image_test_mgr',
        'params': '{"tabCode":"all"}',
        'currentPage': 2,
        'pageSize': 10,
    }
    assert (
        bound.client.post(f'{ROOT}/material-tests', json={}).status_code == 405
    )
    bound.seller.query_mock.assert_awaited_once()


def test_frame_selection_prefers_mtop_tab_and_falls_back_to_all_sucai(
    bound_client,
):
    bound = bound_client
    shell_frame = _make_frame(
        'https://myseller.taobao.com/home.htm', has_mtop=False
    )
    ready_frame = _make_frame(
        'https://qn.taobao.com/home.htm/material-center', has_mtop=True
    )
    ready_frame.query_mock.return_value = _mtop({
        'result': {'currentPage': 1, 'pageSize': 10, 'total': 0, 'list': []}
    })
    bound.user_page.frames = [shell_frame]
    bound.own_page.frames = [ready_frame]

    res = bound.client.get(f'{ROOT}/material-tests')
    assert res.status_code == 200
    shell_frame.query_mock.assert_not_awaited()
    ready_frame.query_mock.assert_awaited_once()

    no_mtop_only = _make_frame('https://qn.taobao.com/home.htm', has_mtop=False)
    bound.user_page.frames = []
    bound.own_page.frames = [no_mtop_only]
    sdk_err = bound.client.get(f'{ROOT}/material-tests')
    assert sdk_err.status_code == 502
    assert sdk_err.json()['detail']['code'] == 'sdk_unavailable'
    bound.driver.open_page.assert_awaited_once_with(
        ALL_SUCAI_ROUTE_SPEC.page_url
    )


def test_materials_fallback_prefers_mtop_seller_tab_when_no_sale_tab(
    bound_client,
):
    bound = bound_client
    shell_frame = _make_frame(
        'https://myseller.taobao.com/home.htm', has_mtop=False
    )
    mtop_frame = _make_frame(SELLER, has_mtop=True)
    mtop_frame.query_mock.return_value = {
        'status': 200,
        'body': _yinhe_page([], current=1, size=10, total=0),
    }
    bound.user_page.frames = [shell_frame]
    bound.own_page.frames = [mtop_frame]

    res = bound.client.get(f'{ROOT}/materials')
    assert res.status_code == 200
    shell_frame.query_mock.assert_not_awaited()
    mtop_frame.query_mock.assert_awaited_once()


def test_rejects_untrusted_image_origin_in_material_items(bound_client):
    bound = bound_client
    bound.sale.query_mock.return_value = {
        'status': 200,
        'body': _yinhe_page(
            [
                {
                    'domainInfo': {'domainId': ITEM_ID, 'info': {}},
                    'material': [
                        {
                            'groupName': '白底图',
                            'formVOList': [
                                {
                                    'form': {
                                        'items': [
                                            {
                                                'name': 'itemWhiteImg',
                                                'defaultValue': {
                                                    'picUrl': (
                                                        'https://evil.example/x.jpg'
                                                    )
                                                },
                                            }
                                        ]
                                    }
                                }
                            ],
                        }
                    ],
                }
            ],
            current=1,
            size=10,
            total=1,
        ),
    }
    response = bound.client.get(f'{ROOT}/materials')
    assert response.status_code == 502
    assert response.json()['detail']['code'] == 'parse_error'


@pytest.mark.parametrize(
    ('raw', 'status', 'code'),
    [
        ({'status': 403, 'body': {}}, 409, 'human_required'),
        (
            {'status': 200, 'body': {'ret': ['FAIL_SYS_USER_VALIDATE::x']}},
            409,
            'human_required',
        ),
        (
            {'status': 200, 'body': {'ret': ['FAIL_SYS_TOKEN_EXOIRED::x']}},
            409,
            'session_unavailable',
        ),
        ({'status': 302, 'body': {}}, 409, 'session_unavailable'),
        ({'status': 0, 'body': {}}, 502, 'network_error'),
        (
            {'status': 200, 'body': {'ret': ['SUCCESS'], 'data': {}}},
            502,
            'parse_error',
        ),
    ],
)
def test_material_read_errors_never_retry_or_return_fake_empty(
    bound_client, raw, status, code
):
    bound = bound_client
    bound.seller.query_mock.return_value = raw
    response = bound.client.get(f'{ROOT}/material-tests')
    assert response.status_code == status
    assert response.json()['detail']['code'] == code
    assert response.headers['Cache-Control'] == 'no-store'
    bound.seller.query_mock.assert_awaited_once()
    bound.sale.query_mock.assert_not_awaited()
    bound.cleanup.assert_awaited_once()


def test_visible_challenge_aborts_before_query_execution(bound_client):
    bound = bound_client
    challenged = _make_frame(SELLER, has_mtop=True, blocked='human_required')
    bound.own_page.frames = [challenged]
    response = bound.client.get(f'{ROOT}/material-tests')
    assert response.status_code == 409
    assert response.json()['detail']['code'] == 'human_required'
    challenged.query_mock.assert_not_awaited()
    bound.cleanup.assert_awaited_once()


def test_invalid_request_or_unbound_store_does_not_contact_the_browser(
    bound_client,
):
    bound = bound_client
    assert bound.client.get(f'{ROOT}/materials?page=0').status_code == 422
    assert (
        bound.client.get(f'{ROOT}/materials?page_size=101').status_code == 422
    )
    assert (
        bound.client.get(f'{ROOT}/materials/not-an-id/slots').status_code == 422
    )
    bound.resolve_mock.return_value = (None, None)
    response = bound.client.get(f'{ROOT}/materials')
    assert response.status_code == 409
    assert response.json()['detail']['code'] == 'session_unavailable'


def test_external_session_enforces_open_tab_guard_before_query(
    bound_client, monkeypatch
):
    bound = bound_client
    guard = AsyncMock()
    calls = []

    def check_guard(session, action):
        calls.append((session.external, action))
        guard()

    monkeypatch.setattr(
        browser_module, 'assert_external_action_allowed', check_guard
    )
    bound.sale.query_mock.return_value = {
        'status': 200,
        'body': _yinhe_page([], current=1, size=10, total=0),
    }
    response = bound.client.get(f'{ROOT}/materials')
    assert response.status_code == 200
    assert calls == [(True, 'open_tab')]
    bound.cleanup.assert_awaited_once()


def test_material_list_rejects_wrong_page_and_accepts_true_empty(bound_client):
    bound = bound_client
    bound.sale.query_mock.return_value = {
        'status': 200,
        'body': _yinhe_page([], current=2, size=10, total=21),
    }
    assert bound.client.get(f'{ROOT}/materials').status_code == 502
    bound.sale.query_mock.return_value = {
        'status': 200,
        'body': _yinhe_page([], current=1, size=10, total=0),
    }
    response = bound.client.get(f'{ROOT}/materials')
    assert response.status_code == 200
    assert response.json()['items'] == []
    assert response.json()['total'] == 0


def test_material_reads_do_not_use_untrusted_frames(bound_client):
    bound = bound_client
    bound.user_page.frames = [bound.foreign]
    bound.own_page.frames = [bound.foreign]
    response = bound.client.get(f'{ROOT}/material-tests')
    assert response.status_code == 409
    assert response.json()['detail']['code'] == 'session_unavailable'
    bound.foreign.evaluate.assert_not_awaited()


def test_feeds_down_shelf_and_slots_error_code_and_tmall_route(
    bound_client, monkeypatch
):
    bound = bound_client
    bound.seller.query_mock.return_value = _mtop({
        'model': {
            'pageIndex': 2,
            'pageSize': 10,
            'totalCount': 1,
            'data': [
                {
                    'itemId': ITEM_ID,
                    'title': 'Off shelf widget',
                    'mainImg': IMAGE,
                    'upShelf': False,
                    'itemPrice': 19.5,
                    'defaultContents': [],
                    'itemTags': [],
                }
            ],
        }
    })
    res = bound.client.get(f'{ROOT}/materials/feeds')
    assert res.status_code == 200
    assert res.json()['items'][0]['status'] == '下架'
    assert res.json()['items'][0]['price'] == '19.5'
    assert (
        bound.resolve_mock.await_args.kwargs['route_url']
        == 'https://qn.taobao.com/home.htm'
    )

    bound.seller.query_mock.return_value = _mtop({
        'errorCode': 500,
        'value': '[]',
    })
    err_slots = bound.client.get(f'{ROOT}/materials/{ITEM_ID}/slots')
    assert err_slots.status_code == 502
    assert err_slots.json()['detail']['code'] == 'api_error'

    tmall_store = Store(
        id=STORE_ID, name='Example tmall', platforms='["tmall"]'
    )
    bound.db.get.return_value = tmall_store
    bound.sale.query_mock.return_value = {
        'status': 200,
        'body': _yinhe_page([], current=1, size=10, total=0),
    }
    tmall_res = bound.client.get(f'{ROOT}/materials')
    assert tmall_res.status_code == 200
    assert (
        bound.resolve_mock.await_args.kwargs['route_url']
        == 'https://myseller.taobao.com/home.htm'
    )


def test_sdk_fallback_survives_cdp_driver_error_and_cleans_up(bound_client):
    bound = bound_client
    no_mtop = _make_frame('https://qn.taobao.com/home.htm', has_mtop=False)
    bound.user_page.frames = []
    bound.own_page.frames = [no_mtop]
    bound.driver.open_page = AsyncMock(
        side_effect=CdpDriverError(
            'settle_all_sucai', '#icestarkNode', 'timeout'
        )
    )
    res = bound.client.get(f'{ROOT}/material-tests')
    assert res.status_code == 502
    assert res.json()['detail']['code'] == 'sdk_unavailable'
    bound.cleanup.assert_awaited_once()


def _yinhe_body_with_video_cover(cover_url):
    return {
        'status': 200,
        'body': _yinhe_page(
            [
                {
                    'domainInfo': {'domainId': ITEM_ID, 'info': {}},
                    'material': [
                        {
                            'groupName': '视频',
                            'formVOList': [
                                {
                                    'title': '主图视频',
                                    'form': {
                                        'items': [
                                            {
                                                'name': 'itemVideo',
                                                'defaultValue': {
                                                    'cover': {'url': cover_url},
                                                },
                                            }
                                        ]
                                    },
                                }
                            ],
                        }
                    ],
                }
            ],
            current=1,
            size=10,
            total=1,
        ),
    }


def test_material_list_upgrades_plain_http_cdn_cover_to_https(bound_client):
    bound = bound_client
    bound.sale.query_mock.return_value = _yinhe_body_with_video_cover(
        'http://img.alicdn.com/example/widget-cover.jpg'
    )
    response = bound.client.get(f'{ROOT}/materials')
    assert response.status_code == 200
    materials = response.json()['items'][0]['materials']
    assert materials == [
        {
            'url': 'https://img.alicdn.com/example/widget-cover.jpg',
            'kind': '主图视频',
            'status': None,
        }
    ]


@pytest.mark.parametrize(
    'cover_url',
    [
        'http://evil.example/x.jpg',
        'https://evil.example/x.jpg',
        'http://img.alicdn.com.evil.example/x.jpg',
        'http://alicdn.com/x.jpg',
        'http://img.alicdn.com@evil.example/x.jpg',
    ],
)
def test_material_list_still_refuses_untrusted_hosts(bound_client, cover_url):
    bound = bound_client
    bound.sale.query_mock.return_value = _yinhe_body_with_video_cover(cover_url)
    response = bound.client.get(f'{ROOT}/materials')
    assert response.status_code == 502
    assert response.json()['detail']['code'] == 'parse_error'


def test_read_error_refuses_unknown_codes_and_keeps_evidence_out_of_response(
    bound_client, caplog,
):
    with pytest.raises(ValueError, match='unknown material read error code'):
        browser_module.MaterialReadError('not_a_code')

    bound = bound_client
    bound.sale.query_mock.return_value = {
        'status': 200,
        'body': _yinhe_page([], current=3, size=10, total=21),
    }
    with caplog.at_level('WARNING', logger='app.routers.main_3_4_materials'):
        response = bound.client.get(f'{ROOT}/materials')
    assert response.status_code == 502
    body = response.text
    assert 'requested=' not in body and 'echoed=' not in body
    assert body.count('parse_error') == 1
    logged = [rec.getMessage() for rec in caplog.records]
    assert any(
        'code=parse_error' in msg
        and 'requested=1 echoed=3 size=10 total=21 rows=0' in msg
        for msg in logged
    )


def _feed_model(page_index, rows, *, size=10, total=32):
    return {
        'pageIndex': page_index,
        'pageSize': size,
        'totalCount': total,
        'data': rows,
    }


def _feed_row(item_id, title):
    return {
        'itemId': item_id,
        'title': title,
        'mainImg': IMAGE,
        'upShelf': True,
        'itemPrice': '1.5',
        'defaultContents': [],
        'itemTags': [],
    }


@pytest.mark.parametrize(
    ('page', 'page_size', 'echoed', 'rows', 'expected_first'),
    [
        # Measured on the live mtop.taobao.feeds.material.item.list API
        # (pageSize 10, totalCount 32). Rows follow pageNo 1-based; the
        # echoed pageIndex is always pageNo + 1 as a STRING, so UI page N
        # is pageNo N echoed as "N+1". The last page carries the remainder.
        (1, 10, '2', 10, 100000000000),
        (2, 10, '3', 10, 100000000010),
        (3, 10, '4', 10, 100000000020),
        (4, 10, '5', 2, 100000000030),
        (1, 20, '2', 20, 100000000000),
    ],
)
def test_feeds_pages_follow_page_no_and_echo_is_one_ahead(
    bound_client, page, page_size, echoed, rows, expected_first
):
    bound = bound_client
    bound.seller.query_mock.return_value = _mtop({
        'model': _feed_model(
            echoed,
            [
                _feed_row(str(100000000000 + (page - 1) * page_size + i), 'w')
                for i in range(rows)
            ],
            size=page_size,
        )
    })
    response = bound.client.get(
        f'{ROOT}/materials/feeds?page={page}&page_size={page_size}'
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload['current_page'] == page
    assert payload['page_size'] == page_size
    assert payload['total'] == 32
    assert [item['item_id'] for item in payload['items']][0] == str(
        expected_first
    )
    assert len(payload['items']) == rows
    assert bound.seller.query_mock.await_args.args[1]['data']['pageNo'] == page


@pytest.mark.parametrize(
    ('page', 'size', 'echoed', 'rows', 'total'),
    [
        # Echo that is not exactly one ahead of the requested page: sending
        # pageNo 0 for UI page 1 comes back as "1" (the rows would be right,
        # the page cannot be confirmed).
        (1, 10, '1', 10, 32),
        # A page that starts past the end must not come back non-empty.
        (5, 10, '6', 10, 32),
        # The last page may not run past the total (rows 31..40 of 32).
        (4, 10, '5', 10, 32),
        # More rows than the page size is not a page.
        (1, 10, '2', 11, 32),
    ],
)
def test_feeds_rejects_wrong_or_impossible_pages(
    bound_client, page, size, echoed, rows, total
):
    bound = bound_client
    bound.seller.query_mock.return_value = _mtop({
        'model': _feed_model(
            echoed, [_feed_row(ITEM_ID, 'w')] * rows, size=size, total=total
        )
    })
    response = bound.client.get(
        f'{ROOT}/materials/feeds?page={page}&page_size=10'
    )
    assert response.status_code == 502
    assert response.json()['detail']['code'] == 'parse_error'
    # The reason stays in the server log, never in the response.
    assert 'echoed=' not in response.text


def test_page_data_reports_the_shape_it_rejected():
    data = {'currentPage': 2, 'pageSize': 10, 'total': 21, 'list': [{}]}
    assert qianniu_materials._page_data(data, 2) == (10, 21, [{}])
    with pytest.raises(browser_module.MaterialReadError) as wrong_page:
        qianniu_materials._page_data(data, 1)
    assert (
        wrong_page.value.evidence
        == 'page: requested=1 echoed=2 size=10 total=21 rows=1'
    )
    with pytest.raises(browser_module.MaterialReadError) as empty_early:
        qianniu_materials._page_data(
            {'currentPage': 1, 'pageSize': 10, 'total': 21, 'list': []}, 1
        )
    assert 'requested=1 echoed=1 size=10 total=21 rows=0' in (
        empty_early.value.evidence
    )
    with pytest.raises(browser_module.MaterialReadError) as overruns:
        qianniu_materials._page_data(
            {'currentPage': 2, 'pageSize': 10, 'total': 21, 'list': [{}] * 12},
            2,
        )
    assert overruns.value.evidence.endswith('rows=12')
    # A short page that still ends inside the total is a valid page: the
    # server may return fewer rows than the size without reaching the end.
    assert qianniu_materials._page_data(
        {'currentPage': 2, 'pageSize': 10, 'total': 21, 'list': [{}] * 3}, 2
    ) == (10, 21, [{}] * 3)


@pytest.mark.parametrize(
    'raw',
    [
        'http://[::1/x.jpg',
        'https://[::1/x.jpg',
    ],
)
def test_malformed_authority_is_a_parse_error_not_a_crash(raw):
    # urlsplit raises before a hostname exists; the evidence must not
    # reference an unbound variable, and it must not echo the raw value.
    with pytest.raises(browser_module.MaterialReadError) as err:
        qianniu_materials._image_url(raw)
    assert err.value.code == 'parse_error'
    assert err.value.evidence == 'image url: malformed, unparseable authority'
    assert '::1' not in err.value.evidence
    assert 'notaport' not in err.value.evidence


@pytest.mark.parametrize(
    ('raw', 'host_in_evidence', 'absent'),
    [
        ('https://evil.example/secret/product-12345.jpg', 'evil.example',
         'product-12345'),
        # urlsplit accepts this, but netloc != hostname, so the canonical
        # form check refuses it before any request could be made.
        ('http://img.alicdn.com:notaport/x.jpg', 'img.alicdn.com', 'notaport'),
    ],
)
def test_untrusted_host_evidence_names_the_host_but_not_the_path(
    raw, host_in_evidence, absent,
):
    with pytest.raises(browser_module.MaterialReadError) as err:
        qianniu_materials._image_url(raw)
    assert err.value.evidence == (
        f"image url: untrusted image host='{host_in_evidence}'"
    )
    assert absent not in err.value.evidence


def test_material_test_skips_numeric_metrics_and_keeps_urls(bound_client):
    # originImageMetrics mixes image entries with numeric metrics (a CTR of
    # 0.05, a count of 12). A number is not a bad URL — it is not a URL at
    # all, and it must not fail the whole page.
    bound = bound_client
    bound.seller.query_mock.return_value = _mtop({
        'result': {
            'currentPage': 1,
            'pageSize': 10,
            'total': 1,
            'list': [
                {
                    'domainId': ITEM_ID,
                    'head': {'itemTitle': 'widget'},
                    'columns': {
                        'test_data': {
                            'dataList': [
                                {
                                    'experimentTaskId': 1,
                                    'originImageMetrics': {
                                        '1:1': [
                                            {'imageUrl': IMAGE},
                                            0.05,
                                            12,
                                        ],
                                        '3:4': [{'imageUrl': IMAGE_3}, True],
                                    },
                                }
                            ]
                        }
                    },
                }
            ],
        }
    })
    response = bound.client.get(f'{ROOT}/material-tests')
    assert response.status_code == 200, response.text
    item = response.json()['items'][0]
    assert [m['url'] for m in item['materials']] == [IMAGE, IMAGE_3]


def test_material_test_still_refuses_a_malformed_url_string(bound_client):
    # Skipping metrics must not also skip a broken URL string.
    bound = bound_client
    bound.seller.query_mock.return_value = _mtop({
        'result': {
            'currentPage': 1,
            'pageSize': 10,
            'total': 1,
            'list': [
                {
                    'domainId': ITEM_ID,
                    'head': {'itemTitle': 'widget'},
                    'columns': {
                        'test_data': {
                            'dataList': [
                                {
                                    'experimentTaskId': 1,
                                    'originImageMetrics': {
                                        '1:1': ['https://evil.example/x.jpg']
                                    },
                                }
                            ]
                        }
                    },
                }
            ],
        }
    })
    response = bound.client.get(f'{ROOT}/material-tests')
    assert response.status_code == 502
    assert response.json()['detail']['code'] == 'parse_error'


def test_ai_models_route_serves_the_server_catalogue(bound_client):
    # The pickers must be able to offer exactly what the server accepts.
    bound = bound_client
    res = bound.client.get(f'{ROOT}/ai-models')
    assert res.status_code == 200
    assert res.headers['Cache-Control'] == 'no-store'
    body = res.json()
    assert body['generation_models'] == generation_model_ids()
    # Measured to ignore the size parameter, so it is never offered.
    assert 'codex/gpt-image-2' not in body['generation_models']
    assert body['review_models'] == review_model_ids()
    assert body['default_generation_model'] == default_generation_model()
    # The default must be one of the offered ids, or a picker cannot show it.
    assert body['default_generation_model'] in body['generation_models']
    assert body['default_review_model'] in body['review_models']
    # A read of a static catalogue must not touch the browser at all.
    bound.resolve_mock.assert_not_awaited()


def test_a_bad_row_names_its_index_and_item_id_in_the_log(bound_client, caplog):
    # One malformed row must not become an anonymous whole-page failure: the
    # log has to say which row (and which item, when known) broke.
    bound = bound_client
    bound.seller.query_mock.return_value = _mtop({
        'result': {
            'currentPage': 1,
            'pageSize': 10,
            'total': 2,
            'list': [
                {'domainId': ITEM_ID, 'head': {'itemTitle': 'ok'}},
                {'domainId': ITEM_ID_2, 'head': {'itemTitle': 'ok'},
                 'columns': {'test_data': {'dataList': 'not-a-list'}}},
            ],
        }
    })
    with caplog.at_level('WARNING', logger='app.routers.main_3_4_materials'):
        response = bound.client.get(f'{ROOT}/material-tests')
    assert response.status_code == 502
    assert response.json()['detail']['code'] == 'parse_error'
    logged = [rec.getMessage() for rec in caplog.records]
    assert any(
        'row 2' in msg
        and ITEM_ID_2 in msg
        and 'dataList: expected a list, got str' in msg
        for msg in logged
    ), logged


@pytest.mark.parametrize(
    ('body', 'evidence'),
    [
        # mtop business failures keep their safe code in the log.
        (
            {'status': 200, 'body': {'ret': ['FAIL_SYS_ACCESS_FLOW_LIMITED::x']}},
            'MTOP returned FAIL_SYS_ACCESS_FLOW_LIMITED',
        ),
        # The tests API's own errorCode shape now maps to api_error, not the
        # anonymous parse_error it used to collapse into.
        (
            {'status': 200, 'body': {'ret': ['SUCCESS::x'], 'data': {
                'result': {'errorCode': 500, 'currentPage': 1, 'pageSize': 10,
                           'total': 0, 'list': []}}}},
            'errorCode=500',
        ),
    ],
)
def test_business_errors_carry_their_code_in_the_log(
    bound_client, caplog, body, evidence,
):
    bound = bound_client
    bound.seller.query_mock.return_value = body
    with caplog.at_level('WARNING', logger='app.routers.main_3_4_materials'):
        response = bound.client.get(f'{ROOT}/material-tests')
    assert response.status_code == 502
    assert response.json()['detail']['code'] == 'api_error'
    assert any(evidence in msg for msg in caplog.records and
               [r.getMessage() for r in caplog.records]), caplog.records


@pytest.mark.parametrize('entry', ['center', 'feeds', 'tests'])
async def test_material_entry_refresh_upserts_and_get_reads_only_sqlite(
    authenticated_client, async_db_session, monkeypatch, entry,
):
    from app.routers import main_3_4_materials as routes  # noqa: PLC0415

    store = Store(id=STORE_ID, name='acme', platforms='["taobao"]')
    async_db_session.add(store)
    await async_db_session.commit()
    calls = []
    title = 'Example widget'

    async def fake_read(_store, _manager, query, data):
        calls.append((query, data))
        if entry == 'feeds':
            return {'pageIndex': '3', 'pageSize': 10, 'totalCount': 11,
                    'data': [{'itemId': ITEM_ID, 'title': title}]}
        page = {'currentPage': 2, 'pageSize': 10, 'total': 11}
        if entry == 'tests':
            return {**page, 'list': [{'itemId': ITEM_ID, 'head': {'title': title}}]}
        return {**page, 'list': [{'domainInfo': {
            'domainId': ITEM_ID, 'info': {'itemId': ITEM_ID, 'itemName': title},
        }}]}

    monkeypatch.setattr(routes, '_read', fake_read)
    route = f'{ROOT}/material-entries/{entry}'
    before = await authenticated_client.get(f'{route}?page=2&page_size=10')
    assert before.status_code == 200
    assert before.json()['fetched_at'] is None
    assert not calls

    refreshed = await authenticated_client.post(f'{route}/refresh?page=2&page_size=10')
    assert refreshed.status_code == 200, refreshed.text
    body = refreshed.json()
    assert body['fetched_at'] and body['current_page'] == 2
    assert body['page_size'] == 10 and body['total'] == 11
    assert [i['title'] for i in body['items']] == [title]
    assert calls[-1][1]['pageNo' if entry == 'feeds' else 'currentPage'] == 2
    if entry == 'tests':
        assert body['items'][0]['experiments'] == []
    reread = await authenticated_client.get(f'{route}?page=2&page_size=10')
    assert reread.json() == body
    assert len(calls) == 1

    title = 'Refreshed widget'
    rerefreshed = await authenticated_client.post(f'{route}/refresh?page=2&page_size=10')
    assert rerefreshed.status_code == 200, rerefreshed.text
    assert (await authenticated_client.get(f'{route}?page=2&page_size=10')).json() == rerefreshed.json()
    assert [i['title'] for i in rerefreshed.json()['items']] == [title]
    assert len(calls) == 2
