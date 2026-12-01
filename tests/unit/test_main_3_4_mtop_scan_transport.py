import asyncio
import json
import subprocess
from urllib.parse import parse_qs

import httpx
import pytest

from app.main_3_4.http_mtop import MtopErrorKind
from app.main_3_4.mtop_scan_transport import (
    MtopScanTransport,
    PageMtopScanTransport,
)
from app.main_3_4.scanner import PaginationInfo, ScanErrorCode

pytestmark = pytest.mark.unit

_COOKIES = {
    '_m_h5_tk': 'fixture_9999999999999',
    '_m_h5_tk_enc': 'fixture',
    'cookie2': 'fixture',
}


def _item(index):
    return {
        'itemId': 100000000000 + index,
        'title': {'value': f'Widget {index:03d}'},
        'images': {'value': [{'url': '//img.alicdn.com/acme-square.jpg'}]},
        'threeToFourImages': {
            'value': [
                {'url': ''},
                {
                    'url': '//img.alicdn.com/p.jpg_320x320q80_.webp',
                    'pix': '900x1200',
                },
            ]
        },
    }


def _envelope(result):
    return httpx.Response(
        200, json={'ret': ['SUCCESS'], 'data': {'result': result}}
    )


def _table_page(rows, total, **table_fields):
    return _envelope(
        json.dumps({
            'success': True,
            'data': {
                'table': {
                    'total': total,
                    'dataSource': rows,
                    **table_fields,
                }
            },
        })
    )


def _request_page(request, page_size):
    assert request.method == 'POST'
    assert request.url.host == 'h5api.m.taobao.com'
    assert request.url.path == '/h5/mtop.taobao.sell.pc.manage.async/1.0/'
    assert len(request.url.params['sign']) == 32
    form = parse_qs(request.content.decode())
    assert set(form) == {'data'}
    outer = json.loads(form['data'][0])
    assert outer['url'] == '/taobao/manager/table.htm'
    body = json.loads(outer['jsonBody'])
    page = body['pagination']['current']
    assert body == {
        'tab': 'all_sucai',
        'pagination': {'current': page, 'pageSize': page_size},
        'filtertab': '',
        'filter': {},
        'table': {},
    }
    return page


async def test_scans_in_order_until_server_total_and_preserves_slot_gaps():
    pages = []

    def respond(request):
        page = _request_page(request, 2)
        pages.append(page)
        indices = {1: (1, 2), 2: (3, 4), 3: (5,)}[page]
        return _table_page([_item(i) for i in indices], '5')

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond)
    ) as client:
        result = await MtopScanTransport(
            _COOKIES, client=client
        ).scan_inventory(page_size=2)

    assert result.ok
    assert pages == [1, 2, 3]
    assert result.pagination == PaginationInfo(5, 3, 2, 3, False, None)
    assert [item.item_id for item in result.items] == [
        '100000000001',
        '100000000002',
        '100000000003',
        '100000000004',
        '100000000005',
    ]
    item = result.items[0]
    assert item.title == 'Widget 001'
    assert item.status == 'missing_3_4'
    assert item.source_images == ['https://img.alicdn.com/acme-square.jpg']
    assert item.empty_slot_count == 4
    assert [slot.occupied for slot in item.slot_occupancy] == [
        False,
        True,
        False,
        False,
        False,
    ]
    assert [image.to_dict() for image in item.current_3_4_images] == [
        {
            'url': 'https://img.alicdn.com/p.jpg',
            'width': 900,
            'height': 1200,
            'slot_index': 2,
        }
    ]


async def test_single_page_uses_pagination_metadata_without_reading_other_pages():
    pages = []

    def respond(request):
        page = _request_page(request, 1)
        pages.append(page)
        return _envelope({
            'success': True,
            'data': {
                'pagination': {'current': 2, 'pageSize': 1, 'total': 3},
                'table': {'dataSource': [_item(2)]},
            },
        })

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond)
    ) as client:
        result = await MtopScanTransport(_COOKIES, client=client).scan_page(
            2, page_size=1
        )

    assert result.ok
    assert pages == [2]
    assert result.pagination == PaginationInfo(3, 2, 1, 3, True, 3)
    assert [item.item_id for item in result.items] == ['100000000002']


