"""Pure parsing of the Taobao item-detail page payload.

The commercial tool this mirrors reads the real item page in a browser
and evaluates JS to pull the page's own embedded ``apiStack`` JSON -- it
never fetches the HTML over HTTP and parses the DOM. This module keeps
that shape and nothing else: text in, plain data out, no IO and no
network.
"""

from __future__ import annotations

from collections.abc import Mapping
import html
import json
import re
from typing import Any
from urllib.parse import quote

from app.taobao_collect import category, field_extractors, platforms, regexes

DETAIL_API = 'mtop.taobao.detail.getdetail'
PCDETAIL_API = 'mtop.taobao.pcdetail.data.get'

_ITEM_URL = 'https://item.taobao.com/item.htm?id={item_id}&ft=t'
_API_STACK_KEY = 'apiStack'
_MAX_STRING_LAYERS = 5
_MAX_CONTAINER_DEPTH = 64

# Taobao's own spelling drops an ``i``; a copy written as
# ``origin_price`` never resolves against a real payload. Both are read,
# and the misspelt one wins because that is the one actually shipped.
_PRICE_KEYS = ('orign_price', 'origin_price')
_PRICE_TEXT_KEYS = ('priceText', 'text', 'price', 'value')
_LIST_URL_KEYS = ('url', 'picUrl', 'image', 'src')

_MISSING = object()


class DetailError(RuntimeError):
    """Raised when the mtop payload is malformed or is not a success."""

    def __init__(self, detail: str, *, ret: tuple[str, ...] = ()) -> None:
        super().__init__(detail)
        self.detail = detail
        self.ret = tuple(ret)


def detail_url(item_id: str | int) -> str:
    """Build the desktop item URL the browser opens."""
    text = '' if item_id is None else str(item_id).strip()
    if not text:
        raise ValueError('item id must be a non-empty string or int')
    return _ITEM_URL.format(item_id=quote(text, safe=''))


def extract_api_stack(text: str) -> Any | None:
    """Return the JSON value stored under ``apiStack``, or None.

    Handles the page as served (plain JSON), as HTML-escaped
    (``&quot;``), and values encoded as one or more nested JSON strings.
    A page with no ``apiStack`` key returns None; a marker whose value
    will not parse raises ValueError, because that is a payload problem
    rather than an absence.
    """
    if not isinstance(text, str) or not text:
        return None
    candidates = [text]
    unescaped = html.unescape(text)
    if unescaped != text:
        candidates.append(unescaped)
    saw_marker = False
    for candidate in candidates:
        value = _scan_api_stack(candidate)
        if value is not _MISSING:
            return value
        saw_marker = saw_marker or _API_STACK_KEY in candidate
    if saw_marker:
        raise ValueError('apiStack is present but its value is not JSON')
    return None


def unwrap_mtop(envelope: Mapping[str, Any]) -> Mapping[str, Any]:
    """Validate an mtop envelope and return its ``data`` payload."""
    if not isinstance(envelope, Mapping):
        raise DetailError('mtop envelope is not a mapping')
    api = envelope.get('api')
    if not isinstance(api, str) or not api.strip():
        raise DetailError('mtop envelope has no api name')
    if envelope.get('v') is None:
        raise DetailError(f'{api} envelope has no v')
    entries = _ret_entries(envelope.get('ret'))
    if entries is None:
        raise DetailError(f'{api} envelope has no ret')
    failed = [entry for entry in entries if not _is_success(entry)]
    if failed:
        raise DetailError(f'{api} failed: {failed[0]}', ret=entries)
    data = envelope.get('data')
    if not isinstance(data, Mapping):
        raise DetailError(f'{api} returned no data mapping')
    return data


def read_price(raw: Mapping[str, Any]) -> str | None:
    """Return the original (struck-through) price, if there is one."""
    if not isinstance(raw, Mapping):
        return None
    for key in _PRICE_KEYS:
        price = _price_text(raw.get(key))
        if price is not None:
            return price
    return None


