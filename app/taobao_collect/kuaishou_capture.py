"""Live-browser passive XHR capture for Kuaishou (快手小店) item detail.

The C-end detail page signs its own calls with three risk layers — URL
``__NS_hxfalcon``, header ``kww`` (AES-CBC device fingerprint) and cookies
``kwssectoken`` / ``kwscode`` (参考软件/_逆向笔记/其他平台-公开资料.md §2.2,
二手 52pojie 帖 2097554). This module forges **none** of them: it opens the real
page in the user's browser and only reads the responses the page itself
receives, the same route ``douyin_capture`` takes.

Observed endpoint paths (二手, 2026-03):
``/rest/app/kwaishop/product/c/detail/h5/componentized``,
``/rest/pc/product/c/internal/detail/h5/componentized``,
``/rest/app/kwaishop/product/c/snapshot/detail``.

**The response body shape is NOT verified.** The notes document the paths and
the risk layers but no field names, and no first-party sample was available.
Every key below is therefore a tolerant candidate list, the price unit is left
at face value, and each parsed record carries ``kuaishou_unverified`` provenance
so the UI can warn a human before anything is published.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
import json
import re
from typing import Any
from urllib.parse import parse_qs, urlparse

from app.taobao_collect import detail, field_extractors, regexes, urls
from app.taobao_collect.regexes import (
    as_int,
    as_map,
    build_prop_entry,
    clean_text,
    empty_detail,
    fen_to_yuan,
    pick_from,
    set_detail_images,
)

KS_DETAIL_URL_MARKERS = (
    '/rest/app/kwaishop/product/c/detail/h5/componentized',
    '/rest/pc/product/c/internal/detail/h5/componentized',
    '/rest/app/kwaishop/product/c/snapshot/detail',
)
KS_ITEM_HOSTS = (
    'kwaixiaodian.com',
    'kuaishou.com',
    'chenzhongtech.com',
)
# 未验证：笔记只给了接口路径，没有 C 端商品页 URL 模板。只给 ID 时用它兜底，
# 界面会提示"建议粘贴完整商品页链接"。
KS_DETAIL_URL_TEMPLATE = (
    'https://app.kwaixiaodian.com/merchant/shop/detail?itemId={item_id}'
)
KS_RESULT_OK = 1
KS_LOGIN_REQUIRED_RESULTS = (109,)
_KS_ID_KEYS = ('itemId', 'item_id', 'id', 'productId', 'kwaiItemId', 'skuId')
_KS_TITLE_KEYS = (
    'title', 'itemTitle', 'itemName', 'name', 'goodsName', 'productName',
)
_KS_PRICE_KEYS = (
    'price', 'salePrice', 'minPrice', 'min_price', 'currentPrice', 'skuPrice',
)
_KS_ORIGIN_PRICE_KEYS = (
    'originalPrice', 'originPrice', 'marketPrice', 'maxPrice', 'linePrice',
)
_KS_IMAGE_KEYS = (
    'imageUrls', 'images', 'headImages', 'mainImages', 'imgUrls', 'picUrls',
    'carouselImages', 'imageList',
)
_KS_DESC_IMAGE_KEYS = (
    'detailImageUrls', 'detailImages', 'descImages', 'descriptionImages',
)
_KS_SOLD_KEYS = ('sales', 'soldCount', 'saleCount', 'sold', 'sellCount')
_KS_STOCK_KEYS = ('stock', 'quantity', 'stockNum', 'remainStock')
_KS_SHOP_NAME_KEYS = ('shopName', 'merchantName', 'storeName', 'sellerName')
_KS_SHOP_ID_KEYS = ('shopId', 'merchantId', 'storeId', 'sellerId')
_KS_SKU_LIST_KEYS = ('skuList', 'skus', 'skuInfoList', 'skuInfos')
_KS_SKU_PROP_KEYS = ('skuProps', 'saleProps', 'specList', 'skuSpecList')
_KS_ITEM_NODE_HINTS = (*_KS_TITLE_KEYS, *_KS_PRICE_KEYS)


@dataclass(frozen=True)
class KuaishouItemRef:
    """Normalized Kuaishou item link breakdown."""

    item_id: str
    canonical_url: str
    raw_url: str
    host: str
    url_template_used: bool = False


def is_kuaishou_detail_url(url: str) -> bool:
    """True when *url* is one of the observed KS detail endpoints."""
    text = str(url or '')
    return any(marker in text for marker in KS_DETAIL_URL_MARKERS)


def parse_kuaishou_item_url(text: str) -> KuaishouItemRef:
    """Parse a Kuaishou item link or bare item id.

    A full link is always preferred: the bare-id fallback uses
    :data:`KS_DETAIL_URL_TEMPLATE`, which is **unverified**.
    """
    raw = (text or '').strip()
    if not raw:
        raise urls.ItemUrlError('请粘贴快手商品链接或商品 ID')
    if re.fullmatch(r'\d{6,24}', raw):
        return KuaishouItemRef(
            item_id=raw,
            canonical_url=KS_DETAIL_URL_TEMPLATE.format(item_id=raw),
            raw_url=raw,
            host='app.kwaixiaodian.com',
            url_template_used=True,
        )
    match = re.search(r'https?://\S+', raw)
    url_text = match.group(0) if match else raw
    url_text = re.sub(r'[，。；！？、）】」]+$', '', url_text)
    parsed = urlparse(url_text)
    if not parsed.netloc and '.' in url_text.split('/', 1)[0]:
        url_text = f'https://{url_text}'
        parsed = urlparse(url_text)
    host = urls.public_web_host(parsed)
    if not any(
        host == base or host.endswith(f'.{base}') for base in KS_ITEM_HOSTS
    ):
        raise urls.ItemUrlError(f'不是快手小店域名：{url_text[:80]}')
    query = parse_qs(parsed.query)
    item_id = None
    for key in _KS_ID_KEYS:
        for qkey, vals in query.items():
            if qkey.casefold() != key.casefold():
                continue
            if vals and str(vals[0]).strip().isdigit():
                item_id = str(vals[0]).strip()
                break
        if item_id:
            break
    if item_id is None:
        found = re.search(r'/(\d{6,24})(?:\.html)?', parsed.path or '')
        item_id = found.group(1) if found else None
    if item_id is None:
        raise urls.ItemUrlError(f'快手链接里没有找到商品 ID：{url_text[:80]}')
    return KuaishouItemRef(
        item_id=item_id,
        canonical_url=url_text,
        raw_url=url_text,
        host=host,
    )


def _clean_ks_imgs(urls_in: Any) -> list[str]:
    return field_extractors.clean_imgs_with(
        urls_in, strip_fn=lambda u: u
    )


def _ks_price(value: Any, *, unit: str) -> str | None:
    """Return a yuan price string; ``unit`` is explicit, never guessed.

    ``unit='yuan'`` (default) takes the number at face value, ``'fen'`` divides
    by 100. The KS body shape is unverified, so the caller must decide and the
    raw value is always preserved alongside it.
    """
    text = clean_text(value)
    if text is None:
        return None
    if unit == 'fen':
        return fen_to_yuan(text)
    return text


def _find_product_node(payload: Any, depth: int = 0) -> dict[str, Any]:
    """Depth-first search for the first node that looks like a product.

    Tolerant by design: the componentized body nests its blocks under unknown
    keys, so instead of hard-coding a path we look for a mapping that carries a
    title-ish key plus a price/image-ish key.
    """
    if depth > 6:
        return {}
    if isinstance(payload, Mapping):
        node = dict(payload)
        has_title = any(clean_text(node.get(k)) for k in _KS_TITLE_KEYS)
        has_rest = any(
            node.get(k) for k in (*_KS_PRICE_KEYS, *_KS_IMAGE_KEYS)
        )
        if has_title and has_rest:
            return node
        for value in payload.values():
            found = _find_product_node(value, depth + 1)
            if found:
                return found
    elif isinstance(payload, (list, tuple)):
        for value in payload:
            found = _find_product_node(value, depth + 1)
            if found:
                return found
    return {}


def _collect_nested(payload: Any, keys: tuple[str, ...]) -> list[Any]:
    """Gather every value stored under *keys* anywhere in the payload."""
    out: list[Any] = []
    if isinstance(payload, Mapping):
        for key, value in payload.items():
            if key in keys and value:
                out.append(value)
            out.extend(_collect_nested(value, keys))
    elif isinstance(payload, (list, tuple)):
        for value in payload:
            out.extend(_collect_nested(value, keys))
    return out


def _apply_sku_tree(out: dict[str, Any], product: Mapping[str, Any]) -> None:
    """Build SKU rows/props from candidate keys (shape **unverified**)."""
    raw_props = next(
        (v for v in _collect_nested(product, _KS_SKU_PROP_KEYS)
         if isinstance(v, (list, tuple))),
        None,
    )
    sku_props: list[dict[str, Any]] = []
    sale_props: list[dict[str, Any]] = []
    if isinstance(raw_props, (list, tuple)):
        for idx, prop in enumerate(raw_props):
            pm = as_map(prop)
            values = pm.get('values') or pm.get('valueList') or ()
            if not isinstance(values, (list, tuple)):
                continue
            vals = []
            for j, value in enumerate(values):
                vm = as_map(value)
                name = pick_from((vm,), ('name', 'valueName', 'text')) or str(j)
                vid = pick_from((vm,), ('vid', 'valueId', 'id')) or str(j)
                img = pick_from((vm,), ('image', 'imageUrl', 'imgUrl'))
                vals.append({'vid': vid, 'name': name, 'image': img})
            pname = pick_from(
                (pm,), ('name', 'propName', 'propertyName')
            ) or f'规格{idx + 1}'
            sp, sl = build_prop_entry(
                pick_from((pm,), ('pid', 'propId', 'id')) or str(idx),
                pname,
                vals,
            )
            sku_props.append(sp)
            sale_props.append(sl)
    if sku_props:
        out['sku_props'] = sku_props
        out['sale_props'] = sale_props

    raw_skus = next(
        (v for v in _collect_nested(product, _KS_SKU_LIST_KEYS)
         if isinstance(v, (list, tuple))),
        None,
    )
    if not isinstance(raw_skus, (list, tuple)):
        return
    unit = str(as_map(out.get('extension_info')).get('ks_price_unit') or 'yuan')
    rows: list[dict[str, Any]] = []
    for entry in raw_skus:
        em = as_map(entry)
        sid = pick_from((em,), ('skuId', 'sku_id', 'id'))
        if not sid:
            continue
        spec_names = pick_from((em,), ('spec_names', 'specName', 'name'))
        if not spec_names:
            parts = _collect_nested(em, ('valueName', 'specValue'))
            names = [clean_text(p) for p in parts if clean_text(p)]
            spec_names = ' / '.join(names) or None
        rows.append({
            'skuId': sid,
            'propPath': pick_from((em,), ('propPath', 'properties', 'skuPath')),
            'spec_names': spec_names,
            'price': _ks_price(
                pick_from((em,), _KS_PRICE_KEYS), unit=unit
            ),
            'origin_price': _ks_price(
                pick_from((em,), _KS_ORIGIN_PRICE_KEYS), unit=unit
            ),
            'quantity': as_int(pick_from((em,), _KS_STOCK_KEYS)),
        })
    if rows:
        out['skus'] = rows


def _check_envelope(payload: Mapping[str, Any]) -> None:
    """Raise on a risk/login envelope instead of parsing an empty body."""
    result = as_int(payload.get('result'))
    if result in KS_LOGIN_REQUIRED_RESULTS:
        raise detail.DetailError(
            f'kuaishou result={result}: 需要登录或已过风控，'
            '请在浏览器里人工登录后重试（不自动绕过）'
        )
    if result is not None and result != KS_RESULT_OK:
        msg = clean_text(
            payload.get('error_msg') or payload.get('errorMsg')
            or payload.get('message')
        )
        raise detail.DetailError(
            f'kuaishou result={result}: {msg or "接口返回失败"}'
        )


def parse_kuaishou_detail(
    html_or_data: Any,
    item_id: str | int | None = None,
    *,
    source_url: str | None = None,
    detail_payload: Any = None,
    extra_ssr: Mapping[str, Any] | None = None,
    price_unit: str = 'yuan',
    guard_fn: Any = None,
) -> dict[str, Any]:
    """Parse a KS item from the captured componentized payload or HTML.

    ``price_unit`` is explicit (``'yuan'`` default, ``'fen'`` opt-in) because
    the body's unit is **unverified**; the raw number is always kept in
    ``extension_info.kuaishou_price`` so a human can check it before publish.
    """
    id_str = clean_text(item_id)
    html_text = html_or_data if isinstance(html_or_data, str) else ''
    if detail_payload is None and isinstance(html_or_data, Mapping):
        detail_payload = html_or_data
    out = empty_detail('kuaishou', id_str)
    if source_url:
        try:
            ref = parse_kuaishou_item_url(source_url)
            out['item_id'] = out['item_id'] or ref.item_id
        except urls.ItemUrlError:
            pass
    product: dict[str, Any] = {}
    if isinstance(detail_payload, Mapping):
        _check_envelope(detail_payload)
        product = _find_product_node(detail_payload)
    if not product and isinstance(extra_ssr, Mapping):
        product = _find_product_node(extra_ssr)
    if product:
        out['title'] = out['title'] or pick_from((product,), _KS_TITLE_KEYS)
        out['item_id'] = out['item_id'] or pick_from((product,), _KS_ID_KEYS)
        out['sub_title'] = out['sub_title'] or pick_from(
            (product,), ('subTitle', 'sellPoint', 'description')
        )
        if not out['images']:
            imgs: list[str] = []
            for value in _collect_nested(product, _KS_IMAGE_KEYS):
                imgs.extend(_clean_ks_imgs(value))
            set_detail_images(out, imgs)
        raw_price = pick_from((product,), _KS_PRICE_KEYS)
        out['price'] = out['price'] or _ks_price(raw_price, unit=price_unit)
        out['price_money'] = out['price_money'] or clean_text(raw_price)
        out['origin_price'] = out['origin_price'] or _ks_price(
            pick_from((product,), _KS_ORIGIN_PRICE_KEYS), unit=price_unit
        )
        out['sold'] = as_int(pick_from((product,), _KS_SOLD_KEYS))
        out['sold_vague'] = out['sold_vague'] or pick_from(
            (product,), ('salesText', 'soldText', 'salesDesc')
        )
        out['stock'] = as_int(pick_from((product,), _KS_STOCK_KEYS))
        out['shop_name'] = out['shop_name'] or pick_from(
            (product,), _KS_SHOP_NAME_KEYS
        )
        out['shop_id'] = out['shop_id'] or pick_from(
            (product,), _KS_SHOP_ID_KEYS
        )
        out['extension_info'] = {
            **as_map(out.get('extension_info')),
            'ks_price_unit': price_unit,
            'kuaishou_price': {
                'raw': clean_text(raw_price),
                'unit_assumed': price_unit,
                'verified': False,
            },
            'kuaishou_unverified': True,
        }
        _apply_sku_tree(out, product)
        desc_imgs: list[str] = []
        for value in _collect_nested(product, _KS_DESC_IMAGE_KEYS):
            desc_imgs.extend(_clean_ks_imgs(value))
        if desc_imgs:
            out['desc'] = {
                **as_map(out.get('desc')),
                'images': desc_imgs,
                'source': 'kuaishou_detail_images',
            }
        out['source'] = out['source'] or 'kuaishou_componentized'
    if html_text:
        out['title'] = out['title'] or regexes.extract_html_title(html_text)
        if not out['images']:
            set_detail_images(
                out,
                _clean_ks_imgs(
                    regexes.extract_html_images(
                        html_text,
                        alicdn_only=False,
                        include_protocol_relative=True,
                    )
                ),
            )
    if out['source'] is None:
        out['source'] = 'kuaishou_html'
    if callable(guard_fn):
        guard_fn('kuaishou', html_text, out)
    return field_extractors.sanitize_detail_payload(out)


class KuaishouDetailCapture:
    """Attach passive response capture to a live Playwright/CDP page."""

    def __init__(self) -> None:
        self.payloads: list[dict[str, Any]] = []
        self._page: Any = None
        self._has_listener = False
        self._event = asyncio.Event()
        self._tasks: set[asyncio.Task[Any]] = set()

    def attach(self, page: Any) -> KuaishouDetailCapture:
        """Install the passive init script and the response listener."""
        self._page = page
        add_init = getattr(page, 'add_init_script', None)
        if callable(add_init):
            try:
                res = add_init(KS_DETAIL_INIT_JS)
                if asyncio.iscoroutine(res):
                    task = asyncio.create_task(res)
                    self._tasks.add(task)
                    task.add_done_callback(self._tasks.discard)
            except Exception:
                pass
        on_fn = getattr(page, 'on', None)
        if callable(on_fn):
            try:
                on_fn('response', self._on_response)
                self._has_listener = True
            except Exception:
                self._has_listener = False
        try:
            page._vibe_kuaishou_capture = self
        except Exception:
            pass
        return self

    def _on_response(self, response: Any) -> None:
        url = str(getattr(response, 'url', '') or '')
        if not is_kuaishou_detail_url(url):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = loop.create_task(self._read_response(response))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _read_response(self, response: Any) -> None:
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
            if isinstance(data, Mapping):
                self.payloads.append(dict(data))
                self._event.set()
        except Exception:
            return

    async def wait(self, timeout_s: float = 5.0) -> dict[str, Any] | None:
        """Wait briefly for the page's own componentized XHR response."""
        if self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)
        if self.payloads:
            return self.best_payload()
        if not self._has_listener or timeout_s <= 0:
            return None
        try:
            await asyncio.wait_for(self._event.wait(), timeout=timeout_s)
        except TimeoutError:
            pass
        if self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)
        return self.best_payload()

    def best_payload(self) -> dict[str, Any] | None:
        """Return the richest captured payload (one with a product node)."""
        for item in reversed(self.payloads):
            if _find_product_node(item):
                return item
        return self.payloads[-1] if self.payloads else None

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
        if getattr(self._page, '_vibe_kuaishou_capture', None) is self:
            try:
                del self._page._vibe_kuaishou_capture
            except Exception:
                pass
        self._has_listener = False


