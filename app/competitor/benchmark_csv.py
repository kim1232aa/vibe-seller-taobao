"""CSV inspection, column mapping, wide/long parsing & export for benchmarks."""

from __future__ import annotations

import base64
import binascii
from collections.abc import Mapping, Sequence
import csv
import hashlib
import io
import re
from typing import Any

from app.competitor.benchmark import (
    BenchmarkValidationError,
    build_observation,
    check_platform_cell,
    clean_text,
    normalize_own_source,
    normalize_peer_source,
    normalize_platform,
    parse_flexible_day,
)
from app.taobao_collect.ledger_records import CSV_ENCODINGS, MAX_IMPORT_ITEMS

MAX_CSV_BYTES = 4 * 1024 * 1024

_DATE_HEADER_CANDIDATES = (
    '日期',
    '统计日期',
    '业务日期',
    'date',
    'bizdate',
    'biz_date',
)
_METRIC_HEADER_CANDIDATES = (
    '指标名称',
    '指标名',
    '指标',
    '对标指标',
    'metric',
    'metric_name',
)
_METRIC_ID_CANDIDATES = ('指标id', 'metricid', 'metric_id')
_OWN_HEADER_CANDIDATES = ('本店值', '本店', '自家值', 'own_value', 'own')
_PEER_HEADER_CANDIDATES = (
    '同行基准值',
    '同行值',
    '同行均值',
    '同行优秀值',
    '行业均值',
    'peer_value',
    'peer',
)
_PEER_SOURCE_CANDIDATES = (
    '同行来源',
    '同行基准来源',
    '基准来源',
    'peer_source',
)
_UNIT_CANDIDATES = ('单位', '口径单位', 'unit')
_PLATFORM_CANDIDATES = ('平台', '所属平台', 'platform')
_NOTE_CANDIDATES = ('口径说明', '备注', '说明', 'caliber_note', 'note')


def decode_csv_input(
    *,
    csv_text: str = '',
    csv_base64: str = '',
    csv_bytes: bytes | None = None,
) -> tuple[str, str, str]:
    """Decode text/bytes/base64 into ``(text, encoding_used, sha256)``."""
    raw_bytes: bytes | None = csv_bytes
    if raw_bytes is None and csv_base64.strip():
        try:
            raw_bytes = base64.b64decode(csv_base64.strip(), validate=True)
        except (ValueError, binascii.Error) as exc:
            raise BenchmarkValidationError('CSV Base64 编码无效') from exc
    if raw_bytes is not None:
        if len(raw_bytes) > MAX_CSV_BYTES:
            raise BenchmarkValidationError('CSV 文件超过 4 MiB 上限')
        sha = hashlib.sha256(raw_bytes).hexdigest()[:24]
        for enc in CSV_ENCODINGS:
            try:
                return raw_bytes.decode(enc), enc, sha
            except UnicodeDecodeError:
                continue
        raise BenchmarkValidationError('CSV 仅支持 UTF-8 或 GB18030 编码')

    text = str(csv_text or '')
    encoded = text.encode('utf-8')
    if len(encoded) > MAX_CSV_BYTES:
        raise BenchmarkValidationError('CSV 内容超过 4 MiB 上限')
    if text.startswith('\ufeff'):
        text = text.lstrip('\ufeff')
    return text, 'utf-8', hashlib.sha256(encoded).hexdigest()[:24]


def _sniff_delimiter(text: str) -> str:
    first_line = next((ln for ln in text.splitlines() if ln.strip()), '')
    if '\t' in first_line and first_line.count('\t') >= first_line.count(','):
        return '\t'
    return ','


def _read_csv_rows(text: str) -> tuple[list[str], list[dict[str, str]], str]:
    if not text.strip():
        raise BenchmarkValidationError('CSV 内容为空')
    delim = _sniff_delimiter(text)
    reader = csv.reader(io.StringIO(text, newline=''), delimiter=delim, strict=True)
    try:
        headers = [h.strip() for h in next(reader, [])]
        named = [h for h in headers if h]
        if not named or len(headers) > 200:
            raise BenchmarkValidationError('首行须为表头，最多支持 200 列。')
        if len(named) != len(set(named)):
            raise BenchmarkValidationError('表头存在重名列，请去重后重新映射。')
        rows: list[dict[str, str]] = []
        for raw_row in reader:
            if not any(cell.strip() for cell in raw_row):
                continue
            if len(rows) >= MAX_IMPORT_ITEMS:
                raise BenchmarkValidationError(f'每份 CSV 最多 {MAX_IMPORT_ITEMS} 行，请拆分文件。')
            if len(raw_row) > len(headers):
                raise BenchmarkValidationError(f'第 {reader.line_num} 行列数超出表头，请检查分隔符和引号。')
            rows.append({
                h: raw_row[idx].strip() if idx < len(raw_row) else ''
                for idx, h in enumerate(headers) if h
            })
    except csv.Error as exc:
        raise BenchmarkValidationError(f'第 {reader.line_num} 行 CSV 格式无效。') from exc
    if not rows:
        raise BenchmarkValidationError('CSV 至少需要一行数据。')
    return named, rows, delim


