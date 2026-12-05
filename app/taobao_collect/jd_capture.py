"""Live-browser passive XHR capture for JD (京东) item detail responses.

``item.jd.com`` is client-rendered: the page signs its own
``api.m.jd.com/?functionId=pc_detailpage_wareBusiness`` call with ``h5st``
(5.2/5.3) plus ``x-api-eid-token``. This module forges no signature and
bypasses no challenge — it only observes the page's own responses, the route
``douyin_capture`` takes for Douyin. Two generations are handled (笔记
其他平台-野路子端点.md §1.1): the 2023 ``wareInfo``/``shopInfo``/``stockInfo``
VO and the 2026 ``skuHeadVO``/``mainImageVO``/``colorSizeVO`` VO, whose names
were cross-checked against the public passive-intercept adapter
``openweb-org/openweb`` ``src/sites/jd/adapters/jd-global-api.ts``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
import json
import re
from typing import Any
from urllib.parse import parse_qs, urlparse

from app.taobao_collect import field_extractors, regexes, urls
from app.taobao_collect.regexes import (
    as_int,
    as_map,
    build_prop_entry,
    clean_text,
    empty_detail,
    pick_from,
    set_detail_images,
)

JD_DETAIL_FUNCTION_IDS = (
    'pc_detailpage_wareBusiness', 'wareBusiness', 'getWareBusiness',
)
JD_DESC_FUNCTION_IDS = ('pc_description_channel',)
JD_COMMENT_FUNCTION_IDS = ('getLegoWareDetailComment',)
JD_IMG_CDN = 'https://img14.360buyimg.com/n1/'
JD_ITEM_HOSTS = (
    'item.jd.com', 'item.m.jd.com', 'npcitem.jd.hk', 'item.jd.hk',
    'mitem.jd.hk',
)
_JD_SKU_PATH_RE = re.compile(r'/(?:product/)?(\d{6,24})(?:\.html)?')
_JD_PRICE_RE = re.compile(r'(\d+(?:\.\d{1,2})?)')
_JD_IMG_ENTRY_KEYS = (
    'imageUrl', 'bigUrl', 'fullImageUrl', 'url', 'picUrl', 'image', 'src',
)


@dataclass(frozen=True)
class JdItemRef:
    """Normalized JD item link breakdown (``skuId`` is the item id)."""

    sku_id: str
    canonical_url: str
    raw_url: str
    host: str


def jd_function_id(url: str) -> str | None:
    """Return the ``functionId`` query parameter of a JD API url."""
    try:
        query = parse_qs(urlparse(str(url or '')).query)
    except ValueError:
        return None
    vals = query.get('functionId')
    return str(vals[0]) if vals and vals[0] else None


def is_jd_detail_url(url: str) -> bool:
    """True when *url* is a JD ware-detail API call the page signed itself."""
    fid = jd_function_id(url)
    return fid in JD_DETAIL_FUNCTION_IDS


def is_jd_desc_url(url: str) -> bool:
    """True when *url* is the JD图文详情 (description channel) call."""
    return jd_function_id(url) in JD_DESC_FUNCTION_IDS


def is_jd_comment_url(url: str) -> bool:
    """True when *url* is the JD comment summary call."""
    return jd_function_id(url) in JD_COMMENT_FUNCTION_IDS


def is_jd_capture_url(url: str) -> bool:
    """True for any JD response this module passively observes."""
    return is_jd_detail_url(url) or is_jd_desc_url(url) or is_jd_comment_url(url)


def parse_jd_item_url(text: str) -> JdItemRef:
    """Parse a JD item link or bare SKU id into a :class:`JdItemRef`.

    Accepts ``item.jd.com/{sku}.html``, ``item.m.jd.com/product/{sku}.html``,
    the ``.jd.hk`` mirrors, and a bare numeric SKU. Raises
    :class:`app.taobao_collect.urls.ItemUrlError` for anything else so callers
    can handle every platform's link errors the same way.
    """
    raw = (text or '').strip()
    if not raw:
        raise urls.ItemUrlError('请粘贴京东商品链接或 SKU ID')
    if re.fullmatch(r'\d{6,24}', raw):
        return JdItemRef(
            sku_id=raw,
            canonical_url=f'https://item.jd.com/{raw}.html',
            raw_url=raw,
            host='item.jd.com',
        )
    match = re.search(r'https?://\S+', raw)
    url_text = match.group(0) if match else raw
    url_text = re.sub(r'[，。；！？、）】」]+$', '', url_text)
    parsed = urlparse(url_text)
    if not parsed.netloc and '.' in url_text.split('/', 1)[0]:
        parsed = urlparse(f'https://{url_text}')
    host = urls.public_web_host(parsed)
    if not any(
        host == base or host.endswith(f'.{base}') for base in JD_ITEM_HOSTS
    ):
        raise urls.ItemUrlError(f'不是京东商品域名：{url_text[:80]}')
    query = parse_qs(parsed.query)
    sku_id = next(
        (str(v[0]).strip() for k in ('skuId', 'skuid', 'sku', 'id', 'wareId')
         if (v := query.get(k)) and str(v[0]).strip().isdigit()), None)
    if sku_id is None:
        found = _JD_SKU_PATH_RE.search(parsed.path or '')
        sku_id = found.group(1) if found else None
    if sku_id is None:
        raise urls.ItemUrlError(f'京东链接里没有找到 SKU ID：{url_text[:80]}')
    return JdItemRef(
        sku_id=sku_id,
        canonical_url=f'https://item.jd.com/{sku_id}.html',
        raw_url=url_text,
        host=host,
    )


def jd_image_url(value: Any) -> str:
    """Normalize a JD image path (``jfs/...`` or ``//img...``) to a full URL."""
    text = clean_text(value) or ''
    if not text or text.startswith('data:'):
        return ''
    if text.startswith('//'):
        return f'https:{text}'
    if text.startswith(('http://', 'https://')):
        return text
    return f'{JD_IMG_CDN}{text.lstrip("/")}'


def _clean_jd_imgs(urls_in: Any) -> list[str]:
    rows = [
        pick_from((r,), _JD_IMG_ENTRY_KEYS) if isinstance(r, Mapping) else r
        for r in urls_in
    ] if isinstance(urls_in, (list, tuple)) else []
    return field_extractors.clean_imgs_with(rows, strip_fn=jd_image_url)


def _html_jd_imgs(html_text: str) -> list[str]:
    found = regexes.extract_html_images(
        html_text, alicdn_only=False, include_protocol_relative=True
    )
    return [
        u
        for u in _clean_jd_imgs(found)
        if '360buyimg.com' in u or 'jd.com' in u
    ]


def _price_text(value: Any) -> str | None:
    """JD prices arrive as yuan strings (``499.00``), never fen."""
    text = clean_text(value)
    if text is None:
        return None
    found = _JD_PRICE_RE.search(text.replace(',', ''))
    return found.group(1) if found else text


def _category_from_jd(raw: Any) -> tuple[str | None, str | None, list[str]]:
    """Split JD ``category`` (``670;677;11303``) or ``cat`` list into ids."""
    if isinstance(raw, (list, tuple)):
        parts = [clean_text(v) for v in raw if clean_text(v)]
    else:
        text = clean_text(raw) or ''
        parts = [p for p in re.split(r'[;,|]', text) if p]
    if not parts:
        return None, None, []
    return parts[-1], parts[0], parts


def _apply_sku_groups(
    out: dict[str, Any], groups: Any, *, price_map: Mapping[str, Any]
) -> None:
    """Build ``sku_props`` / ``sale_props`` / ``skus`` from colorSize groups.

    ``colorSizeList[].buttons[]`` carries ``skuId``/``text``/``fullImageUrl``
    (verified against the public openweb adapter). The group label key and any
    per-SKU price map are **unverified**, so they are read opportunistically
    and the SKU price stays empty when absent.
    """
    if not isinstance(groups, (list, tuple)):
        return
    sku_props: list[dict[str, Any]] = []
    sale_props: list[dict[str, Any]] = []
    skus: list[dict[str, Any]] = []
    for idx, group in enumerate(groups):
        gm = as_map(group)
        buttons = gm.get('buttons') or gm.get('values') or ()
        if not isinstance(buttons, (list, tuple)):
            continue
        vals: list[dict[str, Any]] = []
        for j, button in enumerate(buttons):
            bm = as_map(button)
            text = pick_from((bm,), ('text', 'name', 'valueName')) or str(j)
            vid = pick_from((bm,), ('skuId', 'vid', 'id')) or str(j)
            img = jd_image_url(
                bm.get('fullImageUrl') or bm.get('imageUrl') or bm.get('image')
            )
            vals.append({'vid': vid, 'name': text, 'image': img or None})
            row_price = price_map.get(vid)
            skus.append({
                'skuId': vid,
                'propPath': f'{idx}:{j}',
                'spec_names': text,
                'price': _price_text(
                    as_map(row_price).get('p') or row_price
                ),
                'origin_price': _price_text(as_map(row_price).get('op')),
                'quantity': as_int(bm.get('stock') or bm.get('quantity')),
            })
        if not vals:
            continue
        pname = pick_from(
            (gm,), ('name', 'title', 'propName', 'labelName')
        ) or f'规格{idx + 1}'
        sp, sl = build_prop_entry(str(idx), pname, vals)
        sku_props.append(sp)
        sale_props.append(sl)
    if sku_props:
        out['sku_props'] = sku_props
        out['sale_props'] = sale_props
    if skus:
        out['skus'] = skus


def _apply_ware_2026(out: dict[str, Any], ware: Mapping[str, Any]) -> None:
    """Populate *out* from the 2026 ``*VO`` generation."""
    head = as_map(ware.get('skuHeadVO'))
    shop = as_map(ware.get('itemShopInfo'))
    price = as_map(ware.get('price'))
    stock = as_map(ware.get('stockVO'))
    main_img = as_map(ware.get('mainImageVO'))
    color_size = as_map(ware.get('colorSizeVO'))
    attrs = as_map(ware.get('productAttributeVO')).get('attributes')
    crumbs = as_map(ware.get('crumbInfoVO')).get('crumbs')

    out['title'] = out['title'] or pick_from(
        (head, ware), ('skuTitle', 'title', 'wname')
    )
    out['sub_title'] = out['sub_title'] or pick_from(
        (head,), ('subTitle', 'ad', 'sellingPoint')
    )
    out['item_id'] = out['item_id'] or pick_from(
        (head, ware), ('skuId', 'wareId')
    )
    carousel = main_img.get('carouselArea')
    if not out['images']:
        set_detail_images(out, _clean_jd_imgs(carousel))
        if isinstance(carousel, list) and carousel:
            out['image_list_sources'] = {'images': 'mainImageVO.carouselArea'}
    field_extractors.mark_image_manifests(
        out, main_img, clean=_clean_jd_imgs, square_keys=('carouselArea',)
    )
    out['price'] = out['price'] or _price_text(price.get('p'))
    out['origin_price'] = out['origin_price'] or _price_text(price.get('op'))
    out['price_money'] = out['price_money'] or clean_text(price.get('m'))
    out['shop_id'] = out['shop_id'] or pick_from((shop,), ('shopId',))
    out['shop_name'] = out['shop_name'] or pick_from((shop,), ('shopName',))
    out['seller_id'] = out['seller_id'] or pick_from(
        (shop, ware), ('venderId', 'vendorId')
    )
    out['stock_text'] = out['stock_text'] or pick_from(
        (stock,), ('stockStateName', 'stockDesc')
    )
    if out['on_sale'] is None and out['stock_text']:
        out['on_sale'] = '无货' not in out['stock_text']
    if isinstance(attrs, (list, tuple)):
        props = [
            {'name': clean_text(a.get('labelName')),
             'value': clean_text(a.get('labelValue'))}
            for a in map(as_map, attrs)
            if clean_text(a.get('labelName'))
        ]
        if props:
            out['props'] = field_extractors.normalise_props_any(props)
        brand = next((p['value'] for p in props if p['name'] == '品牌'), None)
        if brand:
            out['extension_info'] = {
                **as_map(out.get('extension_info')), 'brand_name': brand,
            }
    if isinstance(crumbs, (list, tuple)):
        names = [n for c in map(as_map, crumbs)
                 if (n := clean_text(c.get('text') or c.get('name')))]
        if names:
            out['category_path'] = names
            out['category_name'] = out['category_name'] or names[-1]
    sku_price_map = as_map(
        ware.get('skuPriceInfo') or color_size.get('skuPriceMap')
    )
    _apply_sku_groups(
        out, color_size.get('colorSizeList'), price_map=sku_price_map
    )
    if any(
        k in ware
        for k in ('skuHeadVO', 'mainImageVO', 'colorSizeVO', 'itemShopInfo')
    ):
        out['source'] = out['source'] or 'jd_ware_vo_2026'


def _apply_ware_2023(out: dict[str, Any], ware: Mapping[str, Any]) -> None:
    """Populate *out* from the 2023 ``wareInfo`` generation."""
    info = as_map(ware.get('wareInfo'))
    shop = as_map(as_map(ware.get('shopInfo')).get('shop'))
    price = as_map(ware.get('price'))
    stock = as_map(ware.get('stockInfo'))
    if not info and not shop:
        return
    out['title'] = out['title'] or pick_from((info,), ('wname', 'title'))
    out['item_id'] = out['item_id'] or pick_from((info, price), ('wareId', 'id'))
    if not out['images']:
        raw_imgs = info.get('images')
        if not isinstance(raw_imgs, (list, tuple)):
            raw_imgs = [info.get('imageurl')]
        set_detail_images(out, _clean_jd_imgs(raw_imgs))
    out['price'] = out['price'] or _price_text(price.get('p'))
    out['origin_price'] = out['origin_price'] or _price_text(price.get('op'))
    out['price_money'] = out['price_money'] or clean_text(price.get('m'))
    out['shop_id'] = out['shop_id'] or pick_from((shop, info), ('shopId',))
    out['shop_name'] = out['shop_name'] or pick_from((shop,), ('name',))
    out['seller_id'] = out['seller_id'] or pick_from(
        (info, shop), ('venderId',)
    )
    out['brand_value_id'] = out['brand_value_id'] or pick_from(
        (info,), ('brandId',)
    )
    cat, root, path = _category_from_jd(info.get('category'))
    out['category_id'] = out['category_id'] or cat
    out['root_category_id'] = out['root_category_id'] or root
    if path:
        out['category_path'] = out['category_path'] or path
    out['stock_text'] = out['stock_text'] or pick_from(
        (stock,), ('stockDesc',)
    )
    if out['on_sale'] is None and stock.get('isStock') is not None:
        out['on_sale'] = bool(stock.get('isStock'))
    ware_map = as_map(info.get('wareInfoMap'))
    out['spu_id'] = out['spu_id'] or clean_text(ware_map.get('main_sku_id'))
    sale_attrs = ware_map.get('sale_attributes')
    if isinstance(sale_attrs, str):
        try:
            sale_attrs = json.loads(sale_attrs)
        except ValueError:
            sale_attrs = None
    if isinstance(sale_attrs, (list, tuple)) and not out['skus']:
        # ``sale_attributes`` shape is **unverified** (笔记只给了键名).
        rows = []
        for entry in sale_attrs:
            em = as_map(entry)
            sid = pick_from((em,), ('skuId', 'sku_id', 'id'))
            if not sid:
                continue
            rows.append({
                'skuId': sid,
                'propPath': clean_text(em.get('propPath')),
                'spec_names': pick_from((em,), ('name', 'spec_names')),
                'price': _price_text(em.get('price') or em.get('p')),
                'quantity': as_int(em.get('stock') or em.get('quantity')),
            })
        if rows:
            out['skus'] = rows
    out['source'] = out['source'] or 'jd_ware_vo_2023'


def _apply_page_config(out: dict[str, Any], cfg: Mapping[str, Any]) -> None:
    """Read the pre-2024 in-page ``var pageConfig = {product: {...}}``."""
    product = as_map(cfg.get('product'))
    if not product:
        return
    out['item_id'] = out['item_id'] or pick_from(
        (product,), ('skuid', 'skuId', 'wareId')
    )
    out['title'] = out['title'] or pick_from((product,), ('name', 'wname'))
    out['shop_id'] = out['shop_id'] or pick_from((product,), ('shopId',))
    out['seller_id'] = out['seller_id'] or pick_from(
        (product,), ('venderId', 'vendorId')
    )
    cat, root, path = _category_from_jd(product.get('cat'))
    out['category_id'] = out['category_id'] or cat
    out['root_category_id'] = out['root_category_id'] or root
    if path:
        out['category_path'] = out['category_path'] or path
    out['source'] = out['source'] or 'jd_page_config'


def _page_config_ids(html_text: str) -> dict[str, Any]:
    """``var pageConfig`` is JS, not JSON: pull its id fields by regex."""
    idx = html_text.find('pageConfig')
    if idx < 0:
        return {}
    pairs = re.findall(
        r'\b(skuid|shopId|venderId)\s*:\s*["\']?(\d{1,24})',
        html_text[idx:idx + 4000], re.I)
    return {k: v for k, v in pairs}


def _apply_desc_payload(out: dict[str, Any], payload: Any) -> None:
    """Merge the ``pc_description_channel`` 图文详情 into ``desc``."""
    node = payload
    if isinstance(node, Mapping):
        node = next(
            (node[k] for k in ('data', 'result', 'description')
             if isinstance(node.get(k), (Mapping, list))), node)
    imgs: list[str] = []
    html_text: str | None = None
    if isinstance(node, Mapping):
        html_text = next(
            (node[k] for k in ('content', 'html', 'desc', 'description')
             if isinstance(node.get(k), str) and '<' in node[k]), None)
        for key in ('images', 'imageList', 'detailImages', 'contentList'):
            imgs.extend(_clean_jd_imgs(node.get(key)))
    elif isinstance(node, (list, tuple)):
        imgs.extend(_clean_jd_imgs(node))
    elif isinstance(node, str) and '<' in node:
        html_text = node
    if html_text:
        imgs.extend(_html_jd_imgs(html_text))
    desc = as_map(out.get('desc'))
    merged = list(dict.fromkeys(
        u for u in [*(desc.get('images') or []), *imgs] if u))
    if merged or html_text:
        out['desc'] = {
            **desc,
            'images': merged,
            'html': desc.get('html') or html_text,
            'source': 'jd_pc_description_channel',
        }


def _apply_comment_payload(out: dict[str, Any], payload: Any) -> None:
    """Keep the comment summary as provenance, never as a sales number."""
    if not isinstance(payload, Mapping):
        return
    summary = {
        'all_count_text': clean_text(
            payload.get('allCntStr') or payload.get('allCnt')),
        'good_rate': clean_text(payload.get('goodRate')),
    }
    tags = payload.get('semanticTagList')
    if isinstance(tags, (list, tuple)):
        summary['tags'] = [
            {'name': clean_text(t.get('name')), 'count': as_int(t.get('count'))}
            for t in map(as_map, tags)
        ][:20]
    if any(v for v in summary.values()):
        out['extension_info'] = {
            **as_map(out.get('extension_info')), 'jd_comment': summary,
        }


def pick_best_jd_payload(candidates: list[Any]) -> dict[str, Any] | None:
    """Prefer a ware payload that actually carries a title/price node."""
    dicts = [dict(c) for c in candidates if isinstance(c, Mapping)]
    for item in reversed(dicts):
        if any(k in item for k in ('skuHeadVO', 'wareInfo', 'price')):
            return item
    return dicts[-1] if dicts else None


class JdDetailCapture:
    """Attach passive response capture to a live Playwright/CDP page."""

    def __init__(self) -> None:
        self.ware_payloads: list[dict[str, Any]] = []
        self.desc_payloads: list[dict[str, Any]] = []
        self.comment_payloads: list[dict[str, Any]] = []
        self._page: Any = None
        self._has_listener = False
        self._event = asyncio.Event()
        self._tasks: set[asyncio.Task[Any]] = set()

    def attach(self, page: Any) -> JdDetailCapture:
        """Install the passive init script and the response listener."""
        self._page = page
        add_init = getattr(page, 'add_init_script', None)
        if callable(add_init):
            try:
                res = add_init(JD_DETAIL_INIT_JS)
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
            page._vibe_jd_capture = self
        except Exception:
            pass
        return self

    def _on_response(self, response: Any) -> None:
        url = str(getattr(response, 'url', '') or '')
        if not is_jd_capture_url(url):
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
            if not isinstance(data, Mapping):
                return
            if is_jd_desc_url(url):
                self.desc_payloads.append(dict(data))
            elif is_jd_comment_url(url):
                self.comment_payloads.append(dict(data))
            else:
                self.ware_payloads.append(dict(data))
            self._event.set()
        except Exception:
            return

    async def wait(self, timeout_s: float = 5.0) -> dict[str, Any] | None:
        """Wait briefly for the page's own ware-detail XHR response."""
        if self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)
        if self.ware_payloads:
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
        """Return the richest captured ware payload, if any."""
        return pick_best_jd_payload(self.ware_payloads)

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
        if getattr(self._page, '_vibe_jd_capture', None) is self:
            try:
                del self._page._vibe_jd_capture
            except Exception:
                pass
        self._has_listener = False


