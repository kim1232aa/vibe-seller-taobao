"""Core models, codes, window math, and placeholder substitution for RPA."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
import json
import re
from typing import Any
import uuid

CdpSend = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]
Sleep = Callable[[float], Awaitable[None]]
Clock = Callable[[], float]

DEFAULT_TIMEOUT_MS = 15_000
DEFAULT_RUN_TIMEOUT_MS = 600_000
_DEFAULT_EXEC_KEYS = frozenset({
    'timeoutMs',
    'retries',
    'continueOnError',
    'stepGapMs',
})
_PLACEHOLDER_RE = re.compile(r'\$\{([A-Za-z_$][\w$]*)\}|\{([A-Za-z_$][\w$]*)\}')

CORE_ACTIONS: frozenset[str] = frozenset({
    'goto',
    'waittimeout',
    'waitfor',
    'readpageurl',
    'readtext',
    'click',
    'assertelement',
    'when',
    'evaluate',
    'fetchfile',
})

SUPPORTED_ACTIONS: frozenset[str] = CORE_ACTIONS | frozenset({
    'wait',
    'sleep',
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

SUPPORTED_CAPABILITIES: frozenset[str] = frozenset({
    'pdd_decrypt',
    'inventory_context',
    'inventory_capture',
    'sycm_shop_context',
    'sycm_top',
})

RPA_CODES: dict[str, str] = {
    'LOGIN_REQUIRED': 'LOGIN_REQUIRED',
    'STEP_FAILED': 'STEP_FAILED',
    'UNSUPPORTED': 'UNSUPPORTED_ACTION',
    'UNSUPPORTED_ACTION': 'UNSUPPORTED_ACTION',
    'UNSUPPORTED_CAPABILITY': 'UNSUPPORTED_CAPABILITY',
    'TIMEOUT': 'STEP_TIMEOUT',
    'STEP_TIMEOUT': 'STEP_TIMEOUT',
    'NO_DRIVER': 'NO_DRIVER',
    'INVALID_DSL': 'INVALID_DSL',
    'TARGET_NOT_AVAILABLE': 'TARGET_NOT_AVAILABLE',
    'NO_RUNNABLE_RECIPES': 'NO_RUNNABLE_RECIPES',
    'PDD_FONT_DECRYPT_FAILED': 'PDD_FONT_DECRYPT_FAILED',
    'PROTECTED_DATA_UNSUPPORTED': 'PROTECTED_DATA_UNSUPPORTED',
    'INVENTORY_CAPTURE_FAILED': 'INVENTORY_CAPTURE_FAILED',
    'SYCM_TOP_PARSE_FAILED': 'SYCM_TOP_PARSE_FAILED',
    'INVALID_DOMAIN': 'INVALID_DOMAIN',
    'UNKNOWN_METRIC_ID': 'UNKNOWN_METRIC_ID',
    'CATALOG_VALIDATION_FAILED': 'CATALOG_VALIDATION_FAILED',
    'RESTRICTED_ACCESS': 'RESTRICTED_ACCESS',
}


class RpaError(Exception):
    """Structured error carrying error code, recipe id, and step id."""

    def __init__(
        self,
        message: str,
        *,
        code: str = RPA_CODES['STEP_FAILED'],
        recipe_id: str = '',
        step_id: str = '',
        unresolved: list[str] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.recipe_id = recipe_id
        self.step_id = step_id
        self.unresolved = list(unresolved or [])


@dataclass(frozen=True)
class RpaResult:
    """Structured outcome of running a declarative recipe."""

    ok: bool
    code: str
    recipe_id: str
    step_id: str = ''
    error: str = ''
    outputs: dict[str, Any] = field(default_factory=dict)
    artifacts: list[dict[str, Any]] = field(default_factory=list)
    final_url: str = ''
    window: dict[str, str] = field(default_factory=dict)
    steps: list[dict[str, Any]] = field(default_factory=list)
    preprocess: dict[str, Any] = field(default_factory=dict)
    postprocess: dict[str, Any] = field(default_factory=dict)

    @property
    def dsl_id(self) -> str:
        """Alias matching upstream ``dslId`` naming."""
        return self.recipe_id


def _as_date(value: date | datetime | None) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return datetime.now().date()


def trailing_window(
    now: date | datetime | None = None, days: int = 30
) -> dict[str, Any]:
    """Return trailing *days* complete calendar days ending yesterday."""
    n = int(days) if int(days) > 0 else 30
    ref = _as_date(now)
    return {
        'start': (ref - timedelta(days=n)).isoformat(),
        'end': (ref - timedelta(days=1)).isoformat(),
        'days': n,
    }


def _normalize_params(params: Mapping[str, Any] | None, run_id: str) -> dict:
    extra: dict[str, Any] = {'runId': run_id, 'id': run_id}
    if isinstance(params, Mapping):
        extra.update(params)
    raw_ids = extra.get('productIds')
    if isinstance(raw_ids, list | tuple):
        cleaned = [str(x).strip() for x in raw_ids if str(x or '').strip()]
        extra['productIdsLines'] = '\n'.join(cleaned)
        extra['productIdsComma'] = ','.join(cleaned)
        extra['productIds'] = extra['productIdsComma']
        if cleaned and 'productId' not in extra:
            extra['productId'] = cleaned[0]
    elif isinstance(raw_ids, str) and raw_ids.strip():
        lines = [x.strip() for x in re.split(r'[\s,，]+', raw_ids) if x.strip()]
        extra.setdefault('productIdsLines', '\n'.join(lines))
        extra.setdefault('productIdsComma', ','.join(lines))
        if lines and 'productId' not in extra:
            extra['productId'] = lines[0]
    elif extra.get('productId'):
        pid = str(extra['productId']).strip()
        extra.setdefault('productIds', pid)
        extra.setdefault('productIdsLines', pid)
        extra.setdefault('productIdsComma', pid)
    return extra


def _seed_template_defaults(defaults: Mapping[str, Any]) -> dict[str, Any]:
    seeded: dict[str, Any] = {}
    nested = defaults.get('params')
    if isinstance(nested, Mapping):
        for k, v in nested.items():
            seeded[str(k)] = v
    for k, v in defaults.items():
        if k in _DEFAULT_EXEC_KEYS or k == 'params':
            continue
        if isinstance(v, str | int | float | bool):
            seeded[str(k)] = v
    return seeded


def _apply_schema_defaults(
    spec: Mapping[str, Any], local_vals: dict[str, Any]
) -> None:
    schema = spec.get('parameterSchema')
    if not isinstance(schema, Mapping):
        return
    req = set(schema.get('required') or [])
    props = schema.get('properties')
    if not isinstance(props, Mapping):
        return
    for prop_name, prop_spec in props.items():
        if (
            prop_name not in req
            and prop_name not in local_vals
            and isinstance(prop_spec, Mapping)
            and 'default' in prop_spec
        ):
            local_vals[prop_name] = prop_spec['default']


def condition_values(
    dsl: Mapping[str, Any],
    *,
    start: str = '',
    end: str = '',
    extra: Mapping[str, Any] | None = None,
    defaults: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Resolve ``conditions`` and ``template.defaults`` placeholder bindings."""
    out: dict[str, Any] = {}
    if isinstance(defaults, Mapping):
        out.update(_seed_template_defaults(defaults))
    vals = (
        {str(k): v for k, v in extra.items()}
        if isinstance(extra, Mapping)
        else {}
    )
    out.update(vals)
    cond = dsl.get('conditions')
    cond_map = cond if isinstance(cond, Mapping) else {}

    for spec in cond_map.values():
        if not isinstance(spec, Mapping):
            continue
        kind = str(spec.get('kind') or '').lower()
        local_vals: dict[str, Any] = dict(out)
        if kind in {'range', 'window'}:
            local_vals['start'] = start
            local_vals['end'] = end
            local_vals['encoded'] = f'{start}%7C{end}'
        elif kind in {'day', 'date'}:
            local_vals['day'] = end
            local_vals['date'] = end
        elif kind == 'days':
            raw_days = spec.get('days')
            local_vals['days'] = str(
                int(raw_days) if raw_days is not None else 30
            )
        _apply_schema_defaults(spec, local_vals)
        out.update(local_vals)
        bindings = spec.get('bindings')
        if isinstance(bindings, Mapping):
            for placeholder, ref in bindings.items():
                name = (
                    str(placeholder)
                    .replace('{', '')
                    .replace('}', '')
                    .lstrip('$')
                    .strip()
                )
                if not name:
                    continue
                ref_key = re.sub(
                    r'^\$(?:condition|filter|run)\.',
                    '',
                    str(ref or '').strip(),
                ).lstrip('$')
                if ref_key and ref_key in local_vals:
                    out[name] = local_vals[ref_key]
                elif name in local_vals:
                    out[name] = local_vals[name]

    if 'start' not in out and start:
        out['start'] = start
    if 'end' not in out and end:
        out['end'] = end
    if 'encoded' not in out and start and end:
        out['encoded'] = f'{start}%7C{end}'
    return out


