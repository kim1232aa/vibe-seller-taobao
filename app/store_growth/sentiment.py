"""Lawful sentiment & public/merchant feedback search and import.

Only ingests merchant-owned exports/records or reads explicitly authorized,
publicly accessible search providers. Platforms gated by login walls,
anti-bot challenges, or restricted licensing (e.g. Xiaohongshu, Weibo,
Tianyancha, Qichacha) are never scraped or bypassed and are always disclosed
clearly in ``restricted_sources``.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
from collections.abc import Awaitable, Callable
import csv
import hashlib
import io
import os
import re
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field

from app.store_growth.errors import StoreGrowthError
from app.store_growth.storage import GrowthStore, now_iso

_NAMESPACE = 'sentiment_items'
_MAX_IMPORT_BYTES = 4 * 1024 * 1024

SourceTier = Literal['merchant_owned', 'public_allowed', 'restricted_unverified']
AllowedImportSource = Literal[
    'qianniu_reviews',
    'ask_everybody',
    'guanghe_comments',
    'wangwang_faq',
    'manual_public_clip',
]
PublicSearchProvider = Callable[[str, str, int], Awaitable[list[dict[str, Any]]]]

SOURCE_CATALOG: tuple[dict[str, Any], ...] = (
    {
        'id': 'qianniu_reviews',
        'label': '千牛商品评价导出（商户自有）',
        'tier': 'merchant_owned',
        'authorized': True,
        'supports_import': True,
        'supports_auto_fetch': False,
        'reason': '商户自有订单/评价导出文本、CSV（UTF-8/GB18030）或 JSON，可直接导入分析。',
    },
    {
        'id': 'ask_everybody',
        'label': '问大家人工摘录（商户自有）',
        'tier': 'merchant_owned',
        'authorized': True,
        'supports_import': True,
        'supports_auto_fetch': False,
        'reason': 'Web 端不可达，支持从千牛客户端人工记录后导入分析并反哺详情页 FAQ。',
    },
    {
        'id': 'guanghe_comments',
        'label': '本店光合/逛逛评论（商户自有）',
        'tier': 'merchant_owned',
        'authorized': True,
        'supports_import': True,
        'supports_auto_fetch': False,
        'reason': '自家店铺逛逛图文评论反馈，支持汇总常见选型疑问。',
    },
    {
        'id': 'wangwang_faq',
        'label': '旺旺售前售后咨询摘要（商户自有）',
        'tier': 'merchant_owned',
        'authorized': True,
        'supports_import': True,
        'supports_auto_fetch': False,
        'reason': '客服高频提问与退换原因，可直接导入提炼卖点与避坑提示。',
    },
    {
        'id': 'manual_public_clip',
        'label': '人工查阅的公开讨论摘录',
        'tier': 'public_allowed',
        'authorized': True,
        'supports_import': True,
        'supports_auto_fetch': False,
        'reason': '人工查阅公开合规页面后摘录导入的反馈文本（不代爬受限站）。',
    },
    {
        'id': 'configured_public_search',
        'label': '已配置公开搜索引擎（Serper / SearXNG）',
        'tier': 'public_allowed',
        'authorized': True,
        'supports_import': False,
        'supports_auto_fetch': True,
        'reason': '仅在显式配置 SERPER_API_KEY 或 VIBE_PUBLIC_SEARCH_URL 时发起只读检索。',
    },
    {
        'id': 'xiaohongshu',
        'label': '小红书',
        'tier': 'restricted_unverified',
        'authorized': False,
        'supports_import': False,
        'supports_auto_fetch': False,
        'reason': '存在登录墙与反爬校验，不自动爬取也不绕过验证；请人工查看后导入合法摘录。',
    },
    {
        'id': 'weibo',
        'label': '微博',
        'tier': 'restricted_unverified',
        'authorized': False,
        'supports_import': False,
        'supports_auto_fetch': False,
        'reason': '存在登录态与风控限制，未授权直接抓取；请人工核查后导入公开摘录。',
    },
    {
        'id': 'tianyancha',
        'label': '天眼查 / 企查查',
        'tier': 'restricted_unverified',
        'authorized': False,
        'supports_import': False,
        'supports_auto_fetch': False,
        'reason': '商业数据受登录/滑块及平台服务条款限制，系统不绕过验证也不自动抓取。',
    },
    {
        'id': 'buyer_account_scrape',
        'label': '买家号批量抓取平台评价',
        'tier': 'restricted_unverified',
        'authorized': False,
        'supports_import': False,
        'supports_auto_fetch': False,
        'reason': '严禁使用买家小号或脚本绕过反爬批量采集平台/同行评论。',
    },
)

_RESTRICTED_IDS = {
    row['id']: row for row in SOURCE_CATALOG if not row['authorized']
}

_DIMENSIONS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ('产品质量', ('质量', '做工', '漏气', '破损', '生锈', '故障', '异响', '精度', '材质', '偏差')),
    ('参数/描述相符', ('不对版', '不通用', '口径', '尺寸', '型号', '参数', '误解', '说明不清', '货不对版')),
    ('物流履约', ('发货慢', '物流', '快递', '碎了', '包装', '丢件', '超期')),
    ('售后维权', ('差评', '退货', '退款', '维权', '投诉', '不理人', '客服', '扯皮', '保修')),
    ('价格/性价比', ('太贵', '涨价', '性价比', '加价', '发票', '运费')),
    ('监管/合规风险', ('罚款', '处罚', '下架', '违规', '假货', '虚假宣传', '抽检')),
    ('用户口碑/选型需求', ('好用', '推荐', '稳定', '适配', '怎么选', '复购', '耐用', '精准')),
)

_NEGATIVE_WORDS = (
    '差评', '投诉', '曝光', '避坑', '踩雷', '漏气', '破损', '坏了', '不能用',
    '退货', '退款', '不通用', '货不对版', '虚假宣传', '罚款', '处罚', '扯皮',
    '发货慢', '态度差', '太贵', '生锈', '偏差', '异响', '失望', '问题',
)
_POSITIVE_WORDS = (
    '好评', '推荐', '稳定', '耐用', '精准', '满意', '不错', '齐全', '及时', '复购', '赞',
)


class StrictModel(BaseModel):
    model_config = ConfigDict(extra='forbid')


class FeedbackRowInput(StrictModel):
    title: str = Field(default='', max_length=200)
    content: str = Field(min_length=1, max_length=3000)
    item_id: str = Field(default='', max_length=60)
    url: str = Field(default='', max_length=500)
    published_at: str = Field(default='', max_length=60)
    author: str = Field(default='', max_length=80)


class FeedbackImportRequest(StrictModel):
    source_type: AllowedImportSource = 'qianniu_reviews'
    items: list[FeedbackRowInput] = Field(default_factory=list, max_length=500)
    raw_text: str = Field(default='', max_length=300_000)
    csv_base64: str = Field(default='', max_length=6_000_000)
    default_item_id: str = Field(default='', max_length=60)


class SentimentSearchRequest(StrictModel):
    keyword: str = Field(min_length=1, max_length=120)
    scope: Literal['domestic', 'overseas', 'global'] = 'domestic'
    requested_sources: list[str] = Field(default_factory=list, max_length=20)
    include_external: bool = True
    max_results: int = Field(default=10, ge=1, le=30)


def _classify_feedback(title: str, content: str) -> dict[str, Any]:
    text = f'{title} {content}'.lower()
    neg_hits = [w for w in _NEGATIVE_WORDS if w in text]
    pos_hits = [w for w in _POSITIVE_WORDS if w in text]

    if len(neg_hits) > len(pos_hits):
        sentiment = 'negative'
        score = -min(1.0, 0.25 * len(neg_hits))
    elif len(pos_hits) > len(neg_hits):
        sentiment = 'positive'
        score = min(1.0, 0.25 * len(pos_hits))
    else:
        sentiment = 'neutral'
        score = 0.0

    category = '其他反馈'
    best_hits = 0
    for dim_name, tokens in _DIMENSIONS:
        count = sum(1 for tok in tokens if tok in text)
        if count > best_hits:
            best_hits = count
            category = dim_name

    return {
        'sentiment': sentiment,
        'sentiment_score': round(score, 2),
        'category': category,
        'matched_signals': neg_hits[:4] if neg_hits else pos_hits[:4],
    }


def _decode_csv_bytes(raw: bytes) -> str:
    if len(raw) > _MAX_IMPORT_BYTES:
        raise StoreGrowthError('file_too_large', '导入文件超过 4 MiB 上限', status_code=400)
    for enc in ('utf-8-sig', 'gb18030'):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    raise StoreGrowthError('invalid_encoding', 'CSV 仅支持 UTF-8 或 GB18030 编码', status_code=400)


def _parse_csv_rows(text: str, default_item_id: str) -> list[FeedbackRowInput]:
    reader = csv.DictReader(io.StringIO(text))
    rows: list[FeedbackRowInput] = []
    for raw in reader:
        norm = {str(k or '').strip().lower(): str(v or '').strip() for k, v in raw.items()}
        content = (
            norm.get('content')
            or norm.get('评价内容')
            or norm.get('内容')
            or norm.get('问题')
            or norm.get('反馈')
            or ''
        )
        if not content:
            continue
        rows.append(
            FeedbackRowInput(
                title=norm.get('title') or norm.get('标题') or '',
                content=content[:3000],
                item_id=(
                    norm.get('item_id')
                    or norm.get('商品id')
                    or norm.get('宝贝id')
                    or default_item_id
                ),
                url=norm.get('url') or norm.get('链接') or '',
                published_at=norm.get('published_at') or norm.get('时间') or norm.get('日期') or '',
                author=norm.get('author') or norm.get('买家') or '',
            )
        )
    return rows[:500]


def _parse_raw_text_rows(text: str, default_item_id: str) -> list[FeedbackRowInput]:
    rows: list[FeedbackRowInput] = []
    for line in text.splitlines():
        cleaned = line.strip()
        if not cleaned:
            continue
        rows.append(
            FeedbackRowInput(
                content=cleaned[:3000],
                item_id=default_item_id,
            )
        )
        if len(rows) >= 500:
            break
    return rows


def _source_label(source_id: str) -> str:
    for item in SOURCE_CATALOG:
        if item['id'] == source_id:
            return str(item['label'])
    return source_id


def _fingerprint(store_id: str, source_type: str, content: str) -> str:
    norm = re.sub(r'\s+', ' ', content.strip().lower())
    raw = f'{store_id}:{source_type}:{norm}'
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()[:24]


def _import_sync(
    store_id: str,
    owner_id: str,
    req: FeedbackImportRequest,
    growth_store: GrowthStore,
) -> dict[str, Any]:
    candidates: list[FeedbackRowInput] = list(req.items)
    if req.csv_base64.strip():
        try:
            raw_bytes = base64.b64decode(req.csv_base64, validate=True)
        except (ValueError, binascii.Error) as exc:
            raise StoreGrowthError(
                'invalid_csv', 'CSV Base64 编码无效', status_code=400
            ) from exc
        candidates.extend(_parse_csv_rows(_decode_csv_bytes(raw_bytes), req.default_item_id))
    if req.raw_text.strip():
        candidates.extend(_parse_raw_text_rows(req.raw_text, req.default_item_id))

    if not candidates:
        raise StoreGrowthError(
            'empty_import', '请提供至少一条反馈内容、CSV 或粘贴文本', status_code=400
        )

    source_meta = next(
        (s for s in SOURCE_CATALOG if s['id'] == req.source_type), None
    )
    imported: list[dict[str, Any]] = []
    skipped_duplicates = 0

    for entry in candidates:
        fid = _fingerprint(store_id, req.source_type, entry.content)
        existing = growth_store.get(_NAMESPACE, store_id, fid, owner_id=owner_id)
        if existing is not None:
            skipped_duplicates += 1
            continue
        cls = _classify_feedback(entry.title, entry.content)
        rec = {
            'id': fid,
            'store_id': store_id,
            'owner_id': owner_id,
            'source_type': req.source_type,
            'source_label': _source_label(req.source_type),
            'access_tier': source_meta['tier'] if source_meta else 'merchant_owned',
            'title': entry.title.strip(),
            'content': entry.content.strip(),
            'item_id': entry.item_id.strip(),
            'url': entry.url.strip(),
            'published_at': entry.published_at.strip(),
            'author': entry.author.strip(),
            'state': 'imported',
            'created_at': now_iso(),
            'updated_at': now_iso(),
            **cls,
        }
        growth_store.save(_NAMESPACE, rec, owner_id=owner_id)
        imported.append(public_feedback_item(rec))

    return {
        'imported_count': len(imported),
        'duplicate_count': skipped_duplicates,
        'items': imported,
    }


def public_feedback_item(row: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in row.items() if k != 'owner_id'}


def summarize_feedback(items: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute sentiment stats, source/dimension breakdowns & growth suggestions."""
    total = len(items)
    negative = sum(1 for r in items if r.get('sentiment') == 'negative')
    positive = sum(1 for r in items if r.get('sentiment') == 'positive')
    neutral = total - negative - positive

    source_stats: dict[str, int] = {}
    category_stats: dict[str, dict[str, int]] = {}
    for row in items:
        src = str(row.get('source_label') or row.get('source_type') or '其他')
        source_stats[src] = source_stats.get(src, 0) + 1
        cat = str(row.get('category') or '其他反馈')
        bucket = category_stats.setdefault(
            cat, {'total': 0, 'negative': 0, 'positive': 0, 'neutral': 0}
        )
        bucket['total'] += 1
        sent = str(row.get('sentiment') or 'neutral')
        bucket[sent] = bucket.get(sent, 0) + 1

    if total == 0:
        risk_level = 'unknown'
    elif negative / total > 0.5:
        risk_level = 'high'
    elif negative / total > 0.25:
        risk_level = 'medium'
    else:
        risk_level = 'low'

    neg_sorted = sorted(
        (r for r in items if r.get('sentiment') == 'negative'),
        key=lambda r: float(r.get('sentiment_score') or 0.0),
    )
    key_findings = [
        {
            'title': r.get('title') or r.get('content', '')[:48],
            'source': r.get('source_label') or r.get('source_type'),
            'category': r.get('category'),
            'severity': abs(float(r.get('sentiment_score') or 0.0)),
        }
        for r in neg_sorted[:5]
    ]

    suggestions: list[str] = []
    if category_stats.get('参数/描述相符', {}).get('total', 0) > 0:
        suggestions.append(
            '检测到多条参数/口径/通用性疑虑，建议补充详情页 FAQ 与 60 字节标题型号规格词。'
        )
    if category_stats.get('产品质量', {}).get('negative', 0) > 0:
        suggestions.append(
            '检测到产品质量类负面反馈，建议核实材质标注真实性并发布「避坑/实拍」纯知识逛逛内容。'
        )
    if category_stats.get('售后维权', {}).get('negative', 0) > 0:
        suggestions.append(
            '存在售后/差评信号，须在 48 小时内由人工通过旺旺/电话闭环处理，切勿自动回复。'
        )

    return {
        'stats': {
            'total': total,
            'negative': negative,
            'positive': positive,
            'neutral': neutral,
            'negative_ratio': round(negative / max(total, 1) * 100, 1),
            'risk_level': risk_level,
        },
        'source_stats': source_stats,
        'category_stats': category_stats,
        'key_findings': key_findings,
        'growth_suggestions': suggestions,
    }


