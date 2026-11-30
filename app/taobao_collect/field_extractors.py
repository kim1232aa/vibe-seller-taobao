"""Shared field extractors for Taobao/Tmall/1688/Douyin detail payloads.

Consolidates reverse-noted fields across ``apiStack``, ICE SSR, ``mtop``, and
``TaobaoHcDetailData`` without inflating ``detail.py`` or ``platforms.py``
beyond the 800-line ceiling.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
import re
from typing import Any

from app.taobao_collect.regexes import (
    as_int,
    as_map,
    clean_text,
    fen_to_yuan,
    pick_from,
)
from app.text_utils import sanitize_json, sanitize_text

_ASCII_SPLIT_RE = re.compile(r'(\s+|[\x00-\x7f]+)')
_IMG_KEYS = (
    'fullPathImageURI',
    'originalImageURI',
    'imageURI',
    'url',
    'picUrl',
    'image',
    'src',
    'size310x310ImageURI',
)


def _has_surrogate(text: str, *, escape_only: bool = False) -> bool:
    lo, hi = (0xDC80, 0xDCFF) if escape_only else (0xD800, 0xDFFF)
    return any(lo <= ord(ch) <= hi for ch in text)


def _decode_gbk_chunk(chunk: str) -> str:
    if not _has_surrogate(chunk, escape_only=True):
        return chunk
    try:
        dec = chunk.encode('gbk', 'surrogateescape').decode('utf-8')
    except (UnicodeEncodeError, UnicodeDecodeError):
        return chunk
    return chunk if _has_surrogate(dec) else dec


def repair_cdp_mojibake(value: Any) -> Any:
    """Repair Windows cp936/GBK ``surrogateescape`` mojibake when lossless."""
    if not isinstance(value, str) or not _has_surrogate(value):
        return value
    if _has_surrogate(value, escape_only=True):
        fixed = _decode_gbk_chunk(value)
        if not _has_surrogate(fixed):
            return fixed
        rebuilt = ''.join(
            _decode_gbk_chunk(p) for p in _ASCII_SPLIT_RE.split(value)
        )
        return (
            rebuilt if not _has_surrogate(rebuilt) else sanitize_text(rebuilt)
        )
    return sanitize_text(value)


def _repair_nested(value: Any) -> Any:
    if isinstance(value, str):
        return repair_cdp_mojibake(value)
    if isinstance(value, Mapping):
        return {
            (
                repair_cdp_mojibake(k) if isinstance(k, str) else k
            ): _repair_nested(v)
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_repair_nested(i) for i in value]
    return value


def sanitize_detail_payload(payload: Any) -> Any:
    """Repair CDP mojibake and purge any lone surrogates via ``sanitize_json``."""
    return sanitize_json(_repair_nested(payload))


def clean_imgs_with(
    urls_in: Any, *, strip_fn: Callable[[str], str]
) -> list[str]:
    """Deduplicate and strip CDN resize suffixes from image entries."""
    if not isinstance(urls_in, (list, tuple)):
        return []
    out: list[str] = []
    for raw in urls_in:
        txt = (
            pick_from((raw,), _IMG_KEYS)
            if isinstance(raw, Mapping)
            else clean_text(raw)
        )
        cleaned = strip_fn(txt or '')
        if cleaned and cleaned not in out:
            out.append(cleaned)
    return out


REAL_3_4_IMAGE_KEYS = (
    'threeToFourImages',
    'threeToFourImage',
    'verticalImage',
    'verticalImages',
    'Images3to4',
    'images3to4',
    'images_3_4',
)


def _scalar_or_list(value: Any) -> list[str]:
    if isinstance(value, (list, tuple)):
        out: list[str] = []
        for entry in value:
            if isinstance(entry, Mapping):
                txt = (
                    clean_text(entry.get('name'))
                    or clean_text(entry.get('text'))
                    or clean_text(entry.get('value'))
                )
            else:
                txt = clean_text(entry)
            if txt is not None:
                out.append(txt)
        return out
    txt = clean_text(value)
    return [txt] if txt is not None else []


def normalise_props_any(value: Any) -> list[dict[str, Any]]:
    """Normalise product/sale/group properties across all note formats."""
    if isinstance(value, Mapping):
        if 'groupProps' in value:
            return normalise_props_any(value.get('groupProps'))
        if any(k in value for k in ('name', 'key', 'title')):
            rows: list[Any] = [value]
        else:
            rows = [{k: v} for k, v in value.items()]
    elif isinstance(value, (list, tuple)):
        rows = list(value)
    else:
        return []

    props: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        if any(k in row for k in ('name', 'key', 'title')):
            name = (
                clean_text(row.get('name'))
                or clean_text(row.get('key'))
                or clean_text(row.get('title'))
            )
            if 'values' in row:
                raw_vals = row.get('values')
            elif 'text' in row:
                raw_vals = row.get('text')
            else:
                raw_vals = row.get('value')
            props.append({'name': name, 'values': _scalar_or_list(raw_vals)})
            continue

        for _grp_name, grp_entries in row.items():
            if isinstance(grp_entries, (list, tuple)):
                for item in grp_entries:
                    if not isinstance(item, Mapping):
                        continue
                    if any(k in item for k in ('name', 'key', 'title')):
                        props.extend(normalise_props_any([item]))
                    else:
                        for pk, pv in item.items():
                            pname = clean_text(pk)
                            if pname is not None:
                                props.append({
                                    'name': pname,
                                    'values': _scalar_or_list(pv),
                                })
            else:
                pname = clean_text(_grp_name)
                if pname is not None:
                    props.append({
                        'name': pname,
                        'values': _scalar_or_list(grp_entries),
                    })
    return props


def extract_extension_info_props(ext_vo: Any) -> list[dict[str, Any]]:
    """Extract product attributes from ICE ``extensionInfoVO.infos``."""
    ext = as_map(ext_vo)
    infos = ext.get('infos')
    if not isinstance(infos, (list, tuple)):
        return []
    out: list[dict[str, Any]] = []
    for info in infos:
        if not isinstance(info, Mapping):
            continue
        items = info.get('items')
        if not isinstance(items, (list, tuple)):
            continue
        for entry in items:
            if not isinstance(entry, Mapping):
                continue
            name = clean_text(entry.get('title')) or clean_text(
                entry.get('name')
            )
            vals = _scalar_or_list(
                entry.get('text')
                if 'text' in entry
                else entry.get('values') or entry.get('value')
            )
            if name is not None or vals:
                out.append({'name': name, 'values': vals})
    return out


def extract_ice_item_props(res: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Extract ICE SSR product attributes (never from ``skuBase.props``)."""
    root = as_map(res)
    item = as_map(root.get('item'))
    comps = as_map(root.get('componentsVO'))
    raw_props = root.get('props')

    candidates: list[Any] = [
        root.get('itemProp'),
        item.get('itemProp'),
        root.get('properties'),
        item.get('properties'),
    ]
    if isinstance(raw_props, (list, tuple)):
        candidates.append(raw_props)
    elif isinstance(raw_props, Mapping):
        for k in ('itemProp', 'properties'):
            if raw_props.get(k) is not None:
                candidates.append(raw_props.get(k))

    merged: list[dict[str, Any]] = []
    seen: set[str] = set()
    for cand in candidates:
        for prop in normalise_props_any(cand):
            key = str(prop.get('name') or '')
            if key and key in seen:
                continue
            if key:
                seen.add(key)
            merged.append(prop)

    for ext_node in (comps.get('extensionInfoVO'), item.get('extensionInfoVO')):
        for prop in extract_extension_info_props(ext_node):
            key = str(prop.get('name') or '')
            if key and key in seen:
                continue
            if key:
                seen.add(key)
            merged.append(prop)
    return merged


