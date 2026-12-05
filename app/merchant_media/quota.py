"""Authorized TOP quota reads: Alibaba API docs 21349 and 10914."""

from collections.abc import Mapping
from decimal import Decimal
import os
import re

from app.merchant_media import MediaError
from app.open_platform.settings import get_credentials
from app.open_platform.taobao_top import TaobaoClient

SOURCE = 'taobao.picture.userinfo.get'
_AMOUNT = re.compile(r'([0-9]{1,12}(?:\.[0-9]{1,8})?)\s*([KMG])', re.I)
_UNITS = {'K': 1, 'M': 1024, 'G': 1024**2}
_SELLER_ID = re.compile(r'[1-9][0-9]{0,19}')
UNCONFIGURED = '请配置淘宝开放平台商家授权与图片容量查询的店铺绑定。'


def configured_seller_for(store_id: str) -> str | None:
    seller = os.environ.get('MERCHANT_MEDIA_TOP_SELLER_ID', '').strip()
    if os.environ.get(
        'MERCHANT_MEDIA_TOP_STORE_ID', ''
    ).strip() == store_id and _SELLER_ID.fullmatch(seller):
        return seller
    return None


def _invalid() -> MediaError:
    return MediaError(
        'quota_invalid',
        '淘宝未返回可确认的容量或单位，无法计算容量提醒。',
        502,
    )


def _amount(value: object) -> tuple[str, Decimal]:
    text = value.strip() if isinstance(value, str) else ''
    if text == '0':
        return text, Decimal(0)
    match = _AMOUNT.fullmatch(text)
    if match is None:
        raise _invalid()
    number, unit = match.groups()
    return text, Decimal(number) * _UNITS[unit.upper()]


def _node(body: Mapping, *keys: str) -> Mapping:
    node = body
    for key in keys:
        child = node.get(key)
        if not isinstance(child, Mapping):
            return {}
        node = child
    return node


async def read_top_quota(
    client: TaobaoClient,
    seller_id: str,
    warn_at: int,
) -> dict:
    if not client.credentials.session:
        raise MediaError('quota_unconfigured', UNCONFIGURED, 503)
    body = await client.call('taobao.user.seller.get', {'fields': 'user_id'})
    user = _node(body, 'user_seller_get_response', 'user')
    if str(user.get('user_id')) != seller_id:
        raise MediaError(
            'quota_store_mismatch',
            '淘宝授权身份与选定店铺不一致或无法核实。',
            409,
        )
    body = await client.call(SOURCE, {})
    info = _node(body, 'picture_userinfo_get_response', 'user_info')
    used_text, used = _amount(info.get('used_space'))
    total_text, total = _amount(info.get('available_space'))
    remaining_text, remaining = _amount(info.get('remaining_space'))
    if remaining > total or (total == 0 and used > 0):
        raise _invalid()
    percent = used * 100 / total if total else None
    if remaining == 0:
        status = 'full'
    elif percent is not None and percent >= warn_at:
        status = 'warning'
    else:
        status = 'ok'
    return {
        'source': SOURCE,
        'used': used_text,
        'total': total_text,
        'remaining': remaining_text,
        'usage_percent': float(round(percent, 2))
        if percent is not None
        else None,
        'warn_at': warn_at,
        'status': status,
    }


def top_client(transport) -> TaobaoClient:
    try:
        creds = get_credentials('taobao')
    except ValueError as exc:
        raise MediaError('quota_unconfigured', UNCONFIGURED, 503) from exc
    return TaobaoClient(creds, transport)
