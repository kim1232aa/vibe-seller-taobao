"""Offline fixtures reproduce the captured wire shapes with fictional data."""

import base64
from dataclasses import replace
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import parse_qs

import httpx
import pytest

from app.main_3_4 import (
    http_qianniu as qn,
    http_qianniu_transport as qnt,
    writeback as wb,
)
from app.main_3_4.state import (
    ALLOWED_TRANSITIONS,
    HumanDecision,
    ItemStateSnapshot,
    ReadbackOutcome,
    WorkbenchItemStatus,
)
from app.main_3_4.sucai_readback import (
    ReadbackMismatchReason,
    verify_sucai_readback,
)
from app.main_3_4.writeback_slots import SlotOccupancyEntry
from app.taobao_publish.upload_gate import UploadGate

pytestmark = pytest.mark.unit


async def _no_sleep(_seconds: float) -> None:
    return None


@pytest.fixture(autouse=True)
def _unpaced_upload_gate(monkeypatch):
    """Keep upload tests off the shared singleton's pacing and cooldown."""
    monkeypatch.setattr(
        qn,
        'upload_gate',
        UploadGate(
            min_interval_s=0,
            challenge_cooldown_s=0,
            failure_cooldown_s=0,
            sleep=_no_sleep,
        ),
    )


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


