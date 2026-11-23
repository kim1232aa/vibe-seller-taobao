#!/usr/bin/env python3
"""Declarative SYCM recipe loader, validator, and query-anchor binder.

Discovers sanitized built-in recipes under ``../recipes/`` as well as optional
external recipes from ``QIANNIU_SYCM_DSL_DIR`` or ``--recipes-dir``.
Built-in recipes take precedence over external files sharing the same ``id``.
"""

from __future__ import annotations

import argparse
from collections.abc import Iterable, Mapping
from datetime import date
import json
import os
from pathlib import Path
import re
import sys
from typing import Any

_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

from sycm_metrics import build_trailing_window_query  # noqa: E402

ENV_RECIPES_DIR = 'QIANNIU_SYCM_DSL_DIR'
BUILTIN_RECIPES_DIR = Path(__file__).resolve().parent.parent / 'recipes'

_PLACEHOLDER_RE = re.compile(r'\$\{([A-Za-z_$][\w$]*)\}|\{([A-Za-z_$][\w$]*)\}')

SUPPORTED_RECIPE_ACTIONS = frozenset({
    'goto',
    'waittimeout',
    'wait',
    'sleep',
    'waitfor',
    'readpageurl',
    'readtext',
    'click',
    'assertelement',
    'when',
    'evaluate',
    'fetchfile',
    'downloadfile',
    'runscript',
    'scrollintoview',
    'scrolltobottom',
    'type',
    'fill',
    'hover',
    'readattribute',
    'readvalue',
    'queryall',
    'asserttext',
    'clickandwait',
    'waitforloadstate',
    'press',
    'if',
    'while',
})


class RecipeValidationError(ValueError):
    """Raised when a declarative SYCM recipe fails schema validation."""


def resolve_external_recipes_dir(
    recipes_dir: str | Path | None = None,
) -> Path | None:
    """Resolve optional external recipe dir from arg or QIANNIU_SYCM_DSL_DIR."""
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


def _iter_steps(steps: Iterable[Any]) -> Iterable[dict[str, Any]]:
    for step in steps:
        if not isinstance(step, Mapping):
            raise RecipeValidationError('recipe step must be an object')
        yield dict(step)
        for branch in ('after', 'then', 'else', 'do', 'steps'):
            nested = step.get(branch)
            if nested is not None:
                if not isinstance(nested, list):
                    raise RecipeValidationError(f'step.{branch} must be a list')
                yield from _iter_steps(nested)


def validate_recipe(
    raw: Any,
    source_path: Path | None = None,
    *,
    origin: str = 'builtin',
) -> dict[str, Any]:
    """Validate a declarative SYCM recipe and return normalized metadata."""
    loc = f' ({source_path})' if source_path else ''
    if not isinstance(raw, Mapping):
        raise RecipeValidationError(f'recipe must be a JSON object{loc}')
    recipe_id = str(raw.get('id') or '').strip()
    if not recipe_id:
        raise RecipeValidationError(f'recipe missing non-empty id{loc}')
    platform = str(raw.get('platform') or '').strip()
    if not platform:
        raise RecipeValidationError(
            f'recipe {recipe_id!r} missing platform{loc}'
        )
    template = raw.get('template')
    if not isinstance(template, Mapping):
        raise RecipeValidationError(
            f'recipe {recipe_id!r} missing template object{loc}'
        )
    steps = template.get('steps')
    if not isinstance(steps, list) or not steps:
        raise RecipeValidationError(
            f'recipe {recipe_id!r} must define non-empty template.steps{loc}'
        )

    has_login_guard = False
    uses_same_origin_xhr = False
    for step in _iter_steps(steps):
        action = str(step.get('action') or '').strip().lower()
        if not action:
            raise RecipeValidationError(
                f'recipe {recipe_id!r} has step missing action{loc}'
            )
        if action not in SUPPORTED_RECIPE_ACTIONS:
            raise RecipeValidationError(
                f'recipe {recipe_id!r} uses unsupported action {action!r}{loc}'
            )
        if action == 'goto' and not str(step.get('url') or '').strip():
            raise RecipeValidationError(
                f'recipe {recipe_id!r} goto step missing url{loc}'
            )
        step_id = str(step.get('id') or '')
        desc = str(step.get('description') or '')
        if 'LOGIN_REQUIRED' in step_id or 'LOGIN_REQUIRED' in desc:
            has_login_guard = True
        if action == 'evaluate':
            expr = str(step.get('expression') or '')
            if 'XMLHttpRequest' in expr and 'withCredentials' in expr:
                uses_same_origin_xhr = True

    collection = raw.get('collection')
    if collection is not None and not isinstance(collection, Mapping):
        raise RecipeValidationError(
            f'recipe {recipe_id!r} collection must be an object{loc}'
        )
    coll = collection if isinstance(collection, Mapping) else {}
    schedule = coll.get('schedule') or {}
    if not isinstance(schedule, Mapping):
        raise RecipeValidationError(
            f'recipe {recipe_id!r} collection.schedule must be an object{loc}'
        )
    sched_mode = str(schedule.get('mode') or 'trailing_window').strip().lower()
    sched_days = int(schedule.get('days') or 30)
    query_anchor = str(schedule.get('query_anchor') or 'end').strip().lower()
    if query_anchor not in {'start', 'end'}:
        raise RecipeValidationError(
            f'recipe {recipe_id!r} invalid query_anchor {query_anchor!r}{loc}'
        )
    artifacts_raw = coll.get('artifacts') or []
    if not isinstance(artifacts_raw, list):
        raise RecipeValidationError(
            f'recipe {recipe_id!r} collection.artifacts must be a list{loc}'
        )
    artifacts = [
        k
        for a in artifacts_raw
        if isinstance(a, Mapping)
        and (k := str(a.get('output_key') or a.get('outputKey') or '').strip())
    ]
    domains = [
        str(d).strip() for d in (raw.get('domains') or []) if str(d).strip()
    ]
    return {
        'id': recipe_id,
        'platform': platform,
        'description': str(
            raw.get('description') or template.get('description') or ''
        ),
        'domains': domains,
        'schedule_mode': sched_mode,
        'days': sched_days,
        'query_anchor': query_anchor,
        'artifacts': artifacts,
        'has_login_guard': has_login_guard,
        'uses_same_origin_xhr': uses_same_origin_xhr,
        'verified': raw.get('verified') is True,
        'origin': origin,
        'file': str(source_path) if source_path else '',
    }


