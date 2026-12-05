"""Single-attempt client for the Qianniu H5 MTOP protocol."""

from collections.abc import Mapping, MutableMapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
import hashlib
import json
import re
import sys
import time
from typing import Any
from urllib.parse import quote, urlencode

import httpx

from app.main_3_4.x5sec import find_punish_url

BASE_URL = 'https://h5api.m.taobao.com/h5'
APP_KEY = '12574478'
ORIGIN = 'https://myseller.taobao.com'
SESSION_NAMES = ('_m_h5_tk', '_m_h5_tk_enc', 'cookie2')
_CHROME_MAJOR = '158'
_CHROME_UA_VERSION = '158.0.0.0'


def browser_client_headers(platform: str | None = None) -> dict[str, str]:
    """Return consistent browser client hints matching the host platform."""
    target = sys.platform if platform is None else platform
    if target == 'darwin':
        ua_os = 'Macintosh; Intel Mac OS X 10_15_7'
        ch_platform = '"macOS"'
    elif target.startswith('linux'):
        ua_os = 'X11; Linux x86_64'
        ch_platform = '"Linux"'
    else:
        ua_os = 'Windows NT 10.0; Win64; x64'
        ch_platform = '"Windows"'
    return {
        'Accept-Language': 'zh-CN,zh;q=0.9',
        'User-Agent': (
            f'Mozilla/5.0 ({ua_os}) AppleWebKit/537.36 '
            f'(KHTML, like Gecko) Chrome/{_CHROME_UA_VERSION} Safari/537.36'
        ),
        'sec-ch-ua': f'"Chromium";v="{_CHROME_MAJOR}", "Not/A)Brand";v="8"',
        'sec-ch-ua-mobile': '?0',
        'sec-ch-ua-platform': ch_platform,
        'Sec-Fetch-Dest': 'empty',
        'Sec-Fetch-Mode': 'cors',
        'Sec-Fetch-Site': 'same-site',
    }


def _valid_cookie_pair(name: object, value: object) -> bool:
    if not isinstance(name, str) or not isinstance(value, str):
        return False
    if not name or not value or name != name.strip():
        return False
    if any(ch in name for ch in ('=', ';', '\r', '\n', '\x00')):
        return False
    return not any(ch in value for ch in (';', '\r', '\n', '\x00'))


def format_cookie_header(
    cookies: Mapping[str, str], *, required: Sequence[str] = ()
) -> str:
    """Serialize sanitized cookie pairs deterministically with required keys first."""
    parts: list[str] = []
    seen: set[str] = set()
    for name in required:
        val = cookies.get(name)
        if _valid_cookie_pair(name, val):
            parts.append(f'{name}={val}')
            seen.add(name)
    for name in sorted(cookies):
        if name in seen:
            continue
        val = cookies[name]
        if _valid_cookie_pair(name, val):
            parts.append(f'{name}={val}')
            seen.add(name)
    return '; '.join(parts)


class MtopErrorKind(StrEnum):
    NETWORK_ERROR = 'network_error'
    API_ERROR = 'api_error'
    PARSE_ERROR = 'parse_error'
    MISSING_SESSION_COOKIE = 'missing_session_cookie'
    TOKEN_EXPIRED = 'token_expired'
    SESSION_EXPIRED = 'session_expired'
    HUMAN_REQUIRED = 'human_required'


@dataclass(frozen=True)
class MtopResponse:
    ret: tuple[str, ...] = ()
    data: dict[str, Any] = field(default_factory=dict)
    error_kind: MtopErrorKind | None = None
    error: str = ''
    punish_url: str | None = None

    @property
    def ok(self) -> bool:
        return self.error_kind is None


def serialize_mtop_data(data: Mapping[str, Any]) -> str:
    return json.dumps(
        dict(data), ensure_ascii=False, separators=(',', ':'), allow_nan=False
    )


def compute_mtop_sign(token: str, t_ms: int, app_key: str, data: str) -> str:
    return hashlib.md5(
        f'{token}&{t_ms}&{app_key}&{data}'.encode(), usedforsecurity=False
    ).hexdigest()


def parse_jsonp_or_json(raw: str) -> Any:
    match = re.fullmatch(r'[\w.$]+\s*\((.*)\)\s*;?', raw.strip(), re.DOTALL)
    return json.loads(match[1] if match else raw)


