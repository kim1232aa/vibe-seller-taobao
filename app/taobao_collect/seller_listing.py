"""Read the seller's own edit form for one item without changing anything.

The reader is given an already-open page. It never navigates, never clicks and
never submits: it evaluates one read-only script against the page's own
``window.Json.models.formValues`` and returns a whitelist of business fields.
The whole form model, cookies and tokens stay in the browser.

Two contracts matter here.

*Fail closed.* The form belongs to whichever item the page says it does, so
the page URL is checked twice -- before and after the read -- for the exact
edit host and path, for exactly one ``itemId`` equal to the requested one and
for the absence of ``copyItem``. A gate, login or no-permission page, a
missing model, a blank title or no category all raise
:class:`SellerListingError` instead of returning a partial snapshot a caller
could mistake for a real listing.

*Never invent.* Square main images populate ``images`` only.
``images_3_4`` is left exactly as an earlier collection left it: a 3:4 image
cannot be derived from a 1:1 one.
"""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
import re
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from app.taobao_collect import detail, regexes

__all__ = [
    'EDIT_PAGE_URL',
    'SELLER_LISTING_FIELDS',
    'SELLER_LISTING_JS',
    'SellerListingError',
    'merge_seller_listing',
    'read_seller_listing',
]

EDIT_ORIGIN = 'https://item.upload.taobao.com'
EDIT_PATH = '/sell/v2/publish.htm'
EDIT_PAGE_URL = f'{EDIT_ORIGIN}{EDIT_PATH}'

# Keys of the snapshot ``read_seller_listing`` returns. A key is present only
# when the form carried a usable value, so callers should read with ``.get``.
SELLER_LISTING_FIELDS = (
    'item_id',
    'title',
    'category',
    'main_images',
    'price',
    'quantity',
    'sku',
    'sale_prop',
    'cat_prop',
    'outer_id',
    'desc_html',
    'wireless_desc',
    'shipping_area',
    'shipping_methods',
    'shipping_template',
    'weight_kg',
    'sub_stock',
    'delivery_time',
)

