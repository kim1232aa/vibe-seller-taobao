"""Authenticated read-only dispatch, paced and scrubbed at the boundary."""

import asyncio
from dataclasses import asdict
import time
from typing import Any
from weakref import WeakKeyDictionary

from app.agent_mcp.redact import is_secret_key
from app.open_platform.base import Credentials, GatewayError, Transport
from app.open_platform.douyin import DouyinClient
from app.open_platform.pdd import PddClient
from app.open_platform.read_methods import (
    OTHER_METHODS,
    TOP_METHODS,
    TOP_READ_WARNING,
    top_read_params,
)
from app.open_platform.settings import Platform
from app.open_platform.taobao_top import TaobaoClient
from app.vision import mask_key

_GATES: WeakKeyDictionary = WeakKeyDictionary()


def scrub(value: Any, credentials: Credentials) -> Any:
    secrets = (
        credentials.app_key,
        credentials.app_secret,
        credentials.session,
        credentials.access_token,
    )
    if isinstance(value, str):
        for secret in sorted(filter(None, secrets), key=len, reverse=True):
            value = value.replace(secret, mask_key(secret))
        return value
    if isinstance(value, dict):
        return {
            scrub(key, credentials): (
                mask_key(item)
                if isinstance(item, str)
                and (
                    is_secret_key(key)
                    or key
                    in {
                        'app_key',
                        'session',
                        'session_key',
                        'sign',
                        'client_id',
                    }
                )
                else scrub(item, credentials)
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [scrub(item, credentials) for item in value]
    return value


class CheckedTransport:
    def __init__(self, transport: Transport, platform: str, method: str):
        self.transport = transport
        self.platform = platform
        self.method = method

    async def request(self, method: str, url: str, **kwargs):
        response = await self.transport.request(method, url, **kwargs)
        if not 200 <= response.status_code < 300:
            raise GatewayError(
                self.platform,
                f'开放平台 HTTP {response.status_code}',
                code='http_error',
            )
        try:
            body = response.json()
        except ValueError:
            body = None
        if isinstance(body, dict):
            if isinstance(body.get('error_response'), dict):
                return response
            if self.platform == 'douyin':
                if body.get('code') not in (0, 10000, '0', '10000'):
                    if body.get('code') is not None:
                        return response
                elif 'data' in body:
                    return response
            else:
                node = {
                    'taobao.itemcats.get': 'item_cats_get',
                    'taobao.itemprops.get': 'item_props_get',
                }.get(
                    self.method,
                    self.method.split('.', 1)[1].replace('.', '_'),
                )
                if isinstance(body.get(f'{node}_response'), dict):
                    return response
        raise GatewayError(
            self.platform,
            '开放平台返回结构无法识别，连通性未确认',
            code='invalid_response',
        )


async def read(
    platform: Platform,
    credentials: Credentials,
    transport: Transport,
    method: str,
    params: dict,
) -> dict:
    if not isinstance(params, dict):
        raise ValueError('params 必须为 JSON 对象')
    if platform == 'taobao' and method in TOP_METHODS:
        top_read_params(method, params)
        wrapper = None
    else:
        spec = OTHER_METHODS[platform].get(method)
        if spec is None:
            raise ValueError('仅允许已登记的只读方法')
        wrapper, key, default = spec
        if set(params) - {key}:
            raise ValueError('参数不在此只读方法的白名单中')
        value = params.get(key, default)
        if (
            type(value) not in (str, int)
            or not str(value).isdigit()
            or len(str(value)) > 20
        ):
            raise ValueError(f'{key} 必须为数字 ID')
        params = {key: str(value)}

    loop = asyncio.get_running_loop()
    gates = _GATES.setdefault(loop, {})
    gate = gates.setdefault(platform, {'lock': asyncio.Lock(), 'last': 0.0})
    async with gate['lock']:
        await asyncio.sleep(max(0, 0.5 - (time.monotonic() - gate['last'])))
        try:
            checked = CheckedTransport(transport, platform, method)
            client_type = {
                'taobao': TaobaoClient,
                'pdd': PddClient,
                'douyin': DouyinClient,
            }[platform]
            client = client_type(credentials, checked)
            if wrapper is None:
                data = await client.read_only(method, params)
            else:
                data = [
                    asdict(row)
                    for row in await getattr(client, wrapper)(
                        next(iter(params.values()))
                    )
                ]
        finally:
            gate['last'] = time.monotonic()
    return {
        'ok': True,
        'platform': platform,
        'method': method,
        'data': scrub(
            dict(data) if isinstance(data, dict) else data, credentials
        ),
        'warnings': [TOP_READ_WARNING]
        if method in TOP_METHODS
        else ['当前授权与平台返回结构未用真实店铺验证。'],
    }
