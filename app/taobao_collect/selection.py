"""Recipe inventory, selection, and per-domain stats.

Ports ``refs/dsh-plugin-shop-accounts/lib/dsls.mjs``,
``lib/collect-support.mjs`` (``selectRecipesForAccount``),
``lib/product-params.mjs``, and ``lib/collection.mjs`` into pure Python
functions using ``pathlib.Path`` with zero Windows-specific assumptions.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
import json
import os
from pathlib import Path
from typing import Any

ENV_RECIPES_DIR = 'TAOBAO_COLLECT_DSL_DIR'
BUILTIN_RECIPES_DIR = (
    Path(__file__).resolve().parent.parent
    / 'skills_v2'
    / 'qianniu-collect'
    / 'recipes'
)

COLLECTION_DOMAINS: tuple[str, ...] = (
    '经营总览',
    '流量转化',
    '运营推广',
    '商品供给',
    '服务履约',
)

PRODUCT_PARAM_PLATFORMS: frozenset[str] = frozenset({'taobao', 'douyin'})


class NoRunnableRecipesError(ValueError):
    """Raised when recipe selection leaves zero runnable recipes."""

    def __init__(
        self,
        message: str,
        *,
        code: str = 'NO_RUNNABLE_RECIPES',
        selection: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.selection = selection or {}


def product_param_supported(platform: str | None) -> bool:
    """Return True if *platform* supports auto-fetching product IDs."""
    return str(platform or '').strip() in PRODUCT_PARAM_PLATFORMS


def resolve_external_recipes_dir(
    recipes_dir: str | Path | None = None,
) -> Path | None:
    """Resolve optional external recipe dir from arg or env."""
    if recipes_dir is not None:
        raw = str(recipes_dir).strip()
        if not raw:
            return None
        path = Path(raw).expanduser().resolve()
        if not path.is_dir():
            raise FileNotFoundError(
                f'External recipes directory does not exist: {path}'
            )
        return path
    env_raw = os.environ.get(ENV_RECIPES_DIR, '').strip()
    if not env_raw:
        return None
    path = Path(env_raw).expanduser().resolve()
    return path if path.is_dir() else None


def _walk_steps(steps: Any) -> Iterable[Mapping[str, Any]]:
    if not isinstance(steps, list):
        return
    for step in steps:
        if not isinstance(step, Mapping):
            continue
        yield step
        for branch in ('after', 'then', 'else', 'do', 'steps', 'body'):
            nested = step.get(branch)
            if isinstance(nested, list):
                yield from _walk_steps(nested)


def _needs_params(meta: Mapping[str, Any]) -> bool:
    if 'needsParams' in meta:
        return meta.get('needsParams') is True
    return meta.get('needs_params') is True


def _has_download(meta: Mapping[str, Any]) -> bool:
    if 'hasDownload' in meta:
        return meta.get('hasDownload') is True
    return meta.get('has_download') is True


def read_recipe_meta(
    file_path: Path, *, origin: str = 'builtin'
) -> dict[str, Any]:
    """Read recipe metadata verbatim without altering upstream field values."""
    try:
        raw = json.loads(file_path.read_text(encoding='utf-8'))
        if not isinstance(raw, Mapping):
            raise ValueError('recipe must be a JSON object')
        tpl = raw.get('template')
        tpl_map = tpl if isinstance(tpl, Mapping) else {}
        steps = tpl_map.get('steps') or []
        has_download = any(
            str(s.get('action') or '').strip().lower() == 'downloadfile'
            for s in _walk_steps(steps)
        )
        coll = raw.get('collection')
        coll_map = coll if isinstance(coll, Mapping) else {}
        sched = coll_map.get('schedule')
        sched_map = sched if isinstance(sched, Mapping) else {}
        artifacts_raw = coll_map.get('artifacts')
        if artifacts_raw is None:
            artifacts_raw = tpl_map.get('artifacts')
        artifacts = [
            str(a.get('output_key') or a.get('outputKey') or '').strip()
            for a in (artifacts_raw or [])
            if isinstance(a, Mapping)
            and str(a.get('output_key') or a.get('outputKey') or '').strip()
        ]
        domains_raw = raw.get('domains')
        domains = (
            [str(d).strip() for d in domains_raw if str(d or '').strip()]
            if isinstance(domains_raw, list)
            else []
        )
        return {
            'id': str(raw.get('id') or '').strip(),
            'platform': str(raw.get('platform') or '').strip(),
            'description': str(
                raw.get('description') or tpl_map.get('description') or ''
            ),
            'days': int(sched_map.get('days') or 30),
            'scheduleMode': str(sched_map.get('mode') or ''),
            'artifacts': artifacts,
            'domains': domains,
            'verified': raw.get('verified') is True,
            'needsParams': raw.get('needsParams') is True,
            'unsupported': raw.get('unsupported') is True,
            'hasDownload': has_download,
            'origin': origin,
            'file': str(file_path),
        }
    except Exception as exc:
        return {
            'id': file_path.stem,
            'platform': file_path.parent.name,
            'description': '',
            'domains': [],
            'verified': False,
            'needsParams': False,
            'unsupported': False,
            'hasDownload': False,
            'origin': origin,
            'file': str(file_path),
            'error': str(exc),
        }


def _scan_dir(
    root: Path, origin: str, by_id: dict[str, dict[str, Any]]
) -> None:
    if not root.is_dir():
        return
    for path in sorted(root.rglob('*.json')):
        meta = read_recipe_meta(path, origin=origin)
        rid = meta.get('id') or ''
        if rid and rid not in by_id:
            by_id[rid] = meta


def list_recipes(
    recipes_dir: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Discover built-in and optional external recipes (built-in wins)."""
    by_id: dict[str, dict[str, Any]] = {}
    _scan_dir(BUILTIN_RECIPES_DIR, 'builtin', by_id)
    ext_dir = resolve_external_recipes_dir(recipes_dir)
    if ext_dir is not None:
        _scan_dir(ext_dir, 'external', by_id)
    items = list(by_id.values())
    items.sort(key=lambda m: (str(m.get('platform') or ''), m.get('id') or ''))
    return items