# Evaluated in the page. ``itemId`` arrives as an argument, and the model is
# read field by field rather than returned whole: only the names below ever
# leave the page. ``status`` is ``ok`` or one of ``url`` / ``unavailable`` /
# ``too_large``.
SELLER_LISTING_JS = """
(itemId) => {
  const clip = (value, limit) => {
    const text = typeof value === 'string' ? value : '';
    return text.length > limit ? text.slice(0, limit) : text;
  };
  const text = (value, limit) => {
    if (value === undefined || value === null || typeof value === 'object') {
      return '';
    }
    return clip(String(value), limit);
  };
  const num = (value) => {
    if (value === undefined || value === null || value === ''
        || typeof value === 'boolean' || typeof value === 'object') {
      return null;
    }
    const parsed = Number(value);
    return Number.isFinite(parsed) ? parsed : null;
  };
  let url;
  try {
    url = new URL(window.location.href);
  } catch (error) {
    return {status: 'url'};
  }
  // ``copyItem`` may hide behind percent-encoding (``%63opyItem``); compare
  // on the decoded query, and on the raw one for anything the decoder kept.
  const rawQuery = url.search.toLowerCase();
  let decodedQuery = rawQuery;
  for (let i = 0; i < 3; i += 1) {
    let next;
    try {
      next = decodeURIComponent(decodedQuery);
    } catch (error) {
      break;
    }
    if (next === decodedQuery) break;
    decodedQuery = next.toLowerCase();
  }
  const namesCopy = (value) => value.indexOf('copyitem') !== -1;
  // Every query name must be one the edit page is known to add, and each at
  // most once: a repeated name is not a URL this reader can bind to an item.
  const names = Array.from(url.searchParams.keys());
  const allowed = names.length > 0
    && names.every((name) => name === 'itemId' || name === 'fromAIPublish')
    && new Set(names).size === names.length;
  if (
    url.origin !== 'https://item.upload.taobao.com' ||
    url.pathname !== '/sell/v2/publish.htm' ||
    !allowed ||
    url.searchParams.getAll('itemId').length !== 1 ||
    url.searchParams.get('itemId') !== itemId ||
    namesCopy(rawQuery) ||
    namesCopy(decodedQuery) ||
    namesCopy(url.hash.toLowerCase())
  ) {
    return {status: 'url'};
  }
  let form;
  try {
    form = window.Json.models.formValues;
  } catch (error) {
    return {status: 'unavailable'};
  }
  if (!form || typeof form !== 'object') return {status: 'unavailable'};
  if (!String(form.title || '').trim()) return {status: 'unavailable'};
  const leaf = (form.category || {}).categorySelect || {};
  if (leaf.id === undefined || leaf.id === null || leaf.id === '') {
    return {status: 'unavailable'};
  }
  const clean = (value, depth) => {
    if (typeof value === 'string') return clip(value, 2000);
    if (typeof value === 'number') return Number.isFinite(value) ? value : null;
    if (typeof value === 'boolean') return value;
    if (value === null || typeof value !== 'object' || depth <= 0) {
      return null;
    }
    if (Array.isArray(value)) {
      return value.slice(0, 200).map((item) => clean(item, depth - 1));
    }
    const out = {};
    for (const key of Object.keys(value).slice(0, 200)) {
      out[clip(key, 60)] = clean(value[key], depth - 1);
    }
    return out;
  };
  const f = {title: clip(String(form.title).trim(), 300)};
  f.category = {
    id: String(leaf.id),
    name: clip(leaf.name, 120),
    path: (Array.isArray(leaf.path) ? leaf.path : []).slice(0, 12).map(
      (part) => clip(String(part), 60)
    ),
  };
  const group = form.mainImagesGroup;
  f.main_images = (group && Array.isArray(group.images) ? group.images : [])
    .slice(0, 60)
    .map((image) => ({
      url: clip(image && image.url, 2000),
      width: num(image && image.width),
      height: num(image && image.height),
      pix: clip(image && image.pix, 20),
    }));
  f.price = clip(form.price, 40);
  f.quantity = num(form.quantity);
  f.sku = (Array.isArray(form.sku) ? form.sku : []).slice(0, 2000).map((row) => {
    const props = (row && Array.isArray(row.props) ? row.props : [])
      .slice(0, 20)
      .map((prop) => ({
        id: text(prop && prop.id, 40),
        name: clip(prop && prop.name, 60),
        value: text(prop && prop.value, 120),
        text: clip(prop && prop.text, 120),
      }));
    return {
      props,
      skuId: text(row && row.skuId, 40),
      skuPrice: clip(row && row.skuPrice, 40),
      skuStock: num(row && row.skuStock),
      skuOuterId: clip(row && row.skuOuterId, 120),
    };
  });
  f.sale_prop = clean(form.saleProp, 4);
  f.cat_prop = clean(form.catProp, 4);
  f.outer_id = clip(form.outerId, 120);
  f.desc_html = clip(form.desc, 2000000);
  let wireless = form.wirelessDesc;
  if (typeof wireless === 'string') {
    try {
      wireless = JSON.parse(wireless);
    } catch (error) {
      wireless = null;
    }
  }
  f.wireless_desc = clean(wireless, 5);
  const area = form.shippingArea || {};
  const areaValue = area.value && typeof area.value === 'object' ? area.value : {};
  f.shipping_area = {
    type: clip(area.type, 40),
    warehouse_type: num(area.warehouseType),
    text: clip(areaValue.text, 200),
    value: clip(areaValue.value, 200),
  };
  const way = form.tbExtractWay || {};
  f.shipping_methods = (Array.isArray(way.value) ? way.value : [])
    .slice(0, 20)
    .map((value) => text(value, 40));
  const box = document.querySelector('#sell-field-tbExtractWay [role=combobox]');
  f.shipping_template = {
    id: text(way.template, 2000),
    text: clip(box && box.getAttribute('aria-valuetext'), 200),
  };
  f.weight_kg = clip(form.deliverWeight, 40);
  f.sub_stock = num(form.subStock);
  f.tm_delivery_time = text(form.tmDeliveryTime, 40);
  let size = 0;
  const measure = (value) => {
    size += 1;
    if (size > 400000) throw new Error('too large');
    if (typeof value === 'string') size += value.length;
    else if (Array.isArray(value)) value.forEach(measure);
    else if (value && typeof value === 'object') {
      Object.values(value).forEach(measure);
    }
  };
  try {
    measure(f);
  } catch (error) {
    return {status: 'too_large'};
  }
  return {status: 'ok', listing: f};
}
"""