async def test_zero_inventory_requires_explicit_total_and_no_rows():
    def respond(request):
        assert _request_page(request, 20) == 1
        return _table_page([], 0)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond)
    ) as client:
        result = await MtopScanTransport(
            _COOKIES, client=client
        ).scan_inventory()

    assert result.ok
    assert result.items == []
    assert result.pagination == PaginationInfo(0, 1, 20, 0, False, None)


@pytest.mark.parametrize(
    ('make_response', 'code', 'kind'),
    [
        (
            lambda: httpx.Response(
                200,
                json={
                    'ret': ['FAIL_SYS_USER_VALIDATE', 'RGV587_ERROR::SM'],
                },
            ),
            ScanErrorCode.HUMAN_REQUIRED,
            MtopErrorKind.HUMAN_REQUIRED,
        ),
        (
            lambda: _envelope(
                json.dumps({
                    'success': False,
                    'msg': {'text': '需要安全验证'},
                })
            ),
            ScanErrorCode.HUMAN_REQUIRED,
            MtopErrorKind.HUMAN_REQUIRED,
        ),
        (
            lambda: httpx.Response(
                200,
                json={
                    'ret': ['FAIL_SYS_TOKEN_EXOIRED'],
                },
            ),
            ScanErrorCode.LOGIN_REQUIRED,
            MtopErrorKind.TOKEN_EXPIRED,
        ),
        (
            lambda: httpx.Response(503),
            ScanErrorCode.MTOP_ERROR,
            MtopErrorKind.NETWORK_ERROR,
        ),
    ],
)
async def test_blocked_second_page_never_retries_or_returns_partial_inventory(
    make_response, code, kind
):
    pages = []

    def respond(request):
        page = _request_page(request, 1)
        pages.append(page)
        return _table_page([_item(1)], 3) if page == 1 else make_response()

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond)
    ) as client:
        result = await MtopScanTransport(
            _COOKIES, client=client
        ).scan_inventory(page_size=1)

    assert pages == [1, 2]
    assert not result.ok
    assert result.items == []
    assert result.error.code == code
    assert result.error.kind == kind


@pytest.mark.parametrize(
    'second_page',
    [
        lambda: _table_page([_item(2)], None),
        lambda: _table_page([_item(2)], False),
        lambda: _table_page([_item(2)], 2, current=1),
        lambda: _table_page([_item(2)], 2, pageSize=20),
        lambda: _table_page([], 2),
        lambda: _table_page([_item(1)], 2),
        lambda: _table_page([_item(2)], 3),
        lambda: _table_page(
            [
                dict(
                    _item(2),
                    threeToFourImages={
                        'value': [{'pix': '900x1200'}],
                    },
                )
            ],
            2,
        ),
    ],
)
async def test_inconsistent_response_is_not_reported_as_partial_success(
    second_page,
):
    def respond(request):
        page = _request_page(request, 1)
        return _table_page([_item(1)], 2) if page == 1 else second_page()

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond)
    ) as client:
        result = await MtopScanTransport(
            _COOKIES, client=client
        ).scan_inventory(page_size=1)

    assert not result.ok
    assert result.items == []
    assert result.error.code == ScanErrorCode.PAGE_SHAPE_UNEXPECTED


async def test_missing_session_does_not_make_a_request():
    def respond(request):
        pytest.fail('MTOP must not be called without a bound session')

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond)
    ) as client:
        result = await MtopScanTransport({}, client=client).scan_page(1)

    assert not result.ok
    assert result.error.code == ScanErrorCode.LOGIN_REQUIRED
    assert result.error.kind == MtopErrorKind.MISSING_SESSION_COOKIE


async def test_known_empty_portrait_and_filled_portrait_have_distinct_statuses():
    def respond(request):
        assert _request_page(request, 20) == 1
        empty, filled = _item(1), _item(2)
        empty.update(images={'value': []}, threeToFourImages={})
        filled['threeToFourImages']['value'] = [
            {'url': f'//img.alicdn.com/acme-portrait-{slot}.jpg'}
            for slot in range(1, 6)
        ]
        return _table_page([empty, filled], 2)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond)
    ) as client:
        result = await MtopScanTransport(_COOKIES, client=client).scan_page(1)

    assert result.ok
    empty, filled = result.items
    assert empty.status == 'missing_3_4'
    assert empty.empty_slot_count == 5
    assert len(empty.slot_occupancy) == 5
    assert not any(slot.occupied for slot in empty.slot_occupancy)
    assert [a.anomaly_type for a in result.anomalies] == ['ZERO_1_1_IMAGES']
    assert filled.status == 'done'
    assert filled.empty_slot_count == 0
    assert len(filled.current_3_4_images) == 5
    assert all(image.width is None for image in filled.current_3_4_images)