@pytest.mark.parametrize('existing_count', [0, 4])
async def test_write_only_fifth_portrait_preserves_four_original_squares(tmp_path, existing_count):
    path = tmp_path / 'portrait.jpg'
    path.write_bytes(b'fixture')
    originals = SQUARE[:4]
    existing = [{**PORTRAIT, 'url': f'//img.alicdn.com/imgextra/p{i}.jpg'} if i < existing_count else {'url': ''} for i in range(4)]
    portraits = [*existing, {'url': ''}]
    submissions = []

    def respond(request):
        if request.url.host == 'stream-upload.taobao.com':
            return httpx.Response(200, json=UPLOAD)
        outer = json.loads(parse_qs(request.content.decode())['data'][0])
        if 'action=submit' in outer['url']:
            columns = json.loads(outer['jsonBody'])['columnsData'][0]
            submissions.append(columns)
            portraits[:] = columns['threeToFourImages']['value']
            return envelope({'success': True})
        return envelope({'success': True, 'data': {'table': {'dataSource': [
            {'itemId': ITEM, 'images': {'value': originals}, 'threeToFourImages': {'value': portraits}}
        ]}}})

    async def cookies():
        return COOKIES
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        req = wb.WritebackRequest('store-1', 'acme', ITEM, 'portrait5', str(path),
            ItemStateSnapshot(status=WorkbenchItemStatus.PENDING_WRITEBACK, human_decision=HumanDecision.APPROVE),
            slot_targets=(wb.WritebackSlotTarget(5, 'portrait5', str(path)),))
        contract = wb.WritebackContract(http_transport=qn.HttpQianniuWritebackTransport(cookies, client=client))
        outcome = await wb.execute_writeback(req, contract)
    assert outcome.readback_status is wb.ReadbackStatus.MATCHED, outcome.gate
    assert len(submissions) == 1
    assert submissions[0]['images']['value'] == originals
    assert portraits[:4] == existing
    assert portraits[4]['url'].removeprefix('https:') == PORTRAIT['url'].removeprefix('https:')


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
    ('fault', 'status', 'gate_code'),
    [
        (None, WorkbenchItemStatus.DONE, None),
        ('pix', WorkbenchItemStatus.READBACK_FAILED, 'locked'),
        # A malformed readback response after a successful publish means
        # "could not look", not "content differs": no lock, re-read later.
        # The item parks in readback_checking: published, not re-writable.
        (
            'missing_pix',
            WorkbenchItemStatus.READBACK_CHECKING,
            'unavailable',
        ),
        ('square', WorkbenchItemStatus.READBACK_FAILED, 'locked'),
        ('security', WorkbenchItemStatus.PENDING_WRITEBACK, 'security'),
    ],
)
async def test_opt_in_writeback_uses_http_once_and_verifies_result(
    tmp_path, fault, status, gate_code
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
        outcome = await wb.execute_writeback(request, contract)
    assert outcome.item_status is status
    if gate_code == 'security':
        # Blocked on the very first read, before anything was uploaded.
        assert calls == ['table']
        assert outcome.gate.code is wb.WritebackGateCode.SECURITY_CHECK_REQUIRED
        assert outcome.writeback_status is wb.WritebackStatus.PENDING_WRITEBACK
        return
    assert calls == ['table', 'upload', 'table', 'publish', 'table']
    assert outcome.writeback_status is (
        wb.WritebackStatus.READBACK_FAILED
        if gate_code == 'locked'
        else wb.WritebackStatus.DONE
        if gate_code in (None, 'unavailable')
        else wb.WritebackStatus.PENDING_WRITEBACK
    )
    if gate_code == 'unavailable':
        # Publish went through; only the look-back failed. Nothing is locked,
        # so the item stays re-readable and no auto re-upload is forced.
        assert outcome.gate.code is wb.WritebackGateCode.READBACK_UNAVAILABLE
        assert outcome.auto_reupload_allowed is True
        assert '发布已提交成功' in outcome.gate.detail
        assert (request.store_id, ITEM) not in contract._readback_locked_items
        assert len(outcome.expected_slots) == 1
        # Parked in readback_checking: a second writeback is refused by the
        # state machine, so the published item can never be published twice.
        parked = wb.WritebackRequest(**{
            **request.__dict__,
            'state': outcome.state,
        })
        with pytest.raises(wb.StateTransitionError):
            await wb.execute_writeback(parked, contract)
    else:
        assert not outcome.auto_reupload_allowed
        if gate_code == 'locked':
            assert (
                outcome.gate.code
                is wb.WritebackGateCode.READBACK_MISMATCH_LOCKED
            )


@pytest.mark.parametrize('observed_count', [4, 5])
async def test_square_append_readback_keeps_evidence(tmp_path, observed_count):
    path = tmp_path / 'square.jpg'
    path.write_bytes(b'fixture image bytes')
    uploaded = SQUARE[4]
    published = False

    def respond(request):
        nonlocal published
        if request.url.host == 'stream-upload.taobao.com':
            return httpx.Response(
                200,
                json={
                    **UPLOAD,
                    'object': {
                        **UPLOAD['object'],
                        'url': 'https:' + uploaded['url'],
                        'pix': uploaded['pix'],
                    },
                },
            )
        outer = json.loads(parse_qs(request.content.decode())['data'][0])
        if 'action=submit' in outer['url']:
            published = True
            return envelope({'success': True})
        return envelope({
            'success': True,
            'data': {
                'table': {
                    'dataSource': [
                        {
                            'itemId': ITEM,
                            'images': {
                                'value': SQUARE[
                                    : observed_count if published else 4
                                ]
                            },
                            'threeToFourImages': {'value': []},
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
        contract = wb.WritebackContract(
            http_transport=qn.HttpQianniuWritebackTransport(
                cookies, client=client
            ),
        )
        request = wb.WritebackRequest(
            'store-1',
            'acme',
            ITEM,
            'square',
            str(path),
            ItemStateSnapshot(
                status=WorkbenchItemStatus.PENDING_WRITEBACK,
                human_decision=HumanDecision.APPROVE,
            ),
            slot_targets=(
                wb.WritebackSlotTarget(
                    5, 'square', str(path), target_aspect='1:1'
                ),
            ),
        )
        outcome = await wb.execute_writeback(request, contract)
        assert published
        if observed_count == 4:
            assert outcome.readback_status is wb.ReadbackStatus.MISMATCH
            assert (
                outcome.gate.code
                is wb.WritebackGateCode.READBACK_MISMATCH_LOCKED
            )
            assert not outcome.auto_reupload_allowed
        else:
            assert outcome.readback_status is wb.ReadbackStatus.MATCHED
            request = replace(request, state=outcome.state)
            repeated = await wb.execute_readback(
                request,
                contract,
                before_snapshot=outcome.before_snapshot,
                expected_slots=outcome.expected_slots,
            )
            assert repeated.readback_status is wb.ReadbackStatus.MATCHED
            observed_count = 4
            missing = await wb.execute_readback(
                request,
                contract,
                before_snapshot=outcome.before_snapshot,
                expected_slots=outcome.expected_slots,
            )
            assert missing.readback_status is wb.ReadbackStatus.MISMATCH
            assert (
                missing.gate.code
                is wb.WritebackGateCode.READBACK_MISMATCH_LOCKED
            )
            assert missing.per_slot[0].reason == 'missing_slot'
            assert '1:1 slot 5' in missing.error


@pytest.mark.parametrize('channel', [None, 'http', 'invalid'])
async def test_http_configuration_selects_transport_without_opening_cdp(
    async_db_session, monkeypatch, channel
):
    from fastapi import Request  # noqa: PLC0415

    from app.main_3_4 import wiring  # noqa: PLC0415
    from app.models.store import Store  # noqa: PLC0415

    store = Store(name='acme', platforms='["taobao"]', browser_backend='chrome')
    async_db_session.add(store)
    await async_db_session.flush()
    if channel is None:
        monkeypatch.delenv('VIBE_MAIN_3_4_WRITEBACK_CHANNEL', raising=False)
    else:
        monkeypatch.setenv('VIBE_MAIN_3_4_WRITEBACK_CHANNEL', channel)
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


async def test_upload_image_sends_full_cookies_and_browser_headers(tmp_path):
    path = tmp_path / 'cover.jpg'
    path.write_bytes(b'fixture image bytes')
    seen_headers = {}
    seen_body = b''

    def respond(request):
        nonlocal seen_body
        seen_headers.update(dict(request.headers))
        seen_body = request.content
        return httpx.Response(200, json=UPLOAD)

    full_cookies = {
        **COOKIES,
        'sgcookie': 'sg-demo',
        'unb': '10001',
        '_tb_token_': 'tb-demo',
    }
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond)
    ) as client:
        uploaded = await qn.upload_image(path, full_cookies, client=client)

    assert uploaded.url == PORTRAIT['url']
    assert seen_headers['origin'] == 'https://market.m.taobao.com'
    assert seen_headers['referer'] == 'https://market.m.taobao.com/'
    assert seen_headers['accept-language']
    assert 'Chrome/' in seen_headers['user-agent']
    assert 'Chromium' in seen_headers['sec-ch-ua']
    assert seen_headers['sec-fetch-mode'] == 'cors'
    assert seen_headers['sec-fetch-site'] == 'same-site'
    cookie_hdr = seen_headers['cookie']
    for key, val in full_cookies.items():
        assert f'{key}={val}' in cookie_hdr
    assert b'name="name"' in seen_body
    assert b'name="file"; filename="cover.jpg"' in seen_body


async def test_http_contract_loads_full_taobao_cookies_and_blocks_external(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace  # noqa: PLC0415

    from app.browser import chrome, cookie_vault, taobao_auth  # noqa: PLC0415
    from app.browser.wrapper import store_slug  # noqa: PLC0415

    monkeypatch.setenv('VIBE_COOKIE_VAULT_KEY', '00' * 32)
    monkeypatch.setattr(chrome, 'PROFILES_DIR', tmp_path)
    store = SimpleNamespace(
        id='store-http-1',
        name='demo-tb',
        external_cdp_port=None,
    )
    profile_dir = tmp_path / store_slug(store.name, store.id)
    spec = taobao_auth.platform_of('taobao', 'seller')
    real_vault_cls = cookie_vault.CookieVault
    vault = real_vault_cls(tmp_path, platform='linux')
    monkeypatch.setattr(
        cookie_vault,
        'CookieVault',
        lambda root: real_vault_cls(root, platform='linux'),
    )
    await vault.save(
        profile_dir,
        spec,
        [
            {
                'name': '_m_h5_tk',
                'value': 'tok_9999999999999',
                'domain': '.taobao.com',
                'path': '/',
                'expires': -1,
            },
            {
                'name': '_m_h5_tk_enc',
                'value': 'enc-val',
                'domain': '.taobao.com',
                'path': '/',
                'expires': -1,
            },
            {
                'name': 'cookie2',
                'value': 'c2-val',
                'domain': '.taobao.com',
                'path': '/',
                'expires': -1,
            },
            {
                'name': 'sgcookie',
                'value': 'sg-val',
                'domain': '.taobao.com',
                'path': '/',
                'expires': -1,
            },
            {
                'name': 'unb',
                'value': '10001',
                'domain': '.taobao.com',
                'path': '/',
                'expires': -1,
            },
            {
                'name': '_tb_token_',
                'value': 'csrf-val',
                'domain': '.taobao.com',
                'path': '/',
                'expires': -1,
            },
            {
                'name': 'expired_ck',
                'value': 'old',
                'domain': '.taobao.com',
                'path': '/',
                'expires': 100.0,
            },
            {
                'name': 'tmall_only',
                'value': 'skip',
                'domain': '.tmall.com',
                'path': '/',
                'expires': -1,
            },
            {
                'name': 'part_ck',
                'value': 'part-val',
                'domain': '.taobao.com',
                'path': '/',
                'expires': -1,
                'partitionKey': {
                    'topLevelSite': 'https://taobao.com',
                    'hasCrossSiteAncestor': False,
                },
            },
            {
                'name': 'part_opaque',
                'value': 'skip',
                'domain': '.taobao.com',
                'path': '/',
                'expires': -1,
                'partitionKey': {
                    'topLevelSite': 'https://example.com',
                    'hasCrossSiteAncestor': True,
                },
                'partitionKeyOpaque': True,
            },
        ],
    )
    contract = qn.http_contract(store, 'taobao', object())
    jar = await contract.http_transport.cookies_provider()
    assert jar == {
        '_m_h5_tk': 'tok_9999999999999',
        '_m_h5_tk_enc': 'enc-val',
        'cookie2': 'c2-val',
        'sgcookie': 'sg-val',
        'unb': '10001',
        '_tb_token_': 'csrf-val',
        # A partitioned cookie still authenticates its own request — the
        # ``_m_h5_tk`` mtop token itself ships partitioned, so only an
        # opaque partition is unusable here.
        'part_ck': 'part-val',
    }
    ext_store = SimpleNamespace(
        id='store-http-1',
        name='demo-tb',
        external_cdp_port=9222,
    )
    ext_contract = qn.http_contract(ext_store, 'taobao', object())
    assert await ext_contract.http_transport.cookies_provider() == {}


async def test_read_item_images_handles_empty_three_to_four_dict():
    def respond(request):
        return envelope({
            'success': True,
            'data': {
                'table': {
                    'dataSource': [
                        {
                            'itemId': ITEM,
                            'images': {'value': SQUARE},
                            'threeToFourImages': {},
                        }
                    ]
                }
            },
        })

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond)
    ) as client:
        snap = await qn.read_item_images(ITEM, COOKIES, client=client)
    assert len(snap.square) == 5
    assert snap.portrait == [{'url': ''} for _ in range(5)]


def _atob(chunk):
    """Stand-in for the page's ``atob``: decode one base64 chunk to bytes."""
    return base64.b64decode(chunk, validate=True)


@pytest.mark.parametrize(
    'size', [0, 1, 2, 3, 4, 5, 44999, 45000, 45001, 90001, 120000]
)
def test_page_upload_chunks_reassemble_byte_exact(size):
    payload = bytes((i * 7 + 3) % 256 for i in range(size))
    chunks = qn.page_upload_chunks(payload)
    assert ''.join(chunks) == base64.b64encode(payload).decode('ascii')
    assert all(len(c) % 4 == 0 for c in chunks), 'chunk must decode alone'
    assert all(len(c) <= qn.PAGE_UPLOAD_CHUNK_CHARS for c in chunks)
    # Each part is sized from its own decode, never from the base64 length:
    # the old pre-sized buffer left ~25% zero bytes at the tail.
    parts = [_atob(c) for c in chunks]
    assert b''.join(parts) == payload
    assert sum(len(p) for p in parts) == size
    assert sum(len(c) for c in chunks) >= size
    if size == 0:
        assert chunks == []
    elif size > qn.PAGE_UPLOAD_CHUNK_CHARS // 4 * 3:
        assert len(chunks) > 1
    else:
        assert len(chunks) == 1
    assert 'new Blob(parts' in qn._PAGE_UPLOAD_CHUNKED_JS
    assert 'new Uint8Array(total)' not in qn._PAGE_UPLOAD_CHUNKED_JS


class _FakePage:
    def __init__(self, result, url='https://myseller.taobao.com/home.htm'):
        self.result = result
        self.url = url
        self.evaluated = None
        self.goto_calls = []

    async def evaluate(self, script, params):
        self.evaluated = (script, params)
        return self.result

    async def goto(self, url, **kwargs):
        self.goto_calls.append(url)


async def test_upload_in_page_passes_chunk_list_and_sends_exact_bytes(
    tmp_path,
):
    path = tmp_path / 'cover.jpg'
    payload = bytes((i * 13 + 1) % 256 for i in range(100_000))
    path.write_bytes(payload)
    page = _FakePage({'status': 200, 'body': json.dumps(UPLOAD)})
    uploaded = await qn.upload_image_in_page(path, page)
    assert uploaded.url == PORTRAIT['url']
    script, params = page.evaluated
    assert script is qn._PAGE_UPLOAD_CHUNKED_JS
    chunks = params['chunks']
    assert b''.join(_atob(c) for c in chunks) == payload
    assert all(len(c) % 4 == 0 for c in chunks)
    assert (params['name'], params['mime']) == ('cover.jpg', 'image/jpeg')
    assert params['url'].startswith(qn.UPLOAD_URL)


@pytest.mark.parametrize(
    'raw',
    [
        {'status': 0, 'body': '', 'error': 'TypeError: Failed to fetch'},
        {'status': 0, 'body': ''},
        {'status': 200, 'body': '{}', 'error': 'NetworkError'},
    ],
)
async def test_upload_in_page_fetch_failure_is_network_error(tmp_path, raw):
    path = tmp_path / 'cover.jpg'
    path.write_bytes(b'fixture image bytes')
    with pytest.raises(qn.QianniuHttpError) as caught:
        await qn.upload_image_in_page(path, _FakePage(raw))
    assert caught.value.kind is qn.MtopErrorKind.NETWORK_ERROR
    if raw.get('error'):
        assert raw['error'] in str(caught.value)
    assert 'HTTP 0' not in str(caught.value)


def _writeback_request(path, item_id=ITEM):
    return wb.WritebackRequest(
        'store-1',
        'acme',
        item_id,
        'candidate-1',
        str(path),
        ItemStateSnapshot(
            status=WorkbenchItemStatus.PENDING_WRITEBACK,
            human_decision=HumanDecision.APPROVE,
        ),
    )


def _rgv587():
    return httpx.Response(
        200,
        json={'ret': ['FAIL_SYS_USER_VALIDATE', 'RGV587_ERROR::SM']},
    )


def _table(published, pix='1440x1920', url=None):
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
                                {
                                    'url': (
                                        url or PORTRAIT['url']
                                    ).removeprefix('https:'),
                                    'pix': pix,
                                }
                            ]
                        }
                        if published
                        else None,
                    }
                ]
            }
        },
    })


