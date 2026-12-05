"""Taobao, Tmall, and Pinduoduo report/metric catalog registry & validation.

Ports the Taobao/Tmall/Pinduoduo subsets of
``refs/dsh-plugin-shop-accounts/lib/catalog/catalog.json`` and
``lib/catalog.mjs`` / ``lib/domains.mjs`` into Python, enriched with truthful
local recipe availability and calibration status (``verified`` vs
``unverified`` vs ``missing_upstream_recipe`` vs ``manual_only``).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from functools import lru_cache
import json
import math
from typing import Any

from app.taobao_collect import (
    catalog_data_pdd as _pdd,
    catalog_data_taobao_1 as _tb_1,
    catalog_data_taobao_2 as _tb_2,
    catalog_data_tmall_1 as _tm_1,
    catalog_data_tmall_2 as _tm_2,
    selection,
)
from app.taobao_collect.models import RPA_CODES, RpaError
from app.taobao_collect.protected_text import contains_protected_text

CATALOG_PLATFORMS: tuple[str, ...] = ('taobao', 'tmall', 'pdd')
COLLECTION_DOMAINS: tuple[str, ...] = selection.COLLECTION_DOMAINS
CSV_ENCODINGS: tuple[str, ...] = ('utf-8-sig', 'gb18030')

STATUS_LABELS: dict[str, str] = {
    'verified': '已校准可用',
    'unverified': '未校准（可试跑）',
    'missing_upstream_recipe': '上游缺配方（闭源）',
    'manual_only': '仅人工导入',
    'unassigned_metadata': '未分域/无来源元数据',
}

_SOURCE_PREFIX_BY_PLATFORM: dict[str, tuple[str, str]] = {
    'taobao': ('rpa_tb_', 'tb_'),
    'tmall': ('rpa_tm_', 'tmall_'),
    'pdd': ('rpa_pdd_', 'pdd_'),
}


@lru_cache(maxsize=1)
def _raw_catalog() -> dict[str, Any]:
    platforms: dict[str, Any] = {}
    version = 1
    note = ''
    for plat, mod1, mod2 in (
        ('taobao', _tb_1, _tb_2),
        ('tmall', _tm_1, _tm_2),
        ('pdd', _pdd, None),
    ):
        meta = json.loads(mod1.PLATFORM_META_JSON)
        version = int(meta.get('version') or version)
        if not note and meta.get('note'):
            note = str(meta['note'])
        metrics: dict[str, dict[str, Any]] = {}
        blob = (
            f'{mod1.METRICS_JSONL_PART1}\n{mod2.METRICS_JSONL_PART2}'
            if mod2 is not None
            else mod1.METRICS_JSONL
        )
        for line in blob.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            mid, payload = json.loads(stripped)
            metrics[str(mid)] = dict(payload)
        platforms[plat] = {
            'label': str(meta.get('label') or plat),
            'catalogPlatform': str(meta.get('catalogPlatform') or plat),
            'domains': list(meta.get('domains') or []),
            'sources': dict(meta.get('sources') or {}),
            'metrics': metrics,
        }
    return {'version': version, 'note': note, 'platforms': platforms}


def _norm_platform(platform: str | None) -> str:
    return str(platform or '').strip().lower()


def _source_to_recipe_id(platform: str, src_id: str, src_type: str) -> str:
    if src_type != 'rpa':
        return ''
    pair = _SOURCE_PREFIX_BY_PLATFORM.get(platform)
    if pair is None:
        return ''
    src_prefix, recipe_prefix = pair
    if src_id.startswith(src_prefix):
        return recipe_prefix + src_id[len(src_prefix) :]
    return ''


def _recipe_to_source_id(platform: str, recipe_id: str) -> str:
    pair = _SOURCE_PREFIX_BY_PLATFORM.get(platform)
    if pair is None:
        return ''
    src_prefix, recipe_prefix = pair
    if recipe_id.startswith(recipe_prefix):
        return src_prefix + recipe_id[len(recipe_prefix) :]
    return ''


def _recipe_index(
    recipes: Sequence[Mapping[str, Any]] | None = None,
) -> dict[tuple[str, str], dict[str, Any]]:
    items = selection.list_recipes() if recipes is None else list(recipes)
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for meta in items:
        plat = _norm_platform(meta.get('platform'))
        rid = str(meta.get('id') or '').strip()
        if plat and rid and not meta.get('error'):
            out[(plat, rid)] = dict(meta)
    return out


def _source_status_entry(
    platform: str,
    src_id: str,
    src_meta: Mapping[str, Any],
    recipe_map: Mapping[tuple[str, str], Mapping[str, Any]],
    metric_counts: Mapping[str, int],
    domains_by_src: Mapping[str, list[str]],
) -> dict[str, Any]:
    src_type = str(src_meta.get('type') or 'rpa').strip()
    recipe_id = _source_to_recipe_id(platform, src_id, src_type)
    recipe_meta = recipe_map.get((platform, recipe_id)) if recipe_id else None
    recipe_exists = recipe_meta is not None
    verified = bool(recipe_meta and recipe_meta.get('verified') is True)
    if src_type == 'manual':
        status = 'manual_only'
    elif not recipe_exists:
        status = 'missing_upstream_recipe'
    elif verified:
        status = 'verified'
    else:
        status = 'unverified'
    recipe_domains = (
        list(recipe_meta.get('domains') or []) if recipe_meta else []
    )
    metric_domains = list(domains_by_src.get(src_id, []))
    merged_domains = list(dict.fromkeys([*recipe_domains, *metric_domains]))
    return {
        'src_id': src_id,
        'platform': platform,
        'name': str(src_meta.get('name') or src_id),
        'type': src_type,
        'origin': 'upstream_catalog',
        'recipe_id': recipe_id or None,
        'recipe_exists': recipe_exists,
        'verified': verified,
        'needs_params': bool(recipe_meta and recipe_meta.get('needsParams')),
        'has_download': bool(recipe_meta and recipe_meta.get('hasDownload')),
        'status': status,
        'status_label': STATUS_LABELS[status],
        'metric_count': int(metric_counts.get(src_id, 0)),
        'domains': merged_domains,
    }


def catalog_sources(
    platform: str,
    *,
    domain: str | None = None,
    include_local_only: bool = True,
    recipes: Sequence[Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Return upstream catalog sources and optional local-only recipes."""
    plat = _norm_platform(platform)
    pdata = _raw_catalog()['platforms'].get(plat)
    if pdata is None:
        return []
    recipe_map = _recipe_index(recipes)
    metric_counts: dict[str, int] = {}
    domains_by_src: dict[str, list[str]] = {}
    for m in pdata['metrics'].values():
        src_id = m.get('src')
        if not src_id:
            continue
        metric_counts[src_id] = metric_counts.get(src_id, 0) + 1
        dom = m.get('domain')
        if dom:
            bucket = domains_by_src.setdefault(src_id, [])
            if dom not in bucket:
                bucket.append(dom)

    rows: list[dict[str, Any]] = []
    seen_recipe_ids: set[str] = set()
    for src_id, src_meta in sorted(pdata['sources'].items()):
        row = _source_status_entry(
            plat, src_id, src_meta, recipe_map, metric_counts, domains_by_src
        )
        if row['recipe_id']:
            seen_recipe_ids.add(str(row['recipe_id']))
        rows.append(row)

    if include_local_only:
        for (r_plat, rid), meta in sorted(recipe_map.items()):
            if r_plat != plat or rid in seen_recipe_ids:
                continue
            verified = meta.get('verified') is True
            status = 'verified' if verified else 'unverified'
            rows.append({
                'src_id': rid,
                'platform': plat,
                'name': str(meta.get('description') or rid),
                'type': 'rpa',
                'origin': 'local_only',
                'recipe_id': rid,
                'recipe_exists': True,
                'verified': verified,
                'needs_params': meta.get('needsParams') is True,
                'has_download': meta.get('hasDownload') is True,
                'status': status,
                'status_label': STATUS_LABELS[status],
                'metric_count': 0,
                'domains': list(meta.get('domains') or []),
            })

    if domain:
        want = domain.strip()
        rows = [r for r in rows if want in (r.get('domains') or ())]
    return rows


