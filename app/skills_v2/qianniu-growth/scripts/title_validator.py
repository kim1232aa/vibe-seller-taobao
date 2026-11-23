#!/usr/bin/env python3
"""Taobao/Qianniu title & guide-title validator and 6-segment composer.

Enforces Qianniu v2 editor byte budgets (CJK/non-ASCII = 2 bytes,
ASCII = 1 byte):
  - Product title: <= 60 bytes (target 55-58), core keyword within the
    first 16 CJK chars (32 bytes) to avoid mobile fold truncation,
    no wasted whitespace/punctuation, >= 4 of 6 formula segments.
  - Guide title (导购标题): <= 30 bytes (<= 15 CJK chars).

Usage
-----
  title_validator.py check "标题文本" [--core 核心词] [--guide "导购标题"]
  title_validator.py compose --core 核心词 [--model 型号] [--material 材质]
      [--scene 场景] [--category 品类] [--accessory 配件]
  title_validator.py batch ITEMS.json
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
from typing import Any

MAX_TITLE_BYTES = 60
TARGET_MIN_BYTES = 55
TARGET_MAX_BYTES = 58
MOBILE_FOLD_BYTES = 32
MAX_GUIDE_BYTES = 30
MAX_GUIDE_CJK = 15

SIX_SEGMENTS: tuple[str, ...] = (
    'core',
    'model',
    'material',
    'scene',
    'category',
    'accessory',
)
MIN_RECOMMENDED_SEGMENTS = 4

_WASTED_SPACE_RE = re.compile(r'\s+')
_WASTED_PUNCT_RE = re.compile(
    r'[，。、；：！？,;!?【】\[\]（）()《》“”"\'~·|]+'
)
_CJK_TOKEN_RE = re.compile(r'[\u4e00-\u9fff]{2,}')


def taobao_byte_len(text: str) -> int:
    """Return Qianniu byte length (ASCII = 1, non-ASCII / CJK = 2)."""
    return sum(1 if ord(ch) < 128 else 2 for ch in text)


def mobile_preview(text: str, limit_bytes: int = MOBILE_FOLD_BYTES) -> str:
    """Return the prefix visible before the mobile 16-CJK-char fold."""
    out: list[str] = []
    used = 0
    for ch in text:
        cost = 1 if ord(ch) < 128 else 2
        if used + cost > limit_bytes:
            break
        out.append(ch)
        used += cost
    return ''.join(out)


def clean_title_fragment(text: str) -> str:
    """Strip wasted whitespace and non-model punctuation from a fragment."""
    cleaned = _WASTED_SPACE_RE.sub('', text.strip())
    return _WASTED_PUNCT_RE.sub('', cleaned)


def _find_duplicate_phrases(title: str) -> list[str]:
    """Detect repeated >= 2-char CJK phrases inside a title."""
    seen: dict[str, int] = {}
    dupes: list[str] = []
    # Check 2..4-char CJK n-grams inside contiguous CJK runs.
    for run in _CJK_TOKEN_RE.findall(title):
        for size in (4, 3, 2):
            if len(run) < size:
                continue
            for idx in range(len(run) - size + 1):
                gram = run[idx : idx + size]
                if gram in seen:
                    if not any(gram in existing for existing in dupes):
                        dupes.append(gram)
                else:
                    seen[gram] = idx
    return dupes


def check_six_segments(
    title: str, segments: dict[str, str] | None
) -> dict[str, Any]:
    """Check how many of the 6 formula segments appear in *title*."""
    provided = {
        key: str(val).strip()
        for key, val in (segments or {}).items()
        if key in SIX_SEGMENTS and str(val).strip()
    }
    covered: list[str] = []
    missing: list[str] = []
    title_lower = title.lower()
    for seg in SIX_SEGMENTS:
        expected = provided.get(seg)
        if expected:
            tokens = [
                tok
                for tok in re.split(r'[\s/|,，、]+', expected)
                if tok.strip()
            ]
            if expected.lower() in title_lower or (
                tokens and all(tok.lower() in title_lower for tok in tokens)
            ):
                covered.append(seg)
            else:
                missing.append(seg)
        else:
            missing.append(seg)
    return {
        'provided': list(provided.keys()),
        'covered': covered,
        'missing': missing,
        'coverage_count': len(covered),
        'meets_min': len(covered) >= MIN_RECOMMENDED_SEGMENTS,
    }


def validate_title(
    title: str,
    *,
    core_keyword: str = '',
    min_bytes: int = TARGET_MIN_BYTES,
    max_bytes: int = MAX_TITLE_BYTES,
    segments: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Validate a Qianniu product title against byte and formula rules."""
    errors: list[str] = []
    warnings: list[str] = []
    raw = title or ''
    byte_len = taobao_byte_len(raw)

    if not raw.strip():
        errors.append('title is empty')
    if byte_len > max_bytes:
        errors.append(
            f'byte length {byte_len} exceeds Qianniu limit {max_bytes}'
        )
    elif raw.strip() and byte_len < min_bytes:
        warnings.append(
            f'byte length {byte_len} is below target {min_bytes}-{TARGET_MAX_BYTES}'
        )

    if _WASTED_SPACE_RE.search(raw):
        warnings.append('contains whitespace that wastes byte budget')
    if _WASTED_PUNCT_RE.search(raw):
        warnings.append(
            'contains redundant punctuation that wastes byte budget'
        )

    core_in_mobile = None
    core = core_keyword.strip()
    if core:
        pos = raw.lower().find(core.lower())
        if pos < 0:
            errors.append(f'core keyword {core!r} not found in title')
            core_in_mobile = False
        else:
            end_bytes = taobao_byte_len(raw[: pos + len(core)])
            core_in_mobile = end_bytes <= MOBILE_FOLD_BYTES
            if not core_in_mobile:
                warnings.append(
                    f'core keyword {core!r} ends at byte {end_bytes} '
                    f'(past first 16 CJK chars / {MOBILE_FOLD_BYTES} bytes)'
                )

    dupes = _find_duplicate_phrases(raw)
    if dupes:
        warnings.append(f'repeated CJK phrases: {", ".join(dupes[:5])}')

    seg_report = None
    if segments:
        seg_report = check_six_segments(raw, segments)
        if not seg_report['meets_min']:
            warnings.append(
                f'only {seg_report["coverage_count"]}/6 segments covered '
                f'(recommended >= {MIN_RECOMMENDED_SEGMENTS})'
            )

    return {
        'ok': not errors,
        'title': raw,
        'byte_len': byte_len,
        'max_bytes': max_bytes,
        'remaining_bytes': max_bytes - byte_len,
        'mobile_preview': mobile_preview(raw),
        'core_in_mobile': core_in_mobile,
        'segments': seg_report,
        'errors': errors,
        'warnings': warnings,
    }