_ID_RE = re.compile(r'\d{4,24}\Z')
_MAX_DEPTH = 8
_MAX_NODES = 200_000
_MAX_TEXT = 1_500_000
_MAX_URL = 2000
_MAX_LIST = 5000
_PRICE_RE = re.compile(r'\d+(?:\.\d{1,2})?\Z')
_WEIGHT_RE = re.compile(r'\d+(?:\.\d{1,3})?\Z')
_INT_RE = re.compile(r'\d+\Z')
_DIGITS_RE = re.compile(r'\d{1,40}\Z')
_PLACEHOLDER_TEMPLATE_RE = re.compile(r'请选择|未设置|请设置')
# Gate / login / no-permission pages. Matched against the location the page
# reports, never against page text: a real description may quote these words.
_BLOCKED_URL_PARTS = (
    'login.taobao.com',
    'loginmyseller.taobao.com',
    '_____tmd_____',
    'bixi.alicdn.com/punish',
    'x5secdata',
    'rgv587',
    'nocaptcha',
    'captcha',
)
# The edit page may append ``fromAIPublish`` when opened from the AI entry.
_ALLOWED_QUERY_KEYS = frozenset({'itemId', 'fromAIPublish'})
_REASONS = {
    'url': 'page is not the seller edit page',
    'unavailable': 'seller edit form unavailable',
    'too_large': 'seller edit form too large',
}


