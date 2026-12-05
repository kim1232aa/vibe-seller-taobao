"""Local persistent store for domestic store operating benchmark records.

Stores records per ``(store_id, platform)`` under
``<DATA_DIR>/competitor/benchmarks/<store_id>/<platform>/`` using atomic JSON
writes, SHA-256 re-import detection, and explicit conflict/overwrite control.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import json
from pathlib import Path
import threading
from typing import Any
from uuid import uuid4

from app.competitor.benchmark import (
    PEER_SOURCE_LABELS,
    benchmark_catalog,
    clean_text,
    normalize_platform,
)
from app.taobao_collect.ledger_records import (
    MAX_IMPORT_LOG,
    atomic_write_json,
    fmt_day,
    now_iso,
    parse_day,
    validate_store_id,
)


def default_benchmark_root() -> Path:
    """Return ``<DATA_DIR>/competitor/benchmarks`` lazily."""
    from app.config import DATA_DIR  # noqa: PLC0415

    return DATA_DIR / 'competitor' / 'benchmarks'


class BenchmarkStore:
    """Per-store, per-platform benchmark record store with batch audit log."""

    def __init__(self, root: Path | None = None) -> None:
        self.root = Path(root) if root is not None else default_benchmark_root()
        self._lock = threading.Lock()

    def _scope_dir(self, store_id: str, platform: str) -> Path:
        safe_store = validate_store_id(store_id)
        plat = normalize_platform(platform)
        return self.root / safe_store / plat

    def _records_path(self, store_id: str, platform: str) -> Path:
        return self._scope_dir(store_id, platform) / 'records.json'

    def _load_unlocked(
        self, store_id: str, platform: str
    ) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
        path = self._records_path(store_id, platform)
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
        except FileNotFoundError:
            return {}, []
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise ValueError('本地对标台账文件损坏，请检查文件。') from exc
        if not isinstance(data, dict) or not isinstance(data.get('records'), dict):
            raise ValueError('本地对标台账格式无效。')
        return data['records'], data.get('batches', [])

    def import_parsed(
        self,
        *,
        store_id: str,
        platform: str,
        parsed: Mapping[str, Any],
        on_duplicate: str = 'skip',
        imported_by: str = '',
        source_name: str = '',
    ) -> dict[str, Any]:
        """Persist parsed observations with explicit dedupe, conflict & reimport."""
        mode = str(on_duplicate or 'skip').strip().lower()
        if mode not in ('skip', 'overwrite'):
            raise ValueError("on_duplicate 只能是 'skip' 或 'overwrite'")
        plat = normalize_platform(platform)
        safe_store = validate_store_id(store_id)
        rows: Sequence[Mapping[str, Any]] = parsed.get('rows') or ()
        rejected: list[dict[str, Any]] = list(parsed.get('rejected') or ())
        warnings: list[str] = list(parsed.get('warnings') or ())
        file_sha = str(parsed.get('file_sha256') or '')

        with self._lock:
            existing, batches = self._load_unlocked(safe_store, plat)
            reimport_detected = bool(
                file_sha
                and any(b.get('file_sha256') == file_sha for b in batches)
            )

            now = now_iso()
            batch_id = 'bm_' + uuid4().hex

            seen_in_batch: dict[str, dict[str, Any]] = {}
            imported_count = 0
            updated_count = 0
            unchanged_duplicates = 0
            conflicts: list[dict[str, Any]] = []

            for idx, item in enumerate(rows, start=1):
                rec = dict(item)
                rec['store_id'] = safe_store
                rec['batch_id'] = batch_id
                rec['imported_at'] = now
                rec['source_name'] = clean_text(source_name)
                rec['file_sha256'] = file_sha
                idx = rec.get('input_row', idx)
                rid = str(rec['record_id'])

                # 1) Intra-batch duplicate/conflict check
                prior_in_batch = seen_in_batch.get(rid)
                if prior_in_batch is not None:
                    if prior_in_batch['content_hash'] == rec['content_hash']:
                        unchanged_duplicates += 1
                        continue
                    conflicts.append({
                        'index': idx,
                        'kind': 'intra_batch_conflict',
                        'biz_date': rec['biz_date'],
                        'metric_name': rec['metric_name'],
                        'peer_source': rec['peer_source'],
                        'reason': '同一文件内存在同日期/同指标/同来源但数值或单位冲突的重复行',
                    })
                    continue

                seen_in_batch[rid] = rec

                # 2) Existing storage duplicate/conflict check
                old = existing.get(rid)
                if old is not None:
                    if old.get('content_hash') == rec['content_hash']:
                        unchanged_duplicates += 1
                        continue
                    if mode == 'skip':
                        conflicts.append({
                            'index': idx,
                            'kind': 'existing_conflict',
                            'biz_date': rec['biz_date'],
                            'metric_name': rec['metric_name'],
                            'peer_source': rec['peer_source'],
                            'existing_own': old.get('own_value'),
                            'existing_peer': old.get('peer_value'),
                            'new_own': rec.get('own_value'),
                            'new_peer': rec.get('peer_value'),
                            'reason': '本地已存在同日同指标同来源但数值不同；当前策略为跳过已有，如需更新请改选「重导覆盖」',
                        })
                        continue
                    existing[rid] = rec
                    updated_count += 1
                else:
                    existing[rid] = rec
                    imported_count += 1

            missing_count = sum(
                1
                for r in seen_in_batch.values()
                if str(r.get('status', '')).startswith('missing_')
            )
            zero_denom_count = sum(
                1
                for r in seen_in_batch.values()
                if r.get('status') == 'zero_denominator'
            )

            batch_entry = {
                'batch_id': batch_id,
                'imported_at': now,
                'imported_by': imported_by,
                'store_id': safe_store,
                'platform': plat,
                'layout': str(parsed.get('layout') or 'long'),
                'source_name': str(source_name or '')[:160],
                'file_sha256': file_sha,
                'on_duplicate': mode,
                'reimport_detected': reimport_detected,
                'imported': imported_count,
                'updated': updated_count,
                'unchanged_duplicates': unchanged_duplicates,
                'conflicts': len(conflicts),
                'rejected': len(rejected),
                'missing_count': missing_count,
                'zero_denominator_count': zero_denom_count,
            }
            if rows:
                atomic_write_json(
                    self._records_path(safe_store, plat),
                    {
                        'version': 1,
                        'updatedAt': now,
                        'records': existing,
                        'batches': [batch_entry, *batches][:MAX_IMPORT_LOG],
                    },
                )

        if reimport_detected:
            warnings.append('检测到与历史批次相同的文件指纹（重导文件），已按去重策略处理')
        if unchanged_duplicates:
            warnings.append(f'已跳过 {unchanged_duplicates} 条完全重复的记录')

        return {
            'ok': True,
            'batch_id': batch_id,
            'store_id': safe_store,
            'platform': plat,
            'reimport_detected': reimport_detected,
            'on_duplicate': mode,
            'imported': imported_count,
            'updated': updated_count,
            'unchanged_duplicates': unchanged_duplicates,
            'conflicts': conflicts,
            'rejected': rejected,
            'warnings': list(dict.fromkeys(warnings)),
            'missing_count': missing_count,
            'zero_denominator_count': zero_denom_count,
        }

    def query(
        self,
        *,
        store_id: str,
        platform: str,
        biz_date: str | None = None,
        start: str | None = None,
        end: str | None = None,
        peer_source: str | None = None,
        status: str | None = None,
        q: str | None = None,
        limit: int = 200,
    ) -> dict[str, Any]:
        """Query persisted benchmark records & compute verified summary."""
        safe_store = validate_store_id(store_id)
        plat = normalize_platform(platform)
        if biz_date:
            exact_day = fmt_day(parse_day(biz_date))
            s_day = e_day = exact_day
        elif start or end:
            if not (start and end):
                raise ValueError('start 与 end 必须同时提供')
            s_day = fmt_day(parse_day(start))
            e_day = fmt_day(parse_day(end))
            if s_day > e_day:
                raise ValueError('开始日期不能晚于结束日期')
        else:
            s_day = e_day = ''

        want_peer = str(peer_source or '').strip()
        want_status = str(status or '').strip()
        needle = str(q or '').strip().lower()
        max_limit = min(max(int(limit), 1), 5000)

        with self._lock:
            existing, batches = self._load_unlocked(safe_store, plat)
            all_rows = list(existing.values())

        filtered: list[dict[str, Any]] = []
        for rec in all_rows:
            day = str(rec.get('biz_date') or '')
            if s_day and (day < s_day or day > e_day):
                continue
            if want_peer and rec.get('peer_source') != want_peer:
                continue
            if want_status and rec.get('status') != want_status:
                continue
            if needle:
                hay = ' '.join((
                    str(rec.get('metric_id') or ''),
                    str(rec.get('metric_name') or ''),
                    str(rec.get('caliber_note') or ''),
                    str(rec.get('peer_source_label') or ''),
                )).lower()
                if needle not in hay:
                    continue
            filtered.append(rec)

        filtered.sort(
            key=lambda r: (
                str(r.get('biz_date') or ''),
                str(r.get('metric_name') or ''),
                str(r.get('peer_source') or ''),
            ),
            reverse=True,
        )

        # Compute summary across *filtered* rows
        dates = [str(r['biz_date']) for r in filtered if r.get('biz_date')]
        units_by_metric: dict[str, set[str]] = {}
        peer_counts: dict[str, int] = {}
        units_set: set[str] = set()
        above = below = equal = 0
        for r in filtered:
            mkey = str(r.get('metric_name') or r.get('metric_key') or '')
            unit = str(r.get('unit') or '')
            if unit:
                units_set.add(unit)
                units_by_metric.setdefault(mkey, set()).add(unit)
            ps = str(r.get('peer_source') or '')
            if ps:
                peer_counts[ps] = peer_counts.get(ps, 0) + 1
            diff = r.get('abs_diff')
            if isinstance(diff, int | float):
                if diff > 0:
                    above += 1
                elif diff < 0:
                    below += 1
                else:
                    equal += 1

        unit_warnings = [
            f'指标「{m}」存在多种单位（{", ".join(sorted(u))}），请确认口径一致'
            for m, u in sorted(units_by_metric.items())
            if len(u) > 1
        ]
        summary = {
            'total_rows': len(filtered),
            'comparable_count': sum(
                1 for r in filtered if r.get('status') == 'comparable'
            ),
            'zero_denominator_count': sum(
                1 for r in filtered if r.get('status') == 'zero_denominator'
            ),
            'missing_own_count': sum(
                1 for r in filtered if r.get('status') == 'missing_own'
            ),
            'missing_peer_count': sum(
                1 for r in filtered if r.get('status') == 'missing_peer'
            ),
            'missing_both_count': sum(
                1 for r in filtered if r.get('status') == 'missing_both'
            ),
            'above_peer_count': above,
            'below_peer_count': below,
            'equal_peer_count': equal,
            'catalog_matched_count': sum(
                1 for r in filtered if r.get('catalog_matched')
            ),
            'custom_metric_count': sum(
                1 for r in filtered if not r.get('catalog_matched')
            ),
            'date_range': (
                {'start': min(dates), 'end': max(dates)} if dates else None
            ),
            'peer_sources': [
                {
                    'source': k,
                    'label': PEER_SOURCE_LABELS.get(k, k),
                    'count': v,
                }
                for k, v in sorted(peer_counts.items())
            ],
            'units': sorted(units_set),
            'unit_warnings': unit_warnings,
        }

        cat_meta = benchmark_catalog(plat, limit=1)
        platform_info = {
            k: cat_meta[k]
            for k in (
                'platform',
                'label',
                'has_catalog',
                'custom_columns_only',
                'auto_peer_available',
                'catalog_count',
                'overview_count',
                'traffic_count',
                'notes',
            )
        }
        returned = filtered[:max_limit]
        return {
            'store_id': safe_store,
            'platform': plat,
            'platform_info': platform_info,
            'summary': summary,
            'total': len(filtered),
            'returned': len(returned),
            'truncated': len(filtered) > len(returned),
            'records': returned,
            'batches': batches[:20],
        }