KS_DETAIL_INIT_JS = r"""(() => {
  if (window.__vibeKsHooked) return;
  window.__vibeKsHooked = true;
  window.__vibe_ks_payloads = [];
  const markers = [
    '/rest/app/kwaishop/product/c/detail/h5/componentized',
    '/rest/pc/product/c/internal/detail/h5/componentized',
    '/rest/app/kwaishop/product/c/snapshot/detail',
  ];
  const isKsUrl = (u) => {
    const s = String(u || '');
    return markers.some((m) => s.indexOf(m) >= 0);
  };
  const pushPayload = (url, status, text) => {
    try {
      const parsed = typeof text === 'string' ? JSON.parse(text) : text;
      if (parsed && typeof parsed === 'object') {
        window.__vibe_ks_payloads.push(
          { url: String(url || ''), status, payload: parsed });
      }
    } catch (e) {}
  };
  if (typeof window.fetch === 'function') {
    const origFetch = window.fetch;
    window.fetch = async function(...args) {
      const resp = await origFetch.apply(this, args);
      try {
        const reqUrl = typeof args[0] === 'string'
          ? args[0] : (args[0] && args[0].url);
        if (isKsUrl(reqUrl) && resp && typeof resp.clone === 'function') {
          resp.clone().text()
            .then((t) => pushPayload(reqUrl, resp.status, t)).catch(() => {});
        }
      } catch (e) {}
      return resp;
    };
  }
  if (typeof XMLHttpRequest !== 'undefined' && XMLHttpRequest.prototype) {
    const origOpen = XMLHttpRequest.prototype.open;
    const origSend = XMLHttpRequest.prototype.send;
    XMLHttpRequest.prototype.open = function(method, url, ...rest) {
      this.__vibeUrl = String(url || '');
      return origOpen.call(this, method, url, ...rest);
    };
    XMLHttpRequest.prototype.send = function(...args) {
      try {
        if (isKsUrl(this.__vibeUrl)) {
          this.addEventListener('load', () => {
            pushPayload(this.__vibeUrl, this.status, this.responseText);
          });
        }
      } catch (e) {}
      return origSend.apply(this, args);
    };
  }
})();"""


