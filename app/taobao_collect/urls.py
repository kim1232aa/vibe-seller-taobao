"""Extract and classify item links across Taobao, Tmall, 1688, and Douyin.

Accepts full desktop/mobile pages, bare numeric IDs, and sharing links
containing embedded ``goods_detail=`` payloads. Rejects short links,
unknown hosts, and unparseable strings rather than guessing, because a
wrong id produces a wrong product and a wrong write-back later.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import re
from typing import Any, Literal
from urllib.parse import ParseResult, parse_qs, unquote, urlparse

Platform = Literal['taobao', 'tmall', '1688', 'douyin']

_ID_QUERY_RE = re.compile(
    r'[?&](?:id|itemId|item_id|product_id|promotion_id|offerId|offer_id)'
    r'=(\d{4,24})',
    re.IGNORECASE,
)
_PATH_ID_RE = re.compile(r'/(?:offer|item)/(\d{4,24})')
_BARE_ID_RE = re.compile(r'\d{6,24}')
_QUERY_ID_KEYS = (
    'id',
    'product_id',
    'promotion_id',
    'itemid',
    'item_id',
    'offerid',
    'offer_id',
)
_SHORT_HOSTS = frozenset({
    't.tb.cn',
    'm.tb.cn',
    's.tb.cn',
    'e.tb.cn',
    'tb.cn',
    'v.tb.cn',
    'v.douyin.com',
})
_ITEM_HOST_PARTS = (
    'taobao.com',
    'tmall.com',
    'tmall.hk',
    'tb.cn',
    '1688.com',
    'jinritemai.com',
    'douyin.com',
)


class ItemUrlError(ValueError):
    """The pasted text is not a link this collector can resolve."""


def public_web_host(parsed: ParseResult) -> str:
    ports = {'http': 80, 'https': 443}
    try:
        if (
            parsed.scheme in ports
            and parsed.username is None and parsed.password is None
            and parsed.port in (None, ports[parsed.scheme])
            and '\\' not in parsed.netloc
        ):
            return parsed.hostname or ''
    except ValueError:
        pass
    return ''


@dataclass(frozen=True)
class ParsedItemUrl:
    """Normalized multi-platform item link breakdown."""

    platform: Platform
    item_id: str
    canonical_url: str
    raw_url: str
    extra: dict[str, Any] = field(default_factory=dict)


def _looks_like_path(url_text: str) -> bool:
    return '/' in url_text and '.' in url_text.split('/', 1)[0]


def _host_supported(host: str) -> bool:
    if not host:
        return False
    return any(
        host == base or host.endswith(f'.{base}') for base in _ITEM_HOST_PARTS
    )


def _detect_platform(host: str) -> Platform:
    if host == 'tmall.com' or host == 'tmall.hk' or '.tmall.' in host:
        return 'tmall'
    if host == '1688.com' or host.endswith('.1688.com'):
        return '1688'
    if (
        host in ('jinritemai.com', 'douyin.com')
        or host.endswith('.jinritemai.com')
        or host.endswith('.douyin.com')
    ):
        return 'douyin'
    return 'taobao'


def _canonical_url(platform: Platform, item_id: str) -> str:
    if platform == 'tmall':
        return f'https://detail.tmall.com/item.htm?id={item_id}'
    if platform == '1688':
        return f'https://detail.1688.com/offer/{item_id}.html'
    if platform == 'douyin':
        return (
            'https://haohuo.jinritemai.com/ecommerce/trade/detail/'
            f'index.html?id={item_id}'
        )
    return f'https://item.taobao.com/item.htm?id={item_id}'


def decode_goods_detail(raw_val: str) -> dict[str, Any] | None:
    """Decode a URL-encoded JSON ``goods_detail=`` query parameter."""
    for candidate in (raw_val, unquote(raw_val)):
        text = candidate.strip()
        if not text.startswith('{'):
            continue
        try:
            parsed = json.loads(text)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            return parsed
    return None


def _folded_query(query_str: str) -> dict[str, list[str]]:
    folded: dict[str, list[str]] = {}
    for key, vals in parse_qs(query_str).items():
        folded.setdefault(key.casefold(), []).extend(vals)
    return folded


def _id_from_goods_detail(gd: dict[str, Any] | None) -> str | None:
    if not isinstance(gd, dict):
        return None
    for key in ('promotion_id', 'product_id', 'item_id', 'id'):
        val = str(gd.get(key) or '').strip()
        if val.isdigit():
            return val
    schema = gd.get('detail_schema')
    if isinstance(schema, str) and '?' in schema:
        qs = _folded_query(urlparse(schema).query)
        for key in ('promotion_id', 'product_id', 'id'):
            vals = qs.get(key) or []
            if vals and str(vals[0]).strip().isdigit():
                return str(vals[0]).strip()
    return None


def _extract_id_from_parsed(
    parsed_url: Any, query: dict[str, list[str]], url_text: str
) -> str | None:
    for key in _QUERY_ID_KEYS:
        values = query.get(key) or []
        if values and str(values[0]).strip().isdigit():
            return str(values[0]).strip()
    path_match = _PATH_ID_RE.search(parsed_url.path or '')
    if path_match:
        return path_match.group(1)
    anywhere = _ID_QUERY_RE.search(url_text)
    return anywhere.group(1) if anywhere else None


def url_matches_target(current_url: str, target_url: str) -> bool:
    """True when *current_url* matches *target_url* in host and item id."""
    if not current_url or current_url == 'about:blank':
        return False
    cur = urlparse(current_url)
    tgt = urlparse(target_url)
    cur_host = (cur.netloc or '').split(':', 1)[0].lower()
    tgt_host = (tgt.netloc or '').split(':', 1)[0].lower()
    if not cur_host or cur_host != tgt_host:
        return False
    cur_id = _extract_id_from_parsed(cur, _folded_query(cur.query), current_url)
    tgt_id = _extract_id_from_parsed(tgt, _folded_query(tgt.query), target_url)
    return not (tgt_id is not None and cur_id != tgt_id)


def parse_item_url(text: str) -> ParsedItemUrl:
    """Parse *text* into a :class:`ParsedItemUrl` across supported platforms.

    Accepts Taobao, Tmall (``.com`` / ``.hk``), 1688, Douyin
    (``haohuo.jinritemai.com`` / ``fxg.jinritemai.com``), or a bare
    numeric item id (defaulting to ``'taobao'``). Raises
    :class:`ItemUrlError` for empty input, unsupported domains, or short
    links without an explicit numeric id.
    """
    raw = (text or '').strip()
    if not raw:
        raise ItemUrlError('请粘贴商品链接或商品 ID')
    if _BARE_ID_RE.fullmatch(raw):
        return ParsedItemUrl(
            platform='taobao',
            item_id=raw,
            canonical_url=_canonical_url('taobao', raw),
            raw_url=raw,
        )
    match = re.search(r'https?://\S+', raw)
    url_text = match.group(0) if match else raw
    url_text = re.sub(r'[，。；！？、）】」]+$', '', url_text)
    parsed = urlparse(url_text)
    if not parsed.netloc and _looks_like_path(url_text):
        parsed = urlparse(f'https://{url_text}')
    host = (parsed.netloc or '').split(':', 1)[0].lower()
    if not _host_supported(host):
        raise ItemUrlError(f'无法识别或不支持的商品域名：{url_text[:80]}')

    platform = _detect_platform(host)
    query = _folded_query(parsed.query)
    extra: dict[str, Any] = {}
    if host == 'fxg.jinritemai.com' or host.endswith('.fxg.jinritemai.com'):
        extra['source_host'] = host
    if query.get('goods_detail'):
        gd_raw = str(query['goods_detail'][0])
        extra['goods_detail_raw'] = gd_raw
        gd_parsed = decode_goods_detail(gd_raw)
        if gd_parsed is not None:
            extra['goods_detail'] = gd_parsed

    item_id = _extract_id_from_parsed(parsed, query, url_text)
    if item_id is None:
        item_id = _id_from_goods_detail(extra.get('goods_detail'))

    if item_id is None:
        if host in _SHORT_HOSTS or host.endswith('.tb.cn') or host == 'tb.cn':
            raise ItemUrlError(
                '这是短链，需要先在浏览器里打开一次拿到真实商品页；'
                '请粘贴展开后的 item.taobao.com / detail.tmall.com 链接'
            )
        raise ItemUrlError(f'链接里没有找到商品 ID：{url_text[:80]}')

    return ParsedItemUrl(
        platform=platform,
        item_id=item_id,
        canonical_url=_canonical_url(platform, item_id),
        raw_url=url_text,
        extra=extra,
    )


def extract_item_id(text: str) -> str:
    """Return the numeric item id from *text* across supported hosts."""
    return parse_item_url(text).item_id


def is_item_url(text: str) -> bool:
    """True when *text* looks like a link from a supported item host."""
    raw = (text or '').strip()
    if not raw:
        return False
    if _BARE_ID_RE.fullmatch(raw):
        return True
    match = re.search(r'https?://\S+', raw)
    url_text = match.group(0) if match else raw
    parsed = urlparse(url_text)
    if not parsed.netloc and _looks_like_path(url_text):
        parsed = urlparse(f'https://{url_text}')
    host = (parsed.netloc or '').split(':', 1)[0].lower()
    return _host_supported(host)
