"""Read-only allowlists; TOP seller-read parameters are unverified live.

The local reference (12-top-api-channel.md:24-64) names the methods and
``fields`` but does not supply complete parameter tables. Optional filters
and the legacy ``items.listing.get`` method remain UNVERIFIED; callers can
select fields/filters explicitly, and no alternative method is retried.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
import re
from typing import Any

TOP_READ_WARNING = (
    '未验证：TOP 只读方法及可选参数尚未使用真实授权核对；'
    'items.listing.get 为参考文档中的旧方法名，权限与可用性以开放平台为准。'
)
TOP_NOTICE = '仅天猫/企业店可用；淘宝 C 店不支持自研 TOP 接入。'


@dataclass(frozen=True)
class ReadMethod:
    method: str
    allowed: frozenset[str]
    required: frozenset[str] = frozenset()
    defaults: Mapping[str, Any] = field(default_factory=dict)
    warning: str = ''


_PAGES = frozenset({'page_no', 'page_size'})
_ITEM_FILTERS = frozenset({'q', 'cid', 'seller_cids', 'order_by'})
TOP_METHODS = {
    spec.method: spec
    for spec in (
        ReadMethod(
            'taobao.trades.sold.get',
            _PAGES
            | {
                'fields',
                'start_created',
                'end_created',
                'status',
                'type',
                'buyer_nick',
                'use_has_next',
            },
            defaults={
                'fields': 'tid,status,payment',
                'page_no': 1,
                'page_size': 40,
            },
            warning=TOP_READ_WARNING,
        ),
        *(
            ReadMethod(
                name,
                _PAGES | _ITEM_FILTERS | {'fields'},
                defaults={
                    'fields': 'num_iid,title,num,price',
                    'page_no': 1,
                    'page_size': 40,
                },
                warning=TOP_READ_WARNING,
            )
            for name in ('taobao.items.onsale.get', 'taobao.items.listing.get')
        ),
        ReadMethod(
            'taobao.item.get',
            frozenset({'fields', 'num_iid'}),
            required=frozenset({'num_iid'}),
            defaults={'fields': 'num_iid,title,num,price'},
            warning=TOP_READ_WARNING,
        ),
    )
}


OTHER_METHODS: dict[str, dict[str, tuple[str, str, str | None]]] = {
    'taobao': {
        'taobao.itemcats.get': ('categories', 'parent_cid', '0'),
        'taobao.itemprops.get': ('props', 'cid', None),
    },
    'pdd': {
        'pdd.goods.cats.get': ('categories', 'parent_cat_id', '0'),
        'pdd.goods.spec.get': ('specs', 'cat_id', None),
    },
    'douyin': {
        'shop.getShopCategory': ('categories', 'parent_id', '0'),
        'product.getCatePropertyV2': ('props', 'category_leaf_id', None),
    },
}


def top_read_params(method: str, params: Mapping[str, Any]) -> dict[str, Any]:
    spec = TOP_METHODS.get(method)
    if spec is None:
        raise ValueError('仅允许已登记的 TOP 只读方法')
    if set(params) - spec.allowed:
        raise ValueError('参数不在此只读方法的白名单中')
    result = {**spec.defaults, **params}
    if any(not result.get(key) for key in spec.required):
        raise ValueError('缺少必填参数 num_iid')
    for key, value in result.items():
        if key in _PAGES:
            ceiling = 100 if key == 'page_size' else 1_000_000
            if type(value) is not int or not 1 <= value <= ceiling:
                raise ValueError(f'{key} 必须为 1 到 {ceiling} 的整数')
        elif key == 'use_has_next':
            if type(value) is not bool:
                raise ValueError('use_has_next 必须为布尔值')
        elif key in ('num_iid', 'cid'):
            if not re.fullmatch(r'[0-9]{1,20}', str(value)):
                raise ValueError(f'{key} 必须为数字 ID')
        elif not isinstance(value, str) or not value.strip():
            raise ValueError(f'{key} 必须为非空文本')
        if isinstance(value, str) and len(value) > 2048:
            raise ValueError(f'{key} 超过长度上限')
    return result


def method_catalog(platform: str) -> list[dict]:
    rows = []
    if platform == 'taobao':
        rows.extend(
            {
                'method': spec.method,
                'params': dict(spec.defaults),
                'required': sorted(spec.required),
                'allowed': sorted(spec.allowed),
                'warning': spec.warning,
            }
            for spec in TOP_METHODS.values()
        )
    for name, (_wrapper, key, default) in OTHER_METHODS[platform].items():
        rows.append({
            'method': name,
            'params': {key: default} if default is not None else {},
            'required': [key] if default is None else [],
            'allowed': [key],
            'warning': '当前授权与平台返回结构未用真实店铺验证。',
        })
    return rows