async def collect_kuaishou_detail(
    page_or_html: Any,
    item_id: str | int | None = None,
    *,
    source_url: str | None = None,
    detail_payload: Any = None,
    price_unit: str = 'yuan',
    guard_fn: Any = None,
) -> dict[str, Any]:
    """Collect a KS item via live passive XHR capture, URL, or static HTML."""
    from app.taobao_collect import desc_decrypt  # noqa: PLC0415

    id_str = clean_text(item_id)
    target = source_url or (
        KS_DETAIL_URL_TEMPLATE.format(item_id=id_str) if id_str else None
    )
    js_expr = (
        '(() => ({href: location.href || null, '
        'ksPayloads: window.__vibe_ks_payloads || null}))()'
    )
    pre_capture = getattr(page_or_html, '_vibe_kuaishou_capture', None)
    own_capture: KuaishouDetailCapture | None = None
    is_live = not isinstance(page_or_html, str) and page_or_html is not None
    if detail_payload is None and pre_capture is None and is_live:
        if callable(getattr(page_or_html, 'on', None)) or callable(
            getattr(page_or_html, 'add_init_script', None)
        ):
            own_capture = KuaishouDetailCapture().attach(page_or_html)
    capture = pre_capture or own_capture
    try:
        ev, html_text = await desc_decrypt.read_page_or_html(
            page_or_html, None, js_expr, target
        )
        if detail_payload is None and capture is not None:
            detail_payload = await capture.wait(timeout_s=5.0)
        if detail_payload is None and isinstance(ev, Mapping):
            hooked = ev.get('ksPayloads')
            if isinstance(hooked, list):
                rows = [r.get('payload') for r in hooked
                        if isinstance(r, Mapping)]
                detail_payload = next(
                    (p for p in reversed(rows) if _find_product_node(p)),
                    rows[-1] if rows else None,
                )
    finally:
        if own_capture is not None:
            own_capture.detach()

    eff_url = source_url or (
        clean_text(ev.get('href')) if isinstance(ev, Mapping) else None
    )
    if not eff_url and page_or_html is not None:
        purl = getattr(page_or_html, 'url', None)
        if isinstance(purl, str) and purl not in ('', 'about:blank'):
            eff_url = purl
    payload = html_text or (
        page_or_html if isinstance(page_or_html, Mapping) else ''
    )
    return parse_kuaishou_detail(
        payload,
        id_str,
        source_url=eff_url,
        detail_payload=detail_payload,
        extra_ssr=ev if isinstance(ev, Mapping) else None,
        price_unit=price_unit,
        guard_fn=guard_fn,
    )
