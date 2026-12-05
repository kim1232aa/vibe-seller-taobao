"""Multi-platform parsers (Tmall, 1688, Douyin, JD, Kuaishou) + mojibake repair.

Keeps ``detail.py`` under the 800-line ceiling by housing the shared 47-field
normalisation, Windows cp936/GBK surrogateescape repair, and platform parsers.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from app.taobao_collect import (
    desc_decrypt,
    detail,
    douyin_capture,
    field_extractors,
    jd_capture,
    kuaishou_capture,
    regexes,
)
from app.taobao_collect.field_extractors import (
    repair_cdp_mojibake,  # noqa: F401
    sanitize_detail_payload,
)
from app.taobao_collect.regexes import (
    DETAIL_FIELDS,  # noqa: F401
    as_int,
    as_map,
    clean_text,
    empty_detail,
    pick_from,
    set_detail_images,
)

_TMALL_HDR_MAP: dict[str, tuple[str, ...]] = {
    k: tuple(v.split())
    for k, v in (
        (
            'category_id',
            'x-cat-id x-category-id x-tmall-catid categoryid '
            'category-id catid cat-id at_cat at_catid',
        ),
        (
            'root_category_id',
            'x-root-cat-id rootcategoryid root-category-id rootcatid',
        ),
        (
            'brand_value_id',
            'x-brand-id x-tmall-brandid brandvalueid '
            'brand-value-id brandid brand-id',
        ),
        ('item_id', 'x-item-id itemid item-id'),
        ('shop_id', 'x-shop-id shopid shop-id'),
        ('seller_id', 'x-seller-id sellerid userid'),
        ('spu_id', 'x-spu-id spuid spu-id'),
    )
}
_1688_FIELD_PAIRS = (
    ('category_id', 'categoryId'),
    ('root_category_id', 'rootCategoryId'),
    ('category_name', 'categoryName'),
    ('shop_name', 'companyName'),
    ('seller_id', 'sellerUserId'),
    ('seller_nick', 'sellerLoginId'),
    ('send_city', 'location'),
    ('spu_id', 'spuId'),
)
_TSHOP_FIELD_PAIRS = (
    ('category_id', 'categoryId'),
    ('root_category_id', 'rootCatId'),
    ('brand_value_id', 'brandId'),
    ('shop_id', 'shopId'),
    ('seller_id', 'userId'),
    ('seller_nick', 'sellerNickName'),
    ('spu_id', 'spuId'),
)
_BLOCKED_HTML_MARKERS = (
    'login.taobao.com',
    'loginmyseller.taobao.com',
    'login.1688.com',
    'passport.jd.com',
    '_____tmd_____/punish',
    'bixi.alicdn.com/punish',
    'fm-login-id',
    'alibaba-login-box',
    'nc_1_n1z',
    'x5secdata',
    'rgv587',
    '请登录',
    '扫码登录',
    '安全验证',
    '拖动滑块',
    '验证码',
)


def _clean_imgs(urls_in: Any) -> list[str]:
    return field_extractors.clean_imgs_with(
        urls_in, strip_fn=detail.strip_cdn_suffix
    )


def _html_imgs(html_text: str, *, alicdn_only: bool = True) -> list[str]:
    return _clean_imgs(
        regexes.extract_html_images(
            html_text, alicdn_only=alicdn_only, include_protocol_relative=True
        )
    )


def _guard_html_fallback(
    platform: str, html_text: str, out: dict[str, Any]
) -> None:
    """Reject empty or login/captcha-gated HTML fallbacks."""
    lowered = (html_text or '').lower()
    if any(marker in lowered for marker in _BLOCKED_HTML_MARKERS):
        raise detail.DetailError(f'{platform} page blocked by login or captcha')
    if not out.get('title') and not out.get('images'):
        raise detail.DetailError(
            f'{platform} detail empty: no structured payload, title, or images'
        )


def extract_ice_category_fields(
    res: Mapping[str, Any],
) -> dict[str, str | None]:
    """Extract category/brand/send_city metadata from ICE SSR candidates."""
    root = as_map(res)
    item, comps = as_map(root.get('item')), as_map(root.get('componentsVO'))
    ext = as_map(comps.get('extensionInfoVO'))
    iext = as_map(item.get('extensionInfoVO'))
    cvo, bvo = as_map(comps.get('categoryVO')), as_map(comps.get('brandVO'))
    brand = as_map(root.get('brand') or item.get('brand'))
    dvo = as_map(comps.get('deliveryVO'))
    nodes = (item, root, ext, iext, cvo)
    return {
        'category_id': pick_from(nodes, ('categoryId', 'catId')),
        'root_category_id': pick_from(nodes, ('rootCategoryId', 'rootCatId')),
        'category_name': pick_from(nodes, ('categoryName', 'catName')),
        'brand_value_id': pick_from(
            (item, root, ext, iext, bvo, brand),
            ('brandValueId', 'brandId', 'id'),
        ),
        'send_city': pick_from(
            (item, dvo), ('sendCity', 'deliveryFromAddr', 'from')
        ),
    }


def enrich_getdetail_fields(
    out: dict[str, Any], raw: Mapping[str, Any]
) -> dict[str, Any]:
    """Populate the full 47-field skeleton for a ``getdetail`` payload."""
    seller = as_map(raw.get('seller'))
    price_vo = as_map(raw.get('priceVO'))
    extra_price = as_map(raw.get('extraPrice'))
    videos: list[dict[str, Any]] = []
    raw_videos = raw.get('videos')
    if isinstance(raw_videos, (list, tuple)):
        for v in raw_videos:
            if isinstance(v, Mapping):
                videos.append({
                    'videoId': clean_text(v.get('videoId')),
                    'url': clean_text(v.get('url')),
                    'thumb': clean_text(v.get('videoThumbnailURL')),
                    'dimension': clean_text(v.get('spatialVideoDimension')),
                    'type': v.get('type'),
                })
    out['videos'] = videos
    if not out.get('video_url') and videos:
        out['video_url'] = videos[0].get('url')
    out['price_money'] = clean_text(price_vo.get('priceMoney')) or clean_text(
        as_map(price_vo.get('price')).get('priceMoney')
    )
    out['sub_price_text'] = clean_text(extra_price.get('priceText'))
    out['sales_desc'] = clean_text(raw.get('salesDesc'))
    out['root_category_id'] = clean_text(
        raw.get('rootCategoryId')
    ) or clean_text(raw.get('rootCatId'))
    out['category_name'] = clean_text(raw.get('categoryName')) or clean_text(
        raw.get('catName')
    )
    out['brand_value_id'] = clean_text(raw.get('brandValueId')) or clean_text(
        raw.get('brandId')
    )
    out['shop_id'] = out.get('shop_id') or clean_text(seller.get('shopId'))
    out['seller_id'] = out.get('seller_id') or pick_from(
        (seller,), ('sellerId', 'userId')
    )
    out['seller_nick'] = pick_from((raw, seller), ('sellerNick',))
    out['shop_name'] = pick_from((raw, seller), ('shopName',))
    out['seller_type'] = pick_from((raw, seller), ('sellerType',))
    out['credit_level'] = pick_from((raw, seller), ('creditLevel',))
    out['pc_shop_url'] = pick_from((raw, seller), ('pcShopUrl',))
    icon = pick_from((raw, seller), ('shopIcon',))
    out['shop_icon'] = detail.strip_cdn_suffix(icon) if icon else None
    evals = raw.get('evaluates') or seller.get('evaluates')
    out['evaluates'] = list(evals) if isinstance(evals, (list, tuple)) else []
    out['qr_code'] = clean_text(raw.get('qrCode'))
    out['use_wireless_desc'] = clean_text(raw.get('useWirelessDesc'))
    out['spu_id'] = clean_text(raw.get('spuId'))
    field_extractors.apply_collected_extras(
        out,
        raw,
        extra_nodes=(seller, price_vo, extra_price),
        strip_fn=detail.strip_cdn_suffix,
        clean_urls_fn=detail.normalise_image_urls,
    )
    return sanitize_detail_payload(out)


def analysis_meta_from_tmall_html(html_text: str | None) -> dict[str, Any]:
    """Extract category/brand/shop/item IDs from Tmall HTML ``<meta>`` tags."""
    kv = regexes.extract_meta_kv(html_text)
    res: dict[str, Any] = {
        f: pick_from((kv,), ks) for f, ks in _TMALL_HDR_MAP.items()
    }
    res['meta'] = kv
    return res


def analysis_header_from_tmall(
    headers: Mapping[str, str] | Sequence[tuple[str, str]] | str | None,
    html_text: str | None = None,
) -> dict[str, Any]:
    """Extract category/brand/shop/item IDs from Tmall HTTP response headers."""
    hdrs = regexes.parse_headers_dict(headers)
    kv = dict(hdrs)
    for val in hdrs.values():
        for k, v in regexes.extract_kv_pairs(val):
            kv.setdefault(k.lower(), v)
    if html_text:
        for k, v in regexes.extract_meta_kv(html_text).items():
            kv.setdefault(k, v)
    res: dict[str, Any] = {
        f: pick_from((kv,), ks) for f, ks in _TMALL_HDR_MAP.items()
    }
    res['headers'] = hdrs
    return res


def analysis_cat_id_from_header_from_tmall(
    headers_or_parsed: Any, html_text: str | None = None
) -> str | None:
    """Return the category id extracted from Tmall headers or meta tags."""
    if (
        isinstance(headers_or_parsed, Mapping)
        and 'headers' in headers_or_parsed
    ):
        return clean_text(headers_or_parsed.get('category_id'))
    parsed = analysis_header_from_tmall(headers_or_parsed, html_text)
    return clean_text(parsed.get('category_id'))


def _merge_tmall_headers(
    out: dict[str, Any], hdr_info: Mapping[str, Any]
) -> dict[str, Any]:
    for key in _TMALL_HDR_MAP:
        out[key] = out.get(key) or hdr_info.get(key)
    return sanitize_detail_payload(out)


def _parse_tshop_setup(
    setup: Mapping[str, Any],
    html_text: str,
    item_id: str | None,
    hdr_info: Mapping[str, Any],
) -> dict[str, Any]:
    ido, val = as_map(setup.get('itemDO')), as_map(setup.get('valItemInfo'))
    det, api = as_map(setup.get('detail')), as_map(setup.get('api'))
    ppics = as_map(setup.get('propertyPics') or val.get('propertyPics'))
    out = empty_detail(
        'tmall', clean_text(ido.get('itemId')) or item_id, source='tmall_tshop'
    )
    out['title'] = clean_text(ido.get('title')) or regexes.extract_html_title(
        html_text
    )
    set_detail_images(
        out,
        _clean_imgs(ppics.get('default') or ido.get('images'))
        or _html_imgs(html_text),
    )
    out['images_3_4'] = field_extractors.extract_real_3_4_images(
        ido, setup, clean_urls_fn=_clean_imgs
    )
    field_extractors.mark_image_manifests(out, ppics, ido, setup, clean=_clean_imgs, square_keys=('default', 'images'))
    detail.set_merchant_code(out, ido, setup)
    reserve = clean_text(ido.get('reservePrice'))
    out['skus'] = regexes.parse_tshop_skus(val, reserve)
    out['price'] = pick_from((det, ido), ('defaultItemPrice', 'reservePrice'))
    out['origin_price'] = reserve
    out['stock'] = as_int(ido.get('quantity'))
    out['sold'] = as_int(det.get('sellCount'))
    for dst, key in _TSHOP_FIELD_PAIRS:
        out[dst] = clean_text(ido.get(key))
    pc_url = pick_from((api,), ('httpsDescUrl', 'descUrl'))
    out['pc_desc_url'] = pc_url
    out['desc'] = {'images': [], 'pc_url': pc_url, 'html': None}
    field_extractors.apply_collected_extras(
        out,
        setup,
        extra_nodes=(ido, det, val),
        strip_fn=detail.strip_cdn_suffix,
        clean_urls_fn=_clean_imgs,
    )
    return _merge_tmall_headers(out, hdr_info)


def parse_tmall_detail(
    html_or_data: Any,
    item_id: str | int | None = None,
    *,
    headers: Any = None,
    ice_res: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Parse a Tmall item from ICE SSR, ``TShop.Setup``, or ``apiStack``."""
    id_str = clean_text(item_id)
    html_text = html_or_data if isinstance(html_or_data, str) else ''
    hdr_info = analysis_header_from_tmall(headers, html_text)
    if ice_res is None and isinstance(html_or_data, Mapping):
        if 'item' in html_or_data or 'skuBase' in html_or_data:
            ice_res = html_or_data
    if ice_res is None and html_text:
        ice_ctx = regexes.extract_js_object(html_text, '__ICE_APP_CONTEXT__')
        if isinstance(ice_ctx, Mapping):
            cand = (
                as_map(ice_ctx.get('loaderData'))
                .get('home', {})
                .get('data', {})
                .get('res')
            )
            ice_res = cand if isinstance(cand, Mapping) else None
    if ice_res is not None:
        base = detail.normalise_ice_res(ice_res)
        base['platform'], base['source'] = 'tmall', 'tmall_ice_ssr'
        base['item_id'] = base.get('item_id') or id_str
        out = _merge_tmall_headers(base, hdr_info)
        _guard_html_fallback('tmall', html_text, out)
        return out
    if html_text:
        tshop = regexes.extract_js_object(html_text, 'TShop.Setup(')
        if isinstance(tshop, Mapping):
            out = _parse_tshop_setup(tshop, html_text, id_str, hdr_info)
            _guard_html_fallback('tmall', html_text, out)
            return out
        try:
            stack = detail.extract_api_stack(html_text)
        except ValueError:
            stack = None
        if isinstance(stack, Mapping):
            raw = detail.unwrap_mtop(stack) if 'ret' in stack else stack
            norm = detail.normalise_detail(raw)
            out = empty_detail(
                'tmall', norm.get('item_id') or id_str, source='tmall_api_stack'
            )
            out.update({k: v for k, v in norm.items() if v is not None and k not in ('platform', 'source')})
            out['platform'] = 'tmall'
            out['source'] = 'tmall_api_stack'
            out['item_id'] = out.get('item_id') or id_str
            out = _merge_tmall_headers(out, hdr_info)
            _guard_html_fallback('tmall', html_text, out)
            return out
    out = empty_detail('tmall', id_str, source='tmall_html')
    out['title'] = regexes.extract_html_title(html_text)
    set_detail_images(out, _html_imgs(html_text))
    _guard_html_fallback('tmall', html_text, out)
    return _merge_tmall_headers(out, hdr_info)