def validate_guide_title(
    guide: str,
    *,
    max_bytes: int = MAX_GUIDE_BYTES,
    max_cjk: int = MAX_GUIDE_CJK,
) -> dict[str, Any]:
    """Validate a Qianniu mobile guide title (导购标题, <= 15 CJK / 30 bytes)."""
    errors: list[str] = []
    warnings: list[str] = []
    raw = (guide or '').strip()
    byte_len = taobao_byte_len(raw)
    cjk_equiv = byte_len / 2.0

    if not raw:
        errors.append('guide title is empty')
    if byte_len > max_bytes:
        errors.append(
            f'guide title byte length {byte_len} exceeds {max_bytes} '
            f'(<= {max_cjk} CJK chars)'
        )
    elif raw and byte_len < 12:
        warnings.append('guide title is very short (< 6 CJK chars)')

    return {
        'ok': not errors,
        'guide_title': raw,
        'byte_len': byte_len,
        'max_bytes': max_bytes,
        'cjk_equiv': cjk_equiv,
        'max_cjk': max_cjk,
        'errors': errors,
        'warnings': warnings,
    }


def build_six_segment_title(
    core: str,
    *,
    model: str = '',
    material: str = '',
    scene: str = '',
    category: str = '',
    accessory: str = '',
) -> dict[str, Any]:
    """Assemble and validate a 6-segment Taobao product title."""
    seg_map = {
        'core': clean_title_fragment(core),
        'model': clean_title_fragment(model),
        'material': clean_title_fragment(material),
        'scene': clean_title_fragment(scene),
        'category': clean_title_fragment(category),
        'accessory': clean_title_fragment(accessory),
    }
    ordered = [seg_map[k] for k in SIX_SEGMENTS if seg_map[k]]
    assembled = ''.join(ordered)
    return validate_title(
        assembled,
        core_keyword=seg_map['core'],
        segments=seg_map,
    )


def _print_result(res: dict[str, Any], as_json: bool) -> None:
    if as_json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return
    status = 'OK' if res['ok'] else 'FAIL'
    if 'title' in res:
        print(
            f'[{status}] {res["byte_len"]}/{res["max_bytes"]}B | {res["title"]}'
        )
        print(f'  mobile(<=16 CJK): {res["mobile_preview"]}')
    elif 'guide_title' in res:
        print(
            f'[{status}] guide {res["byte_len"]}/{res["max_bytes"]}B '
            f'({res["cjk_equiv"]:.1f}/{res["max_cjk"]} CJK) | '
            f'{res["guide_title"]}'
        )
    for err in res.get('errors', []):
        print(f'  ERROR: {err}')
    for warn in res.get('warnings', []):
        print(f'  WARN : {warn}')