async def test_page_cap_must_not_turn_truncated_inventory_into_success():
    pages = []

    def respond(request):
        pages.append(_request_page(request, 1))
        return _table_page([_item(1)], 2)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond)
    ) as client:
        result = await MtopScanTransport(
            _COOKIES, client=client
        ).scan_inventory(page_size=1, max_pages=1)

    assert pages == [1]
    assert not result.ok
    assert result.items == []
    assert result.error.code == ScanErrorCode.PAGE_SHAPE_UNEXPECTED


def _real_row_without_3_4(index: int, desc: list[dict[str, str]]) -> dict:
    return {
        'itemId': str(100000000000 + index),
        'catId': '50010850',
        'disabled': False,
        'itemDesc': {'desc': desc},
        'images': {
            'value': [{'url': '//img.alicdn.com/sq.jpg_320x320q80_.webp'}]
        },
        'operator_m': {},
    }


async def test_real_capture_row_without_three_to_four_and_item_desc_title():
    def respond(request):
        assert _request_page(request, 20) == 1
        row1 = _real_row_without_3_4(
            1, [{'text': 'Acme Wool Sweater'}, {'text': 'ID:100000000001'}]
        )
        row2 = _real_row_without_3_4(
            2, [{'text': 'ID:100000000002'}, {'text': 'Acme Denim Coat'}]
        )
        row3 = dict(
            _real_row_without_3_4(3, [{'text': 'Fallback Title'}]),
            title={'value': 'Explicit Widget Title'},
        )
        return _envelope({
            'success': True,
            'data': {
                'pagination': {'current': 1, 'pageSize': 20, 'total': 3},
                'table': {'dataSource': [row1, row2, row3]},
            },
        })

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond)
    ) as client:
        result = await MtopScanTransport(_COOKIES, client=client).scan_page(1)

    assert result.ok
    assert [item.title for item in result.items] == [
        'Acme Wool Sweater',
        'Acme Denim Coat',
        'Explicit Widget Title',
    ]
    for item in result.items:
        assert item.source_images == ['https://img.alicdn.com/sq.jpg']
        assert item.current_3_4_images == []
        assert item.empty_slot_count == 5
        assert item.status == 'missing_3_4'
        assert len(item.slot_occupancy) == 5
        assert not any(slot.occupied for slot in item.slot_occupancy)


async def test_partial_portrait_slots_keep_crop_url_and_width_height_fallback():
    def respond(request):
        assert _request_page(request, 20) == 1
        row = _real_row_without_3_4(1, [{'text': 'Acme Crop Item'}])
        row['threeToFourImages'] = {
            'value': [
                {
                    'url': '//img.alicdn.com/p1.jpg~crop,0,0,600,800',
                    'pix': '600x800',
                    'width': '600',
                    'height': '800',
                },
                {
                    'url': '//img.alicdn.com/p2.jpg_320x320q80_.webp',
                    'width': '900',
                    'height': '1200',
                },
            ]
        }
        return _table_page([row], 1)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond)
    ) as client:
        result = await MtopScanTransport(_COOKIES, client=client).scan_page(1)

    assert result.ok
    item = result.items[0]
    assert item.empty_slot_count == 3
    assert item.status == 'missing_3_4'
    assert [s.occupied for s in item.slot_occupancy] == [
        True,
        True,
        False,
        False,
        False,
    ]
    assert [img.to_dict() for img in item.current_3_4_images] == [
        {
            'url': 'https://img.alicdn.com/p1.jpg~crop,0,0,600,800',
            'width': 600,
            'height': 800,
            'slot_index': 1,
        },
        {
            'url': 'https://img.alicdn.com/p2.jpg',
            'width': 900,
            'height': 1200,
            'slot_index': 2,
        },
    ]


