"""Live-browser passive XHR/fetch capture for Douyin pack/h5 SKU responses.

Static ``haohuo.jinritemai.com`` HTML carries no SKU tree: the page fires its
own signed ``POST /aweme/v2/shop/promotion/pack/h5/`` (or ``pack/detail/``)
request via CSR. This module passively observes those responses on a live
Playwright page without ever forging signatures or bypassing anti-bot checks.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
import json
from typing import Any
from urllib.parse import parse_qs, urlparse

from app.taobao_collect import field_extractors, regexes, urls
from app.taobao_collect.regexes import (
    as_int,
    as_map,
    clean_text,
    empty_detail,
    fen_to_yuan,
    pick_from,
    set_detail_images,
)

DOUYIN_PACK_URL_MARKERS = (
    '/aweme/v2/shop/promotion/pack/h5/',
    '/aweme/v2/shop/promotion/pack/detail/',
)

DOUYIN_PACK_INIT_JS = r"""(() => {
  if (window.__vibeDouyinHooked) return;
  window.__vibeDouyinHooked = true;
  window.__vibe_douyin_packs = [];
  const isPackUrl = (u) => {
    const s = String(u || '');
    return s.indexOf('/aweme/v2/shop/promotion/pack/h5/') >= 0
      || s.indexOf('/aweme/v2/shop/promotion/pack/detail/') >= 0;
  };
  const pushPayload = (url, status, text) => {
    try {
      const parsed = typeof text === 'string' ? JSON.parse(text) : text;
      if (parsed && typeof parsed === 'object') {
        window.__vibe_douyin_packs.push({ url: String(url || ''), status, payload: parsed });
      }
    } catch (e) {}
  };
  if (typeof window.fetch === 'function') {
    const origFetch = window.fetch;
    window.fetch = async function(...args) {
      const resp = await origFetch.apply(this, args);
      try {
        const reqUrl = typeof args[0] === 'string' ? args[0] : (args[0] && args[0].url);
        if (isPackUrl(reqUrl) && resp && typeof resp.clone === 'function') {
          resp.clone().text().then((t) => pushPayload(reqUrl, resp.status, t)).catch(() => {});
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
        if (isPackUrl(this.__vibeUrl)) {
          this.addEventListener('load', () => {
            pushPayload(this.__vibeUrl, this.status, this.responseText);
          });
        }
      } catch (e) {}
      return origSend.apply(this, args);
    };
  }
})();"""


def is_douyin_pack_url(url: str) -> bool:
    """True when *url* targets a Douyin promotion pack endpoint."""
    text = str(url or '')
    return any(marker in text for marker in DOUYIN_PACK_URL_MARKERS)


def pick_best_pack_payload(candidates: list[Any]) -> dict[str, Any] | None:
    """Prefer a payload carrying ``page_meta``/``promotion_h5``, else newest."""
    dicts = [dict(c) for c in candidates if isinstance(c, Mapping)]
    for item in reversed(dicts):
        dn = item.get('data') if isinstance(item.get('data'), Mapping) else {}
        if (
            'promotion_h5' in item
            or 'page_meta' in item
            or 'promotion_h5' in dn
            or 'page_meta' in dn
        ):
            return item
    return dicts[-1] if dicts else None


class DouyinPackCapture:
    """Attach passive response capture to a live Playwright page."""

    def __init__(self) -> None:
        self.payloads: list[dict[str, Any]] = []
        self._page: Any = None
        self._has_listener = False
        self._event = asyncio.Event()
        self._tasks: set[asyncio.Task[Any]] = set()

    def attach(self, page: Any) -> DouyinPackCapture:
        """Install passive init script and Playwright response listener."""
        self._page = page
        add_init = getattr(page, 'add_init_script', None)
        if callable(add_init):
            try:
                res = add_init(DOUYIN_PACK_INIT_JS)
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
            page._vibe_douyin_capture = self
        except Exception:
            pass
        return self

    def _on_response(self, response: Any) -> None:
        url = str(getattr(response, 'url', '') or '')
        if not is_douyin_pack_url(url):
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

    async def wait(self, timeout_s: float = 3.0) -> dict[str, Any] | None:
        """Wait briefly for a live pack XHR response when listener is active."""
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
        """Return the richest captured pack payload, if any."""
        return pick_best_pack_payload(self.payloads)

    def detach(self) -> None:
        """Detach response listener and page reference cleanly."""
        if self._page is None:
            return
        rm_fn = getattr(self._page, 'remove_listener', None)
        if self._has_listener and callable(rm_fn):
            try:
                rm_fn('response', self._on_response)
            except Exception:
                pass
        if getattr(self._page, '_vibe_douyin_capture', None) is self:
            try:
                del self._page._vibe_douyin_capture
            except Exception:
                pass
        self._has_listener = False


def _clean_douyin_imgs(urls_in: Any) -> list[str]:
    from app.taobao_collect import detail  # noqa: PLC0415

    return field_extractors.clean_imgs_with(
        urls_in, strip_fn=detail.strip_cdn_suffix
    )


def _html_douyin_imgs(html_text: str) -> list[str]:
    return _clean_douyin_imgs(
        regexes.extract_html_images(
            html_text, alicdn_only=False, include_protocol_relative=True
        )
    )


def _apply_goods_detail(gd: Mapping[str, Any], out: dict[str, Any]) -> None:
    out['title'] = out['title'] or clean_text(gd.get('title'))
    if not out['images']:
        set_detail_images(
            out,
            _clean_douyin_imgs(
                as_map(gd.get('img')).get('url_list') or gd.get('imgs')
            ),
        )
    field_extractors.mark_image_manifests(out, as_map(gd.get('img')), gd, clean=_clean_douyin_imgs, square_keys=('url_list', 'imgs'))
    if not out['price']:
        out['price'] = fen_to_yuan(gd.get('min_price'))
        out['price_money'] = clean_text(gd.get('min_price'))
    out['origin_price'] = out['origin_price'] or fen_to_yuan(
        gd.get('max_price')
    )
    sales = gd.get('sales')
    if out['sold'] is None:
        out['sold'] = as_int(sales)
    out['sold_vague'] = out['sold_vague'] or clean_text(sales)
    if not out['item_id'] and isinstance(gd.get('detail_schema'), str):
        qs = parse_qs(urlparse(gd['detail_schema']).query)
        out['item_id'] = next(
            (
                clean_text(qs[k][0])
                for k in ('promotion_id', 'product_id')
                if qs.get(k)
            ),
            None,
        )
    out['source'] = out['source'] or 'douyin_goods_detail'


def _apply_ssr_data(
    data: Mapping[str, Any], out: dict[str, Any], src: str
) -> None:
    product = as_map(
        data.get('product_info')
        or data.get('goods_info')
        or data.get('goods')
        or as_map(data.get('loaderData')).get('product')
    ) or (dict(data) if 'title' in data else {})
    if not product:
        return
    out['title'] = out['title'] or pick_from(
        (product,), ('title', 'goods_name')
    )
    if not out['images']:
        set_detail_images(
            out,
            _clean_douyin_imgs(
                product.get('images') or product.get('img_list')
            ),
        )
    field_extractors.mark_image_manifests(out, product, clean=_clean_douyin_imgs, square_keys=('images', 'img_list'))
    out['price'] = out['price'] or fen_to_yuan(
        product.get('min_price') or product.get('price')
    )
    out['source'] = out['source'] or src


def parse_douyin_detail(
    html_or_data: Any,
    item_id: str | int | None = None,
    *,
    source_url: str | None = None,
    pack_payload: Any = None,
    extra_ssr: Mapping[str, Any] | None = None,
    guard_fn: Any = None,
) -> dict[str, Any]:
    """Parse Douyin detail from ``pack_payload``, ``goods_detail=``, or SSR.

    ``haohuo.jinritemai.com`` loads SKU/price via CSR
    ``POST /aweme/v2/shop/promotion/pack/h5/`` signed in-page; static HTML
    alone yields no SKU tree without live XHR capture or ``pack_payload``.
    """
    from app.taobao_collect import detail  # noqa: PLC0415

    id_str = clean_text(item_id)
    html_text = html_or_data if isinstance(html_or_data, str) else ''
    if pack_payload is None and isinstance(html_or_data, Mapping):
        pack_payload = html_or_data
    out = empty_detail('douyin', id_str)
    pack_ok, pack_err = regexes.parse_douyin_pack(
        pack_payload,
        out,
        clean_imgs=_clean_douyin_imgs,
        strip_img=detail.strip_cdn_suffix,
    )
    if out.get('props'):
        out['props'] = field_extractors.normalise_props_any(out['props'])

    gd: dict[str, Any] | None = None
    if source_url:
        try:
            pu = urls.parse_item_url(source_url)
            out['item_id'] = out['item_id'] or pu.item_id
            gd = pu.extra.get('goods_detail')
        except urls.ItemUrlError:
            qs = parse_qs(urlparse(source_url).query)
            if qs.get('goods_detail'):
                gd = urls.decode_goods_detail(qs['goods_detail'][0])
    if isinstance(gd, Mapping):
        _apply_goods_detail(gd, out)

    if html_text:
        if (rd := regexes.extract_render_data(html_text)) is not None:
            _apply_ssr_data(rd, out, 'douyin_render_data')
        router = regexes.extract_js_object(html_text, '_ROUTER_DATA')
        if isinstance(router, Mapping):
            _apply_ssr_data(router, out, 'douyin_router_data')
        out['title'] = out['title'] or regexes.extract_html_title(html_text)
        if not out['images']:
            set_detail_images(out, _html_douyin_imgs(html_text))

    if isinstance(extra_ssr, Mapping):
        if isinstance(extra_ssr.get('routerData'), Mapping):
            _apply_ssr_data(extra_ssr['routerData'], out, 'douyin_router_data')
        if isinstance(extra_ssr.get('renderData'), str):
            rd = regexes.decode_url_json(extra_ssr['renderData'])
            if isinstance(rd, Mapping):
                _apply_ssr_data(rd, out, 'douyin_render_data')

    if not pack_ok and pack_err and out['source'] is None:
        raise detail.DetailError(f'douyin pack_h5 error: {pack_err}')
    if out['source'] is None:
        out['source'] = 'douyin_html'
    extra_nodes = tuple(n for n in (pack_payload, gd) if isinstance(n, Mapping))
    if extra_nodes:
        field_extractors.apply_collected_extras(
            out,
            extra_nodes[0],
            extra_nodes=extra_nodes[1:],
            strip_fn=detail.strip_cdn_suffix,
            clean_urls_fn=_clean_douyin_imgs,
        )
    if callable(guard_fn):
        guard_fn('douyin', html_text, out)
    return field_extractors.sanitize_detail_payload(out)


async def collect_douyin_detail(
    page_or_html: Any,
    item_id: str | int | None = None,
    *,
    source_url: str | None = None,
    pack_payload: Any = None,
    guard_fn: Any = None,
) -> dict[str, Any]:
    """Collect Douyin/Haohuo item via live pack XHR capture, URL, or SSR."""
    from app.taobao_collect import desc_decrypt  # noqa: PLC0415

    id_str = clean_text(item_id)
    target = source_url or (
        'https://haohuo.jinritemai.com/ecommerce/trade/detail/'
        f'index.html?id={id_str}'
        if id_str
        else None
    )
    js_expr = (
        '(() => ({href: location.href || null, '
        'packPayloads: window.__vibe_douyin_packs || null, '
        'routerData: window._ROUTER_DATA || null, '
        'renderData: document.getElementById("RENDER_DATA")?.textContent '
        '|| null}))()'
    )
    pre_capture = getattr(page_or_html, '_vibe_douyin_capture', None)
    own_capture: DouyinPackCapture | None = None
    is_live = not isinstance(page_or_html, str) and page_or_html is not None
    if pack_payload is None and pre_capture is None and is_live:
        if callable(getattr(page_or_html, 'on', None)) or callable(
            getattr(page_or_html, 'add_init_script', None)
        ):
            own_capture = DouyinPackCapture().attach(page_or_html)
    capture = pre_capture or own_capture
    try:
        ev, html_text = await desc_decrypt.read_page_or_html(
            page_or_html, None, js_expr, target
        )
        if pack_payload is None and capture is not None:
            pack_payload = await capture.wait(timeout_s=3.0)
        if pack_payload is None and isinstance(ev, Mapping):
            hooked = ev.get('packPayloads')
            if isinstance(hooked, list):
                pack_payload = pick_best_pack_payload([
                    row.get('payload')
                    for row in hooked
                    if isinstance(row, Mapping)
                ])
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
    return parse_douyin_detail(
        payload,
        id_str,
        source_url=eff_url,
        pack_payload=pack_payload,
        extra_ssr=ev if isinstance(ev, Mapping) else None,
        guard_fn=guard_fn,
    )