def normalise_detail(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Flatten a getdetail payload into the canonical detail shape.

    Every key is always present: a missing or wrongly-typed field comes
    back as None (or an empty list) rather than raising.
    """
    if not isinstance(raw, Mapping):
        raw = {}
    price_vo = _as_mapping(raw.get('priceVO'))
    extra_price = _as_mapping(raw.get('extraPrice'))
    manager_price = _as_mapping(raw.get('managerPrice'))
    sku_base = _as_mapping(raw.get('skuBase'))
    sku_core = _as_mapping(raw.get('skuCore'))
    stock = _first_int(raw, 'quantity', 'stock')
    stock_text = _text(raw.get('quantityText'))
    if stock is None:
        aggregate = _aggregate_sku(sku_core)
        stock = _as_int(aggregate.get('quantity'))
        stock_text = stock_text or _text(aggregate.get('quantityText'))
    out = platforms.empty_detail(
        'taobao',
        _text(raw.get('itemId')) or _text(raw.get('id')),
        source='getdetail',
    )
    out.update({
        'title': _text(raw.get('title')),
        'sub_title': _text(raw.get('subTitle')),
        'images': normalise_image_urls(raw.get('images')),
        'images_3_4': field_extractors.extract_real_3_4_images(
            raw, clean_urls_fn=normalise_image_urls
        ),
        'video_url': _text(raw.get('videoUrl'))
        or _text(raw.get('videoInfo'))
        or _text(_as_mapping(raw.get('video')).get('url')),
        'price': _display_price(raw, price_vo, sku_core)
        or _text(manager_price.get('currentPrice')),
        'origin_price': read_price(raw)
        or read_price(price_vo)
        or _text(extra_price.get('priceMoney')),
        'stock': stock,
        'stock_text': stock_text,
        'sold': _first_int(raw, 'soldQuantity', 'sold')
        or _first_int(raw, 'soldQuantity_m'),
        'sold_vague': _text(raw.get('vagueSellCount')),
        'category_id': _text(raw.get('categoryId')) or _text(raw.get('catId')),
        'shop_id': _text(raw.get('shopId')),
        'seller_id': _text(raw.get('sellerId')),
        'seller_editable': _as_bool(raw.get('sellerEditable')),
        'skus': _normalise_skus(
            sku_base, sku_core, fallback_skus=raw.get('skus')
        ),
        'sku_props': _normalise_ice_sku_props(sku_base.get('props')),
        'props': _normalise_props(raw.get('itemProp') or raw.get('properties')),
        'sale_props': _sale_props(raw, sku_base),
        'group_props': _normalise_props(
            raw.get('groupProps')
            or _as_mapping(raw.get('props')).get('groupProps')
        ),
        'prop_path': _text(raw.get('propPath')),
        'service': _as_mapping(raw.get('service')),
        'delivery': _as_mapping(raw.get('delivery')),
        'send_city': _text(raw.get('sendCity')),
        'destination_ids': _text_list(raw.get('destinationIds')),
        'pc_desc_url': _text(raw.get('pcDescUrl'))
        or _text(raw.get('pcADescUrl')),
        'desc': _extract_desc(raw),
    })
    out = platforms.enrich_getdetail_fields(out, raw)
    set_merchant_code(out, raw)
    field_extractors.mark_image_manifests(out, raw, clean=normalise_image_urls)
    return out


def _as_bool(value: Any) -> bool | None:
    if value is None or value == '':
        return None
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in ('true', '1', 'yes'):
        return True
    if text in ('false', '0', 'no'):
        return False
    return None


def _extract_desc(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Pull description pieces; handle the double-JSON shapes notes flag.

    ``descInfo.image`` is a JSON **string** wrapping a list of
    ``{"type":"image","url":...}`` or bare URLs. ``desc`` / ``pcDesc``
    may also be a JSON string. Anything unparseable stays as the raw
    text so the caller can still see it.
    """
    desc_info = raw.get('descInfo')
    if isinstance(desc_info, str):
        desc_info = _loads(desc_info)
    if not isinstance(desc_info, Mapping):
        desc_info = {}
    image = desc_info.get('image')
    if isinstance(image, str):
        image = _loads(image)
    images = _text_list(image)
    html_text = (
        _text(raw.get('pcDescription'))
        or _text(raw.get('pcDescContent'))
        or _text(desc_info.get('pcDescription'))
        or _text(desc_info.get('pcDescContent'))
        or _text(raw.get('desc'))
    )
    if html_text:
        for img in regexes.extract_html_images(
            html_text, include_protocol_relative=True
        ):
            if img not in images:
                images.append(img)
    return {
        'images': normalise_image_urls(images),
        **({'image_list_source': 'descInfo.image'} if isinstance(image, list)
           and len(_text_list(image)) == len(image) else {}),
        'pc_url': _text(raw.get('pcDescUrl'))
        or _text(desc_info.get('pcDescUrl')),
        'html': html_text,
    }


def _scan_api_stack(text: str) -> Any:
    start = text.find(_API_STACK_KEY)
    while start != -1:
        index = _value_start(text, start + len(_API_STACK_KEY))
        if index != -1:
            value = _raw_decode(text, index)
            if value is not _MISSING:
                return value
        start = text.find(_API_STACK_KEY, start + 1)
    return _MISSING


def _value_start(text: str, index: int) -> int:
    """Index where the value following the key ending at *index* starts."""
    length = len(text)
    index = _skip_space(text, index)
    if index < length and text[index] in '"\'':
        index = _skip_space(text, index + 1)
    if index >= length or text[index] != ':':
        return -1
    index = _skip_space(text, index + 1)
    return index if index < length else -1


def _skip_space(text: str, index: int) -> int:
    length = len(text)
    while index < length and text[index] in ' \t\r\n':
        index += 1
    return index


def _raw_decode(text: str, index: int) -> Any:
    try:
        value, _ = json.JSONDecoder().raw_decode(text, index)
    except ValueError:
        return _MISSING
    return _unroll(value)


def _loads(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return _MISSING


def _unroll(value: Any, layers: int = 0, depth: int = 0) -> Any:
    """Decode JSON that was embedded as one or more string layers."""
    if isinstance(value, str) and layers < _MAX_STRING_LAYERS:
        text = value.strip()
        if text[:1] in ('{', '['):
            inner = _loads(text)
            if inner is not _MISSING:
                return _unroll(inner, layers + 1, depth)
        elif text[:1] == '"':
            inner = _loads(text)
            lookalike = isinstance(inner, str) and (
                inner.strip()[:1] in ('{', '[', '"')
            )
            if lookalike:
                return _unroll(inner, layers + 1, depth)
        return value
    if depth >= _MAX_CONTAINER_DEPTH:
        return value
    if isinstance(value, Mapping):
        return {key: _unroll(item, 0, depth + 1) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_unroll(item, 0, depth + 1) for item in value]
    return value


def _ret_entries(value: Any) -> tuple[str, ...] | None:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)) or not value:
        return None
    return tuple(str(entry) for entry in value)