class SellerListingError(RuntimeError):
    """The seller edit form could not be read as a trustworthy listing."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _item_id_text(item_id: str | int) -> str:
    if isinstance(item_id, bool):
        raise SellerListingError('invalid item id')
    text = str(item_id).strip()
    if not _ID_RE.fullmatch(text):
        raise SellerListingError('invalid item id')
    return text


def _query_pairs(query: str) -> list[tuple[str, str]]:
    """Split *query* into decoded pairs, or ``[]`` when it is malformed."""
    if re.search(r'%(?![0-9A-Fa-f]{2})', query):
        return []
    try:
        return parse_qsl(query, keep_blank_values=True, strict_parsing=True)
    except ValueError:
        return []


def _page_url_binding(url: str) -> str | None:
    """Return the item id *url* binds the edit page to, or ``None``.

    The page qualifies only when the URL is the exact edit page: https, the
    exact host with no port or userinfo, the exact path, and a query made
    only of ``itemId`` and ``fromAIPublish``, each at most once. ``itemId``
    must appear exactly once and be numeric. A fragment is tolerated only
    when it does not name ``copyItem``.
    """
    parts = urlsplit(url)
    try:
        port = parts.port
    except ValueError:
        return None
    if (
        parts.scheme != 'https'
        or parts.hostname != 'item.upload.taobao.com'
        or parts.username is not None
        or parts.password is not None
        or port is not None
        or parts.path != EDIT_PATH
        or '\\' in url
        or 'copyitem' in parts.fragment.lower()
    ):
        return None
    pairs = _query_pairs(parts.query)
    if (
        not pairs
        or any(key not in _ALLOWED_QUERY_KEYS for key, _ in pairs)
        or len({key for key, _ in pairs}) != len(pairs)
    ):
        return None
    ids = [value for key, value in pairs if key == 'itemId']
    if len(ids) != 1 or not _ID_RE.fullmatch(ids[0]):
        return None
    return ids[0]


def _url_is_blocked(url: str) -> bool:
    lowered = (url or '').lower()
    return any(part in lowered for part in _BLOCKED_URL_PARTS)


def _check_page_url(url: Any, item_id: str) -> None:
    if not isinstance(url, str) or not url:
        raise SellerListingError('page url unavailable')
    if _url_is_blocked(url):
        raise SellerListingError('page is gated')
    if _page_url_binding(url) != item_id:
        raise SellerListingError('page is not the requested edit page')


async def read_seller_listing(page: Any, item_id: str | int) -> dict:
    """Return the business snapshot of the item's open seller edit page.

    *page* is an already-open Playwright page on
    ``https://item.upload.taobao.com/sell/v2/publish.htm?itemId=<id>``; this
    function neither opens nor navigates it. Raises
    :class:`SellerListingError` when the page is not exactly that URL for
    exactly *item_id*, when it is a gate / login / no-permission page, or when
    the form carries no usable listing.
    """
    wanted = _item_id_text(item_id)
    _check_page_url(getattr(page, 'url', None), wanted)
    evaluate = getattr(page, 'evaluate', None)
    if not callable(evaluate):
        raise SellerListingError('page cannot be evaluated')
    try:
        raw = evaluate(SELLER_LISTING_JS, wanted)
        if hasattr(raw, '__await__'):
            raw = await raw
    except Exception:
        raise SellerListingError('page read failed') from None
    _check_page_url(getattr(page, 'url', None), wanted)
    return _validate_result(raw, wanted)


def _validate_result(raw: Any, item_id: str) -> dict:
    if not isinstance(raw, Mapping) or raw.get('status') != 'ok':
        reason = raw.get('status') if isinstance(raw, Mapping) else None
        raise SellerListingError(_REASONS.get(reason, 'unusable form'))
    listing = raw.get('listing')
    if not isinstance(listing, Mapping) or not _within_budget(listing):
        raise SellerListingError('listing is not usable')
    return _normalise_listing(listing, item_id)


def _normalise_listing(raw: Mapping[str, Any], item_id: str) -> dict:
    """Keep only usable values; drop every optional field that is not."""
    title = _text(raw.get('title'), 300)
    category = _category(raw.get('category'))
    if title is None or category is None:
        raise SellerListingError('listing is not usable')
    out: dict[str, Any] = {
        'item_id': item_id,
        'title': title,
        'category': category,
    }
    out['main_images'] = _main_images(raw.get('main_images'))
    out['price'] = _price(raw.get('price'))
    out['quantity'] = _non_negative_int(raw.get('quantity'))
    out['sku'] = _skus(raw.get('sku'))
    out['sale_prop'] = _pruned(raw.get('sale_prop'), 4)
    out['cat_prop'] = _pruned(raw.get('cat_prop'), 4)
    out['outer_id'] = _text(raw.get('outer_id'), 120)
    out['desc_html'] = _text(raw.get('desc_html'), 2_000_000)
    out['wireless_desc'] = _pruned(raw.get('wireless_desc'), 5)
    out['shipping_area'] = _shipping_area(raw.get('shipping_area'))
    out['shipping_methods'] = _text_list(raw.get('shipping_methods'), 40)
    out['shipping_template'] = _shipping_template(raw.get('shipping_template'))
    out['weight_kg'] = _weight(raw.get('weight_kg'))
    out['sub_stock'] = _non_negative_int(raw.get('sub_stock'))
    out['delivery_time'] = _text(raw.get('tm_delivery_time'), 40)
    return {key: value for key, value in out.items() if _filled(value)}


def _filled(value: Any) -> bool:
    if value is None:
        return False
    return not isinstance(value, (list, dict)) or bool(value)


def _text(value: Any, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped[:limit] if stripped else None


def _url(value: Any) -> str | None:
    text = _text(value, _MAX_URL)
    if text is None:
        return None
    # A protocol-relative image (``//img.alicdn.com/...``) is what the form
    # carries; it is the https URL, so complete it before validating.
    if text.startswith('//'):
        text = f'https:{text}'
    try:
        parts = urlsplit(text)
    except ValueError:
        return None
    if parts.scheme not in ('http', 'https') or not parts.netloc:
        return None
    return detail.strip_cdn_suffix(text)


def _category(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, Mapping):
        return None
    cat_id = _text(value.get('id'), 40)
    if cat_id is None or not _DIGITS_RE.fullmatch(cat_id):
        return None
    path = value.get('path')
    out = {'id': cat_id, 'name': _text(value.get('name'), 120)}
    names = _text_list(path, 60)[:12] if isinstance(path, list) else []
    if names:
        out['path'] = names
    return out


def _main_images(value: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in value[:60] if isinstance(value, list) else ():
        if not isinstance(item, Mapping):
            continue
        url = _url(item.get('url'))
        if url is None:
            continue
        out.append({
            'url': url,
            'width': _dimension(item.get('width')),
            'height': _dimension(item.get('height')),
            'pix': _text(item.get('pix'), 20),
        })
    return out


def _dimension(value: Any) -> int:
    number = _non_negative_int(value)
    return number if number is not None and number <= 100_000 else 0


def _price(value: Any) -> str | None:
    text = _text(value, 40)
    return text if text is not None and _PRICE_RE.fullmatch(text) else None


def _weight(value: Any) -> str | None:
    text = _text(value, 40)
    return text if text is not None and _WEIGHT_RE.fullmatch(text) else None


def _non_negative_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, float):
        return int(value) if value.is_integer() and value >= 0 else None
    text = _text(value, 20)
    if text is None or not _INT_RE.fullmatch(text):
        return None
    return int(text)


def _skus(value: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in value[:2000] if isinstance(value, list) else ():
        if not isinstance(item, Mapping):
            continue
        props = []
        for prop in item.get('props') or ():
            if not isinstance(prop, Mapping):
                continue
            entry = {
                'id': _text(prop.get('id'), 40),
                'name': _text(prop.get('name'), 60),
                'value': _text(prop.get('value'), 120),
                'text': _text(prop.get('text'), 120),
            }
            by_id = entry['id'] is not None and entry['value'] is not None
            by_name = entry['name'] is not None and entry['text'] is not None
            if by_id or by_name:
                props.append(entry)
        row: dict[str, Any] = {}
        sku_id = _text(item.get('skuId'), 40)
        if sku_id is not None:
            row['skuId'] = sku_id
        if props:
            row['props'] = props
        price = _price(item.get('skuPrice'))
        if price is not None:
            row['skuPrice'] = price
        stock = _non_negative_int(item.get('skuStock'))
        if stock is not None:
            row['skuStock'] = stock
        outer_id = _text(item.get('skuOuterId'), 120)
        if outer_id is not None:
            row['skuOuterId'] = outer_id
        if row:
            out.append(row)
    return out


def _shipping_area(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        return {}
    out: dict[str, Any] = {}
    kind = _text(value.get('type'), 40)
    if kind is not None:
        out['type'] = kind
    warehouse = _non_negative_int(value.get('warehouse_type'))
    if warehouse is not None:
        out['warehouse_type'] = warehouse
    for key in ('text', 'value'):
        text = _text(value.get(key), 200)
        if text is not None:
            out[key] = text
    return out


def _shipping_template(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        return {}
    out: dict[str, Any] = {}
    for source, target, limit in (
        ('id', 'id', _MAX_URL),
        ('text', 'name', 200),
    ):
        text = _text(value.get(source), limit)
        if text is not None and not _PLACEHOLDER_TEMPLATE_RE.search(text):
            out[target] = text
    return out


def _text_list(value: Any, limit: int) -> list[str]:
    if not isinstance(value, list):
        return []
    return [
        text
        for text in (_text(item, limit) for item in value)
        if text is not None
    ]


def _pruned(value: Any, depth: int) -> Any:
    """Return *value* without empty or unusable leaves, ``None`` if nothing.

    Strings are clipped, non-finite numbers dropped and containers cut to 200
    entries. ``depth`` bounds nesting; the page result is already sized by
    :func:`_within_budget`, so this cannot recurse without limit.
    """
    if isinstance(value, str):
        return value[:2000] if value.strip() else None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value
    if depth <= 0:
        return None
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for key, item in list(value.items())[:200]:
            name = _text(key, 60) if isinstance(key, str) else None
            child = _pruned(item, depth - 1)
            if name is not None and child is not None:
                out[name] = child
        return out or None
    if isinstance(value, list):
        out_list = [
            child
            for child in (_pruned(item, depth - 1) for item in value[:200])
            if child is not None
        ]
        return out_list or None
    return None


def _within_budget(value: Any) -> bool:
    """Size a decoded result: bounded depth, node count and text length."""
    stack = [(value, 0)]
    nodes = 0
    text = 0
    while stack:
        node, depth = stack.pop()
        nodes += 1
        if nodes > _MAX_NODES or depth > _MAX_DEPTH:
            return False
        if isinstance(node, str):
            text += len(node)
            if text > _MAX_TEXT:
                return False
        elif isinstance(node, Mapping):
            if len(node) > _MAX_LIST:
                return False
            stack.extend((item, depth + 1) for item in node.values())
        elif isinstance(node, (list, tuple)):
            if len(node) > _MAX_LIST:
                return False
            stack.extend((item, depth + 1) for item in node)
    return True


def merge_seller_listing(
    existing: Mapping[str, Any] | None, listing: Mapping[str, Any]
) -> dict[str, Any]:
    """Overlay a seller-listing snapshot onto a collected detail.

    Returns a new dict; neither argument is modified. Only values the
    snapshot actually carries overwrite the detail, so a partial read keeps
    the earlier data. The snapshot itself is kept whole under
    ``seller_listing`` for acceptance checks. Square main images update
    ``images`` / ``mainImage`` only -- ``images_3_4`` is never derived.
    """
    if not isinstance(listing, Mapping):
        raise SellerListingError('listing is not usable')
    wanted = _item_id_text(listing.get('item_id'))
    current = existing or {}
    if not isinstance(current, Mapping):
        raise SellerListingError('existing detail is not a mapping')
    merged = dict(current)
    merged['item_id'] = _same_item(current, wanted)
    _copy_text(merged, listing, 'title')
    category = listing.get('category')
    if isinstance(category, Mapping):
        _copy_text(merged, category, 'id', to='category_id')
        _copy_text(merged, category, 'name', to='category_name')
        if category.get('path'):
            merged['category_path'] = list(category['path'])
    images = [row['url'] for row in listing.get('main_images') or ()]
    if images:
        merged['images'] = images
        merged['mainImage'] = list(images)
    # A 3:4 image cannot be derived from a square one: keep whatever an
    # earlier collection had, and never create the key for an empty list.
    if isinstance(merged.get('images_3_4'), list):
        merged['images_3_4'] = list(merged['images_3_4'])
    _copy_text(merged, listing, 'price')
    if listing.get('quantity') is not None:
        merged['stock'] = listing['quantity']
    _copy_text(merged, listing, 'outer_id')
    if listing.get('outer_id'):
        merged['outer_id_source'] = 'merchant'
    if images:
        merged['image_list_sources'] = {**(merged.get('image_list_sources') or {}), 'images': 'seller_listing.main_images'}
    merged['seller_editable'] = True
    area = listing.get('shipping_area') or {}
    _copy_text(merged, area, 'text', to='send_city')
    merged['desc'] = _merged_desc(merged.get('desc'), listing)
    merged['skus'] = _merged_skus(merged.get('skus'), listing.get('sku'))
    merged['sku_props'] = _merged_sku_props(
        merged.get('sku_props'), listing.get('sku')
    )
    merged['sale_props'] = _merged_sale_props(
        merged.get('sale_props'), merged['sku_props']
    )
    merged['sku'] = _merged_sku_rows(merged.get('sku'), listing.get('sku'))
    merged['seller_listing'] = _merged_snapshot(
        current.get('seller_listing'), listing, merged['item_id']
    )
    return merged


def _same_item(existing: Mapping[str, Any], wanted: str) -> str:
    current = existing.get('item_id')
    if current is None:
        current = existing.get('itemId')
    if current is not None and str(current) != wanted:
        raise SellerListingError('listing belongs to a different item')
    return wanted


def _copy_text(
    merged: dict[str, Any],
    source: Mapping[str, Any],
    key: str,
    *,
    to: str | None = None,
) -> None:
    value = source.get(key)
    if isinstance(value, str) and value.strip():
        merged[to or key] = value


def _merged_desc(current: Any, listing: Mapping[str, Any]) -> dict[str, Any]:
    desc = dict(current) if isinstance(current, Mapping) else {}
    html = listing.get('desc_html')
    if isinstance(html, str) and html:
        desc['html'] = html
        images = detail.normalise_image_urls(
            regexes.extract_html_images(html, include_protocol_relative=True)
        )
        if images:
            desc['images'] = images
    return desc


def _prop_pairs(rows: Any) -> list[tuple[str, str, Any, Any]]:
    """``(pid, vid, prop name, prop text)`` for every SKU row, in order."""
    pairs = []
    for row in rows if isinstance(rows, list) else ():
        if not isinstance(row, Mapping):
            continue
        for prop in row.get('props') or ():
            if (
                isinstance(prop, Mapping)
                and prop.get('id') is not None
                and prop.get('value') is not None
            ):
                pairs.append((
                    prop['id'],
                    prop['value'],
                    prop.get('name'),
                    prop.get('text'),
                ))
    return pairs


def _merged_skus(current: Any, rows: Any) -> list[dict[str, Any]]:
    """Overlay the form's SKU rows on the collected ones, matched by skuId."""
    kept: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for row in current if isinstance(current, list) else ():
        if not isinstance(row, Mapping):
            continue
        key = str(row.get('skuId'))
        if key not in kept:
            order.append(key)
        kept[key] = deepcopy(row)
    if not isinstance(rows, list):
        return [kept[key] for key in order]
    out: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, Mapping) or row.get('skuId') is None:
            continue
        key = str(row['skuId'])
        target = kept.pop(key, {})
        path = ';'.join(f'{pid}:{vid}' for pid, vid, _, _ in _prop_pairs([row]))
        if path:
            target['propPath'] = path
        _copy_text(target, row, 'skuPrice', to='price')
        if row.get('skuStock') is not None:
            target['quantity'] = row['skuStock']
        _copy_text(target, row, 'skuOuterId', to='outer_id')
        target['skuId'] = row['skuId']
        out.append(target)
    out.extend(kept[key] for key in order if key in kept)
    return out


