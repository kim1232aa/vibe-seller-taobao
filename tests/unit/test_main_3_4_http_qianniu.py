"""Offline fixtures reproduce the captured wire shapes with fictional data."""

import json
from urllib.parse import parse_qs

import httpx
import pytest

from app.main_3_4 import http_qianniu as qn, writeback as wb
from app.main_3_4.state import (
    HumanDecision,
    ItemStateSnapshot,
    WorkbenchItemStatus,
)

pytestmark = pytest.mark.unit
ITEM = '100000000001'
COOKIES = {
    '_m_h5_tk': 'demo_9999999999999',
    '_m_h5_tk_enc': 'fixture',
    'cookie2': 'fixture',
}
SQUARE = [
    {
        'url': f'//img.alicdn.com/imgextra/square{i}.jpg',
        'pix': '1000x1000',
        'width': '1000',
        'height': '1000',
    }
    for i in range(5)
]
PORTRAIT = {
    'url': 'https://img.alicdn.com/imgextra/portrait.jpg',
    'pix': '1440x1920',
    'name': 'cover.jpg',
}
UPLOAD = {
    'object': {
        'fileId': '100000000002',
        'folderId': '0',
        'url': PORTRAIT['url'],
        'fileName': 'cover.jpg',
        'size': '393809',
        'pix': '1440x1920',
        'quality': '90',
    },
    'total': 0,
    'hasNext': True,
    'success': True,
    'status': 0,
    'message': '',
}


def envelope(result):
    return httpx.Response(
        200,
        json={
            'api': 'mtop.taobao.sell.pc.manage.async',
            'v': '1.0',
            'ret': ['SUCCESS::调用成功'],
            'data': {'result': json.dumps(result)},
        },
    )


def test_upload_response_json_and_jsonp():
    raw = json.dumps(UPLOAD)
    for wire in (raw, f'callback_1({raw});'):
        result = qn.parse_upload_response(wire)
        assert (result.url, result.pix, result.width, result.height) == (
            PORTRAIT['url'],
            '1440x1920',
            1440,
            1920,
        )
        assert (result.file_name, result.size, result.file_id) == (
            'cover.jpg',
            393809,
            '100000000002',
        )


@pytest.mark.parametrize('count', [2, 5])
async def test_publish_form_matches_capture_and_preserves_actual_square_count(
    count,
):
    def respond(request):
        assert request.method == 'POST'
        assert request.url.path == '/h5/mtop.taobao.sell.pc.manage.async/1.0/'
        form = parse_qs(request.content.decode())
        assert list(form) == ['data']
        outer = json.loads(form['data'][0])
        assert set(outer) == {'url', 'jsonBody'}
        assert (
            outer['url']
            == '/taobao/manager/fastEdit.htm?optType=sucaiEditItem&action=submit'
        )
        assert json.loads(outer['jsonBody']) == {
            'itemId': ITEM,
            'columnsData': [
                {
                    'itemId': ITEM,
                    'images': {'value': SQUARE[:count]},
                    'threeToFourImages': {
                        'value': [PORTRAIT, *({'url': ''} for _ in range(4))],
                        'isAsyncCrop': False,
                    },
                }
            ],
        }
        return envelope({
            'success': True,
            'msg': {'text': '商品主图修改成功！'},
        })

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond)
    ) as client:
        result = await qn.publish_main_images(
            ITEM, SQUARE[:count], [PORTRAIT], COOKIES, client=client
        )
    assert result.ok


@pytest.mark.parametrize('square', [None, [], [SQUARE[0], {'url': ''}]])
async def test_rejects_missing_or_incomplete_square_evidence_without_publishing(
    square,
):
    def respond(request):
        pytest.fail('Publish attempted without complete 1:1 evidence')

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond)
    ) as client:
        result = await qn.publish_main_images(
            ITEM, square, [PORTRAIT], COOKIES, client=client
        )
    assert not result.ok
    assert result.error_code == 'MISSING_1X1_IMAGES'