def _is_success(entry: str) -> bool:
    return entry.strip().upper().startswith('SUCCESS')


_as_mapping = regexes.as_map
_text = regexes.clean_text
_as_int = regexes.as_int
_fen_to_yuan = regexes.fen_to_yuan


def _first_int(raw: Mapping[str, Any], *keys: str) -> int | None:
    """First of *keys* that yields an int; a null value falls through."""
    for key in keys:
        number = _as_int(raw.get(key))
        if number is not None:
            return number
    return None


def _price_text(value: Any) -> str | None:
    if isinstance(value, Mapping):
        for key in _PRICE_TEXT_KEYS:
            price = _price_text(value.get(key))
            if price is not None:
                return price
        return None
    return _text(value)


def _aggregate_sku(sku_core: Mapping[str, Any]) -> Mapping[str, Any]:
    sku2 = _as_mapping(sku_core.get('sku2Info') or sku_core.get('sku2info'))
    return _as_mapping(sku2.get('0'))


def _display_price(
    raw: Mapping[str, Any],
    price_vo: Mapping[str, Any],
    sku_core: Mapping[str, Any],
) -> str | None:
    """The price shown on the page: the item's own, else the base sku's.

    ``priceVO`` carries the rich form (``{"price": {"priceText": ...}}``)
    while ``sku2Info['0']`` always holds the aggregate sku's price, which
    is what the page displays before a sku is picked.
    """
    for candidate in (raw.get('price'), price_vo):
        price = _price_text(candidate)
        if price is not None:
            return price
    return _price_text(_aggregate_sku(sku_core).get('price'))


