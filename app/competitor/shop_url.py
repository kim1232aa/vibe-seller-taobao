"""Resolve a competitor shop link / shop id into a read-only scan entry URL.

**Unverified by design.** The reverse notes name the shop features (群英会
``GoodsRanking`` / ``ShopManagement`` / ``ShopTreasure``, 一刻
``GetSycmGoodsList``) but never a competitor-shop listing endpoint, and the
public search results for ``shop{id}.taobao.com/search.htm`` are second-hand.
So the entry template and the pagination parameter are configurable, flagged
as unverified, and a pasted full shop URL always wins over the template.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
import re
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

from app.taobao_collect.urls import public_web_host

SHOP_ENTRY_TEMPLATE_ENV = 'COMPETITOR_SHOP_ENTRY_TEMPLATE'
SHOP_PAGE_PARAM_ENV = 'COMPETITOR_SHOP_PAGE_PARAM'
# 未验证：店铺"所有宝贝"页 URL 模板，只给店铺 ID 时兜底用。
DEFAULT_SHOP_ENTRY_TEMPLATE = (
    'https://shop{shop_id}.taobao.com/search.htm'
    '?orderType=hotsell_desc&pageNo={page}'
)
DEFAULT_PAGE_PARAM = 'pageNo'
_SHOP_HOST_ID_RE = re.compile(r'^shop(\d{4,24})\.', re.IGNORECASE)
_SHOP_PATH_ID_RE = re.compile(r'/shop/(\d{4,24})')
_ID_QUERY_KEYS = (
    'shop_id', 'shopid', 'user_number_id', 'sellerid', 'seller_id', 'userid',
)
_ITEM_HOSTS = (
    'item.taobao.com', 'detail.tmall.com', 'item.m.taobao.com',
    'detail.m.tmall.com', 'main.m.taobao.com', 'h5.m.taobao.com',
)
_SHOP_BASE_HOSTS = ('taobao.com', 'tmall.com', 'tmall.hk')


class ShopUrlError(ValueError):
    """The pasted text is not a competitor shop link this scanner can read."""


@dataclass(frozen=True)
class ShopRef:
    """Normalized competitor shop reference used as the snapshot key."""

    key: str
    shop_id: str | None
    host: str
    entry_url: str
    platform: str
    raw_input: str
    template_used: bool = False

    def as_dict(self) -> dict[str, object]:
        """Serialize for the shop registry / API responses."""
        return {
            'key': self.key,
            'shop_id': self.shop_id,
            'host': self.host,
            'entry_url': self.entry_url,
            'platform': self.platform,
            'raw_input': self.raw_input,
            'template_used': self.template_used,
        }


def entry_template() -> str:
    """Return the configured (unverified) shop listing URL template."""
    return os.environ.get(SHOP_ENTRY_TEMPLATE_ENV) or (
        DEFAULT_SHOP_ENTRY_TEMPLATE
    )


def page_param() -> str:
    """Return the configured (unverified) pagination query parameter."""
    return os.environ.get(SHOP_PAGE_PARAM_ENV) or DEFAULT_PAGE_PARAM


def _host_supported(host: str) -> bool:
    return any(
        host == base or host.endswith(f'.{base}') for base in _SHOP_BASE_HOSTS
    )


def _shop_id_from(host: str, query: dict[str, list[str]], path: str) -> str | None:
    found = _SHOP_HOST_ID_RE.match(host)
    if found:
        return found.group(1)
    for key in _ID_QUERY_KEYS:
        for qkey, vals in query.items():
            if qkey.casefold() != key:
                continue
            if vals and str(vals[0]).strip().isdigit():
                return str(vals[0]).strip()
    found = _SHOP_PATH_ID_RE.search(path)
    return found.group(1) if found else None


def parse_shop_input(text: str) -> ShopRef:
    """Parse a shop link or a bare shop id into a :class:`ShopRef`.

    A bare id uses :func:`entry_template` (unverified). A pasted URL is kept
    verbatim as the scan entry, so the user can paste the shop's "所有宝贝"
    page directly and no guessing is involved.
    """
    raw = (text or '').strip()
    if not raw:
        raise ShopUrlError('请粘贴同行店铺链接或店铺 ID')
    if re.fullmatch(r'\d{4,24}', raw):
        return ShopRef(
            key=f'shop-{raw}',
            shop_id=raw,
            host=f'shop{raw}.taobao.com',
            entry_url=entry_template().format(shop_id=raw, page=1),
            platform='taobao',
            raw_input=raw,
            template_used=True,
        )
    match = re.search(r'https?://\S+', raw)
    url_text = match.group(0) if match else raw
    url_text = re.sub(r'[，。；！？、）】」]+$', '', url_text)
    parsed = urlparse(url_text)
    if not parsed.netloc and '.' in url_text.split('/', 1)[0]:
        parsed = urlparse(f'https://{url_text}')
        url_text = f'https://{url_text}'
    host = public_web_host(parsed)
    if not _host_supported(host):
        raise ShopUrlError('请使用淘宝或天猫的公开店铺网页链接')
    if host in _ITEM_HOSTS:
        raise ShopUrlError(
            '这是商品链接，不是店铺链接；请粘贴店铺首页或"所有宝贝"页链接，'
            '或直接填店铺 ID'
        )
    query = parse_qs(parsed.query)
    shop_id = _shop_id_from(host, query, parsed.path or '')
    platform = 'tmall' if '.tmall.' in host or host.endswith('tmall.com') else (
        'taobao'
    )
    key = f'shop-{shop_id}' if shop_id else host
    return ShopRef(
        key=key,
        shop_id=shop_id,
        host=host,
        entry_url=url_text,
        platform=platform,
        raw_input=raw,
    )


def page_url(ref: ShopRef, page: int) -> str:
    """Return the entry URL for *page* (page 1 is always the entry itself)."""
    page = max(1, int(page))
    if '{page}' in ref.entry_url:
        return ref.entry_url.format(page=page)
    if page == 1:
        return ref.entry_url
    parsed = urlparse(ref.entry_url)
    query = parse_qs(parsed.query, keep_blank_values=True)
    query[page_param()] = [str(page)]
    flat = {k: v[0] for k, v in query.items()}
    return urlunparse(parsed._replace(query=urlencode(flat)))