def fill_template(value: Any, vars_map: Mapping[str, Any]) -> Any:
    """Recursively substitute ``{name}`` and ``${name}`` placeholders."""
    if isinstance(value, str):
        return _PLACEHOLDER_RE.sub(
            lambda m: (
                str(vars_map[key])
                if (key := (m.group(1) or m.group(2) or '')) in vars_map
                else m.group(0)
            ),
            value,
        )
    if isinstance(value, list):
        return [fill_template(item, vars_map) for item in value]
    if isinstance(value, Mapping):
        return {k: fill_template(v, vars_map) for k, v in value.items()}
    return value


def unresolved_placeholders(value: Any) -> list[str]:
    """Collect deduplicated unresolved ``{name}``/``${name}`` placeholders."""
    found: list[str] = []

    def _walk(node: Any) -> None:
        if isinstance(node, str):
            for m in _PLACEHOLDER_RE.finditer(node):
                if (tok := m.group(0)) not in found:
                    found.append(tok)
        elif isinstance(node, list):
            for item in node:
                _walk(item)
        elif isinstance(node, Mapping):
            for v in node.values():
                _walk(v)

    _walk(value)
    return found


def parse_dsl(raw: Any) -> dict[str, Any]:
    """Validate and normalize a declarative recipe object or JSON string."""
    dsl = raw
    if isinstance(raw, str):
        try:
            dsl = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise RpaError(
                f'DSL is not valid JSON: {exc}',
                code=RPA_CODES['INVALID_DSL'],
            ) from exc
    if not isinstance(dsl, Mapping):
        raise RpaError(
            'DSL must be a JSON object', code=RPA_CODES['INVALID_DSL']
        )
    tpl = dsl.get('template')
    tpl_map = tpl if isinstance(tpl, Mapping) else {}
    recipe_id = str(dsl.get('id') or tpl_map.get('name') or '').strip()
    steps = tpl_map.get('steps')
    if steps is None:
        steps = dsl.get('steps')
    if not isinstance(steps, list) or not steps:
        raise RpaError(
            f'DSL {recipe_id or "(missing id)"} has no steps',
            code=RPA_CODES['INVALID_DSL'],
            recipe_id=recipe_id,
        )
    raw_defaults = tpl_map.get('defaults')
    if not isinstance(raw_defaults, Mapping):
        raw_defaults = dsl.get('defaults')
    defaults = {
        'timeoutMs': DEFAULT_TIMEOUT_MS,
        'retries': 0,
        'continueOnError': False,
        'stepGapMs': 0,
        **(raw_defaults if isinstance(raw_defaults, Mapping) else {}),
    }
    return {
        'id': recipe_id,
        'platform': str(dsl.get('platform') or ''),
        'description': str(
            dsl.get('description') or tpl_map.get('description') or ''
        ),
        'conditions': dsl.get('conditions') or {},
        'defaults': defaults,
        'steps': steps,
        'collection': dsl.get('collection') or {},
        'raw': dict(dsl),
    }


