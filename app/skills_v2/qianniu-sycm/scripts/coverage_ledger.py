#!/usr/bin/env python3
"""Cross-platform JSONL store, coverage ledger, and CSV exporter for SYCM.

Implements local collection data-layer invariants:
- ``merge_ranges`` / ``coverage_gaps``: contiguous range merge and gap math.
- Idempotent SHA-256 deduplication across normalized daily/metric records.
- Valid-empty-result invariant: ``items=[]`` requires paired coverage dates.
- Cross-platform ``pathlib.Path`` storage + ``utf-8-sig`` / ``gb18030`` CSV.
"""

from __future__ import annotations

import argparse
from collections.abc import Iterable, Mapping, Sequence
import csv
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sys
from typing import Any

_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

from ledger_records import (  # noqa: E402
    COLLECTION_DOMAINS,
    CSV_ENCODINGS,
    MAX_IMPORT_ITEMS,
    MAX_IMPORT_LOG,
    MAX_WINDOW_DAYS,
    atomic_write_json,
    compute_record_hash,
    coverage_gaps,
    day_span,
    default_store_dir,
    fmt_day,
    merge_ranges,
    normalize_record,
    normalize_window,
    now_iso,
    parse_day,
    read_json_object,
    validate_store_id,
    write_csv_rows,
)

__all__ = [
    'COLLECTION_DOMAINS',
    'CSV_ENCODINGS',
    'MAX_WINDOW_DAYS',
    'CoverageLedger',
    'compute_record_hash',
    'coverage_gaps',
    'day_span',
    'default_store_dir',
    'fmt_day',
    'main',
    'merge_ranges',
    'normalize_window',
    'parse_day',
    'validate_store_id',
]