def _text_list(value: Any) -> list[str]:
    if isinstance(value, str):
        return [part.strip() for part in value.split(',') if part.strip()]
    if not isinstance(value, (list, tuple)):
        return []
    items: list[str] = []
    for entry in value:
        if isinstance(entry, Mapping):
            text = None
            for key in _LIST_URL_KEYS:
                text = _text(entry.get(key))
                if text is not None:
                    break
        else:
            text = _text(entry)
        if text is not None:
            items.append(text)
    return items


def _normalise_skus(
    sku_base: Mapping[str, Any],
    sku_core: Mapping[str, Any],
    *,
    fallback_skus: Any = None,
) -> list[dict[str, Any]]:
    info = _as_mapping(sku_core.get('sku2Info') or sku_core.get('sku2info'))
    rows = sku_base.get('skus')
    if not isinstance(rows, (list, tuple)):
        rows = (
            fallback_skus
            if isinstance(fallback_skus, (list, tuple))
            else [{'skuId': sku_id} for sku_id in info if str(sku_id) != '0']
        )
    skus: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        sku_id = _text(row.get('skuId')) or _text(row.get('id'))
        if sku_id is None:
            continue
        entry = _as_mapping(info.get(sku_id)) if sku_id else {}
        quantity = _as_int(entry.get('quantity'))
        if quantity is None:
            quantity = _as_int(row.get('quantity'))
        # SKU 行自身就带价格/原价/库存；sku2Info 是补充不是唯一来源。
        # orign_price 必须原样读（少一个 i），写 origin_price 取不到。
        sku_row = {
            'skuId': sku_id,
            'propPath': _text(row.get('propPath')),
            'price': _price_text(entry.get('price'))
            or _price_text(row.get('price')),
            'origin_price': read_price(row)
            or read_price(entry)
            or _price_text(row.get('orign_price')),
            'quantity': quantity,
        }
        sku_row.update(field_extractors.extract_sku_meta_fields(row, entry))
        skus.append(sku_row)
    return skus


def _sale_props(
    raw: Mapping[str, Any], sku_base: Mapping[str, Any]
) -> list[dict[str, Any]]:
    """Sku-defining props (colour, size) -- ``saleProp``, else skuBase."""
    props = _normalise_props(raw.get('saleProp'))
    return props or _normalise_props(sku_base.get('props'))


def _normalise_props(value: Any) -> list[dict[str, Any]]:
    return field_extractors.normalise_props_any(value)


def set_merchant_code(out: dict, *nodes: Mapping[str, Any]) -> None:
    code = platforms.pick_from(nodes, ('outerId', 'outer_id'))
    out['outer_id'] = (
        code
        or _outer_id_from_props(out.get('props'))
        or _outer_id_from_props(out.get('group_props'))
    )
    if out['outer_id']:
        out['outer_id_source'] = 'merchant' if code else 'property'


def _outer_id_from_props(props: Any) -> str | None:
    """Read the original product property when the source has no merchant code."""
    for row in props if isinstance(props, (list, tuple)) else ():
        if not isinstance(row, Mapping):
            continue
        name = row.get('name')
        if isinstance(name, str) and name.strip() == '货号':
            values = row.get('values')
            candidates = values if isinstance(values, (list, tuple)) else [values]
            for value in candidates:
                if isinstance(value, str) and value.strip():
                    return value.strip()
    return None


# AliCDN thumbnail / quality suffixes the notes list as confirmed. A bare
# imgextra path is what a publish payload must carry; anything after the
# extension is a resized variant and gets stripped.
_CDN_SUFFIX_RE = re.compile(
    r'_(?:s\d+|[Qq]\d+(?:s\d+)?|\d+x\d+)[^/]*$',
    re.IGNORECASE,
)
_CDN_HOST_RE = re.compile(r'(?:[a-z0-9-]+\.)*alicdn\.com', re.IGNORECASE)


