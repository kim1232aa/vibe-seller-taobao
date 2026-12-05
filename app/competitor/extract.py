"""Read-only extraction of a competitor shop's public item list.

Two sources, both passive: the JSON the shop page itself fetches (captured, never
re-signed or replayed) and the rendered DOM. No endpoint here is verified — the
notes only prove the reference tools *have* shop-ranking features, not which
URL they call — so the XHR filter is host-based and the item-row detection is
key-shape based, and every snapshot records which source produced it.

A slider / punish / login page is reported as a challenge and stops the scan;
this module contains no bypass.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
import json
from typing import Any
from urllib.parse import urlparse

from app.competitor.snapshot import ShopItem

CHALLENGE_MARKERS = (
    '_____tmd_____/punish',
    'bixi.alicdn.com/punish',
    'x5secdata',
    'rgv587',
    'nc_1_n1z',
    'login.taobao.com',
    'loginmyseller.taobao.com',
    'login.tmall.com',
    '安全验证',
    '拖动滑块',
    '验证码',
    '请登录',
    '扫码登录',
    '访问被拒绝',
    'user_validate',
    'anti_creep',
)
_SHOP_HOST_BASES = ('taobao.com', 'tmall.com', 'tmall.hk')
_ID_KEYS = (
    'itemId', 'item_id', 'id', 'num_iid', 'auctionId', 'nid', 'itemNumId',
)
_TITLE_KEYS = ('title', 'name', 'itemTitle', 'itemName', 'raw_title')
_PRICE_KEYS = (
    'price', 'priceText', 'promoPrice', 'reservePrice', 'view_price',
    'priceWap', 'priceWithRate',
)
_SOLD_KEYS = (
    'sold', 'sellCount', 'soldQuantity', 'vagueSellCount', 'view_sales',
    'sales', 'monthSold', 'sellTotal',
)
_IMAGE_KEYS = (
    'pic', 'picUrl', 'img', 'image', 'mainPic', 'pic_url', 'imageUrl', 'pict',
)
_LISTED_KEYS = (
    'upShelfTime', 'up_shelf_date_m', 'starts', 'listedAt', 'onSaleTime',
    'shelfTime', 'newItemTime',
)
_URL_KEYS = ('url', 'itemUrl', 'detailUrl', 'href', 'link')
_MAX_PAYLOADS = 40


def detect_challenge(
    *, url: str = '', html: str = '', payload: Any = None
) -> str | None:
    """Return a human-readable reason when the page is gated, else None."""
    haystack = f'{url}\n{html}'.lower()
    for marker in CHALLENGE_MARKERS:
        if marker.lower() in haystack:
            return f'页面出现拦截/验证标记：{marker}'
    if isinstance(payload, Mapping):
        text = json.dumps(payload, ensure_ascii=False)[:4000].lower()
        for marker in ('rgv587', 'x5sec', 'punish', 'user_validate', 'captcha'):
            if marker in text:
                return f'接口返回风控标记：{marker}'
        ret = payload.get('ret')
        if isinstance(ret, (list, tuple)):
            joined = ' '.join(str(r) for r in ret).upper()
            if 'FAIL_SYS_USER_VALIDATE' in joined or 'RGV587' in joined:
                return f'接口返回风控：{joined[:120]}'
    return None


def _shop_host(url: str) -> bool:
    host = (urlparse(str(url or '')).netloc or '').split(':', 1)[0].lower()
    return any(
        host == base or host.endswith(f'.{base}') for base in _SHOP_HOST_BASES
    )


def _text(value: Any) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        return value.strip() or None
    return None


def _first(node: Mapping[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        if key in node and node[key] not in (None, '', [], {}):
            return node[key]
    return None


def _image_url(value: Any) -> str | None:
    text = _text(value)
    if not text:
        return None
    if text.startswith('//'):
        return f'https:{text}'
    if text.startswith(('http://', 'https://')):
        return text
    return None


def item_from_row(row: Mapping[str, Any], *, source: str) -> ShopItem | None:
    """Map one candidate row (XHR or DOM) onto a :class:`ShopItem`."""
    item_id = _text(_first(row, _ID_KEYS))
    if not item_id or not item_id.isdigit():
        return None
    sold_raw = _first(row, _SOLD_KEYS)
    sold = None
    if isinstance(sold_raw, int) and not isinstance(sold_raw, bool):
        sold = sold_raw
    elif isinstance(sold_raw, str) and sold_raw.strip().isdigit():
        sold = int(sold_raw.strip())
    return ShopItem(
        item_id=item_id,
        title=_text(_first(row, _TITLE_KEYS)),
        price=_text(_first(row, _PRICE_KEYS)),
        sold_text=_text(sold_raw),
        sold=sold,
        image=_image_url(_first(row, _IMAGE_KEYS)),
        url=_text(_first(row, _URL_KEYS)),
        listed_at=_text(_first(row, _LISTED_KEYS)),
        extra={'source': source},
    )


def items_from_payload(payload: Any, *, source: str = 'page_xhr') -> list[ShopItem]:
    """Find item rows anywhere in a captured shop JSON payload.

    Shape-based on purpose: the shop listing endpoint is unverified, so instead
    of a fixed path we look for arrays of objects carrying an id + title/price.
    """
    out: dict[str, ShopItem] = {}

    def walk(node: Any, depth: int = 0) -> None:
        if depth > 8 or len(out) >= 500:
            return
        if isinstance(node, Mapping):
            item = item_from_row(node, source=source)
            if item is not None and _first(node, _TITLE_KEYS) is not None:
                out.setdefault(item.item_id, item)
            for value in node.values():
                walk(value, depth + 1)
        elif isinstance(node, (list, tuple)):
            for value in node:
                walk(value, depth + 1)

    walk(payload)
    return list(out.values())


def merge_items(*groups: list[ShopItem]) -> list[ShopItem]:
    """Merge item lists by id, keeping the richest fields from every source."""
    out: dict[str, ShopItem] = {}
    for group in groups:
        for item in group:
            current = out.get(item.item_id)
            if current is None:
                out[item.item_id] = item
                continue
            for field in (
                'title', 'price', 'sold_text', 'image', 'url', 'listed_at',
            ):
                if getattr(current, field) is None:
                    setattr(current, field, getattr(item, field))
            if current.sold is None:
                current.sold = item.sold
    return list(out.values())


SHOP_ITEMS_DOM_JS = r"""(() => {
  const rows = [];
  const seen = new Set();
  const LINKS = 'a[href*="item.htm"], a[href*="item.taobao.com"],'
    + ' a[href*="detail.tmall.com"]';
  const textOf = (el) => {
    if (!el) return '';
    if (el.innerText) return el.innerText.replace(/\s+/g, ' ').trim();
    let out = '';
    for (const n of el.childNodes) {
      out += (n.nodeType === 3 ? n.textContent : textOf(n)) + ' ';
    }
    return out.replace(/\s+/g, ' ').trim();
  };
  const linksIn = (el) => el.querySelectorAll(LINKS).length;
  const idOf = (href) => {
    const m = String(href || '').match(/[?&](?:id|itemId|item_id)=(\d{6,24})/);
    return m ? m[1] : null;
  };
  for (const a of document.querySelectorAll(LINKS)) {
    const id = idOf(a.href);
    if (!id || seen.has(id)) continue;
    let card = a.closest('li, dl, [class*="item"], [class*="product"],'
      + ' [class*="card"]');
    if (!card || linksIn(card) > 1) {
      card = a.parentElement || a;
      for (let i = 0; i < 3 && card.parentElement; i++) {
        if (linksIn(card) <= 1 && card.querySelector('img')) break;
        card = card.parentElement;
      }
    }
    const text = textOf(card).slice(0, 400);
    const img = card.querySelector('img');
    const priceM = text.match(/[¥￥]\s*\d+(?:\.\d{1,2})?/)
      || text.match(/\d+\.\d{2}/);
    const soldRe = new RegExp(
      '(?:月销|已售|销量)\\s*[0-9.]+\\s*[万+]*'
      + '|(?:^|[^\\d.¥￥])([0-9][0-9.]*\\s*[万+]*\\s*'
      + '(?:人付款|人收货|人已买|人买过))');
    const soldM = text.match(soldRe);
    const dateM = text.match(/\d{4}[-/年]\d{1,2}[-/月]\d{1,2}/);
    let title = (a.getAttribute('title')
      || (img && img.getAttribute('alt')) || '').trim();
    if (!title) title = textOf(a);
    rows.push({
      item_id: id,
      title: title || null,
      price: priceM ? priceM[0] : null,
      sold_text: soldM ? (soldM[1] || soldM[0]) : null,
      image: img ? (img.getAttribute('data-src') || img.src) : null,
      url: a.href,
      listed_at: dateM ? dateM[0] : null,
    });
    seen.add(id);
  }
  return rows;
})()"""


class ShopListCapture:
    """Passively collect the shop page's own JSON responses (no replay)."""

    def __init__(self) -> None:
        self.payloads: list[dict[str, Any]] = []
        self.urls: list[str] = []
        self._page: Any = None
        self._has_listener = False
        self._event = asyncio.Event()
        self._tasks: set[asyncio.Task[Any]] = set()

    def attach(self, page: Any) -> ShopListCapture:
        """Install the response listener on a live page."""
        self._page = page
        on_fn = getattr(page, 'on', None)
        if callable(on_fn):
            try:
                on_fn('response', self._on_response)
                self._has_listener = True
            except Exception:
                self._has_listener = False
        try:
            page._vibe_shop_capture = self
        except Exception:
            pass
        return self

    def _on_response(self, response: Any) -> None:
        url = str(getattr(response, 'url', '') or '')
        if not _shop_host(url) or len(self.payloads) >= _MAX_PAYLOADS:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = loop.create_task(self._read_response(response, url))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _read_response(self, response: Any, url: str) -> None:
        try:
            json_fn = getattr(response, 'json', None)
            if callable(json_fn):
                data = json_fn()
                if hasattr(data, '__await__'):
                    data = await data
            else:
                text_fn = getattr(response, 'text', None)
                if not callable(text_fn):
                    return
                raw = text_fn()
                if hasattr(raw, '__await__'):
                    raw = await raw
                data = json.loads(raw) if isinstance(raw, str) else None
            if isinstance(data, (Mapping, list)):
                self.payloads.append(dict(data) if isinstance(data, Mapping)
                                     else {'rows': data})
                self.urls.append(url)
                self._event.set()
        except Exception:
            return

    async def wait(self, timeout_s: float = 4.0) -> None:
        """Give the page's own XHRs a moment to land."""
        if self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)
        if self.payloads or not self._has_listener or timeout_s <= 0:
            return
        try:
            await asyncio.wait_for(self._event.wait(), timeout=timeout_s)
        except TimeoutError:
            pass
        if self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    def items(self) -> list[ShopItem]:
        """Extract item rows from every captured payload."""
        out: list[ShopItem] = []
        for payload in self.payloads:
            out.extend(items_from_payload(payload))
        return merge_items(out)

    def challenge(self) -> str | None:
        """Return the first risk marker seen in any captured payload."""
        for url, payload in zip(self.urls, self.payloads, strict=False):
            if reason := detect_challenge(url=url, payload=payload):
                return reason
        return None

    def detach(self) -> None:
        """Detach the listener and the page reference cleanly."""
        if self._page is None:
            return
        rm_fn = getattr(self._page, 'remove_listener', None)
        if self._has_listener and callable(rm_fn):
            try:
                rm_fn('response', self._on_response)
            except Exception:
                pass
        if getattr(self._page, '_vibe_shop_capture', None) is self:
            try:
                del self._page._vibe_shop_capture
            except Exception:
                pass
        self._has_listener = False


def items_from_dom(rows: Any) -> list[ShopItem]:
    """Normalize the DOM script's rows into :class:`ShopItem` objects."""
    if not isinstance(rows, (list, tuple)):
        return []
    out = [
        item
        for row in rows
        if isinstance(row, Mapping)
        and (item := item_from_row(row, source='dom')) is not None
    ]
    return merge_items(out)