async def test_post_publish_readback_block_is_unavailable_not_locked(
    tmp_path,
):
    """RGV587 on the look-back after a successful publish must not lock."""
    path = tmp_path / 'cover.jpg'
    path.write_bytes(b'fixture image bytes')
    calls = []
    blocked = False

    def respond(request):
        nonlocal blocked
        if request.url.host == 'stream-upload.taobao.com':
            calls.append('upload')
            return httpx.Response(200, json=UPLOAD)
        outer = json.loads(parse_qs(request.content.decode())['data'][0])
        if 'action=submit' in outer['url']:
            calls.append('publish')
            return envelope({'success': True})
        calls.append('table')
        if 'publish' in calls and not blocked:
            blocked = True
            return _rgv587()
        return _table('publish' in calls)

    async def cookies():
        return COOKIES

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond)
    ) as client:
        transport = qn.HttpQianniuWritebackTransport(cookies, client=client)
        contract = wb.WritebackContract(
            http_transport=transport, channel='http'
        )
        request = _writeback_request(path)
        outcome = await wb.execute_writeback(request, contract)
        assert calls == ['table', 'upload', 'table', 'publish', 'table']
        assert outcome.gate.code is wb.WritebackGateCode.READBACK_UNAVAILABLE
        assert outcome.resolution is wb.GateResolution.HUMAN_REQUIRED
        assert '发布已提交成功' in outcome.gate.detail
        assert 'HTTP readback:' in outcome.error
        assert contract._readback_locked_items == set()
        assert outcome.writeback_status is wb.WritebackStatus.DONE
        assert outcome.readback_status is wb.ReadbackStatus.NOT_RUN
        assert outcome.auto_reupload_allowed is True
        assert len(outcome.expected_slots) == 1
        assert outcome.item_status is WorkbenchItemStatus.READBACK_CHECKING

        # Parked in readback_checking: the published item can never be
        # written again, and a later read-only readback settles it.
        parked = wb.WritebackRequest(**{
            **_writeback_request(path).__dict__,
            'state': outcome.state,
        })
        with pytest.raises(wb.StateTransitionError):
            await wb.execute_writeback(parked, contract)
        check = await wb.execute_readback(
            parked,
            contract,
            before_snapshot=outcome.before_snapshot,
            expected_slots=list(outcome.expected_slots),
        )
    assert calls == [
        'table',
        'upload',
        'table',
        'publish',
        'table',
        'table',
    ]
    assert check.resolution is wb.GateResolution.RESOLVED
    assert check.readback_status is wb.ReadbackStatus.MATCHED
    assert check.item_status is WorkbenchItemStatus.DONE
    assert contract._readback_locked_items == set()
    assert check.write_mode == 'readback_only'
    # A done item may also be re-verified read-only later.
    assert (
        WorkbenchItemStatus.READBACK_CHECKING
        in ALLOWED_TRANSITIONS[WorkbenchItemStatus.DONE]
    )


async def test_readback_from_done_true_mismatch_still_locks(tmp_path):
    path = tmp_path / 'cover.jpg'
    path.write_bytes(b'fixture image bytes')
    # Qianniu now shows a different image in slot 1 than the one we published.
    other = 'https://img.alicdn.com/imgextra/someone-else.jpg'

    def respond(request):
        return _table(True, url=other)

    async def cookies():
        return COOKIES

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond)
    ) as client:
        transport = qn.HttpQianniuWritebackTransport(cookies, client=client)
        contract = wb.WritebackContract(
            http_transport=transport, channel='http'
        )
        done = ItemStateSnapshot(
            status=WorkbenchItemStatus.DONE,
            human_decision=HumanDecision.APPROVE,
            readback_outcome=ReadbackOutcome.MATCHED,
        )
        request = wb.WritebackRequest(**{
            **_writeback_request(path).__dict__,
            'state': done,
        })
        outcome = await wb.execute_readback(
            request,
            contract,
            expected_slots=[
                wb.ExpectedSlotImage(slot_index=1, expected_url=PORTRAIT['url'])
            ],
        )
    assert outcome.gate.code is wb.WritebackGateCode.READBACK_MISMATCH_LOCKED
    assert outcome.readback_status is wb.ReadbackStatus.MISMATCH
    assert outcome.item_status is WorkbenchItemStatus.READBACK_FAILED
    assert not outcome.auto_reupload_allowed
    assert outcome.per_slot[0].reason == 'wrong_image'
    assert contract._readback_locked_items == {('store-1', ITEM)}


async def test_readback_from_done_when_blocked_reports_unavailable(
    tmp_path,
):
    path = tmp_path / 'cover.jpg'
    path.write_bytes(b'fixture image bytes')

    def respond(request):
        return _rgv587()

    async def cookies():
        return COOKIES

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond)
    ) as client:
        transport = qn.HttpQianniuWritebackTransport(cookies, client=client)
        contract = wb.WritebackContract(
            http_transport=transport, channel='http'
        )
        done = ItemStateSnapshot(
            status=WorkbenchItemStatus.DONE,
            human_decision=HumanDecision.APPROVE,
            readback_outcome=ReadbackOutcome.MATCHED,
        )
        request = wb.WritebackRequest(**{
            **_writeback_request(path).__dict__,
            'state': done,
        })
        outcome = await wb.execute_readback(
            request,
            contract,
            expected_slots=[
                wb.ExpectedSlotImage(slot_index=1, expected_url=PORTRAIT['url'])
            ],
        )
    assert outcome.gate.code is wb.WritebackGateCode.READBACK_UNAVAILABLE
    assert outcome.readback_status is wb.ReadbackStatus.NOT_RUN
    assert outcome.item_status is WorkbenchItemStatus.DONE
    assert outcome.writeback_status is wb.WritebackStatus.DONE
    assert contract._readback_locked_items == set()


async def test_upload_loop_failure_lists_orphaned_uploads(tmp_path):
    first, second = tmp_path / '1.jpg', tmp_path / '2.jpg'
    first.write_bytes(b'one')
    second.write_bytes(b'two')
    uploads = 0

    def respond(request):
        nonlocal uploads
        if request.url.host == 'stream-upload.taobao.com':
            uploads += 1
            if uploads == 2:
                raise httpx.ConnectError('boom', request=request)
            return httpx.Response(
                200,
                json=dict(
                    UPLOAD,
                    object=dict(
                        UPLOAD['object'],
                        fileId='orphan-1',
                        fileName='1.jpg',
                    ),
                ),
            )
        return _table(False)

    async def cookies():
        return COOKIES

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond)
    ) as client:
        transport = qn.HttpQianniuWritebackTransport(cookies, client=client)
        targets = (
            wb.WritebackSlotTarget(1, 'c1', str(first)),
            wb.WritebackSlotTarget(2, 'c2', str(second)),
        )
        outcome = await transport.execute(
            wb.WritebackRequest(
                'store-1',
                'acme',
                ITEM,
                'c1',
                str(first),
                ItemStateSnapshot(
                    status=WorkbenchItemStatus.PENDING_WRITEBACK,
                    human_decision=HumanDecision.APPROVE,
                ),
                slot_targets=targets,
            ),
            wb.WritebackContract(),
            targets,
        )
    assert uploads == 2
    assert outcome.gate.code is wb.WritebackGateCode.UNVERIFIED_WRITEBACK_ROUTE
    assert 'Orphaned uploads' in outcome.error
    assert '1:orphan-1 ' + PORTRAIT['url'] in outcome.error
    assert outcome.item_status is WorkbenchItemStatus.PENDING_WRITEBACK


class _FakeContext:
    def __init__(self, pages, cookie_records=()):
        self.pages = list(pages)
        self.new_pages = []
        self.cookie_records = list(cookie_records)

    async def cookies(self):
        return self.cookie_records

    async def new_page(self):
        page = _FakePage(None, url='about:blank')
        page.context = self
        self.new_pages.append(page)
        return page