def response_block(
    status: int, location: str, payload: object
) -> MtopErrorKind | None:
    body = payload if isinstance(payload, dict) else {}
    data = body.get('data')
    url = str(data.get('url', '')) if isinstance(data, dict) else ''
    text = ' '.join((
        location,
        url,
        str(body.get('url', '')),
        str(body.get('ret', '')),
        str(body.get('message', '')),
    )).lower()
    if (
        status in (403, 419, 420, 429)
        or any(body.get(k) for k in ('rgv587_flag', 'CHECKJS_FLAG'))
        or any(
            k in text
            for k in (
                'user_validate',
                'rgv587',
                'anti_creep',
                'captcha',
                'punish',
                '安全验证',
                '验证码',
            )
        )
    ):
        return MtopErrorKind.HUMAN_REQUIRED
    if any(
        k in text for k in ('token_exoired', 'token_expired', 'token_empty')
    ):
        return MtopErrorKind.TOKEN_EXPIRED
    if status == 401 or any(
        k in text
        for k in (
            'session_expired',
            'sid_invalid',
            'need_login',
            'illegal_access',
            'auth_reject',
            'login.taobao.com',
            'loginmyseller.taobao.com',
            '请登录',
        )
    ):
        return MtopErrorKind.SESSION_EXPIRED
    return None


def extract_punish_url(
    location: str,
    payload: object,
    raw: str = '',
    *,
    origin: str = BASE_URL,
) -> str | None:
    body = payload if isinstance(payload, dict) else {}
    data = body.get('data')
    candidates: list[str] = [location]
    if isinstance(data, dict) and data.get('url'):
        candidates.append(str(data.get('url')))
    if body.get('url'):
        candidates.append(str(body.get('url')))
    if raw:
        candidates.append(raw)
    for item in candidates:
        found = find_punish_url(item, origin=origin)
        if found:
            return found
    return None


def classify_mtop_response(response: httpx.Response) -> MtopResponse:
    try:
        body = response.json()
    except ValueError:
        body = None
    location = response.headers.get('location', '')
    kind = response_block(response.status_code, location, body)
    punish_url = extract_punish_url(
        location, body, response.text, origin=BASE_URL
    )
    if kind is None and punish_url:
        kind = MtopErrorKind.HUMAN_REQUIRED
    if kind is not None:
        return MtopResponse(
            error_kind=kind,
            error=kind.value,
            punish_url=punish_url
            if kind is MtopErrorKind.HUMAN_REQUIRED
            else None,
        )
    if not response.is_success:
        return MtopResponse(
            error_kind=(
                MtopErrorKind.NETWORK_ERROR
                if response.is_server_error
                else MtopErrorKind.API_ERROR
            ),
            error=f'HTTP {response.status_code}',
        )
    ret = body.get('ret') if isinstance(body, dict) else None
    if (
        not isinstance(ret, list)
        or not ret
        or not all(isinstance(entry, str) for entry in ret)
    ):
        return MtopResponse(
            error_kind=MtopErrorKind.PARSE_ERROR,
            error='MTOP ret missing or malformed',
        )
    if not all(entry.partition('::')[0] == 'SUCCESS' for entry in ret):
        code = ret[0].partition('::')[0]
        safe_code = (
            code if re.fullmatch(r'[A-Z0-9_]{1,80}', code) else 'unknown'
        )
        return MtopResponse(
            error_kind=MtopErrorKind.API_ERROR,
            error=f'MTOP returned {safe_code}',
        )
    data = body.get('data')
    if not isinstance(data, dict):
        return MtopResponse(
            error_kind=MtopErrorKind.PARSE_ERROR,
            error='MTOP data missing or malformed',
        )
    return MtopResponse(ret=tuple(ret), data=data)


