"""Read-only domestic store operating benchmark (catalog & core math).

Honest capabilities by platform:
- ``taobao`` / ``tmall``: exposes the 78 upstream catalog definitions under
  domain ``竞争洞察`` (61 overview + 17 traffic peer ranking). Upstream automated
  collection either reads own-store overview only or lacks closed-source
  recipes, so peer benchmark values must come from merchant-authorized exports
  or user-provided same-caliber tables.
- ``pdd``: has no ``竞争洞察`` domain (0 catalog items) and never scrapes
  protected or Taobao pages; accepts merchant-provided comparable columns only.
"""

from __future__ import annotations

from functools import lru_cache
import hashlib
import json
import math
import re
from typing import Any

from app.taobao_collect.catalog_registry import (
    catalog_metric,
    catalog_metrics,
)
from app.taobao_collect.ledger_records import (
    MAX_METRIC_ABS,
    fmt_day,
    parse_day,
)

BENCHMARK_PLATFORMS: tuple[str, ...] = ('taobao', 'tmall', 'pdd')
TAOBAO_BENCHMARK_PLATFORMS: tuple[str, ...] = ('taobao', 'tmall')
PCT_FORMULA = '(本店值 - 同行基准值) / |同行基准值| × 100%'

PEER_SOURCE_LABELS: dict[str, str] = {
    'peer_avg': '同行均值',
    'peer_excellent': '同行优秀值',
    'peer_median': '同行中位值',
    'industry_avg': '行业均值',
    'custom_comparable': '自定义同口径基准',
}

PEER_SOURCE_ALIASES: dict[str, str] = {
    'peer_avg': 'peer_avg',
    '同行均值': 'peer_avg',
    '同行平均': 'peer_avg',
    '行业同层均值': 'peer_avg',
    'peer_excellent': 'peer_excellent',
    '同行优秀值': 'peer_excellent',
    '同行优秀': 'peer_excellent',
    '行业优秀': 'peer_excellent',
    'peer_median': 'peer_median',
    '同行中位值': 'peer_median',
    '同行中位数': 'peer_median',
    'industry_avg': 'industry_avg',
    '行业均值': 'industry_avg',
    '行业平均': 'industry_avg',
    'custom_comparable': 'custom_comparable',
    '自定义同口径基准': 'custom_comparable',
    '自定义': 'custom_comparable',
}

OWN_SOURCE_LABELS: dict[str, str] = {
    'merchant_export': '商家提供的表格',
    'merchant_manual': '商家手工录入',
    'sycm_ledger': '生意参谋本店台账',
}

STATUS_LABELS: dict[str, str] = {
    'comparable': '可对标',
    'zero_denominator': '零分母（同行=0）',
    'missing_own': '本店缺值',
    'missing_peer': '同行缺值',
    'missing_both': '双方缺值',
}

_MISSING_TOKENS = frozenset({
    '',
    '-',
    '--',
    '—',
    'na',
    'n/a',
    'null',
    'none',
    '缺',
    '缺值',
    '暂无',
    '未提供',
})

_CTRL_RE = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]')
_SLASH_DAY_RE = re.compile(r'^(\d{4})/(\d{1,2})/(\d{1,2})$')
_DASH_DAY_RE = re.compile(r'^(\d{4})-(\d{1,2})-(\d{1,2})$')


class BenchmarkValidationError(ValueError):
    """Raised on invalid platform, CSV format, mapping, or value errors."""


def clean_text(value: Any, max_len: int = 160) -> str:
    """Strip whitespace and unsafe control characters."""
    text = '' if value is None else str(value).strip()
    return _CTRL_RE.sub('', text)[:max_len]


def normalize_platform(platform: str | None) -> str:
    """Validate and normalize a domestic benchmark platform identifier."""
    plat = str(platform or '').strip().lower()
    if plat not in BENCHMARK_PLATFORMS:
        opts = ' / '.join(BENCHMARK_PLATFORMS)
        raise BenchmarkValidationError(
            f'不支持的国内对标平台 {plat!r}（可选：{opts}）'
        )
    return plat


def _suggest_unit(name: str, measure: str | None) -> str:
    if '(小时)' in name or '时长小时' in name:
        return '小时'
    if '(秒)' in name or '时长秒' in name:
        return '秒'
    if '(天)' in name or '时长天' in name:
        return '天'
    if '评分' in name:
        return '分'
    if measure in ('ratio', 'change_rate'):
        return '%'
    if '人数' in name or '买家数' in name or '访客数' in name or '客户数' in name:
        return '人'
    if '订单数' in name or '子订单数' in name:
        return '单'
    if '件数' in name:
        return '件'
    if '次数' in name:
        return '次'
    if measure == 'amount':
        return '元'
    return ''


