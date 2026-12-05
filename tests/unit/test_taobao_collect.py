"""Unit tests for Taobao collect recipes, selection, and CDP RPA executor.

All tests run completely offline using an injected fake CDP ``send`` transport
and no-op millisecond ``sleep``. All test identifiers and payloads are
synthetic placeholders (``acme``, ``widget-006``, ``100000000001``).
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import re

import pytest

from app.taobao_collect import (
    BUILTIN_RECIPES_DIR,
    CORE_ACTIONS,
    SUPPORTED_ACTIONS,
    artifact_status,
    load_recipe,
    run_dsl,
)
from tests.unit.collect_recipe_support import (
    FakeCdpPage,
    _noop_sleep,
    _recording_sleep,
)

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[2]


class TestExecutorHappyAndErrorPaths:
    """Verify happy path, login guard, unsupported action, and timeouts."""

    async def test_happy_path_tb_shop_overview_against_fake_cdp(self):
        loaded = load_recipe('tb_shop_overview')
        assert loaded is not None
        sample_json = json.dumps({
            'content': {
                'code': 0,
                'data': {'self': {'uv': [100, 120], 'payAmt': [500.0, 600.0]}},
            }
        })
        seen_urls: list[str] = []

        def eval_handler(expr: str) -> dict:
            seen_urls.append(expr)
            return {'ok': True, 'value': sample_json}

        cdp = FakeCdpPage(
            pages={
                'sycm.taobao.com/portal/home.htm': {
                    'elements': {},
                    'evalHandler': eval_handler,
                }
            }
        )
        sleeps: list[float] = []
        result = await run_dsl(
            loaded['raw'],
            send=cdp.send,
            sleep=_recording_sleep(sleeps),
            start='2026-10-03',
            end='2026-11-01',
        )

        assert result.ok is True
        assert result.code == ''
        assert result.recipe_id == 'tb_shop_overview'
        assert result.step_id == 'tmall_store_overview_30d_rpa:read-url'
        assert result.final_url == 'https://sycm.taobao.com/portal/home.htm'
        assert result.outputs['overviewResponse'] == sample_json
        assert result.outputs['finalUrl'] == (
            'https://sycm.taobao.com/portal/home.htm'
        )
        assert result.artifacts[0]['present'] is True
        assert result.artifacts[0]['bytes'] > 0
        assert artifact_status(result)['ok'] is True
        assert any('2026-11-01%7C2026-11-01' in u for u in seen_urls)
        assert all(s['recipe_id'] == 'tb_shop_overview' for s in result.steps)
        assert all(s['step_id'] for s in result.steps)
        assert 3000 in sleeps

    def test_core_actions_including_fetch_file_and_artifacts(self, tmp_path):
        payload_hex = b'PK\x03\x04acme-xlsx-content'.hex()
        dsl = {
            'id': 'acme_core_actions',
            'platform': 'taobao',
            'conditions': {
                'time': {
                    'kind': 'range',
                    'bindings': {'{dateRange}': '$condition.encoded'},
                }
            },
            'template': {
                'defaults': {'timeoutMs': 1000, 'stepGapMs': 0},
                'steps': [
                    {
                        'id': 's:goto',
                        'action': 'goto',
                        'url': 'https://example.com/home',
                    },
                    {'id': 's:sleep', 'action': 'waitTimeout', 'ms': 50},
                    {
                        'id': 's:wait',
                        'action': 'waitFor',
                        'target': [{'by': 'css', 'value': '#ready'}],
                        'state': 'visible',
                    },
                    {
                        'id': 's:click',
                        'action': 'click',
                        'target': [{'by': 'css', 'value': '#btn'}],
                    },
                    {
                        'id': 's:assert',
                        'action': 'assertElement',
                        'target': [{'by': 'css', 'value': '#ready'}],
                        'state': 'visible',
                    },
                    {
                        'id': 's:read',
                        'action': 'readText',
                        'target': [{'by': 'css', 'value': '#summary'}],
                        'outputKey': 'summaryText',
                    },
                    {
                        'id': 's:eval',
                        'action': 'evaluate',
                        'expression': 'return "acme-ok";',
                        'outputKey': 'evalResult',
                    },
                    {
                        'id': 's:fetch',
                        'action': 'fetchFile',
                        'url': 'https://example.com/export.xlsx?d={dateRange}',
                        'outputKey': 'exportFile',
                    },
                    {
                        'id': 's:url',
                        'action': 'readPageUrl',
                        'outputKey': 'finalUrl',
                    },
                ],
            },
            'collection': {
                'artifacts': [
                    {
                        'role': 'business',
                        'kind': 'download_ref',
                        'output_key': 'exportFile',
                    },
                    {
                        'role': 'business',
                        'kind': 'json_string',
                        'output_key': 'summaryText',
                    },
                ]
            },
        }
        cdp = FakeCdpPage(
            pages={
                'example.com/home': {
                    'elements': {
                        '#ready': {'visible': True},
                        '#btn': {'visible': True, 'x': 120, 'y': 240},
                        '#summary': {'visible': True, 'text': 'widget-006'},
                    },
                    'evalValue': 'acme-ok',
                    'fetchFile': {
                        'ok': True,
                        'status': 200,
                        'contentType': 'application/vnd.ms-excel',
                        'filename': 'attachment; filename="acme-report.xlsx"',
                        'bytes': len(bytes.fromhex(payload_hex)),
                        'hex': payload_hex,
                    },
                }
            }
        )
        result = asyncio.run(
            run_dsl(
                dsl,
                send=cdp.send,
                sleep=_noop_sleep,
                start='2026-10-03',
                end='2026-11-01',
                download_dir=tmp_path,
            )
        )
        assert result.ok is True
        assert result.recipe_id == 'acme_core_actions'
        assert result.step_id == 's:url'
        assert result.outputs['summaryText'] == 'widget-006'
        assert result.outputs['evalResult'] == 'acme-ok'
        saved = Path(result.outputs['exportFile'])
        assert saved.is_file()
        assert saved.name == 'acme-report.xlsx'
        assert saved.read_bytes() == b'PK\x03\x04acme-xlsx-content'
        assert any(m == 'Input.dispatchMouseEvent' for m, _ in cdp.calls)
        assert artifact_status(result)['ok'] is True

    async def test_login_guard_trips_into_login_required_and_stops(self):
        loaded = load_recipe('tb_shop_overview')
        assert loaded is not None
        cdp = FakeCdpPage(
            pages={
                'sycm.taobao.com/portal/home.htm': {
                    'elements': {
                        "//input[@id='fm-login-id']": {'visible': True}
                    },
                }
            }
        )
        result = await run_dsl(
            loaded['raw'],
            send=cdp.send,
            sleep=_noop_sleep,
            start='2026-10-03',
            end='2026-11-01',
        )
        assert result.ok is False
        assert result.code == 'LOGIN_REQUIRED'
        assert result.recipe_id == 'tb_shop_overview'
        assert 'LOGIN_REQUIRED' in result.step_id
        # Must stop immediately — never run overview XHR or final readPageUrl
        assert 'overviewResponse' not in result.outputs
        assert 'finalUrl' not in result.outputs
        assert not any(m == 'Input.insertText' for m, _ in cdp.calls)

    async def test_iframe_login_guard_also_trips_login_required(self):
        loaded = load_recipe('tb_shop_overview')
        assert loaded is not None
        cdp = FakeCdpPage(
            pages={
                'sycm.taobao.com/portal/home.htm': {
                    'elements': {},
                    'frameElements': {
                        'iframe#alibaba-login-box': {'visible': True}
                    },
                }
            }
        )
        result = await run_dsl(
            loaded['raw'],
            send=cdp.send,
            sleep=_noop_sleep,
            start='2026-10-03',
            end='2026-11-01',
        )
        assert result.ok is False
        assert result.code == 'LOGIN_REQUIRED'
        assert result.recipe_id == 'tb_shop_overview'
        assert 'LOGIN_REQUIRED' in result.step_id

    @pytest.mark.parametrize('optional', [False, True])
    async def test_out_of_table_action_fails_with_unsupported_action(
        self, optional
    ):
        dsl = {
            'id': 'bad_action_recipe',
            'platform': 'taobao',
            'template': {
                'steps': [
                    {
                        'id': 'step:bad',
                        'action': 'bypassCaptchaMagic',
                        'optional': optional,
                    }
                ]
            },
        }
        cdp = FakeCdpPage()
        result = await run_dsl(dsl, send=cdp.send, sleep=_noop_sleep)
        assert result.ok is False
        assert result.code == 'UNSUPPORTED_ACTION'
        assert result.recipe_id == 'bad_action_recipe'
        assert result.step_id == 'step:bad'
        assert cdp.calls == []

    async def test_wait_timeout_and_step_failed_attribute_recipe_and_step(self):
        timeout_dsl = {
            'id': 'timeout_recipe',
            'platform': 'taobao',
            'template': {
                'steps': [
                    {
                        'id': 'step:wait-missing',
                        'action': 'waitFor',
                        'target': [{'by': 'css', 'value': '#never'}],
                        'state': 'visible',
                        'timeoutMs': 450,
                    }
                ]
            },
        }
        sleeps: list[float] = []
        cdp = FakeCdpPage(pages={'*': {'elements': {}}})
        res_to = await run_dsl(
            timeout_dsl, send=cdp.send, sleep=_recording_sleep(sleeps)
        )
        assert res_to.ok is False
        assert res_to.code == 'STEP_TIMEOUT'
        assert res_to.recipe_id == 'timeout_recipe'
        assert res_to.step_id == 'step:wait-missing'
        assert sum(sleeps) == 450

        fail_dsl = {
            'id': 'fail_recipe',
            'platform': 'taobao',
            'template': {
                'steps': [
                    {
                        'id': 'step:assert-hidden',
                        'action': 'assertElement',
                        'target': [{'by': 'css', 'value': '#banner'}],
                        'state': 'hidden',
                    }
                ]
            },
        }
        cdp2 = FakeCdpPage(
            pages={'*': {'elements': {'#banner': {'visible': True}}}}
        )
        res_fail = await run_dsl(fail_dsl, send=cdp2.send, sleep=_noop_sleep)
        assert res_fail.ok is False
        assert res_fail.code == 'STEP_FAILED'
        assert res_fail.recipe_id == 'fail_recipe'
        assert res_fail.step_id == 'step:assert-hidden'

    async def test_download_file_and_empty_business_data(self, tmp_path):
        dsl = {
            'id': 'dl_recipe',
            'platform': 'taobao',
            'template': {
                'steps': [
                    {
                        'id': 'dl:open',
                        'action': 'goto',
                        'url': 'https://example.com/reports',
                    },
                    {
                        'id': 'dl:click',
                        'action': 'downloadFile',
                        'target': [{'by': 'css', 'value': '#download'}],
                        'outputKey': 'reportFile',
                        'timeoutMs': 2000,
                    },
                ]
            },
            'collection': {
                'artifacts': [
                    {
                        'role': 'business',
                        'kind': 'download_ref',
                        'output_key': 'reportFile',
                    }
                ]
            },
        }
        cdp = FakeCdpPage(
            pages={
                'example.com/reports': {
                    'elements': {'#download': {'visible': True}}
                }
            },
            download_drop=('widget-006.xlsx', b'fake-excel-bytes'),
        )
        res = await run_dsl(
            dsl, send=cdp.send, sleep=_noop_sleep, download_dir=tmp_path
        )
        assert res.ok is True
        assert Path(res.outputs['reportFile']).name == 'widget-006.xlsx'
        assert res.artifacts[0]['present'] is True
        assert res.artifacts[0]['bytes'] == len(b'fake-excel-bytes')

        # Empty artifact yields empty_business_data (not a retry error).
        empty_dsl = {
            'id': 'empty_recipe',
            'platform': 'taobao',
            'template': {
                'steps': [
                    {
                        'id': 'e:read',
                        'action': 'readText',
                        'target': [{'by': 'css', 'value': 'pre'}],
                        'outputKey': 'payload',
                    }
                ]
            },
            'collection': {
                'artifacts': [
                    {
                        'role': 'business',
                        'kind': 'json_string',
                        'output_key': 'payload',
                    }
                ]
            },
        }
        empty_cdp = FakeCdpPage(
            pages={'*': {'elements': {'pre': {'visible': True, 'text': ''}}}}
        )
        empty_res = await run_dsl(
            empty_dsl, send=empty_cdp.send, sleep=_noop_sleep
        )
        assert empty_res.ok is True
        assert artifact_status(empty_res) == {
            'ok': False,
            'reason': 'empty_business_data',
        }

    async def test_eval_fetch_no_driver_and_capability_error_codes(self):
        loaded = load_recipe('tb_shop_overview')
        assert loaded is not None

        # No CDP transport -> NO_DRIVER
        no_drv = await run_dsl(
            loaded['raw'], send=None, start='2026-10-03', end='2026-11-01'
        )
        assert no_drv.ok is False
        assert no_drv.code == 'NO_DRIVER'
        assert no_drv.recipe_id == 'tb_shop_overview'

        # evaluate returning ok=False -> STEP_FAILED with step_id
        cdp_err = FakeCdpPage(
            pages={
                'sycm.taobao.com/portal/home.htm': {
                    'elements': {},
                    'evalError': 'HTTP 500',
                }
            }
        )
        eval_fail = await run_dsl(
            loaded['raw'],
            send=cdp_err.send,
            sleep=_noop_sleep,
            start='2026-10-03',
            end='2026-11-01',
        )
        assert eval_fail.ok is False
        assert eval_fail.code == 'STEP_FAILED'
        assert eval_fail.recipe_id == 'tb_shop_overview'
        assert (
            eval_fail.step_id
            == 'tmall_store_overview_30d_rpa:read-overview-response'
        )

        # fetchFile returning ok=False -> STEP_FAILED with step_id
        excel_recipe = load_recipe('tb_traffic_source_excel')
        assert excel_recipe is not None
        cdp_fetch_err = FakeCdpPage(
            pages={
                'sycm.taobao.com/portal/home.htm': {
                    'elements': {},
                    'fetchFile': {
                        'ok': False,
                        'status': 403,
                        'error': 'HTTP 403',
                    },
                }
            }
        )
        fetch_fail = await run_dsl(
            excel_recipe['raw'],
            send=cdp_fetch_err.send,
            sleep=_noop_sleep,
            start='2026-10-03',
            end='2026-11-01',
        )
        assert fetch_fail.ok is False
        assert fetch_fail.code == 'STEP_FAILED'
        assert fetch_fail.recipe_id == 'tb_traffic_source_excel'
        assert fetch_fail.step_id == 'tb_traffic_source_excel:fetch-excel'

        # Unsupported postprocess capability -> UNSUPPORTED_CAPABILITY
        unknown_recipe = {
            'id': 'acme_unsupported_capability',
            'template': {'steps': [{'action': 'waitTimeout', 'ms': 1}]},
            'collection': {'capabilities': {'after': ['acme_unimplemented']}},
        }
        cap_fail = await run_dsl(
            unknown_recipe,
            send=FakeCdpPage().send,
            sleep=_noop_sleep,
        )
        assert cap_fail.ok is False
        assert cap_fail.code == 'UNSUPPORTED_CAPABILITY'
        assert cap_fail.recipe_id == 'acme_unsupported_capability'

    async def test_supplemental_actions_execute_step_by_step(self):
        dsl = {
            'id': 'acme_supplemental',
            'platform': 'taobao',
            'template': {
                'steps': [
                    {
                        'id': 'sup:goto',
                        'action': 'goto',
                        'url': 'https://example.com/list',
                    },
                    {
                        'id': 'sup:load',
                        'action': 'waitForLoadState',
                        'loadState': 'domcontentloaded',
                    },
                    {
                        'id': 'sup:scroll',
                        'action': 'scrollIntoView',
                        'target': [{'by': 'css', 'value': '#search'}],
                    },
                    {
                        'id': 'sup:bottom',
                        'action': 'scrollToBottom',
                    },
                    {
                        'id': 'sup:hover',
                        'action': 'hover',
                        'target': [{'by': 'css', 'value': '#search'}],
                    },
                    {
                        'id': 'sup:type',
                        'action': 'type',
                        'target': [{'by': 'css', 'value': '#search'}],
                        'value': 'widget-006',
                    },
                    {
                        'id': 'sup:press',
                        'action': 'press',
                        'key': 'Enter',
                    },
                    {
                        'id': 'sup:query',
                        'action': 'queryAll',
                        'containerSelector': 'tr.row',
                        'fields': {
                            'title': {'childSelector': 'td', 'text': True}
                        },
                        'outputKey': 'rows',
                    },
                    {
                        'id': 'sup:assert-text',
                        'action': 'assertText',
                        'target': [{'by': 'css', 'value': '#status'}],
                        'value': 'ready',
                        'match': 'contains',
                    },
                    {
                        'id': 'sup:if',
                        'action': 'if',
                        'condition': {
                            'kind': 'element',
                            'target': [{'by': 'css', 'value': '#missing'}],
                            'state': 'visible',
                            'timeoutMs': 100,
                        },
                        'then': [
                            {
                                'id': 'sup:if-then',
                                'action': 'waitTimeout',
                                'ms': 1,
                            }
                        ],
                        'else': [
                            {
                                'id': 'sup:if-else',
                                'action': 'evaluate',
                                'expression': 'return "else-hit";',
                                'outputKey': 'branchOut',
                            }
                        ],
                    },
                    {
                        'id': 'sup:while',
                        'action': 'while',
                        'condition': {
                            'kind': 'element',
                            'target': [{'by': 'css', 'value': '#never-more'}],
                            'state': 'visible',
                            'timeoutMs': 50,
                        },
                        'maxIterations': 2,
                        'body': [
                            {
                                'id': 'sup:while-body',
                                'action': 'waitTimeout',
                                'ms': 1,
                            }
                        ],
                    },
                ]
            },
        }
        cdp = FakeCdpPage(
            pages={
                'example.com/list': {
                    'elements': {
                        '#search': {'visible': True, 'value': 'widget-006'},
                        '#status': {'visible': True, 'text': 'acme-ready'},
                    },
                    'queryAllItems': [{'title': 'widget-006'}],
                    'evalValue': 'else-hit',
                }
            }
        )
        res = await run_dsl(dsl, send=cdp.send, sleep=_noop_sleep)
        assert res.ok is True
        assert res.outputs['rows'] == [{'title': 'widget-006'}]
        assert res.outputs['branchOut'] == 'else-hit'
        assert any(m == 'Input.dispatchKeyEvent' for m, _ in cdp.calls)


class TestCrossPlatformAndSafetyHygiene:
    """Verify no Windows paths/binaries and action-table invariants."""

    def test_action_tables_cover_core_and_no_windows_literals(self):
        assert CORE_ACTIONS <= SUPPORTED_ACTIONS
        assert len(BUILTIN_RECIPES_DIR.parts) >= 2
        forbidden = re.compile(r'[A-Za-z]:\\\\|\.exe\b|taskkill', re.I)
        for py in (_ROOT / 'app' / 'taobao_collect').glob('*.py'):
            text = py.read_text(encoding='utf-8')
            assert not forbidden.search(text), f'Windows literal in {py}'