@pytest.mark.parametrize(
    ('tab', 'expected_shelf'),
    [('on_sale_sucai', 'on_sale'), ('in_stock_sucai', 'in_stock')],
)
async def test_tab_parameter_queries_shelf_tabs_and_tags_items(
    tab, expected_shelf
):
    seen_tabs = []

    def respond(request):
        outer = json.loads(parse_qs(request.content.decode())['data'][0])
        body = json.loads(outer['jsonBody'])
        seen_tabs.append(body['tab'])
        return _table_page([_real_row_without_3_4(1, [{'text': 'W1'}])], 1)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond)
    ) as client:
        result = await MtopScanTransport(_COOKIES, client=client).scan_page(
            1, tab=tab
        )

    assert seen_tabs == [tab]
    assert result.ok
    assert result.items[0].shelf_status == expected_shelf


_NODE_MTOP_HARNESS = r"""
const vm = require('node:vm');
const fs = require('node:fs');
const {script, env} = JSON.parse(fs.readFileSync(0, 'utf8'));
(async () => {
  let fetchCalls = [];
  const doc = {
    body: { innerText: env.bodyText || '' },
    querySelector: sel => env.loginBox && sel.includes('#login') ? {} : null,
    querySelectorAll: sel => (
      env.challenge && sel.includes('baxia')
        ? [{ getClientRects: () => [{}] }]
        : []
    ),
  };
  Object.defineProperty(doc, 'cookie', {
    get() { throw new Error('FORBIDDEN: cookie access'); },
  });
  const win = { location: new URL(env.href) };
  if (env.hasSdk) {
    win.lib = {
      mtop(opts) {
        const req = {
          params: { data: opts.data },
          options: {},
          async __getTokenFromCookie() { return 'signed-in-page'; },
          __processRequestUrl(cb) {
            this.options.path = `//h5api.m.taobao.com/h5/${opts.api}/${opts.v}/`;
            this.options.querystring = { sign: 'deadbeef', t: '1700000000000' };
            this.options.postdata = { data: opts.data };
            cb();
          },
        };
        return req;
      },
    };
  }
  const context = {
    URL,
    URLSearchParams,
    AbortSignal: { timeout: () => undefined },
    window: win,
    location: win.location,
    document: doc,
    fetch: async (url, init) => {
      const bodyStr = init.body.toString();
      fetchCalls.push({ url: url.toString(), body: bodyStr });
      const data = JSON.parse(new URLSearchParams(bodyStr).get('data'));
      const jb = JSON.parse(data.jsonBody);
      const reply = env.replies[jb.pagination.current];
      return {
        status: reply.status ?? 200,
        type: reply.type || 'basic',
        text: async () => JSON.stringify(reply.body),
      };
    },
  };
  context.window.lib = win.lib;
  const out = await vm.runInNewContext(script, context);
  console.log(JSON.stringify({ out, fetchCalls }));
})();
"""


async def test_page_mtop_script_uses_lib_mtop_in_node_without_reading_cookies():
    replies = {
        1: {
            'body': {
                'ret': ['SUCCESS::调用成功'],
                'data': {
                    'result': json.dumps({
                        'success': True,
                        'data': {
                            'pagination': {
                                'current': 1,
                                'pageSize': 1,
                                'total': 2,
                            },
                            'table': {
                                'dataSource': [
                                    _real_row_without_3_4(
                                        1, [{'text': 'Page1 Widget'}]
                                    )
                                ]
                            },
                        },
                    })
                },
            }
        },
        2: {
            'body': {
                'ret': ['SUCCESS::调用成功'],
                'data': {
                    'result': json.dumps({
                        'success': True,
                        'data': {
                            'pagination': {
                                'current': 2,
                                'pageSize': 1,
                                'total': 2,
                            },
                            'table': {
                                'dataSource': [
                                    _real_row_without_3_4(
                                        2, [{'text': 'Page2 Widget'}]
                                    )
                                ]
                            },
                        },
                    })
                },
            }
        },
    }

    class _VmPage:
        def __init__(self, *, has_sdk=True, challenge=False):
            self.opened = 0
            self.fetches = []
            self.has_sdk = has_sdk
            self.challenge = challenge

        def open_page(self, _url):
            self.opened += 1

        async def evaluate(self, script: str):
            env = {
                'href': 'https://myseller.taobao.com/home.htm/SellManage/all_sucai',
                'hasSdk': self.has_sdk,
                'challenge': self.challenge,
                'replies': replies,
            }
            proc = await asyncio.to_thread(
                subprocess.run,
                ['node', '-e', _NODE_MTOP_HARNESS],
                input=json.dumps({'script': script, 'env': env}),
                capture_output=True,
                encoding='utf-8',
                check=True,
            )
            parsed = json.loads(proc.stdout)
            self.fetches.extend(parsed['fetchCalls'])
            return parsed['out']

    page = _VmPage()
    seen_pages = []
    prog = await PageMtopScanTransport(page).scan_inventory_pages(
        page_size=1, on_page=lambda res: seen_pages.append(len(res.items))
    )
    assert prog.ok
    assert page.opened == 0
    assert len(page.fetches) == 2
    assert 'sign=deadbeef' in page.fetches[0]['url']
    assert seen_pages == [1, 1]
    assert [item.item_id for item in prog.items] == [
        '100000000001',
        '100000000002',
    ]

    no_sdk = await PageMtopScanTransport(_VmPage(has_sdk=False)).scan_page(1)
    assert not no_sdk.ok
    assert no_sdk.error.code == ScanErrorCode.SDK_UNAVAILABLE

    punish = await PageMtopScanTransport(_VmPage(challenge=True)).scan_page(1)
    assert not punish.ok
    assert punish.error.code == ScanErrorCode.HUMAN_REQUIRED