JD_DETAIL_INIT_JS = r"""(() => {
  if (window.__vibeJdHooked) return;
  window.__vibeJdHooked = true;
  window.__vibe_jd_payloads = [];
  const ids = ['pc_detailpage_wareBusiness', 'wareBusiness',
    'getWareBusiness', 'pc_description_channel',
    'getLegoWareDetailComment'];
  const isJdUrl = (u) => {
    const s = String(u || '');
    return ids.some((id) => s.indexOf('functionId=' + id) >= 0);
  };
  const pushPayload = (url, status, text) => {
    try {
      const parsed = typeof text === 'string' ? JSON.parse(text) : text;
      if (parsed && typeof parsed === 'object') {
        window.__vibe_jd_payloads.push(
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
        if (isJdUrl(reqUrl) && resp && typeof resp.clone === 'function') {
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
        if (isJdUrl(this.__vibeUrl)) {
          this.addEventListener('load', () => {
            pushPayload(this.__vibeUrl, this.status, this.responseText);
          });
        }
      } catch (e) {}
      return origSend.apply(this, args);
    };
  }
})();"""


def parse_jd_detail(
    html_or_data: Any,
    item_id: str | int | None = None,
    *,
    source_url: str | None = None,
    ware_payload: Any = None,
    desc_payload: Any = None,
    comment_payload: Any = None,
    extra_ssr: Mapping[str, Any] | None = None,
    guard_fn: Any = None,
) -> dict[str, Any]:
    """Parse a JD item from the captured ware payload, pageConfig, or HTML.

    Static ``item.jd.com`` HTML alone carries no live price or SKU tree: those
    come from the page's own signed ``pc_detailpage_wareBusiness`` XHR, so a
    live capture (or an explicitly supplied ``ware_payload``) is required for
    a complete record.
    """
    id_str = clean_text(item_id)
    html_text = html_or_data if isinstance(html_or_data, str) else ''
    if ware_payload is None and isinstance(html_or_data, Mapping):
        ware_payload = html_or_data
    out = empty_detail('jd', id_str)
    if source_url:
        try:
            out['item_id'] = out['item_id'] or parse_jd_item_url(
                source_url
            ).sku_id
        except urls.ItemUrlError:
            pass
    if isinstance(ware_payload, Mapping):
        _apply_ware_2026(out, ware_payload)
        _apply_ware_2023(out, ware_payload)
    cfg = None
    if isinstance(extra_ssr, Mapping):
        cfg = extra_ssr.get('pageConfig')
    if cfg is None and html_text:
        cfg = regexes.extract_js_object(html_text, 'pageConfig')
        if not isinstance(cfg, Mapping):
            ids = _page_config_ids(html_text)
            cfg = {'product': ids} if ids else None
    if isinstance(cfg, Mapping):
        _apply_page_config(out, cfg)
    if html_text:
        out['title'] = out['title'] or regexes.extract_html_title(html_text)
        if not out['images']:
            set_detail_images(out, _html_jd_imgs(html_text))
    if desc_payload is not None:
        _apply_desc_payload(out, desc_payload)
    if comment_payload is not None:
        _apply_comment_payload(out, comment_payload)
    if out['source'] is None:
        out['source'] = 'jd_html'
    jd_extra = as_map(out.get('extension_info'))
    if isinstance(ware_payload, Mapping):
        field_extractors.apply_collected_extras(
            out, ware_payload, strip_fn=jd_image_url,
            clean_urls_fn=_clean_jd_imgs)
        out['extension_info'] = {
            **as_map(out.get('extension_info')), **jd_extra,
        }
    if callable(guard_fn):
        guard_fn('jd', html_text, out)
    return field_extractors.sanitize_detail_payload(out)