def load_recipe(
    recipe_id: str,
    recipes_dir: str | Path | None = None,
) -> dict[str, Any] | None:
    """Load one recipe by id returning ``{'meta': ..., 'raw': ...}``."""
    want = str(recipe_id or '').strip()
    if not want:
        return None
    roots: list[tuple[Path, str]] = [(BUILTIN_RECIPES_DIR, 'builtin')]
    ext_dir = resolve_external_recipes_dir(recipes_dir)
    if ext_dir is not None:
        roots.append((ext_dir, 'external'))
    for root, origin in roots:
        if not root.is_dir():
            continue
        for path in sorted(root.rglob('*.json')):
            meta = read_recipe_meta(path, origin=origin)
            if meta.get('id') == want and not meta.get('error'):
                raw = json.loads(path.read_text(encoding='utf-8'))
                return {'meta': meta, 'raw': raw}
    return None


def _account_domains(account: Mapping[str, Any]) -> list[str]:
    coll = account.get('collection')
    raw = None
    if isinstance(coll, Mapping) and isinstance(coll.get('domains'), list):
        raw = coll.get('domains')
    elif isinstance(account.get('domains'), list):
        raw = account.get('domains')
    if isinstance(raw, list):
        cleaned = [str(d).strip() for d in raw if str(d or '').strip()]
        if cleaned:
            return cleaned
    return list(COLLECTION_DOMAINS)


def _refusal_details(
    *,
    platform: str,
    account_domains: Sequence[str],
    inventory: Sequence[Mapping[str, Any]],
    skipped: Mapping[str, list[str]],
    auto_params: bool,
    include_download: bool,
    include_unverified: bool,
    allow_needs_params: bool,
) -> tuple[str, str]:
    platform_runnable = sum(
        1
        for m in inventory
        if m.get('platform') == platform
        and (m.get('verified') is True or include_unverified)
        and m.get('unsupported') is not True
        and (include_download or not _has_download(m))
        and (not _needs_params(m) or allow_needs_params or auto_params)
    )
    by_domain = bool(skipped['domain']) and platform_runnable > 0
    domains_label = ' / '.join(account_domains) if account_domains else '(none)'
    if by_domain:
        return (
            'NO_DSL_FOR_DOMAINS',
            f'No runnable verified recipes for platform {platform!r} '
            f'in selected domains ({domains_label}): '
            f'{len(skipped["domain"])} skipped by domain filter',
        )
    reasons = [
        f'{k}={len(v)}'
        for k, v in skipped.items()
        if v and k != 'otherPlatform'
    ]
    detail = ', '.join(reasons) if reasons else 'inventory is empty'
    return (
        'NO_RUNNABLE_RECIPES',
        f'No runnable recipes for platform {platform!r} '
        f'and domains ({domains_label}): {detail}',
    )