def extract_real_3_4_images(
    *nodes: Mapping[str, Any],
    clean_urls_fn: Callable[[Any], list[str]],
) -> list[str]:
    """Return only real 3:4 image sources; never derive from square images."""
    for node in nodes:
        if not isinstance(node, Mapping):
            continue
        for key in REAL_3_4_IMAGE_KEYS:
            if key not in node:
                continue
            imgs = clean_urls_fn(node.get(key))
            if imgs:
                return imgs
    return []


def mark_image_manifests(
    out: dict[str, Any],
    *nodes: Mapping[str, Any],
    clean: Callable[[Any], list[str]],
    square_keys: tuple[str, ...] = ('images',),
) -> None:
    sources = dict(out.get('image_list_sources') or {})
    for field, keys in [
        ('images', square_keys),
        ('images_3_4', REAL_3_4_IMAGE_KEYS),
    ]:
        for node in nodes:
            for key in keys:
                raw = node.get(key)
                if not isinstance(raw, list) or not raw and field == 'images':
                    continue
                urls = clean(raw)
                if len(raw) == len(urls) and urls == out.get(field):
                    sources[field] = key
                    break
            if field in sources:
                break
    if sources:
        out['image_list_sources'] = sources


def extract_specs_list(
    raw_specs: Any, *, strip_fn: Callable[[str], str]
) -> list[dict[str, Any]]:
    """Normalise ``TaobaoHcDetailData.specsList`` preserving ``sortOrder``."""
    if not isinstance(raw_specs, (list, tuple)):
        return []
    out: list[dict[str, Any]] = []
    for row in raw_specs:
        if not isinstance(row, Mapping):
            continue
        vals: list[dict[str, Any]] = []
        raw_vals = row.get('values') or row.get('value') or ()
        if isinstance(raw_vals, (list, tuple)):
            for v in raw_vals:
                if not isinstance(v, Mapping):
                    continue
                item: dict[str, Any] = {
                    'vid': clean_text(v.get('vid')),
                    'name': clean_text(v.get('name')),
                    'image': strip_fn(clean_text(v.get('image')) or ''),
                }
                if v.get('sortOrder') is not None:
                    item['sortOrder'] = clean_text(v.get('sortOrder'))
                vals.append(item)
        group: dict[str, Any] = {
            'pid': clean_text(row.get('pid')),
            'name': clean_text(row.get('name')),
            'hasImage': clean_text(row.get('hasImage')),
            'values': vals,
        }
        if row.get('sortOrder') is not None:
            group['sortOrder'] = clean_text(row.get('sortOrder'))
        out.append(group)
    return out