def strip_cdn_suffix(url: str) -> str:
    """Return *url* without an AliCDN resize suffix, protocol completed.

    ``//img.alicdn.com/...``, bare ``imgextra/...`` and ``i4/87399/...``
    are completed to ``https://img.alicdn.com/...``. Query strings are
    dropped: they are resize directives, not part of the object key.
    """
    text = (url or '').strip()
    if not text:
        return text
    if text.startswith('//'):
        text = f'https:{text}'
    elif not text.startswith(('http://', 'https://')):
        # Bare path from tadget picturePath.
        if re.match(r'^(?:imgextra|bao|tps)/', text) or re.match(
            r'^i\d/\d+/', text
        ):
            text = f'https://img.alicdn.com/{text.lstrip("/")}'
        elif 'alicdn.com' in text:
            text = f'https://{text.lstrip("/")}'
    # Drop query: x-oss-process etc. are resize directives.
    text = text.split('?', 1)[0]
    if 'alicdn.com' not in text and 'taobaocdn' not in text:
        return text
    stem, _, ext = text.rpartition('.')
    if not stem or ext.lower() not in ('jpg', 'jpeg', 'png', 'webp'):
        return text
    # Re-append the real extension after stripping the resize suffix
    # (which may itself swallow it, e.g. O1_s800.jpg -> O1).
    stripped = _CDN_SUFFIX_RE.sub('', text)
    if not stripped.lower().endswith(('.' + ext.lower(),)):
        stripped = f'{stripped}.{ext}'
    return stripped or text


def normalise_image_urls(values: Any) -> list[str]:
    """Normalise a list/comma-string of image URLs to bare CDN originals."""
    out: list[str] = []
    for item in _text_list(values):
        cleaned = strip_cdn_suffix(item)
        if cleaned and cleaned not in out:
            out.append(cleaned)
    return out


async def extract_ice_ssr(page_or_text: Any) -> dict[str, Any] | None:
    """Return the new Taobao detail payload from ICE SSR, or None.

    2026-11 PC item pages no longer carry ``apiStack``. The data lives in
    ``window.__ICE_APP_CONTEXT__.loaderData.home.data.res`` (item / seller /
    skuCore / skuBase / componentsVO). This reads that object when the
    caller gives us a live page, or scans HTML for the same marker when
    they give us text.
    """
    if page_or_text is None:
        return None
    # Live page: prefer window, fall back to HTML scan.
    evaluate = getattr(page_or_text, 'evaluate', None)
    if callable(evaluate):
        try:
            raw = evaluate(
                '(() => window.__ICE_APP_CONTEXT__'
                '?.loaderData?.home?.data?.res) || null'
            )
        except Exception:
            raw = None
        if hasattr(raw, '__await__'):
            raw = await raw
        if isinstance(raw, Mapping):
            return raw
        # fall through to text
        try:
            text = page_or_text.content()
            if hasattr(text, '__await__'):
                text = await text
        except Exception:
            return None
    else:
        text = page_or_text if isinstance(page_or_text, str) else None
    if not text:
        return None
    marker = '__ICE_APP_CONTEXT__'
    i = text.find(marker)
    if i < 0:
        return None
    # The marker is usually an assignment: window.__ICE_APP_CONTEXT__ = {...}
    # Try to JSON-decode from the first { after the marker.
    brace = text.find('{', i)
    if brace < 0:
        return None
    try:
        value, _end = json.JSONDecoder().raw_decode(text[brace:])
    except ValueError:
        return None
    if not isinstance(value, Mapping):
        return None
    loader = value.get('loaderData')
    if not isinstance(loader, Mapping):
        return None
    home = loader.get('home')
    if not isinstance(home, Mapping):
        return None
    data = home.get('data')
    if not isinstance(data, Mapping):
        return None
    res = data.get('res')
    return res if isinstance(res, Mapping) else None