def select_recipes_for_account(
    account: Mapping[str, Any],
    inventory: Sequence[Mapping[str, Any]] | None = None,
    *,
    include_download: bool = True,
    include_unverified: bool = False,
    allow_needs_params: bool = False,
    auto_params: bool = True,
) -> dict[str, Any]:
    """Pure recipe selector mirroring upstream ``selectRecipesForAccount``.

    Filters in upstream order:
    ``platform -> download -> unsupported -> needsParams -> verified -> domain``.
    Returns ``ok=False`` with explicit ``code`` and ``error`` when nothing
    is runnable.
    """
    items = list_recipes() if inventory is None else list(inventory)
    platform = str(account.get('platform') or '').strip()
    domains = _account_domains(account)
    can_auto_params = bool(auto_params) and product_param_supported(platform)
    skipped: dict[str, list[str]] = {
        'domain': [],
        'needsParams': [],
        'download': [],
        'otherPlatform': [],
        'unsupported': [],
        'unverified': [],
    }
    picked_ids: list[str] = []
    for meta in items:
        rid = str(meta.get('id') or '').strip()
        if not rid or meta.get('error'):
            continue
        if meta.get('platform') != platform:
            skipped['otherPlatform'].append(rid)
            continue
        if not include_download and _has_download(meta):
            skipped['download'].append(rid)
            continue
        if meta.get('unsupported') is True:
            skipped['unsupported'].append(rid)
            continue
        if (
            _needs_params(meta)
            and not allow_needs_params
            and not can_auto_params
        ):
            skipped['needsParams'].append(rid)
            continue
        if meta.get('verified') is not True and not include_unverified:
            skipped['unverified'].append(rid)
            continue
        recipe_domains = [
            str(d).strip()
            for d in (meta.get('domains') or [])
            if str(d or '').strip()
        ]
        if recipe_domains and not any(d in domains for d in recipe_domains):
            skipped['domain'].append(rid)
            continue
        picked_ids.append(rid)

    if picked_ids:
        return {
            'ok': True,
            'code': '',
            'error': '',
            'platform': platform,
            'account_domains': domains,
            'picked_ids': picked_ids,
            'skipped': skipped,
            'auto_params': can_auto_params,
        }

    code, message = _refusal_details(
        platform=platform,
        account_domains=domains,
        inventory=items,
        skipped=skipped,
        auto_params=can_auto_params,
        include_download=include_download,
        include_unverified=include_unverified,
        allow_needs_params=allow_needs_params,
    )
    return {
        'ok': False,
        'code': code,
        'error': message,
        'platform': platform,
        'account_domains': domains,
        'picked_ids': [],
        'skipped': skipped,
        'auto_params': can_auto_params,
    }


def select_runnable_recipes(
    account: Mapping[str, Any],
    inventory: Sequence[Mapping[str, Any]] | None = None,
    *,
    include_download: bool = True,
    include_unverified: bool = False,
    allow_needs_params: bool = False,
    auto_params: bool = True,
) -> dict[str, Any]:
    """Select runnable recipes or raise ``NoRunnableRecipesError`` when empty."""
    res = select_recipes_for_account(
        account,
        inventory,
        include_download=include_download,
        include_unverified=include_unverified,
        allow_needs_params=allow_needs_params,
        auto_params=auto_params,
    )
    if not res['ok']:
        raise NoRunnableRecipesError(
            res['error'], code=res['code'], selection=res
        )
    return res


def recipe_stats(
    platform_id: str,
    inventory: Sequence[Mapping[str, Any]] | None = None,
    *,
    auto_params: bool = True,
) -> dict[str, Any]:
    """Aggregate per-domain total/verified/runnable recipe counts."""
    platform = str(platform_id or '').strip()
    can_auto_params = bool(auto_params) and product_param_supported(platform)
    all_items = list_recipes() if inventory is None else list(inventory)
    items = [m for m in all_items if m.get('platform') == platform]

    def is_runnable(meta: Mapping[str, Any]) -> bool:
        return (
            meta.get('verified') is True
            and meta.get('unsupported') is not True
            and (not _needs_params(meta) or can_auto_params)
        )

    by_domain: dict[str, dict[str, int]] = {}
    for meta in items:
        if meta.get('error'):
            continue
        domains = [
            str(d).strip()
            for d in (meta.get('domains') or [])
            if str(d or '').strip()
        ]
        if not domains:
            continue
        for domain in domains:
            row = by_domain.setdefault(
                domain,
                {'total': 0, 'verified': 0, 'needs_params': 0, 'runnable': 0},
            )
            row['total'] += 1
            if meta.get('verified') is True:
                row['verified'] += 1
            if _needs_params(meta) and meta.get('verified') is not True:
                row['needs_params'] += 1
            if is_runnable(meta):
                row['runnable'] += 1

    usable = [m for m in items if not m.get('error')]
    return {
        'platform': platform,
        'total': len(usable),
        'verified': sum(1 for m in usable if m.get('verified') is True),
        'needs_params': sum(1 for m in usable if _needs_params(m)),
        'untagged': sum(1 for m in usable if not (m.get('domains') or [])),
        'runnable': sum(1 for m in usable if is_runnable(m)),
        'auto_params': can_auto_params,
        'by_domain': by_domain,
    }