class CoverageLedger:
    """Cross-platform per-store JSONL ledger + coverage tracker."""

    def __init__(
        self,
        store_dir: Path | str,
        *,
        store_id: str = 'store-default',
        allowed_domains: Iterable[str] = COLLECTION_DOMAINS,
    ) -> None:
        self.store_dir = Path(store_dir).expanduser().resolve()
        self.store_id = validate_store_id(store_id)
        self.allowed_domains = tuple(allowed_domains)
        self._hash_cache_key: tuple[int, int] | None = None
        self._hash_set: set[str] = set()

    @property
    def coverage_path(self) -> Path:
        return self.store_dir / 'coverage.json'

    @property
    def records_path(self) -> Path:
        return self.store_dir / 'records.jsonl'

    @property
    def imports_path(self) -> Path:
        return self.store_dir / 'imports.json'

    def _require_domain(self, domain: str) -> str:
        text = str(domain or '').strip()
        if text not in self.allowed_domains:
            raise ValueError(f'unknown domain {text!r}')
        return text

    def read_coverage(self) -> dict[str, Any]:
        """Read ``coverage.json`` and normalize known domains."""
        data = read_json_object(
            self.coverage_path, {'version': 1, 'domains': {}}
        )
        raw = data.get('domains')
        clean = {
            dom: merge_ranges(ranges)
            for dom, ranges in (raw.items() if isinstance(raw, Mapping) else ())
            if dom in self.allowed_domains and isinstance(ranges, list)
        }
        return {
            'version': 1,
            'updatedAt': data.get('updatedAt'),
            'domains': clean,
        }

    def record_coverage(
        self,
        domain: str,
        start: str | date,
        end: str | date,
        *,
        by: str = 'qianniu-sycm',
        import_id: str = '',
    ) -> list[dict[str, str]]:
        """Record a covered span for ``domain``, merging adjacent/overlap."""
        dom = self._require_domain(domain)
        w_start, w_end, _ = normalize_window(start, end)
        cov = self.read_coverage()
        merged = merge_ranges([
            *cov['domains'].get(dom, []),
            {'start': fmt_day(w_start), 'end': fmt_day(w_end)},
        ])
        cov['domains'][dom] = merged
        atomic_write_json(
            self.coverage_path,
            {
                'version': 1,
                'updatedAt': now_iso(),
                'lastRecordedBy': str(by)[:80],
                'lastImportId': str(import_id)[:80],
                'domains': cov['domains'],
            },
        )
        return merged

    def domain_gaps(
        self, domain: str, start: str | date, end: str | date
    ) -> list[dict[str, str]]:
        """Return contiguous uncovered gaps for ``domain`` in ``[start, end]``."""
        dom = self._require_domain(domain)
        return coverage_gaps(
            self.read_coverage()['domains'].get(dom, []), start, end
        )

    def plan_collection(
        self,
        start: str | date,
        end: str | date,
        *,
        domains: Iterable[str] | None = None,
        platform: str = 'taobao',
    ) -> dict[str, Any]:
        """Determine uncovered date gaps per domain for the requested window."""
        w_start, w_end, span = normalize_window(start, end)
        start_str, end_str = fmt_day(w_start), fmt_day(w_end)
        targets = domains if domains is not None else ('经营总览',)
        domain_list = list(
            dict.fromkeys(self._require_domain(d) for d in targets)
        )
        await_collect = [
            {
                'domain': dom,
                'platform': platform,
                'missing': missing,
                'missingDays': sum(
                    day_span(r['start'], r['end']) for r in missing
                ),
            }
            for dom in domain_list
            if (missing := self.domain_gaps(dom, start_str, end_str))
        ]
        status = (
            'COLLECTION_REQUIRED' if await_collect else 'NO_COLLECTION_REQUIRED'
        )
        return {
            'status': status,
            'requested': {
                'start': start_str,
                'end': end_str,
                'days': span,
                'domains': domain_list,
            },
            'awaitCollect': await_collect,
        }

    def read_records(self) -> list[dict[str, Any]]:
        """Read all valid JSONL rows, skipping any corrupt line."""
        if not self.records_path.is_file():
            return []
        rows: list[dict[str, Any]] = []
        for line in self.records_path.read_text(encoding='utf-8').splitlines():
            if not (stripped := line.strip()):
                continue
            try:
                rec = json.loads(stripped)
            except json.JSONDecodeError:
                continue
            if isinstance(rec, dict):
                rows.append(rec)
        return rows

    def _load_hash_index(self) -> set[str]:
        if not self.records_path.is_file():
            self._hash_cache_key, self._hash_set = None, set()
            return self._hash_set
        stat = self.records_path.stat()
        key = (stat.st_size, stat.st_mtime_ns)
        if self._hash_cache_key == key:
            return self._hash_set
        hashes = {
            r['hash']
            for r in self.read_records()
            if isinstance(r.get('hash'), str)
        }
        self._hash_cache_key, self._hash_set = key, hashes
        return hashes

    def _append_jsonl(self, lines: Sequence[str]) -> None:
        self.records_path.parent.mkdir(parents=True, exist_ok=True)
        with self.records_path.open('a', encoding='utf-8', newline='\n') as fh:
            fh.write('\n'.join(lines) + '\n')
        self._hash_cache_key = None

    def _append_import_log(self, batch: Mapping[str, Any]) -> None:
        data = read_json_object(
            self.imports_path, {'version': 1, 'batches': []}
        )
        prev = data.get('batches')
        batches = [dict(batch)] + (list(prev) if isinstance(prev, list) else [])
        atomic_write_json(
            self.imports_path,
            {
                'version': 1,
                'updatedAt': now_iso(),
                'batches': batches[:MAX_IMPORT_LOG],
            },
        )

    def import_records(
        self,
        domain: str,
        items: Sequence[Mapping[str, Any]],
        *,
        platform: str = 'taobao',
        coverage_start: str | date | None = None,
        coverage_end: str | date | None = None,
        period: str = 'd',
        by: str = 'qianniu-sycm',
        note: str = '',
    ) -> dict[str, Any]:
        """Validate, SHA-256 deduplicate, append JSONL, and record coverage."""
        dom = self._require_domain(domain)
        if not isinstance(items, Sequence) or isinstance(
            items, str | bytes | Mapping
        ):
            raise ValueError('items must be a sequence of record objects')
        if len(items) > MAX_IMPORT_ITEMS:
            raise ValueError(
                f'cannot import more than {MAX_IMPORT_ITEMS} items'
            )

        cov_win: tuple[date, date, int] | None = None
        if coverage_start is not None or coverage_end is not None:
            if coverage_start is None or coverage_end is None:
                raise ValueError(
                    'coverage_start and coverage_end must be provided together'
                )
            cov_win = normalize_window(coverage_start, coverage_end)
        if not items and cov_win is None:
            raise ValueError(
                'empty import requires paired coverage_start and coverage_end'
            )

        now = now_iso()
        seed = f'{now}:{self.store_id}:{dom}:{len(items)}'.encode()
        batch_id = 'imp_' + hashlib.sha256(seed).hexdigest()[:12]
        known = self._load_hash_index()

        lines: list[str] = []
        rejected: list[dict[str, Any]] = []
        duplicates = 0
        for idx, item in enumerate(items):
            try:
                rec = normalize_record(
                    item,
                    store_id=self.store_id,
                    platform=str(platform or ''),
                    domain=dom,
                    default_period=period,
                    imported_at=now,
                    batch_id=batch_id,
                )
            except ValueError as exc:
                rejected.append({'index': idx, 'reason': str(exc)})
                continue
            if rec['hash'] in known:
                duplicates += 1
                continue
            known.add(rec['hash'])
            lines.append(
                json.dumps(rec, ensure_ascii=False, separators=(',', ':'))
            )

        if lines:
            self._append_jsonl(lines)
        cov_ranges = (
            self.record_coverage(
                dom, cov_win[0], cov_win[1], by=by, import_id=batch_id
            )
            if cov_win is not None and not rejected
            else None
        )
        if not lines and not duplicates and rejected:
            return {
                'ok': False,
                'error': f'all {len(rejected)} records rejected',
                'imported': 0,
                'duplicates': duplicates,
                'rejected': rejected,
                'coverageRecorded': False,
                'batchId': batch_id,
            }

        cov_meta = (
            {'start': fmt_day(cov_win[0]), 'end': fmt_day(cov_win[1])}
            if cov_ranges is not None
            else None
        )
        self._append_import_log({
            'id': batch_id,
            'at': now,
            'domain': dom,
            'imported': len(lines),
            'duplicates': duplicates,
            'rejected': len(rejected),
            'coverage': cov_meta,
            'by': str(by or 'qianniu-sycm')[:80],
            'note': str(note or '')[:300],
        })
        return {
            'ok': True,
            'batchId': batch_id,
            'imported': len(lines),
            'duplicates': duplicates,
            'rejected': rejected,
            'coverageRecorded': cov_ranges is not None,
            'coverage': cov_ranges,
        }

    def query_records(
        self,
        *,
        domain: str | None = None,
        metric: str | None = None,
        metric_id: str | None = None,
        start: str | date | None = None,
        end: str | date | None = None,
        limit: int = 500,
    ) -> dict[str, Any]:
        """Query stored records by domain, metric, and date range."""
        dom_filter = self._require_domain(domain) if domain else ''
        if (start is None) ^ (end is None):
            raise ValueError('start and end must be provided together')
        win = normalize_window(start, end) if start and end else None
        m_key = str(metric or '').strip()
        mid_key = str(metric_id or '').strip()
        max_limit = min(max(int(limit), 1), 5000)

        matched: list[dict[str, Any]] = []
        for rec in self.read_records():
            if dom_filter and rec.get('domain') != dom_filter:
                continue
            if mid_key and rec.get('metricId') != mid_key:
                continue
            if win is not None:
                try:
                    day = parse_day(str(rec.get('bizDate') or ''))
                except ValueError:
                    continue
                if day < win[0] or day > win[1]:
                    continue
            if m_key:
                vals = rec.get('values')
                if rec.get('metric') != m_key and not (
                    isinstance(vals, Mapping) and m_key in vals
                ):
                    continue
            matched.append(rec)

        matched.sort(
            key=lambda r: (
                str(r.get('bizDate') or ''),
                str(r.get('metric') or ''),
            )
        )
        rows = matched[:max_limit]
        return {
            'count': len(matched),
            'returned': len(rows),
            'truncated': len(matched) > len(rows),
            'rows': rows,
        }

    def export_csv(
        self,
        out_path: Path | str,
        *,
        encoding: str = 'utf-8-sig',
        layout: str = 'wide',
        domain: str | None = None,
        metric: str | None = None,
        start: str | date | None = None,
        end: str | date | None = None,
        limit: int = 5000,
    ) -> dict[str, Any]:
        """Export queried ledger rows to CSV with ``utf-8-sig`` or ``gb18030``."""
        enc = str(encoding or 'utf-8-sig').strip().lower()
        if enc not in CSV_ENCODINGS:
            raise ValueError(f'unsupported CSV encoding {enc!r}')
        lay = str(layout or 'wide').strip().lower()
        if lay not in {'wide', 'long'}:
            raise ValueError(f"layout must be 'wide' or 'long', got {lay!r}")
        records = self.query_records(
            domain=domain, metric=metric, start=start, end=end, limit=limit
        )['rows']
        dest = Path(out_path).expanduser().resolve()
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open('w', encoding=enc, newline='') as fh:
            written = write_csv_rows(
                csv.writer(fh, lineterminator='\n'), records, lay
            )
        return {
            'path': str(dest),
            'encoding': enc,
            'layout': lay,
            'rows': written,
        }