def normalise_ice_res(res: Mapping[str, Any]) -> dict[str, Any]:
    """Flatten the 2026-11 ICE SSR ``res`` without dropping SKU/prop structure.

    This is the shape the live page actually uses (verified on
    100000000001 / 100000000002). Publishing needs pid/vid, images,
    per-SKU price and stock, and the seller block — collapsing those is
    the "精简" the notes forbid.
    """
    if not isinstance(res, Mapping):
        res = {}
    item = _as_mapping(res.get('item'))
    seller = _as_mapping(res.get('seller'))
    sku_core = _as_mapping(res.get('skuCore'))
    sku_base = _as_mapping(res.get('skuBase'))
    comps = _as_mapping(res.get('componentsVO'))
    title_vo = _as_mapping(comps.get('titleVO'))
    head_vo = _as_mapping(comps.get('headImageVO'))
    sku2 = _as_mapping(sku_core.get('sku2info') or sku_core.get('sku2Info'))
    agg = _as_mapping(sku2.get('0'))
    price_obj = _as_mapping(agg.get('price'))
    sub_price = _as_mapping(agg.get('subPrice'))
    videos_raw = item.get('videos')
    videos: list[dict[str, Any]] = []
    video_url = None
    if isinstance(videos_raw, (list, tuple)):
        for v in videos_raw:
            if isinstance(v, Mapping):
                entry = {
                    'videoId': _text(v.get('videoId')),
                    'url': _text(v.get('url')),
                    'thumb': _text(v.get('videoThumbnailURL')),
                    'dimension': _text(v.get('spatialVideoDimension')),
                    'type': v.get('type'),
                }
                videos.append(entry)
                if video_url is None:
                    video_url = entry['url']
    images = normalise_image_urls(item.get('images')) or normalise_image_urls(
        head_vo.get('images')
    )
    price = _text(price_obj.get('priceText')) or _fen_to_yuan(
        price_obj.get('priceMoney')
    )
    origin = _ice_origin_price(agg, res)
    sold_vague = _text(item.get('vagueSellCount')) or _text(
        title_vo.get('salesDesc')
    )
    evaluates = seller.get('evaluates')
    cat_fields = platforms.extract_ice_category_fields(res)
    pc_desc = _text(item.get('pcADescUrl')) or _text(item.get('pcDescUrl'))
    out = platforms.empty_detail(
        'taobao', _text(item.get('itemId')), source='ice_ssr'
    )
    out.update({
        'title': _text(item.get('title')) or _text(title_vo.get('title')),
        'sub_title': _text(title_vo.get('subTitles')),
        'images': images,
        'images_3_4': field_extractors.extract_real_3_4_images(
            item, res, comps, head_vo, clean_urls_fn=normalise_image_urls
        ),
        'video_url': video_url,
        'videos': videos,
        'price': price,
        'origin_price': origin,
        'price_money': _text(price_obj.get('priceMoney')),
        'sub_price_text': _text(sub_price.get('priceText')),
        'stock': _as_int(agg.get('quantity')),
        'stock_text': _text(agg.get('quantityText')),
        'sold': _as_int(agg.get('soldQuantity')),
        'sold_vague': sold_vague,
        'sales_desc': _text(title_vo.get('salesDesc')),
        'category_id': cat_fields['category_id'],
        'root_category_id': cat_fields['root_category_id'],
        'category_name': cat_fields['category_name'],
        'brand_value_id': cat_fields['brand_value_id'],
        'shop_id': _text(seller.get('shopId')),
        'seller_id': _text(seller.get('sellerId')),
        'seller_nick': _text(seller.get('sellerNick')),
        'shop_name': _text(seller.get('shopName')),
        'seller_type': _text(seller.get('sellerType')),
        'credit_level': _text(seller.get('creditLevel')),
        'pc_shop_url': _text(seller.get('pcShopUrl')),
        'shop_icon': strip_cdn_suffix(_text(seller.get('shopIcon')) or ''),
        'evaluates': evaluates if isinstance(evaluates, (list, tuple)) else [],
        'seller_editable': None,
        'skus': _normalise_ice_skus(sku2, sku_base),
        'sku_props': _normalise_ice_sku_props(sku_base.get('props')),
        'props': field_extractors.extract_ice_item_props(res),
        'sale_props': _normalise_props(
            res.get('saleProp') or sku_base.get('props')
        ),
        'group_props': _normalise_props(
            res.get('groupProps')
            or _as_mapping(res.get('props')).get('groupProps')
        ),
        'prop_path': None,
        'service': _as_mapping(res.get('service')),
        'delivery': _as_mapping(comps.get('deliveryVO') or res.get('delivery')),
        'send_city': cat_fields['send_city'],
        'destination_ids': [],
        'pc_desc_url': pc_desc,
        'qr_code': _text(item.get('qrCode')),
        'use_wireless_desc': _text(item.get('useWirelessDesc')),
        'spu_id': _text(item.get('spuId')),
        'desc': {'images': [], 'pc_url': pc_desc, 'html': None},
    })
    field_extractors.apply_collected_extras(
        out,
        res,
        extra_nodes=(item, comps, title_vo, head_vo),
        strip_fn=strip_cdn_suffix,
        clean_urls_fn=normalise_image_urls,
    )
    set_merchant_code(out, item, res)
    field_extractors.mark_image_manifests(out, item, res, comps, head_vo, clean=normalise_image_urls)
    if not out.get('root_category_id'):
        out['root_category_id'] = category.root_category_from_ice(res)
    return platforms.sanitize_detail_payload(out)


