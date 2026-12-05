"""Per-store coverage ledger, catalog-validated JSONL import, and CSV/JSON export."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
import csv
from datetime import date
import hashlib
import io
import json
from pathlib import Path
from typing import Any

from app.taobao_collect import catalog
from app.taobao_collect.ledger_records import (
    CSV_ENCODINGS,
    MAX_IMPORT_ITEMS,
    MAX_IMPORT_LOG,
    atomic_write_json,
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
from app.taobao_collect.models import RPA_CODES, RpaError

COLLECTION_DOMAINS: tuple[str, ...] = catalog.COLLECTION_DOMAINS


class CoverageLedger:
    """Cross-platform per-store JSONL ledger + catalog-validated coverage."""

    def __init__(
        self,
        store_dir: Path | str,
        *,
        store_id: str = 'store-default',
        platform: str = 'taobao',
    ) -> None:
        self.store_dir = Path(store_dir).expanduser().resolve()
        self.store_id = validate_store_id(store_id)
        self.platform = str(platform or 'taobao').strip().lower()
        self.allowed_domains = catalog.catalog_domain_ids(self.platform)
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

    def _require_domain(self, domain: str, platform: str | None = None) -> str:
        plat = str(platform or self.platform).strip().lower()
        checked = catalog.validate_collection_domain(plat, domain)
        if not checked:
            raise RpaError(
                'domain must not be empty', code=RPA_CODES['INVALID_DOMAIN']
            )
        return checked

    def read_coverage(self) -> dict[str, Any]:
        """Read ``coverage.json`` and normalize the five allowed domains."""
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

    def read_imports(self, *, limit: int = 20) -> list[dict[str, Any]]:
        """Read recent import batches from ``imports.json``."""
        data = read_json_object(
            self.imports_path, {'version': 1, 'batches': []}
        )
        raw = data.get('batches')
        if not isinstance(raw, list):
            return []
        return [
            dict(b) for b in raw[: max(1, int(limit))] if isinstance(b, dict)
        ]

    def summary(self, *, platform: str | None = None) -> dict[str, Any]:
        """Return per-domain coverage ranges, record counts, and import log."""
        plat = str(platform or self.platform).strip().lower()
        cov = self.read_coverage()
        records = self.read_records()
        counts_by_dom: dict[str, int] = {}
        for rec in records:
            dom = str(rec.get('domain') or '')
            if dom in self.allowed_domains:
                counts_by_dom[dom] = counts_by_dom.get(dom, 0) + 1
        dom_meta = {
            d['id']: d
            for d in catalog.catalog_domains(plat, include_extra=False)
        }
        domains_out = []
        for dom in self.allowed_domains:
            ranges = cov['domains'].get(dom, [])
            covered_days = sum(day_span(r['start'], r['end']) for r in ranges)
            meta = dom_meta.get(dom, {})
            domains_out.append({
                'domain': dom,
                'ranges': ranges,
                'covered_days': covered_days,
                'record_count': counts_by_dom.get(dom, 0),
                'catalog_metric_count': int(meta.get('metric_count', 0)),
                'verified_recipe_count': int(
                    meta.get('verified_recipe_count', 0)
                ),
            })
        return {
            'store_id': self.store_id,
            'platform': plat,
            'updated_at': cov.get('updatedAt'),
            'total_records': len(records),
            'domains': domains_out,
            'recent_imports': self.read_imports(limit=10),
        }

    def record_coverage(
        self,
        domain: str,
        start: str | date,
        end: str | date,
        *,
        by: str = 'taobao-collect',
        import_id: str = '',
    ) -> list[dict[str, str]]:
        """Record a covered span for *domain*, merging adjacent/overlap."""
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
        """Return contiguous uncovered gaps for *domain* in ``[start, end]``."""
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
        platform: str | None = None,
    ) -> dict[str, Any]:
        """Determine uncovered date gaps per domain for the requested window."""
        plat = str(platform or self.platform).strip().lower()
        w_start, w_end, span = normalize_window(start, end)
        start_str, end_str = fmt_day(w_start), fmt_day(w_end)
        targets = domains if domains is not None else ('经营总览',)
        domain_list = list(
            dict.fromkeys(self._require_domain(d, plat) for d in targets)
        )
        dom_meta = {
            d['id']: d
            for d in catalog.catalog_domains(plat, include_extra=False)
        }
        await_collect = []
        for dom in domain_list:
            missing = self.domain_gaps(dom, start_str, end_str)
            if not missing:
                continue
            meta = dom_meta.get(dom, {})
            await_collect.append({
                'domain': dom,
                'platform': plat,
                'missing': missing,
                'missingDays': sum(
                    day_span(r['start'], r['end']) for r in missing
                ),
                'metricCount': int(meta.get('metric_count', 0)),
                'recipeCount': int(meta.get('recipe_count', 0)),
                'verifiedRecipeCount': int(
                    meta.get('verified_recipe_count', 0)
                ),
            })
        status = (
            'COLLECTION_REQUIRED' if await_collect else 'NO_COLLECTION_REQUIRED'
        )
        return {
            'status': status,
            'store_id': self.store_id,
            'platform': plat,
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

    def _with_catalog_metric_name(
        self, platform: str, item: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Fill ``metric`` from the catalog when a record only carries metricId.

        Catalog-validated records are identified by ``metricId``; the human
        metric name lives in the catalog. Without this the record would be
        rejected for a missing ``metric`` even though its identity is exact.
        """
        record = dict(item)
        if (
            record.get('values') is not None
            or str(record.get('metric') or '').strip()
        ):
            return record
        mid = str(record.get('metricId') or '').strip()
        if not mid:
            return record
        meta = catalog.catalog_metric(platform, mid)
        name = str((meta or {}).get('name') or '').strip() or mid
        record['metric'] = name
        return record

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
        platform: str | None = None,
        coverage_start: str | date | None = None,
        coverage_end: str | date | None = None,
        period: str = 'd',
        by: str = 'taobao-collect',
        note: str = '',
        strict_fields: bool = False,
        require_metric_id: bool = False,
    ) -> dict[str, Any]:
        """Validate against catalog, deduplicate via SHA-256, and persist."""
        plat = str(platform or self.platform).strip().lower()
        dom = self._require_domain(domain, plat)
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
        warnings: list[dict[str, Any]] = []
        duplicates = 0
        for idx, item in enumerate(items):
            record = self._with_catalog_metric_name(plat, item)
            check = catalog.validate_metric_record(
                plat, dom, record, strict_fields=strict_fields
            )
            if require_metric_id and not check.get('metric_id'):
                rejected.append({
                    'index': idx,
                    'code': RPA_CODES['CATALOG_VALIDATION_FAILED'],
                    'reason': 'metricId is required by import policy',
                })
                continue
            if not check['ok']:
                reasons = check['errors']
                code = (
                    RPA_CODES['UNKNOWN_METRIC_ID']
                    if any('未知指标 ID' in r for r in reasons)
                    else RPA_CODES['CATALOG_VALIDATION_FAILED']
                )
                rejected.append({
                    'index': idx,
                    'code': code,
                    'reason': '; '.join(reasons),
                })
                continue
            for warn in check['warnings']:
                warnings.append({'index': idx, 'message': warn})
            try:
                rec = normalize_record(
                    record,
                    store_id=self.store_id,
                    platform=plat,
                    domain=dom,
                    default_period=period,
                    imported_at=now,
                    batch_id=batch_id,
                )
            except ValueError as exc:
                rejected.append({
                    'index': idx,
                    'code': RPA_CODES['CATALOG_VALIDATION_FAILED'],
                    'reason': str(exc),
                })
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
                'code': RPA_CODES['CATALOG_VALIDATION_FAILED'],
                'error': f'all {len(rejected)} records rejected',
                'imported': 0,
                'duplicates': duplicates,
                'rejected': rejected,
                'warnings': warnings,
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
            'platform': plat,
            'domain': dom,
            'imported': len(lines),
            'duplicates': duplicates,
            'rejected': len(rejected),
            'coverage': cov_meta,
            'by': str(by or 'taobao-collect')[:80],
            'note': str(note or '')[:300],
        })
        return {
            'ok': True,
            'batchId': batch_id,
            'imported': len(lines),
            'duplicates': duplicates,
            'rejected': rejected,
            'warnings': warnings,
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
        """Query stored records by domain, metric, metricId, and date range."""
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
                str(r.get('metricId') or r.get('metric') or ''),
            )
        )
        rows = matched[:max_limit]
        return {
            'count': len(matched),
            'returned': len(rows),
            'truncated': len(matched) > len(rows),
            'rows': rows,
        }

    def export_csv_bytes(
        self,
        *,
        encoding: str = 'utf-8-sig',
        layout: str = 'wide',
        domain: str | None = None,
        metric: str | None = None,
        metric_id: str | None = None,
        start: str | date | None = None,
        end: str | date | None = None,
        limit: int = 5000,
    ) -> tuple[bytes, int]:
        """Serialize queried ledger rows to ``utf-8-sig`` or ``gb18030`` CSV."""
        enc = str(encoding or 'utf-8-sig').strip().lower()
        if enc not in CSV_ENCODINGS:
            raise ValueError(f'unsupported CSV encoding {enc!r}')
        lay = str(layout or 'wide').strip().lower()
        if lay not in {'wide', 'long'}:
            raise ValueError(f"layout must be 'wide' or 'long', got {lay!r}")
        records = self.query_records(
            domain=domain,
            metric=metric,
            metric_id=metric_id,
            start=start,
            end=end,
            limit=limit,
        )['rows']
        buf = io.StringIO()
        written = write_csv_rows(
            csv.writer(buf, lineterminator='\n'), records, lay
        )
        return buf.getvalue().encode(enc, errors='replace'), written

    def export_json_bytes(
        self,
        *,
        domain: str | None = None,
        metric: str | None = None,
        metric_id: str | None = None,
        start: str | date | None = None,
        end: str | date | None = None,
        limit: int = 5000,
    ) -> tuple[bytes, int]:
        """Serialize queried ledger rows and coverage summary as JSON bytes."""
        queried = self.query_records(
            domain=domain,
            metric=metric,
            metric_id=metric_id,
            start=start,
            end=end,
            limit=limit,
        )
        payload = {'summary': self.summary(), **queried}
        blob = (
            json.dumps(payload, ensure_ascii=False, indent=2) + '\n'
        ).encode('utf-8')
        return blob, int(queried['returned'])

    def export_csv(
        self,
        out_path: Path | str,
        *,
        encoding: str = 'utf-8-sig',
        layout: str = 'wide',
        domain: str | None = None,
        metric: str | None = None,
        metric_id: str | None = None,
        start: str | date | None = None,
        end: str | date | None = None,
        limit: int = 5000,
    ) -> dict[str, Any]:
        """Write queried ledger rows to CSV on disk."""
        blob, written = self.export_csv_bytes(
            encoding=encoding,
            layout=layout,
            domain=domain,
            metric=metric,
            metric_id=metric_id,
            start=start,
            end=end,
            limit=limit,
        )
        dest = Path(out_path).expanduser().resolve()
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(blob)
        return {
            'path': str(dest),
            'encoding': str(encoding or 'utf-8-sig').strip().lower(),
            'layout': str(layout or 'wide').strip().lower(),
            'rows': written,
            'bytes': len(blob),
        }


def open_store_ledger(
    store_id: str,
    *,
    platform: str = 'taobao',
    store_dir: str | Path | None = None,
    root_dir: str | Path | None = None,
) -> CoverageLedger:
    """Open a :class:`CoverageLedger` for *store_id*."""
    resolved = (
        Path(store_dir)
        if store_dir
        else default_store_dir(store_id, root_dir=root_dir)
    )
    if not store_dir and (plat := platform.strip().lower()) in {'tmall', 'pdd'}:
        resolved /= plat
    return CoverageLedger(resolved, store_id=store_id, platform=platform)