def extract_sku_meta_fields(
    row: Mapping[str, Any], entry: Mapping[str, Any]
) -> dict[str, Any]:
    """Extract optional per-SKU fields (``moreQuantity``, ``sugProm``, etc.)."""
    price_map = as_map(entry.get('price'))
    sub_map = as_map(entry.get('subPrice'))
    extra: dict[str, Any] = {}
    pairs = (
        (
            'more_quantity',
            clean_text(entry.get('moreQuantity'))
            or clean_text(row.get('moreQuantity')),
        ),
        (
            'quantity_text',
            clean_text(entry.get('quantityText'))
            or clean_text(row.get('quantityText')),
        ),
        (
            'logistics_time',
            clean_text(entry.get('logisticsTime'))
            or clean_text(row.get('logisticsTime')),
        ),
        (
            'sug_prom',
            price_map.get('sugProm')
            if price_map.get('sugProm') is not None
            else entry.get('sugProm'),
        ),
        (
            'show_title',
            clean_text(price_map.get('showTitle'))
            or clean_text(entry.get('showTitle')),
        ),
        (
            'price_title',
            clean_text(price_map.get('priceTitle'))
            or clean_text(sub_map.get('priceTitle'))
            or clean_text(entry.get('priceTitle')),
        ),
        (
            'price_tail',
            clean_text(price_map.get('priceTail'))
            or clean_text(entry.get('priceTail')),
        ),
        (
            'price_color',
            clean_text(price_map.get('priceColor'))
            or clean_text(entry.get('priceColor')),
        ),
        (
            'price_money',
            clean_text(price_map.get('priceMoney'))
            or clean_text(entry.get('priceMoney')),
        ),
        (
            'sub_price',
            clean_text(sub_map.get('priceText'))
            or fen_to_yuan(sub_map.get('priceMoney')),
        ),
    )
    for k, v in pairs:
        if v is not None:
            extra[k] = v
    return extra


def _first_map(
    nodes: tuple[Mapping[str, Any], ...], *keys: str
) -> dict[str, Any]:
    for node in nodes:
        for key in keys:
            val = node.get(key)
            if isinstance(val, Mapping) and val:
                return dict(val)
    return {}


def _first_val(nodes: tuple[Mapping[str, Any], ...], *keys: str) -> Any:
    for node in nodes:
        for key in keys:
            if key in node and node.get(key) is not None:
                return node.get(key)
    return None


def _first_text(nodes: tuple[Mapping[str, Any], ...], *keys: str) -> str | None:
    for node in nodes:
        for key in keys:
            txt = clean_text(node.get(key))
            if txt is not None:
                return txt
    return None


def _extract_up_shelf_date_m(
    nodes: tuple[Mapping[str, Any], ...],
    sort_node: Mapping[str, Any],
    diagnose_node: Mapping[str, Any],
) -> str | None:
    for src in (*nodes, sort_node, diagnose_node):
        val = src.get('upShelfDate_m')
        if isinstance(val, Mapping):
            txt = clean_text(val.get('value'))
            if txt is not None:
                return txt
        txt = clean_text(val)
        if txt is not None:
            return txt
    return None


