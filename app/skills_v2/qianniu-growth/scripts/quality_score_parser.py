#!/usr/bin/env python3
"""Parse Qianniu SellManage on_sale text, classify scores, and sync ledgers.

Capabilities:
  - Parse `myseller.taobao.com/home.htm/SellManage/on_sale` body innerText
    into structured item records (item_id, title, base_score, fuyou_score,
    optional price/sales).
  - Classify quality scores:
      * fuyou_score == 67 -> `missing_video` (route to video carousel + CDP)
      * base_score < 100  -> `base_incomplete` (route to required attributes)
      * fuyou_score is None -> `not_covered` (new/low-traffic item, skip)
      * base == 100 and fuyou == 100 -> `healthy`
  - Diff two snapshots (48h post-edit regression check).
  - Read, write, upsert, and convert ledger files in CSV or Markdown table
    format (CSV supports UTF-8 and Taobao GB18030).

Usage
-----
  quality_score_parser.py parse RAW_TEXT.txt [--out-json S.json]
      [--out-csv L.csv] [--out-md L.md]
  quality_score_parser.py diff BEFORE.json AFTER.json [--json]
  quality_score_parser.py ledger-convert IN.csv --out OUT.md
  quality_score_parser.py ledger-upsert LEDGER.md --item-id 100000000001
      --status done --new-title "..."
"""

from __future__ import annotations

import argparse
import csv
from datetime import UTC, datetime
import json
from pathlib import Path
import re
import sys
from typing import Any

FUYOU_MISSING_VIDEO_SCORE = 67
FULL_SCORE = 100

LEDGER_COLUMNS: tuple[str, ...] = (
    'item_id',
    'old_title',
    'new_title',
    'guide_title',
    'base_score',
    'fuyou_score',
    'issues',
    'attr_updates',
    'video_status',
    'status',
    'updated_at',
)

_HEADER_ALIASES: dict[str, str] = {
    'item_id': 'item_id',
    '商品id': 'item_id',
    '宝贝id': 'item_id',
    'old_title': 'old_title',
    '旧标题': 'old_title',
    '标题': 'old_title',
    '原标题': 'old_title',
    'new_title': 'new_title',
    '新标题': 'new_title',
    'guide_title': 'guide_title',
    '导购标题': 'guide_title',
    'base_score': 'base_score',
    '基础分': 'base_score',
    'fuyou_score': 'fuyou_score',
    '扶优分': 'fuyou_score',
    'issues': 'issues',
    '问题标记': 'issues',
    '问题': 'issues',
    'attr_updates': 'attr_updates',
    '属性补全项': 'attr_updates',
    '属性补全': 'attr_updates',
    'video_status': 'video_status',
    '视频状态': 'video_status',
    'status': 'status',
    '状态': 'status',
    'updated_at': 'updated_at',
    '完成时间': 'updated_at',
    '更新时间': 'updated_at',
    '时间': 'updated_at',
}

_ID_RE = re.compile(r'ID\s*[:：]\s*(\d{10,})')
_BASE_RE = re.compile(r'基础分\s*[:：]?\s*(\d+)\s*分?')
_FUYOU_RE = re.compile(r'扶优分\s*[:：]?\s*(—|--|-|未覆盖|\d+)\s*分?')
_PRICE_RE = re.compile(r'[¥￥]\s*([\d,]+(?:\.\d+)?)')
_SALES_30D_RE = re.compile(r'(?:30日销量?|月销)\s*[:：]?\s*(\d+)')
_TOTAL_SALES_RE = re.compile(r'累计销量\s*[:：]?\s*(\d+)')
_SKIP_TITLE_RE = re.compile(
    r'^(?:ID\s*[:：]|基础分|扶优分|编辑|立即优化|删除|下架|出售中|编码|'
    r'[¥￥]\s*\d|库存|30日|累计销量|商品质量分|\d+$)'
)


def _extract_title_before(segment_before: str) -> str:
    """Extract the most plausible title line right before an `ID:` token."""
    lines = [ln.strip() for ln in segment_before.splitlines() if ln.strip()]
    for line in reversed(lines[-4:]):
        if _SKIP_TITLE_RE.search(line):
            continue
        if len(line) >= 2:
            return line
    return ''


def _parse_int_or_none(raw: str | None) -> int | None:
    if raw is None:
        return None
    val = str(raw).strip()
    if not val or val in ('—', '-', '--', 'nc', '未覆盖'):
        return None
    try:
        return int(val)
    except ValueError:
        return None