def dsl_window(
    dsl: Mapping[str, Any], now: date | datetime | None = None
) -> dict[str, Any]:
    """Compute default trailing window from ``collection.schedule.days``."""
    coll = dsl.get('collection')
    sched = coll.get('schedule') if isinstance(coll, Mapping) else None
    raw_days = sched.get('days') if isinstance(sched, Mapping) else 30
    days = int(raw_days) if raw_days and int(raw_days) > 0 else 30
    return trailing_window(now, days)


def build_execution(
    dsl_input: Any,
    *,
    start: str | None = None,
    end: str | None = None,
    now: date | datetime | None = None,
    params: Mapping[str, Any] | None = None,
    run_id: str | None = None,
) -> dict[str, Any]:
    """Bind schedule dates, conditions, and defaults into recipe steps."""
    dsl = (
        dict(dsl_input)
        if isinstance(dsl_input, Mapping)
        and isinstance(dsl_input.get('raw'), Mapping)
        and 'steps' in dsl_input
        and 'defaults' in dsl_input
        else parse_dsl(dsl_input)
    )
    recipe_id = str(dsl.get('id') or '')
    win = (
        {'start': str(start), 'end': str(end), 'days': 0}
        if start and end
        else dsl_window(dsl, now)
    )
    rid = run_id or f'run_{uuid.uuid4().hex[:8]}'
    extra = _normalize_params(params, rid)
    coll = dsl.get('collection') or {}
    sched = coll.get('schedule') if isinstance(coll, Mapping) else {}
    sched_map = sched if isinstance(sched, Mapping) else {}
    mode = str(sched_map.get('mode') or '').lower()
    anchor_first = str(sched_map.get('query_anchor') or 'end').lower() == (
        'start'
    )
    anchor_day = win['start'] if anchor_first else win['end']
    single_day = mode in {'trailing_window', 'per_day', 'snapshot'}
    q_start = anchor_day if single_day else win['start']
    q_end = anchor_day if single_day else win['end']
    vars_map = condition_values(
        dsl,
        start=q_start,
        end=q_end,
        extra=extra,
        defaults=dsl.get('defaults'),
    )
    steps = fill_template(dsl['steps'], vars_map)
    leftover = unresolved_placeholders(steps)
    if leftover:
        raise RpaError(
            f'DSL {recipe_id} has unresolved placeholders: '
            f'{" ".join(leftover)}',
            code=RPA_CODES['INVALID_DSL'],
            recipe_id=recipe_id,
            unresolved=leftover,
        )
    return {
        'dsl': dsl,
        'steps': steps,
        'vars': vars_map,
        'window': {'start': win['start'], 'end': win['end']},
        'query': {'start': q_start, 'end': q_end, 'single_day': single_day},
        'defaults': dsl['defaults'],
    }