def apply_collected_extras(
    out: dict[str, Any],
    raw: Mapping[str, Any],
    *,
    extra_nodes: tuple[Mapping[str, Any], ...] = (),
    strip_fn: Callable[[str], str],
    clean_urls_fn: Callable[[Any], list[str]],
) -> dict[str, Any]:
    """Populate all reverse-noted fields across every detail parser path."""
    root = as_map(raw)
    nodes = (root, *(as_map(n) for n in extra_nodes))

    consumer = as_map(_first_val(nodes, 'consumerProtection'))
    sp_direct = _first_map(nodes, 'serviceProtection')
    sp_nested = as_map(consumer.get('serviceProtection'))
    service_protection = sp_direct or sp_nested
    if service_protection and 'items' not in service_protection:
        if isinstance(consumer.get('items'), (list, tuple)):
            service_protection = {
                **service_protection,
                'items': list(consumer['items']),
            }
    elif not service_protection and isinstance(
        consumer.get('items'), (list, tuple)
    ):
        service_protection = {'items': list(consumer['items'])}

    basic_service = _first_map(nodes, 'basicService')
    if not basic_service and isinstance(
        service_protection.get('basicService'), Mapping
    ):
        basic_service = dict(service_protection['basicService'])

    resource = as_map(_first_val(nodes, 'resource'))
    gif = _first_map(nodes, 'guaranteeItemFloat')
    if not gif and isinstance(resource.get('guaranteeItemFloat'), Mapping):
        gif = dict(resource['guaranteeItemFloat'])

    def _service_list(key: str) -> list[Any]:
        val = _first_val(nodes, key)
        if isinstance(val, (list, tuple)):
            return list(val)
        g_val = gif.get(key)
        return list(g_val) if isinstance(g_val, (list, tuple)) else []

    out['basic_service'] = basic_service
    out['service_protection'] = service_protection
    out['guarantee_item_float'] = gif
    out['delivery_service'] = _service_list('deliveryService')
    out['origin_service'] = _service_list('originService')
    out['old_float_service'] = _service_list('oldFloatService')

    raw_specs_list = _first_val(nodes, 'specsList')
    out['specs_list'] = extract_specs_list(raw_specs_list, strip_fn=strip_fn)
    out['specs'] = _first_map(nodes, 'specs')

    item_node = as_map(root.get('item'))
    comps_node = as_map(root.get('componentsVO'))
    ext_vo = _first_map((comps_node, item_node, root), 'extensionInfoVO')
    out['extension_info'] = ext_vo

    goods_name = _first_text(nodes, 'goodsName')
    out['goods_name'] = goods_name
    if not out.get('title') and goods_name:
        out['title'] = goods_name
    if not out.get('item_id'):
        out['item_id'] = _first_text(nodes, 'goodsId')

    one_main = clean_urls_fn(_first_val(nodes, 'oneMainImages'))
    out['one_main_images'] = one_main
    if not out.get('images'):
        main_fallback = clean_urls_fn(_first_val(nodes, 'mainImages'))
        if main_fallback:
            out['images'] = main_fallback
        elif one_main:
            out['images'] = list(one_main)

    thumb_raw = _first_text(nodes, 'thumb', 'thumbImg')
    out['thumb'] = strip_fn(thumb_raw) if thumb_raw else None

    if not out.get('images_3_4'):
        real_34 = extract_real_3_4_images(*nodes, clean_urls_fn=clean_urls_fn)
        if real_34:
            out['images_3_4'] = real_34

    price_sec = as_map(_first_val(nodes, 'priceSectionData'))
    ps_price = as_map(price_sec.get('price'))
    ps_extra = as_map(price_sec.get('extraPrice'))
    price_vo = as_map(_first_val(nodes, 'priceVO'))
    pv_price = as_map(price_vo.get('price'))
    sku_core = as_map(_first_val(nodes, 'skuCore'))
    sku2 = as_map(sku_core.get('sku2Info') or sku_core.get('sku2info'))
    agg = as_map(sku2.get('0'))
    agg_price = as_map(agg.get('price'))
    agg_sub = as_map(agg.get('subPrice'))
    p_nodes = (root, ps_price, ps_extra, price_vo, pv_price, agg_price, agg_sub)

    out['price_title'] = _first_text(p_nodes, 'priceTitle')
    out['price_tail'] = _first_text(p_nodes, 'priceTail')
    out['price_color'] = _first_text(p_nodes, 'priceColor')
    out['show_title'] = _first_text(p_nodes, 'showTitle')
    out['line_through'] = _first_text(p_nodes, 'lineThrough')
    out['sug_prom'] = _first_val(p_nodes, 'sugProm')
    if not out.get('price') and (ps_price or pv_price):
        out['price'] = _first_text((ps_price, pv_price), 'priceText') or (
            fen_to_yuan(_first_text((ps_price, pv_price), 'priceMoney'))
        )
    if not out.get('price_money'):
        out['price_money'] = _first_text((ps_price, pv_price), 'priceMoney')
    if not out.get('origin_price') and ps_extra:
        out['origin_price'] = _first_text((ps_extra,), 'priceText') or (
            fen_to_yuan(ps_extra.get('priceMoney'))
        )

    out['more_quantity'] = _first_text((root, agg, *nodes[1:]), 'moreQuantity')
    out['sell_total'] = _first_text(nodes, 'sellTotal')
    sold_q = root.get('soldQuantity')
    sold_q_map = as_map(sold_q) if isinstance(sold_q, Mapping) else {}
    out['sold_total_count'] = _first_text(
        (*nodes, sold_q_map), 'soldTotalCount'
    )
    if out.get('sold') is None:
        sold_promo = as_map(_first_val(nodes, 'soldQuantityPromotion'))
        for cand in (
            sold_promo.get('soldQuantity'),
            out.get('sold_total_count'),
            out.get('sell_total'),
        ):
            if (num := as_int(cand)) is not None:
                out['sold'] = num
                break

    sort_node = as_map(_first_val(nodes, 'sort'))
    diagnose_node = _first_map(nodes, 'diagnoseInfoV2')
    out['diagnose_info_v2'] = diagnose_node
    out['up_shelf_date_m'] = _extract_up_shelf_date_m(
        nodes, sort_node, diagnose_node
    )
    out['sort_order'] = _first_text(nodes, 'sortOrder')

    delivery_node = as_map(out.get('delivery'))
    delivery_fee = as_map(_first_val(nodes, 'deliveryFee'))
    df_data = as_map(delivery_fee.get('data'))
    out['area_id'] = _first_text((*nodes, delivery_node, df_data), 'areaId')
    out['postage'] = _first_text((*nodes, delivery_node), 'postage', 'freight')
    if not out.get('send_city'):
        out['send_city'] = _first_text(
            (*nodes, delivery_node, df_data),
            'sendCity',
            'from',
            'deliveryFromAddr',
        )

    seller_node = as_map(_first_val(nodes, 'seller'))
    out['shop_type'] = _first_text((*nodes, seller_node), 'shopType')
    if not out.get('shop_id'):
        out['shop_id'] = _first_text(nodes, 'mallId')
    if not out.get('shop_name'):
        out['shop_name'] = _first_text(nodes, 'mallName')
    if not out.get('seller_id'):
        out['seller_id'] = _first_text((seller_node,), 'userId')

    out['fav_count'] = _first_text(nodes, 'favCount')
    on_sale = _first_val(nodes, 'onSale')
    if isinstance(on_sale, bool):
        out['on_sale'] = on_sale
    out['root_category_name'] = _first_text(
        (*nodes, ext_vo), 'rootCategoryName'
    )
    out['taobao_desc_url'] = _first_text(nodes, 'taobaoDescUrl')
    out['tmall_desc_url'] = _first_text(nodes, 'tmallDescUrl')
    if not out.get('pc_desc_url'):
        out['pc_desc_url'] = _first_text(nodes, 'taobaoPcDescUrl')
    if not out.get('video_url'):
        raw_vid = _first_val(nodes, 'video')
        if isinstance(raw_vid, str) and raw_vid.strip():
            out['video_url'] = raw_vid.strip()

    promo = as_map(_first_val(nodes, 'promotion'))
    out['login_promotion'] = _first_val((*nodes, promo), 'loginPromotion')
    if not out.get('sku_props') and out['specs_list']:
        out['sku_props'] = out['specs_list']
        if not out.get('sale_props'):
            out['sale_props'] = [
                {
                    'name': g.get('name'),
                    'values': [
                        v['name']
                        for v in (g.get('values') or ())
                        if isinstance(v, Mapping) and v.get('name')
                    ],
                }
                for g in out['specs_list']
            ]
    return out
