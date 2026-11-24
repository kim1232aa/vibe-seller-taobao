"""Single-attempt client for the Qianniu H5 MTOP protocol."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
import hashlib
import json
import re
import time
from typing import Any
from urllib.parse import quote, urlencode

import httpx

BASE_URL = 'https://h5api.m.taobao.com/h5'
APP_KEY = '12574478'
ORIGIN = 'https://myseller.taobao.com'
SESSION_NAMES = ('_m_h5_tk', '_m_h5_tk_enc', 'cookie2')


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


def classify_mtop_response(response: httpx.Response) -> MtopResponse:
    try:
        body = response.json()
    except ValueError:
        body = None
    kind = response_block(
        response.status_code, response.headers.get('location', ''), body
    )
    if kind is not None:
        return MtopResponse(error_kind=kind, error=kind.value)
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
    params = {
        'jsv': '2.6.1',
        'appKey': APP_KEY,
        't': str(stamp),
        'sign': compute_mtop_sign(token, stamp, APP_KEY, data),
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
        'Cookie': '; '.join(
            f'{name}={session_cookies[name]}' for name in SESSION_NAMES
        ),
    }
    try:
        async with httpx.AsyncClient(trust_env=False) as default_client:
            response = await (client or default_client).post(
                f'{BASE_URL}/{api}/{version}/',
                params=params,
                headers=headers,
                content=urlencode({'data': data}, quote_via=quote),
                follow_redirects=False,
                timeout=15,
            )
    except (httpx.HTTPError, OSError) as exc:
        return MtopResponse(
            error_kind=MtopErrorKind.NETWORK_ERROR,
            error=f'MTOP network failure ({type(exc).__name__})',
        )
    return classify_mtop_response(response)