def _scan_recipe_dir(
    root: Path, origin: str, by_id: dict[str, dict[str, Any]]
) -> None:
    if not root.is_dir():
        return
    for path in sorted(root.rglob('*.json')):
        raw = json.loads(path.read_text(encoding='utf-8'))
        meta = validate_recipe(raw, source_path=path, origin=origin)
        if meta['id'] not in by_id:
            by_id[meta['id']] = {'meta': meta, 'raw': raw}


def list_recipes(recipes_dir: str | Path | None = None) -> list[dict[str, Any]]:
    """Discover and validate built-in + optional external SYCM recipes."""
    by_id: dict[str, dict[str, Any]] = {}
    _scan_recipe_dir(BUILTIN_RECIPES_DIR, 'builtin', by_id)
    if (ext_dir := resolve_external_recipes_dir(recipes_dir)) is not None:
        _scan_recipe_dir(ext_dir, 'external', by_id)
    items = [entry['meta'] for entry in by_id.values()]
    items.sort(key=lambda item: (item['platform'], item['id']))
    return items


def load_recipe(
    recipe_id: str, recipes_dir: str | Path | None = None
) -> dict[str, Any] | None:
    """Load and validate a single SYCM recipe by id (builtin wins)."""
    want = str(recipe_id or '').strip()
    if not want:
        return None
    by_id: dict[str, dict[str, Any]] = {}
    _scan_recipe_dir(BUILTIN_RECIPES_DIR, 'builtin', by_id)
    if (ext_dir := resolve_external_recipes_dir(recipes_dir)) is not None:
        _scan_recipe_dir(ext_dir, 'external', by_id)
    return by_id.get(want)


def _fill_placeholders(node: Any, vars_map: Mapping[str, str]) -> Any:
    if isinstance(node, str):
        return _PLACEHOLDER_RE.sub(
            lambda m: vars_map.get(m.group(1) or m.group(2) or '', m.group(0)),
            node,
        )
    if isinstance(node, list):
        return [_fill_placeholders(item, vars_map) for item in node]
    if isinstance(node, Mapping):
        return {k: _fill_placeholders(v, vars_map) for k, v in node.items()}
    return node


def _find_placeholders(node: Any) -> list[str]:
    found: list[str] = []
    if isinstance(node, str):
        found.extend(m.group(0) for m in _PLACEHOLDER_RE.finditer(node))
    elif isinstance(node, list):
        for item in node:
            found.extend(_find_placeholders(item))
    elif isinstance(node, Mapping):
        for value in node.values():
            found.extend(_find_placeholders(value))
    return sorted(set(found))


def compile_recipe_query(
    recipe: Mapping[str, Any],
    *,
    days: int | None = None,
    start: date | str | None = None,
    end: date | str | None = None,
    as_of: date | str | None = None,
) -> dict[str, Any]:
    """Bind schedule query parameters into a validated declarative recipe."""
    meta = validate_recipe(recipe)
    query = build_trailing_window_query(
        days=days if days is not None else meta['days'],
        start=start,
        end=end,
        as_of=as_of,
        query_anchor=meta['query_anchor'],
        mode=meta['schedule_mode'],
    )
    vars_map = {
        'dateRange': query['date_range_encoded'],
        'start': query['query_start'],
        'end': query['query_end'],
        'startDate': query['query_start'],
        'endDate': query['query_end'],
    }
    filled = _fill_placeholders(recipe['template']['steps'], vars_map)
    if unresolved := _find_placeholders(filled):
        raise RecipeValidationError(
            f'recipe {meta["id"]!r} unresolved: {", ".join(unresolved)}'
        )
    return {'meta': meta, 'query': query, 'steps': filled}


def main(argv: list[str] | None = None) -> None:
    """CLI entrypoint for listing, validating, and compiling SYCM recipes."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument(
        '--recipes-dir',
        help=f'optional external recipe dir (overrides {ENV_RECIPES_DIR})',
    )
    ap.add_argument('--id', help='inspect or compile a single recipe id')
    ap.add_argument(
        '--compile', action='store_true', help='bind anchor query into steps'
    )
    ap.add_argument('--days', type=int)
    ap.add_argument('--today', help='reference date YYYY-MM-DD')
    args = ap.parse_args(argv)

    if args.id:
        entry = load_recipe(args.id, recipes_dir=args.recipes_dir)
        if entry is None:
            raise SystemExit(f'error: recipe not found: {args.id}')
        out = (
            compile_recipe_query(entry['raw'], days=args.days, as_of=args.today)
            if args.compile
            else entry['meta']
        )
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return

    items = list_recipes(recipes_dir=args.recipes_dir)
    print(json.dumps(items, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
