"""Unit tests for the collection-facing MTOP outcome vocabulary."""

import httpx
import pytest

from app.taobao_collect import mtop_client
from app.taobao_collect.mtop_client import (
    API_ERROR,
    HUMAN_REQUIRED,
    NETWORK_ERROR,
    OK,
    TOKEN_EXPIRED,
    call,
)

pytestmark = pytest.mark.unit

COOKIES = {
    '_m_h5_tk': 'demo_9999999999999',
    '_m_h5_tk_enc': 'fixture',
    'cookie2': 'fixture',
}
SUCCESS = {'ret': ['SUCCESS::调用成功'], 'data': {'items': [1, 2]}}


def _client(respond):
    return httpx.AsyncClient(transport=httpx.MockTransport(respond))


def _json(payload, status=200):
    return lambda request: httpx.Response(status, json=payload)


@pytest.mark.asyncio
async def test_success_exposes_data_and_ret():
    async with _client(_json(SUCCESS)) as client:
        result = await call('mtop.example', '1.0', {}, COOKIES, client=client)
    assert result.ok
    assert result.kind == OK
    assert result.data == {'items': [1, 2]}
    assert result.ret == ('SUCCESS::调用成功',)
    assert result.error is None


@pytest.mark.parametrize(
    'url', ['https://x.example/punish?x=1', 'https://x.example/captcha']
)
@pytest.mark.asyncio
async def test_human_required_covers_punish_and_captcha(url):
    payload = {'ret': ['FAIL_SYS_USER_VALIDATE'], 'data': {'url': url}}
    async with _client(_json(payload)) as client:
        result = await call('mtop.example', '1.0', {}, COOKIES, client=client)
    assert result.ok is False
    assert result.kind == HUMAN_REQUIRED
    assert result.data is None
    assert result.error == 'human_required'


@pytest.mark.parametrize(
    'ret',
    [
        'FAIL_SYS_TOKEN_EXOIRED::令牌过期',
        'FAIL_SYS_TOKEN_EMPTY::令牌为空',
    ],
)
@pytest.mark.asyncio
async def test_token_expiry_variants(ret):
    async with _client(_json({'ret': [ret], 'data': {}})) as client:
        result = await call('mtop.example', '1.0', {}, COOKIES, client=client)
    assert result.ok is False
    assert result.kind == TOKEN_EXPIRED
    assert result.data is None


@pytest.mark.asyncio
async def test_network_failure_is_network_error():
    def respond(request):
        raise httpx.ReadTimeout('fixture private transport details')

    async with _client(respond) as client:
        result = await call('mtop.example', '1.0', {}, COOKIES, client=client)
    assert result.ok is False
    assert result.kind == NETWORK_ERROR
    assert 'private' not in (result.error or '')


@pytest.mark.asyncio
async def test_transport_only_kind_collapses_to_api_error():
    async with _client(_json(SUCCESS)) as client:
        result = await call('mtop.example', '1.0', {}, {}, client=client)
    assert result.ok is False
    assert result.kind == API_ERROR


@pytest.mark.asyncio
async def test_unexpected_exception_never_reaches_caller(monkeypatch):
    async def boom(*args, **kwargs):
        raise RuntimeError('secret session blob')

    monkeypatch.setattr(mtop_client, 'call_mtop', boom)
    result = await call('mtop.example', '1.0', {}, COOKIES)
    assert result.ok is False
    assert result.kind == API_ERROR
    assert 'RuntimeError' in (result.error or '')
    assert 'secret' not in (result.error or '')


@pytest.mark.parametrize(
    ('status', 'payload', 'expected'),
    [
        (200, SUCCESS, OK),
        (200, {'ret': ['FAIL_SYS_TOKEN_EXOIRED::x']}, TOKEN_EXPIRED),
        (200, {'ret': ['FAIL_NOT_SUCCESS']}, API_ERROR),
        (503, SUCCESS, NETWORK_ERROR),
        (200, {}, API_ERROR),
    ],
)
@pytest.mark.asyncio
async def test_ok_agrees_with_kind(status, payload, expected):
    async with _client(_json(payload, status)) as client:
        result = await call('mtop.example', '1.0', {}, COOKIES, client=client)
    assert result.kind == expected
    assert result.ok is (result.kind == OK)
