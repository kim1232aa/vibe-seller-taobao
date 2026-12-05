"""Python declarative Taobao RPA CDP step executor.

Executes compiled recipe step lists step-by-step against an injected CDP
``send`` transport and millisecond ``sleep`` function. Re-exports compiler and
selection APIs for callers importing from ``app.taobao_collect.rpa``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from datetime import date, datetime
from pathlib import Path
import re
import time
from typing import Any

from app.taobao_collect.artifacts import (
    build_compile_failure,
    build_rpa_result,
    check_cdp_reply,
    check_eval_payload,
    download_behavior_calls,
    eval_text_match,
    finalize_download_path,
    key_press_events,
    last_step_id,
    list_downloads,
    make_step_record,
    make_temp_download_dir,
    mouse_click_params,
    output_name_hint,
    rect_coords,
    state_match,
    unwrap_cdp_eval,
    write_fetch_file,
)
from app.taobao_collect.capabilities import CapabilityRunner
from app.taobao_collect.compiler import compile_execution as compile_execution
from app.taobao_collect.js_prelude import AUTO_DOWNLOAD_MENU_EXPR
from app.taobao_collect.models import (
    CORE_ACTIONS as CORE_ACTIONS,
    DEFAULT_RUN_TIMEOUT_MS,
    DEFAULT_TIMEOUT_MS,
    RPA_CODES,
    SUPPORTED_ACTIONS as SUPPORTED_ACTIONS,
    CdpSend,
    Clock,
    RpaError,
    RpaResult,
    Sleep,
)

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
        self.capabilities = CapabilityRunner(compiled, self.outputs)
        self.capabilities.bind_evaluate(self._decode_eval)
        self.capabilities.bind_sleep(sleep)
        self.trace: list[dict[str, Any]] = []
        self.final_url = ''
        self.dl_dir = Path(download_dir) if download_dir else None
        self.download_ready = False
        self.start_t = clock()
        self.virtual_ms = 0.0
        self.budget_ms = float(
            timeout_ms if timeout_ms > 0 else DEFAULT_RUN_TIMEOUT_MS
        )

    def _err(self, code: str, msg: str, step_id: str) -> RpaError:
        return RpaError(msg, code=code, recipe_id=self.recipe_id, step_id=step_id)

    def _elapsed_ms(self) -> float:
        return max((self.clock() - self.start_t) * 1000.0, self.virtual_ms)

    def _check_budget(self, step_id: str) -> float:
        rem = max(0.0, self.budget_ms - self._elapsed_ms())
        if rem <= 0.0:
            raise self._err(
                RPA_CODES['STEP_TIMEOUT'],
                f'Execution exceeded budget ({self.budget_ms}ms) at {step_id}',
                step_id,
            )
        return rem

    async def _bounded(
        self, awaitable: Awaitable[Any], *, step_id: str, label: str
    ) -> Any:
        rem = self._check_budget(step_id)
        try:
            return await asyncio.wait_for(awaitable, timeout=rem / 1000.0)
        except TimeoutError as exc:
            raise self._err(
                RPA_CODES['STEP_TIMEOUT'],
                f'{label} timed out after {rem:.0f}ms budget at {step_id}',
                step_id,
            ) from exc

    async def _pause(self, ms: float, *, step_id: str = '') -> None:
        val = max(0.0, float(ms))
        if val <= 0.0:
            return
        rem = self._check_budget(step_id)
        chunk = min(val, rem)
        try:
            await self._bounded(self.sleep(chunk), step_id=step_id, label='Sleep')
        except RpaError:
            self.virtual_ms += rem
            raise
        self.virtual_ms += chunk
        if val > rem:
            raise self._err(
                RPA_CODES['STEP_TIMEOUT'],
                f'Execution exceeded budget ({self.budget_ms}ms) at {step_id}',
                step_id,
            )

    async def _to_thread(self, fn: Any, *args: Any, step_id: str) -> Any:
        return await self._bounded(
            asyncio.to_thread(fn, *args), step_id=step_id, label='Operation'
        )

    async def _cdp(
        self, method: str, params: dict[str, Any], *, step_id: str
    ) -> Any:
        try:
            reply = await self._bounded(
                self.send(method, params),
                step_id=step_id,
                label=f'CDP {method}',
            )
            return check_cdp_reply(reply)
        except RpaError:
            raise
        except Exception as exc:
            raise self._err(
                RPA_CODES['STEP_FAILED'],
                f'CDP {method} failed at {step_id}: {exc}',
                step_id,
            ) from exc

    async def _eval(self, expr: str, *, step_id: str) -> Any:
        reply = await self._cdp(
            'Runtime.evaluate',
            {'expression': expr, 'returnByValue': True},
            step_id=step_id,
        )
        try:
            return unwrap_cdp_eval(reply)
        except Exception as exc:
            raise self._err(
                RPA_CODES['STEP_FAILED'],
                f'CDP Runtime.evaluate failed at {step_id}: {exc}',
                step_id,
            ) from exc

    async def _decode_eval(self, expr: str) -> Any:
        """Evaluate the read-only glyph-decode probe on the live page."""
        return await self._eval(expr, step_id='after:pdd_decrypt')

    async def _read_url(
        self, step_id: str, *, allow_fallback: bool = True
    ) -> str:
        try:
            val = await self._eval('location.href', step_id=step_id)
        except RpaError as exc:
            if allow_fallback and exc.code != RPA_CODES['STEP_TIMEOUT']:
                return self.final_url
            raise
        if isinstance(val, str) and val:
            self.final_url = val
            return val
        if allow_fallback:
            return self.final_url
        raise self._err(
            RPA_CODES['STEP_FAILED'],
            f'readPageUrl returned empty URL at {step_id}',
            step_id,
        )

    async def _ensure_dl_dir(self, step_id: str) -> Path:
        if self.dl_dir is None:
            self.dl_dir = await self._to_thread(
                make_temp_download_dir, step_id=step_id
            )
        if self.download_ready:
            return self.dl_dir
        self.dl_dir.mkdir(parents=True, exist_ok=True)
        last_err: Exception | None = None
        for method, params in download_behavior_calls(self.dl_dir):
            try:
                await self._cdp(method, params, step_id=step_id)
                self.download_ready = True
                return self.dl_dir
            except RpaError as exc:
                if exc.code == RPA_CODES['STEP_TIMEOUT']:
                    raise
                last_err = exc
        raise self._err(
            RPA_CODES['UNSUPPORTED_ACTION'],
            f'Browser rejected download directory setup: {last_err}',
            step_id,
        )

    def _skip_or_target_err(
        self, optional: bool, rec: dict[str, Any], msg: str, step_id: str
    ) -> None:
        if optional:
            rec['status'] = 'skipped'
            return
        raise self._err(RPA_CODES['TARGET_NOT_AVAILABLE'], msg, step_id)

    def _check_blocked(
        self, val: Any, optional: bool, rec: dict[str, Any], step_id: str
    ) -> bool:
        if not (isinstance(val, Mapping) and val.get('blocked')):
            return False
        msg = f'Target inside cross-origin iframe: {step_id}'
        self._skip_or_target_err(optional, rec, msg, step_id)
        return True

    async def _click(self, op: Mapping[str, Any], rec: dict[str, Any]) -> None:
        step_id = str(op.get('step_id') or '')
        optional = bool(op.get('optional'))
        rect = None
        if op.get('rect_expr'):
            try:
                rect = await self._eval(op['rect_expr'], step_id=step_id)
            except RpaError as exc:
                if exc.code == RPA_CODES['STEP_TIMEOUT']:
                    raise
                rect = None
        if self._check_blocked(rect, optional, rec, step_id):
            return
        if coords := rect_coords(rect):
            for ev in mouse_click_params(*coords):
                await self._cdp('Input.dispatchMouseEvent', ev, step_id=step_id)
            rec['clicked_by'] = 'mouse'
            return
        res = await self._eval(op['expr'], step_id=step_id)
        if self._check_blocked(res, optional, rec, step_id):
            return
        if not isinstance(res, Mapping) or not res.get('found'):
            self._skip_or_target_err(
                optional, rec, f'Click target not found: {step_id}', step_id
            )
            return
        if (res.get('clicked') is False or res.get('error')) and not optional:
            raise self._err(
                RPA_CODES['STEP_FAILED'],
                f'Click failed at {step_id}: {res.get("error") or "unknown"}',
                step_id,
            )

    async def _poll_until(
        self,
        probe: Callable[[float], Awaitable[tuple[bool, Any]]],
        *,
        timeout_ms: float,
        poll_ms: float,
        step_id: str,
        timeout_msg: str,
        optional: bool = False,
        as_cond: bool = False,
    ) -> tuple[bool, Any]:
        w_start = self._elapsed_ms()
        while True:
            self._check_budget(step_id)
            done, value = await probe(self._elapsed_ms() - w_start)
            if done:
                return True, value
            op_elapsed = self._elapsed_ms() - w_start
            if op_elapsed >= timeout_ms:
                if as_cond or optional:
                    return False, value
                raise self._err(RPA_CODES['STEP_TIMEOUT'], timeout_msg, step_id)
            delta = min(poll_ms, max(1.0, timeout_ms - op_elapsed))
            await self._pause(delta, step_id=step_id)

    async def _wait(self, op: Mapping[str, Any], rec: dict[str, Any]) -> None:
        step_id = str(op.get('step_id') or '')
        op_to = max(0.0, float(op.get('timeout_ms') or DEFAULT_TIMEOUT_MS))
        as_cond = bool(op.get('as_condition'))
        optional = bool(op.get('optional'))
        expect = str(op.get('expect') or 'visible')
        blocked = False

        async def _probe(_elapsed: float) -> tuple[bool, Any]:
            nonlocal blocked
            val = await self._eval(op['expr'], step_id=step_id)
            match = state_match(val, expect)
            if match['blocked']:
                blocked = True
                if as_cond:
                    rec['blocked'] = True
                    return True, val
                self._skip_or_target_err(
                    optional,
                    rec,
                    f'Element inside cross-origin iframe: {step_id}',
                    step_id,
                )
                return True, val
            return match['ok'], val

        done, last = await self._poll_until(
            _probe,
            timeout_ms=op_to,
            poll_ms=_POLL_INTERVAL_MS,
            step_id=step_id,
            timeout_msg=f'Timed out waiting for element ({expect}): {step_id}',
            optional=optional,
            as_cond=as_cond,
        )
        if not done and optional and not as_cond:
            rec['status'] = 'skipped'
        if as_cond:
            rec['matched'] = (
                False if blocked else state_match(last, expect)['ok']
            )
        if op.get('output_key'):
            self.outputs[str(op['output_key'])] = last
        rec['value'] = last

    async def _load_state(
        self, op: Mapping[str, Any], rec: dict[str, Any]
    ) -> None:
        step_id = str(op.get('step_id') or '')
        want = str(op.get('state') or 'load').lower()
        op_to = max(0.0, float(op.get('timeout_ms') or DEFAULT_TIMEOUT_MS))
        optional = bool(op.get('optional'))

        async def _probe(_elapsed: float) -> tuple[bool, Any]:
            st = str(await self._eval('document.readyState', step_id=step_id) or '')
            done = (
                st in {'interactive', 'complete'}
                if want == 'domcontentloaded'
                else st == 'complete'
            )
            return done, st

        ok, _ = await self._poll_until(
            _probe,
            timeout_ms=op_to,
            poll_ms=_POLL_INTERVAL_MS,
            step_id=step_id,
            timeout_msg=f'Timed out waiting for load state {want}: {step_id}',
            optional=optional,
        )
        if not ok and optional:
            rec['status'] = 'skipped'

    async def _download(
        self, op: Mapping[str, Any], rec: dict[str, Any]
    ) -> None:
        step_id = str(op.get('step_id') or '')
        dl_dir = await self._ensure_dl_dir(step_id)
        before = await self._to_thread(list_downloads, dl_dir, step_id=step_id)
        seen_paths = {f['path'] for f in before}
        if op.get('expr'):
            await self._click(op, rec)
        if rec['status'] == 'skipped':
            return
        op_to = max(1000.0, float(op.get('timeout_ms') or 60_000))
        optional = bool(op.get('optional'))
        menu_tried = False

        async def _probe(elapsed: float) -> tuple[bool, list[dict[str, Any]]]:
            nonlocal menu_tried
            cur = await self._to_thread(list_downloads, dl_dir, step_id=step_id)
            got = [f for f in cur if f['path'] not in seen_paths]
            if got:
                return True, got
            if not menu_tried and elapsed > 1200:
                menu_tried = True
                for _ in range(3):
                    try:
                        menu = await self._eval(AUTO_DOWNLOAD_MENU_EXPR, step_id=step_id)
                        if isinstance(menu, Mapping) and menu.get('phase') == 'item':
                            break
                    except RpaError as exc:
                        if exc.code == RPA_CODES['STEP_TIMEOUT']:
                            raise
                        break
                    await self._pause(500, step_id=step_id)
            return False, []

        ok, got = await self._poll_until(
            _probe,
            timeout_ms=op_to,
            poll_ms=500.0,
            step_id=step_id,
            timeout_msg=f'Download timed out at {step_id}',
            optional=optional,
        )
        if not ok:
            rec['status'] = 'skipped'
            return
        saved_path = got[0]['path']
        if op.get('save_name'):
            saved_path = await self._to_thread(
                finalize_download_path,
                saved_path,
                str(op['save_name']),
                dl_dir,
                step_id=step_id,
            )
        if op.get('output_key'):
            self.outputs[str(op['output_key'])] = saved_path
        rec['files'] = got

    async def _run_eval(
        self, op: Mapping[str, Any], rec: dict[str, Any]
    ) -> None:
        step_id = str(op.get('step_id') or '')
        val = await self._eval(op['expr'], step_id=step_id)
        skipped, extracted = check_eval_payload(
            val,
            require=bool(op.get('require')),
            optional=bool(op.get('optional')),
            step_id=step_id,
            recipe_id=self.recipe_id,
            not_found_code=str(
                op.get('not_found_code') or RPA_CODES['TARGET_NOT_AVAILABLE']
            ),
            not_found_msg=str(
                op.get('not_found_message') or f'Target missing: {step_id}'
            ),
        )
        if skipped:
            rec['status'] = 'skipped'
            return
        if op.get('as_condition'):
            rec['matched'] = bool(extracted)
        if op.get('output_key'):
            key = str(op['output_key'])
            self.outputs[key] = extracted
            self.capabilities.reject_protected_output(extracted)
            self.capabilities.observe(key, extracted)

    async def _goto(self, op: Mapping[str, Any], step_id: str) -> None:
        try:
            nav = await self._cdp(
                'Page.navigate', {'url': str(op['url'])}, step_id=step_id
            )
            if isinstance(nav, Mapping) and nav.get('errorText'):
                raise RuntimeError(str(nav['errorText']))
        except RpaError as exc:
            if exc.code == RPA_CODES['STEP_TIMEOUT'] or not op.get('optional'):
                raise
        except Exception as exc:
            if not op.get('optional'):
                raise self._err(
                    RPA_CODES['STEP_FAILED'],
                    f'Navigation failed at {step_id}: {exc}',
                    step_id,
                ) from exc
        await self._pause(800, step_id=step_id)
        if not await self._read_url(step_id, allow_fallback=True):
            self.final_url = str(op['url'])

    async def _assert(self, op: Mapping[str, Any], rec: dict[str, Any]) -> None:
        step_id = str(op.get('step_id') or '')
        try:
            val = await self._eval(op['expr'], step_id=step_id)
        except RpaError as exc:
            if op.get('is_login_guard') and exc.code != RPA_CODES['STEP_TIMEOUT']:
                raise self._err(
                    RPA_CODES['LOGIN_REQUIRED'],
                    f'Login guard failed at {step_id}: {exc}',
                    step_id,
                ) from exc
            if op.get('optional') and not op.get('is_login_guard'):
                rec['status'] = 'skipped'
                return
            raise
        if not state_match(val, op['expect'])['ok']:
            if op.get('optional') and not op.get('is_login_guard'):
                rec['status'] = 'skipped'
                return
            raise self._err(
                str(op.get('code') or RPA_CODES['STEP_FAILED']),
                str(op.get('message') or f'Assert failed: {step_id}'),
                step_id,
            )

    async def _fetchfile(
        self, op: Mapping[str, Any], rec: dict[str, Any]
    ) -> None:
        step_id = str(op.get('step_id') or '')
        got = await self._eval(op['expr'], step_id=step_id)
        if not isinstance(got, Mapping) or got.get('ok') is False:
            err_txt = got.get('error') if isinstance(got, Mapping) else None
            raise self._err(
                RPA_CODES['STEP_FAILED'],
                f'fetchFile failed at {step_id}: {err_txt or "empty response"}',
                step_id,
            )
        dl_dir = await self._ensure_dl_dir(step_id)
        saved = await self._to_thread(
            write_fetch_file,
            dl_dir,
            got,
            output_name_hint(op['url']),
            step_id=step_id,
        )
        if op.get('output_key'):
            self.outputs[str(op['output_key'])] = str(saved)
        rec['bytes'] = saved.stat().st_size

    async def _press(self, op: Mapping[str, Any], rec: dict[str, Any]) -> None:
        step_id = str(op.get('step_id') or '')
        try:
            for ev in key_press_events(str(op.get('key') or 'Enter')):
                await self._cdp('Input.dispatchKeyEvent', ev, step_id=step_id)
        except RpaError as exc:
            if op.get('optional') and exc.code != RPA_CODES['STEP_TIMEOUT']:
                rec['status'] = 'skipped'
                return
            raise

    async def _eval_cond(self, cond: Mapping[str, Any], step_id: str) -> bool:
        op = cond.get('op')
        if op == 'not':
            return not await self._eval_cond(cond['cond'], step_id)
        if op in {'allOf', 'anyOf'}:
            want = op == 'allOf'
            for sub in cond.get('conditions') or ():
                if (await self._eval_cond(sub, step_id)) != want:
                    return not want
            return want
        idx = len(self.trace)
        await self.exec_ops([
            {**cond, 'as_condition': True, 'optional': True, 'step_id': f'{step_id}:cond'}
        ])
        return bool(self.trace[idx].get('matched'))

    async def _step(self, op: Mapping[str, Any], rec: dict[str, Any]) -> None:
        step_id = str(op.get('step_id') or '')
        kind = op['op']
        if kind == 'goto':
            await self._goto(op, step_id)
        elif kind == 'sleep':
            await self._pause(op['ms'], step_id=step_id)
        elif kind == 'url':
            try:
                current = await self._read_url(step_id, allow_fallback=False)
            except RpaError as exc:
                if op.get('optional') and exc.code != RPA_CODES['STEP_TIMEOUT']:
                    rec['status'] = 'skipped'
                    return
                raise
            if op.get('output_key'):
                self.outputs[str(op['output_key'])] = current
        elif kind == 'urlCondition':
            current = await self._read_url(step_id, allow_fallback=True)
            pat = str(op.get('pattern') or '')
            rec['matched'] = (
                bool(re.search(pat, current))
                if pat
                else str(op.get('value') or '') in current
            )
        elif kind == 'textCondition':
            val = await self._eval(op['expr'], step_id=step_id)
            rec['matched'] = eval_text_match(
                val, op, step_id=step_id, recipe_id=self.recipe_id
            )
        elif kind == 'fetchfile':
            await self._fetchfile(op, rec)
        elif kind == 'eval':
            await self._run_eval(op, rec)
        elif kind == 'click':
            await self._click(op, rec)
        elif kind == 'wait':
            await self._wait(op, rec)
        elif kind == 'assert':
            await self._assert(op, rec)
        elif kind == 'assertText':
            val = await self._eval(op['expr'], step_id=step_id)
            ok = eval_text_match(
                val, op, step_id=step_id, recipe_id=self.recipe_id
            )
            rec['matched'] = ok
            if not ok:
                if op.get('optional'):
                    rec['status'] = 'skipped'
                    return
                raise self._err(
                    RPA_CODES['STEP_FAILED'],
                    f'Text assertion failed at {step_id}',
                    step_id,
                )
        elif kind == 'loadState':
            await self._load_state(op, rec)
        elif kind == 'press':
            await self._press(op, rec)
        elif kind == 'branch':
            matched = await self._eval_cond(op['cond'], step_id)
            rec['matched'] = matched
            branch_ops = op.get('ops') if matched else op.get('else_ops')
            if branch_ops:
                await self.exec_ops(branch_ops)
        elif kind == 'loop':
            for _ in range(max(1, int(op.get('max_iterations') or 20))):
                if not await self._eval_cond(op['cond'], step_id):
                    break
                if op.get('ops'):
                    await self.exec_ops(op['ops'])
        elif kind == 'download':
            await self._download(op, rec)
        else:
            raise self._err(
                RPA_CODES['UNSUPPORTED_ACTION'],
                f'Unsupported compiled op {kind!r} at {step_id}',
                step_id,
            )

    def _record_fail(
        self, rec: dict[str, Any], code: str, err: Any, started_op: float
    ) -> None:
        rec['status'] = 'failed'
        rec['code'] = code
        rec['error'] = str(err)
        rec['ms'] = round(max(0.0, self._elapsed_ms() - started_op))
        self.trace.append(rec)

    async def exec_ops(self, ops_list: list[dict[str, Any]]) -> None:
        for op in ops_list:
            step_id = str(op.get('step_id') or '')
            rem_ms = self._check_budget(step_id)
            started_op = self._elapsed_ms()
            rec = make_step_record(self.recipe_id, op)
            try:
                if op['op'] in {'branch', 'loop'}:
                    await self._step(op, rec)
                else:
                    await asyncio.wait_for(
                        self._step(op, rec), timeout=rem_ms / 1000.0
                    )
            except TimeoutError as exc:
                err = self._err(
                    RPA_CODES['STEP_TIMEOUT'],
                    f'Execution exceeded budget ({self.budget_ms}ms) '
                    f'at {step_id}',
                    step_id,
                )
                self._record_fail(rec, err.code, err, started_op)
                raise err from exc
            except RpaError as exc:
                self._record_fail(rec, exc.code, exc, started_op)
                raise
            except Exception as exc:
                self._record_fail(
                    rec, RPA_CODES['STEP_FAILED'], exc, started_op
                )
                raise self._err(
                    RPA_CODES['STEP_FAILED'], str(exc), step_id
                ) from exc
            rec['ms'] = round(max(0.0, self._elapsed_ms() - started_op))
            self.trace.append(rec)

    def finish(
        self, *, ok: bool, code: str, step_id: str, error: str
    ) -> RpaResult:
        return build_rpa_result(
            ok=ok,
            code=code,
            recipe_id=self.recipe_id,
            step_id=step_id,
            error=error,
            dsl=self.compiled['dsl'],
            outputs=self.outputs,
            final_url=self.final_url,
            window=self.window,
            steps=self.trace,
            preprocess=self.capabilities.preprocess,
            postprocess=self.capabilities.postprocess,
        )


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
    if send is None:
        return build_rpa_result(
            ok=False,
            code=RPA_CODES['NO_DRIVER'],
            recipe_id=recipe_id,
            step_id='',
            error='No CDP send transport provided',
            window=dict(compiled.get('window') or {}),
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
        runner.capabilities.before()
        await runner.exec_ops(list(compiled.get('ops') or []))
        await runner.capabilities.after()
    except RpaError as exc:
        return runner.finish(
            ok=False,
            code=exc.code,
            step_id=exc.step_id or last_step_id(runner.trace, failed=True),
            error=str(exc),
        )
    return runner.finish(
        ok=True, code='', step_id=last_step_id(runner.trace), error=''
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
        return build_compile_failure(exc, dsl_input)
    return await run_ops(
        compiled,
        send=send,
        sleep=sleep,
        clock=clock,
        download_dir=download_dir,
        timeout_ms=timeout_ms,
    )
