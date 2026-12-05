"""Unified CLI entrypoint: ``python -m app.taobao_collect ...``."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from app.taobao_collect import catalog, compiler, ledger, selection
from app.taobao_collect.models import RpaError


def _write_json_stdout(obj: Any) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False, indent=2) + '\n')


def _parse_kv_params(pairs: list[str] | None) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for raw in pairs or ():
        key, sep, val = raw.partition('=')
        if not sep or not key.strip():
            raise ValueError(f'invalid --param {raw!r}, expected KEY=VALUE')
        k = key.strip()
        if k == 'productIds':
            out[k] = [x.strip() for x in val.split(',') if x.strip()]
        elif k == 'requestedLimit':
            out[k] = int(val)
        else:
            out[k] = val
    return out


def _recipes_cmd(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(
        prog='python -m app.taobao_collect recipes',
        description='List, inspect stats, or dry-run compile bundled recipes.',
    )
    sub = ap.add_subparsers(dest='action', required=True)

    p_list = sub.add_parser('list', help='list recipes with catalog metadata')
    p_list.add_argument('--platform')
    p_list.add_argument('--domain')
    p_list.add_argument('--verified-only', action='store_true')
    p_list.add_argument('--recipes-dir')

    p_stats = sub.add_parser('stats', help='show per-domain recipe counts')
    p_stats.add_argument('--platform', default='taobao')
    p_stats.add_argument('--no-auto-params', action='store_true')

    p_prev = sub.add_parser('preview', help='offline dry-run compile a recipe')
    p_prev.add_argument('recipe_id')
    p_prev.add_argument('--start')
    p_prev.add_argument('--end')
    p_prev.add_argument('--param', action='append', default=[])
    p_prev.add_argument('--run-id')
    p_prev.add_argument('--recipes-dir')

    args = ap.parse_args(argv)
    if args.action == 'list':
        items = selection.list_recipes(recipes_dir=args.recipes_dir)
        if args.platform:
            want_p = args.platform.strip().lower()
            items = [
                m
                for m in items
                if str(m.get('platform') or '').lower() == want_p
            ]
        if args.domain:
            want_d = args.domain.strip()
            items = [m for m in items if want_d in (m.get('domains') or ())]
        if args.verified_only:
            items = [m for m in items if m.get('verified') is True]
        enriched = catalog.enrich_recipes_with_catalog(items)
        _write_json_stdout({'total': len(enriched), 'items': enriched})
        return 0

    if args.action == 'stats':
        _write_json_stdout(
            selection.recipe_stats(
                args.platform, auto_params=not args.no_auto_params
            )
        )
        return 0

    if args.action == 'preview':
        loaded = selection.load_recipe(
            args.recipe_id, recipes_dir=args.recipes_dir
        )
        if loaded is None:
            _write_json_stdout({
                'ok': False,
                'code': 'RECIPE_NOT_FOUND',
                'error': f'采集配方不存在：{args.recipe_id}',
            })
            return 1
        try:
            params = _parse_kv_params(args.param)
            compiled = compiler.compile_execution(
                loaded['raw'],
                start=args.start,
                end=args.end,
                params=params or None,
                run_id=args.run_id,
            )
        except (RpaError, ValueError) as exc:
            code = exc.code if isinstance(exc, RpaError) else 'INVALID_DSL'
            _write_json_stdout({
                'ok': False,
                'code': code,
                'error': str(exc),
            })
            return 1
        _write_json_stdout({
            'ok': True,
            'dry_run': True,
            'recipe_id': compiled['recipe_id'],
            'window': compiled['window'],
            'ops_count': len(compiled['ops']),
            'declared_artifacts': compiled['declared_artifacts'],
            'preprocess': compiled['preprocess'],
            'postprocess': compiled['postprocess'],
            'catalog_contract': compiled.get('catalog_contract'),
        })
        return 0
    return 1


def main(argv: list[str] | None = None) -> int:
    """Dispatch ``python -m app.taobao_collect {catalog,recipes,coverage}``."""
    for stream in (sys.stdout, sys.stderr):
        reconf = getattr(stream, 'reconfigure', None)
        if callable(reconf):
            try:
                reconf(encoding='utf-8', errors='replace')
            except Exception:
                pass
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ('-h', '--help'):
        sys.stdout.write(
            'usage: python -m app.taobao_collect '
            '{catalog,recipes,coverage} ...\n'
        )
        return 0
    group, rest = args[0], args[1:]
    if group == 'catalog':
        return catalog.main(rest)
    if group == 'coverage':
        return ledger.main(rest)
    if group == 'recipes':
        return _recipes_cmd(rest)
    sys.stderr.write(f'unknown subcommand group: {group!r}\n')
    return 2


if __name__ == '__main__':
    raise SystemExit(main())