def configured_search_provider_name() -> str:
    if os.environ.get('VIBE_PUBLIC_SEARCH_URL', '').strip():
        return 'searxng'
    if os.environ.get('SERPER_API_KEY', '').strip():
        return 'serper'
    return ''


async def _default_public_search(
    keyword: str, scope: str, max_results: int
) -> list[dict[str, Any]]:
    """Query explicitly configured public search endpoint; never bypass walls."""
    searx_url = os.environ.get('VIBE_PUBLIC_SEARCH_URL', '').strip()
    if searx_url:
        parts = urlsplit(searx_url)
        if parts.scheme not in ('http', 'https') or not parts.netloc:
            raise StoreGrowthError(
                'invalid_search_url', 'VIBE_PUBLIC_SEARCH_URL 必须为有效的 HTTP(S) URL', status_code=400
            )
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(
                searx_url,
                params={'q': keyword, 'format': 'json', 'language': 'zh-CN' if scope != 'overseas' else 'en'},
            )
        if resp.status_code != 200:
            raise StoreGrowthError(
                'search_failed', f'公开搜索接口返回 HTTP {resp.status_code}', status_code=502
            )
        data = resp.json()
        out: list[dict[str, Any]] = []
        for item in (data.get('results') or [])[:max_results]:
            url = str(item.get('url') or '').strip()
            host = (urlsplit(url).hostname or '').lower()
            if any(bad in host for bad in ('xiaohongshu.com', 'weibo.com', 'tianyancha.com', 'qcc.com')):
                continue
            out.append({
                'title': str(item.get('title') or ''),
                'content': str(item.get('content') or item.get('snippet') or ''),
                'url': url,
                'source_type': 'configured_public_search',
                'source_label': f'公开检索 ({host or "web"})',
            })
        return out

    serper_key = os.environ.get('SERPER_API_KEY', '').strip()
    if serper_key:
        gl = 'cn' if scope != 'overseas' else 'us'
        hl = 'zh-cn' if gl == 'cn' else 'en'
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(
                'https://google.serper.dev/search',
                headers={'X-API-KEY': serper_key, 'Content-Type': 'application/json'},
                json={'q': keyword, 'gl': gl, 'hl': hl, 'num': max_results},
            )
        if resp.status_code != 200:
            raise StoreGrowthError(
                'search_failed', f'公开搜索接口返回 HTTP {resp.status_code}', status_code=502
            )
        data = resp.json()
        out = []
        for item in (data.get('organic') or [])[:max_results]:
            url = str(item.get('link') or '').strip()
            host = (urlsplit(url).hostname or '').lower()
            if any(bad in host for bad in ('xiaohongshu.com', 'weibo.com', 'tianyancha.com', 'qcc.com')):
                continue
            out.append({
                'title': str(item.get('title') or ''),
                'content': str(item.get('snippet') or ''),
                'url': url,
                'source_type': 'configured_public_search',
                'source_label': f'公开检索 ({host or "web"})',
            })
        return out

    return []