@pytest.mark.parametrize(
    ('fault', 'status'),
    [
        (None, WorkbenchItemStatus.DONE),
        ('pix', WorkbenchItemStatus.READBACK_FAILED),
        ('missing_pix', WorkbenchItemStatus.READBACK_FAILED),
        ('square', WorkbenchItemStatus.READBACK_FAILED),
        ('security', WorkbenchItemStatus.PENDING_WRITEBACK),
    ],
)
async def test_opt_in_writeback_uses_http_once_and_verifies_result(
    tmp_path, fault, status
):
    path = tmp_path / 'cover.jpg'
    path.write_bytes(b'fixture image bytes')
    calls = []
    published = False

    def respond(request):
        nonlocal published
        if request.url.host == 'stream-upload.taobao.com':
            calls.append('upload')
            assert dict(request.url.params) == {
                '_input_charset': 'utf-8',
                'appkey': 'tu',
                'folderId': '0',
                'picCompress': 'false',
                'watermark': 'false',
            }
            assert b'name="file"; filename="cover.jpg"' in request.content
            return httpx.Response(200, json=UPLOAD)
        outer = json.loads(parse_qs(request.content.decode())['data'][0])
        if 'action=submit' in outer['url']:
            calls.append('publish')
            published = True
            return envelope({'success': True})
        calls.append('table')
        assert json.loads(outer['jsonBody'])['filter'] == {'queryItemId': ITEM}
        if fault == 'security':
            return httpx.Response(
                200,
                json={'ret': ['FAIL_SYS_USER_VALIDATE', 'RGV587_ERROR::SM']},
            )
        entry = {
            'url': PORTRAIT['url'].removeprefix('https:'),
            'pix': '1440x1920',
        }
        if fault == 'pix':
            entry['pix'] = '1080x1440'
        if fault == 'missing_pix':
            del entry['pix']
        return envelope({
            'success': True,
            'data': {
                'table': {
                    'dataSource': [
                        {
                            'itemId': ITEM,
                            'images': {
                                'value': SQUARE[1:]
                                if published and fault == 'square'
                                else SQUARE
                            },
                            'threeToFourImages': {'value': [entry]}
                            if published
                            else None,
                        }
                    ]
                }
            },
        })

    async def cookies():
        return COOKIES

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond)
    ) as client:
        request = wb.WritebackRequest(
            'store-1',
            'acme',
            ITEM,
            'candidate-1',
            str(path),
            ItemStateSnapshot(
                status=WorkbenchItemStatus.PENDING_WRITEBACK,
                human_decision=HumanDecision.APPROVE,
            ),
        )
        transport = qn.HttpQianniuWritebackTransport(cookies, client=client)
        contract = wb.WritebackContract(http_transport=transport)
        default = await wb.execute_writeback(request, contract)
        assert default.item_status is WorkbenchItemStatus.PENDING_WRITEBACK
        assert calls == []
        outcome = await wb.execute_writeback(
            request,
            wb.WritebackContract(http_transport=transport, channel='http'),
        )
    assert outcome.item_status is status
    if fault == 'security':
        assert calls == ['table']
        assert outcome.gate.code is wb.WritebackGateCode.SECURITY_CHECK_REQUIRED
    else:
        assert calls == ['table', 'upload', 'table', 'publish', 'table']
        assert not outcome.auto_reupload_allowed
        if fault:
            assert (
                outcome.gate.code
                is wb.WritebackGateCode.READBACK_MISMATCH_LOCKED
            )


async def test_http_configuration_selects_transport_without_opening_cdp(
    async_db_session, monkeypatch
):
    from fastapi import Request  # noqa: PLC0415

    from app.main_3_4 import wiring  # noqa: PLC0415
    from app.models.store import Store  # noqa: PLC0415

    store = Store(name='acme', platforms='["taobao"]', browser_backend='chrome')
    async_db_session.add(store)
    await async_db_session.flush()
    monkeypatch.setenv('VIBE_MAIN_3_4_WRITEBACK_CHANNEL', 'http')
    request = Request({
        'type': 'http',
        'path': '/items/example/writeback',
        'headers': [],
    })
    contract = await wiring.get_writeback_contract(
        store.id,
        request=request,
        db=async_db_session,
        manager=object(),
        connector=lambda _: pytest.fail('CDP must not connect'),
    )
    assert contract.channel == 'http'
    assert isinstance(contract.http_transport, qn.HttpQianniuWritebackTransport)
    assert contract.transport is None


