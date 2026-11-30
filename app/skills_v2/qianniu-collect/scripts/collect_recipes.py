#!/usr/bin/env python3
"""Qianniu declarative collection recipe CLI for agents.

Hits the Vibe Seller server's ``/api/collect/recipes*`` routes so an agent can
list, dry-run compile, and execute any bundled ``qianniu-collect`` recipe over
a store's CDP session without hand-writing JSON.

Usage
-----
    collect_recipes.py list    [--platform P] [--domain D] [--verified-only]
    collect_recipes.py preview RECIPE_ID [--start S] [--end E]
                                         [--product-id ID] [--param K=V]
    collect_recipes.py run     RECIPE_ID [--store S] [--start S] [--end E]
                                         [--product-id ID] [--param K=V]
                                         [--timeout-ms MS] [--dry-run]

Environment
-----------
    VIBE_BASE_URL   server origin (default http://127.0.0.1:7777)
    VIBE_TOKEN      optional Bearer token; omitted on a no-auth server

Output: one JSON object on stdout (UTF-8). Exit code 0 when accepted and
``ok`` is true; exit code 1 on refusal, ``LOGIN_REQUIRED``, or step error.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_BASE = os.environ.get('VIBE_BASE_URL', 'http://127.0.0.1:7777')
TOKEN = (os.environ.get('VIBE_TOKEN') or '').strip()
TIMEOUT_S = 180


def _ensure_utf8_stdio() -> None:
    """Prevent Windows cp936/gbk pipe mojibake when PYTHONUTF8 is unset."""
    for stream in (sys.stdout, sys.stderr, sys.stdin):
        reconfigure = getattr(stream, 'reconfigure', None)
        if callable(reconfigure):
            try:
                reconfigure(encoding='utf-8', errors='replace')
            except Exception:
                pass


def _request(
    method: str,
    path: str,
    body: dict | None = None,
    *,
    base: str = DEFAULT_BASE,
    timeout: float = TIMEOUT_S,
) -> tuple[int, dict | list | str]:
    url = base.rstrip('/') + path
    data = json.dumps(body).encode('utf-8') if body is not None else None
    headers = {'Accept': 'application/json'}
    if data is not None:
        headers['Content-Type'] = 'application/json'
    if TOKEN:
        headers['Authorization'] = f'Bearer {TOKEN}'
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode('utf-8', 'replace')
            status = resp.status
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode('utf-8', 'replace')
        status = exc.code
    except urllib.error.URLError as exc:
        return 0, {'error': f'cannot reach server at {base}: {exc.reason}'}
    try:
        return status, json.loads(raw)
    except ValueError:
        return status, raw


def _resolve_store_id(base: str, wanted: str) -> str:
    status, payload = _request('GET', '/api/stores', base=base, timeout=30)
    if status != 200 or not isinstance(payload, list):
        raise SystemExit(f'cannot list stores (HTTP {status}): {payload}')
    needle = wanted.strip().lower()
    for store in payload:
        if needle in (
            str(store.get('id', '')).lower(),
            str(store.get('name', '')).lower(),
        ):
            return str(store['id'])
    names = ', '.join(f'{s.get("name")} ({s.get("id")})' for s in payload)
    raise SystemExit(f'store {wanted!r} not found; known: {names}')


def _parse_params(
    product_ids: list[str] | None, kv_items: list[str] | None
) -> dict:
    params: dict = {}
    ids: list[str] = []
    for raw in product_ids or ():
        for part in str(raw).replace('，', ',').split(','):
            cleaned = part.strip()
            if cleaned and cleaned not in ids:
                ids.append(cleaned)
    if ids:
        params['productIds'] = ids
    for item in kv_items or ():
        key, sep, val = str(item).partition('=')
        if not sep or not key.strip():
            raise SystemExit(f'--param expects KEY=VALUE, got {item!r}')
        params[key.strip()] = val
    return params


def _print(payload: object, *, status: int) -> int:
    out = payload if isinstance(payload, dict) else {'result': payload}
    print(json.dumps(out, ensure_ascii=False, indent=2))
    if status != 200:
        return 1
    if isinstance(out, dict) and out.get('ok') is False:
        return 1
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    qs: dict[str, str] = {}
    if args.platform:
        qs['platform'] = args.platform
    if args.domain:
        qs['domain'] = args.domain
    if args.verified_only:
        qs['verified_only'] = 'true'
    suffix = '?' + urllib.parse.urlencode(qs) if qs else ''
    status, payload = _request(
        'GET', f'/api/collect/recipes{suffix}', base=args.base, timeout=30
    )
    return _print(payload, status=status)


def _run_or_preview(args: argparse.Namespace, *, dry_run: bool) -> int:
    body: dict = {'recipe_id': args.recipe_id, 'dry_run': dry_run}
    if args.start:
        body['start'] = args.start
    if args.end:
        body['end'] = args.end
    params = _parse_params(args.product_id, args.param)
    if params:
        body['params'] = params
    if getattr(args, 'store', None):
        body['store_id'] = _resolve_store_id(args.base, args.store)
    if getattr(args, 'timeout_ms', None):
        body['timeout_ms'] = args.timeout_ms
    status, payload = _request(
        'POST',
        '/api/collect/recipes/run',
        body,
        base=args.base,
        timeout=max(
            30.0, (getattr(args, 'timeout_ms', None) or 120_000) / 1000.0 + 15.0
        ),
    )
    return _print(payload, status=status)


def cmd_preview(args: argparse.Namespace) -> int:
    return _run_or_preview(args, dry_run=True)


def cmd_run(args: argparse.Namespace) -> int:
    return _run_or_preview(args, dry_run=bool(args.dry_run))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog='collect_recipes',
        description='List, dry-run compile, and run qianniu-collect recipes.',
    )
    parser.add_argument(
        '--base',
        default=DEFAULT_BASE,
        help=f'server origin (default {DEFAULT_BASE})',
    )
    subs = parser.add_subparsers(dest='command', required=True)

    p_list = subs.add_parser('list', help='list available collection recipes')
    p_list.add_argument('--platform')
    p_list.add_argument('--domain')
    p_list.add_argument('--verified-only', action='store_true')
    p_list.set_defaults(func=cmd_list)

    p_prev = subs.add_parser(
        'preview', help='compile & validate recipe steps without a browser'
    )
    p_prev.add_argument('recipe_id')
    p_prev.add_argument('--start')
    p_prev.add_argument('--end')
    p_prev.add_argument('--product-id', action='append', dest='product_id')
    p_prev.add_argument('--param', action='append')
    p_prev.set_defaults(func=cmd_preview)

    p_run = subs.add_parser(
        'run', help='execute a declarative recipe via server CDP session'
    )
    p_run.add_argument('recipe_id')
    p_run.add_argument('--store', help='store name or uuid')
    p_run.add_argument('--start')
    p_run.add_argument('--end')
    p_run.add_argument('--product-id', action='append', dest='product_id')
    p_run.add_argument('--param', action='append')
    p_run.add_argument('--timeout-ms', type=int, default=120_000)
    p_run.add_argument('--dry-run', action='store_true')
    p_run.set_defaults(func=cmd_run)

    return parser


def main(argv: list[str] | None = None) -> int:
    _ensure_utf8_stdio()
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == '__main__':
    sys.exit(main())