def parse_sell_manage_text(text: str) -> list[dict[str, Any]]:
    """Parse Qianniu SellManage on_sale innerText into structured records."""
    matches = list(_ID_RE.finditer(text or ''))
    by_id: dict[str, dict[str, Any]] = {}
    order: list[str] = []

    for idx, match in enumerate(matches):
        item_id = match.group(1)
        prev_end = matches[idx - 1].end() if idx > 0 else 0
        next_start = (
            matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
        )

        before_chunk = text[prev_end : match.start()]
        after_chunk = text[match.end() : min(next_start, match.end() + 500)]

        base_m = _BASE_RE.search(after_chunk)
        fuyou_m = _FUYOU_RE.search(after_chunk)
        price_m = _PRICE_RE.search(after_chunk)
        s30_m = _SALES_30D_RE.search(after_chunk)
        stotal_m = _TOTAL_SALES_RE.search(after_chunk)

        base_score = int(base_m.group(1)) if base_m else None
        if fuyou_m:
            raw_fy = fuyou_m.group(1)
            fuyou_score = _parse_int_or_none(raw_fy)
            fuyou_raw = 'nc' if fuyou_score is None else str(fuyou_score)
        else:
            fuyou_score = None
            fuyou_raw = ''

        record: dict[str, Any] = {
            'item_id': item_id,
            'title': _extract_title_before(before_chunk),
            'base_score': base_score,
            'fuyou_score': fuyou_score,
            'fuyou_raw': fuyou_raw,
            'price': price_m.group(1) if price_m else '',
            'sales_30d': int(s30_m.group(1)) if s30_m else None,
            'total_sales': int(stotal_m.group(1)) if stotal_m else None,
        }
        if item_id not in by_id:
            order.append(item_id)
            by_id[item_id] = record
        else:
            existing = by_id[item_id]
            for key, val in record.items():
                if val not in (None, ''):
                    existing[key] = val

    return [by_id[i] for i in order]


def classify_quality_item(item: dict[str, Any]) -> dict[str, Any]:
    """Classify a single parsed quality-score item."""
    base = _parse_int_or_none(item.get('base_score'))
    fuyou = _parse_int_or_none(item.get('fuyou_score'))
    fuyou_raw = str(item.get('fuyou_raw', '')).strip().lower()

    issues: list[str] = []
    actions: list[str] = []

    if base is not None and base < FULL_SCORE:
        issues.append('base_incomplete')
        actions.append('fill required attributes / inspect main image')

    missing_video = fuyou == FUYOU_MISSING_VIDEO_SCORE
    not_covered = fuyou is None and fuyou_raw in ('nc', '', '—', '-', '未覆盖')

    if missing_video:
        issues.append('missing_video')
        actions.append('generate 1080x1080 carousel video and bind via CDP')
    elif fuyou is not None and fuyou < FULL_SCORE:
        issues.append('fuyou_improvable')
        actions.append('check edit-page optimization suggestions panel')
    elif not_covered:
        issues.append('not_covered')
        actions.append('new or low-traffic item; wait for score coverage')

    if not issues and base == FULL_SCORE and fuyou == FULL_SCORE:
        status = 'healthy'
        priority = 'P3'
        actions.append('scores at 100/100; focus on title/GEO/content')
    elif 'base_incomplete' in issues:
        status = 'base_incomplete'
        priority = 'P0'
    elif missing_video:
        status = 'missing_video'
        priority = 'P1'
    elif 'fuyou_improvable' in issues:
        status = 'fuyou_improvable'
        priority = 'P2'
    else:
        status = 'not_covered'
        priority = 'P3'

    enriched = dict(item)
    enriched['base_score'] = base
    enriched['fuyou_score'] = fuyou
    enriched['missing_video'] = missing_video
    enriched['status'] = status
    enriched['priority'] = priority
    enriched['issues'] = issues
    enriched['recommended_action'] = '; '.join(actions)
    return enriched


def classify_items(items: list[dict[str, Any]]) -> dict[str, Any]:
    """Classify a list of parsed items and compute aggregate counts."""
    classified = [classify_quality_item(item) for item in items]
    summary = {
        'total': len(classified),
        'healthy': sum(1 for r in classified if r['status'] == 'healthy'),
        'base_incomplete': sum(
            1 for r in classified if 'base_incomplete' in r['issues']
        ),
        'missing_video': sum(1 for r in classified if r['missing_video']),
        'fuyou_improvable': sum(
            1 for r in classified if 'fuyou_improvable' in r['issues']
        ),
        'not_covered': sum(
            1 for r in classified if 'not_covered' in r['issues']
        ),
    }
    return {'summary': summary, 'items': classified}


