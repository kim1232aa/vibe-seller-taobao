"""Declarative step compiler for Taobao RPA recipes."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.taobao_collect import catalog
from app.taobao_collect.capabilities import (
    validate_capabilities,
    validate_context,
)
from app.taobao_collect.js_prelude import (
    expr_attribute,
    expr_click,
    expr_exists,
    expr_hover,
    expr_query_all,
    expr_read_value,
    expr_rect,
    expr_scroll,
    expr_text,
    expr_type,
    expr_user,
    fetch_file_expression,
)
from app.taobao_collect.models import (
    DEFAULT_TIMEOUT_MS,
    RPA_CODES,
    SUPPORTED_ACTIONS,
    RpaError,
    build_execution,
)


def _timeout_of(step: Mapping[str, Any], defaults: Mapping[str, Any]) -> int:
    raw = step.get('timeoutMs')
    try:
        val = int(raw) if raw is not None else 0
    except (TypeError, ValueError):
        val = 0
    if val > 0:
        return val
    return int(defaults.get('timeoutMs') or DEFAULT_TIMEOUT_MS)


def _is_login_guard(step: Mapping[str, Any]) -> bool:
    sid = str(step.get('id') or '').upper()
    desc = str(step.get('description') or '').upper()
    return 'LOGIN_REQUIRED' in sid or 'LOGIN_REQUIRED' in desc


def _is_optional(step: Mapping[str, Any]) -> bool:
    on_err = str(step.get('onError') or '').lower()
    if on_err == 'continue':
        return True
    if on_err == 'fail':
        return False
    return step.get('optional') is True


def _step_target(step: Mapping[str, Any]) -> Any:
    target = step.get('target')
    if target is not None:
        return target
    sel = str(step.get('selector') or '').strip()
    return [{'by': 'css', 'value': sel}] if sel else None


def _compile_condition(
    cond: Mapping[str, Any], step_id: str, timeout_ms: int
) -> dict[str, Any]:
    if isinstance(cond.get('not'), Mapping):
        return {
            'op': 'not',
            'cond': _compile_condition(cond['not'], step_id, timeout_ms),
            'as_condition': True,
            'optional': True,
            'step_id': step_id,
        }
    if isinstance(cond.get('allOf'), list):
        return {
            'op': 'allOf',
            'conditions': [
                _compile_condition(c, step_id, timeout_ms)
                for c in cond['allOf']
                if isinstance(c, Mapping)
            ],
            'as_condition': True,
            'optional': True,
            'step_id': step_id,
        }
    if isinstance(cond.get('anyOf'), list):
        return {
            'op': 'anyOf',
            'conditions': [
                _compile_condition(c, step_id, timeout_ms)
                for c in cond['anyOf']
                if isinstance(c, Mapping)
            ],
            'as_condition': True,
            'optional': True,
            'step_id': step_id,
        }
    kind = str(cond.get('kind') or 'element').lower()
    if kind == 'element':
        raw_t = cond.get('timeoutMs')
        cond_to = int(raw_t) if raw_t and int(raw_t) > 0 else timeout_ms
        return {
            'op': 'wait',
            'action': 'waitFor',
            'expr': expr_exists(_step_target(cond), cond.get('frame')),
            'expect': str(cond.get('state') or 'visible').lower(),
            'timeout_ms': cond_to,
            'optional': True,
            'as_condition': True,
            'step_id': step_id,
        }
    if kind == 'expression':
        return {
            'op': 'eval',
            'action': 'evaluate',
            'expr': expr_user(str(cond.get('expression') or 'return false;')),
            'as_condition': True,
            'optional': True,
            'step_id': step_id,
        }
    if kind == 'text':
        return {
            'op': 'textCondition',
            'action': 'assertText',
            'expr': expr_text(
                _step_target(cond),
                mode=str(cond.get('readMode') or 'textContent'),
                trim=cond.get('trim', True),
                frame=cond.get('frame'),
            ),
            'expect': str(cond.get('value') or ''),
            'mode': str(cond.get('match') or 'contains'),
            'as_condition': True,
            'optional': True,
            'step_id': step_id,
        }
    return {
        'op': 'urlCondition',
        'action': 'readPageUrl',
        'value': str(cond.get('value') or ''),
        'pattern': str(cond.get('pattern') or ''),
        'as_condition': True,
        'optional': True,
        'step_id': step_id,
    }


def _first_present(step: Mapping[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in step and step[key] is not None:
            return step[key]
    return None


def _compile_simple_eval(
    action: str,
    raw_action: str,
    step: Mapping[str, Any],
    step_id: str,
    optional: bool,
) -> dict[str, Any] | None:
    target = _step_target(step)
    frame = step.get('frame')
    if action == 'readtext':
        return {
            'op': 'eval',
            'action': raw_action,
            'expr': expr_text(
                target,
                mode=str(step.get('readMode') or 'textContent'),
                trim=step.get('trim', True),
                frame=frame,
            ),
            'output_key': str(step.get('outputKey') or ''),
            'require': True,
            'not_found_code': RPA_CODES['TARGET_NOT_AVAILABLE'],
            'not_found_message': f'Target not available for readText: {step_id}',
            'optional': optional,
            'step_id': step_id,
        }
    if action in {'evaluate', 'runscript'}:
        script = step.get('script') or step.get('expression') or 'return null;'
        return {
            'op': 'eval',
            'action': raw_action,
            'expr': expr_user(str(script)),
            'output_key': str(step.get('outputKey') or ''),
            'optional': optional,
            'step_id': step_id,
        }
    if action in {'scrollintoview', 'scrolltobottom'}:
        return {
            'op': 'eval',
            'action': raw_action,
            'expr': expr_scroll(
                target, frame, to_bottom=(action == 'scrolltobottom')
            ),
            'optional': True,
            'step_id': step_id,
        }
    if action == 'hover':
        return {
            'op': 'eval',
            'action': raw_action,
            'expr': expr_hover(target, frame),
            'optional': True,
            'step_id': step_id,
        }
    if action == 'readattribute':
        attr = str(step.get('attribute') or step.get('name') or '')
        return {
            'op': 'eval',
            'action': raw_action,
            'expr': expr_attribute(target, attr, frame),
            'output_key': str(step.get('outputKey') or ''),
            'require': True,
            'not_found_code': RPA_CODES['TARGET_NOT_AVAILABLE'],
            'optional': optional,
            'step_id': step_id,
        }
    if action == 'readvalue':
        return {
            'op': 'eval',
            'action': raw_action,
            'expr': expr_read_value(target, frame),
            'output_key': str(step.get('outputKey') or ''),
            'optional': True,
            'step_id': step_id,
        }
    if action == 'queryall':
        return {
            'op': 'eval',
            'action': raw_action,
            'expr': expr_query_all(
                target,
                container_selector=step.get('containerSelector'),
                fields=step.get('fields'),
                limit=int(step.get('limit') or 2000),
                frame=frame,
            ),
            'output_key': str(step.get('outputKey') or ''),
            'optional': optional,
            'step_id': step_id,
        }
    return None


def _compile_nested_list(
    items: Any,
    defaults: Mapping[str, Any],
    out: list[dict[str, Any]],
    prefix: str,
    recipe_id: str,
) -> None:
    for idx, nested in enumerate(items or []):
        _compile_action(nested, defaults, out, f'{prefix}[{idx}]', recipe_id)


def _compile_action(
    step: Any,
    defaults: Mapping[str, Any],
    out: list[dict[str, Any]],
    path: str,
    recipe_id: str,
) -> None:
    if not isinstance(step, Mapping):
        raise RpaError(
            f'Step at {path} must be an object',
            code=RPA_CODES['INVALID_DSL'],
            recipe_id=recipe_id,
            step_id=path,
        )
    raw_action = str(step.get('action') or '').strip()
    action = raw_action.lower()
    step_id = str(step.get('id') or '').strip() or f'{path}:{action}'
    optional = _is_optional(step)
    timeout_ms = _timeout_of(step, defaults)

    if action not in SUPPORTED_ACTIONS:
        raise RpaError(
            f'Unsupported action {raw_action!r} at step {step_id}',
            code=RPA_CODES['UNSUPPORTED_ACTION'],
            recipe_id=recipe_id,
            step_id=step_id,
        )

    if simple := _compile_simple_eval(
        action, raw_action, step, step_id, optional
    ):
        out.append(simple)
        return

    if action in {'goto', 'fetchfile'}:
        url = str(step.get('url') or '').strip()
        if not url:
            raise RpaError(
                f'{raw_action} step {step_id} missing url',
                code=RPA_CODES['INVALID_DSL'],
                recipe_id=recipe_id,
                step_id=step_id,
            )
        if action == 'goto':
            out.append({
                'op': 'goto',
                'action': raw_action,
                'url': url,
                'wait_until': str(step.get('waitUntil') or 'domcontentloaded'),
                'timeout_ms': timeout_ms,
                'optional': optional,
                'step_id': step_id,
            })
            for idx, sub in enumerate(step.get('after') or []):
                merged = {'optional': True, 'onError': 'continue', **sub}
                if isinstance(sub, Mapping) and sub.get('onError') == 'fail':
                    merged['optional'] = False
                _compile_action(
                    merged, defaults, out, f'{step_id}>after[{idx}]', recipe_id
                )
        else:
            out.append({
                'op': 'fetchfile',
                'action': raw_action,
                'url': url,
                'output_key': str(step.get('outputKey') or ''),
                'expr': fetch_file_expression(url),
                'timeout_ms': timeout_ms,
                'optional': optional,
                'step_id': step_id,
            })
        return

    if action in {'waittimeout', 'wait', 'sleep'}:
        raw_ms = step.get('ms')
        ms = int(raw_ms) if raw_ms and int(raw_ms) > 0 else timeout_ms
        out.append({
            'op': 'sleep',
            'action': raw_action,
            'ms': ms,
            'step_id': step_id,
        })
        return

    if action == 'readpageurl':
        out.append({
            'op': 'url',
            'action': raw_action,
            'output_key': str(step.get('outputKey') or ''),
            'optional': optional,
            'step_id': step_id,
        })
        return

    if action == 'waitfor':
        target = _step_target(step)
        out.append({
            'op': 'wait',
            'action': raw_action,
            'expr': expr_exists(target, step.get('frame')),
            'expect': str(step.get('state') or 'visible').lower(),
            'timeout_ms': timeout_ms,
            'optional': optional,
            'as_condition': False,
            'step_id': step_id,
        })
        return

    if action in {'click', 'clickandwait'}:
        target = _step_target(step)
        out.append({
            'op': 'click',
            'action': raw_action,
            'expr': expr_click(target, step.get('frame')),
            'rect_expr': expr_rect(target, step.get('frame')),
            'optional': optional,
            'step_id': step_id,
        })
        if action == 'clickandwait':
            raw_ms = step.get('ms')
            wait_ms = int(raw_ms) if raw_ms and int(raw_ms) > 0 else 1500
            out.append({
                'op': 'sleep',
                'action': raw_action,
                'ms': wait_ms,
                'step_id': f'{step_id}:wait',
            })
        return

    if action == 'assertelement':
        target = _step_target(step)
        login_guard = _is_login_guard(step)
        expect = str(step.get('state') or 'visible').lower()
        out.append({
            'op': 'assert',
            'action': raw_action,
            'expr': expr_exists(target, step.get('frame')),
            'expect': expect,
            'code': (
                RPA_CODES['LOGIN_REQUIRED']
                if login_guard
                else RPA_CODES['STEP_FAILED']
            ),
            'message': (
                f'LOGIN_REQUIRED at {step_id}: login prompt visible'
                if login_guard
                else f'Element assertion failed (expected {expect}): {step_id}'
            ),
            'is_login_guard': login_guard,
            'optional': False if login_guard else optional,
            'step_id': step_id,
        })
        return

    if action == 'asserttext':
        exp = _first_present(step, 'expect', 'text', 'value')
        out.append({
            'op': 'assertText',
            'action': raw_action,
            'expr': expr_text(
                _step_target(step),
                mode=str(step.get('readMode') or 'textContent'),
                trim=step.get('trim', True),
                frame=step.get('frame'),
            ),
            'expect': '' if exp is None else str(exp),
            'mode': str(
                step.get('match')
                or ('contains' if step.get('contains') else 'equals')
            ),
            'optional': optional,
            'step_id': step_id,
        })
        return

    if action in {'when', 'if'}:
        then_ops: list[dict[str, Any]] = []
        _compile_nested_list(
            step.get('then'), defaults, then_ops, f'{step_id}>then', recipe_id
        )
        else_ops: list[dict[str, Any]] = []
        if action == 'if':
            _compile_nested_list(
                step.get('else'),
                defaults,
                else_ops,
                f'{step_id}>else',
                recipe_id,
            )
        out.append({
            'op': 'branch',
            'action': raw_action,
            'cond': _compile_condition(
                step.get('condition') or {}, step_id, timeout_ms
            ),
            'ops': then_ops,
            'else_ops': else_ops,
            'step_id': step_id,
        })
        return

    if action == 'while':
        body_steps = step.get('do') or step.get('steps') or step.get('body')
        body_ops: list[dict[str, Any]] = []
        _compile_nested_list(
            body_steps, defaults, body_ops, f'{step_id}>do', recipe_id
        )
        max_iter = int(step.get('maxIterations') or 20)
        out.append({
            'op': 'loop',
            'action': raw_action,
            'cond': _compile_condition(
                step.get('condition') or {}, step_id, timeout_ms
            ),
            'ops': body_ops,
            'max_iterations': max_iter if max_iter > 0 else 20,
            'step_id': step_id,
        })
        return

    if action in {'type', 'fill'}:
        text = _first_present(step, 'value', 'text', 'input')
        out.append({
            'op': 'eval',
            'action': raw_action,
            'expr': expr_type(_step_target(step), text, step.get('frame')),
            'require': True,
            'not_found_code': RPA_CODES['TARGET_NOT_AVAILABLE'],
            'not_found_message': f'Target not available for {action}: {step_id}',
            'optional': optional,
            'step_id': step_id,
        })
        _compile_nested_list(
            step.get('after'), defaults, out, f'{step_id}>after', recipe_id
        )
        return

    if action == 'waitforloadstate':
        out.append({
            'op': 'loadState',
            'action': raw_action,
            'state': str(step.get('state') or step.get('loadState') or 'load'),
            'timeout_ms': timeout_ms,
            'optional': optional,
            'step_id': step_id,
        })
        return

    if action == 'press':
        out.append({
            'op': 'press',
            'action': raw_action,
            'key': str(step.get('key') or step.get('value') or 'Enter'),
            'optional': optional,
            'step_id': step_id,
        })
        return

    if action == 'downloadfile':
        target = _step_target(step)
        out.append({
            'op': 'download',
            'action': raw_action,
            'expr': expr_click(target, step.get('frame')) if target else '',
            'rect_expr': (
                expr_rect(target, step.get('frame')) if target else ''
            ),
            'output_key': str(step.get('outputKey') or ''),
            'save_name': str(
                step.get('fileName') or step.get('saveName') or ''
            ),
            'timeout_ms': int(step.get('timeoutMs') or 60_000),
            'optional': optional,
            'step_id': step_id,
        })


def compile_execution(
    dsl_input: Any,
    *,
    start: str | None = None,
    end: str | None = None,
    now: Any = None,
    params: Mapping[str, Any] | None = None,
    run_id: str | None = None,
) -> dict[str, Any]:
    """Compile a declarative recipe into an executable operation list."""
    exec_plan = build_execution(
        dsl_input,
        start=start,
        end=end,
        now=now,
        params=params,
        run_id=run_id,
    )
    dsl = exec_plan['dsl']
    recipe_id = str(dsl.get('id') or '')
    coll = dsl.get('collection') or {}
    before_caps, after_caps = validate_capabilities(coll, recipe_id)
    validate_context(before_caps, exec_plan['vars'])

    ops: list[dict[str, Any]] = []
    defaults = exec_plan['defaults']
    gap = int(defaults.get('stepGapMs') or 0)
    steps = exec_plan['steps']
    for idx, step in enumerate(steps):
        _compile_action(step, defaults, ops, f'step[{idx}]', recipe_id)
        if gap > 0 and idx < len(steps) - 1:
            sid = (
                str(step.get('id') or f'step[{idx}]')
                if isinstance(step, Mapping)
                else f'step[{idx}]'
            )
            ops.append({
                'op': 'sleep',
                'action': 'stepGap',
                'ms': gap,
                'step_id': f'{sid}:gap',
            })

    tpl = dsl.get('raw', {}).get('template') or {}
    raw_dsl = dsl.get('raw') or {}
    raw_domains = raw_dsl.get('domains') if isinstance(raw_dsl, Mapping) else ()
    domains_list = raw_domains if isinstance(raw_domains, list | tuple) else ()
    catalog_contract = catalog.recipe_catalog_contract(
        recipe_id,
        platform=str(dsl.get('platform') or ''),
        domains=domains_list,
        verified=(raw_dsl.get('verified') is True)
        if isinstance(raw_dsl, Mapping)
        else False,
    )
    if not catalog_contract['domains_valid']:
        bad = '、'.join(catalog_contract['invalid_domains'])
        raise RpaError(
            f'Recipe {recipe_id} declares disallowed domain(s): {bad}',
            code=RPA_CODES['INVALID_DOMAIN'],
            recipe_id=recipe_id,
        )
    declared_artifacts = (
        (coll.get('artifacts') if isinstance(coll, Mapping) else None)
        or (tpl.get('artifacts') if isinstance(tpl, Mapping) else None)
        or []
    )
    return {
        'dsl_id': recipe_id,
        'recipe_id': recipe_id,
        'dsl': dsl,
        'ops': ops,
        'window': exec_plan['window'],
        'defaults': defaults,
        'declared_artifacts': declared_artifacts,
        'params': exec_plan['vars'],
        'preprocess': before_caps,
        'postprocess': after_caps,
        'catalog_contract': catalog_contract,
    }
