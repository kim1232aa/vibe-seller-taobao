"""Coverage ledger facade and CLI: ``python -m app.taobao_collect.ledger``."""

from __future__ import annotations

import argparse
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
from typing import Any

from app.taobao_collect.ledger_records import (
    CSV_ENCODINGS as CSV_ENCODINGS,
    ENV_LEDGER_DIR as ENV_LEDGER_DIR,
    MAX_WINDOW_DAYS as MAX_WINDOW_DAYS,
    compute_record_hash as compute_record_hash,
    coverage_gaps as coverage_gaps,
    day_span as day_span,
    default_store_dir as default_store_dir,
    fmt_day as fmt_day,
    merge_ranges as merge_ranges,
    normalize_record as normalize_record,
    normalize_window as normalize_window,
    parse_day as parse_day,
    validate_store_id as validate_store_id,
)
from app.taobao_collect.ledger_store import (
    COLLECTION_DOMAINS as COLLECTION_DOMAINS,
    CoverageLedger as CoverageLedger,
    open_store_ledger as open_store_ledger,
)
from app.taobao_collect.models import RpaError

__all__ = [
    'COLLECTION_DOMAINS',
    'CSV_ENCODINGS',
    'ENV_LEDGER_DIR',
    'MAX_WINDOW_DAYS',
    'CoverageLedger',
    'compute_record_hash',
    'coverage_gaps',
    'day_span',
    'default_store_dir',
    'fmt_day',
    'main',
    'merge_ranges',
    'normalize_record',
    'normalize_window',
    'open_store_ledger',
    'parse_day',
    'validate_store_id',
]


def _write_json_stdout(obj: Any) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False, indent=2) + '\n')


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for store coverage planning, validated import, & export."""
    for stream in (sys.stdout, sys.stderr):
        reconf = getattr(stream, 'reconfigure', None)
        if callable(reconf):
            try:
                reconf(encoding='utf-8', errors='replace')
            except Exception:
                pass
    ap = argparse.ArgumentParser(
        prog='python -m app.taobao_collect.ledger',
        description='Manage store report coverage ledger and exports.',
    )
    sub = ap.add_subparsers(dest='cmd', required=True)

    def add_common(p: argparse.ArgumentParser, filters: bool = False) -> None:
        p.add_argument('--store-id', default='store-default')
        p.add_argument('--store-dir')
        p.add_argument('--platform', default='taobao')
        if filters:
            for flag in (
                '--domain',
                '--metric',
                '--metric-id',
                '--start',
                '--end',
            ):
                p.add_argument(flag)

    add_common(sub.add_parser('summary', help='show store coverage summary'))

    p_plan = sub.add_parser('plan', help='compute missing date gaps')
    add_common(p_plan)
    p_plan.add_argument('--start')
    p_plan.add_argument('--end')
    p_plan.add_argument('--domain', default='经营总览')
    p_plan.add_argument('--days', type=int, default=30)

    p_imp = sub.add_parser('import', help='validate & import JSON items')
    add_common(p_imp)
    for flag in ('--file', '--coverage-start', '--coverage-end'):
        p_imp.add_argument(flag)
    p_imp.add_argument('--domain', default='经营总览')
    p_imp.add_argument('--empty', action='store_true')
    p_imp.add_argument('--strict-fields', action='store_true')
    p_imp.add_argument('--require-metric-id', action='store_true')
    p_imp.add_argument('--by', default='taobao-collect')
    p_imp.add_argument('--note', default='')

    p_qry = sub.add_parser('query', help='query stored ledger records')
    add_common(p_qry, filters=True)
    p_qry.add_argument('--limit', type=int, default=500)

    p_exp = sub.add_parser('export', help='export ledger records to CSV/JSON')
    add_common(p_exp, filters=True)
    p_exp.add_argument('--out', required=True)
    p_exp.add_argument('--format', choices=('csv', 'json'), default='csv')
    p_exp.add_argument('--encoding', choices=CSV_ENCODINGS, default='utf-8-sig')
    p_exp.add_argument('--layout', choices=('wide', 'long'), default='wide')
    p_exp.add_argument('--limit', type=int, default=5000)

    args = ap.parse_args(argv)
    try:
        ledger = open_store_ledger(
            args.store_id, platform=args.platform, store_dir=args.store_dir
        )
        if args.cmd == 'summary':
            _write_json_stdout(ledger.summary())
            return 0
        if args.cmd == 'plan':
            if args.start and args.end:
                start, end = args.start, args.end
            else:
                today = datetime.now(timezone(timedelta(hours=8))).date()
                end = (today - timedelta(days=1)).isoformat()
                start = (today - timedelta(days=args.days)).isoformat()
            _write_json_stdout(
                ledger.plan_collection(
                    start,
                    end,
                    domains=[args.domain] if args.domain else None,
                    platform=args.platform,
                )
            )
            return 0
        if args.cmd == 'import':
            if args.empty:
                items: list[dict[str, Any]] = []
            else:
                if not args.file:
                    raise ValueError('--file is required unless --empty is set')
                raw = json.loads(Path(args.file).read_text(encoding='utf-8'))
                if isinstance(raw, Mapping) and isinstance(
                    raw.get('items'), list
                ):
                    items = list(raw['items'])
                elif isinstance(raw, list):
                    items = list(raw)
                else:
                    raise ValueError('JSON must be a list or {"items": [...]}')
            out = ledger.import_records(
                args.domain,
                items,
                platform=args.platform,
                coverage_start=args.coverage_start,
                coverage_end=args.coverage_end,
                by=args.by,
                note=args.note,
                strict_fields=args.strict_fields,
                require_metric_id=args.require_metric_id,
            )
            _write_json_stdout(out)
            return 0 if out.get('ok') else 1
        if args.cmd == 'query':
            _write_json_stdout(
                ledger.query_records(
                    domain=args.domain,
                    metric=args.metric,
                    metric_id=args.metric_id,
                    start=args.start,
                    end=args.end,
                    limit=args.limit,
                )
            )
            return 0
        if args.cmd == 'export':
            if args.format == 'json':
                blob, rows = ledger.export_json_bytes(
                    domain=args.domain,
                    metric=args.metric,
                    metric_id=args.metric_id,
                    start=args.start,
                    end=args.end,
                    limit=args.limit,
                )
                dest = Path(args.out).expanduser().resolve()
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(blob)
                _write_json_stdout({
                    'ok': True,
                    'path': str(dest),
                    'format': 'json',
                    'rows': rows,
                    'bytes': len(blob),
                })
            else:
                _write_json_stdout(
                    ledger.export_csv(
                        args.out,
                        encoding=args.encoding,
                        layout=args.layout,
                        domain=args.domain,
                        metric=args.metric,
                        metric_id=args.metric_id,
                        start=args.start,
                        end=args.end,
                        limit=args.limit,
                    )
                )
            return 0
    except (RpaError, ValueError) as exc:
        code = exc.code if isinstance(exc, RpaError) else 'INVALID_REQUEST'
        _write_json_stdout({'ok': False, 'code': code, 'error': str(exc)})
        return 1
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