async def analysis_detail_from_tmall(
    page_or_html: Any,
    item_id: str | int | None = None,
    *,
    headers: Any = None,
    raw_html: str | None = None,
) -> dict[str, Any]:
    """Collect and normalise a Tmall item from a live page or HTML."""
    id_str = clean_text(item_id)
    target = (
        f'https://detail.tmall.com/item.htm?id={id_str}' if id_str else None
    )
    ev, html_text = await desc_decrypt.read_page_or_html(
        page_or_html,
        raw_html,
        '(() => window.__ICE_APP_CONTEXT__?.loaderData?.home?.data?.res) || null',
        target,
    )
    payload = html_text or (
        page_or_html if isinstance(page_or_html, Mapping) else ''
    )
    ice = ev if isinstance(ev, Mapping) else None
    return parse_tmall_detail(payload, id_str, headers=headers, ice_res=ice)


def _find_1688_module(
    init_data: Mapping[str, Any], comp_name: str
) -> dict[str, Any]:
    data_map = as_map(init_data.get('data'))
    direct = data_map.get(comp_name)
    if isinstance(direct, Mapping):
        inner = direct.get('data')
        return as_map(inner) if isinstance(inner, Mapping) else dict(direct)
    short = comp_name.rsplit('/', 1)[-1]
    for key, mod in data_map.items():
        if not isinstance(mod, Mapping):
            continue
        ctype = str(mod.get('componentType') or '')
        if ctype == comp_name or short in ctype or short in str(key):
            inner = mod.get('data')
            return as_map(inner) if isinstance(inner, Mapping) else dict(mod)
    return {}