def diff_snapshots(
    before: list[dict[str, Any]], after: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Compute score changes between two audit snapshots (e.g. 48h check)."""
    prev_map = {str(r['item_id']): r for r in before}
    curr_map = {str(r['item_id']): r for r in after}
    changes: list[dict[str, Any]] = []

    for item_id in sorted(set(prev_map) | set(curr_map)):
        old = prev_map.get(item_id)
        new = curr_map.get(item_id)
        if old is None:
            changes.append({
                'item_id': item_id,
                'change': 'added',
                'after': new,
            })
            continue
        if new is None:
            changes.append({
                'item_id': item_id,
                'change': 'removed',
                'before': old,
            })
            continue
        ob = _parse_int_or_none(old.get('base_score'))
        nb = _parse_int_or_none(new.get('base_score'))
        of = _parse_int_or_none(old.get('fuyou_score'))
        nf = _parse_int_or_none(new.get('fuyou_score'))
        if ob != nb or of != nf:
            base_delta = nb - ob if ob is not None and nb is not None else None
            fuyou_delta = nf - of if of is not None and nf is not None else None
            regressed = (base_delta is not None and base_delta < 0) or (
                fuyou_delta is not None and fuyou_delta < 0
            )
            changes.append({
                'item_id': item_id,
                'change': 'regressed' if regressed else 'changed',
                'base_before': ob,
                'base_after': nb,
                'base_delta': base_delta,
                'fuyou_before': of,
                'fuyou_after': nf,
                'fuyou_delta': fuyou_delta,
            })
    return changes


def _normalise_row(raw: dict[str, Any]) -> dict[str, str]:
    out = {col: '' for col in LEDGER_COLUMNS}
    for key, val in raw.items():
        canon = _HEADER_ALIASES.get(key.strip().lower(), key.strip())
        if canon not in out:
            continue
        if val is None:
            out[canon] = ''
        elif isinstance(val, list):
            out[canon] = ','.join(str(x) for x in val)
        else:
            out[canon] = str(val).strip()
    return out


def items_to_ledger_rows(items: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Convert classified quality-score items into canonical ledger rows."""
    now = datetime.now(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')
    rows: list[dict[str, str]] = []
    for item in items:
        cls = classify_quality_item(item)
        fy = (
            'nc'
            if cls['fuyou_score'] is None and 'not_covered' in cls['issues']
            else ('' if cls['fuyou_score'] is None else str(cls['fuyou_score']))
        )
        rows.append(
            _normalise_row({
                'item_id': cls['item_id'],
                'old_title': cls.get('title', ''),
                'new_title': '',
                'guide_title': '',
                'base_score': ''
                if cls['base_score'] is None
                else str(cls['base_score']),
                'fuyou_score': fy,
                'issues': ','.join(cls['issues']),
                'attr_updates': '',
                'video_status': 'missing' if cls['missing_video'] else '',
                'status': 'done' if cls['status'] == 'healthy' else 'pending',
                'updated_at': now,
            })
        )
    return rows


def read_ledger_csv(path: str | Path) -> list[dict[str, str]]:
    """Read a ledger CSV (UTF-8 or Taobao GB18030)."""
    p = Path(path)
    last_err: UnicodeDecodeError | None = None
    for enc in ('utf-8-sig', 'gb18030'):
        try:
            with p.open(encoding=enc, newline='') as fh:
                reader = csv.DictReader(fh)
                return [_normalise_row(r) for r in reader if any(r.values())]
        except UnicodeDecodeError as exc:
            last_err = exc
    raise UnicodeDecodeError(
        'gb18030',
        b'',
        0,
        1,
        f'could not decode {p} as UTF-8 or GB18030: {last_err}',
    )


def write_ledger_csv(
    path: str | Path, rows: list[dict[str, Any]]
) -> list[dict[str, str]]:
    """Write canonical ledger rows to UTF-8 CSV."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    norm_rows = [_normalise_row(r) for r in rows]
    with p.open('w', encoding='utf-8', newline='') as fh:
        writer = csv.DictWriter(
            fh, fieldnames=LEDGER_COLUMNS, lineterminator='\n'
        )
        writer.writeheader()
        writer.writerows(norm_rows)
    return norm_rows


def _split_md_row(line: str) -> list[str]:
    """Split a GFM pipe row while honouring escaped ``\\|`` cells."""
    body = line.strip()
    if body.startswith('|'):
        body = body[1:]
    if body.endswith('|') and not body.endswith(r'\|'):
        body = body[:-1]
    cells: list[str] = []
    buf: list[str] = []
    idx = 0
    while idx < len(body):
        if body[idx] == '\\' and idx + 1 < len(body) and body[idx + 1] == '|':
            buf.append('|')
            idx += 2
            continue
        if body[idx] == '|':
            cells.append(''.join(buf).strip())
            buf = []
            idx += 1
            continue
        buf.append(body[idx])
        idx += 1
    cells.append(''.join(buf).strip())
    return cells


def _escape_md_cell(val: str) -> str:
    return val.replace('\n', ' ').replace('|', r'\|')


def read_ledger_md(path: str | Path) -> list[dict[str, str]]:
    """Read a Markdown pipe-table ledger into canonical row dicts."""
    lines = Path(path).read_text(encoding='utf-8').splitlines()
    headers: list[str] | None = None
    rows: list[dict[str, str]] = []
    for line in lines:
        stripped = line.strip()
        if not stripped.startswith('|'):
            continue
        cells = _split_md_row(stripped)
        if not ''.join(cells).strip('-: '):
            continue
        if headers is None:
            headers = cells
            continue
        raw = {
            headers[i]: cells[i] if i < len(cells) else ''
            for i in range(len(headers))
        }
        rows.append(_normalise_row(raw))
    return rows


def write_ledger_md(
    path: str | Path,
    rows: list[dict[str, Any]],
    *,
    title: str = '商品质量分与优化台账',
) -> list[dict[str, str]]:
    """Write canonical ledger rows to a GFM Markdown table."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    norm_rows = [_normalise_row(r) for r in rows]
    out_lines = [
        f'# {title}',
        '',
        '| ' + ' | '.join(LEDGER_COLUMNS) + ' |',
        '| ' + ' | '.join('---' for _ in LEDGER_COLUMNS) + ' |',
    ]
    for row in norm_rows:
        out_lines.append(
            '| '
            + ' | '.join(_escape_md_cell(row[c]) for c in LEDGER_COLUMNS)
            + ' |'
        )
    out_lines.append('')
    p.write_text('\n'.join(out_lines), encoding='utf-8')
    return norm_rows


def read_ledger(path: str | Path) -> list[dict[str, str]]:
    """Dispatch ledger read by extension (.csv or .md)."""
    p = Path(path)
    if p.suffix.lower() == '.md':
        return read_ledger_md(p)
    return read_ledger_csv(p)


def write_ledger(
    path: str | Path, rows: list[dict[str, Any]]
) -> list[dict[str, str]]:
    """Dispatch ledger write by extension (.csv or .md)."""
    p = Path(path)
    if p.suffix.lower() == '.md':
        return write_ledger_md(p, rows)
    return write_ledger_csv(p, rows)


def upsert_ledger_row(
    rows: list[dict[str, str]], patch: dict[str, Any]
) -> list[dict[str, str]]:
    """Update an existing item_id row in place or append a new row."""
    item_id = str(patch.get('item_id', '')).strip()
    if not item_id:
        raise ValueError('patch must include a non-empty item_id')
    norm_patch = _normalise_row(patch)
    if not norm_patch['updated_at']:
        norm_patch['updated_at'] = datetime.now(UTC).strftime(
            '%Y-%m-%dT%H:%M:%SZ'
        )
    result = [dict(r) for r in rows]
    for row in result:
        if row.get('item_id') == item_id:
            for col in LEDGER_COLUMNS:
                if norm_patch[col]:
                    row[col] = norm_patch[col]
            return result
    result.append(norm_patch)
    return result


def _cmd_parse(args: argparse.Namespace) -> int:
    text = (
        sys.stdin.read()
        if args.file == '-'
        else Path(args.file).read_text(encoding='utf-8')
    )
    parsed = parse_sell_manage_text(text)
    report = classify_items(parsed)
    if args.out_json:
        Path(args.out_json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out_json).write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + '\n',
            encoding='utf-8',
        )
    if args.out_csv:
        write_ledger_csv(args.out_csv, items_to_ledger_rows(report['items']))
    if args.out_md:
        write_ledger_md(args.out_md, items_to_ledger_rows(report['items']))

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        s = report['summary']
        print(
            f'parsed {s["total"]} items: healthy={s["healthy"]}, '
            f'base_incomplete={s["base_incomplete"]}, '
            f'missing_video={s["missing_video"]}, '
            f'fuyou_improvable={s["fuyou_improvable"]}, '
            f'not_covered={s["not_covered"]}'
        )
        for item in report['items']:
            fy = (
                'nc'
                if item['fuyou_score'] is None
                else str(item['fuyou_score'])
            )
            print(
                f'  [{item["priority"]}:{item["status"]}] {item["item_id"]} '
                f'base={item["base_score"]} fuyou={fy} | {item["title"][:32]}'
            )
    return 0


def _cmd_diff(args: argparse.Namespace) -> int:
    def _load(p: str) -> list[dict[str, Any]]:
        raw = json.loads(Path(p).read_text(encoding='utf-8'))
        return raw if isinstance(raw, list) else raw.get('items', [])

    changes = diff_snapshots(_load(args.before), _load(args.after))
    if args.json:
        print(json.dumps(changes, ensure_ascii=False, indent=2))
    else:
        if not changes:
            print('no score changes detected')
        for ch in changes:
            print(f'  [{ch["change"]}] {ch["item_id"]}: {ch}')
    return 1 if any(c.get('change') == 'regressed' for c in changes) else 0


def _cmd_ledger_convert(args: argparse.Namespace) -> int:
    rows = read_ledger(args.file)
    write_ledger(args.out, rows)
    print(f'converted {len(rows)} row(s): {args.file} -> {args.out}')
    return 0


def _cmd_ledger_upsert(args: argparse.Namespace) -> int:
    p = Path(args.ledger)
    rows = read_ledger(p) if p.exists() else []
    patch = {
        'item_id': args.item_id,
        'old_title': args.old_title or '',
        'new_title': args.new_title or '',
        'guide_title': args.guide_title or '',
        'base_score': args.base_score or '',
        'fuyou_score': args.fuyou_score or '',
        'issues': args.issues or '',
        'attr_updates': args.attr_updates or '',
        'video_status': args.video_status or '',
        'status': args.status or '',
    }
    updated = upsert_ledger_row(rows, patch)
    write_ledger(p, updated)
    print(f'upserted {args.item_id} in {p} (total {len(updated)} row(s))')
    return 0


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint."""
    parser = argparse.ArgumentParser(
        description='Parse SellManage on_sale scores and manage item ledgers.'
    )
    sub = parser.add_subparsers(dest='cmd', required=True)

    p_parse = sub.add_parser('parse', help='parse SellManage on_sale text')
    p_parse.add_argument('file', help='path to innerText capture or "-" stdin')
    p_parse.add_argument('--out-json', default='')
    p_parse.add_argument('--out-csv', default='')
    p_parse.add_argument('--out-md', default='')
    p_parse.add_argument('--json', action='store_true')
    p_parse.set_defaults(func=_cmd_parse)

    p_diff = sub.add_parser(
        'diff', help='diff two quality-score JSON snapshots'
    )
    p_diff.add_argument('before')
    p_diff.add_argument('after')
    p_diff.add_argument('--json', action='store_true')
    p_diff.set_defaults(func=_cmd_diff)

    p_conv = sub.add_parser(
        'ledger-convert', help='convert ledger between CSV and Markdown'
    )
    p_conv.add_argument('file')
    p_conv.add_argument('--out', required=True)
    p_conv.set_defaults(func=_cmd_ledger_convert)

    p_up = sub.add_parser('ledger-upsert', help='upsert one item in a ledger')
    p_up.add_argument('ledger')
    p_up.add_argument('--item-id', required=True)
    p_up.add_argument('--old-title', default='')
    p_up.add_argument('--new-title', default='')
    p_up.add_argument('--guide-title', default='')
    p_up.add_argument('--base-score', default='')
    p_up.add_argument('--fuyou-score', default='')
    p_up.add_argument('--issues', default='')
    p_up.add_argument('--attr-updates', default='')
    p_up.add_argument('--video-status', default='')
    p_up.add_argument('--status', default='')
    p_up.set_defaults(func=_cmd_ledger_upsert)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == '__main__':
    raise SystemExit(main())
