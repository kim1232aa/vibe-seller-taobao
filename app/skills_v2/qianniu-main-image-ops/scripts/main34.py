#!/usr/bin/env python3
"""3:4 main-image & collect/publish workbench CLI, for an agent to drive.

Every action here is one HTTP call to the running Vibe Seller server, so an
agent never has to hand-write JSON or remember route shapes. The routes
themselves are owned by the server; this script is a thin, documented
surface over them.

Usage
-----
    main34.py list             [--store S] [--status ST] [--q TEXT] [--limit N]
    main34.py gen              ITEM [--store S] [--slots 1,2] [--style ...]
                                    [--method ai|extend] [--model M]
                                    [--ai-mode outpaint|full_image]
    main34.py review           ITEM [--store S] [--slots 1,2] [--model ...]
                                    [--no-auto-retry]
    main34.py reset            ITEM [--store S]
    main34.py models           [--store S] [--kind gen|review]
    main34.py unlock           ITEM --checked-qianniu [--store S]
    main34.py materials        center|feeds|tests [--store S] [--page N]
    main34.py materials-refresh center|feeds|tests [--store S] [--page N]
    main34.py batch-resume     JOB_ID [--store S]
    main34.py status           [--store S]
    main34.py collect          [--url U] [--item-id ID] [--store S] [--mtop]
    main34.py collect-list     [--q TEXT] [--platform P] [--limit N]
    main34.py collect-show     RECORD_OR_URL
    main34.py publish-preview  RECORD_ID [--store S] [--platform P] [--mode M]
    main34.py publish          RECORD_ID [--stores S1,S2] [--store S]
                                         [--platform P] [--mode M] [--dry-run]
    main34.py publish-list     [--record R] [--store S] [--url U] [--status ST]

Environment
-----------
    VIBE_BASE_URL   server origin (default http://127.0.0.1:7777)
    VIBE_TOKEN      optional Bearer token; omitted on a no-auth server

Output: one JSON object on stdout (UTF-8). Exit code 0 means the call was
accepted; a refusal (409, 400) prints the server's `detail` and exits 1.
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
TIMEOUT_S = 300  # one slot's generation is bounded at 240s server-side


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


def _stores(base: str) -> list[dict]:
    status, payload = _request('GET', '/api/stores', base=base, timeout=30)
    if status != 200 or not isinstance(payload, list):
        raise SystemExit(f'cannot list stores (HTTP {status}): {payload}')
    return payload


def _is_supported(store: dict) -> bool:
    platforms = store.get('platforms') or []
    if isinstance(platforms, str):
        try:
            platforms = json.loads(platforms)
        except ValueError:
            platforms = [platforms]
    return any(p in ('taobao', 'tmall') for p in platforms)


def _resolve_store(base: str, wanted: str | None) -> dict:
    stores = [s for s in _stores(base) if _is_supported(s)]
    if not stores:
        raise SystemExit('no taobao/tmall store is configured on this server')
    if not wanted:
        return stores[0]
    needle = wanted.strip().lower()
    for store in stores:
        if needle in (
            str(store.get('id', '')).lower(),
            str(store.get('name', '')).lower(),
        ):
            return store
    names = ', '.join(f'{s.get("name")} ({s.get("id")})' for s in stores)
    raise SystemExit(f'store {wanted!r} not found; known: {names}')


def _resolve_stores(base: str, wanted_list: list[str]) -> list[dict]:
    stores = [s for s in _stores(base) if _is_supported(s)]
    if not stores:
        raise SystemExit('no taobao/tmall store is configured on this server')
    resolved: list[dict] = []
    seen: set[str] = set()
    for wanted in wanted_list:
        needle = wanted.strip().lower()
        match = next(
            (
                s
                for s in stores
                if needle
                in (
                    str(s.get('id', '')).lower(),
                    str(s.get('name', '')).lower(),
                )
            ),
            None,
        )
        if match is None:
            names = ', '.join(
                f'{s.get("name")} ({s.get("id")})' for s in stores
            )
            raise SystemExit(f'store {wanted!r} not found; known: {names}')
        if match['id'] not in seen:
            seen.add(match['id'])
            resolved.append(match)
    return resolved


def _item_path(store_id: str, item_id: str, tail: str = '') -> str:
    base = (
        f'/api/stores/{store_id}/main-3-4/items/{urllib.parse.quote(item_id)}'
    )
    return f'{base}/{tail}' if tail else base


def _print(payload: object, *, status: int, ok_statuses=(200,)) -> int:
    out = payload if isinstance(payload, dict) else {'result': payload}
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if status in ok_statuses else 1


# ----------------------------------------------------------------- commands


def cmd_list(args) -> int:
    store = _resolve_store(args.base, args.store)
    qs = {'limit': str(args.limit)}
    if args.status and args.status != 'all':
        qs['status'] = args.status
    if args.q:
        qs['q'] = args.q
    status, payload = _request(
        'GET',
        f'/api/stores/{store["id"]}/main-3-4/items?'
        + urllib.parse.urlencode(qs),
        base=args.base,
        timeout=60,
    )
    if isinstance(payload, dict):
        payload['store'] = {'id': store['id'], 'name': store.get('name')}
        items = payload.get('items') or []
        payload['items'] = [
            {
                'item_id': it.get('item_id'),
                'title': it.get('title'),
                'status': it.get('status'),
                'last_error': it.get('last_error'),
                'candidates': len(it.get('candidates') or []),
            }
            for it in items
        ]
    return _print(payload, status=status)


def cmd_gen(args) -> int:
    store = _resolve_store(args.base, args.store)
    body: dict = {}
    if args.method:
        body['generation_method'] = args.method
    if args.style:
        body['prompt_style'] = args.style
    if args.model:
        body['ai_model'] = args.model
    if args.ai_mode:
        body['ai_mode'] = args.ai_mode
    slots = _parse_slots(args.slots)
    if slots:
        path = _item_path(store['id'], args.item, 'retry')
        body['slot_indices'] = slots
    else:
        path = _item_path(store['id'], args.item, 'generate')
    status, payload = _request('POST', path, body, base=args.base)
    return _print(payload, status=status)


def cmd_review(args) -> int:
    store = _resolve_store(args.base, args.store)
    body: dict = {}
    if args.auto_retry is not None:
        body['auto_retry'] = args.auto_retry
    slots = _parse_slots(args.slots)
    if slots:
        body['slot_indices'] = slots
    if args.model:
        body['review_model'] = args.model
    status, payload = _request(
        'POST',
        _item_path(store['id'], args.item, 'ai-review'),
        body,
        base=args.base,
    )
    return _print(payload, status=status)


def cmd_reset(args) -> int:
    store = _resolve_store(args.base, args.store)
    status, payload = _request(
        'POST',
        _item_path(store['id'], args.item, 'reset'),
        {},
        base=args.base,
        timeout=60,
    )
    return _print(payload, status=status)


def cmd_status(args) -> int:
    store = _resolve_store(args.base, args.store)
    status, payload = _request(
        'GET',
        f'/api/stores/{store["id"]}/main-3-4/items?limit=200',
        base=args.base,
        timeout=60,
    )
    if status == 200 and isinstance(payload, dict):
        counts = payload.get('counts') or {}
        items = payload.get('items') or []

        def _has_candidates(entry: dict) -> bool:
            cands = entry.get('candidates')
            if isinstance(cands, list):
                return len(cands) > 0
            return bool(cands)

        reviewing = [
            it.get('item_id')
            for it in items
            if it.get('status') == 'ai_reviewing' and _has_candidates(it)
        ]
        stuck = [
            it.get('item_id')
            for it in items
            if it.get('status') == 'generating'
            or (it.get('status') == 'ai_reviewing' and not _has_candidates(it))
        ]
        payload = {
            'store': {'id': store['id'], 'name': store.get('name')},
            'counts': counts,
            'awaiting_review': reviewing,
            'stuck': stuck,
            'hint': (
                'awaiting_review items have images and can be reviewed now '
                '(main34.py review ITEM). stuck items have no live job: they '
                'are reclaimed at boot, or by `main34.py reset` once past the '
                'reset age.'
            ),
        }
    return _print(payload, status=status)


def cmd_models(args) -> int:
    store = _resolve_store(args.base, args.store)
    status, payload = _request(
        'GET',
        f'/api/stores/{store["id"]}/main-3-4/ai-models',
        base=args.base,
        timeout=60,
    )
    if status == 200 and isinstance(payload, dict):
        key = 'generation_models' if args.kind == 'gen' else 'review_models'
        if not isinstance(payload.get(key), list):
            return _print({'error': 'Invalid server model catalogue'}, status=0)
        payload = {'kind': args.kind, 'ids': payload[key]}
    return _print(payload, status=status)


def cmd_unlock(args) -> int:
    store = _resolve_store(args.base, args.store)
    status, payload = _request(
        'POST',
        _item_path(store['id'], args.item, 'readback-unlock'),
        {'note': args.note},
        base=args.base,
        timeout=60,
    )
    return _print(payload, status=status)


def cmd_materials(args) -> int:
    store = _resolve_store(args.base, args.store)
    refresh = args.command == 'materials-refresh'
    path = f'/api/stores/{store["id"]}/main-3-4/material-entries/{args.entry}'
    if refresh:
        path += '/refresh'
    path += '?' + urllib.parse.urlencode({'page': args.page})
    status, payload = _request(
        'POST' if refresh else 'GET',
        path,
        {} if refresh else None,
        base=args.base,
        timeout=60,
    )
    return _print(payload, status=status)


def cmd_batch_resume(args) -> int:
    store = _resolve_store(args.base, args.store)
    job_id = urllib.parse.quote(args.job_id, safe='')
    status, payload = _request(
        'POST',
        f'/api/stores/{store["id"]}/main-3-4/batch-jobs/{job_id}/resume',
        {},
        base=args.base,
        timeout=60,
    )
    return _print(payload, status=status, ok_statuses=(202,))


def _parse_slots(raw: str | None) -> list[int]:
    if not raw:
        return []
    out: list[int] = []
    for part in raw.replace(' ', '').split(','):
        if not part:
            continue
        try:
            value = int(part)
        except ValueError:
            raise SystemExit(f'--slots wants numbers like 1,2,3; got {raw!r}')
        if not 1 <= value <= 5:
            raise SystemExit(f'slot {value} is out of range 1..5')
        out.append(value)
    return sorted(set(out))


def cmd_collect(args) -> int:
    """Paste a link (or bare id), collect the item, and persist a record."""
    body: dict = {}
    if args.url:
        body['url'] = args.url
    if args.item_id:
        body['item_id'] = args.item_id
    if args.store:
        body['store_id'] = _resolve_store(args.base, args.store)['id']
    if args.mtop:
        body['use_mtop'] = True
    if args.no_desc:
        body['fetch_desc'] = False
    if not body:
        raise SystemExit('请提供 --url 链接 或 --item-id 商品 ID')
    status, payload = _request(
        'POST', '/api/collect/item', body, base=args.base, timeout=TIMEOUT_S
    )
    return _print(payload, status=status)


def cmd_collect_list(args) -> int:
    qs: dict[str, str] = {'limit': str(args.limit)}
    if args.q:
        qs['q'] = args.q
    if args.platform:
        qs['platform'] = args.platform
    status, payload = _request(
        'GET',
        '/api/collect/records?' + urllib.parse.urlencode(qs),
        base=args.base,
        timeout=60,
    )
    return _print(payload, status=status)


def cmd_collect_show(args) -> int:
    target = args.target.strip()
    if target.isdigit() or 'http' in target or '?' in target or '/' in target:
        path = '/api/collect/by-url?' + urllib.parse.urlencode({'url': target})
    else:
        path = f'/api/collect/records/{urllib.parse.quote(target)}'
    status, payload = _request('GET', path, base=args.base, timeout=60)
    return _print(payload, status=status)


def cmd_publish_preview(args) -> int:
    store = _resolve_store(args.base, args.store)
    body = {
        'collected_item_id': args.record_id,
        'store_id': store['id'],
        'target_platform': args.platform,
        'endpoint_mode': args.mode,
    }
    status, payload = _request(
        'POST', '/api/publish/preview', body, base=args.base, timeout=60
    )
    return _print(payload, status=status)


def _parse_cat_prop(raw: str) -> dict[str, list[str]]:
    """``属性=选项[+选项][,属性=选项]`` -> per-prop option names."""
    pinned: dict[str, list[str]] = {}
    for part in raw.split(','):
        label, separator, value = part.strip().partition('=')
        options = [item.strip() for item in value.split('+')]
        if not separator or not label.strip() or not all(options):
            raise SystemExit(
                "--cat-prop wants 属性=选项 pairs like '是否一次性=一次性'; "
                f'got {part!r}'
            )
        pinned.setdefault(label.strip(), []).extend(options)
    return pinned


def cmd_publish(args) -> int:
    wanted = (
        [s.strip() for s in args.stores.split(',') if s.strip()]
        if args.stores
        else [args.store]
        if args.store
        else None
    )
    if wanted:
        store_ids = [s['id'] for s in _resolve_stores(args.base, wanted)]
    else:
        store_ids = [_resolve_store(args.base, None)['id']]
    body = {
        'collected_item_id': args.record_id,
        'store_ids': store_ids,
        'target_platform': args.platform,
        'endpoint_mode': args.mode,
        'channel': getattr(args, 'channel', 'local') or 'local',
        'auto_solve_slider': bool(args.auto_slider),
        'dry_run': bool(args.dry_run),
    }
    listing = {
        key: value
        for key in ('shelf_status', 'freight_template')
        if (value := getattr(args, key, None)) is not None
    }
    if listing:
        body['listing_by_store'] = {store_id: listing for store_id in store_ids}
    if getattr(args, 'cat_prop', None):
        pinned = _parse_cat_prop(args.cat_prop)
        body['cat_prop_by_store'] = {store_id: pinned for store_id in store_ids}
    if getattr(args, 'relay_base', None):
        body['relay_base'] = args.relay_base
    if getattr(args, 'relay_session', None):
        body['relay_session'] = args.relay_session
    status, payload = _request(
        'POST', '/api/publish/execute', body, base=args.base, timeout=TIMEOUT_S
    )
    return _print(payload, status=status)


def cmd_publish_list(args) -> int:
    qs: dict[str, str] = {}
    if args.record:
        qs['collected_item_id'] = args.record
    if args.store:
        qs['store_id'] = _resolve_store(args.base, args.store)['id']
    if args.url:
        qs['source_url'] = args.url
    if args.status:
        qs['status'] = args.status
    suffix = '?' + urllib.parse.urlencode(qs) if qs else ''
    status, payload = _request(
        'GET', f'/api/publish/records{suffix}', base=args.base, timeout=60
    )
    return _print(payload, status=status)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog='main34',
        description='3:4 workbench & collect/publish commands (one JSON reply each).',
    )
    parser.add_argument(
        '--base',
        default=DEFAULT_BASE,
        help=f'server origin (default {DEFAULT_BASE})',
    )
    subs = parser.add_subparsers(dest='command', required=True)

    p_list = subs.add_parser('list', help='list items and pick a store')
    p_list.add_argument('--store')
    p_list.add_argument('--status', default='all')
    p_list.add_argument('--q')
    p_list.add_argument('--limit', type=int, default=50)
    p_list.set_defaults(func=cmd_list)

    p_gen = subs.add_parser('gen', help='generate a whole item or given slots')
    p_gen.add_argument('item')
    p_gen.add_argument('--store')
    p_gen.add_argument('--slots', help='e.g. 1 or 1,3 (subset => retry)')
    p_gen.add_argument('--style', choices=('extend', 'white', 'scene', 'auto'))
    p_gen.add_argument('--method', choices=('ai', 'extend'))
    p_gen.add_argument('--ai-mode', choices=('outpaint', 'full_image'))
    p_gen.add_argument('--model')
    p_gen.set_defaults(func=cmd_gen)

    p_rev = subs.add_parser('review', help='run AI review (all or given slots)')
    p_rev.add_argument('item')
    p_rev.add_argument('--store')
    p_rev.add_argument('--slots')
    p_rev.add_argument('--model', help='reviewer id; see `models`')
    p_rev.add_argument('--auto-retry', action=argparse.BooleanOptionalAction)
    p_rev.set_defaults(func=cmd_review)

    p_rst = subs.add_parser('reset', help='un-park a stuck item')
    p_rst.add_argument('item')
    p_rst.add_argument('--store')
    p_rst.set_defaults(func=cmd_reset)

    p_st = subs.add_parser('status', help='counts plus stuck item ids')
    p_st.add_argument('--store')
    p_st.set_defaults(func=cmd_status)

    p_c = subs.add_parser('collect', help='collect an item from a pasted link')
    p_c.add_argument('--url', help='taobao/tmall/1688/douyin URL or prose')
    p_c.add_argument('--item-id', dest='item_id')
    p_c.add_argument('--store')
    p_c.add_argument('--mtop', action='store_true', help='force MTOP')
    p_c.add_argument('--no-desc', action='store_true')
    p_c.set_defaults(func=cmd_collect)

    p_cl = subs.add_parser('collect-list', help='list saved collect records')
    p_cl.add_argument('--q')
    p_cl.add_argument('--platform')
    p_cl.add_argument('--limit', type=int, default=50)
    p_cl.set_defaults(func=cmd_collect_list)

    p_cs = subs.add_parser('collect-show', help='show collect record & stores')
    p_cs.add_argument('target', help='record_id or source URL')
    p_cs.set_defaults(func=cmd_collect_show)

    p_pp = subs.add_parser('publish-preview', help='preview 5-part publish DTO')
    p_pp.add_argument('record_id')
    p_pp.add_argument('--store')
    p_pp.add_argument(
        '--platform', default='taobao', choices=('taobao', 'tmall')
    )
    p_pp.add_argument(
        '--mode',
        default='v2',
        choices=('v2', 'spuBased', 'tmall', 'tmall_standard'),
    )
    p_pp.set_defaults(func=cmd_publish_preview)

    p_pub = subs.add_parser('publish', help='publish a collected record')
    p_pub.add_argument('record_id')
    p_pub.add_argument('--store')
    p_pub.add_argument('--stores', help='comma-separated store names/ids')
    p_pub.add_argument(
        '--platform', default='taobao', choices=('taobao', 'tmall')
    )
    p_pub.add_argument(
        '--mode',
        default='v2',
        choices=('v2', 'spuBased', 'tmall', 'tmall_standard'),
    )
    p_pub.add_argument('--auto-slider', action='store_true')
    p_pub.add_argument('--dry-run', action='store_true')
    p_pub.add_argument('--shelf-status', choices=('instock', 'onsale'))
    p_pub.add_argument('--freight-template', metavar='NAME')
    p_pub.add_argument(
        '--cat-prop',
        metavar='"属性=选项[,属性=选项...]"',
        help=(
            'pin category attributes by option name, e.g. '
            "'是否一次性=一次性,适用场景=日常通勤'"
        ),
    )
    p_pub.add_argument(
        '--channel',
        default='local',
        choices=('local', 'duotao', 'cloud', 'legacy'),
        help='publish channel (default: local)',
    )
    p_pub.add_argument('--relay-base', help='cloud relay base URL')
    p_pub.add_argument('--relay-session', help='cloud relay session value')
    p_pub.set_defaults(func=cmd_publish)

    p_pl = subs.add_parser('publish-list', help='list publish records')
    p_pl.add_argument('--record')
    p_pl.add_argument('--store')
    p_pl.add_argument('--url')
    p_pl.add_argument('--status')
    p_pl.set_defaults(func=cmd_publish_list)

    p_m = subs.add_parser('models', help='model ids the server accepts')
    p_m.add_argument('--store')
    p_m.add_argument('--kind', choices=('gen', 'review'), default='review')
    p_m.set_defaults(func=cmd_models)

    p_unlock = subs.add_parser('unlock', help='human-only readback unlock')
    p_unlock.add_argument('item')
    p_unlock.add_argument('--store')
    p_unlock.add_argument('--note', default='')
    p_unlock.add_argument(
        '--checked-qianniu', action='store_true', required=True
    )
    p_unlock.set_defaults(func=cmd_unlock)

    for name in ('materials', 'materials-refresh'):
        p_material = subs.add_parser(name)
        p_material.add_argument('entry', choices=('center', 'feeds', 'tests'))
        p_material.add_argument('--store')
        p_material.add_argument('--page', type=int, default=1)
        p_material.set_defaults(func=cmd_materials)

    p_resume = subs.add_parser('batch-resume', help='resume unfinished items')
    p_resume.add_argument('job_id')
    p_resume.add_argument('--store')
    p_resume.set_defaults(func=cmd_batch_resume)

    return parser


def main(argv: list[str] | None = None) -> int:
    _ensure_utf8_stdio()
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == '__main__':
    sys.exit(main())