async def test_workbench_http_persists_batch_lock_after_slot_pix_mismatch(
    authenticated_client, async_db_session, tmp_path, monkeypatch
):
    from app.main import app  # noqa: PLC0415
    from app.main_3_4 import repository, wiring  # noqa: PLC0415
    from app.models.main_3_4 import Main34Candidate, Main34Item  # noqa: PLC0415
    from app.models.store import Store  # noqa: PLC0415

    store = Store(name='acme', platforms='["taobao"]', browser_backend='chrome')
    async_db_session.add(store)
    await async_db_session.flush()
    item = Main34Item(
        store_id=store.id,
        item_id=ITEM,
        title='Sample',
        status='pending_writeback',
    )
    async_db_session.add(item)
    await async_db_session.flush()
    candidates = []
    monkeypatch.setattr(repository, 'VIBE_SELLER_DIR', tmp_path)
    (tmp_path / 'main_3_4').mkdir()
    for index in (1, 2):
        path = tmp_path / 'main_3_4' / f'1_{ITEM}_{index}.jpg'
        path.write_bytes(b'fixture image bytes')
        candidate = Main34Candidate(
            store_id=store.id,
            item_id=ITEM,
            workbench_item_id=item.id,
            image_path=path.name,
            slot_index=index,
            human_review='{"decision":"approve"}',
            ai_review='{"verdict":"pass"}',
        )
        async_db_session.add(candidate)
        candidates.append(candidate)
    await async_db_session.commit()
    path = f'/api/stores/{store.id}/main-3-4/items/{ITEM}'
    selection = {
        'candidate_ids': [candidate.candidate_id for candidate in candidates]
    }
    published = False
    writes = []
    images = [
        dict(PORTRAIT, url=f'https://img.alicdn.com/imgextra/result{index}.jpg')
        for index in (1, 2)
    ]

    def respond(request):
        nonlocal published
        if request.url.host == 'stream-upload.taobao.com':
            image = images[len(writes)]
            writes.append('upload')
            return httpx.Response(
                200,
                json=dict(
                    UPLOAD, object=dict(UPLOAD['object'], url=image['url'])
                ),
            )
        outer = json.loads(parse_qs(request.content.decode())['data'][0])
        if 'action=submit' in outer['url']:
            writes.append('publish')
            column = json.loads(outer['jsonBody'])['columnsData'][0]
            assert column['threeToFourImages']['value'][:2] == images
            published = True
            return envelope({'success': True})
        return envelope({
            'success': True,
            'data': {
                'table': {
                    'dataSource': [
                        {
                            'itemId': ITEM,
                            'images': {'value': SQUARE},
                            'threeToFourImages': {
                                'value': [
                                    images[0],
                                    dict(images[1], pix='1080x1440'),
                                ]
                            }
                            if published
                            else None,
                        }
                    ]
                }
            },
        })

    async def cookies():
        return COOKIES

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond)
    ) as client:
        monkeypatch.setitem(
            app.dependency_overrides,
            wiring.get_writeback_contract,
            lambda: wb.WritebackContract(
                channel='http',
                http_transport=qn.HttpQianniuWritebackTransport(
                    cookies, client=client
                ),
            ),
        )
        response = await authenticated_client.post(
            f'{path}/writeback', json=selection
        )
        assert response.status_code == 200, response.text
        result = response.json()
        assert result['item']['status'] == 'readback_failed'
        assert result['writeback']['gate_code'] == 'readback_mismatch_locked'
        assert len(result['writeback']['after_snapshot']['expected_slots']) == 2
        assert len(result['writeback']['per_slot']) == 2
        assert not result['writeback']['per_slot'][1]['matched']
        retry = await authenticated_client.post(
            f'{path}/writeback', json={**selection, 'automatic': True}
        )
        assert retry.status_code == 409
        check = await authenticated_client.post(
            f'{path}/readback', json=selection
        )
        assert check.status_code == 409
    assert writes == ['upload', 'upload', 'publish']