def _ledger_from_args(args: argparse.Namespace) -> CoverageLedger:
    store_dir = (
        Path(args.store_dir)
        if args.store_dir
        else default_store_dir(args.store_id)
    )
    return CoverageLedger(store_dir, store_id=args.store_id)


def _cmd_plan(args: argparse.Namespace) -> None:
    ledger = _ledger_from_args(args)
    if args.start and args.end:
        start, end = args.start, args.end
    else:
        today = datetime.now(timezone(timedelta(hours=8))).date()
        end = (today - timedelta(days=1)).isoformat()
        start = (today - timedelta(days=args.days)).isoformat()
    out = ledger.plan_collection(
        start,
        end,
        domains=[args.domain] if args.domain else None,
        platform=args.platform,
    )
    print(json.dumps(out, ensure_ascii=False, indent=2))


def _cmd_import(args: argparse.Namespace) -> None:
    ledger = _ledger_from_args(args)
    if args.empty:
        items: list[dict[str, Any]] = []
    else:
        raw = json.loads(Path(args.file).read_text(encoding='utf-8'))
        if isinstance(raw, Mapping) and isinstance(raw.get('items'), list):
            items = list(raw['items'])
        elif isinstance(raw, list):
            items = list(raw)
        else:
            raise SystemExit('error: JSON must be a list or {"items": [...]}')
    out = ledger.import_records(
        args.domain,
        items,
        platform=args.platform,
        coverage_start=args.coverage_start,
        coverage_end=args.coverage_end,
        by=args.by,
        note=args.note,
    )
    print(json.dumps(out, ensure_ascii=False, indent=2))
    if not out.get('ok'):
        raise SystemExit(1)