async def collect_jd_detail(
    page_or_html: Any,
    item_id: str | int | None = None,
    *,
    source_url: str | None = None,
    ware_payload: Any = None,
    guard_fn: Any = None,
) -> dict[str, Any]:
    """Collect a JD item via live passive XHR capture, URL, or static HTML."""
    from app.taobao_collect import desc_decrypt  # noqa: PLC0415

    id_str = clean_text(item_id)
    target = source_url or (
        f'https://item.jd.com/{id_str}.html' if id_str else None
    )
    js_expr = (
        '(() => ({href: location.href || null, '
        'pageConfig: window.pageConfig || null, '
        'jdPayloads: window.__vibe_jd_payloads || null}))()'
    )
    pre_capture = getattr(page_or_html, '_vibe_jd_capture', None)
    own_capture: JdDetailCapture | None = None
    is_live = not isinstance(page_or_html, str) and page_or_html is not None
    if ware_payload is None and pre_capture is None and is_live:
        if callable(getattr(page_or_html, 'on', None)) or callable(
            getattr(page_or_html, 'add_init_script', None)
        ):
            own_capture = JdDetailCapture().attach(page_or_html)
    capture = pre_capture or own_capture
    desc_payload = None
    comment_payload = None
    try:
        ev, html_text = await desc_decrypt.read_page_or_html(
            page_or_html, None, js_expr, target
        )
        if capture is not None:
            if ware_payload is None:
                ware_payload = await capture.wait(timeout_s=5.0)
            if capture.desc_payloads:
                desc_payload = capture.desc_payloads[-1]
            if capture.comment_payloads:
                comment_payload = capture.comment_payloads[-1]
        if isinstance(ev, Mapping):
            hooked = ev.get('jdPayloads')
            if isinstance(hooked, list):
                rows = [
                    r for r in hooked if isinstance(r, Mapping)
                ]
                if ware_payload is None:
                    ware_payload = pick_best_jd_payload([
                        r.get('payload') for r in rows
                        if is_jd_detail_url(str(r.get('url') or ''))
                    ])
                if desc_payload is None:
                    desc_payload = next(
                        (r.get('payload') for r in reversed(rows)
                         if is_jd_desc_url(str(r.get('url') or ''))),
                        None,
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
    return parse_jd_detail(
        payload,
        id_str,
        source_url=eff_url,
        ware_payload=ware_payload,
        desc_payload=desc_payload,
        comment_payload=comment_payload,
        extra_ssr=ev if isinstance(ev, Mapping) else None,
        guard_fn=guard_fn,
    )