def _merged_sku_props(current: Any, rows: Any) -> list[dict[str, Any]]:
    """Rebuild ``sku_props`` (pid / vid / image) from the form's SKU rows."""
    if not isinstance(rows, list) or not _prop_pairs(rows):
        return deepcopy(current) if isinstance(current, list) else []
    previous = {
        str(group.get('pid')): group
        for group in current or ()
        if isinstance(group, Mapping) and group.get('pid') is not None
    }
    groups: dict[str, dict[str, Any]] = {}
    for pid, vid, name, text in _prop_pairs(rows):
        group = groups.setdefault(
            str(pid),
            {
                'pid': str(pid),
                'name': name,
                'values': [],
            },
        )
        if name is not None:
            group['name'] = name
        values = group['values']
        if any(str(item.get('vid')) == str(vid) for item in values):
            continue
        values.append({'vid': str(vid), 'name': text, 'image': ''})
    for pid, group in groups.items():
        old = previous.get(pid)
        if not isinstance(old, Mapping):
            continue
        group['hasImage'] = old.get('hasImage')
        old_images = {
            str(value.get('vid')): value.get('image')
            for value in old.get('values') or ()
            if isinstance(value, Mapping)
        }
        for value in group['values']:
            image = old_images.get(str(value['vid']))
            if image:
                value['image'] = image
    return list(groups.values())