def _metric_group(src: str | None) -> str:
    text = str(src or '')
    if 'traffic_peer_ranking' in text:
        return 'traffic'
    if 'shop_overview' in text:
        return 'overview'
    return 'custom'


@lru_cache(maxsize=4)
def catalog_items_for(platform: str) -> tuple[dict[str, Any], ...]:
    """Return the cached 78-item ``竞争洞察`` list for ``taobao``/``tmall``."""
    if platform not in TAOBAO_BENCHMARK_PLATFORMS:
        return ()
    res = catalog_metrics(platform, domain='竞争洞察', limit=200)
    out: list[dict[str, Any]] = []
    for row in res['metrics']:
        name = str(row.get('name') or '')
        out.append({
            'metric_id': str(row['metric_id']),
            'name': name,
            'short_name': name.removesuffix('（本店与同行对标）'),
            'domain': str(row.get('domain') or '竞争洞察'),
            'measure': row.get('measure'),
            'time': row.get('time'),
            'fields': list(row.get('fields') or []),
            'src': row.get('src'),
            'source_name': str(row.get('source_name') or ''),
            'source_status': str(row.get('source_status') or ''),
            'status_label': str(row.get('status_label') or ''),
            'group': _metric_group(row.get('src')),
            'suggested_unit': _suggest_unit(name, row.get('measure')),
        })
    return tuple(out)