async def test_scan_inventory_pages_calls_on_page_until_mid_scan_block():
    persisted = []

    def respond(request):
        page = _request_page(request, 1)
        if page <= 2:
            return _table_page(
                [_real_row_without_3_4(page, [{'text': f'W{page}'}])], 3
            )
        return httpx.Response(
            200, json={'ret': ['FAIL_SYS_USER_VALIDATE', 'RGV587_ERROR::SM']}
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond)
    ) as client:
        prog = await MtopScanTransport(
            _COOKIES, client=client
        ).scan_inventory_pages(
            page_size=1,
            on_page=lambda res: persisted.append(res.items[0].item_id),
        )

    assert not prog.ok
    assert persisted == ['100000000001', '100000000002']
    assert prog.last_completed_page == 2
    assert prog.next_page == 3
    assert prog.total_items == 3
    assert prog.complete_from_page_one is False
    assert prog.error.code == ScanErrorCode.HUMAN_REQUIRED


async def test_scan_prunes_broken_404_missing_dim_3_4_slots_and_marks_missing_3_4(
    monkeypatch,
):
    from app.main_3_4 import broken_slot_probe  # noqa: PLC0415

    async def _fake_validate(url: str, **_kw):
        return url

    monkeypatch.setattr(
        broken_slot_probe, 'validate_source_image_url', _fake_validate
    )

    def respond(request):
        if request.method == 'HEAD':
            if 'dead-' in str(request.url):
                return httpx.Response(404)
            if 'spacer-' in str(request.url):
                return httpx.Response(
                    200,
                    headers={
                        'content-type': 'image/gif',
                        'content-length': '49',
                    },
                )
            return httpx.Response(
                200,
                headers={
                    'content-type': 'image/jpeg',
                    'content-length': '54321',
                },
            )
        row = _real_row_without_3_4(1, [{'text': 'Acme Partial Broken'}])
        row['threeToFourImages'] = {
            'value': [
                {
                    'url': '//img.alicdn.com/ok-1.jpg',
                    'pix': '750x1000',
                    'width': '750',
                    'height': '1000',
                },
                {'url': '//img.alicdn.com/dead-2.jpg'},
                {'url': '//img.alicdn.com/spacer-3.gif'},
                {'url': '//img.alicdn.com/live-nodim-4.jpg'},
                {
                    'url': '//img.alicdn.com/ok-5.jpg',
                    'pix': '750x1000',
                    'width': '750',
                    'height': '1000',
                },
            ]
        }
        return _table_page([row], 1)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond)
    ) as client:
        prog = await MtopScanTransport(
            _COOKIES, client=client, probe_missing_dim_urls=True
        ).scan_inventory_pages(page_size=20)

    assert prog.ok
    assert len(prog.items) == 1
    item = prog.items[0]
    assert item.status == 'missing_3_4'
    assert item.empty_slot_count == 2
    assert [img.slot_index for img in item.current_3_4_images] == [1, 4, 5]
    assert [s.occupied for s in item.slot_occupancy] == [
        True,
        False,
        False,
        True,
        True,
    ]
