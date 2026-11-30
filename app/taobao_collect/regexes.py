"""Verbatim collection regexes and HTML/JS text extractors from reverse notes.

All nine patterns mirror ``接口总表.md`` §11.1 and §10.4 without alteration.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
import html
import json
import re
from typing import Any
from urllib.parse import unquote

# 1. Extract arbitrary HTTP(S) <img src="..."> URLs from HTML.
HTML_IMG_SRC_RE = re.compile(
    r"""<img[^>]+src\s*=\s*["'](https?://[^"']+)["']""",
    re.IGNORECASE,
)
# Protocol-relative fallback helper for CDN pages omitting https:.
_HTML_IMG_PROTO_RE = re.compile(
    r"""<img[^>]+src\s*=\s*["']((?:https?:)?//[^"']+)["']""",
    re.IGNORECASE,
)
# 2. Match <img ... src="..."> prefix for rewriting src attributes in place.
HTML_IMG_SRC_PREFIX_RE = re.compile(
    r'(<img\b[^>]*\bsrc=")[^"]*"', re.IGNORECASE
)
# 3. Detail-page XSRF token.
TOKEN_VALUE_RE = re.compile(r"tokenValue\s*:\s*'([^']+)'")
# 4. Redirect-page _scm_token_.
SCM_TOKEN_RE = re.compile(r"_scm_token_\s*=\s*'([^']+)'")
# 5. AliCDN original imgextra image path.
ALICDN_ORIGINAL_RE = re.compile(
    r'[a-z0-9-]+\.alicdn\.com/imgextra/i\d{1}/\d+/.*\.jpg',
    re.IGNORECASE,
)
# 6. CDN path segment (<seller_id>/<name>.jpg).
CDN_PATH_SEGMENT_RE = re.compile(r'\d+/.*\.jpg', re.IGNORECASE)
# 7. Loose integer extraction preceded by a non-digit.
LOOSE_INT_RE = re.compile(r'[^\d](\d+)')
# 8. Loose quoted identifier extraction.
QUOTED_IDENT_RE = re.compile(r"""^["`']?([\w\d]+)["`']?$""")
# 9. JS location.href redirect target.
REDIRECT_HREF_RE = re.compile(r'location\.href\s*=\s*"([^"]*)"')

ALL_REGEXES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ('html_img_src', HTML_IMG_SRC_RE),
    ('html_img_src_prefix', HTML_IMG_SRC_PREFIX_RE),
    ('token_value', TOKEN_VALUE_RE),
    ('scm_token', SCM_TOKEN_RE),
    ('alicdn_original', ALICDN_ORIGINAL_RE),
    ('cdn_path_segment', CDN_PATH_SEGMENT_RE),
    ('loose_int', LOOSE_INT_RE),
    ('quoted_ident', QUOTED_IDENT_RE),
    ('redirect_href', REDIRECT_HREF_RE),
)

_HTML_IMG_ANY_SRC_RE = re.compile(
    r"""(<img\b[^>]*\bsrc\s*=\s*)(["'])([^"']*)\2""",
    re.IGNORECASE,
)
_TOKEN_SPLIT_RE = re.compile(r"""[\s"'<>]+""")
_META_TAG_RE = re.compile(r'<meta\b[^>]*>', re.IGNORECASE)
_ATTR_NAME_RE = re.compile(r"""name\s*=\s*["']([^"']+)["']""", re.IGNORECASE)
_ATTR_CONTENT_RE = re.compile(
    r"""content\s*=\s*["']([^"']+)["']""", re.IGNORECASE
)
_TITLE_TAG_RE = re.compile(r'<title[^>]*>(.*?)</title>', re.IGNORECASE | re.S)
_RENDER_DATA_RE = re.compile(
    r'<script[^>]*id=["\']RENDER_DATA["\'][^>]*>(.*?)</script>',
    re.IGNORECASE | re.S,
)
_KV_IN_STR_RE = re.compile(
    r'([A-Za-z_][A-Za-z0-9_]*)\s*[:=]\s*["\']?([^;"\'&\s]+)'
)


def looks_like_image(src: str | None) -> bool:
    """True when *src* points to an AliCDN / TaobaoCDN image host."""
    lowered = (src or '').lower()
    return 'alicdn.com' in lowered or 'taobaocdn' in lowered


def extract_html_images(
    html_text: str,
    *,
    alicdn_only: bool = False,
    include_protocol_relative: bool = False,
) -> list[str]:
    """Return deduplicated ``<img src=...>`` URLs in document order."""
    if not isinstance(html_text, str) or not html_text:
        return []
    pattern = (
        _HTML_IMG_PROTO_RE if include_protocol_relative else HTML_IMG_SRC_RE
    )
    seen: set[str] = set()
    out: list[str] = []
    for raw in pattern.findall(html_text):
        url = raw.strip()
        if not url:
            continue
        if alicdn_only and not looks_like_image(url):
            continue
        if url not in seen:
            seen.add(url)
            out.append(url)
    return out


def rewrite_html_img_srcs(
    html_text: str,
    replacements: Mapping[str, str] | Callable[[str], str | None],
) -> str:
    """Rewrite single/double-quoted ``<img src=...>`` URLs safely."""
    if not isinstance(html_text, str) or not html_text:
        return html_text

    def _sub(match: re.Match[str]) -> str:
        prefix, quote_ch, old_url = (
            match.group(1),
            match.group(2),
            match.group(3),
        )
        if callable(replacements):
            new_url = replacements(old_url)
        else:
            new_url = replacements.get(old_url) or replacements.get(
                html.unescape(old_url)
            )
        if not new_url:
            return match.group(0)
        escaped = html.escape(new_url, quote=True)
        return f'{prefix}{quote_ch}{escaped}{quote_ch}'

    return _HTML_IMG_ANY_SRC_RE.sub(_sub, html_text)


def extract_page_tokens(text: str) -> dict[str, str]:
    """Extract ``tokenValue`` and ``_scm_token_`` from page HTML/JS."""
    if not isinstance(text, str) or not text:
        return {}
    out: dict[str, str] = {}
    m_tok = TOKEN_VALUE_RE.search(text)
    if m_tok:
        out['token_value'] = m_tok.group(1)
    m_scm = SCM_TOKEN_RE.search(text)
    if m_scm:
        out['scm_token'] = m_scm.group(1)
    return out


def extract_alicdn_originals(text: str) -> list[str]:
    """Extract deduplicated AliCDN ``imgextra`` paths matching regex #5."""
    if not isinstance(text, str) or not text:
        return []
    seen: set[str] = set()
    out: list[str] = []
    for chunk in _TOKEN_SPLIT_RE.split(text):
        if not chunk:
            continue
        match = ALICDN_ORIGINAL_RE.search(chunk)
        if not match:
            continue
        found = match.group(0)
        if found not in seen:
            seen.add(found)
            out.append(found)
    return out


def extract_cdn_path_segment(url_or_path: str) -> str | None:
    """Extract the ``<id>/.../.jpg`` segment from an AliCDN URL or path."""
    if not isinstance(url_or_path, str) or not url_or_path:
        return None
    match = CDN_PATH_SEGMENT_RE.search(url_or_path)
    return match.group(0) if match else None


def extract_loose_int(text: str) -> int | None:
    """Extract an integer from *text* via regex #7 (bare digits fallback)."""
    if not isinstance(text, str) or not text:
        return None
    match = LOOSE_INT_RE.search(text)
    if match:
        return int(match.group(1))
    stripped = text.strip()
    return int(stripped) if stripped.isdigit() else None


def extract_quoted_ident(text: str) -> str | None:
    """Extract an optionally quoted alphanumeric/underscore identifier."""
    if not isinstance(text, str):
        return None
    stripped = text.strip()
    if not stripped:
        return None
    match = QUOTED_IDENT_RE.match(stripped)
    return match.group(1) if match else None


def extract_redirect_href(text: str) -> str | None:
    """Extract the target URL from a ``location.href = "..."`` assignment."""
    if not isinstance(text, str) or not text:
        return None
    match = REDIRECT_HREF_RE.search(text)
    return match.group(1) if match else None


def extract_js_object(text: str, marker: str) -> Any | None:
    """Locate *marker* in *text* and JSON-decode the first object/array."""
    if not isinstance(text, str) or not marker:
        return None
    idx = text.find(marker)
    while idx != -1:
        tail = text[idx + len(marker) :]
        brace = next((i for i, ch in enumerate(tail[:128]) if ch in '{['), -1)
        if brace != -1:
            try:
                val, _ = json.JSONDecoder().raw_decode(tail[brace:])
                return val
            except ValueError:
                pass
        idx = text.find(marker, idx + 1)
    return None


def extract_html_title(html_text: str) -> str | None:
    """Return unescaped ``<title>`` text or None."""
    match = _TITLE_TAG_RE.search(html_text or '')
    if not match:
        return None
    return html.unescape(match.group(1)).strip() or None


def parse_headers_dict(headers: Any) -> dict[str, str]:
    """Normalize header mapping, pair sequence, or raw header text."""
    out: dict[str, str] = {}
    if isinstance(headers, Mapping):
        for k, v in headers.items():
            if k is not None and v is not None:
                out[str(k).strip().lower()] = str(v).strip()
    elif isinstance(headers, Sequence) and not isinstance(headers, str | bytes):
        for entry in headers:
            if isinstance(entry, Sequence) and len(entry) == 2:
                out[str(entry[0]).strip().lower()] = str(entry[1]).strip()
    elif isinstance(headers, str):
        for line in headers.splitlines():
            k, sep, v = line.partition(':')
            if sep and k.strip():
                out[k.strip().lower()] = v.strip()
    return out


def extract_meta_kv(html_text: str | None) -> dict[str, str]:
    """Extract ``<meta name=... content=...>`` and embedded ``k=v`` pairs."""
    kv: dict[str, str] = {}
    if not isinstance(html_text, str) or not html_text:
        return kv
    for tag in _META_TAG_RE.findall(html_text):
        m_name = _ATTR_NAME_RE.search(tag)
        m_content = _ATTR_CONTENT_RE.search(tag)
        if not m_name or not m_content:
            continue
        name = m_name.group(1).strip().lower()
        content = html.unescape(m_content.group(1)).strip()
        kv[name] = content
        for k, v in _KV_IN_STR_RE.findall(content):
            kv.setdefault(k.lower(), v)
    return kv


def decode_url_json(raw_text: str) -> Any | None:
    """Decode plain or ``encodeURIComponent`` JSON (e.g. ``RENDER_DATA``)."""
    for candidate in (raw_text.strip(), unquote(raw_text.strip())):
        text = candidate.strip()
        if text:
            try:
                return json.loads(text)
            except ValueError:
                continue
    return None


def extract_render_data(html_text: str) -> Mapping[str, Any] | None:
    """Extract and URL-decode ``<script id='RENDER_DATA'>`` JSON mapping."""
    match = _RENDER_DATA_RE.search(html_text or '')
    if not match:
        return None
    parsed = decode_url_json(match.group(1))
    return parsed if isinstance(parsed, Mapping) else None


def extract_kv_pairs(text: str) -> list[tuple[str, str]]:
    """Extract ``key=value`` / ``key: value`` pairs from a header value."""
    return _KV_IN_STR_RE.findall(text or '')


def as_map(value: Any) -> dict[str, Any]:
    """Coerce *value* to a shallow dict if it is a Mapping, else ``{}``."""
    return dict(value) if isinstance(value, Mapping) else {}


def clean_text(value: Any) -> str | None:
    """Coerce scalar values to a trimmed non-empty string, else None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return str(value)
    return value.strip() or None if isinstance(value, str) else None


def as_int(value: Any) -> int | None:
    """Parse ints and integer-valued floats/strings; reject booleans."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return None
    return None


def fen_to_yuan(value: Any) -> str | None:
    """Convert integer fen price strings/numbers to yuan strings."""
    text = clean_text(value)
    if text is None:
        return None
    try:
        return f'{int(text) / 100:g}'
    except (TypeError, ValueError):
        return text


def pick_from(
    nodes: Sequence[Mapping[str, Any]], keys: Sequence[str]
) -> str | None:
    """Return the first non-empty scalar string across *nodes* and *keys*."""
    for node in nodes:
        for key in keys:
            val = clean_text(node.get(key))
            if val is not None:
                return val
    return None


_DETAIL_LIST_FIELDS = frozenset((
    'images',
    'images_3_4',
    'one_main_images',
    'videos',
    'evaluates',
    'skus',
    'sku_props',
    'specs_list',
    'props',
    'sale_props',
    'group_props',
    'destination_ids',
    'delivery_service',
    'origin_service',
    'old_float_service',
))
_DETAIL_DICT_FIELDS = frozenset((
    'service',
    'basic_service',
    'service_protection',
    'guarantee_item_float',
    'delivery',
    'diagnose_info_v2',
    'specs',
    'extension_info',
))
DETAIL_FIELDS = (
    'platform',
    'item_id',
    'title',
    'goods_name',
    'sub_title',
    'images',
    'images_3_4',
    'one_main_images',
    'thumb',
    'video_url',
    'videos',
    'price',
    'origin_price',
    'price_money',
    'sub_price_text',
    'price_title',
    'price_tail',
    'price_color',
    'show_title',
    'line_through',
    'sug_prom',
    'stock',
    'stock_text',
    'more_quantity',
    'sold',
    'sold_vague',
    'sell_total',
    'sold_total_count',
    'sales_desc',
    'category_id',
    'root_category_id',
    'category_name',
    'category_path',
    'category_source',
    'root_category_name',
    'brand_value_id',
    'shop_id',
    'seller_id',
    'seller_nick',
    'shop_name',
    'seller_type',
    'shop_type',
    'credit_level',
    'pc_shop_url',
    'shop_icon',
    'evaluates',
    'seller_editable',
    'fav_count',
    'on_sale',
    'up_shelf_date_m',
    'sort_order',
    'login_promotion',
    'skus',
    'sku_props',
    'specs_list',
    'specs',
    'props',
    'sale_props',
    'group_props',
    'prop_path',
    'extension_info',
    'service',
    'basic_service',
    'service_protection',
    'guarantee_item_float',
    'delivery_service',
    'origin_service',
    'old_float_service',
    'delivery',
    'area_id',
    'postage',
    'send_city',
    'destination_ids',
    'diagnose_info_v2',
    'pc_desc_url',
    'taobao_desc_url',
    'tmall_desc_url',
    'qr_code',
    'use_wireless_desc',
    'spu_id',
    'desc',
    'source',
)


def empty_detail(
    platform: str, item_id: str | None = None, *, source: str | None = None
) -> dict[str, Any]:
    """Return the full normalized item detail skeleton for *platform*."""
    out = {
        k: (
            []
            if k in _DETAIL_LIST_FIELDS
            else {}
            if k in _DETAIL_DICT_FIELDS
            else None
        )
        for k in DETAIL_FIELDS
    }
    out['desc'] = {'images': [], 'pc_url': None, 'html': None}
    out['platform'], out['item_id'], out['source'] = platform, item_id, source
    return out


def build_prop_entry(
    pid: str | None,
    name: str | None,
    vals: list[dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build paired ``sku_props`` and ``sale_props`` entries."""
    has_img = str(any(v.get('image') for v in vals)).lower()
    sku_p = {'pid': pid, 'name': name, 'hasImage': has_img, 'values': vals}
    sale_p = {
        'name': name,
        'values': [v['name'] for v in vals if v.get('name')],
    }
    return sku_p, sale_p


def set_detail_images(out: dict[str, Any], imgs: list[str]) -> None:
    """Populate ``images`` only when *imgs* is non-empty (never copy 1:1 to 3:4)."""
    if imgs:
        out['images'] = imgs


def _identity(text: str) -> str:
    return text


def parse_tshop_skus(
    val_info: Mapping[str, Any], reserve: str | None
) -> list[dict[str, Any]]:
    """Extract normalized SKU rows from Tmall ``valItemInfo``."""
    sku_map = as_map(val_info.get('skuMap'))
    sku_list = val_info.get('skuList')
    rows = (
        sku_list
        if isinstance(sku_list, (list, tuple))
        else [
            {'skuId': e.get('skuId'), 'pvs': str(k).strip(';')}
            for k, e in sku_map.items()
            if isinstance(e, Mapping)
        ]
    )
    skus: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        pvs = clean_text(row.get('pvs')) or ''
        entry = as_map(sku_map.get(f';{pvs};') or sku_map.get(pvs))
        sid = clean_text(row.get('skuId')) or clean_text(entry.get('skuId'))
        if not sid:
            continue
        price = clean_text(entry.get('price')) or fen_to_yuan(
            entry.get('priceCent')
        )
        skus.append({
            'skuId': sid,
            'propPath': pvs,
            'price': price,
            'origin_price': reserve,
            'quantity': as_int(entry.get('stock')),
        })
    return skus


def parse_1688_sku_props(
    raw_props: Any,
    *,
    strip_img: Callable[[str], str] = _identity,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Extract ``sku_props`` and ``sale_props`` from 1688 ``skuProps``."""
    sku_props, sale_props = [], []
    for row in raw_props if isinstance(raw_props, (list, tuple)) else ():
        if not isinstance(row, Mapping):
            continue
        vals = []
        for entry in row.get('value') or row.get('values') or ():
            if isinstance(entry, Mapping):
                img = strip_img(
                    pick_from((entry,), ('imageUrl', 'image')) or ''
                )
                vals.append({
                    'vid': pick_from((entry,), ('vid', 'specId')),
                    'name': clean_text(entry.get('name')),
                    'image': img,
                })
            elif vname := clean_text(entry):
                vals.append({'vid': None, 'name': vname, 'image': ''})
        sp, sl = build_prop_entry(
            pick_from((row,), ('fid', 'pid')),
            pick_from((row,), ('prop', 'name')),
            vals,
        )
        sku_props.append(sp)
        sale_props.append(sl)
    return sku_props, sale_props


def parse_1688_skus(
    sku_info_map: Any, price_scale: str | None
) -> tuple[list[dict[str, Any]], int | None, str | None]:
    """Extract normalized SKU rows and stock total from 1688 ``skuInfoMap``."""
    if not isinstance(sku_info_map, Mapping):
        return [], None, price_scale
    skus, total_qty, saw_qty, first_price = [], 0, False, None
    qty_keys = ('canBookCount', 'amountOnSale', 'quantity')
    for raw_key, info in sku_info_map.items():
        if not isinstance(info, Mapping):
            continue
        prop_path = html.unescape(str(raw_key))
        price = pick_from((info,), ('discountPrice', 'price')) or price_scale
        qty = next(
            (q for k in qty_keys if (q := as_int(info.get(k))) is not None),
            None,
        )
        if qty is not None:
            total_qty, saw_qty = total_qty + qty, True
        first_price = first_price or price
        skus.append({
            'skuId': pick_from((info,), ('skuId', 'specId')) or prop_path,
            'propPath': prop_path,
            'specId': clean_text(info.get('specId')),
            'price': price,
            'origin_price': clean_text(info.get('price')) or price,
            'quantity': qty,
            'sold': as_int(info.get('saleCount')),
        })
    return skus, (total_qty if saw_qty else None), (price_scale or first_price)


def parse_douyin_pack(
    pack_payload: Any,
    out: dict[str, Any],
    *,
    clean_imgs: Callable[[Any], list[str]],
    strip_img: Callable[[str], str] = _identity,
) -> tuple[bool, str | None]:
    """Populate *out* from ``/aweme/v2/shop/promotion/pack/h5/`` JSON."""
    if not isinstance(pack_payload, Mapping):
        return False, None
    code = pack_payload.get('code')
    if (
        code not in (None, 0)
        and not pack_payload.get('promotion_h5')
        and pack_payload.get('data') is None
    ):
        msg = clean_text(pack_payload.get('msg'))
        return False, (f'code={code}: {msg}' if msg else f'code={code}')
    dn = pack_payload.get('data')
    if isinstance(dn, Mapping) and ('promotion_h5' in dn or 'page_meta' in dn):
        root = dn
    elif isinstance(dn, Mapping) and 'promotion_h5' not in pack_payload:
        root = dn
    else:
        root = pack_payload
    promo_node = root.get('promotion_h5')
    page_meta = as_map(
        (as_map(promo_node) if promo_node is not None else root).get(
            'page_meta'
        )
    )
    if not page_meta:
        looks_like_pack = (
            'promotion_h5' in root
            or 'page_meta' in root
            or ('code' in pack_payload and 'data' in pack_payload)
        )
        return (
            False,
            'douyin pack_h5 missing page_meta' if looks_like_pack else None,
        )
    common = as_map(page_meta.get('common_meta'))
    sku_meta = as_map(page_meta.get('sku_meta'))
    out['title'] = out['title'] or pick_from(
        (common,), ('title', 'product_title')
    )
    out['item_id'] = out['item_id'] or pick_from(
        (common,), ('promotion_id', 'product_id')
    )
    if not out['images']:
        raw_images = common.get('images')
        set_detail_images(out, clean_imgs(raw_images))
        if isinstance(raw_images, list) and raw_images and len(raw_images) == len(out['images']):
            out['image_list_sources'] = {'images': 'common_meta.images'}

    id_to_name: dict[str, str] = {}
    sku_props, sale_props = [], []
    for idx, spec in enumerate(common.get('sku_spec_info') or ()):
        if not isinstance(spec, Mapping):
            continue
        names = [
            str(n) for n in (spec.get('spec_names') or ()) if n is not None
        ]
        ids = [str(i) for i in (spec.get('spec_ids') or ()) if i is not None]
        imgs = spec.get('spec_imgs') or ()
        vals = []
        for j, sname in enumerate(names):
            sid = ids[j] if j < len(ids) else str(j)
            id_to_name[sid] = sname
            img = strip_img(
                (clean_text(imgs[j]) if j < len(imgs) else None) or ''
            )
            vals.append({'vid': sid, 'name': sname, 'image': img})
        pname = pick_from((spec,), ('name', 'spec_name')) or f'规格{idx + 1}'
        sp, sl = build_prop_entry(
            clean_text(spec.get('spec_id')) or str(idx), pname, vals
        )
        sku_props.append(sp)
        sale_props.append(sl)
    if sku_props:
        out['sku_props'] = sku_props
        out['sale_props'] = sale_props
    for pkey in ('itemProp', 'properties', 'product_props', 'item_props'):
        if common.get(pkey):
            out['props'] = common.get(pkey)
            break

    sku_info_map = as_map(sku_meta.get('sku_info') or sku_meta.get('skus'))
    mappings = sku_meta.get('sku_mappings')
    skus: list[dict[str, Any]] = []
    for ckey, mapped in (
        mappings.items() if isinstance(mappings, Mapping) else ()
    ):
        is_map = isinstance(mapped, Mapping)
        sid = (
            pick_from((mapped,), ('sku_id', 'skuId'))
            if is_map
            else clean_text(mapped)
        )
        if not sid:
            continue
        row = dict(mapped) if is_map else as_map(sku_info_map.get(sid))
        snames = ' / '.join(
            id_to_name.get(p, p) for p in str(ckey).split('_') if p
        )
        skus.append({
            'skuId': sid,
            'propPath': str(ckey),
            'spec_names': snames or None,
            'price': fen_to_yuan(row.get('price')),
            'origin_price': fen_to_yuan(row.get('origin_price')),
            'quantity': as_int(
                row.get('stock_num')
                if row.get('stock_num') is not None
                else row.get('quantity')
            ),
        })
    if skus:
        out['skus'] = skus
    out['price'] = (
        out['price']
        or fen_to_yuan(common.get('min_price'))
        or (skus[0]['price'] if skus else None)
    )
    out['source'] = 'douyin_pack_h5'
    return True, None
