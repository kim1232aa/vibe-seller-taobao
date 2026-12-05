"""Taobao, Tmall, and Pinduoduo report/metric catalog facade, exporters, & CLI."""

from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
import csv
import io
import json
from pathlib import Path
import sys
from typing import Any

from app.taobao_collect.catalog_registry import (
    CATALOG_PLATFORMS as CATALOG_PLATFORMS,
    COLLECTION_DOMAINS as COLLECTION_DOMAINS,
    CSV_ENCODINGS as CSV_ENCODINGS,
    STATUS_LABELS as STATUS_LABELS,
    catalog_domain_ids as catalog_domain_ids,
    catalog_domains as catalog_domains,
    catalog_info as catalog_info,
    catalog_metric as catalog_metric,
    catalog_metrics as catalog_metrics,
    catalog_sources as catalog_sources,
    enrich_recipes_with_catalog as enrich_recipes_with_catalog,
    recipe_catalog_contract as recipe_catalog_contract,
    unknown_metric_ids as unknown_metric_ids,
    validate_collection_domain as validate_collection_domain,
    validate_metric_record as validate_metric_record,
    validate_metric_records as validate_metric_records,
)
from app.taobao_collect.models import RpaError

__all__ = [
    'CATALOG_PLATFORMS',
    'COLLECTION_DOMAINS',
    'CSV_ENCODINGS',
    'STATUS_LABELS',
    'catalog_domain_ids',
    'catalog_domains',
    'catalog_info',
    'catalog_metric',
    'catalog_metrics',
    'catalog_sources',
    'enrich_recipes_with_catalog',
    'export_catalog_csv_bytes',
    'export_catalog_json_bytes',
    'main',
    'recipe_catalog_contract',
    'unknown_metric_ids',
    'validate_collection_domain',
    'validate_metric_record',
    'validate_metric_records',
]


def _collectable_rows(
    rows: Sequence[Mapping[str, Any]],
    *,
    domain: str | None,
    include_extra_domains: bool,
) -> list[Mapping[str, Any]]:
    """Drop non-collectable extra domains (竞争洞察) unless asked for.

    The export must answer the same question the list view does: which
    metrics can I actually collect. 78 竞争洞察 rows exist upstream but are
    refused by ``validate_collection_domain``, so exporting them by default
    would offer a capability the server rejects.
    """
    if include_extra_domains or domain:
        return list(rows)
    return [
        m
        for m in rows
        if m.get('domain') is None or m.get('domain') in COLLECTION_DOMAINS
    ]


def export_catalog_csv_bytes(
    *,
    platform: str | None = None,
    domain: str | None = None,
    src: str | None = None,
    status: str | None = None,
    q: str | None = None,
    include_unassigned: bool = False,
    include_extra_domains: bool = False,
    encoding: str = 'utf-8-sig',
    recipes: Sequence[Mapping[str, Any]] | None = None,
) -> bytes:
    """Serialize filtered catalog metrics to UTF-8 BOM or GB18030 CSV bytes."""
    enc = str(encoding or 'utf-8-sig').strip().lower()
    if enc not in CSV_ENCODINGS:
        raise ValueError(f'unsupported CSV encoding {enc!r}')
    plats = (str(platform).strip().lower(),) if platform else CATALOG_PLATFORMS
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator='\n')
    writer.writerow([
        '平台',
        '指标ID',
        '指标名称',
        '采集域',
        '度量类型',
        '时间粒度',
        '所需字段',
        '来源ID',
        '来源名称',
        '对应配方ID',
        '配方是否存在',
        '是否已校准',
        '真实状态',
    ])
    for plat in plats:
        res = catalog_metrics(
            plat,
            domain=domain,
            src=src,
            status=status,
            q=q,
            include_unassigned=include_unassigned,
            recipes=recipes,
        )
        for m in _collectable_rows(
            res['metrics'],
            domain=domain,
            include_extra_domains=include_extra_domains,
        ):
            writer.writerow([
                m['platform'],
                m['metric_id'],
                m['name'],
                m['domain'] or '',
                m['measure'] or '',
                m['time'] or '',
                ','.join(m['fields']),
                m['src'] or '',
                m['source_name'],
                m['recipe_id'] or '',
                '是' if m['recipe_exists'] else '否',
                '已校准' if m['verified'] else '未校准',
                m['status_label'],
            ])
    return buf.getvalue().encode(enc, errors='replace')


def export_catalog_json_bytes(
    *,
    platform: str | None = None,
    domain: str | None = None,
    src: str | None = None,
    status: str | None = None,
    q: str | None = None,
    include_unassigned: bool = False,
    include_extra_domains: bool = False,
    recipes: Sequence[Mapping[str, Any]] | None = None,
) -> bytes:
    """Serialize filtered catalog metrics & sources to UTF-8 JSON bytes."""
    plats = (str(platform).strip().lower(),) if platform else CATALOG_PLATFORMS
    payload: dict[str, Any] = {
        'info': catalog_info(recipes=recipes),
        'platforms': {},
    }
    for plat in plats:
        res = catalog_metrics(
            plat,
            domain=domain,
            src=src,
            status=status,
            q=q,
            include_unassigned=include_unassigned,
            recipes=recipes,
        )
        payload['platforms'][plat] = {
            'sources': catalog_sources(plat, domain=domain, recipes=recipes),
            'total': len(
                _collectable_rows(
                    res['metrics'],
                    domain=domain,
                    include_extra_domains=include_extra_domains,
                )
            ),
            'metrics': _collectable_rows(
                res['metrics'],
                domain=domain,
                include_extra_domains=include_extra_domains,
            ),
        }
    return (json.dumps(payload, ensure_ascii=False, indent=2) + '\n').encode(
        'utf-8'
    )