def _managed_http_contract(context):
    from types import SimpleNamespace  # noqa: PLC0415

    store = SimpleNamespace(id='s1', name='demo-tb', external_cdp_port=None)
    manager = SimpleNamespace(
        active_session_source=lambda _sid: 'managed',
        get_context=lambda _sid: context,
        get_browser=lambda _sid: SimpleNamespace(contexts=[context]),
    )
    return qn.http_contract(store, 'taobao', manager)


async def test_empty_managed_browser_restores_session_before_http_read(
    monkeypatch,
):
    from app.browser import cookie_vault  # noqa: PLC0415

    class EmptyVault:
        def __init__(self, _root):
            pass

        async def load(self, _profile, _spec):
            return []

        async def save(self, _profile, _spec, _records):
            return None

    monkeypatch.setattr(cookie_vault, 'CookieVault', EmptyVault)
    records = [
        {
            'name': name,
            'value': 'fixture',
            'domain': '.taobao.com',
            'path': '/',
            'expires': -1,
        }
        for name in qn.SESSION_NAMES
    ]
    context = _FakeContext([_FakePage(None, url='about:blank')])
    new_page = context.new_page

    async def refreshing_page():
        page = await new_page()
        goto = page.goto

        async def refresh(url, **kwargs):
            context.cookie_records = records
            await goto(url, **kwargs)

        page.goto = refresh
        return page

    context.new_page = refreshing_page
    contract = _managed_http_contract(context)

    jar = await contract.http_transport.cookies_provider()

    assert set(jar) == set(qn.SESSION_NAMES)
    assert len(context.new_pages) == 1
    assert context.new_pages[0].goto_calls == [
        'https://myseller.taobao.com/home.htm'
    ]


async def test_page_for_upload_never_navigates_user_tabs():
    user_tab = _FakePage(None, url='https://example.com/invoice/edit')
    taobao_tab = _FakePage(None, url='https://item.taobao.com/x')
    seller_tab = _FakePage(None, url='https://myseller.taobao.com/home.htm')
    contract = _managed_http_contract(
        _FakeContext([user_tab, taobao_tab, seller_tab])
    )
    page = await contract.http_transport.page_provider()
    assert page is seller_tab
    assert not user_tab.goto_calls

    contract = _managed_http_contract(_FakeContext([user_tab, taobao_tab]))
    page = await contract.http_transport.page_provider()
    assert page is taobao_tab
    assert not user_tab.goto_calls

    # No Taobao tab at all: open a fresh one, leave the user's tab alone.
    context = _FakeContext([user_tab])
    contract = _managed_http_contract(context)
    page = await contract.http_transport.page_provider()
    assert page is context.new_pages[0]
    assert page.goto_calls == ['https://myseller.taobao.com/home.htm']
    assert not user_tab.goto_calls

    # Fresh tab cannot be opened: fall back to raw HTTP instead of hijacking.
    class _Broken(_FakeContext):
        async def new_page(self):
            raise RuntimeError('target crashed')

    contract = _managed_http_contract(_Broken([user_tab]))
    assert await contract.http_transport.page_provider() is None
    assert not user_tab.goto_calls


async def test_readback_route_also_selects_http_contract(
    async_db_session, monkeypatch
):
    from fastapi import Request  # noqa: PLC0415

    from app.main_3_4 import wiring  # noqa: PLC0415
    from app.models.store import Store  # noqa: PLC0415

    store = Store(name='acme', platforms='["taobao"]', browser_backend='chrome')
    async_db_session.add(store)
    await async_db_session.flush()
    monkeypatch.setenv('VIBE_MAIN_3_4_WRITEBACK_CHANNEL', 'http')
    for route in ('/items/example/readback', '/items/example/writeback'):
        request = Request({'type': 'http', 'path': route, 'headers': []})
        contract = await wiring.get_writeback_contract(
            store.id,
            request=request,
            db=async_db_session,
            manager=object(),
            connector=lambda _p: pytest.fail('CDP must not connect'),
        )
        assert contract.channel == 'http'
        assert isinstance(
            contract.http_transport, qn.HttpQianniuWritebackTransport
        )
    # Non-writeback requests do not acquire a writeback transport.
    other = Request({
        'type': 'http',
        'path': '/items/example/scan',
        'headers': [],
    })
    contract = await wiring.get_writeback_contract(
        store.id,
        request=other,
        db=async_db_session,
        manager=object(),
        connector=lambda _p: pytest.fail('unexpected CDP connect'),
    )
    assert contract == wb.WritebackContract()


PUNISH_PATH = '/api/upload.api/_____tmd_____/punish?x5secdata=fixture&step=2'
PUNISH_URL = 'https://stream-upload.taobao.com' + PUNISH_PATH


def _cookie_records(jar, *, expiry=None):
    return [
        {
            'name': name,
            'value': value,
            'domain': '.taobao.com',
            'path': '/',
            'expires': (expiry or {}).get(name, -1),
        }
        for name, value in jar.items()
    ]


@pytest.fixture
def fake_http_vault(monkeypatch):
    from app.browser import cookie_vault  # noqa: PLC0415

    vault = SimpleNamespace(load=AsyncMock(return_value=[]), save=AsyncMock())
    monkeypatch.setattr(cookie_vault, 'CookieVault', lambda _root: vault)
    return vault


@pytest.mark.parametrize('context_first', [True, False])
async def test_http_contract_prefers_complete_live_cookies(
    fake_http_vault, context_first
):
    fake_http_vault.load.return_value = _cookie_records(COOKIES)
    fresh = {**COOKIES, 'cookie2': 'live-login', '_m_h5_tk': 'fresh_1'}
    context = _FakeContext([], _cookie_records(fresh))
    store = SimpleNamespace(id='s1', name='demo-tb')
    manager = SimpleNamespace(
        active_session_source=lambda _sid: 'managed',
        get_context=lambda _sid: context if context_first else None,
        get_browser=lambda _sid: SimpleNamespace(contexts=[context]),
    )
    contract = qn.http_contract(store, 'taobao', manager)

    assert await contract.http_transport.cookies_provider() == fresh
    fake_http_vault.load.assert_not_awaited()
    assert fake_http_vault.save.await_args.args[-1] == context.cookie_records
    assert not context.new_pages


@pytest.mark.parametrize('source', ['live', 'vault', 'same-login-vault'])
async def test_expired_tokens_refresh_and_are_reused_through_writeback(
    tmp_path, fake_http_vault, source
):
    path = tmp_path / 'cover.jpg'
    path.write_bytes(b'fixture')
    expired = {
        **COOKIES,
        '_m_h5_tk': 'expired_1',
        '_m_h5_tk_enc': 'expired-enc',
        'expired_other': 'do-not-send',
    }
    records = _cookie_records(
        expired,
        expiry={'_m_h5_tk': 1, '_m_h5_tk_enc': 1, 'expired_other': 1},
    )
    upload_page = _FakePage({'status': 200, 'body': json.dumps(UPLOAD)})
    context = _FakeContext([upload_page], records if source == 'live' else [])
    upload_page.context = context
    if source == 'same-login-vault':
        context.cookie_records = _cookie_records({'cookie2': COOKIES['cookie2']})
    if source != 'live':
        fake_http_vault.load.return_value = records
    contract = _managed_http_contract(context)
    calls = []
    published = False

    def respond(request):
        nonlocal published
        outer = json.loads(parse_qs(request.content.decode())['data'][0])
        header = request.headers['cookie']
        assert 'expired_other=' not in header
        assert 'sign' in request.url.params
        if not calls:
            calls.append('expired')
            assert '_m_h5_tk=expired_1' in header
            assert '_m_h5_tk_enc=expired-enc' in header
            return httpx.Response(
                200,
                json={'ret': ['FAIL_SYS_TOKEN_EXOIRED::令牌过期']},
                headers=[
                    ('set-cookie', '_m_h5_tk=fresh_9; Path=/'),
                    ('set-cookie', '_m_h5_tk_enc=fresh-enc; Path=/'),
                ],
            )
        assert '_m_h5_tk=fresh_9' in header
        assert '_m_h5_tk_enc=fresh-enc' in header
        if 'action=submit' in outer['url']:
            calls.append('publish')
            published = True
            return envelope({'success': True})
        calls.append('table')
        return _table(published)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond)
    ) as client:
        contract = replace(
            contract, http_transport=replace(contract.http_transport, client=client)
        )
        outcome = await wb.execute_writeback(_writeback_request(path), contract)

    assert outcome.readback_status is wb.ReadbackStatus.MATCHED, outcome.gate
    assert calls == ['expired', 'table', 'table', 'publish', 'table']
    if source != 'same-login-vault':
        fake_http_vault.save.assert_not_awaited()