def parse_1688_detail(
    html_or_data: Any,
    item_id: str | int | None = None,
    *,
    init_data: Mapping[str, Any] | None = None,
    context_model: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Parse 1688 offer detail from ``__INIT_DATA``, ``context``, or HTML."""
    id_str = clean_text(item_id)
    html_text = html_or_data if isinstance(html_or_data, str) else ''
    if init_data is None and html_text:
        cand = regexes.extract_js_object(html_text, '__INIT_DATA')
        init_data = cand if isinstance(cand, Mapping) else None
    if context_model is None and html_text:
        ctx = regexes.extract_js_object(html_text, 'window.context')
        if isinstance(ctx, Mapping):
            cand = (
                as_map(ctx.get('result'))
                .get('global', {})
                .get('globalData', {})
                .get('model')
            )
            context_model = cand if isinstance(cand, Mapping) else None

    if isinstance(init_data, Mapping):
        gd = as_map(init_data.get('globalData'))
        mp = _find_1688_module(init_data, '@ali/tdmod-pc-od-main-pic')
        dm = _find_1688_module(init_data, '@ali/tdmod-od-pc-offer-description')
        offer = as_map(
            gd.get('offerBaseInfo') or init_data.get('offerBaseInfo')
        )
        nodes: tuple[Mapping[str, Any], ...] = (
            offer,
            as_map(gd.get('tempModel')),
            gd,
            init_data,
        )
        sku_model = as_map(gd.get('skuModel') or init_data.get('skuModel'))
        srcs = (
            gd.get('images'),
            mp.get('offerImgList'),
            mp.get('mainPicList'),
            mp.get('images'),
        )
        raw_imgs = [
            it for s in srcs if isinstance(s, (list, tuple)) for it in s
        ]
        vid = as_map(mp.get('video') or gd.get('video') or gd.get('videoModel'))
        pc_url = pick_from((dm, gd), ('detailUrl',))
        source, def_price, def_sold = '1688_init_data', None, None
    elif isinstance(context_model, Mapping):
        offer = as_map(
            context_model.get('offerDetail')
            or context_model.get('offerBaseInfo')
        )
        seller = as_map(
            context_model.get('sellerModel')
            or context_model.get('companyModel')
        )
        trade = as_map(context_model.get('tradeModel'))
        nodes = (offer, seller, context_model)
        sku_model = as_map(context_model.get('skuModel'))
        raw_imgs = list(
            offer.get('imageList')
            or context_model.get('images')
            or context_model.get('imageList')
            or ()
        )
        vid = as_map(context_model.get('video'))
        pc_url = clean_text(context_model.get('detailUrl'))
        source = '1688_context_model'
        def_price = clean_text(trade.get('price'))
        def_sold = as_int(trade.get('saledCount'))
    else:
        out = empty_detail('1688', id_str, source='1688_html')
        out['title'] = regexes.extract_html_title(html_text)
        imgs = _html_imgs(html_text)
        for extra in _clean_imgs(regexes.extract_alicdn_originals(html_text)):
            if extra not in imgs:
                imgs.append(extra)
        set_detail_images(out, imgs)
        _guard_html_fallback('1688', html_text, out)
        return sanitize_detail_payload(out)

    out = empty_detail(
        '1688', pick_from(nodes, ('offerId',)) or id_str, source=source
    )
    out['title'] = pick_from(
        nodes, ('subject', 'offerTitle', 'title')
    ) or regexes.extract_html_title(html_text)
    set_detail_images(out, _clean_imgs(raw_imgs) or _html_imgs(html_text))
    out['images_3_4'] = field_extractors.extract_real_3_4_images(
        *nodes, clean_urls_fn=_clean_imgs
    )
    field_extractors.mark_image_manifests(out, {'images': raw_imgs}, *nodes, clean=_clean_imgs)
    out['video_url'] = pick_from((vid,), ('videoUrl', 'url'))
    out['sku_props'], out['sale_props'] = regexes.parse_1688_sku_props(
        sku_model.get('skuProps'), strip_img=detail.strip_cdn_suffix
    )
    raw_1688_props = next(
        (
            n.get(k)
            for n in nodes
            for k in (
                'productFeatureList',
                'featureList',
                'itemProp',
                'properties',
            )
            if n.get(k)
        ),
        None,
    )
    out['props'] = field_extractors.normalise_props_any(raw_1688_props)
    scale = pick_from((sku_model, *nodes), ('skuPriceScale',))
    out['skus'], qty_sum, price = regexes.parse_1688_skus(
        sku_model.get('skuInfoMap'), scale
    )
    out['price'] = price or def_price or pick_from(nodes, ('price',))
    out['stock'] = as_int(pick_from(nodes, ('canBookedAmount',))) or qty_sum
    out['sold'] = def_sold or as_int(pick_from(nodes, ('saledCount',)))
    for dst, key in _1688_FIELD_PAIRS:
        out[dst] = pick_from(nodes, (key,))
    out['shop_name'] = out['shop_name'] or pick_from(nodes, ('shopName',))
    out['pc_desc_url'] = pc_url
    out['desc'] = {'images': [], 'pc_url': pc_url, 'html': None}
    field_extractors.apply_collected_extras(
        out,
        nodes[0] if nodes else {},
        extra_nodes=nodes[1:],
        strip_fn=detail.strip_cdn_suffix,
        clean_urls_fn=_clean_imgs,
    )
    cleaned = sanitize_detail_payload(out)
    _guard_html_fallback('1688', html_text, cleaned)
    return cleaned


async def collect_1688_detail(
    page_or_html: Any,
    item_id: str | int | None = None,
    *,
    raw_html: str | None = None,
) -> dict[str, Any]:
    """Collect and normalise a 1688 offer from a live page or HTML."""
    id_str = clean_text(item_id)
    target = f'https://detail.1688.com/offer/{id_str}.html' if id_str else None
    js_expr = (
        '(() => ({initData: window.__INIT_DATA || null, '
        'contextModel: window.context?.result?.global?.globalData?.model || null}))()'
    )
    ev, html_text = await desc_decrypt.read_page_or_html(
        page_or_html, raw_html, js_expr, target
    )
    init_data = ev.get('initData') if isinstance(ev, Mapping) else None
    ctx_model = ev.get('contextModel') if isinstance(ev, Mapping) else None
    return parse_1688_detail(
        html_text,
        id_str,
        init_data=init_data if isinstance(init_data, Mapping) else None,
        context_model=ctx_model if isinstance(ctx_model, Mapping) else None,
    )


def parse_douyin_detail(
    html_or_data: Any,
    item_id: str | int | None = None,
    *,
    source_url: str | None = None,
    pack_payload: Any = None,
    extra_ssr: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Parse Douyin detail from ``pack_payload``, ``goods_detail=``, or SSR."""
    return douyin_capture.parse_douyin_detail(
        html_or_data,
        item_id,
        source_url=source_url,
        pack_payload=pack_payload,
        extra_ssr=extra_ssr,
        guard_fn=_guard_html_fallback,
    )


async def collect_douyin_detail(
    page_or_html: Any,
    item_id: str | int | None = None,
    *,
    source_url: str | None = None,
    pack_payload: Any = None,
) -> dict[str, Any]:
    """Collect Douyin/Haohuo item via live pack XHR capture, URL, or SSR."""
    return await douyin_capture.collect_douyin_detail(
        page_or_html,
        item_id,
        source_url=source_url,
        pack_payload=pack_payload,
        guard_fn=_guard_html_fallback,
    )


def parse_jd_detail(
    html_or_data: Any,
    item_id: str | int | None = None,
    *,
    source_url: str | None = None,
    ware_payload: Any = None,
    desc_payload: Any = None,
    comment_payload: Any = None,
    extra_ssr: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Parse JD detail from the page's own signed ware XHR, or HTML."""
    return jd_capture.parse_jd_detail(
        html_or_data,
        item_id,
        source_url=source_url,
        ware_payload=ware_payload,
        desc_payload=desc_payload,
        comment_payload=comment_payload,
        extra_ssr=extra_ssr,
        guard_fn=_guard_html_fallback,
    )


async def collect_jd_detail(
    page_or_html: Any,
    item_id: str | int | None = None,
    *,
    source_url: str | None = None,
    ware_payload: Any = None,
) -> dict[str, Any]:
    """Collect a JD item via live passive XHR capture, URL, or HTML."""
    return await jd_capture.collect_jd_detail(
        page_or_html,
        item_id,
        source_url=source_url,
        ware_payload=ware_payload,
        guard_fn=_guard_html_fallback,
    )


def parse_kuaishou_detail(
    html_or_data: Any,
    item_id: str | int | None = None,
    *,
    source_url: str | None = None,
    detail_payload: Any = None,
    extra_ssr: Mapping[str, Any] | None = None,
    price_unit: str = 'yuan',
) -> dict[str, Any]:
    """Parse KS detail from the page's own componentized XHR, or HTML."""
    return kuaishou_capture.parse_kuaishou_detail(
        html_or_data,
        item_id,
        source_url=source_url,
        detail_payload=detail_payload,
        extra_ssr=extra_ssr,
        price_unit=price_unit,
        guard_fn=_guard_html_fallback,
    )


async def collect_kuaishou_detail(
    page_or_html: Any,
    item_id: str | int | None = None,
    *,
    source_url: str | None = None,
    detail_payload: Any = None,
    price_unit: str = 'yuan',
) -> dict[str, Any]:
    """Collect a KS item via live passive XHR capture, URL, or HTML."""
    return await kuaishou_capture.collect_kuaishou_detail(
        page_or_html,
        item_id,
        source_url=source_url,
        detail_payload=detail_payload,
        price_unit=price_unit,
        guard_fn=_guard_html_fallback,
    )
