from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
import json
import re
from typing import Any

_METRICS = {
    'pay_amount': ('payAmt', 'payAmount'),
    'visitors': ('uv', 'visitorCnt'),
    'page_views': ('pv',),
    'pay_items': ('payItmCnt',),
    'pay_buyers': ('payByrCnt',),
    'pay_conversion_rate': ('payRate',),
    'cart_items': ('cartItmCnt',),
}


def _value(value):
    return value.get('value') if isinstance(value, Mapping) else value


def shop_top_context(params: Mapping[str, Any]) -> dict:
    if any(params.get(key) for key in ('shopId', 'sellerId', 'competitorId')):
        raise ValueError('TOP 榜仅支持当前登录的自家店铺')
    integers = {}
    for name, low, high in (
        ('page', 1, 10000),
        ('pageSize', 1, 100),
        ('device', 0, 2),
    ):
        raw = str(
            params.get(name, {'page': 1, 'pageSize': 10, 'device': 0}[name])
        )
        if not re.fullmatch(r'\d+', raw) or not low <= int(raw) <= high:
            raise ValueError(f'Invalid own-shop TOP parameter: {name}')
        integers[name] = int(raw)
    order_by = params.get('orderBy', 'payAmt')
    if order_by not in {'payAmt', 'uv', 'pv', 'payItmCnt', 'payByrCnt'}:
        raise ValueError('Unsupported TOP orderBy')
    if params.get('order', 'desc') not in {'asc', 'desc'}:
        raise ValueError('Unsupported TOP order')
    if params.get('dateType', 'Recent') not in {
        'Recent',
        'day',
        'week',
        'month',
    }:
        raise ValueError('Unsupported TOP dateType')
    return {'scope': 'self', **integers, 'order_by': order_by}


def parse_shop_top(payload: Any) -> dict:
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError as exc:
            raise ValueError('TOP 返回非 JSON，可能需要人工验证或登录') from exc
    if not isinstance(payload, Mapping):
        raise ValueError('TOP response must be an object')
    envelope = payload.get('content', payload)
    if not isinstance(envelope, Mapping):
        raise ValueError('Invalid TOP envelope')
    if str(envelope.get('code', '0')) not in {'0', '200', 'SUCCESS'}:
        raise ValueError('TOP 请求失败，请人工核对登录、权限和验证页')
    if envelope.get('success') is False:
        raise ValueError('TOP 请求失败')
    data = envelope.get('data')
    total = None
    if isinstance(data, Mapping):
        total = _value(data.get('total', data.get('totalNum')))
        rows = next(
            (
                data[key]
                for key in ('data', 'items', 'list', 'rows')
                if isinstance(data.get(key), list)
            ),
            None,
        )
    else:
        rows = data
    if not isinstance(rows, list):
        raise ValueError('未识别 TOP 响应结构，不能将缺失榜单当作空榜')
    items = []
    seen = set()
    for index, row in enumerate(rows):
        if not isinstance(row, Mapping):
            raise ValueError('TOP item must be an object')
        product = row.get('item', {})
        if not isinstance(product, Mapping):
            raise ValueError('TOP item detail must be an object')
        pid = str(
            _value(row.get('itemId', row.get('id', product.get('itemId'))))
        )
        if not re.fullmatch(r'\d{5,20}', pid) or pid in seen:
            raise ValueError('TOP item has invalid or repeated product ID')
        seen.add(pid)
        item = {
            'item_id': pid,
            'rank': _value(row.get('rank', index + 1)),
            'title': str(
                _value(row.get('title', row.get('itemTitle', ''))) or ''
            ),
            'source': dict(row),
            'missing_metrics': [],
        }
        for key, aliases in _METRICS.items():
            raw = next(
                (_value(row[name]) for name in aliases if name in row), None
            )
            if raw is None:
                item['missing_metrics'].append(key)
                continue
            try:
                value = Decimal(str(raw).replace(',', ''))
                if not value.is_finite():
                    raise ValueError('non-finite value')
            except (ValueError, InvalidOperation) as exc:
                raise ValueError(f'TOP metric is unreadable: {key}') from exc
            item[key] = (
                int(value) if value == value.to_integral() else float(value)
            )
        items.append(item)
    return {'scope': 'self', 'items': items, 'total': total}
