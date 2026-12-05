import httpx
import pytest

from app.main_3_4 import http_mtop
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


async def test_call_mtop_refreshes_expired_token_when_set_cookie_present():
    calls = []

    def respond(request):
        calls.append(request.headers.get('cookie', ''))
        if len(calls) == 1:
            return httpx.Response(
                200,
                headers=[
                    (
                        'set-cookie',
                        '_m_h5_tk=fresh_1700000000000; Domain=.taobao.com; Path=/',
                    ),
                    (
                        'set-cookie',
                        '_m_h5_tk_enc=fresh-enc; Domain=.taobao.com; Path=/',
                    ),
                ],
                json={'ret': ['FAIL_SYS_TOKEN_EXOIRED::令牌过期'], 'data': {}},
            )
        return httpx.Response(
            200,
            json={'ret': ['SUCCESS::调用成功'], 'data': {'ok': True}},
        )

    cookies = dict(COOKIES)
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond)
    ) as client:
        response = await call_mtop(
            'mtop.example',
            '1.0',
            {},
            cookies,
            client=client,
            t_ms=1700000000000,
        )
    assert response.ok
    assert response.data == {'ok': True}
    assert len(calls) == 2
    assert cookies['_m_h5_tk'] == 'fresh_1700000000000'
    assert cookies['_m_h5_tk_enc'] == 'fresh-enc'


PUNISH_PATH = '/h5/_____tmd_____/punish?x5secdata=fixture&step=2'
PUNISH_URL = 'https://h5api.m.taobao.com' + PUNISH_PATH


@pytest.mark.parametrize(
    'wire',
    [
        httpx.Response(302, headers={'location': PUNISH_PATH}),
        httpx.Response(200, json={'data': {'url': PUNISH_PATH}}),
        httpx.Response(200, json={'url': PUNISH_URL}),
        httpx.Response(200, text=f'<iframe src="{PUNISH_URL}"></iframe>'),
    ],
    ids=['location', 'data-url', 'url', 'html'],
)
def test_mtop_challenge_retains_response_url(wire):
    result = http_mtop.classify_mtop_response(wire)
    assert result.error_kind is MtopErrorKind.HUMAN_REQUIRED
    assert result.punish_url == PUNISH_URL
    assert PUNISH_URL not in result.error


async def test_call_mtop_with_missing_token_never_posts():
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _: pytest.fail('Signed calls must not bootstrap')
        )
    ) as client:
        result = await call_mtop(
            'mtop.example', '1.0', {}, {'cookie2': 'fixture'}, client=client
        )
    assert result.error_kind is MtopErrorKind.MISSING_SESSION_COOKIE


@pytest.mark.parametrize('login_cookie', [None, 'bad;value', 'fixture'])
async def test_mtop_bootstrap_sends_only_an_unsigned_read_only_probe(
    login_cookie,
):
    calls = []

    def respond(request):
        calls.append(request)
        assert request.url.host == 'h5api.m.taobao.com'
        assert request.url.path == (
            '/h5/mtop.taobao.sell.pc.manage.async/1.0/'
        )
        assert 'sign' not in request.url.params
        assert request.headers['cookie'] == 'cookie2=fixture'
        data = http_mtop.parse_jsonp_or_json(request.url.params['data'])
        assert 'optType=queryTabNum' in data['url']
        return httpx.Response(
            200,
            headers=[
                ('set-cookie', '_m_h5_tk=fresh_1700000000000; Path=/'),
                ('set-cookie', '_m_h5_tk_enc=fresh-enc; Path=/'),
            ],
            json={'ret': ['FAIL_SYS_TOKEN_EMPTY::令牌为空']},
        )

    cookies = {'cookie2': login_cookie} if login_cookie is not None else {}
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond), follow_redirects=True
    ) as client:
        await http_mtop.bootstrap_mtop_tokens(cookies, client=client)
        await http_mtop.bootstrap_mtop_tokens(cookies, client=client)
    if login_cookie == 'fixture':
        assert len(calls) == 1
        assert cookies == {
            'cookie2': 'fixture',
            '_m_h5_tk': 'fresh_1700000000000',
            '_m_h5_tk_enc': 'fresh-enc',
        }
    else:
        assert not calls
        assert '_m_h5_tk' not in cookies


async def test_mtop_bootstrap_neither_follows_redirects_nor_saves_half_pair():
    calls = []

    def respond(request):
        calls.append(request.url)
        return httpx.Response(
            302,
            headers={
                'location': PUNISH_URL,
                'set-cookie': '_m_h5_tk=fresh_1700000000000; Path=/',
            },
        )

    cookies = {'cookie2': 'fixture'}
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond), follow_redirects=True
    ) as client:
        result = await http_mtop.bootstrap_mtop_tokens(cookies, client=client)
    assert len(calls) == 1
    assert cookies == {'cookie2': 'fixture'}
    assert result.error_kind is MtopErrorKind.HUMAN_REQUIRED
    assert result.punish_url == PUNISH_URL
