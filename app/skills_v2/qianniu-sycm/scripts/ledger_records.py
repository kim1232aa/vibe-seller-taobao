#!/usr/bin/env python3
"""Record validation, SHA-256 hashing, range math, and CSV helpers."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
import hashlib
import json
import math
import os
from pathlib import Path
import re
import tempfile
from typing import Any
import unicodedata

COLLECTION_DOMAINS: tuple[str, ...] = (
    '经营总览',
    '流量转化',
    '运营推广',
    '商品供给',
    '服务履约',
)
MAX_WINDOW_DAYS = 366
MAX_IMPORT_ITEMS = 5000
MAX_IMPORT_LOG = 100
MAX_EXTRA_BYTES = 2048
MAX_METRIC_ABS = 1e15
CSV_ENCODINGS: tuple[str, ...] = ('utf-8-sig', 'gb18030')

_DAY_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
_STORE_ID_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$')
_CTRL_CHAR_RE = re.compile(r'[\x00-\x1f\x7f]')
_VALID_PERIODS = frozenset({'h', 'd', 'w', 'm', 'y'})


def validate_store_id(store_id: str) -> str:
    """Ensure ``store_id`` is a safe single path segment across platforms."""
    text = str(store_id or '').strip()
    if not _STORE_ID_RE.match(text):
        raise ValueError(f'invalid store_id {text!r}')
    return text


def default_store_dir(
    store_id: str, *, root_dir: Path | str | None = None
) -> Path:
    """Resolve cross-platform ledger directory for a store slug."""
    safe_id = validate_store_id(store_id)
    if root_dir is not None:
        base = Path(root_dir).expanduser().resolve()
    elif env := os.environ.get('QIANNIU_SYCM_LEDGER_DIR', '').strip():
        base = Path(env).expanduser().resolve()
    else:
        base = Path.home() / '.vibe-seller' / 'sycm-ledger'
    return base / safe_id


def parse_day(value: str | date) -> date:
    """Parse a strict ``YYYY-MM-DD`` calendar date."""
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    text = str('' if value is None else value).strip()
    if not _DAY_RE.match(text):
        raise ValueError(f'date must be YYYY-MM-DD: {text or "(empty)"}')
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f'invalid calendar date: {text}') from exc


def fmt_day(value: date) -> str:
    """Format a ``date`` as ``YYYY-MM-DD``."""
    return value.isoformat()


def day_span(start: str | date, end: str | date) -> int:
    """Return inclusive calendar day count between ``start`` and ``end``."""
    return (parse_day(end) - parse_day(start)).days + 1


def normalize_window(
    start: str | date, end: str | date, *, max_days: int = MAX_WINDOW_DAYS
) -> tuple[date, date, int]:
    """Validate an inclusive date window within ``max_days``."""
    s_day, e_day = parse_day(start), parse_day(end)
    if s_day > e_day:
        raise ValueError(f'start {s_day} cannot follow end {e_day}')
    days = (e_day - s_day).days + 1
    if days > max_days:
        raise ValueError(f'window exceeds maximum {max_days} days (got {days})')
    return s_day, e_day, days


def _coerce_range(item: Any) -> tuple[date, date] | None:
    if isinstance(item, Mapping):
        raw_s, raw_e = item.get('start'), item.get('end')
    elif isinstance(item, tuple | list) and len(item) == 2:
        raw_s, raw_e = item
    else:
        return None
    try:
        s_day, e_day = parse_day(raw_s), parse_day(raw_e)
    except ValueError:
        return None
    return (s_day, e_day) if s_day <= e_day else None


def merge_ranges(
    ranges: Iterable[Mapping[str, Any] | tuple[str | date, str | date]],
) -> list[dict[str, str]]:
    """Merge overlapping or adjacent ``{start, end}`` date ranges."""
    parsed = sorted(p for r in ranges if (p := _coerce_range(r)) is not None)
    merged: list[list[date]] = []
    for s_day, e_day in parsed:
        if merged and s_day <= merged[-1][1] + timedelta(days=1):
            merged[-1][1] = max(merged[-1][1], e_day)
        else:
            merged.append([s_day, e_day])
    return [{'start': fmt_day(s), 'end': fmt_day(e)} for s, e in merged]


def coverage_gaps(
    covered_ranges: Iterable[Mapping[str, Any] | tuple[str | date, str | date]],
    start: str | date,
    end: str | date,
) -> list[dict[str, str]]:
    """Compute contiguous uncovered date gaps within ``[start, end]``."""
    w_start, w_end, _ = normalize_window(start, end)
    gaps: list[dict[str, str]] = []
    cursor = w_start
    for r in merge_ranges(covered_ranges):
        cov_s, cov_e = parse_day(r['start']), parse_day(r['end'])
        if cov_e < cursor:
            continue
        if cov_s > w_end:
            break
        if cov_s > cursor:
            gap_end = min(cov_s - timedelta(days=1), w_end)
            gaps.append({'start': fmt_day(cursor), 'end': fmt_day(gap_end)})
        cursor = max(cursor, cov_e + timedelta(days=1))
        if cursor > w_end:
            break
    if cursor <= w_end:
        gaps.append({'start': fmt_day(cursor), 'end': fmt_day(w_end)})
    return gaps


def now_iso() -> str:
    """Return current UTC timestamp formatted with millisecond Z suffix."""
    return (
        datetime
        .now(UTC)
        .isoformat(timespec='milliseconds')
        .replace('+00:00', 'Z')
    )


def atomic_write_json(target: Path, data: Mapping[str, Any]) -> None:
    """Write JSON atomically via sibling temp file + os.replace."""
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, ensure_ascii=False, indent=2) + '\n'
    fd, tmp_name = tempfile.mkstemp(
        dir=str(target.parent), prefix=f'.{target.name}.', suffix='.tmp'
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as fh:
            fh.write(payload)
        os.replace(tmp_path, target)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def read_json_object(path: Path, fallback: dict[str, Any]) -> dict[str, Any]:
    """Read a JSON dict from ``path``, returning ``fallback`` on error."""
    if not path.is_file():
        return dict(fallback)
    try:
        parsed = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError):
        return dict(fallback)
    return parsed if isinstance(parsed, dict) else dict(fallback)


def _norm_text(value: Any, field: str, max_len: int) -> str:
    text = unicodedata.normalize(
        'NFC', '' if value is None else str(value)
    ).strip()
    if not text or len(text) > max_len or _CTRL_CHAR_RE.search(text):
        raise ValueError(f'invalid {field}')
    return text


def _opt_text(
    item: Mapping[str, Any], key: str, max_len: int, default: str = ''
) -> str:
    raw = item.get(key)
    return (
        default
        if raw is None or not str(raw).strip()
        else _norm_text(raw, key, max_len)
    )


def _norm_num(value: Any, field: str) -> int | float:
    if (
        isinstance(value, bool)
        or not isinstance(value, int | float)
        or not math.isfinite(value)
        or abs(value) > MAX_METRIC_ABS
    ):
        raise ValueError(f'{field} must be a finite number')
    return value


def _norm_extra(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise ValueError('extra must be an object')
    raw = json.dumps(value, ensure_ascii=False, separators=(',', ':'))
    if len(raw.encode('utf-8')) > MAX_EXTRA_BYTES:
        raise ValueError(f'extra exceeds {MAX_EXTRA_BYTES} UTF-8 bytes')
    return dict(value)


def compute_record_hash(
    *,
    platform: str,
    domain: str,
    product_id: str,
    biz_date: str,
    period: str,
    metric_id: str,
    metric: str = '',
    value: int | float | None = None,
    values: Mapping[str, int | float] | None = None,
) -> str:
    """Compute a deterministic 32-char SHA-256 hex digest for deduplication."""
    if values is not None:
        items = sorted(values.items(), key=lambda kv: kv[0])
        keys_part: Any = [k for k, _ in items]
        vals_part: Any = [v for _, v in items]
    else:
        keys_part, vals_part = metric, value
    parts = [
        platform,
        domain,
        product_id,
        biz_date,
        period,
        metric_id,
        keys_part,
        vals_part,
    ]
    blob = json.dumps(parts, ensure_ascii=False, separators=(',', ':'))
    return hashlib.sha256(blob.encode('utf-8')).hexdigest()[:32]


def normalize_record(
    item: Any,
    *,
    store_id: str,
    platform: str,
    domain: str,
    default_period: str,
    imported_at: str,
    batch_id: str,
) -> dict[str, Any]:
    """Validate and normalize a single-metric or multi-metric record."""
    if not isinstance(item, Mapping):
        raise ValueError('record must be a JSON object')
    raw_date = item['bizDate'] if 'bizDate' in item else item.get('date')
    biz_date = fmt_day(parse_day(raw_date))

    metric, value, values = '', None, None
    raw_values = item.get('values')
    if raw_values is not None:
        if not isinstance(raw_values, Mapping) or not raw_values:
            raise ValueError('values must be a non-empty object')
        if len(raw_values) > 200:
            raise ValueError('values cannot exceed 200 metrics')
        if item.get('metric') is not None and str(item.get('metric')).strip():
            raise ValueError('metric and values are mutually exclusive')
        values = {
            (k := _norm_text(rk, 'values metric', 128)): _norm_num(
                rv, f'values[{k!r}]'
            )
            for rk, rv in raw_values.items()
        }
    else:
        metric = _norm_text(item.get('metric'), 'metric', 128)
        value = _norm_num(item.get('value'), 'value')

    product_id = _opt_text(item, 'productId', 64)
    metric_id = _opt_text(item, 'metricId', 128)
    period = _opt_text(item, 'period', 8, default=default_period)
    if period not in _VALID_PERIODS:
        raise ValueError(f'invalid period {period!r}')
    extra = _norm_extra(item.get('extra'))
    digest = compute_record_hash(
        platform=platform,
        domain=domain,
        product_id=product_id,
        biz_date=biz_date,
        period=period,
        metric_id=metric_id,
        metric=metric,
        value=value,
        values=values,
    )
    return {
        'storeId': store_id,
        'platform': platform,
        'domain': domain,
        'metric': metric,
        'value': value,
        'values': values,
        'metricId': metric_id,
        'bizDate': biz_date,
        'period': period,
        'productId': product_id,
        'extra': extra,
        'hash': digest,
        'importedAt': imported_at,
        'batchId': batch_id,
    }


def write_csv_rows(
    writer: Any, records: Sequence[Mapping[str, Any]], layout: str
) -> int:
    """Write normalized records to ``csv.writer`` in wide or long layout."""
    if layout == 'long':
        writer.writerow([
            '日期',
            '平台',
            '采集域',
            '商品ID',
            '指标',
            '数值',
            '指标ID',
            '周期',
        ])
        written = 0
        for rec in records:
            base = [
                rec.get(k, '')
                for k in ('bizDate', 'platform', 'domain', 'productId')
            ]
            tail = [rec.get('metricId', ''), rec.get('period', '')]
            vals = rec.get('values')
            pairs = (
                sorted(vals.items())
                if isinstance(vals, Mapping)
                else [(rec.get('metric', ''), rec.get('value', ''))]
            )
            for name, val in pairs:
                writer.writerow([*base, name, val, *tail])
                written += 1
        return written

    metric_cols: list[str] = []
    seen: set[str] = set()
    grouped: dict[tuple[str, ...], dict[str, Any]] = {}
    for rec in records:
        key = tuple(
            str(rec.get(k) or '')
            for k in ('bizDate', 'platform', 'domain', 'productId')
        )
        bucket = grouped.setdefault(key, {})
        vals = rec.get('values')
        pairs = (
            vals.items()
            if isinstance(vals, Mapping)
            else [(str(rec.get('metric') or ''), rec.get('value'))]
        )
        for col, val in pairs:
            if col:
                if col not in seen:
                    seen.add(col)
                    metric_cols.append(col)
                bucket[col] = val
    writer.writerow(['日期', '平台', '采集域', '商品ID', *metric_cols])
    for key in sorted(grouped):
        writer.writerow([*key, *(grouped[key].get(c, '') for c in metric_cols)])
    return len(grouped)