@pytest.mark.parametrize('use_live', [True, False])
async def test_http_contract_bootstraps_only_the_bound_login(
    monkeypatch, fake_http_vault, use_live
):
    login = {'cookie2': 'bound-login'}
    records = _cookie_records(login)
    if use_live:
        fake_http_vault.load.return_value = _cookie_records(COOKIES)
        contract = _managed_http_contract(
            _FakeContext([_FakePage(None)], records)
        )
    else:
        fake_http_vault.load.return_value = records
        contract = qn.http_contract(
            SimpleNamespace(id='s1', name='demo-tb'), 'taobao', object()
        )
    calls = []

    def respond(request):
        calls.append(request)
        assert request.headers['cookie'] == 'cookie2=bound-login'
        assert 'sign' not in request.url.params
        return httpx.Response(
            200,
            json={'ret': ['FAIL_SYS_TOKEN_EMPTY']},
            headers=[
                ('set-cookie', '_m_h5_tk=fresh_9; Path=/'),
                ('set-cookie', '_m_h5_tk_enc=fresh-enc; Path=/'),
            ],
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond)
    ) as client:
        from app.main_3_4 import http_mtop  # noqa: PLC0415

        async def bootstrap(jar):
            return await http_mtop.bootstrap_mtop_tokens(jar, client=client)

        monkeypatch.setattr(qn, 'bootstrap_mtop_tokens', bootstrap, raising=False)
        jar = await contract.http_transport.cookies_provider()

    assert jar == {**login, '_m_h5_tk': 'fresh_9', '_m_h5_tk_enc': 'fresh-enc'}
    assert len(calls) == 1


@pytest.mark.parametrize(
    ('raw', 'status', 'location'),
    [
        ('', 302, PUNISH_PATH),
        (json.dumps({'data': {'url': PUNISH_PATH}}), 200, ''),
        (json.dumps({'url': PUNISH_URL}), 200, ''),
        (f'<iframe src="{PUNISH_URL}"></iframe>', 200, ''),
    ],
    ids=['location', 'data-url', 'url', 'html'],
)
def test_upload_challenge_retains_response_url(raw, status, location):
    with pytest.raises(qn.QianniuHttpError) as caught:
        qn.parse_upload_response(raw, status=status, location=location)
    assert caught.value.kind is qn.MtopErrorKind.HUMAN_REQUIRED
    assert caught.value.punish_url == PUNISH_URL
    assert PUNISH_URL not in str(caught.value)


async def test_page_upload_passes_the_body_challenge_to_recovery(
    tmp_path, monkeypatch
):
    path = tmp_path / 'cover.jpg'
    path.write_bytes(b'fixture')
    page = _FakePage(None)
    page.evaluate = AsyncMock(side_effect=[
        {'status': 200, 'body': json.dumps({'data': {'url': PUNISH_PATH}})},
        {'status': 200, 'body': json.dumps(UPLOAD)},
    ])
    recover = AsyncMock(return_value={'cleared': True})
    monkeypatch.setattr(qn, 'recover_punish', recover)
    monkeypatch.setattr(qn, 'auto_solve_enabled', lambda: True)

    image = await qn.upload_image_in_page(path, page)

    assert image.url == PORTRAIT['url']
    assert page.evaluate.await_count == 2
    recover.assert_awaited_once_with(page, punish_url=PUNISH_URL)


@pytest.mark.parametrize(
    'blocked_at', ['preflight', 'page-upload', 'raw-upload', 'publish', 'readback']
)
async def test_writeback_surfaces_challenge_without_navigating_work_tab(
    tmp_path, monkeypatch, blocked_at
):
    from app.main_3_4 import x5sec  # noqa: PLC0415

    path = tmp_path / 'cover.jpg'
    path.write_bytes(b'fixture')
    challenge = {'ret': ['RGV587_ERROR'], 'data': {'url': PUNISH_URL}}
    published = False

    def respond(request):
        nonlocal published
        if request.url.host == 'stream-upload.taobao.com':
            assert blocked_at == 'raw-upload'
            return httpx.Response(302, headers={'location': PUNISH_URL})
        outer = json.loads(parse_qs(request.content.decode())['data'][0])
        if 'action=submit' in outer['url']:
            if blocked_at == 'publish':
                return httpx.Response(200, json=challenge)
            published = True
            return envelope({'success': True})
        if blocked_at == 'preflight' or (published and blocked_at == 'readback'):
            return httpx.Response(200, json=challenge)
        return _table(published)

    page = _FakePage({
        'status': 200,
        'body': json.dumps(challenge if blocked_at == 'page-upload' else UPLOAD),
    })
    challenge_page = _FakePage(None, url='about:blank')
    challenge_page.bring_to_front = AsyncMock()
    context = SimpleNamespace(
        pages=[page],
        new_page=AsyncMock(return_value=challenge_page),
        cookies=AsyncMock(return_value=[]),
    )
    page.context = challenge_page.context = context
    provider = AsyncMock(
        side_effect=[None, page] if blocked_at == 'raw-upload' else [page]
    )
    monkeypatch.setattr(qn, 'auto_solve_enabled', lambda: False)
    request = replace(_writeback_request(path), store_id=f'challenge-{blocked_at}')

    async def cookies():
        return COOKIES

    try:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(respond)
        ) as client:
            contract = wb.WritebackContract(
                http_transport=qn.HttpQianniuWritebackTransport(
                    cookies, client=client, page_provider=provider
                )
            )
            outcome = await wb.execute_writeback(request, contract)
        assert outcome.gate.code is (
            wb.WritebackGateCode.READBACK_UNAVAILABLE
            if blocked_at == 'readback'
            else wb.WritebackGateCode.SECURITY_CHECK_REQUIRED
        )
        assert challenge_page.goto_calls == [PUNISH_URL]
        challenge_page.bring_to_front.assert_awaited()
        context.cookies.assert_awaited_once_with([PUNISH_URL])
        assert x5sec.get_pending_challenge(request.store_id) == PUNISH_URL
        assert not page.goto_calls
        assert PUNISH_URL not in outcome.error
    finally:
        if hasattr(x5sec, 'clear_pending_challenge'):
            x5sec.clear_pending_challenge(request.store_id)


async def test_http_contract_merges_partial_live_and_vault_tokens_for_same_login(
    monkeypatch, fake_http_vault
):
    live = {'cookie2': 'shared-login', '_m_h5_tk': 'live_1'}
    vault = {'cookie2': 'shared-login', '_m_h5_tk_enc': 'vault-enc'}
    fake_http_vault.load.return_value = _cookie_records(vault)
    contract = _managed_http_contract(
        _FakeContext([_FakePage(None)], _cookie_records(live))
    )
    monkeypatch.setattr(
        qn,
        'bootstrap_mtop_tokens',
        AsyncMock(side_effect=AssertionError('should not probe when merged')),
    )

    assert await contract.http_transport.cookies_provider() == {
        'cookie2': 'shared-login',
        '_m_h5_tk': 'live_1',
        '_m_h5_tk_enc': 'vault-enc',
    }


async def test_read_item_images_and_snapshot_tolerate_missing_portrait_pix():
    slot4_url = (
        '//img.alicdn.com/imgextra/i2/100000000001/'
        'O1CN01slot4_!!100000000001.jpg'
    )
    raw_slots = [
        {
            'url': '//img.alicdn.com/imgextra/slot1.jpg',
            'pix': '900x1200',
            'width': '900',
            'height': '1200',
        },
        {'url': '//img.alicdn.com/imgextra/slot2.jpg', 'pix': '1200x1600'},
        {'url': '//img.alicdn.com/imgextra/slot3.jpg', 'pix': '750x1000'},
        {'url': slot4_url},
        {'url': '//img.alicdn.com/imgextra/slot5.jpg', 'pix': '1200x1600'},
    ]

    def respond(request):
        return envelope({
            'success': True,
            'data': {
                'table': {
                    'dataSource': [
                        {
                            'itemId': ITEM,
                            'images': {'value': SQUARE},
                            'threeToFourImages': {'value': raw_slots},
                        }
                    ]
                }
            },
        })

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond)
    ) as client:
        item_images = await qn.read_item_images(ITEM, COOKIES, client=client)

    assert len(item_images.portrait) == 5
    assert item_images.portrait[3]['pix'] is None
    assert qn._cdn(item_images.portrait[3]['url']) == 'https:' + slot4_url
    assert [item_images.portrait[i]['pix'] for i in (0, 1, 2, 4)] == [
        '900x1200',
        '1200x1600',
        '750x1000',
        '1200x1600',
    ]

    req = wb.WritebackRequest(
        'store-1',
        'acme',
        ITEM,
        'cand-1',
        '1_100000000001_5.jpg',
        ItemStateSnapshot(
            status=WorkbenchItemStatus.PENDING_WRITEBACK,
            human_decision=HumanDecision.APPROVE,
        ),
    )
    snap = item_images.snapshot(req)
    assert snap.empty_slot_count == 0
    assert len(snap.images_3_4) == 5
    assert snap.images_3_4[3].url == 'https:' + slot4_url
    assert snap.images_3_4[3].width is None
    assert snap.images_3_4[3].height is None
    assert snap.images_3_4[3].slot_index == 4
    assert [
        (snap.images_3_4[i].width, snap.images_3_4[i].height)
        for i in (0, 1, 2, 4)
    ] == [(900, 1200), (1200, 1600), (750, 1000), (1200, 1600)]