def _cmd_check(args: argparse.Namespace) -> int:
    extra_segs = {
        k: v
        for k, v in (
            ('model', args.model),
            ('material', args.material),
            ('scene', args.scene),
            ('category', args.category),
            ('accessory', args.accessory),
        )
        if v
    }
    seg_map = {'core': args.core, **extra_segs} if extra_segs else None
    title_res = validate_title(
        args.title,
        core_keyword=args.core or '',
        segments=seg_map,
    )
    guide_res = (
        validate_guide_title(args.guide) if args.guide is not None else None
    )
    ok = title_res['ok'] and (guide_res['ok'] if guide_res else True)
    if args.json:
        payload: dict[str, Any] = {'ok': ok, 'title': title_res}
        if guide_res is not None:
            payload['guide'] = guide_res
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        _print_result(title_res, as_json=False)
        if guide_res is not None:
            _print_result(guide_res, as_json=False)
    return 0 if ok else 1


def _cmd_compose(args: argparse.Namespace) -> int:
    res = build_six_segment_title(
        args.core,
        model=args.model,
        material=args.material,
        scene=args.scene,
        category=args.category,
        accessory=args.accessory,
    )
    guide_res = (
        validate_guide_title(args.guide) if args.guide is not None else None
    )
    ok = res['ok'] and (guide_res['ok'] if guide_res else True)
    if args.json:
        payload: dict[str, Any] = {'ok': ok, 'title': res}
        if guide_res is not None:
            payload['guide'] = guide_res
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        _print_result(res, as_json=False)
        if guide_res is not None:
            _print_result(guide_res, as_json=False)
    return 0 if ok else 1


def _cmd_batch(args: argparse.Namespace) -> int:
    data = json.loads(Path(args.file).read_text(encoding='utf-8'))
    items = data if isinstance(data, list) else data.get('items', [])
    results: list[dict[str, Any]] = []
    all_ok = True
    for entry in items:
        t_res = validate_title(
            str(entry.get('title', '')),
            core_keyword=str(entry.get('core_keyword', '')),
            segments=entry.get('segments'),
        )
        g_raw = entry.get('guide_title')
        g_res = validate_guide_title(str(g_raw)) if g_raw is not None else None
        item_ok = t_res['ok'] and (g_res['ok'] if g_res else True)
        if not item_ok:
            all_ok = False
        row = {
            'item_id': str(entry.get('item_id', '')),
            'ok': item_ok,
            'title': t_res,
        }
        if g_res is not None:
            row['guide'] = g_res
        results.append(row)

    summary = {
        'ok': all_ok,
        'total': len(results),
        'passed': sum(1 for r in results if r['ok']),
        'failed': sum(1 for r in results if not r['ok']),
        'results': results,
    }
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        for r in results:
            tag = 'OK' if r['ok'] else 'FAIL'
            ident = f'{r["item_id"]} ' if r['item_id'] else ''
            t = r['title']
            print(f'[{tag}] {ident}{t["byte_len"]}/60B | {t["title"]}')
            for err in t['errors']:
                print(f'  ERROR: {err}')
            if 'guide' in r:
                for err in r['guide']['errors']:
                    print(f'  GUIDE ERROR: {err}')
        print(
            f'summary: {summary["passed"]}/{summary["total"]} passed, '
            f'{summary["failed"]} failed'
        )
    return 0 if all_ok else 1


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint."""
    parser = argparse.ArgumentParser(
        description='Validate Qianniu 60-byte titles and <=15-CJK guide titles.'
    )
    sub = parser.add_subparsers(dest='cmd', required=True)

    p_check = sub.add_parser('check', help='validate a title (and guide title)')
    p_check.add_argument('title')
    p_check.add_argument('--core', default='')
    p_check.add_argument('--model', default='')
    p_check.add_argument('--material', default='')
    p_check.add_argument('--scene', default='')
    p_check.add_argument('--category', default='')
    p_check.add_argument('--accessory', default='')
    p_check.add_argument('--guide', default=None)
    p_check.add_argument('--json', action='store_true')
    p_check.set_defaults(func=_cmd_check)

    p_comp = sub.add_parser('compose', help='compose a 6-segment title')
    p_comp.add_argument('--core', required=True)
    p_comp.add_argument('--model', default='')
    p_comp.add_argument('--material', default='')
    p_comp.add_argument('--scene', default='')
    p_comp.add_argument('--category', default='')
    p_comp.add_argument('--accessory', default='')
    p_comp.add_argument('--guide', default=None)
    p_comp.add_argument('--json', action='store_true')
    p_comp.set_defaults(func=_cmd_compose)

    p_batch = sub.add_parser('batch', help='validate a JSON list of titles')
    p_batch.add_argument('file')
    p_batch.add_argument('--json', action='store_true')
    p_batch.set_defaults(func=_cmd_batch)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == '__main__':
    raise SystemExit(main())
