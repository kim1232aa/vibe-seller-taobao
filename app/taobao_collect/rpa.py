"""Python declarative Taobao RPA CDP step executor.

Executes compiled recipe step lists step-by-step against an injected CDP
``send`` transport and millisecond ``sleep`` function. Re-exports compiler and
selection APIs for callers importing from ``app.taobao_collect.rpa``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import date, datetime
from pathlib import Path
import re
import time
from typing import Any

from app.taobao_collect.artifacts import (
    artifact_status,
    collect_artifacts,
    extract_eval_output,
    list_downloads,
    make_temp_download_dir,
    match_text_condition,
    output_name_hint,
    state_match,
    unwrap_cdp_eval,
    write_fetch_file,
)
from app.taobao_collect.compiler import compile_execution
from app.taobao_collect.js_prelude import AUTO_DOWNLOAD_MENU_EXPR
from app.taobao_collect.models import (
    CORE_ACTIONS,
    DEFAULT_RUN_TIMEOUT_MS,
    DEFAULT_TIMEOUT_MS,
    RPA_CODES,
    SUPPORTED_ACTIONS,
    SUPPORTED_CAPABILITIES,
    CdpSend,
    Clock,
    RpaError,
    RpaResult,
    Sleep,
    build_execution,
    condition_values,
    dsl_window,
    fill_template,
    parse_dsl,
    trailing_window,
    unresolved_placeholders,
)
from app.taobao_collect.selection import (
    BUILTIN_RECIPES_DIR,
    COLLECTION_DOMAINS,
    ENV_RECIPES_DIR,
    PRODUCT_PARAM_PLATFORMS,
    NoRunnableRecipesError,
    list_recipes,
    load_recipe,
    product_param_supported,
    read_recipe_meta,
    recipe_stats,
    select_recipes_for_account,
    select_runnable_recipes,
)

__all__ = [
    'BUILTIN_RECIPES_DIR',
    'COLLECTION_DOMAINS',
    'CORE_ACTIONS',
    'CdpSend',
    'Clock',
    'ENV_RECIPES_DIR',
    'NoRunnableRecipesError',
    'PRODUCT_PARAM_PLATFORMS',
    'RPA_CODES',
    'RpaError',
    'RpaResult',
    'SUPPORTED_ACTIONS',
    'SUPPORTED_CAPABILITIES',
    'Sleep',
    'artifact_status',
    'build_execution',
    'collect_artifacts',
    'compile_execution',
    'condition_values',
    'dsl_window',
    'fill_template',
    'list_recipes',
    'load_recipe',
    'output_name_hint',
    'parse_dsl',
    'product_param_supported',
    'read_recipe_meta',
    'recipe_stats',
    'run_dsl',
    'run_ops',
    'select_recipes_for_account',
    'select_runnable_recipes',
    'trailing_window',
    'unresolved_placeholders',
    'write_fetch_file',
]

_POLL_INTERVAL_MS = 200.0


async def _sleep_ms(ms: float) -> None:
    """Default millisecond sleep converting ms to seconds."""
    await asyncio.sleep(max(0.0, float(ms)) / 1000.0)


class _OpRunner:
    """Per-run execution state bound to one CDP transport and clock."""

    def __init__(
        self,
        compiled: Mapping[str, Any],
        *,
        send: CdpSend,
        sleep: Sleep,
        clock: Clock,
        download_dir: str | Path | None,
        timeout_ms: int,
    ) -> None:
        self.compiled = compiled
        self.recipe_id = str(
            compiled.get('recipe_id') or compiled.get('dsl_id') or ''
        )
        self.window = dict(compiled.get('window') or {})
        self.send = send
        self.sleep = sleep
        self.clock = clock
        self.outputs: dict[str, Any] = {}
        self.trace: list[dict[str, Any]] = []
        self.final_url = ''
        self.dl_dir = Path(download_dir) if download_dir else None
        self.download_ready = False
        self.start_t = clock()
        self.virtual_ms = 0.0
        self.budget_ms = float(
            timeout_ms if timeout_ms > 0 else DEFAULT_RUN_TIMEOUT_MS
        )

    def _elapsed_ms(self) -> float:
        return max((self.clock() - self.start_t) * 1000.0, self.virtual_ms)

    async def _pause(self, ms: float) -> None:
        val = max(0.0, float(ms))
        await self.sleep(val)
        self.virtual_ms += val

    async def _eval(self, expr: str, *, step_id: str) -> Any:
        try:
            reply = await self.send(
                'Runtime.evaluate', {'expression': expr, 'returnByValue': True}
            )
        except Exception as exc:
            raise RpaError(
                f'CDP Runtime.evaluate failed at {step_id}: {exc}',
                code=RPA_CODES['STEP_FAILED'],
                recipe_id=self.recipe_id,
                step_id=step_id,
            ) from exc
        return unwrap_cdp_eval(reply)

    async def _read_url(self, step_id: str) -> str:
        try:
            val = await self._eval('location.href', step_id=step_id)
            if isinstance(val, str) and val:
                self.final_url = val
        except RpaError:
            pass
        return self.final_url

    async def _ensure_dl_dir(self, step_id: str) -> Path:
        if self.dl_dir is None:
            self.dl_dir = await asyncio.to_thread(make_temp_download_dir)
        if self.download_ready:
            return self.dl_dir
        self.dl_dir.mkdir(parents=True, exist_ok=True)
        try:
            await self.send(
                'Browser.setDownloadBehavior',
                {
                    'behavior': 'allow',
                    'downloadPath': str(self.dl_dir),
                    'eventsEnabled': True,
                },
            )
        except Exception:
            try:
                await self.send(
                    'Page.setDownloadBehavior',
                    {'behavior': 'allow', 'downloadPath': str(self.dl_dir)},
                )
            except Exception as exc:
                raise RpaError(
                    f'Browser rejected download directory setup: {exc}',
                    code=RPA_CODES['UNSUPPORTED_ACTION'],
                    recipe_id=self.recipe_id,
                    step_id=step_id,
                ) from exc
        self.download_ready = True
        return self.dl_dir

    async def _click(self, op: Mapping[str, Any], rec: dict[str, Any]) -> None:
        step_id = str(op.get('step_id') or '')
        optional = bool(op.get('optional'))
        rect = None
        if op.get('rect_expr'):
            try:
                rect = await self._eval(op['rect_expr'], step_id=step_id)
            except RpaError:
                rect = None
        if isinstance(rect, Mapping) and rect.get('blocked'):
            if optional:
                rec['status'] = 'skipped'
                return
            raise RpaError(
                f'Target is inside a cross-origin iframe: {step_id}',
                code=RPA_CODES['TARGET_NOT_AVAILABLE'],
                recipe_id=self.recipe_id,
                step_id=step_id,
            )
        if (
            isinstance(rect, Mapping)
            and rect.get('found')
            and rect.get('visible') is not False
            and isinstance(rect.get('x'), int | float)
            and isinstance(rect.get('y'), int | float)
        ):
            px, py = round(rect['x']), round(rect['y'])
            for ev_type, btn, cnt in (
                ('mouseMoved', 'none', 0),
                ('mousePressed', 'left', 1),
                ('mouseReleased', 'left', 1),
            ):
                await self.send(
                    'Input.dispatchMouseEvent',
                    {
                        'type': ev_type,
                        'x': px,
                        'y': py,
                        'button': btn,
                        'clickCount': cnt,
                    },
                )
            rec['clicked_by'] = 'mouse'
            return
        res = await self._eval(op['expr'], step_id=step_id)
        if isinstance(res, Mapping) and res.get('blocked'):
            if optional:
                rec['status'] = 'skipped'
                return
            raise RpaError(
                f'Target is inside a cross-origin iframe: {step_id}',
                code=RPA_CODES['TARGET_NOT_AVAILABLE'],
                recipe_id=self.recipe_id,
                step_id=step_id,
            )
        if not isinstance(res, Mapping) or not res.get('found'):
            if optional:
                rec['status'] = 'skipped'
                return
            raise RpaError(
                f'Click target not found: {step_id}',
                code=RPA_CODES['TARGET_NOT_AVAILABLE'],
                recipe_id=self.recipe_id,
                step_id=step_id,
            )
        if res.get('clicked') is False and not optional:
            raise RpaError(
                f'Click failed at {step_id}: {res.get("error") or "unknown"}',
                code=RPA_CODES['STEP_FAILED'],
                recipe_id=self.recipe_id,
                step_id=step_id,
            )

    async def _wait(self, op: Mapping[str, Any], rec: dict[str, Any]) -> None:
        step_id = str(op.get('step_id') or '')
        op_to = max(0.0, float(op.get('timeout_ms') or DEFAULT_TIMEOUT_MS))
        as_cond = bool(op.get('as_condition'))
        optional = bool(op.get('optional'))
        expect = str(op.get('expect') or 'visible')
        w_start, w_slept = self.clock(), 0.0
        last = None
        while True:
            last = await self._eval(op['expr'], step_id=step_id)
            match = state_match(last, expect)
            if match['blocked']:
                if as_cond:
                    rec['blocked'] = True
                    break
                if optional:
                    rec['status'] = 'skipped'
                    break
                raise RpaError(
                    f'Element inside cross-origin iframe: {step_id}',
                    code=RPA_CODES['TARGET_NOT_AVAILABLE'],
                    recipe_id=self.recipe_id,
                    step_id=step_id,
                )
            if match['ok']:
                break
            elapsed = max((self.clock() - w_start) * 1000.0, w_slept)
            if elapsed >= op_to:
                if as_cond:
                    break
                if optional:
                    rec['status'] = 'skipped'
                    break
                raise RpaError(
                    f'Timed out waiting for element ({expect}): {step_id}',
                    code=RPA_CODES['STEP_TIMEOUT'],
                    recipe_id=self.recipe_id,
                    step_id=step_id,
                )
            delta = min(_POLL_INTERVAL_MS, max(1.0, op_to - elapsed))
            await self._pause(delta)
            w_slept += delta
        if as_cond:
            rec['matched'] = state_match(last, expect)['ok']
        if op.get('output_key'):
            self.outputs[str(op['output_key'])] = last
        rec['value'] = last

    async def _load_state(
        self, op: Mapping[str, Any], rec: dict[str, Any]
    ) -> None:
        step_id = str(op.get('step_id') or '')
        want = str(op.get('state') or 'load').lower()
        op_to = max(0.0, float(op.get('timeout_ms') or DEFAULT_TIMEOUT_MS))
        w_start, w_slept = self.clock(), 0.0
        while True:
            st = str(
                await self._eval('document.readyState', step_id=step_id) or ''
            )
            done = (
                st in {'interactive', 'complete'}
                if want == 'domcontentloaded'
                else st == 'complete'
            )
            if done:
                return
            elapsed = max((self.clock() - w_start) * 1000.0, w_slept)
            if elapsed >= op_to:
                if op.get('optional'):
                    rec['status'] = 'skipped'
                    return
                raise RpaError(
                    f'Timed out waiting for load state {want}: {step_id}',
                    code=RPA_CODES['STEP_TIMEOUT'],
                    recipe_id=self.recipe_id,
                    step_id=step_id,
                )
            delta = min(_POLL_INTERVAL_MS, max(1.0, op_to - elapsed))
            await self._pause(delta)
            w_slept += delta

    async def _download(
        self, op: Mapping[str, Any], rec: dict[str, Any]
    ) -> None:
        step_id = str(op.get('step_id') or '')
        dl_dir = await self._ensure_dl_dir(step_id)
        before = await asyncio.to_thread(list_downloads, dl_dir)
        seen_paths = {f['path'] for f in before}
        if op.get('expr'):
            await self._click(op, rec)
        if rec['status'] == 'skipped':
            return
        op_to = max(1000.0, float(op.get('timeout_ms') or 60_000))
        w_start, w_slept = self.clock(), 0.0
        menu_tried = False
        got: list[dict[str, Any]] = []
        while True:
            current_dl = await asyncio.to_thread(list_downloads, dl_dir)
            got = [f for f in current_dl if f['path'] not in seen_paths]
            if got:
                break
            elapsed = max((self.clock() - w_start) * 1000.0, w_slept)
            if not menu_tried and elapsed > 1200:
                menu_tried = True
                for _ in range(3):
                    try:
                        menu = await self._eval(
                            AUTO_DOWNLOAD_MENU_EXPR, step_id=step_id
                        )
                        if (
                            isinstance(menu, Mapping)
                            and menu.get('phase') == 'item'
                        ):
                            break
                    except RpaError:
                        break
                    await self._pause(500)
                    w_slept += 500
                elapsed = max((self.clock() - w_start) * 1000.0, w_slept)
            if elapsed >= op_to:
                if op.get('optional'):
                    rec['status'] = 'skipped'
                    return
                raise RpaError(
                    f'Download timed out at {step_id}',
                    code=RPA_CODES['STEP_TIMEOUT'],
                    recipe_id=self.recipe_id,
                    step_id=step_id,
                )
            delta = min(500.0, max(1.0, op_to - elapsed))
            await self._pause(delta)
            w_slept += delta
        if got and op.get('output_key'):
            self.outputs[str(op['output_key'])] = got[0]['path']
            rec['files'] = got

    async def _run_eval(
        self, op: Mapping[str, Any], rec: dict[str, Any]
    ) -> None:
        step_id = str(op.get('step_id') or '')
        val = await self._eval(op['expr'], step_id=step_id)
        if isinstance(val, Mapping) and val.get('blocked'):
            if op.get('optional'):
                rec['status'] = 'skipped'
                return
            raise RpaError(
                f'Target inside cross-origin iframe: {step_id}',
                code=RPA_CODES['TARGET_NOT_AVAILABLE'],
                recipe_id=self.recipe_id,
                step_id=step_id,
            )
        if (
            op.get('require')
            and isinstance(val, Mapping)
            and val.get('found') is False
        ):
            if op.get('optional'):
                rec['status'] = 'skipped'
                return
            raise RpaError(
                str(
                    op.get('not_found_message') or f'Target missing: {step_id}'
                ),
                code=str(
                    op.get('not_found_code')
                    or RPA_CODES['TARGET_NOT_AVAILABLE']
                ),
                recipe_id=self.recipe_id,
                step_id=step_id,
            )
        if isinstance(val, Mapping) and val.get('ok') is False:
            if op.get('optional'):
                rec['status'] = 'skipped'
                return
            raise RpaError(
                f'Page script failed at {step_id}: {val.get("error") or ""}',
                code=str(op.get('not_found_code') or RPA_CODES['STEP_FAILED']),
                recipe_id=self.recipe_id,
                step_id=step_id,
            )
        extracted = extract_eval_output(val)
        if op.get('as_condition'):
            rec['matched'] = bool(extracted)
        if op.get('output_key'):
            self.outputs[str(op['output_key'])] = extracted

    async def _step(self, op: Mapping[str, Any], rec: dict[str, Any]) -> None:
        step_id = str(op.get('step_id') or '')
        kind = op['op']
        if kind == 'goto':
            try:
                nav = await self.send('Page.navigate', {'url': str(op['url'])})
                if isinstance(nav, Mapping) and nav.get('errorText'):
                    raise RuntimeError(str(nav['errorText']))
            except Exception as exc:
                if not op.get('optional'):
                    raise RpaError(
                        f'Navigation failed at {step_id}: {exc}',
                        code=RPA_CODES['STEP_FAILED'],
                        recipe_id=self.recipe_id,
                        step_id=step_id,
                    ) from exc
            await self._pause(800)
            if not await self._read_url(step_id):
                self.final_url = str(op['url'])
        elif kind == 'sleep':
            await self._pause(op['ms'])
        elif kind == 'url':
            current = await self._read_url(step_id)
            if op.get('output_key'):
                self.outputs[str(op['output_key'])] = current
        elif kind == 'urlCondition':
            current = await self._read_url(step_id)
            pat = str(op.get('pattern') or '')
            rec['matched'] = (
                bool(re.search(pat, current))
                if pat
                else str(op.get('value') or '') in current
            )
        elif kind == 'textCondition':
            val = await self._eval(op['expr'], step_id=step_id)
            txt = (
                str(val.get('text') or '')
                if isinstance(val, Mapping)
                else str(val or '')
            )
            rec['matched'] = match_text_condition(
                txt, str(op.get('expect') or ''), str(op['mode'])
            )
        elif kind == 'fetchfile':
            got = await self._eval(op['expr'], step_id=step_id)
            if not isinstance(got, Mapping) or got.get('ok') is False:
                err_txt = got.get('error') if isinstance(got, Mapping) else None
                raise RpaError(
                    f'fetchFile failed at {step_id}: '
                    f'{err_txt or "empty response"}',
                    code=RPA_CODES['STEP_FAILED'],
                    recipe_id=self.recipe_id,
                    step_id=step_id,
                )
            dl_dir = await self._ensure_dl_dir(step_id)
            saved = await asyncio.to_thread(
                write_fetch_file, dl_dir, got, output_name_hint(op['url'])
            )
            if op.get('output_key'):
                self.outputs[str(op['output_key'])] = str(saved)
            rec['bytes'] = saved.stat().st_size
        elif kind == 'eval':
            await self._run_eval(op, rec)
        elif kind == 'click':
            await self._click(op, rec)
        elif kind == 'wait':
            await self._wait(op, rec)
        elif kind == 'assert':
            val = await self._eval(op['expr'], step_id=step_id)
            if not state_match(val, op['expect'])['ok']:
                if op.get('optional') and not op.get('is_login_guard'):
                    rec['status'] = 'skipped'
                    return
                raise RpaError(
                    str(op.get('message') or f'Assert failed: {step_id}'),
                    code=str(op.get('code') or RPA_CODES['STEP_FAILED']),
                    recipe_id=self.recipe_id,
                    step_id=step_id,
                )
        elif kind == 'assertText':
            val = await self._eval(op['expr'], step_id=step_id)
            if isinstance(val, Mapping) and val.get('blocked'):
                raise RpaError(
                    f'Text inside cross-origin iframe: {step_id}',
                    code=RPA_CODES['TARGET_NOT_AVAILABLE'],
                    recipe_id=self.recipe_id,
                    step_id=step_id,
                )
            txt = (
                str(val.get('text') or '')
                if isinstance(val, Mapping)
                else str(val or '')
            )
            ok = match_text_condition(
                txt, str(op.get('expect') or ''), str(op['mode'])
            )
            rec['matched'] = ok
            if not ok:
                if op.get('optional'):
                    rec['status'] = 'skipped'
                    return
                raise RpaError(
                    f'Text assertion failed at {step_id}',
                    code=RPA_CODES['STEP_FAILED'],
                    recipe_id=self.recipe_id,
                    step_id=step_id,
                )
        elif kind == 'loadState':
            await self._load_state(op, rec)
        elif kind == 'press':
            key = str(op.get('key') or 'Enter')
            vk = 13 if key == 'Enter' else (27 if key == 'Escape' else 0)
            await self.send(
                'Input.dispatchKeyEvent',
                {'type': 'keyDown', 'key': key, 'windowsVirtualKeyCode': vk},
            )
            await self.send(
                'Input.dispatchKeyEvent', {'type': 'keyUp', 'key': key}
            )
        elif kind == 'branch':
            before_idx = len(self.trace)
            await self.exec_ops([
                {
                    **op['cond'],
                    'as_condition': True,
                    'optional': True,
                    'step_id': f'{step_id}:cond',
                }
            ])
            matched = bool(self.trace[before_idx].get('matched'))
            rec['matched'] = matched
            if matched and op.get('ops'):
                await self.exec_ops(op['ops'])
            elif not matched and op.get('else_ops'):
                await self.exec_ops(op['else_ops'])
        elif kind == 'loop':
            max_iter = max(1, int(op.get('max_iterations') or 20))
            for _ in range(max_iter):
                before_idx = len(self.trace)
                await self.exec_ops([
                    {
                        **op['cond'],
                        'as_condition': True,
                        'optional': True,
                        'step_id': f'{step_id}:cond',
                    }
                ])
                if not self.trace[before_idx].get('matched'):
                    break
                if op.get('ops'):
                    await self.exec_ops(op['ops'])
        elif kind == 'download':
            await self._download(op, rec)

    async def exec_ops(self, ops_list: list[dict[str, Any]]) -> None:
        for op in ops_list:
            step_id = str(op.get('step_id') or '')
            if self._elapsed_ms() > self.budget_ms:
                raise RpaError(
                    f'Execution exceeded budget ({self.budget_ms}ms) '
                    f'at {step_id}',
                    code=RPA_CODES['STEP_TIMEOUT'],
                    recipe_id=self.recipe_id,
                    step_id=step_id,
                )
            started_op = self._elapsed_ms()
            rec: dict[str, Any] = {
                'recipe_id': self.recipe_id,
                'step_id': step_id,
                'op': op['op'],
                'action': op.get('action') or op['op'],
                'status': 'ok',
                'ms': 0,
            }
            try:
                await self._step(op, rec)
            except RpaError as exc:
                rec['status'] = 'failed'
                rec['code'] = exc.code
                rec['error'] = str(exc)
                rec['ms'] = round(max(0.0, self._elapsed_ms() - started_op))
                self.trace.append(rec)
                raise
            except Exception as exc:
                rec['status'] = 'failed'
                rec['code'] = RPA_CODES['STEP_FAILED']
                rec['error'] = str(exc)
                rec['ms'] = round(max(0.0, self._elapsed_ms() - started_op))
                self.trace.append(rec)
                raise RpaError(
                    str(exc),
                    code=RPA_CODES['STEP_FAILED'],
                    recipe_id=self.recipe_id,
                    step_id=step_id,
                ) from exc
            rec['ms'] = round(max(0.0, self._elapsed_ms() - started_op))
            self.trace.append(rec)


async def run_ops(
    compiled: Mapping[str, Any],
    *,
    send: CdpSend | None = None,
    sleep: Sleep = _sleep_ms,
    clock: Clock = time.monotonic,
    download_dir: str | Path | None = None,
    timeout_ms: int = DEFAULT_RUN_TIMEOUT_MS,
) -> RpaResult:
    """Execute compiled ops sequentially against an injected CDP ``send``."""
    recipe_id = str(compiled.get('recipe_id') or compiled.get('dsl_id') or '')
    window = dict(compiled.get('window') or {})
    if send is None:
        return RpaResult(
            ok=False,
            code=RPA_CODES['NO_DRIVER'],
            recipe_id=recipe_id,
            step_id='',
            error='No CDP send transport provided',
            window=window,
        )

    runner = _OpRunner(
        compiled,
        send=send,
        sleep=sleep,
        clock=clock,
        download_dir=download_dir,
        timeout_ms=timeout_ms,
    )
    try:
        await runner.exec_ops(list(compiled.get('ops') or []))
    except RpaError as exc:
        failed_step = exc.step_id or next(
            (
                r['step_id']
                for r in reversed(runner.trace)
                if r['status'] == 'failed'
            ),
            '',
        )
        arts = collect_artifacts(compiled['dsl'], runner.outputs)
        return RpaResult(
            ok=False,
            code=exc.code,
            recipe_id=recipe_id,
            step_id=failed_step,
            error=str(exc),
            outputs=runner.outputs,
            artifacts=arts,
            final_url=runner.final_url,
            window=window,
            steps=runner.trace,
        )

    arts = collect_artifacts(compiled['dsl'], runner.outputs)
    last_step = next(
        (
            r['step_id']
            for r in reversed(runner.trace)
            if r.get('action') != 'stepGap'
        ),
        runner.trace[-1]['step_id'] if runner.trace else '',
    )
    return RpaResult(
        ok=True,
        code='',
        recipe_id=recipe_id,
        step_id=last_step,
        error='',
        outputs=runner.outputs,
        artifacts=arts,
        final_url=runner.final_url,
        window=window,
        steps=runner.trace,
    )


async def run_dsl(
    dsl_input: Any,
    *,
    send: CdpSend | None = None,
    sleep: Sleep = _sleep_ms,
    clock: Clock = time.monotonic,
    start: str | None = None,
    end: str | None = None,
    now: date | datetime | None = None,
    params: Mapping[str, Any] | None = None,
    run_id: str | None = None,
    download_dir: str | Path | None = None,
    timeout_ms: int = DEFAULT_RUN_TIMEOUT_MS,
) -> RpaResult:
    """Compile and execute a declarative recipe against an injected CDP."""
    try:
        compiled = compile_execution(
            dsl_input,
            start=start,
            end=end,
            now=now,
            params=params,
            run_id=run_id,
        )
    except RpaError as exc:
        rid = exc.recipe_id
        if not rid and isinstance(dsl_input, Mapping):
            rid = str(dsl_input.get('id') or '')
        return RpaResult(
            ok=False,
            code=exc.code,
            recipe_id=rid,
            step_id=exc.step_id,
            error=str(exc),
            steps=[
                {
                    'recipe_id': rid,
                    'step_id': exc.step_id,
                    'op': 'compile',
                    'action': '',
                    'status': 'failed',
                    'code': exc.code,
                    'error': str(exc),
                    'ms': 0,
                }
            ],
        )
    return await run_ops(
        compiled,
        send=send,
        sleep=sleep,
        clock=clock,
        download_dir=download_dir,
        timeout_ms=timeout_ms,
    )
