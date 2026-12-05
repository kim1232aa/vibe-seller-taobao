"""Resolve recipe product parameters from the bound seller's product list."""

import asyncio
from collections.abc import Mapping
import re
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.merchant_media.quota import configured_seller_for
from app.open_platform import settings
from app.open_platform.base import GatewayError
from app.open_platform.service import CheckedTransport
from app.open_platform.taobao_top import TaobaoClient
from app.taobao_collect import rpa
from app.taobao_collect.models import CdpSend, RpaError

PRODUCT_LIST_PAGES = {
    'taobao': 'https://myseller.taobao.com/home.htm/SellManage/on_sale',
    'douyin': 'https://fxg.jinritemai.com/ffa/g/list',
}
_PRODUCT_KEYS = frozenset({
    'productId',
    'productIds',
    'productIdsLines',
    'productIdsComma',
})
_PRODUCT_ID = re.compile(r'[0-9]{5,20}')

COLLECT_PRODUCT_IDS = r"""
(() => {
  const goodsIds = new Set();
  const host = location.hostname;
  const taobao = host === 'myseller.taobao.com';
  const route = location.pathname + location.hash;
  const isList = taobao ? /\/SellManage\/on_sale(?:[/?#]|$)/.test(route)
    : host === 'fxg.jinritemai.com' && /^\/ffa\/g\/list(?:[/?#]|$)/.test(route);
  const add = value => {
    if (/^[0-9]{5,20}$/.test(value || '') && goodsIds.size < 30) goodsIds.add(value);
  };
  if (isList) {
    for (const node of document.querySelectorAll('a[href],[data-item-id],[data-goods-id],[data-product-id]')) {
      for (const attr of ['data-item-id', 'data-goods-id', 'data-product-id']) add(node.getAttribute(attr));
      if (!node.hasAttribute('href')) continue;
      try {
        const url = new URL(node.getAttribute('href'), location.href);
        const productLink = taobao
          ? /^(item\.taobao\.com|detail\.tmall\.com|item\.upload\.taobao\.com|myseller\.taobao\.com)$/.test(url.hostname)
            && /(?:item\.htm|\/sell\/|\/SellManage\/)/i.test(url.pathname + url.hash)
          : url.hostname === host && /(?:goods|product|\/ffa\/g\/)/i.test(url.pathname);
        if (!productLink) continue;
        for (const key of ['itemId', 'auctionId', 'productId', 'goods_id', 'goodsId', 'id']) add(url.searchParams.get(key));
      } catch (_) { continue; }
    }
  }
  return { found: goodsIds.size > 0 || /(?:^|\.)login\./.test(host), ids: [...goodsIds], href: location.href };
})()
"""


def can_resolve_product_params(
    platform: str,
    meta: Mapping[str, Any],
    error: RpaError,
    params: Mapping[str, Any] | None,
) -> bool:
    missing = {token.strip('${}') for token in error.unresolved}
    return (
        platform in PRODUCT_LIST_PAGES
        and meta.get('needsParams') is True
        and not any((params or {}).get(key) for key in _PRODUCT_KEYS)
        and bool(missing)
        and missing <= _PRODUCT_KEYS
    )


def product_id_limit(raw: Mapping[str, Any], requested: int) -> int:
    limit = max(1, min(30, requested))
    conditions = raw.get('conditions')
    if not isinstance(conditions, Mapping):
        return limit
    for spec in conditions.values():
        if not isinstance(spec, Mapping):
            continue
        fields = spec.get('fields') or {}
        product_ids = (
            fields.get('productIds') if isinstance(fields, Mapping) else None
        )
        maximum = (
            product_ids.get('maxItems')
            if isinstance(product_ids, Mapping)
            else None
        )
        if isinstance(maximum, int) and maximum > 0:
            limit = min(limit, maximum)
    return limit


async def fetch_top_product_ids(store_id: str, *, limit: int) -> list[str]:
    """Use the existing TOP store binding for the first page of item IDs."""
    seller_id = configured_seller_for(store_id)
    if seller_id is None:
        return []
    identity_method = 'taobao.user.seller.get'
    items_method = 'taobao.items.onsale.get'
    try:
        credentials = await asyncio.to_thread(
            settings.get_credentials, 'taobao'
        )
        if not credentials.session:
            return []
        async with httpx.AsyncClient(
            timeout=5, follow_redirects=False, trust_env=False
        ) as transport:
            identity = TaobaoClient(
                credentials,
                CheckedTransport(transport, 'taobao', identity_method),
            )
            body = await identity.call(identity_method, {'fields': 'user_id'})
            seller = body['user_seller_get_response'].get('user')
            if (
                not isinstance(seller, Mapping)
                or str(seller.get('user_id')) != seller_id
            ):
                return []
            client = TaobaoClient(
                credentials, CheckedTransport(transport, 'taobao', items_method)
            )
            body = await client.items_onsale_get(
                fields='num_iid', page_no=1, page_size=limit
            )
    except (GatewayError, httpx.HTTPError, ValueError):
        return []
    items = body['items_onsale_get_response'].get('items')
    rows = items.get('item') if isinstance(items, Mapping) else items
    if not isinstance(rows, list):
        return []
    ids = dict.fromkeys(
        str(row['num_iid'])
        for row in rows
        if isinstance(row, Mapping)
        and _PRODUCT_ID.fullmatch(str(row.get('num_iid')))
    )
    return list(ids)[:limit]


async def fetch_product_ids(
    send: CdpSend, platform: str, *, limit: int, timeout_ms: int
) -> list[str]:
    url = PRODUCT_LIST_PAGES[platform]
    result = await rpa.run_ops(
        {
            'dsl': {},
            'ops': [
                {'op': 'goto', 'url': url, 'step_id': 'open-product-list'},
                {
                    'op': 'wait',
                    'expr': COLLECT_PRODUCT_IDS,
                    'expect': 'attached',
                    'timeout_ms': timeout_ms,
                    'step_id': 'wait-product-list',
                },
                {
                    'op': 'eval',
                    'expr': COLLECT_PRODUCT_IDS,
                    'output_key': 'product_list',
                    'step_id': 'read-product-ids',
                },
            ],
        },
        send=send,
        timeout_ms=timeout_ms,
    )
    if not result.ok:
        raise RpaError(
            '未能从店铺在售列表读到商品 ID', code='PRODUCT_IDS_UNAVAILABLE'
        )
    value = result.outputs.get('product_list')
    page = (
        urlsplit(str(value.get('href') or ''))
        if isinstance(value, Mapping)
        else None
    )
    if page is None or page.hostname != urlsplit(url).hostname:
        raise RpaError(
            '店铺在售列表未打开，请检查浏览器登录状态',
            code='PRODUCT_IDS_UNAVAILABLE',
        )
    raw_ids = value.get('ids')
    ids = (
        list(
            dict.fromkeys(
                item
                for item in raw_ids
                if isinstance(item, str) and _PRODUCT_ID.fullmatch(item)
            )
        )
        if isinstance(raw_ids, list)
        else []
    )
    if not ids:
        raise RpaError(
            '在售列表没有可用的商品 ID', code='PRODUCT_IDS_UNAVAILABLE'
        )
    return ids[:limit]
