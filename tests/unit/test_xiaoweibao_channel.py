"""Offline unit tests for the xiaoweibao Top (xwb) vendor relay channel."""

from __future__ import annotations

import base64
import json

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
import httpx
import pytest

from app.taobao_publish import xiaoweibao_channel as xwb
from app.taobao_publish.payload_dto import GoodsState

pytestmark = pytest.mark.unit


def _state(**overrides):
    base = {
        'sourceId': '100000000001',
        'platform': 'taobao',
        'title': '示例纯棉短袖',
        'cateId': '50010850',
        'mainImage': ['https://img.alicdn.com/a.jpg'],
        'saleProp': [
            {
                'pid': '1627207',
                'name': '颜色分类',
                'value': [{'vid': '1', 'text': '白色'}],
            }
        ],
        'sku': [{'skuId': '901', 'price': '36.9', 'store': 10}],
    }
    base.update(overrides)
    return GoodsState.model_validate(base)


def _fake_transport(handler):
    return httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        trust_env=False,
    )


async def test_xwb_count_check_create_and_edit_exact_wire():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        path = request.url.path
        assert path != xwb.BROKEN_TOPPLUS_PATH
        if path == '/api/Top/GetPublishCount':
            return httpx.Response(
                200, json={'code': 200, 'msg': 'ok', 'data': 7}
            )
        if path == '/api/Top/check':
            return httpx.Response(200, json={'code': 200, 'msg': 'ok'})
        if path == '/api/Top/AlibabaItemPublishDistributeSubmit':
            return httpx.Response(
                200, json={'code': 200, 'data': {'itemId': '100000000002'}}
            )
        if path == '/api/TopPro/AlibabaItemEditSubmit':
            return httpx.Response(200, json={'code': 200, 'msg': 'ok'})
        raise AssertionError(f'Unexpected path: {path}')

    async with _fake_transport(handler) as http:
        client = xwb.XiaoweibaoClient(
            'http://c-topapi.xiaoweibao.net', client=http
        )
        count = await client.get_publish_count('acme', is_tmall=False)
        assert count.ok and count.data == 7
        health = await client.check_cookie_health('acme')
        assert health.ok

        created = await client.submit_new_item(
            'acme', {'baseInfo': {'title': 't'}}, is_tmall=True
        )
        assert created.ok and created.item_id == '100000000002'
        assert xwb.UNVERIFIED_BODY_NOTE in created.unverified

        edited = await client.submit_edit_item(
            'acme',
            '100000000002',
            {'baseInfo': {'title': 't2'}},
            is_tmall=False,
        )
        assert edited.ok

    assert [(c.method, c.url.path, dict(c.url.params)) for c in calls] == [
        (
            'GET',
            '/api/Top/GetPublishCount',
            {'name': 'acme', 'isTmall': 'false'},
        ),
        ('GET', '/api/Top/check', {'name': 'acme'}),
        (
            'POST',
            '/api/Top/AlibabaItemPublishDistributeSubmit',
            {'name': 'acme', 'isTmall': 'true'},
        ),
        (
            'POST',
            '/api/TopPro/AlibabaItemEditSubmit',
            {'name': 'acme', 'itemId': '100000000002', 'isTmall': 'false'},
        ),
    ]
    assert 'json=' in calls[2].content.decode('utf-8')
    assert 'json=' in calls[3].content.decode('utf-8')
    assert 'Authorization' not in calls[2].headers


async def test_xwb_str_endpoints_refuse_without_verified_encoder():
    called = []

    def handler(request: httpx.Request) -> httpx.Response:
        called.append(request.url.path)
        return httpx.Response(200, json={'code': 200})

    async with _fake_transport(handler) as http:
        client = xwb.XiaoweibaoClient(client=http)
        results = [
            await client.upload_picture({'id': 1}, 'a.jpg', b'bytes'),
            await client.delete_item({'itemId': '100000000001'}),
            await client.get_item_id({'itemId': '100000000001'}),
            await client.get_item_id({'itemId': '100000000001'}, pro=True),
            await client.get_publish_props({'catId': '50010850'}),
        ]

    assert called == []
    for res in results:
        assert res.ok is False
        assert res.message == xwb.UNVERIFIED_STR_NOTE
        assert xwb.UNVERIFIED_STR_NOTE in res.unverified


async def test_xwb_str_endpoints_send_exact_shape_with_explicit_encoder():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={'code': 200, 'data': {}})

    key = b'0123456789abcdef'
    iv = b'fedcba9876543210'
    encoder = xwb.make_aes_cbc_str_encoder(key, iv)

    async with _fake_transport(handler) as http:
        client = xwb.XiaoweibaoClient(str_encoder=encoder, client=http)
        up = await client.upload_picture({'a': 1}, 'pic.jpg', b'IMGDATA')
        dl = await client.delete_item({'itemId': '100000000001'})
        gi1 = await client.get_item_id({'itemId': '100000000001'}, pro=False)
        gi2 = await client.get_item_id({'itemId': '100000000001'}, pro=True)
        gp = await client.get_publish_props({'catId': '50010850'})

    assert all(res.ok for res in (up, dl, gi1, gi2, gp))
    assert [(c.method, c.url.path) for c in calls] == [
        ('POST', '/api/TopPro/TaobaoPictureUpload'),
        ('POST', '/api/Top/TaobaoItemdelete'),
        ('GET', '/api/Top/GetItemId'),
        ('GET', '/api/TopPro/GetItemId'),
        ('POST', '/api/Top/AlibabaItemPublishPropsDistributeGet'),
    ]
    assert 'str' in calls[0].url.params
    assert b'name="imageFile"; filename="pic.jpg"' in calls[0].content
    assert 'str' in calls[1].url.params
    assert 'str' in calls[2].url.params
    assert 'str' in calls[3].url.params
    assert calls[4].content.decode('utf-8').startswith('str=')

    # Verify AES-CBC/PKCS7 base64 encoding round-trips cleanly.
    raw = base64.b64decode(calls[1].url.params['str'])
    dec = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
    padded = dec.update(raw) + dec.finalize()
    unpadder = padding.PKCS7(128).unpadder()
    plain = (unpadder.update(padded) + unpadder.finalize()).decode('utf-8')
    assert json.loads(plain) == {'itemId': '100000000001'}


