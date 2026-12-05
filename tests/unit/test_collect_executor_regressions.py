"""Unit tests for Taobao collect recipes, selection, and CDP RPA executor.

All tests run completely offline using an injected fake CDP ``send`` transport
and no-op millisecond ``sleep``. All test identifiers and payloads are
synthetic placeholders (``acme``, ``widget-006``, ``100000000001``).
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from app.taobao_collect import (
    load_recipe,
    run_dsl,
    run_ops,
    select_recipes_for_account,
)
from app.taobao_collect.artifacts import unwrap_cdp_eval
from app.taobao_collect.js_prelude import (
    expr_query_all,
    expr_read_value,
    expr_type,
)
from tests.unit.collect_recipe_support import (
    FakeCdpPage,
    _noop_sleep,
    _recording_sleep,
)

pytestmark = pytest.mark.unit


class TestReviewP1Regressions:
    """Explicit regression tests for R1 P1-1..P1-4 and P2 fixes."""

    def test_p1_1_cdp_protocol_error_never_swallowed_or_bypasses_login_guard(
        self,
    ):
        with pytest.raises(RuntimeError, match='-32000'):
            unwrap_cdp_eval({
                'id': 20,
                'error': {'code': -32000, 'message': 'Target closed'},
            })
        with pytest.raises(RuntimeError, match='subtype boom'):
            unwrap_cdp_eval({
                'result': {
                    'type': 'object',
                    'subtype': 'error',
                    'description': 'subtype boom',
                }
            })
        with pytest.raises(RuntimeError, match='nested exc'):
            unwrap_cdp_eval({
                'result': {'exceptionDetails': {'text': 'nested exc'}}
            })

        # Login guard trips on layer-1 visible box, then inner assertElement
        # receives a CDP JSON-RPC error -> must fail with LOGIN_REQUIRED,
        # NEVER bypass into overviewResponse.
        loaded = load_recipe('tb_shop_overview')
        assert loaded is not None

        # Distinguish layer-1 wait vs inner assertElement via call count:
        # layer-1 when calls waitFor first (returns visible=True), then
        # inner assertElement calls expr_exists second (returns CDP error).
        probe_hits = 0

        async def send_login_then_error(method: str, params: dict) -> dict:
            nonlocal probe_hits
            if method == 'Page.navigate':
                return {'frameId': 'main'}
            expr = str(params.get('expression') or '')
            if expr == 'location.href':
                return {
                    'result': {
                        'value': 'https://sycm.taobao.com/portal/home.htm'
                    }
                }
            if "//input[@id='fm-login-id']" in expr and ', null);' in expr:
                probe_hits += 1
                if probe_hits == 1:
                    return {
                        'result': {'value': {'found': True, 'visible': True}}
                    }
                return {
                    'id': 20,
                    'error': {'code': -32000, 'message': 'Target closed'},
                }
            if 'trend/v3.json' in expr:
                pytest.fail('Login guard must halt before overview XHR!')
            return {'result': {'value': {'found': False, 'visible': False}}}

        res = asyncio.run(
            run_dsl(
                loaded['raw'],
                send=send_login_then_error,
                sleep=_noop_sleep,
                start='2026-10-03',
                end='2026-11-01',
            )
        )
        assert res.ok is False
        assert res.code == 'LOGIN_REQUIRED'
        assert res.recipe_id == 'tb_shop_overview'
        assert 'LOGIN_REQUIRED' in res.step_id
        assert 'overviewResponse' not in res.outputs

        # Non-login assertElement receiving CDP error fails with STEP_FAILED.
        plain_dsl = {
            'id': 'plain_cdp_err',
            'platform': 'taobao',
            'template': {
                'steps': [
                    {
                        'id': 'p:assert',
                        'action': 'assertElement',
                        'target': [{'by': 'css', 'value': '#banner'}],
                        'state': 'hidden',
                    }
                ]
            },
        }

        async def send_cdp_err(_m: str, _p: dict) -> dict:
            return {'id': 1, 'error': {'code': -32000, 'message': 'Crashed'}}

        plain_res = asyncio.run(
            run_dsl(plain_dsl, send=send_cdp_err, sleep=_noop_sleep)
        )
        assert plain_res.ok is False
        assert plain_res.code == 'STEP_FAILED'
        assert plain_res.step_id == 'p:assert'

    def test_p1_2_type_dom_error_fails_step_and_js_helpers_consistent(self):
        # Verify JS helpers emit ok:false and hit.blocked / cleanXPath.
        type_js = expr_type([{'by': 'css', 'value': '#inp'}], 'widget-006')
        assert 'ok: false, found: true, error:' in type_js
        read_val_js = expr_read_value([{'by': 'css', 'value': '#inp'}])
        assert 'if (hit.blocked) return { blocked: true };' in read_val_js
        qa_js = expr_query_all([
            {'by': 'xpath', 'value': "//span[.='$近30天']"}
        ])
        assert 'cleanXPath(value)' in qa_js

        # Non-optional type returning {found: True, error: '...'} must fail.
        dsl = {
            'id': 'type_err_recipe',
            'platform': 'taobao',
            'template': {
                'steps': [
                    {
                        'id': 'taobao_lingyang_product_overall_rpa:fill-product-id',
                        'action': 'type',
                        'target': [{'by': 'css', 'value': '#pid'}],
                        'value': '100000000001',
                    }
                ]
            },
        }

        async def send(_m: str, _p: dict) -> dict:
            return {
                'result': {
                    'value': {
                        'found': True,
                        'error': 'acme: invalid input target',
                    }
                }
            }

        res = asyncio.run(run_dsl(dsl, send=send, sleep=_noop_sleep))
        assert res.ok is False
        assert res.code == 'STEP_FAILED'
        assert res.recipe_id == 'type_err_recipe'
        assert (
            res.step_id == 'taobao_lingyang_product_overall_rpa:fill-product-id'
        )

    def test_p1_3_required_read_page_url_never_swallows_error_or_returns_stale(
        self,
    ):
        loaded = load_recipe('tb_shop_overview')
        assert loaded is not None
        url_calls = 0

        async def send_fail_final_url(method: str, params: dict) -> dict:
            nonlocal url_calls
            if method == 'Page.navigate':
                return {'frameId': 'main'}
            expr = str(params.get('expression') or '')
            if expr == 'location.href':
                url_calls += 1
                if url_calls >= 3:
                    raise RuntimeError('tab closed before read-url')
                return {
                    'result': {
                        'value': 'https://sycm.taobao.com/portal/home.htm'
                    }
                }
            if 'trend/v3.json' in expr:
                return {'result': {'value': {'ok': True, 'value': '{}'}}}
            return {'result': {'value': {'found': False, 'visible': False}}}

        res = asyncio.run(
            run_dsl(
                loaded['raw'],
                send=send_fail_final_url,
                sleep=_noop_sleep,
                start='2026-10-03',
                end='2026-11-01',
            )
        )
        assert res.ok is False
        assert res.code == 'STEP_FAILED'
        assert res.recipe_id == 'tb_shop_overview'
        assert res.step_id == 'tmall_store_overview_30d_rpa:read-url'
        assert 'finalUrl' not in res.outputs

        # Standalone required readPageUrl fails on broken transport or empty URL.
        standalone = {
            'id': 'read_url_required',
            'platform': 'taobao',
            'template': {
                'steps': [
                    {
                        'id': 's:read-url',
                        'action': 'readPageUrl',
                        'outputKey': 'u',
                        'onError': 'fail',
                    }
                ]
            },
        }

        async def send_empty(_m: str, _p: dict) -> dict:
            return {'result': {'value': ''}}

        res_empty = asyncio.run(
            run_dsl(standalone, send=send_empty, sleep=_noop_sleep)
        )
        assert res_empty.ok is False
        assert res_empty.code == 'STEP_FAILED'
        assert res_empty.step_id == 's:read-url'
        assert 'u' not in res_empty.outputs

    def test_p1_4_run_budget_enforced_inside_wait_timeout_wait_for_and_hanging_send(
        self,
    ):
        # 1) waitTimeout(1000) under timeout_ms=1 must fail with STEP_TIMEOUT.
        sleep_dsl = {
            'id': 'budget_sleep',
            'platform': 'taobao',
            'template': {
                'steps': [
                    {'id': 'b:sleep', 'action': 'waitTimeout', 'ms': 1000}
                ]
            },
        }
        res_sleep = asyncio.run(
            run_dsl(
                sleep_dsl,
                send=FakeCdpPage().send,
                sleep=_noop_sleep,
                timeout_ms=1,
            )
        )
        assert res_sleep.ok is False
        assert res_sleep.code == 'STEP_TIMEOUT'
        assert res_sleep.recipe_id == 'budget_sleep'
        assert res_sleep.step_id == 'b:sleep'

        # 2) waitFor(450) under timeout_ms=1 stops at run budget, not 450ms.
        wait_dsl = {
            'id': 'budget_wait',
            'platform': 'taobao',
            'template': {
                'steps': [
                    {
                        'id': 'b:wait',
                        'action': 'waitFor',
                        'target': [{'by': 'css', 'value': '#never'}],
                        'state': 'visible',
                        'timeoutMs': 450,
                    }
                ]
            },
        }
        sleeps: list[float] = []
        res_wait = asyncio.run(
            run_dsl(
                wait_dsl,
                send=FakeCdpPage(pages={'*': {'elements': {}}}).send,
                sleep=_recording_sleep(sleeps),
                timeout_ms=1,
            )
        )
        assert res_wait.ok is False
        assert res_wait.code == 'STEP_TIMEOUT'
        assert res_wait.step_id == 'b:wait'
        assert sum(sleeps) <= 1.0

        # 3) Hanging transport (never returns) bounded cleanly by timeout_ms.
        hang_dsl = {
            'id': 'budget_hang',
            'platform': 'taobao',
            'template': {
                'steps': [
                    {
                        'id': 'b:eval',
                        'action': 'evaluate',
                        'expression': 'return 1;',
                    }
                ]
            },
        }

        async def run_hang():
            stuck = asyncio.Event()

            async def hanging_send(_m: str, _p: dict) -> dict:
                await stuck.wait()
                return {}

            return await asyncio.wait_for(
                run_dsl(
                    hang_dsl,
                    send=hanging_send,
                    sleep=_noop_sleep,
                    timeout_ms=25,
                ),
                timeout=1.0,
            )

        res_hang = asyncio.run(run_hang())
        assert res_hang.ok is False
        assert res_hang.code == 'STEP_TIMEOUT'
        assert res_hang.recipe_id == 'budget_hang'
        assert res_hang.step_id == 'b:eval'

    def test_p2_unknown_compiled_op_and_save_name_and_download_refusal(
        self, tmp_path
    ):
        # Direct run_ops with unknown compiled op fails with UNSUPPORTED_ACTION.
        res_op = asyncio.run(
            run_ops(
                {
                    'recipe_id': 'direct_ops',
                    'dsl': {'id': 'direct_ops'},
                    'ops': [{'op': 'bogusOp', 'step_id': 'x:bogus'}],
                    'window': {},
                },
                send=FakeCdpPage().send,
                sleep=_noop_sleep,
            )
        )
        assert res_op.ok is False
        assert res_op.code == 'UNSUPPORTED_ACTION'
        assert res_op.step_id == 'x:bogus'

        # downloadFile.saveName renames/copies downloaded artifact.
        dl_dsl = {
            'id': 'save_name_dsl',
            'platform': 'taobao',
            'template': {
                'steps': [
                    {
                        'id': 'sn:dl',
                        'action': 'downloadFile',
                        'target': [{'by': 'css', 'value': '#dl'}],
                        'fileName': 'acme-custom.xlsx',
                        'outputKey': 'file',
                        'timeoutMs': 2000,
                    }
                ]
            },
        }
        cdp = FakeCdpPage(
            pages={'*': {'elements': {'#dl': {'visible': True}}}},
            download_drop=('raw.xlsx', b'acme-bytes'),
        )
        res_dl = asyncio.run(
            run_dsl(
                dl_dsl,
                send=cdp.send,
                sleep=_noop_sleep,
                download_dir=tmp_path,
            )
        )
        assert res_dl.ok is True
        saved = Path(res_dl.outputs['file'])
        assert saved.name == 'acme-custom.xlsx'
        assert saved.read_bytes() == b'acme-bytes'

        # include_download=False refusal reports NO_RUNNABLE_RECIPES when no
        # non-download recipe exists on any domain for that platform.
        inv = [
            {
                'id': 'dl_only',
                'platform': 'taobao',
                'domains': ['经营总览'],
                'verified': True,
                'hasDownload': True,
            }
        ]
        sel = select_recipes_for_account(
            {'id': 'acme', 'platform': 'taobao', 'domains': ['服务履约']},
            inv,
            include_download=False,
        )
        assert sel['ok'] is False
        assert sel['code'] == 'NO_RUNNABLE_RECIPES'