def _cmd_query(args: argparse.Namespace) -> None:
    out = _ledger_from_args(args).query_records(
        domain=args.domain,
        metric=args.metric,
        start=args.start,
        end=args.end,
        limit=args.limit,
    )
    print(json.dumps(out, ensure_ascii=False, indent=2))


def _cmd_export(args: argparse.Namespace) -> None:
    out = _ledger_from_args(args).export_csv(
        args.out,
        encoding=args.encoding,
        layout=args.layout,
        domain=args.domain,
        metric=args.metric,
        start=args.start,
        end=args.end,
    )
    print(json.dumps(out, ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> None:
    """CLI entrypoint for SYCM coverage ledger management and CSV export."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest='cmd', required=True)

    def add_common(p: argparse.ArgumentParser, filters: bool = False) -> None:
        p.add_argument('--store-id', default='store-default')
        p.add_argument('--store-dir')
        if filters:
            for flag in ('--domain', '--metric', '--start', '--end'):
                p.add_argument(flag)

    p_plan = sub.add_parser('plan', help='compute missing date gaps')
    add_common(p_plan)
    for flag in ('--start', '--end'):
        p_plan.add_argument(flag)
    p_plan.add_argument('--platform', default='taobao')
    p_plan.add_argument('--domain', default='经营总览')
    p_plan.add_argument('--days', type=int, default=30)
    p_plan.set_defaults(func=_cmd_plan)

    p_imp = sub.add_parser('import', help='import items with sha256 dedup')
    add_common(p_imp)
    for flag in ('--file', '--coverage-start', '--coverage-end'):
        p_imp.add_argument(flag)
    p_imp.add_argument('--platform', default='taobao')
    p_imp.add_argument('--domain', default='经营总览')
    p_imp.add_argument('--empty', action='store_true')
    p_imp.add_argument('--by', default='qianniu-sycm')
    p_imp.add_argument('--note', default='')
    p_imp.set_defaults(func=_cmd_import)

    p_qry = sub.add_parser('query', help='query stored records')
    add_common(p_qry, filters=True)
    p_qry.add_argument('--limit', type=int, default=500)
    p_qry.set_defaults(func=_cmd_query)

    p_exp = sub.add_parser('export', help='export records to CSV')
    add_common(p_exp, filters=True)
    p_exp.add_argument('--out', required=True)
    p_exp.add_argument('--encoding', choices=CSV_ENCODINGS, default='utf-8-sig')
    p_exp.add_argument('--layout', choices=('wide', 'long'), default='wide')
    p_exp.set_defaults(func=_cmd_export)

    args = ap.parse_args(argv)
    args.func(args)


if __name__ == '__main__':
    main()