async def import_feedback(
    store_id: str,
    owner_id: str,
    req: FeedbackImportRequest,
    growth_store: GrowthStore,
) -> dict[str, Any]:
    return await asyncio.to_thread(_import_sync, store_id, owner_id, req, growth_store)


async def list_feedback(
    store_id: str, owner_id: str, growth_store: GrowthStore
) -> dict[str, Any]:
    rows = await asyncio.to_thread(
        growth_store.list_records, _NAMESPACE, store_id, owner_id=owner_id
    )
    items = [public_feedback_item(r) for r in rows]
    return {
        'items': items,
        **summarize_feedback(items),
        'sources': list(SOURCE_CATALOG),
        'search_provider_configured': bool(configured_search_provider_name()),
    }


async def search_feedback(
    store_id: str,
    owner_id: str,
    req: SentimentSearchRequest,
    growth_store: GrowthStore,
    *,
    search_fn: PublicSearchProvider | None = None,
) -> dict[str, Any]:
    """Search merchant-imported feedback + configured lawful public search."""
    kw = req.keyword.strip().lower()
    rows = await asyncio.to_thread(
        growth_store.list_records, _NAMESPACE, store_id, owner_id=owner_id
    )
    local_matches: list[dict[str, Any]] = []
    for raw in rows:
        item = public_feedback_item(raw)
        hay = ' '.join([
            str(item.get('title') or ''),
            str(item.get('content') or ''),
            str(item.get('item_id') or ''),
        ]).lower()
        if kw in hay:
            local_matches.append(item)

    restricted_disclosures: list[dict[str, str]] = []
    for src_id in req.requested_sources:
        if src_id in _RESTRICTED_IDS:
            meta = _RESTRICTED_IDS[src_id]
            restricted_disclosures.append({
                'id': src_id,
                'label': str(meta['label']),
                'reason': str(meta['reason']),
            })
    if not restricted_disclosures:
        restricted_disclosures = [
            {'id': m['id'], 'label': str(m['label']), 'reason': str(m['reason'])}
            for m in _RESTRICTED_IDS.values()
        ]

    provider_name = 'injected' if search_fn is not None else configured_search_provider_name()
    external_matches: list[dict[str, Any]] = []
    notices: list[str] = []

    if req.include_external:
        if search_fn is not None:
            raw_ext = await search_fn(req.keyword.strip(), req.scope, req.max_results)
        elif provider_name:
            raw_ext = await _default_public_search(
                req.keyword.strip(), req.scope, req.max_results
            )
        else:
            raw_ext = []
            notices.append(
                '未配置外部公开检索源（SERPER_API_KEY 或 VIBE_PUBLIC_SEARCH_URL）；'
                '当前仅检索已导入的商户自有/合规反馈数据。'
            )

        for ext in raw_ext:
            title = str(ext.get('title') or '')
            content = str(ext.get('content') or '')
            cls = _classify_feedback(title, content)
            external_matches.append({
                'id': _fingerprint(store_id, 'public_search', f'{ext.get("url", "")}:{title}:{content}'),
                'store_id': store_id,
                'source_type': str(ext.get('source_type') or 'configured_public_search'),
                'source_label': str(ext.get('source_label') or '公开允许检索'),
                'access_tier': 'public_allowed',
                'title': title,
                'content': content,
                'url': str(ext.get('url') or ''),
                'item_id': '',
                'published_at': str(ext.get('published_at') or ''),
                **cls,
            })

    combined = external_matches + local_matches
    combined.sort(key=lambda r: float(r.get('sentiment_score') or 0.0))
    return {
        'keyword': req.keyword.strip(),
        'scope': req.scope,
        'results': combined,
        'local_count': len(local_matches),
        'external_count': len(external_matches),
        'search_provider_configured': bool(provider_name),
        'search_provider': provider_name or None,
        'notices': notices,
        'restricted_sources': restricted_disclosures,
        **summarize_feedback(combined),
    }