def catalog_domain_ids(platform: str | None = None) -> tuple[str, ...]:
    """Return allowed collection domains (five unified core domains)."""
    _ = platform
    return COLLECTION_DOMAINS


def validate_collection_domain(
    platform: str | None, domain: str | None
) -> str | None:
    """Validate *domain* against the five allowed collection domains."""
    clean = str(domain or '').strip()
    if not clean:
        return None
    allowed = catalog_domain_ids(platform)
    if clean in allowed:
        return clean
    opts = ' / '.join(allowed)
    raise RpaError(
        f'「{clean}」不是可用的采集域（可选：{opts}）',
        code=RPA_CODES['INVALID_DOMAIN'],
    )


def catalog_domains(
    platform: str,
    *,
    include_extra: bool = False,
    recipes: Sequence[Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Return domain summaries with metric counts and truthful recipe counts."""
    plat = _norm_platform(platform)
    pdata = _raw_catalog()['platforms'].get(plat)
    recipe_map = _recipe_index(recipes)
    plat_recipes = [m for (p, _), m in recipe_map.items() if p == plat]

    if pdata is None:
        return [
            {
                'id': dom,
                'label': dom,
                'allowed_for_collection': True,
                'metric_count': 0,
                'verified_metric_count': 0,
                'unverified_metric_count': 0,
                'missing_recipe_metric_count': 0,
                'recipe_count': 0,
                'verified_recipe_count': 0,
                'unverified_recipe_count': 0,
            }
            for dom in COLLECTION_DOMAINS
        ]

    src_lookup = {
        s['src_id']: s
        for s in catalog_sources(
            plat, include_local_only=False, recipes=recipes
        )
    }
    by_dom_metrics: dict[str, dict[str, int]] = {}
    for m in pdata['metrics'].values():
        dom = m.get('domain')
        if not dom:
            continue
        bucket = by_dom_metrics.setdefault(
            dom,
            {'total': 0, 'verified': 0, 'unverified': 0, 'missing': 0},
        )
        bucket['total'] += 1
        src_row = src_lookup.get(str(m.get('src') or ''))
        st = src_row['status'] if src_row else 'missing_upstream_recipe'
        if st == 'verified':
            bucket['verified'] += 1
        elif st == 'unverified':
            bucket['unverified'] += 1
        else:
            bucket['missing'] += 1

    order: list[str] = list(COLLECTION_DOMAINS)
    if include_extra:
        for entry in pdata['domains']:
            did = str(entry.get('id') or '').strip()
            if did and did not in order:
                order.append(did)

    raw_dom_map = {str(d.get('id')): d for d in pdata['domains'] if d.get('id')}
    out: list[dict[str, Any]] = []
    for dom in order:
        raw_entry = raw_dom_map.get(dom, {})
        m_stats = by_dom_metrics.get(
            dom, {'total': 0, 'verified': 0, 'unverified': 0, 'missing': 0}
        )
        dom_recipes = [
            r for r in plat_recipes if dom in (r.get('domains') or ())
        ]
        ver_cnt = sum(1 for r in dom_recipes if r.get('verified') is True)
        out.append({
            'id': dom,
            'label': str(raw_entry.get('label') or dom),
            'allowed_for_collection': dom in COLLECTION_DOMAINS,
            'metric_count': int(raw_entry.get('count') or m_stats['total']),
            'verified_metric_count': m_stats['verified'],
            'unverified_metric_count': m_stats['unverified'],
            'missing_recipe_metric_count': m_stats['missing'],
            'recipe_count': len(dom_recipes),
            'verified_recipe_count': ver_cnt,
            'unverified_recipe_count': len(dom_recipes) - ver_cnt,
        })
    return out


def _enrich_metric(
    platform: str,
    metric_id: str,
    raw: Mapping[str, Any],
    src_lookup: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    dom = raw.get('domain')
    src_id = raw.get('src')
    src_row = src_lookup.get(str(src_id or '')) if src_id else None
    if dom is None and src_row is None:
        source_status = 'unassigned_metadata'
    elif src_row is not None:
        source_status = str(src_row['status'])
    else:
        source_status = 'missing_upstream_recipe'
    return {
        'metric_id': metric_id,
        'platform': platform,
        'name': str(raw.get('name') or ''),
        'domain': dom,
        'measure': raw.get('measure'),
        'time': raw.get('time'),
        'fields': list(raw.get('fields') or []),
        'src': src_id,
        'scope': raw.get('scope'),
        'source_name': str(src_row['name']) if src_row else '',
        'recipe_id': src_row['recipe_id'] if src_row else None,
        'recipe_exists': bool(src_row and src_row['recipe_exists']),
        'verified': bool(src_row and src_row['verified']),
        'source_status': source_status,
        'status_label': STATUS_LABELS[source_status],
        'has_metadata': bool(raw.get('name')) and dom is not None,
    }


def catalog_metric(
    platform: str,
    metric_id: str,
    *,
    recipes: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Lookup one metric by id on *platform*; returns ``None`` if absent."""
    plat = _norm_platform(platform)
    pdata = _raw_catalog()['platforms'].get(plat)
    if pdata is None:
        return None
    mid = str(metric_id or '').strip()
    if not mid:
        return None
    raw = pdata['metrics'].get(mid)
    if raw is None:
        return None
    src_lookup = {
        s['src_id']: s
        for s in catalog_sources(
            plat, include_local_only=False, recipes=recipes
        )
    }
    return _enrich_metric(plat, mid, raw, src_lookup)


def catalog_metrics(
    platform: str,
    *,
    domain: str | None = None,
    src: str | None = None,
    status: str | None = None,
    q: str | None = None,
    include_unassigned: bool = False,
    limit: int | None = None,
    offset: int = 0,
    recipes: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Filter and paginate metrics for *platform* with truthful source status."""
    plat = _norm_platform(platform)
    pdata = _raw_catalog()['platforms'].get(plat)
    if pdata is None:
        return {
            'platform': plat,
            'total': 0,
            'returned': 0,
            'offset': max(0, offset),
            'limit': limit,
            'truncated': False,
            'metrics': [],
        }
    src_lookup = {
        s['src_id']: s
        for s in catalog_sources(
            plat, include_local_only=False, recipes=recipes
        )
    }
    want_dom = str(domain or '').strip()
    want_src = str(src or '').strip()
    want_status = str(status or '').strip()
    needle = str(q or '').strip().lower()
    show_unassigned = bool(include_unassigned) or (
        want_status == 'unassigned_metadata'
    )

    matched: list[dict[str, Any]] = []
    for mid, raw in pdata['metrics'].items():
        dom = raw.get('domain')
        if dom is None and not show_unassigned:
            continue
        if want_dom and dom != want_dom:
            continue
        if want_src and raw.get('src') != want_src:
            continue
        item = _enrich_metric(plat, mid, raw, src_lookup)
        if want_status and item['source_status'] != want_status:
            continue
        if needle:
            hay = ' '.join([
                item['metric_id'],
                item['name'],
                str(item['src'] or ''),
                str(item['recipe_id'] or ''),
            ]).lower()
            if needle not in hay:
                continue
        matched.append(item)

    start = max(0, int(offset))
    end = start + max(1, int(limit)) if limit is not None else None
    rows = matched[start:end]
    return {
        'platform': plat,
        'total': len(matched),
        'returned': len(rows),
        'offset': start,
        'limit': limit,
        'truncated': (start + len(rows)) < len(matched),
        'metrics': rows,
    }


def unknown_metric_ids(platform: str | None, ids: Iterable[str]) -> list[str]:
    """Return unknown ``metric_id`` values on *platform* (empty if uncataloged)."""
    plat = _norm_platform(platform)
    pdata = _raw_catalog()['platforms'].get(plat)
    if pdata is None:
        return []
    metrics = pdata['metrics']
    bad: list[str] = []
    for raw_id in ids:
        key = str(raw_id or '').strip()
        if key and key not in metrics and key not in bad:
            bad.append(key)
    return bad


def _is_finite_number(value: Any) -> bool:
    if isinstance(value, int):
        return not isinstance(value, bool)
    return isinstance(value, float) and math.isfinite(value)


def validate_metric_record(
    platform: str,
    domain: str,
    record: Mapping[str, Any],
    *,
    strict_fields: bool = False,
    recipes: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Validate one record's domain, metricId, and required catalog fields."""
    plat = _norm_platform(platform)
    dom = validate_collection_domain(plat, domain) or ''
    if not isinstance(record, Mapping):
        return {
            'ok': False,
            'errors': ['record must be an object'],
            'warnings': [],
        }
    errors: list[str] = []
    warnings: list[str] = []
    if contains_protected_text(record):
        errors.append('记录含受保护字符或未还原字形，请改用官方报表中的数值')
    value = record.get('value')
    if value is not None and not _is_finite_number(value):
        errors.append('value 必须是有限数值')
    values = record.get('values')
    if values is not None:
        if not isinstance(values, Mapping) or not values:
            errors.append('values 必须是非空对象')
        elif not all(_is_finite_number(v) for v in values.values()):
            errors.append('values 中的指标值必须是有限数值')
    mid = str(record.get('metricId') or '').strip()
    meta = (
        catalog_metric(plat, mid, recipes=recipes)
        if mid and plat in CATALOG_PLATFORMS
        else None
    )
    if mid and plat in CATALOG_PLATFORMS and meta is None:
        errors.append(f'未知指标 ID（平台 {plat}）：{mid}')
    elif meta is not None:
        m_dom = meta.get('domain')
        if m_dom is not None and m_dom != dom:
            errors.append(
                f'指标 {mid} 属于采集域「{m_dom}」，与请求域「{dom}」不一致'
            )
        elif m_dom is None:
            warnings.append(f'指标 {mid} 在上游目录未分域（domain=null）')
        req_fields = list(meta.get('fields') or [])
        if (
            'product_id' in req_fields
            and not str(record.get('productId') or '').strip()
        ):
            msg = f'指标 {mid} 契约要求字段 productId'
            if strict_fields:
                errors.append(msg)
            else:
                warnings.append(msg)
        if meta.get('source_status') == 'missing_upstream_recipe':
            warnings.append(
                f'指标 {mid} 来源 {meta.get("src")} 在上游缺配方（闭源），'
                '仅人工/外部导入校验通过'
            )
    return {
        'ok': not errors,
        'metric_id': mid or None,
        'catalog_meta': meta,
        'errors': errors,
        'warnings': warnings,
    }


def validate_metric_records(
    platform: str,
    domain: str,
    items: Sequence[Mapping[str, Any]],
    *,
    strict_fields: bool = False,
    recipes: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Validate a batch of records against the catalog contract."""
    plat = _norm_platform(platform)
    dom = validate_collection_domain(plat, domain) or ''
    unknown: list[str] = []
    domain_mismatches: list[dict[str, Any]] = []
    missing_fields: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    valid_count = 0

    for idx, item in enumerate(items):
        res = validate_metric_record(
            plat,
            dom,
            item,
            strict_fields=strict_fields,
            recipes=recipes,
        )
        if res['ok']:
            valid_count += 1
        else:
            errors.append({'index': idx, 'reasons': res['errors']})
            mid = res.get('metric_id')
            if mid and any('未知指标 ID' in e for e in res['errors']):
                if mid not in unknown:
                    unknown.append(mid)
            if mid and any('采集域' in e for e in res['errors']):
                domain_mismatches.append({
                    'index': idx,
                    'metric_id': mid,
                    'errors': res['errors'],
                })
        for w in res['warnings']:
            warnings.append({'index': idx, 'message': w})
            if 'productId' in w:
                missing_fields.append({
                    'index': idx,
                    'metric_id': res.get('metric_id'),
                    'field': 'productId',
                })

    return {
        'ok': not errors,
        'platform': plat,
        'domain': dom,
        'total': len(items),
        'valid_count': valid_count,
        'invalid_count': len(errors),
        'unknown_metric_ids': unknown,
        'domain_mismatches': domain_mismatches,
        'missing_required_fields': missing_fields,
        'errors': errors,
        'warnings': warnings,
    }


def catalog_info(
    *, recipes: Sequence[Mapping[str, Any]] | None = None
) -> dict[str, Any]:
    """Return high-level catalog summary for all bundled platforms."""
    raw = _raw_catalog()
    recipe_map = _recipe_index(recipes)
    platforms_out: dict[str, Any] = {}
    total_metrics = 0

    for plat, pdata in raw['platforms'].items():
        metrics = pdata['metrics']
        total_metrics += len(metrics)
        sources = catalog_sources(
            plat, include_local_only=True, recipes=recipes
        )
        upstream_sources = [
            s for s in sources if s['origin'] == 'upstream_catalog'
        ]
        plat_recipes = [m for (p, _), m in recipe_map.items() if p == plat]
        assigned = sum(1 for m in metrics.values() if m.get('domain'))
        unassigned = len(metrics) - assigned
        comp_count = sum(
            1 for m in metrics.values() if m.get('domain') == '竞争洞察'
        )
        platforms_out[plat] = {
            'label': pdata['label'],
            'metric_count': len(metrics),
            'assigned_metric_count': assigned,
            'unassigned_metric_count': unassigned,
            'excluded_extra_domain_metrics': {'竞争洞察': comp_count},
            'source_count': len(upstream_sources),
            'recipe_count': len(plat_recipes),
            'verified_recipe_count': sum(
                1 for r in plat_recipes if r.get('verified') is True
            ),
            'unverified_recipe_count': sum(
                1 for r in plat_recipes if r.get('verified') is not True
            ),
            'source_status_counts': {
                st: sum(1 for s in upstream_sources if s['status'] == st)
                for st in (
                    'verified',
                    'unverified',
                    'missing_upstream_recipe',
                    'manual_only',
                )
            },
            'domains': catalog_domains(
                plat, include_extra=False, recipes=recipes
            ),
        }

    return {
        'ready': True,
        'version': raw['version'],
        'note': raw['note'],
        'total_metrics': total_metrics,
        'platforms': platforms_out,
    }


def recipe_catalog_contract(
    recipe_id: str,
    *,
    platform: str | None = None,
    domains: Sequence[str] | None = None,
    verified: bool | None = None,
    recipes: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Attach catalog source, metric count, and calibration status to a recipe."""
    plat = _norm_platform(platform)
    src_id = _recipe_to_source_id(plat, recipe_id) if plat else ''
    pdata = _raw_catalog()['platforms'].get(plat)
    src_meta = pdata['sources'].get(src_id) if (pdata and src_id) else None
    metric_count = 0
    if pdata and src_meta is not None:
        metric_count = sum(
            1 for m in pdata['metrics'].values() if m.get('src') == src_id
        )
    if verified is None:
        meta = _recipe_index(recipes).get((plat, recipe_id))
        is_verified = bool(meta and meta.get('verified') is True)
    else:
        is_verified = bool(verified)
    clean_domains = [str(d).strip() for d in (domains or ()) if str(d).strip()]
    invalid_domains = [d for d in clean_domains if d not in COLLECTION_DOMAINS]
    return {
        'platform': plat,
        'recipe_id': recipe_id,
        'catalog_source': src_id if src_meta is not None else None,
        'catalog_source_name': str(src_meta.get('name') or '')
        if src_meta is not None
        else '',
        'catalog_metric_count': metric_count,
        'verified': is_verified,
        'calibration_status': 'verified' if is_verified else 'unverified',
        'domains_valid': not invalid_domains,
        'invalid_domains': invalid_domains,
    }


def enrich_recipes_with_catalog(
    items: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Return recipe metadata dicts enriched with catalog contract status."""
    out: list[dict[str, Any]] = []
    for item in items:
        contract = recipe_catalog_contract(
            str(item.get('id') or ''),
            platform=str(item.get('platform') or ''),
            domains=item.get('domains') or (),
            verified=item.get('verified') is True,
            recipes=items,
        )
        out.append({
            **item,
            'catalog_source': contract['catalog_source'],
            'catalog_source_name': contract['catalog_source_name'],
            'catalog_metric_count': contract['catalog_metric_count'],
            'calibration_status': contract['calibration_status'],
        })
    return out