def benchmark_catalog(
    platform: str,
    *,
    group: str | None = None,
    q: str | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> dict[str, Any]:
    """Return truthful benchmark catalog capabilities and items for *platform*."""
    plat = normalize_platform(platform)
    if plat == 'pdd':
        return {
            'platform': 'pdd',
            'label': '拼多多',
            'has_catalog': False,
            'custom_columns_only': True,
            'auto_peer_available': False,
            'catalog_count': 0,
            'overview_count': 0,
            'traffic_count': 0,
            'total': 0,
            'returned': 0,
            'offset': 0,
            'limit': limit,
            'items': [],
            'notes': [
                '拼多多（pdd）在参考目录中不含 78 项「竞争洞察」域（0 项），也不得接入淘宝公开页抓取。',
                '请使用商家自己导出的同口径对标数据表（按日期、指标列同时导入本店值与同行基准值），系统不推算或抓取他人私有指标。',
            ],
        }

    all_items = list(catalog_items_for(plat))
    overview_count = sum(1 for it in all_items if it['group'] == 'overview')
    traffic_count = sum(1 for it in all_items if it['group'] == 'traffic')

    want_group = str(group or '').strip().lower()
    needle = str(q or '').strip().lower()
    filtered = [
        it
        for it in all_items
        if (not want_group or want_group == 'all' or it['group'] == want_group)
        and (
            not needle
            or needle in it['metric_id'].lower()
            or needle in it['name'].lower()
            or needle in str(it['src'] or '').lower()
        )
    ]
    start = max(0, int(offset))
    end = start + max(1, int(limit)) if limit is not None else None
    page = filtered[start:end]
    label = '淘宝' if plat == 'taobao' else '天猫'
    return {
        'platform': plat,
        'label': label,
        'has_catalog': True,
        'custom_columns_only': False,
        'auto_peer_available': False,
        'catalog_count': len(all_items),
        'overview_count': overview_count,
        'traffic_count': traffic_count,
        'total': len(filtered),
        'returned': len(page),
        'offset': start,
        'limit': limit,
        'items': page,
        'notes': [
            f'{label}目录包含 {len(all_items)} 项「竞争洞察」（{overview_count} 项店铺概览对标 + {traffic_count} 项流量来源同行环比）。',
            'v0.20.43 后定时采集域统一为五域：17 项流量同行环比在闭源上游缺配方，店铺概览配方仅采集本店趋势，不自动产出同行均值。',
            '请导入商家授权导出/提供的本店值与同行基准值，并明确标注同行来源与单位。',
        ],
    }


def normalize_peer_source(raw: Any, default: str = 'peer_avg') -> str:
    """Normalize a peer benchmark source key or Chinese alias."""
    text = str(raw or '').strip()
    if not text:
        return default if default in PEER_SOURCE_LABELS else 'custom_comparable'
    mapped = PEER_SOURCE_ALIASES.get(text.lower()) or PEER_SOURCE_ALIASES.get(text)
    if mapped:
        return mapped
    raise BenchmarkValidationError(
        f'不支持的同行基准来源 {text!r}（可选：'
        f'{" / ".join(PEER_SOURCE_LABELS.values())}）'
    )


def normalize_own_source(raw: Any) -> str:
    """Normalize own-store metric provenance tag."""
    text = str(raw or 'merchant_export').strip().lower()
    return text if text in OWN_SOURCE_LABELS else 'merchant_export'


def compute_benchmark_metrics(
    own_value: float | None, peer_value: float | None
) -> dict[str, Any]:
    """Compute verifiable difference, percentage gap, zero-denom & missing state."""
    if own_value is None and peer_value is None:
        status = 'missing_both'
        return {
            'abs_diff': None,
            'pct_diff': None,
            'pct_formula': PCT_FORMULA,
            'status': status,
            'status_label': STATUS_LABELS[status],
        }
    if own_value is None:
        status = 'missing_own'
        return {
            'abs_diff': None,
            'pct_diff': None,
            'pct_formula': PCT_FORMULA,
            'status': status,
            'status_label': STATUS_LABELS[status],
        }
    if peer_value is None:
        status = 'missing_peer'
        return {
            'abs_diff': None,
            'pct_diff': None,
            'pct_formula': PCT_FORMULA,
            'status': status,
            'status_label': STATUS_LABELS[status],
        }
    abs_diff = round(own_value - peer_value, 6)
    if peer_value == 0:
        status = 'zero_denominator'
        return {
            'abs_diff': abs_diff,
            'pct_diff': None,
            'pct_formula': PCT_FORMULA,
            'status': status,
            'status_label': STATUS_LABELS[status],
        }
    pct_diff = round(((own_value - peer_value) / abs(peer_value)) * 100.0, 4)
    status = 'comparable'
    return {
        'abs_diff': abs_diff,
        'pct_diff': pct_diff,
        'pct_formula': PCT_FORMULA,
        'status': status,
        'status_label': STATUS_LABELS[status],
    }


def parse_flexible_day(value: Any) -> str:
    """Parse ``YYYY-MM-DD`` or ``YYYY/M/D`` into canonical ``YYYY-MM-DD``."""
    raw = clean_text(value, 32)
    if not raw:
        raise ValueError('日期为空')
    if m := _SLASH_DAY_RE.match(raw):
        raw = f'{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}'
    elif m := _DASH_DAY_RE.match(raw):
        raw = f'{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}'
    return fmt_day(parse_day(raw))


def parse_benchmark_number(value: Any) -> tuple[float | None, bool, str]:
    """Parse numeric string / cell; return ``(value_or_None, has_pct, raw)``."""
    if value is None:
        return None, False, ''
    if isinstance(value, bool):
        raise ValueError('数值不能是布尔值')
    if isinstance(value, int | float):
        num = float(value)
        if not math.isfinite(num) or abs(num) > MAX_METRIC_ABS:
            raise ValueError('数值超出有效范围')
        return num, False, str(value)
    raw = clean_text(value, 64)
    if raw.lower() in _MISSING_TOKENS:
        return None, False, raw
    cleaned = raw.replace(',', '').replace(' ', '')
    has_pct = cleaned.endswith('%')
    if has_pct:
        cleaned = cleaned[:-1]
    if cleaned.startswith(('¥', '￥')):
        cleaned = cleaned[1:]
    try:
        num = float(cleaned)
    except ValueError as exc:
        raise ValueError(f'无法解析数值：{raw!r}') from exc
    if not math.isfinite(num) or abs(num) > MAX_METRIC_ABS:
        raise ValueError(f'数值无效或超出范围：{raw!r}')
    return num, has_pct, raw


def resolve_catalog_link(
    platform: str, metric_id: str, metric_name: str
) -> dict[str, Any]:
    """Resolve optional Taobao/Tmall 78-item catalog link or PDD custom metric."""
    if platform == 'pdd':
        if metric_id and metric_id.lower().startswith(('tb_', 'tm_', 'tmall_')):
            raise ValueError(
                f'拼多多不支持淘宝/天猫目录指标 ID（{metric_id}），请使用自定义同口径列名'
            )
        clean_name = metric_name or metric_id
        return {
            'metric_id': '',
            'metric_key': clean_name,
            'metric_name': clean_name,
            'catalog_matched': False,
            'catalog_src': '',
            'catalog_group': 'custom',
            'suggested_unit': '',
        }

    items = catalog_items_for(platform)
    by_id = {it['metric_id']: it for it in items}
    if metric_id:
        meta = by_id.get(metric_id)
        if meta is None:
            extra = catalog_metric(platform, metric_id)
            if extra is not None and extra.get('domain') != '竞争洞察':
                raise ValueError(
                    f'指标 {metric_id} 属于「{extra.get("domain")}」，不在「竞争洞察」78 项内'
                )
            raise ValueError(
                f'指标 ID {metric_id!r} 不在 {platform} 竞争洞察 78 项目录中'
            )
        if metric_name and metric_name not in (meta['name'], meta['short_name']):
            raise ValueError('指标名称与目录 ID 不一致，请使用目录名称或仅映射 ID 列。')
        return {
            'metric_id': meta['metric_id'],
            'metric_key': meta['metric_id'],
            'metric_name': meta['name'],
            'catalog_matched': True,
            'catalog_src': str(meta.get('src') or ''),
            'catalog_group': meta['group'],
            'suggested_unit': meta['suggested_unit'],
        }

    for it in items:
        if metric_name in (it['name'], it['short_name']):
            return {
                'metric_id': it['metric_id'],
                'metric_key': it['metric_id'],
                'metric_name': metric_name,
                'catalog_matched': True,
                'catalog_src': str(it.get('src') or ''),
                'catalog_group': it['group'],
                'suggested_unit': it['suggested_unit'],
            }
    return {
        'metric_id': '',
        'metric_key': metric_name,
        'metric_name': metric_name,
        'catalog_matched': False,
        'catalog_src': '',
        'catalog_group': 'custom',
        'suggested_unit': '',
    }


def build_observation(
    *,
    platform: str,
    biz_date: str,
    metric_id: str,
    metric_name: str,
    own_raw: Any,
    peer_raw: Any,
    own_source: str,
    peer_source: str,
    unit: str,
    caliber_note: str,
) -> dict[str, Any]:
    """Normalize one comparable benchmark observation and compute diffs."""
    metric_name = clean_text(metric_name, 128)
    metric_id = clean_text(metric_id, 128)
    caliber_note = clean_text(caliber_note, 200)
    if not metric_name and not metric_id:
        raise ValueError('指标名称或指标 ID 不能为空')
    link = resolve_catalog_link(platform, metric_id, metric_name)
    own_val, own_pct, own_raw_text = parse_benchmark_number(own_raw)
    peer_val, peer_pct, peer_raw_text = parse_benchmark_number(peer_raw)
    if own_pct != peer_pct and own_val is not None and peer_val is not None:
        raise ValueError('两侧数值的百分号格式不一致，请统一为带百分号或百分数数值。')
    unit = clean_text(unit, 32).replace('％', '%')
    pct_values = own_pct or peer_pct
    if unit or pct_values:
        if (unit == '%') != pct_values:
            raise ValueError('带百分号的数值须使用 % 单位，其他数值不可标为 %。')
    resolved_unit = unit or ('%' if pct_values else '')
    if any(raw.startswith(('¥', '￥')) for raw in (own_raw_text, peer_raw_text)) and resolved_unit != '元':
        raise ValueError('带人民币符号的数值须使用元。')
    metrics = compute_benchmark_metrics(own_val, peer_val)
    if metrics['pct_diff'] is not None and not math.isfinite(metrics['pct_diff']):
        raise ValueError('百分比差异超出有效范围。')
    key_blob = json.dumps([platform, biz_date, link['metric_key'], peer_source], ensure_ascii=False)
    record_id = 'bm_' + hashlib.sha256(key_blob.encode('utf-8')).hexdigest()[:24]
    content_blob = json.dumps([
        platform, biz_date, link['metric_key'], peer_source,
        own_val, peer_val, own_source, resolved_unit, caliber_note,
    ], ensure_ascii=False)
    content_hash = hashlib.sha256(content_blob.encode('utf-8')).hexdigest()[:24]
    return {
        'record_id': record_id,
        'platform': platform,
        'biz_date': biz_date,
        'metric_key': link['metric_key'],
        'metric_id': link['metric_id'],
        'metric_name': link['metric_name'],
        'catalog_matched': link['catalog_matched'],
        'catalog_src': link['catalog_src'],
        'catalog_group': link['catalog_group'],
        'own_value': own_val,
        'peer_value': peer_val,
        'own_raw': own_raw_text,
        'peer_raw': peer_raw_text,
        'own_source': own_source,
        'own_source_label': OWN_SOURCE_LABELS.get(own_source, own_source),
        'peer_source': peer_source,
        'peer_source_label': PEER_SOURCE_LABELS.get(peer_source, peer_source),
        'unit': resolved_unit,
        'caliber_note': caliber_note,
        **metrics,
        'content_hash': content_hash,
        'warnings': [],
    }


def check_platform_cell(raw_plat: str, target_plat: str) -> None:
    """Reject rows whose explicit platform disagrees with *target_plat*."""
    if not raw_plat:
        return
    aliases = {'淘宝': 'taobao', '天猫': 'tmall', '拼多多': 'pdd'}
    norm = aliases.get(raw_plat.strip(), raw_plat.strip().lower())
    if norm != target_plat:
        raise ValueError(
            f'行内平台「{raw_plat}」与当前店铺选定平台「{target_plat}」不一致'
        )