@pytest.mark.parametrize(
    'slot_in',
    [
        {'url': '//img.alicdn.com/imgextra/no_pix.jpg'},
        {'url': '//img.alicdn.com/imgextra/no_pix.jpg', 'pix': None},
        {'url': '//img.alicdn.com/imgextra/no_pix.jpg', 'pix': ''},
        {'url': '//img.alicdn.com/imgextra/no_pix.jpg', 'pix': 'bad'},
        {'url': '//img.alicdn.com/imgextra/no_pix.jpg', 'pix': '0x100'},
    ],
    ids=['missing', 'none', 'empty', 'invalid', 'zero'],
)
def test_portrait_normalizes_missing_or_invalid_pix_and_keeps_empty_slot(
    slot_in,
):
    valid = {
        'url': '//img.alicdn.com/imgextra/ok.jpg',
        'pix': '900x1200',
        'width': '900',
    }

    parsed = qn._portrait([None, {'url': ''}, slot_in, valid])

    assert parsed[0] == {'url': ''}
    assert parsed[1] == {'url': ''}
    assert parsed[2] == {
        'url': '//img.alicdn.com/imgextra/no_pix.jpg',
        'pix': None,
    }
    assert parsed[3] == valid
    assert parsed[4] == {'url': ''}

    req = wb.WritebackRequest(
        'store-1',
        'acme',
        ITEM,
        'cand-1',
        '1_100000000001_1.jpg',
        ItemStateSnapshot(
            status=WorkbenchItemStatus.PENDING_WRITEBACK,
            human_decision=HumanDecision.APPROVE,
        ),
    )
    snap = qn.ItemImages(SQUARE, parsed).snapshot(req)
    assert [
        (img.slot_index, img.width, img.height) for img in snap.images_3_4
    ] == [(3, None, None), (4, 900, 1200)]

    direct_snap = qn.ItemImages(
        SQUARE,
        [
            slot_in,
            {'url': ''},
            {'url': ''},
            {'url': ''},
            {'url': ''},
        ],
    ).snapshot(req)
    assert len(direct_snap.images_3_4) == 1
    assert (
        direct_snap.images_3_4[0].url
        == 'https://img.alicdn.com/imgextra/no_pix.jpg'
    )
    assert direct_snap.images_3_4[0].width is None
    assert direct_snap.images_3_4[0].height is None


@pytest.mark.parametrize(
    'bad_slot',
    [
        {'url': 'https://evil.example.com/a.jpg'},
        {'url': 'http://img.alicdn.com/imgextra/a.jpg'},
        {'url': None},
        {},
    ],
)
def test_portrait_still_rejects_non_alicdn_or_missing_url(bad_slot):
    with pytest.raises(ValueError):
        qn._portrait([bad_slot])


@pytest.mark.parametrize('bad_ratio_pix', ['1000x1000', '800x600'])
def test_portrait_still_rejects_valid_pix_with_non_3_4_ratio(bad_ratio_pix):
    with pytest.raises(ValueError, match='3:4'):
        qn._portrait([
            {
                'url': '//img.alicdn.com/imgextra/bad_ratio.jpg',
                'pix': bad_ratio_pix,
            }
        ])


def test_verify_http_readback_handles_none_pix_without_relaxing_url_or_mismatch():
    before = qn.ItemImages(SQUARE, [{'url': ''} for _ in range(5)])
    want_portrait = [
        {'url': PORTRAIT['url'], 'pix': '1440x1920'},
        *({'url': ''} for _ in range(4)),
    ]

    same_url_no_pix = qn.ItemImages(
        SQUARE,
        [
            {'url': PORTRAIT['url'].removeprefix('https:'), 'pix': None},
            *({'url': ''} for _ in range(4)),
        ],
    )
    assert (
        qn.verify_http_readback(before, want_portrait, same_url_no_pix) is None
    )

    want_no_pix = [
        {'url': PORTRAIT['url'], 'pix': None},
        *({'url': ''} for _ in range(4)),
    ]
    actual_with_pix = qn.ItemImages(
        SQUARE,
        [
            {'url': PORTRAIT['url'].removeprefix('https:'), 'pix': '1440x1920'},
            *({'url': ''} for _ in range(4)),
        ],
    )
    assert qn.verify_http_readback(before, want_no_pix, actual_with_pix) is None

    diff_url_no_pix = qn.ItemImages(
        SQUARE,
        [
            {'url': '//img.alicdn.com/imgextra/other.jpg', 'pix': None},
            *({'url': ''} for _ in range(4)),
        ],
    )
    assert (
        qn.verify_http_readback(before, want_portrait, diff_url_no_pix)
        == '3:4 slot 1 URL mismatch'
    )

    diff_pix = qn.ItemImages(
        SQUARE,
        [
            {'url': PORTRAIT['url'], 'pix': '1080x1440'},
            *({'url': ''} for _ in range(4)),
        ],
    )
    assert (
        qn.verify_http_readback(before, want_portrait, diff_pix)
        == '3:4 slot 1 pix mismatch'
    )

    want_sq = [{'url': 'https:' + SQUARE[0]['url'], 'pix': '1000x1000'}]
    sq_no_pix = qn.ItemImages(
        [{'url': SQUARE[0]['url'], 'pix': None}],
        [{'url': ''} for _ in range(5)],
    )
    assert (
        qn.verify_http_readback(
            before,
            [{'url': ''} for _ in range(5)],
            sq_no_pix,
            expected_square=want_sq,
        )
        is None
    )
    sq_diff_url = qn.ItemImages(
        [{'url': '//img.alicdn.com/imgextra/other_sq.jpg', 'pix': None}],
        [{'url': ''} for _ in range(5)],
    )
    assert (
        qn.verify_http_readback(
            before,
            [{'url': ''} for _ in range(5)],
            sq_diff_url,
            expected_square=want_sq,
        )
        == '1:1 slot 1 URL mismatch'
    )
    sq_diff_pix = qn.ItemImages(
        [{'url': SQUARE[0]['url'], 'pix': '800x800'}],
        [{'url': ''} for _ in range(5)],
    )
    assert (
        qn.verify_http_readback(
            before,
            [{'url': ''} for _ in range(5)],
            sq_diff_pix,
            expected_square=want_sq,
        )
        == '1:1 slot 1 pix mismatch'
    )