async def call_mtop(
    api: str,
    version: str,
    data_dict: Mapping[str, Any],
    session_cookies: Mapping[str, str],
    *,
    client: httpx.AsyncClient | None = None,
    t_ms: int | None = None,
) -> MtopResponse:
    if not re.fullmatch(r'[a-z0-9]+(?:\.[a-z0-9]+)+', api) or not re.fullmatch(
        r'[0-9]+\.[0-9]+', version
    ):
        raise ValueError('Invalid MTOP API or version')
    missing = [name for name in SESSION_NAMES if not session_cookies.get(name)]
    token = session_cookies.get('_m_h5_tk', '').partition('_')[0]
    if missing or not token:
        return MtopResponse(
            error_kind=MtopErrorKind.MISSING_SESSION_COOKIE,
            error='Log into the bound Qianniu store and refresh its session',
        )
    stamp = time.time_ns() // 1_000_000 if t_ms is None else t_ms
    data = serialize_mtop_data(data_dict)
    content = urlencode({'data': data}, quote_via=quote)
    url = f'{BASE_URL}/{api}/{version}/'

    def _build_req(
        cookies: Mapping[str, str], ts: int
    ) -> tuple[dict[str, str], dict[str, str]]:
        tok = cookies.get('_m_h5_tk', '').partition('_')[0]
        params = {
            'jsv': '2.6.1',
            'appKey': APP_KEY,
            't': str(ts),
            'sign': compute_mtop_sign(tok, ts, APP_KEY, data),
            'api': api,
            'v': version,
            'ttid': '11320@taobao_WEB_9.9.99',
            'type': 'originaljson',
            'dataType': 'json',
        }
        headers = {
            'Accept': 'application/json',
            'Origin': ORIGIN,
            'Referer': f'{ORIGIN}/home.htm/SellManage/all_sucai?current=1&pageSize=20',
            'Content-Type': 'application/x-www-form-urlencoded',
            **browser_client_headers(),
            'Cookie': format_cookie_header(cookies, required=SESSION_NAMES),
        }
        return params, headers

    params, headers = _build_req(session_cookies, stamp)
    try:
        async with httpx.AsyncClient(trust_env=False) as default_client:
            http = client or default_client
            response = await http.post(
                url,
                params=params,
                headers=headers,
                content=content,
                follow_redirects=False,
                timeout=15,
            )
            classified = classify_mtop_response(response)
            new_tk = response.cookies.get('_m_h5_tk')
            new_enc = response.cookies.get('_m_h5_tk_enc')
            if (
                classified.error_kind is MtopErrorKind.TOKEN_EXPIRED
                and new_tk
                and new_enc
                and new_tk != session_cookies.get('_m_h5_tk')
                and new_tk.partition('_')[0]
            ):
                if isinstance(session_cookies, dict):
                    session_cookies['_m_h5_tk'] = new_tk
                    session_cookies['_m_h5_tk_enc'] = new_enc
                    refreshed: Mapping[str, str] = session_cookies
                else:
                    refreshed = {
                        **session_cookies,
                        '_m_h5_tk': new_tk,
                        '_m_h5_tk_enc': new_enc,
                    }
                retry_stamp = (
                    time.time_ns() // 1_000_000 if t_ms is None else t_ms
                )
                retry_params, retry_headers = _build_req(refreshed, retry_stamp)
                response = await http.post(
                    url,
                    params=retry_params,
                    headers=retry_headers,
                    content=content,
                    follow_redirects=False,
                    timeout=15,
                )
                classified = classify_mtop_response(response)
    except (httpx.HTTPError, OSError) as exc:
        return MtopResponse(
            error_kind=MtopErrorKind.NETWORK_ERROR,
            error=f'MTOP network failure ({type(exc).__name__})',
        )
    return classified


async def bootstrap_mtop_tokens(
    session_cookies: MutableMapping[str, str],
    *,
    client: httpx.AsyncClient | None = None,
    t_ms: int | None = None,
) -> MtopResponse:
    """Request a fresh ``_m_h5_tk`` pair when a login cookie already exists."""
    cookie2 = session_cookies.get('cookie2')
    if not _valid_cookie_pair('cookie2', cookie2):
        return MtopResponse(
            error_kind=MtopErrorKind.MISSING_SESSION_COOKIE,
            error='Log into the bound Qianniu store and refresh its session',
        )
    if (
        session_cookies.get('_m_h5_tk', '').partition('_')[0]
        and session_cookies.get('_m_h5_tk_enc')
    ):
        return MtopResponse()
    stamp = time.time_ns() // 1_000_000 if t_ms is None else t_ms
    probe = serialize_mtop_data({
        'url': '/taobao/manager/async.htm?optType=queryTabNum',
        'jsonBody': serialize_mtop_data({'tab': 'all_sucai'}),
    })
    params = {
        'jsv': '2.6.1',
        'appKey': APP_KEY,
        't': str(stamp),
        'api': 'mtop.taobao.sell.pc.manage.async',
        'v': '1.0',
        'ttid': '11320@taobao_WEB_9.9.99',
        'type': 'originaljson',
        'dataType': 'json',
        'data': probe,
    }
    headers = {
        'Accept': 'application/json',
        'Origin': ORIGIN,
        'Referer': (
            f'{ORIGIN}/home.htm/SellManage/all_sucai?current=1&pageSize=20'
        ),
        **browser_client_headers(),
        'Cookie': format_cookie_header(session_cookies, required=('cookie2',)),
    }
    try:
        async with httpx.AsyncClient(trust_env=False) as default_client:
            http = client or default_client
            response = await http.get(
                f'{BASE_URL}/mtop.taobao.sell.pc.manage.async/1.0/',
                params=params,
                headers=headers,
                follow_redirects=False,
                timeout=15,
            )
    except (httpx.HTTPError, OSError) as exc:
        return MtopResponse(
            error_kind=MtopErrorKind.NETWORK_ERROR,
            error=f'MTOP network failure ({type(exc).__name__})',
        )
    new_tk = response.cookies.get('_m_h5_tk')
    new_enc = response.cookies.get('_m_h5_tk_enc')
    if (
        _valid_cookie_pair('_m_h5_tk', new_tk)
        and _valid_cookie_pair('_m_h5_tk_enc', new_enc)
        and new_tk.partition('_')[0]
    ):
        session_cookies['_m_h5_tk'] = new_tk
        session_cookies['_m_h5_tk_enc'] = new_enc
    return classify_mtop_response(response)