async def test_xwb_channel_dry_run_and_live_preflight():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((
            request.method,
            request.url.path,
            dict(request.url.params),
        ))
        if request.url.path == '/api/Top/GetPublishCount':
            return httpx.Response(200, json={'code': 200, 'data': 3})
        return httpx.Response(
            200, json={'code': 200, 'data': {'itemId': '100000000002'}}
        )

    async with _fake_transport(handler) as http:
        client = xwb.XiaoweibaoClient(client=http)
        channel = xwb.XiaoweibaoChannel(client, store_name='acme')

        dry = channel.dry_run_publish(_state(), target_platform='tmall')
        assert dry.status == 'draft'
        assert calls == []
        req = dry.payload['dry_run_request']
        assert req['preflight'] == {
            'method': 'GET',
            'url': 'http://c-topapi.xiaoweibao.net/api/Top/GetPublishCount',
            'params': {'name': 'acme', 'isTmall': 'true'},
        }
        assert req['submit']['method'] == 'POST'
        assert req['submit']['url'] == (
            'http://c-topapi.xiaoweibao.net/api/Top/AlibabaItemPublishDistributeSubmit'
        )
        assert req['submit']['params'] == {'name': 'acme', 'isTmall': 'true'}
        assert 'json' in req['submit']['form']
        assert xwb.UNVERIFIED_BODY_NOTE in dry.unsupported
        assert xwb.UNVERIFIED_STR_NOTE in dry.unsupported

        live = await channel.execute_publish(
            None, _state(), target_platform='tmall'
        )
        assert live.status == 'awaiting_verification'
        assert live.item_new_id == '100000000002'
        assert xwb.UNVERIFIED_BODY_NOTE in live.unsupported
        assert calls == [
            (
                'GET',
                '/api/Top/GetPublishCount',
                {'name': 'acme', 'isTmall': 'true'},
            ),
            (
                'POST',
                '/api/Top/AlibabaItemPublishDistributeSubmit',
                {'name': 'acme', 'isTmall': 'true'},
            ),
        ]


def test_load_str_encoder_from_file_roundtrip(tmp_path):
    key_file = tmp_path / 'str_key.local'
    key_file.write_text('key=0123456789abcdef\niv=fedcba9876543210\n')
    encoder = xwb.load_str_encoder_from_file(str(key_file))
    assert encoder is not None
    payload = {'name': 'acme'}
    cipher = base64.b64decode(encoder(payload))
    assert len(cipher) % 16 == 0
    decryptor = Cipher(
        algorithms.AES(b'0123456789abcdef'),
        modes.CBC(b'fedcba9876543210'),
    ).decryptor()
    plain = decryptor.update(cipher) + decryptor.finalize()
    unpadder = padding.PKCS7(128).unpadder()
    body = unpadder.update(plain) + unpadder.finalize()
    assert json.loads(body) == payload


def test_load_str_encoder_from_file_hex_key_and_default_iv(tmp_path):
    key_file = tmp_path / 'str_key.local'
    key_file.write_text('key=' + 'ab' * 16 + '\n')
    encoder = xwb.load_str_encoder_from_file(str(key_file))
    assert encoder is not None
    cipher = base64.b64decode(encoder('x'))
    decryptor = Cipher(
        algorithms.AES(bytes.fromhex('ab' * 16)), modes.CBC(b'\x00' * 16)
    ).decryptor()
    plain = decryptor.update(cipher) + decryptor.finalize()
    unpadder = padding.PKCS7(128).unpadder()
    assert unpadder.update(plain) + unpadder.finalize() == b'x'


def test_load_str_encoder_from_file_absent_or_bad(tmp_path):
    missing = tmp_path / 'nope.local'
    assert xwb.load_str_encoder_from_file(str(missing)) is None
    bad = tmp_path / 'bad.local'
    bad.write_text('key=short\n')
    assert xwb.load_str_encoder_from_file(str(bad)) is None
    bad_iv = tmp_path / 'bad_iv.local'
    bad_iv.write_text('key=0123456789abcdef\niv=zz\n')
    assert xwb.load_str_encoder_from_file(str(bad_iv)) is None


def test_from_env_picks_up_str_key_file(tmp_path, monkeypatch):
    key_file = tmp_path / 'str_key.local'
    key_file.write_text('key=0123456789abcdef\n')
    monkeypatch.setenv(xwb.ENV_XWB_STR_KEY_FILE, str(key_file))
    client = xwb.XiaoweibaoClient.from_env()
    assert client.has_str_encoder
    monkeypatch.delenv(xwb.ENV_XWB_STR_KEY_FILE)
    bare = xwb.XiaoweibaoClient.from_env()
    assert not bare.has_str_encoder