def _pick_header(headers: Sequence[str], candidates: Sequence[str]) -> str:
    lower_map = {h.lower(): h for h in headers}
    for cand in candidates:
        if cand in lower_map:
            return lower_map[cand]
    return ''


def _suggest_wide_pairs(headers: Sequence[str]) -> list[dict[str, str]]:
    own_markers = ('_本店', '(本店)', '（本店）', '_自家', '(自家)')
    peer_markers: list[tuple[str, str]] = [
        ('_同行优秀值', 'peer_excellent'),
        ('(同行优秀值)', 'peer_excellent'),
        ('（同行优秀值）', 'peer_excellent'),
        ('_同行中位值', 'peer_median'),
        ('_行业均值', 'industry_avg'),
        ('(行业均值)', 'industry_avg'),
        ('（行业均值）', 'industry_avg'),
        ('_同行均值', 'peer_avg'),
        ('(同行均值)', 'peer_avg'),
        ('（同行均值）', 'peer_avg'),
        ('_同行基准值', 'custom_comparable'),
        ('_同行', 'custom_comparable'),
        ('(同行)', 'custom_comparable'),
        ('（同行）', 'custom_comparable'),
    ]
    own_by_base: dict[str, str] = {}
    peer_columns: list[tuple[str, str, str]] = []
    for h in headers:
        for mk in own_markers:
            if h.endswith(mk):
                own_by_base.setdefault(h[: -len(mk)].strip(), h)
                break
        for mk, psrc in peer_markers:
            if h.endswith(mk):
                peer_columns.append((h[: -len(mk)].strip(), h, psrc))
                break
    pairs: list[dict[str, str]] = []
    for base, peer_col, psrc in peer_columns:
        if base not in own_by_base or not base:
            continue
        explicit_unit = re.fullmatch(r'(.+)\[([^\[\]]+)\]', base)
        name, unit = explicit_unit.groups() if explicit_unit else (base, '')
        if not unit and any(k in name for k in ('率', '占比', '环比')):
            unit = '%'
        pairs.append({
            'metric_name': name.strip(),
            'own_column': own_by_base[base],
            'peer_column': peer_col,
            'peer_source': psrc,
            'unit': unit,
        })
    return pairs


def suggest_column_mapping(
    headers: Sequence[str], platform: str = 'taobao'
) -> dict[str, Any]:
    """Generate a transparent, user-editable column mapping suggestion."""
    _ = platform
    date_col = _pick_header(headers, _DATE_HEADER_CANDIDATES)
    metric_col = _pick_header(headers, _METRIC_HEADER_CANDIDATES)
    metric_id_col = _pick_header(headers, _METRIC_ID_CANDIDATES)
    own_col = _pick_header(headers, _OWN_HEADER_CANDIDATES)
    peer_col = _pick_header(headers, _PEER_HEADER_CANDIDATES)
    if own_col and own_col == peer_col:
        peer_col = ''
    wide_pairs = _suggest_wide_pairs(headers)
    if wide_pairs and not (metric_col and own_col and peer_col):
        return {
            'layout': 'wide',
            'date_column': date_col,
            'platform_column': _pick_header(headers, _PLATFORM_CANDIDATES),
            'note_column': _pick_header(headers, _NOTE_CANDIDATES),
            'pairs': wide_pairs,
        }
    return {
        'layout': 'long',
        'date_column': date_col,
        'metric_column': metric_col,
        'metric_id_column': metric_id_col,
        'own_value_column': own_col,
        'peer_value_column': peer_col,
        'peer_source_column': _pick_header(headers, _PEER_SOURCE_CANDIDATES),
        'unit_column': _pick_header(headers, _UNIT_CANDIDATES),
        'platform_column': _pick_header(headers, _PLATFORM_CANDIDATES),
        'note_column': _pick_header(headers, _NOTE_CANDIDATES),
    }