def _write_json_stdout(obj: Any) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False, indent=2) + '\n')


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for inspecting, validating, and exporting the catalog."""
    for stream in (sys.stdout, sys.stderr):
        reconf = getattr(stream, 'reconfigure', None)
        if callable(reconf):
            try:
                reconf(encoding='utf-8', errors='replace')
            except Exception:
                pass
    ap = argparse.ArgumentParser(
        prog='python -m app.taobao_collect.catalog',
        description='Inspect, validate, and export Taobao/Tmall/PDD catalog.',
    )
    sub = ap.add_subparsers(dest='cmd', required=True)

    sub.add_parser('info', help='show platform, domain, and source summary')

    p_dom = sub.add_parser('domains', help='list domains for a platform')
    p_dom.add_argument('--platform', required=True, choices=CATALOG_PLATFORMS)
    p_dom.add_argument('--include-extra', action='store_true')

    p_src = sub.add_parser(
        'sources', help='list catalog sources & recipe status'
    )
    p_src.add_argument('--platform', required=True, choices=CATALOG_PLATFORMS)
    p_src.add_argument('--domain')

    p_met = sub.add_parser('metrics', help='query catalog metrics')
    p_met.add_argument('--platform', required=True, choices=CATALOG_PLATFORMS)
    p_met.add_argument('--domain')
    p_met.add_argument('--src')
    p_met.add_argument('--status')
    p_met.add_argument('--q')
    p_met.add_argument('--include-unassigned', action='store_true')
    p_met.add_argument('--limit', type=int, default=100)
    p_met.add_argument('--offset', type=int, default=0)

    p_val = sub.add_parser(
        'validate', help='validate JSON items against catalog'
    )
    p_val.add_argument('--platform', required=True, choices=CATALOG_PLATFORMS)
    p_val.add_argument('--domain', required=True)
    p_val.add_argument('--file', required=True)
    p_val.add_argument('--strict-fields', action='store_true')

    p_exp = sub.add_parser('export', help='export catalog to CSV or JSON')
    p_exp.add_argument('--platform', choices=CATALOG_PLATFORMS)
    p_exp.add_argument('--domain')
    p_exp.add_argument('--src')
    p_exp.add_argument('--status')
    p_exp.add_argument('--q')
    p_exp.add_argument('--include-unassigned', action='store_true')
    p_exp.add_argument('--include-extra-domains', action='store_true')
    p_exp.add_argument('--format', choices=('csv', 'json'), default='csv')
    p_exp.add_argument('--encoding', choices=CSV_ENCODINGS, default='utf-8-sig')
    p_exp.add_argument('--out', required=True)

    args = ap.parse_args(argv)
    if args.cmd == 'info':
        _write_json_stdout(catalog_info())
        return 0
    if args.cmd == 'domains':
        _write_json_stdout(
            catalog_domains(args.platform, include_extra=args.include_extra)
        )
        return 0
    if args.cmd == 'sources':
        _write_json_stdout(catalog_sources(args.platform, domain=args.domain))
        return 0
    if args.cmd == 'metrics':
        _write_json_stdout(
            catalog_metrics(
                args.platform,
                domain=args.domain,
                src=args.src,
                status=args.status,
                q=args.q,
                include_unassigned=args.include_unassigned,
                limit=args.limit,
                offset=args.offset,
            )
        )
        return 0
    if args.cmd == 'validate':
        raw = json.loads(Path(args.file).read_text(encoding='utf-8'))
        items = raw['items'] if isinstance(raw, Mapping) else raw
        if not isinstance(items, list):
            raise SystemExit('error: JSON must be a list or {"items": [...]}')
        try:
            res = validate_metric_records(
                args.platform,
                args.domain,
                items,
                strict_fields=args.strict_fields,
            )
        except RpaError as exc:
            _write_json_stdout({
                'ok': False,
                'code': exc.code,
                'error': str(exc),
            })
            return 1
        _write_json_stdout(res)
        return 0 if res['ok'] else 1
    if args.cmd == 'export':
        dest = Path(args.out).expanduser().resolve()
        dest.parent.mkdir(parents=True, exist_ok=True)
        if args.format == 'json':
            blob = export_catalog_json_bytes(
                platform=args.platform,
                domain=args.domain,
                src=args.src,
                status=args.status,
                q=args.q,
                include_unassigned=args.include_unassigned,
                include_extra_domains=args.include_extra_domains,
            )
        else:
            blob = export_catalog_csv_bytes(
                platform=args.platform,
                domain=args.domain,
                src=args.src,
                status=args.status,
                q=args.q,
                include_unassigned=args.include_unassigned,
                include_extra_domains=args.include_extra_domains,
                encoding=args.encoding,
            )
        dest.write_bytes(blob)
        _write_json_stdout({
            'ok': True,
            'path': str(dest),
            'format': args.format,
            'bytes': len(blob),
        })
        return 0
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