async def test_writeback_dimensions_pending_soft_waits_in_write_and_readback_only(
    tmp_path,
):
    path = tmp_path / 'cover.jpg'
    path.write_bytes(b'fixture image bytes')
    state = {'published': False, 'pix': None}

    def respond(request):
        if request.url.host == 'stream-upload.taobao.com':
            return httpx.Response(200, json=UPLOAD)
        outer = json.loads(parse_qs(request.content.decode())['data'][0])
        if 'action=submit' in outer['url']:
            state['published'] = True
            return envelope({'success': True})
        entry = {'url': PORTRAIT['url'].removeprefix('https:')}
        if state['pix'] is not None:
            entry['pix'] = state['pix']
        return envelope({
            'success': True,
            'data': {
                'table': {
                    'dataSource': [
                        {
                            'itemId': ITEM,
                            'images': {'value': SQUARE},
                            'threeToFourImages': {'value': [entry]}
                            if state['published']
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
        transport = qn.HttpQianniuWritebackTransport(cookies, client=client)
        contract = wb.WritebackContract(http_transport=transport)
        req = _writeback_request(path)
        outcome = await wb.execute_writeback(req, contract)

        assert outcome.item_status is WorkbenchItemStatus.READBACK_CHECKING
        assert outcome.writeback_status is wb.WritebackStatus.DONE
        assert outcome.readback_status is wb.ReadbackStatus.NOT_RUN
        assert outcome.auto_reupload_allowed is True
        assert outcome.gate is not None
        assert outcome.gate.code is wb.WritebackGateCode.READBACK_UNAVAILABLE
        assert (req.store_id, ITEM) not in contract._readback_locked_items
        assert len(outcome.per_slot) == 1
        assert outcome.per_slot[0].reason == 'dimensions_pending'

        # readback_only while dimensions are still missing also soft-waits.
        parked = replace(req, state=outcome.state)
        still_pending = await wb.execute_readback(
            parked,
            contract,
            before_snapshot=outcome.before_snapshot,
            expected_slots=outcome.expected_slots,
        )
        assert (
            still_pending.item_status is WorkbenchItemStatus.READBACK_CHECKING
        )
        assert still_pending.writeback_status is wb.WritebackStatus.DONE
        assert still_pending.readback_status is wb.ReadbackStatus.NOT_RUN
        assert still_pending.gate is not None
        assert (
            still_pending.gate.code is wb.WritebackGateCode.READBACK_UNAVAILABLE
        )
        assert (req.store_id, ITEM) not in contract._readback_locked_items

        # Once Qianniu populates 3:4 pix, readback settles to DONE/MATCHED.
        state['pix'] = '1440x1920'
        settled = await wb.execute_readback(
            parked,
            contract,
            before_snapshot=outcome.before_snapshot,
            expected_slots=outcome.expected_slots,
        )
        assert settled.item_status is WorkbenchItemStatus.DONE
        assert settled.readback_status is wb.ReadbackStatus.MATCHED


async def test_writeback_preexisting_slot4_missing_pix_does_not_lock(tmp_path):
    path = tmp_path / '1_100000000001_5.jpg'
    path.write_bytes(b'fixture image bytes')
    slot4_url = (
        '//img.alicdn.com/imgextra/i2/100000000001/'
        'O1CN01slot4_!!100000000001.jpg'
    )
    baseline_slots = [
        {'url': '//img.alicdn.com/imgextra/slot1.jpg', 'pix': '900x1200'},
        {'url': '//img.alicdn.com/imgextra/slot2.jpg', 'pix': '1200x1600'},
        {'url': '//img.alicdn.com/imgextra/slot3.jpg', 'pix': '750x1000'},
        {'url': slot4_url},
        {'url': ''},
    ]
    published = False

    def respond(request):
        nonlocal published
        if request.url.host == 'stream-upload.taobao.com':
            return httpx.Response(200, json=UPLOAD)
        outer = json.loads(parse_qs(request.content.decode())['data'][0])
        if 'action=submit' in outer['url']:
            published = True
            return envelope({'success': True})
        slots = (
            [*baseline_slots[:4], {'url': PORTRAIT['url'], 'pix': '1440x1920'}]
            if published
            else baseline_slots
        )
        return envelope({
            'success': True,
            'data': {
                'table': {
                    'dataSource': [
                        {
                            'itemId': ITEM,
                            'images': {'value': SQUARE},
                            'threeToFourImages': {'value': slots},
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
        transport = qn.HttpQianniuWritebackTransport(cookies, client=client)
        contract = wb.WritebackContract(http_transport=transport)
        req = wb.WritebackRequest(
            'store-1',
            'acme',
            ITEM,
            'cand-5',
            str(path),
            ItemStateSnapshot(
                status=WorkbenchItemStatus.PENDING_WRITEBACK,
                human_decision=HumanDecision.APPROVE,
            ),
            slot_targets=(wb.WritebackSlotTarget(5, 'cand-5', str(path)),),
        )
        outcome = await wb.execute_writeback(req, contract)

    assert outcome.item_status is WorkbenchItemStatus.READBACK_CHECKING
    assert outcome.writeback_status is wb.WritebackStatus.DONE
    assert outcome.gate is not None
    assert outcome.gate.code is wb.WritebackGateCode.READBACK_UNAVAILABLE
    assert (req.store_id, ITEM) not in contract._readback_locked_items


async def test_readback_measured_non_3_4_and_wrong_url_without_pix_still_lock(
    tmp_path,
):
    path = tmp_path / 'cover.jpg'
    path.write_bytes(b'fixture')
    wrong_no_pix_url = '//img.alicdn.com/imgextra/wrong_no_pix.jpg'

    def respond_wrong(request):
        return envelope({
            'success': True,
            'data': {
                'table': {
                    'dataSource': [
                        {
                            'itemId': ITEM,
                            'images': {'value': SQUARE},
                            'threeToFourImages': {
                                'value': [{'url': wrong_no_pix_url}]
                            },
                        }
                    ]
                }
            },
        })

    async def cookies():
        return COOKIES

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond_wrong)
    ) as client:
        transport = qn.HttpQianniuWritebackTransport(cookies, client=client)
        contract = wb.WritebackContract(http_transport=transport)
        req = replace(
            _writeback_request(path),
            state=ItemStateSnapshot(
                status=WorkbenchItemStatus.READBACK_CHECKING,
                human_decision=HumanDecision.APPROVE,
            ),
        )
        wrong_out = await wb.execute_readback(
            req,
            contract,
            expected_slots=[
                wb.ExpectedSlotImage(slot_index=1, expected_url=PORTRAIT['url'])
            ],
        )
    assert wrong_out.item_status is WorkbenchItemStatus.READBACK_FAILED
    assert wrong_out.gate is not None
    assert wrong_out.gate.code is wb.WritebackGateCode.READBACK_MISMATCH_LOCKED
    assert wrong_out.per_slot[0].reason == 'wrong_image'
    assert (req.store_id, ITEM) in contract._readback_locked_items

    # Measured non-3:4 slot (e.g. 240x240) still fails with non_3_4_ratio.
    bad_snap = wb.QianniuItemSnapshot(
        store_name='acme',
        item_id=ITEM,
        images_3_4=(
            wb.MeasuredSlotImage(
                url=PORTRAIT['url'], width=240, height=240, slot_index=1
            ),
        ),
        empty_slot_count=4,
        reloaded=True,
    )
    ev = qn.verify_readback_slots(
        bad_snap,
        expected_item_id=ITEM,
        expected_store_name='acme',
        before_snapshot=wb.QianniuItemSnapshot(
            store_name='acme',
            item_id=ITEM,
            images_3_4=(),
            empty_slot_count=5,
            reloaded=False,
        ),
        expected_slots=(
            wb.ExpectedSlotImage(slot_index=1, expected_url=PORTRAIT['url']),
        ),
    )
    assert ev.status is wb.ReadbackStatus.MISMATCH
    assert not ev.dimensions_pending
    assert ev.per_slot[0].reason == 'non_3_4_ratio'


@pytest.mark.parametrize(
    'slot2_mode', ['wrong_url', 'missing_slot', 'different_pix']
)
async def test_dimensions_pending_mixed_with_hard_mismatch_still_locks(
    tmp_path, slot2_mode
):
    p1 = tmp_path / '1_100000000001_1.jpg'
    p2 = tmp_path / '1_100000000001_2.jpg'
    p1.write_bytes(b'one')
    p2.write_bytes(b'two')
    urls = [
        'https://img.alicdn.com/imgextra/slot1_up.jpg',
        'https://img.alicdn.com/imgextra/slot2_up.jpg',
    ]
    uploads = 0
    published = False

    def respond(request):
        nonlocal uploads, published
        if request.url.host == 'stream-upload.taobao.com':
            idx = uploads
            uploads += 1
            return httpx.Response(
                200,
                json={
                    **UPLOAD,
                    'object': {
                        **UPLOAD['object'],
                        'fileId': f'10000000000{idx + 2}',
                        'url': urls[idx],
                    },
                },
            )
        outer = json.loads(parse_qs(request.content.decode())['data'][0])
        if 'action=submit' in outer['url']:
            published = True
            return envelope({'success': True})
        if not published:
            three_four = None
        else:
            slot1 = {'url': urls[0].removeprefix('https:')}
            if slot2_mode == 'wrong_url':
                three_four = {
                    'value': [
                        slot1,
                        {
                            'url': '//img.alicdn.com/imgextra/other2.jpg',
                            'pix': '1440x1920',
                        },
                    ]
                }
            elif slot2_mode == 'different_pix':
                three_four = {
                    'value': [
                        slot1,
                        {
                            'url': urls[1].removeprefix('https:'),
                            'pix': '1080x1440',
                        },
                    ]
                }
            else:
                three_four = {'value': [slot1]}
        return envelope({
            'success': True,
            'data': {
                'table': {
                    'dataSource': [
                        {
                            'itemId': ITEM,
                            'images': {'value': SQUARE},
                            'threeToFourImages': three_four,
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
        transport = qn.HttpQianniuWritebackTransport(cookies, client=client)
        contract = wb.WritebackContract(http_transport=transport)
        req = wb.WritebackRequest(
            'store-1',
            'acme',
            ITEM,
            'cand-1',
            str(p1),
            ItemStateSnapshot(
                status=WorkbenchItemStatus.PENDING_WRITEBACK,
                human_decision=HumanDecision.APPROVE,
            ),
            slot_targets=(
                wb.WritebackSlotTarget(1, 'cand-1', str(p1)),
                wb.WritebackSlotTarget(2, 'cand-2', str(p2)),
            ),
        )
        outcome = await wb.execute_writeback(req, contract)

    assert outcome.item_status is WorkbenchItemStatus.READBACK_FAILED
    assert outcome.writeback_status is wb.WritebackStatus.READBACK_FAILED
    assert outcome.auto_reupload_allowed is False
    assert outcome.gate is not None
    assert outcome.gate.code is wb.WritebackGateCode.READBACK_MISMATCH_LOCKED
    assert (req.store_id, ITEM) in contract._readback_locked_items


def test_verify_readback_slots_mixed_dimensions_pending_and_non_3_4_is_hard():
    snap = wb.QianniuItemSnapshot(
        store_name='acme',
        item_id=ITEM,
        images_3_4=(
            wb.MeasuredSlotImage(
                url='https://img.alicdn.com/imgextra/s1.jpg',
                width=None,
                height=None,
                slot_index=1,
            ),
            wb.MeasuredSlotImage(
                url='https://img.alicdn.com/imgextra/s2.jpg',
                width=240,
                height=240,
                slot_index=2,
            ),
        ),
        empty_slot_count=3,
        reloaded=True,
    )
    ev = qn.verify_readback_slots(
        snap,
        expected_item_id=ITEM,
        expected_store_name='acme',
        before_snapshot=wb.QianniuItemSnapshot(
            store_name='acme',
            item_id=ITEM,
            images_3_4=(),
            empty_slot_count=5,
            reloaded=False,
        ),
        expected_slots=(
            wb.ExpectedSlotImage(
                slot_index=1,
                expected_url='https://img.alicdn.com/imgextra/s1.jpg',
            ),
            wb.ExpectedSlotImage(
                slot_index=2,
                expected_url='https://img.alicdn.com/imgextra/s2.jpg',
            ),
        ),
    )
    assert ev.status is wb.ReadbackStatus.MISMATCH
    assert not ev.dimensions_pending
    assert [(r.slot_index, r.reason) for r in ev.per_slot] == [
        (1, 'dimensions_pending'),
        (2, 'non_3_4_ratio'),
    ]


def test_verify_sucai_readback_allow_pending_dimensions_flag():
    expected = (wb.MeasuredSlotImage(url=PORTRAIT['url'], slot_index=1),)
    snap_pending = wb.QianniuItemSnapshot(
        store_name='acme',
        item_id=ITEM,
        images_3_4=(
            wb.MeasuredSlotImage(
                url=PORTRAIT['url'], width=None, height=None, slot_index=1
            ),
        ),
        empty_slot_count=4,
        reloaded=True,
    )
    res_strict = verify_sucai_readback(
        snap_pending,
        expected_item_id=ITEM,
        expected_images=expected,
        expected_empty_slot_count=4,
    )
    assert res_strict.matched is False
    assert res_strict.reason is ReadbackMismatchReason.NON_3_4_RATIO

    res_pending = verify_sucai_readback(
        snap_pending,
        expected_item_id=ITEM,
        expected_images=expected,
        expected_empty_slot_count=4,
        allow_pending_dimensions=True,
    )
    assert res_pending.matched is False
    assert res_pending.reason is ReadbackMismatchReason.DIMENSIONS_PENDING

    snap_wrong_no_dims = wb.QianniuItemSnapshot(
        store_name='acme',
        item_id=ITEM,
        images_3_4=(
            wb.MeasuredSlotImage(
                url='https://img.alicdn.com/imgextra/wrong.jpg',
                width=None,
                height=None,
                slot_index=1,
            ),
        ),
        empty_slot_count=4,
        reloaded=True,
    )
    res_wrong = verify_sucai_readback(
        snap_wrong_no_dims,
        expected_item_id=ITEM,
        expected_images=expected,
        expected_empty_slot_count=4,
        allow_pending_dimensions=True,
    )
    assert res_wrong.matched is False
    assert res_wrong.reason is ReadbackMismatchReason.WRONG_IMAGE

    snap_mixed_ratio = wb.QianniuItemSnapshot(
        store_name='acme',
        item_id=ITEM,
        images_3_4=(
            wb.MeasuredSlotImage(
                url=PORTRAIT['url'], width=None, height=None, slot_index=1
            ),
            wb.MeasuredSlotImage(
                url='https://img.alicdn.com/imgextra/sq.jpg',
                width=240,
                height=240,
                slot_index=2,
            ),
        ),
        empty_slot_count=3,
        reloaded=True,
    )
    res_mixed = verify_sucai_readback(
        snap_mixed_ratio,
        expected_item_id=ITEM,
        expected_images=(
            *expected,
            wb.MeasuredSlotImage(
                url='https://img.alicdn.com/imgextra/sq.jpg', slot_index=2
            ),
        ),
        expected_empty_slot_count=3,
        allow_pending_dimensions=True,
    )
    assert res_mixed.matched is False
    assert res_mixed.reason is ReadbackMismatchReason.NON_3_4_RATIO


async def test_writeback_replaces_cdn_broken_portrait_slot(tmp_path, monkeypatch):
    """A slot whose CDN image is confirmed 404 must be writable, not 'occupied'."""
    path = tmp_path / 'cover.jpg'
    path.write_bytes(b'fixture image bytes')
    ok1 = '//img.alicdn.com/imgextra/ok1.jpg'
    ok5 = '//img.alicdn.com/imgextra/ok5.jpg'
    broken = {2: '//img.alicdn.com/imgextra/broken2.jpg'}
    baseline = [
        {'url': ok1, 'pix': '750x1000'},
        {'url': broken[2]},
        {'url': '//img.alicdn.com/imgextra/ok3.jpg', 'pix': '750x1000'},
        {'url': '//img.alicdn.com/imgextra/ok4.jpg', 'pix': '750x1000'},
        {'url': ok5, 'pix': '750x1000'},
    ]
    published = {'done': False}

    def respond(request):
        if request.url.host == 'stream-upload.taobao.com':
            return httpx.Response(200, json=UPLOAD)
        outer = json.loads(parse_qs(request.content.decode())['data'][0])
        if 'action=submit' in outer['url']:
            published['done'] = True
            return envelope({'success': True})
        slots = list(baseline)
        if published['done']:
            slots[1] = {'url': PORTRAIT['url'], 'pix': '1440x1920'}
        return envelope({
            'success': True,
            'data': {
                'table': {
                    'dataSource': [
                        {
                            'itemId': ITEM,
                            'images': {'value': SQUARE},
                            'threeToFourImages': {'value': slots},
                        }
                    ]
                }
            },
        })

    async def cookies():
        return COOKIES

    async def fake_broken(url, *, client):
        # The broken-url probe normalizes to https: before comparing.
        return url.replace('https:', '') in broken.values()

    monkeypatch.setattr(qnt, 'check_portrait_url_broken', fake_broken)

    live_urls = {
        1: ok1,
        3: '//img.alicdn.com/imgextra/ok3.jpg',
        4: '//img.alicdn.com/imgextra/ok4.jpg',
        5: ok5,
    }
    recorded = tuple(
        SlotOccupancyEntry(
            slot_index=i,
            occupied=i != 2,
            url=('https:' + live_urls[i]) if i != 2 else '',
            width=750 if i != 2 else None,
            height=1000 if i != 2 else None,
        )
        for i in range(1, 6)
    )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond)
    ) as client:
        transport = qn.HttpQianniuWritebackTransport(cookies, client=client)
        contract = wb.WritebackContract(http_transport=transport)
        req = wb.WritebackRequest(
            'store-1',
            'acme',
            ITEM,
            'cand-2',
            str(path),
            ItemStateSnapshot(
                status=WorkbenchItemStatus.PENDING_WRITEBACK,
                human_decision=HumanDecision.APPROVE,
            ),
            slot_targets=(wb.WritebackSlotTarget(2, 'cand-2', str(path)),),
            recorded_slot_occupancy=recorded,
        )
        outcome = await wb.execute_writeback(req, contract)

    # The broken slot is replaced, the whole write succeeds — no ITEM_MISMATCH.
    assert outcome.gate is None or outcome.gate.code is not (
        wb.WritebackGateCode.ITEM_MISMATCH
    )
    assert outcome.item_status is WorkbenchItemStatus.DONE
    assert outcome.writeback_status is wb.WritebackStatus.DONE


async def test_writeback_still_protects_valid_occupied_slot(tmp_path, monkeypatch):
    """A slot with a live (HTTP 200) image is occupied and must not be written."""
    path = tmp_path / 'cover.jpg'
    path.write_bytes(b'fixture image bytes')
    live2 = '//img.alicdn.com/imgextra/live2.jpg'
    baseline = [
        {'url': '//img.alicdn.com/imgextra/slot1.jpg', 'pix': '750x1000'},
        {'url': live2, 'pix': '750x1000'},
        {'url': ''},
        {'url': ''},
        {'url': ''},
    ]

    def respond(request):
        if request.url.host == 'stream-upload.taobao.com':
            return httpx.Response(200, json=UPLOAD)
        outer = json.loads(parse_qs(request.content.decode())['data'][0])
        if 'action=submit' in outer['url']:
            return envelope({'success': True})
        return envelope({
            'success': True,
            'data': {
                'table': {
                    'dataSource': [
                        {
                            'itemId': ITEM,
                            'images': {'value': SQUARE},
                            'threeToFourImages': {'value': baseline},
                        }
                    ]
                }
            },
        })

    async def cookies():
        return COOKIES

    async def fake_broken(url, *, client):
        return False  # every image is alive

    monkeypatch.setattr(qnt, 'check_portrait_url_broken', fake_broken)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond)
    ) as client:
        transport = qn.HttpQianniuWritebackTransport(cookies, client=client)
        contract = wb.WritebackContract(http_transport=transport)
        req = wb.WritebackRequest(
            'store-1',
            'acme',
            ITEM,
            'cand-2',
            str(path),
            ItemStateSnapshot(
                status=WorkbenchItemStatus.PENDING_WRITEBACK,
                human_decision=HumanDecision.APPROVE,
            ),
            slot_targets=(wb.WritebackSlotTarget(2, 'cand-2', str(path)),),
        )
        outcome = await wb.execute_writeback(req, contract)

    # A still-valid occupied slot is refused before any upload happens.
    assert outcome.gate is not None
    assert outcome.gate.code is wb.WritebackGateCode.ITEM_MISMATCH
    assert outcome.writeback_status is wb.WritebackStatus.PENDING_WRITEBACK
