import httpx
import pytest

from app.main_3_4.http_mtop import (
    MtopErrorKind,
    browser_client_headers,
    call_mtop,
)

pytestmark = pytest.mark.unit
COOKIES = {
    '_m_h5_tk': 'demo_9999999999999',
    '_m_h5_tk_enc': 'fixture',
    'cookie2': 'fixture',
}


async def test_signed_request_uses_token_prefix_and_exact_form_data():
    def respond(request):
        assert request.url.host == 'h5api.m.taobao.com'
        assert request.url.params['sign'] == '5cc531ff4c3dbaa32a9bebdf5651890a'
        assert request.content == b'data=%7B%7D'
        return httpx.Response(
            200, json={'ret': ['SUCCESS::调用成功'], 'data': {}}
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond)
    ) as client:
        response = await call_mtop(
            'mtop.example',
            '1.0',
            {},
            COOKIES,
            client=client,
            t_ms=1700000000000,
        )
    assert response.ret == ('SUCCESS::调用成功',)
    assert response.ok


@pytest.mark.parametrize(
    ('status', 'ret', 'kind'),
    [
        (
            200,
            ['FAIL_SYS_TOKEN_EXOIRED::令牌过期'],
            MtopErrorKind.TOKEN_EXPIRED,
        ),
        (
            200,
            ['FAIL_SYS_SESSION_EXPIRED::Session过期'],
            MtopErrorKind.SESSION_EXPIRED,
        ),
        (
            200,
            ['FAIL_SYS_USER_VALIDATE', 'RGV587_ERROR::SM'],
            MtopErrorKind.HUMAN_REQUIRED,
        ),
        (200, ['FAIL_NOT_SUCCESS'], MtopErrorKind.API_ERROR),
        (503, ['SUCCESS::调用成功'], MtopErrorKind.NETWORK_ERROR),
        (403, [], MtopErrorKind.HUMAN_REQUIRED),
        (200, [], MtopErrorKind.PARSE_ERROR),
    ],
)
async def test_failed_response_is_classified_without_retry(status, ret, kind):
    attempts = 0

    def respond(request):
        nonlocal attempts
        attempts += 1
        return httpx.Response(status, json={'ret': ret, 'data': {}})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond)
    ) as client:
        response = await call_mtop(
            'mtop.example', '1.0', {}, COOKIES, client=client
        )
    assert not response.ok
    assert response.error_kind is kind
    assert attempts == 1


async def test_network_exception_is_classified_without_returning_exception_text():
    def respond(request):
        raise httpx.ReadTimeout('fixture private transport details')

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond)
    ) as client:
        response = await call_mtop(
            'mtop.example', '1.0', {}, COOKIES, client=client
        )
    assert response.error_kind is MtopErrorKind.NETWORK_ERROR
    assert 'private' not in response.error


async def test_call_mtop_sends_browser_headers_and_all_valid_cookies():
    seen_headers = {}

    def respond(request):
        seen_headers.update(dict(request.headers))
        return httpx.Response(
            200, json={'ret': ['SUCCESS::调用成功'], 'data': {}}
        )

    full_cookies = {
        **COOKIES,
        'sgcookie': 'sg-demo',
        'unb': '10001',
        '_tb_token_': 'tb-demo',
    }
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond)
    ) as client:
        response = await call_mtop(
            'mtop.example',
            '1.0',
            {},
            full_cookies,
            client=client,
            t_ms=1700000000000,
        )
    assert response.ok
    assert seen_headers['accept-language']
    assert 'Chrome/' in seen_headers['user-agent']
    assert 'Chromium' in seen_headers['sec-ch-ua']
    assert seen_headers['sec-ch-ua-mobile'] == '?0'
    assert seen_headers['sec-ch-ua-platform'] in {
        '"Windows"',
        '"macOS"',
        '"Linux"',
    }
    assert seen_headers['sec-fetch-dest'] == 'empty'
    assert seen_headers['sec-fetch-mode'] == 'cors'
    assert seen_headers['sec-fetch-site'] == 'same-site'
    cookie_hdr = seen_headers['cookie']
    for key, val in full_cookies.items():
        assert f'{key}={val}' in cookie_hdr


def test_browser_client_headers_matches_platform():
    win = browser_client_headers('win32')
    mac = browser_client_headers('darwin')
    linux = browser_client_headers('linux')
    assert win['sec-ch-ua-platform'] == '"Windows"'
    assert 'Windows NT' in win['User-Agent']
    assert mac['sec-ch-ua-platform'] == '"macOS"'
    assert 'Macintosh' in mac['User-Agent']
    assert linux['sec-ch-ua-platform'] == '"Linux"'
    assert 'Linux x86_64' in linux['User-Agent']