def _ice_origin_price(
    node: Mapping[str, Any], res: Mapping[str, Any] | None = None
) -> str | None:
    sub = _as_mapping(node.get('subPrice'))
    extra = _as_mapping(node.get('extraPrice'))
    root_extra = _as_mapping(res.get('extraPrice')) if res else {}
    for cand in (sub, extra, root_extra):
        val = _text(cand.get('priceText')) or _fen_to_yuan(
            cand.get('priceMoney')
        )
        if val is not None:
            return val
    return None


def _normalise_ice_sku_props(value: Any) -> list[dict[str, Any]]:
    """Keep pid/vid/image/valueMap — publishing and SKU matching need them."""
    rows = value if isinstance(value, (list, tuple)) else []
    out: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        values = row.get('values')
        vals: list[dict[str, Any]] = []
        if isinstance(values, (list, tuple)):
            for v in values:
                if not isinstance(v, Mapping):
                    continue
                val_entry: dict[str, Any] = {
                    'vid': _text(v.get('vid')),
                    'name': _text(v.get('name')),
                    'image': strip_cdn_suffix(_text(v.get('image')) or ''),
                }
                if v.get('sortOrder') is not None:
                    val_entry['sortOrder'] = _text(v.get('sortOrder'))
                vals.append(val_entry)
        prop_entry: dict[str, Any] = {
            'pid': _text(row.get('pid')),
            'name': _text(row.get('name')),
            'hasImage': _text(row.get('hasImage')),
            'values': vals,
        }
        if row.get('nameDesc') is not None:
            prop_entry['nameDesc'] = _text(row.get('nameDesc'))
        if row.get('sortOrder') is not None:
            prop_entry['sortOrder'] = _text(row.get('sortOrder'))
        out.append(prop_entry)
    return out


def _normalise_ice_skus(
    sku2: Mapping[str, Any], sku_base: Mapping[str, Any]
) -> list[dict[str, Any]]:
    rows = sku_base.get('skus')
    if not isinstance(rows, (list, tuple)):
        rows = []
    skus: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        sku_id = _text(row.get('skuId'))
        if sku_id is None:
            continue
        entry = _as_mapping(sku2.get(sku_id))
        price_obj = _as_mapping(entry.get('price'))
        sub_price = _as_mapping(entry.get('subPrice'))
        sku_row: dict[str, Any] = {
            'skuId': sku_id,
            'propPath': _text(row.get('propPath')),
            'price': _text(price_obj.get('priceText'))
            or _fen_to_yuan(price_obj.get('priceMoney')),
            'price_money': _text(price_obj.get('priceMoney')),
            'sub_price': _text(sub_price.get('priceText')),
            'origin_price': _ice_origin_price(entry),
            'quantity': _as_int(entry.get('quantity')),
            'quantity_text': _text(entry.get('quantityText')),
            'logistics_time': _text(entry.get('logisticsTime')),
            'more_quantity': _text(entry.get('moreQuantity')),
        }
        for key in (
            'sug_prom',
            'show_title',
            'price_title',
            'price_tail',
            'price_color',
        ):
            meta = field_extractors.extract_sku_meta_fields(row, entry)
            if key in meta:
                sku_row[key] = meta[key]
        skus.append(sku_row)
    return skus