def inspect_csv_payload(
    *,
    csv_text: str = '',
    csv_base64: str = '',
    csv_bytes: bytes | None = None,
    platform: str | None = None,
) -> dict[str, Any]:
    """Decode CSV, inspect headers/preview rows, and suggest column mapping."""
    plat = normalize_platform(platform) if platform else 'taobao'
    text, encoding, file_sha = decode_csv_input(
        csv_text=csv_text, csv_base64=csv_base64, csv_bytes=csv_bytes
    )
    headers, rows, delim = _read_csv_rows(text)
    return {
        'encoding': encoding,
        'delimiter': delim,
        'file_sha256': file_sha,
        'headers': headers,
        'row_count': len(rows),
        'preview_rows': rows[:5],
        'suggested_mapping': suggest_column_mapping(headers, plat),
        'notes': [
            '列映射建议仅基于表头字面特征，不代表平台原生导出固定字段；'
            '导入前请核对「本店值列」「同行基准列」「同行来源」和「单位」。'
        ],
    }


def _parse_long_rows(
    *,
    plat: str,
    raw_rows: Sequence[Mapping[str, str]],
    header_set: set[str],
    mapping: Mapping[str, Any],
    date_col: str,
    plat_col: str,
    own_src: str,
    def_peer_src: str,
    def_unit: str,
    def_note: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    metric_col = str(mapping.get('metric_column') or '').strip()
    metric_id_col = str(mapping.get('metric_id_column') or '').strip()
    own_col = str(mapping.get('own_value_column') or '').strip()
    peer_col = str(mapping.get('peer_value_column') or '').strip()
    peer_src_col = str(mapping.get('peer_source_column') or '').strip()
    unit_col = str(mapping.get('unit_column') or '').strip()
    note_col = str(mapping.get('note_column') or '').strip()
    if not own_col or own_col not in header_set:
        raise BenchmarkValidationError('请映射有效的本店值列')
    if not peer_col or peer_col not in header_set:
        raise BenchmarkValidationError('请映射有效的同行基准值列')
    if own_col == peer_col:
        raise BenchmarkValidationError(
            '本店值列与同行基准值列不能是同一列，禁止将本店指标冒作同行基准'
        )
    if not metric_col and not metric_id_col:
        raise BenchmarkValidationError('请映射指标名称列或指标 ID 列')
    assigned = [col for col in (date_col, plat_col, metric_col, metric_id_col, own_col, peer_col, peer_src_col, unit_col, note_col) if col]
    if any(col not in header_set for col in assigned) or len(set(assigned)) != len(assigned):
        raise BenchmarkValidationError('每个字段须映射至表头中不同的实际列。')
    peer_header = {'同行均值': 'peer_avg', '同行优秀值': 'peer_excellent', '行业均值': 'industry_avg', '同行中位值': 'peer_median'}
    fallback_peer = peer_header.get(peer_col, def_peer_src)

    parsed: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    warnings: list[str] = []
    for idx, raw in enumerate(raw_rows, start=1):
        try:
            if plat_col:
                check_platform_cell(raw.get(plat_col, ''), plat)
            biz_date = parse_flexible_day(raw.get(date_col))
            obs = build_observation(
                platform=plat,
                biz_date=biz_date,
                metric_id=raw.get(metric_id_col, '') if metric_id_col else '',
                metric_name=raw.get(metric_col, '') if metric_col else '',
                own_raw=raw.get(own_col),
                peer_raw=raw.get(peer_col),
                own_source=own_src,
                peer_source=normalize_peer_source(
                    raw.get(peer_src_col, '') if peer_src_col else '',
                    default=fallback_peer,
                ),
                unit=(raw.get(unit_col, '') if unit_col else '') or def_unit,
                caliber_note=(
                    (raw.get(note_col, '') if note_col else '') or def_note
                ),
            )
            obs.update(own_column=own_col, peer_column=peer_col, input_row=idx)
            warnings.extend(obs.pop('warnings'))
            parsed.append(obs)
        except (ValueError, BenchmarkValidationError) as exc:
            rejected.append({'index': idx, 'reason': str(exc)})
    return parsed, rejected, warnings


def _parse_wide_rows(
    *,
    plat: str,
    raw_rows: Sequence[Mapping[str, str]],
    header_set: set[str],
    mapping: Mapping[str, Any],
    date_col: str,
    plat_col: str,
    own_src: str,
    def_peer_src: str,
    def_unit: str,
    def_note: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    pairs = mapping.get('pairs')
    if not isinstance(pairs, Sequence) or not pairs:
        raise BenchmarkValidationError(
            '宽表模式至少需要配置 1 对「本店列 / 同行列」映射'
        )
    if len(raw_rows) * len(pairs) > MAX_IMPORT_ITEMS:
        raise BenchmarkValidationError(f'宽表展开后最多支持 {MAX_IMPORT_ITEMS} 条对标记录。')
    note_col = str(mapping.get('note_column') or '').strip()
    meta_columns = [col for col in (date_col, plat_col, note_col) if col]
    if any(col not in header_set for col in meta_columns) or len(set(meta_columns)) != len(meta_columns):
        raise BenchmarkValidationError('日期、平台和口径说明须对应不同的实际列。')
    clean_pairs: list[dict[str, str]] = []
    for p_idx, pair in enumerate(pairs, start=1):
        if not isinstance(pair, Mapping):
            raise BenchmarkValidationError(f'第 {p_idx} 组列映射格式无效')
        own_col = str(pair.get('own_column') or '').strip()
        peer_col = str(pair.get('peer_column') or '').strip()
        m_name = clean_text(pair.get('metric_name'), 128)
        m_id = clean_text(pair.get('metric_id'), 128)
        if own_col not in header_set or peer_col not in header_set:
            raise BenchmarkValidationError(
                f'第 {p_idx} 组映射的列名不在表头中：{own_col!r} / {peer_col!r}'
            )
        if own_col == peer_col or own_col in meta_columns or peer_col in meta_columns:
            raise BenchmarkValidationError(
                f'指标「{m_name or own_col}」的本店、同行与表格元数据不能是同一列。'
            )
        if not m_name and not m_id:
            raise BenchmarkValidationError(f'第 {p_idx} 组映射缺少指标名称')
        clean_pairs.append({
            'metric_name': m_name,
            'metric_id': m_id,
            'own_column': own_col,
            'peer_column': peer_col,
            'peer_source': normalize_peer_source(
                pair.get('peer_source'), default=def_peer_src
            ),
            'unit': clean_text(pair.get('unit'), 32) or def_unit,
        })

    if {pair['own_column'] for pair in clean_pairs} & {pair['peer_column'] for pair in clean_pairs}:
        raise BenchmarkValidationError('用作本店值的列不能再用作同行基准。')
    parsed: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    warnings: list[str] = []
    for idx, raw in enumerate(raw_rows, start=1):
        try:
            if plat_col:
                check_platform_cell(raw.get(plat_col, ''), plat)
            biz_date = parse_flexible_day(raw.get(date_col))
        except (ValueError, BenchmarkValidationError) as exc:
            rejected.append({'index': idx, 'reason': str(exc)})
            continue
        for pair in clean_pairs:
            try:
                obs = build_observation(
                    platform=plat,
                    biz_date=biz_date,
                    metric_id=pair['metric_id'],
                    metric_name=pair['metric_name'],
                    own_raw=raw.get(pair['own_column']),
                    peer_raw=raw.get(pair['peer_column']),
                    own_source=own_src,
                    peer_source=pair['peer_source'],
                    unit=pair['unit'],
                    caliber_note=(raw.get(note_col, '') if note_col else '') or def_note,
                )
                obs.update(own_column=pair['own_column'], peer_column=pair['peer_column'], input_row=idx)
                warnings.extend(obs.pop('warnings'))
                parsed.append(obs)
            except (ValueError, BenchmarkValidationError) as exc:
                rejected.append({
                    'index': idx,
                    'metric': pair['metric_name'] or pair['metric_id'],
                    'reason': str(exc),
                })
    return parsed, rejected, warnings


def parse_csv_import(
    *,
    platform: str,
    layout: str = 'long',
    column_mapping: Mapping[str, Any] | None = None,
    csv_text: str = '',
    csv_base64: str = '',
    csv_bytes: bytes | None = None,
    default_own_source: str = 'merchant_export',
    default_peer_source: str = 'custom_comparable',
    default_unit: str = '',
    caliber_note: str = '',
) -> dict[str, Any]:
    """Parse a CSV file into normalized benchmark observations + rejections."""
    plat = normalize_platform(platform)
    lay = str(layout or 'long').strip().lower()
    if lay not in ('long', 'wide'):
        raise BenchmarkValidationError("layout 只能是 'long' 或 'wide'")
    mapping = dict(column_mapping or {})
    own_src = normalize_own_source(default_own_source)
    def_peer_src = normalize_peer_source(default_peer_source)
    def_unit = clean_text(default_unit, 32)
    def_note = clean_text(caliber_note, 200)

    text, encoding, file_sha = decode_csv_input(
        csv_text=csv_text, csv_base64=csv_base64, csv_bytes=csv_bytes
    )
    headers, raw_rows, delim = _read_csv_rows(text)
    header_set = set(headers)

    date_col = str(mapping.get('date_column') or '').strip()
    if not date_col or date_col not in header_set:
        raise BenchmarkValidationError('请先映射有效的日期列（date_column）')
    plat_col = str(mapping.get('platform_column') or '').strip()
    if plat_col and plat_col not in header_set:
        raise BenchmarkValidationError(f'平台列 {plat_col!r} 不在表头中')

    fn = _parse_long_rows if lay == 'long' else _parse_wide_rows
    parsed_rows, rejected, warnings = fn(
        plat=plat,
        raw_rows=raw_rows,
        header_set=header_set,
        mapping=mapping,
        date_col=date_col,
        plat_col=plat_col,
        own_src=own_src,
        def_peer_src=def_peer_src,
        def_unit=def_unit,
        def_note=def_note,
    )
    return {
        'platform': plat,
        'layout': lay,
        'encoding': encoding,
        'delimiter': delim,
        'file_sha256': file_sha,
        'rows': parsed_rows,
        'rejected': rejected,
        'warnings': list(dict.fromkeys(warnings)),
    }


def parse_rows_import(
    *,
    platform: str,
    rows: Sequence[Mapping[str, Any]],
    default_own_source: str = 'merchant_export',
    default_peer_source: str = 'custom_comparable',
    default_unit: str = '',
    caliber_note: str = '',
) -> dict[str, Any]:
    """Parse structured JSON benchmark rows into normalized observations."""
    plat = normalize_platform(platform)
    if len(rows) > MAX_IMPORT_ITEMS:
        raise BenchmarkValidationError(f'单次最多导入 {MAX_IMPORT_ITEMS} 条')
    own_src = normalize_own_source(default_own_source)
    def_peer_src = normalize_peer_source(default_peer_source)
    def_unit = clean_text(default_unit, 32)
    def_note = clean_text(caliber_note, 200)

    parsed_rows: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    warnings: list[str] = []
    for idx, item in enumerate(rows, start=1):
        try:
            if not isinstance(item, Mapping):
                raise ValueError('记录必须是对象')
            if item.get('platform'):
                check_platform_cell(str(item['platform']), plat)
            biz_date = parse_flexible_day(
                item.get('biz_date') or item.get('bizDate') or item.get('date')
            )
            obs = build_observation(
                platform=plat,
                biz_date=biz_date,
                metric_id=clean_text(
                    item.get('metric_id') or item.get('metricId'), 128
                ),
                metric_name=clean_text(
                    item.get('metric_name') or item.get('metric'), 128
                ),
                own_raw=item.get('own_value'),
                peer_raw=item.get('peer_value'),
                own_source=(
                    normalize_own_source(item.get('own_source'))
                    if item.get('own_source')
                    else own_src
                ),
                peer_source=normalize_peer_source(
                    item.get('peer_source'), default=def_peer_src
                ),
                unit=clean_text(item.get('unit'), 32) or def_unit,
                caliber_note=(
                    clean_text(item.get('caliber_note'), 200) or def_note
                ),
            )
            warnings.extend(obs.pop('warnings'))
            parsed_rows.append(obs)
        except (ValueError, BenchmarkValidationError) as exc:
            rejected.append({'index': idx, 'reason': str(exc)})

    return {
        'platform': plat,
        'layout': 'rows',
        'encoding': 'json',
        'delimiter': '',
        'file_sha256': hashlib.sha256(repr(rows).encode('utf-8')).hexdigest()[:24],
        'rows': parsed_rows,
        'rejected': rejected,
        'warnings': list(dict.fromkeys(warnings)),
    }