def _merged_sale_props(
    current: Any, sku_props: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """``sale_props`` is the name-only view of the SKU-defining props."""
    if not sku_props:
        return deepcopy(current) if isinstance(current, list) else []
    return [
        {
            'name': group.get('name'),
            'values': [
                value['name'] for value in group['values'] if value.get('name')
            ],
        }
        for group in sku_props
    ]


def _merged_sku_rows(current: Any, rows: Any) -> list[dict[str, Any]]:
    """Overlay stock / outer id / price on the publish-side ``sku`` rows."""
    if not isinstance(current, list):
        return []
    by_id = {
        str(row['skuId']): row
        for row in rows
        if isinstance(rows, list) and isinstance(row, Mapping)
        if row.get('skuId') is not None
    }
    out = []
    for row in current:
        if not isinstance(row, Mapping):
            continue
        target = dict(row)
        match = by_id.get(str(row.get('skuId')))
        if match is not None:
            if match.get('skuStock') is not None:
                target['store'] = match['skuStock']
            if match.get('skuOuterId') is not None:
                target['skuType'] = match['skuOuterId']
            if match.get('skuPrice') is not None:
                target.setdefault('price', match['skuPrice'])
        out.append(target)
    return out


def _merged_snapshot(
    current: Any, listing: Mapping[str, Any], item_id: str
) -> dict[str, Any]:
    """Overlay a snapshot on the stored one, field by field.

    A field the new read did not carry keeps the earlier value, so a partial
    read never blanks what an earlier one captured. A shipping template with
    a different id is a different template and is taken whole; the same id
    keeps the name the earlier read showed.
    """
    stored = dict(current) if isinstance(current, Mapping) else {}
    stored.pop('item_id', None)
    for key, value in listing.items():
        if key == 'item_id' or not _filled(value):
            continue
        if key == 'shipping_template' and isinstance(value, Mapping):
            old = stored.get(key)
            same_template = isinstance(old, Mapping) and old.get(
                'id'
            ) == value.get('id')
            stored[key] = {**old, **value} if same_template else dict(value)
            continue
        stored[key] = deepcopy(value)
    stored['item_id'] = item_id
    return stored
