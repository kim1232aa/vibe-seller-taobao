"""Unit tests for Taobao collect recipes, selection, and CDP RPA executor.

All tests run completely offline using an injected fake CDP ``send`` transport
and no-op millisecond ``sleep``. All test identifiers and payloads are
synthetic placeholders (``acme``, ``widget-006``, ``100000000001``).
"""

from __future__ import annotations

import asyncio
from datetime import date
import json
from pathlib import Path
import re

import pytest

from app.taobao_collect import (
    BUILTIN_RECIPES_DIR,
    CORE_ACTIONS,
    RPA_CODES,
    SUPPORTED_ACTIONS,
    NoRunnableRecipesError,
    RpaError,
    artifact_status,
    build_execution,
    compile_execution,
    list_recipes,
    load_recipe,
    recipe_stats,
    run_dsl,
    run_ops,
    select_recipes_for_account,
    select_runnable_recipes,
    trailing_window,
)
from app.taobao_collect.artifacts import unwrap_cdp_eval
from app.taobao_collect.js_prelude import (
    expr_query_all,
    expr_read_value,
    expr_type,
)

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[2]
_SKILL_DIR = _ROOT / 'app' / 'skills_v2' / 'qianniu-collect'
_RECIPES_TAOBAO = _SKILL_DIR / 'recipes' / 'taobao'
_MANIFEST = _ROOT / 'app' / 'skills_v2' / 'MANIFEST.txt'

_VERIFIED_IDS = frozenset({
    'tb_ads_product_promotion',
    'tb_product_image_detail',
    'tb_product_lost_to_competitor',
    'tb_product_overall_metrics',
    'tb_product_refund_by_sku',
    'tb_product_refund_completed',
    'tb_product_refund_overall',
    'tb_product_refund_reason',
    'tb_product_roi',
    'tb_product_sku_metrics',
    'tb_product_traffic_by_audience',
    'tb_product_traffic_source',
    'tb_shop_overview',
})
_UNVERIFIED_IDS = frozenset({
    'tb_inventory_product',
    'tb_traffic_source_excel',
})


async def _noop_sleep(_ms: float) -> None:
    return None


def _recording_sleep(sleeps: list[float]):
    async def sleep(ms: float) -> None:
        sleeps.append(ms)

    return sleep


class FakeCdpPage:
    """Programmable fake CDP transport matching ``send(method, params)``."""

    def __init__(
        self,
        *,
        initial_url: str = 'about:blank',
        pages: dict[str, dict] | None = None,
        eval_exceptions: set[str] | None = None,
        allow_download_behavior: bool = True,
        download_drop: tuple[str, bytes] | None = None,
    ) -> None:
        self.url = initial_url
        self.pages = pages or {}
        self.eval_exceptions = eval_exceptions or set()
        self.allow_download_behavior = allow_download_behavior
        self.download_drop = download_drop
        self.download_dir: Path | None = None
        self.calls: list[tuple[str, dict]] = []

    def _page_state(self) -> dict:
        if self.url in self.pages:
            return self.pages[self.url]
        for key, state in self.pages.items():
            if key != '*' and key in self.url:
                return state
        return self.pages.get('*', {})

    async def send(self, method: str, params: dict) -> dict:
        self.calls.append((method, params))
        if method == 'Page.navigate':
            self.url = str(params['url'])
            return {'frameId': 'main'}
        if method in {
            'Browser.setDownloadBehavior',
            'Page.setDownloadBehavior',
        }:
            if not self.allow_download_behavior:
                raise RuntimeError('download behavior unsupported')
            self.download_dir = Path(str(params['downloadPath']))
            return {}
        if method in {'Input.dispatchMouseEvent', 'Input.dispatchKeyEvent'}:
            return {}
        if method != 'Runtime.evaluate':
            raise RuntimeError(f'unexpected CDP method: {method}')

        expr = str(params.get('expression') or '')
        if expr == 'location.href':
            return {'result': {'value': self.url}}
        if expr == 'document.readyState':
            return {
                'result': {
                    'value': self._page_state().get('readyState', 'complete')
                }
            }

        for marker in self.eval_exceptions:
            if marker in expr:
                return {
                    'result': {'type': 'object', 'subtype': 'error'},
                    'exceptionDetails': {'text': f'Uncaught {marker}'},
                }

        state = self._page_state()
        if 'fetchfile' in expr.lower() or 'x-user-defined' in expr:
            resp = state.get('fetchFile')
            if resp is not None:
                return {'result': {'value': resp}}

        if 'window.__rpa' in expr:
            return {'result': {'value': self._eval_dom(expr, state)}}

        if 'const v = (function(){' in expr:
            if 'evalError' in state:
                return {
                    'result': {
                        'value': {'ok': False, 'error': state['evalError']}
                    }
                }
            if 'evalHandler' in state:
                return {'result': {'value': state['evalHandler'](expr)}}
            return {
                'result': {
                    'value': {'ok': True, 'value': state.get('evalValue')}
                }
            }

        return {'result': {'value': None}}

    def _eval_dom(self, expr: str, state: dict) -> dict:
        elements = state.get('elements') or {}
        if 'scrollIntoView' in expr and 'getBoundingClientRect' not in expr:
            # Scroll action when no click/rect
            if 'window.scrollTo' in expr:
                return {'ok': True}

        matched_sel = None
        for sel in elements:
            if json.dumps(sel, ensure_ascii=False)[1:-1] in expr or sel in expr:
                matched_sel = sel
                break

        # Cross-origin iframe check
        if (
            state.get('crossOriginBlocked')
            and 'frame' in expr
            and 'scopedDoc' in expr
            and state['crossOriginBlocked'] in expr
        ):
            return {'blocked': True}

        # Frame-scoped login guard: only match inside frame if frameElements set
        frame_elements = state.get('frameElements') or {}
        if (
            'iframe#alibaba-login-box' in expr
            and 'scopedDoc' in expr
            and 'hit = window.__rpa.find(' in expr
        ):
            # Distinguish main-doc login guard vs iframe-scoped login guard
            tail = expr.split('window.__rpa.find(', 1)[1]
            # Second arg is frameSpec (non-null when frame-scoped)
            if ', null);' not in tail:
                for fsel, fmeta in frame_elements.items():
                    if fsel in tail:
                        return {
                            'found': True,
                            'visible': fmeta.get('visible', True),
                        }
                return {'found': False, 'visible': False}

        el = elements.get(matched_sel) if matched_sel else None

        if 'const spec =' in expr or 'window.__rpa.selectNodes' in expr:
            return {'ok': True, 'items': state.get('queryAllItems', [])}

        if 'w: Math.round(r.width)' in expr:
            if not el:
                return {'found': False}
            if 'x' in el and 'y' in el:
                return {
                    'found': True,
                    'visible': el.get('visible', True),
                    'x': el['x'],
                    'y': el['y'],
                    'w': 40,
                    'h': 20,
                }
            return {'found': True, 'visible': el.get('visible', True)}

        if 'hit.el.click()' in expr:
            if not el:
                return {'found': False}
            if self.download_drop and self.download_dir:
                name, body = self.download_drop
                self.download_dir.mkdir(parents=True, exist_ok=True)
                (self.download_dir / name).write_bytes(body)
            return {'found': True, 'clicked': el.get('clicked', True)}

        if "m === 'value'" in expr and "m === 'innerHTML'" in expr:
            if not el:
                return {'found': False}
            return {'found': True, 'text': str(el.get('text', ''))}

        if 'el.focus()' in expr and 'HTMLInputElement.prototype' in expr:
            if not el:
                return {'found': False}
            return {'found': True, 'value': el.get('value', '')}

        if 'getAttribute(' in expr:
            if not el:
                return {'found': False}
            return {'found': True, 'value': el.get('attr')}

        if "MouseEvent('mouseover'" in expr:
            return {'found': bool(el)}

        if 'hit.el.scrollIntoView' in expr:
            return {'found': bool(el)}

        if not el:
            return {'found': False, 'visible': False}
        return {'found': True, 'visible': el.get('visible', True)}


class TestRecipeAssetsAndManifest:
    """Verify verbatim 15 Taobao recipes and MANIFEST registration."""

    def test_all_15_recipes_exist_and_keep_upstream_metadata(self):
        files = sorted(_RECIPES_TAOBAO.glob('*.json'))
        assert len(files) == 15
        by_id = {m['id']: m for m in list_recipes()}
        assert set(by_id) == _VERIFIED_IDS | _UNVERIFIED_IDS
        for rid in _VERIFIED_IDS:
            assert by_id[rid]['verified'] is True
            assert by_id[rid]['domains']
        for rid in _UNVERIFIED_IDS:
            assert by_id[rid]['verified'] is False
        assert by_id['tb_shop_overview']['needsParams'] is False
        assert by_id['tb_ads_product_promotion']['needsParams'] is False
        assert by_id['tb_traffic_source_excel']['needsParams'] is False
        assert by_id['tb_product_overall_metrics']['needsParams'] is True
        assert by_id['tb_product_image_detail']['needsParams'] is True
        assert by_id['tb_inventory_product']['needsParams'] is True
        assert by_id['tb_shop_overview']['scheduleMode'] == 'trailing_window'
        assert by_id['tb_shop_overview']['artifacts'] == ['overviewResponse']

    def test_all_qianniu_collect_files_registered_in_manifest(self):
        manifest_entries = set(_MANIFEST.read_text(encoding='utf-8').split())
        assert 'qianniu-collect/SKILL.md' in manifest_entries
        for path in _SKILL_DIR.rglob('*'):
            if not path.is_file():
                continue
            rel = path.relative_to(_ROOT / 'app' / 'skills_v2').as_posix()
            assert rel in manifest_entries, f'{rel} missing from MANIFEST.txt'

    def test_all_13_verified_and_excel_recipes_compile(self):
        for rid in sorted(_VERIFIED_IDS | {'tb_traffic_source_excel'}):
            loaded = load_recipe(rid)
            assert loaded is not None
            compiled = compile_execution(
                loaded['raw'],
                start='2026-10-03',
                end='2026-11-01',
                params={'productIds': ['100000000001']},
                run_id='run_test_01',
            )
            assert compiled['recipe_id'] == rid
            assert len(compiled['ops']) > 0


class TestPlaceholderSubstitution:
    """Verify condition bindings, defaults, and unresolved rejection."""

    def test_trailing_window_single_day_anchor_for_sycm_overview(self):
        win = trailing_window(date(2026, 11, 2), 30)
        assert win == {'start': '2026-10-03', 'end': '2026-11-01', 'days': 30}

        loaded = load_recipe('tb_shop_overview')
        assert loaded is not None
        plan = build_execution(
            loaded['raw'], start='2026-10-03', end='2026-11-01'
        )
        assert plan['window'] == {'start': '2026-10-03', 'end': '2026-11-01'}
        assert plan['query'] == {
            'start': '2026-11-01',
            'end': '2026-11-01',
            'single_day': True,
        }
        assert plan['vars']['dateRange'] == '2026-11-01%7C2026-11-01'

    def test_filter_and_run_id_bindings_and_template_defaults(self):
        lingyang = load_recipe('tb_product_overall_metrics')
        assert lingyang is not None
        compiled = compile_execution(
            lingyang['raw'],
            start='2026-10-03',
            end='2026-11-01',
            params={'productIds': ['100000000001', '100000000002']},
        )
        type_ops = [
            o
            for o in compiled['ops']
            if '100000000001\\n100000000002' in str(o.get('expr', ''))
        ]
        assert type_ops

        ads = load_recipe('tb_ads_product_promotion')
        assert ads is not None
        ads_compiled = compile_execution(
            ads['raw'],
            start='2026-10-03',
            end='2026-11-01',
            run_id='acme_run_42',
        )
        assert ads_compiled['ops'][0]['url'].endswith(
            'startTime=2026-10-03&endTime=2026-11-01'
        )
        assert any('acme_run_42' in str(o) for o in ads_compiled['ops'])

        # template.defaults supplies placeholder fallback; params overrides it.
        dsl = {
            'id': 'defaults_demo',
            'platform': 'taobao',
            'template': {
                'defaults': {'timeoutMs': 1000, 'shopTag': 'acme-default'},
                'steps': [
                    {
                        'id': 's1',
                        'action': 'goto',
                        'url': 'https://example.com/?shop={shopTag}',
                    }
                ],
            },
        }
        c1 = compile_execution(dsl)
        assert c1['ops'][0]['url'] == 'https://example.com/?shop=acme-default'
        c2 = compile_execution(dsl, params={'shopTag': 'widget-006'})
        assert c2['ops'][0]['url'] == 'https://example.com/?shop=widget-006'

    def test_unresolved_placeholder_raises_invalid_dsl(self):
        dsl = {
            'id': 'missing_param_recipe',
            'platform': 'taobao',
            'template': {
                'steps': [
                    {
                        'id': 'step:open',
                        'action': 'goto',
                        'url': 'https://example.com/?item={productId}',
                    }
                ]
            },
        }
        with pytest.raises(RpaError) as exc_info:
            compile_execution(dsl, start='2026-10-03', end='2026-11-01')
        assert exc_info.value.code == RPA_CODES['INVALID_DSL']
        assert exc_info.value.recipe_id == 'missing_param_recipe'
        assert exc_info.value.unresolved == ['{productId}']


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
        inv_recipe = load_recipe('tb_inventory_product')
        assert inv_recipe is not None
        cap_fail = await run_dsl(
            inv_recipe['raw'],
            send=FakeCdpPage().send,
            sleep=_noop_sleep,
            params={'scope': 'all'},
        )
        assert cap_fail.ok is False
        assert cap_fail.code == 'UNSUPPORTED_CAPABILITY'
        assert cap_fail.recipe_id == 'tb_inventory_product'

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


class TestSelectionAndStats:
    """Verify pure selection filters, per-domain stats, and empty refusal."""

    def test_unverified_excluded_by_default_included_when_requested(self):
        inv = list_recipes()
        account = {'id': 'acme-1', 'platform': 'taobao'}
        sel = select_recipes_for_account(account, inv)
        assert sel['ok'] is True
        assert set(sel['picked_ids']) == _VERIFIED_IDS
        assert set(sel['skipped']['unverified']) == _UNVERIFIED_IDS

        sel_all = select_recipes_for_account(
            account, inv, include_unverified=True
        )
        assert set(sel_all['picked_ids']) == _VERIFIED_IDS | _UNVERIFIED_IDS

    def test_domain_intersection_and_unsupported_gates(self):
        inv = list_recipes() + [
            {
                'id': 'tb_future_unsupported',
                'platform': 'taobao',
                'domains': ['经营总览'],
                'verified': True,
                'unsupported': True,
                'needsParams': False,
                'hasDownload': False,
            },
            {
                'id': 'jd_other_platform',
                'platform': 'jd',
                'domains': ['经营总览'],
                'verified': True,
                'unsupported': False,
                'needsParams': False,
                'hasDownload': False,
            },
        ]
        acc = {
            'id': 'acme-2',
            'platform': 'taobao',
            'collection': {'domains': ['服务履约']},
        }
        sel = select_recipes_for_account(acc, inv)
        assert set(sel['picked_ids']) == {
            'tb_product_refund_overall',
            'tb_product_refund_by_sku',
            'tb_product_refund_completed',
            'tb_product_refund_reason',
        }
        assert 'tb_future_unsupported' in sel['skipped']['unsupported']
        assert 'jd_other_platform' in sel['skipped']['otherPlatform']
        assert 'tb_shop_overview' in sel['skipped']['domain']

    def test_needs_params_gate_respects_platform_and_auto_params(self):
        inv = list_recipes()
        # With auto_params=False, needsParams recipes are gated out.
        acc_tb = {'id': 'acme-3', 'platform': 'taobao'}
        gated = select_recipes_for_account(acc_tb, inv, auto_params=False)
        assert set(gated['picked_ids']) == {
            'tb_shop_overview',
            'tb_ads_product_promotion',
        }
        assert len(gated['skipped']['needsParams']) == 12

        # Platform without auto param fetching (e.g. jd) still skips needsParams
        # even when auto_params=True unless allow_needs_params=True.
        jd_inv = [
            {
                'id': 'jd_needs_param',
                'platform': 'jd',
                'domains': ['商品供给'],
                'verified': True,
                'needsParams': True,
                'unsupported': False,
                'hasDownload': False,
            }
        ]
        jd_sel = select_recipes_for_account(
            {'id': 'acme-jd', 'platform': 'jd'}, jd_inv, auto_params=True
        )
        assert jd_sel['ok'] is False
        assert jd_sel['skipped']['needsParams'] == ['jd_needs_param']

    def test_empty_selection_refuses_explicitly(self):
        inv = list_recipes()
        acc_bad_domain = {
            'id': 'acme-empty',
            'platform': 'taobao',
            'collection': {'domains': ['竞争洞察']},
        }
        sel = select_recipes_for_account(acc_bad_domain, inv)
        assert sel['ok'] is False
        assert sel['code'] == 'NO_DSL_FOR_DOMAINS'
        assert sel['picked_ids'] == []
        assert '竞争洞察' in sel['error']

        with pytest.raises(NoRunnableRecipesError) as exc_info:
            select_runnable_recipes(acc_bad_domain, inv)
        assert exc_info.value.code == 'NO_DSL_FOR_DOMAINS'
        assert '竞争洞察' in str(exc_info.value)

    def test_per_domain_stats_counts(self):
        stats = recipe_stats('taobao')
        assert stats['platform'] == 'taobao'
        assert stats['total'] == 15
        assert stats['verified'] == 13
        assert stats['runnable'] == 13
        by = stats['by_domain']
        assert by['经营总览'] == {
            'total': 1,
            'verified': 1,
            'needs_params': 0,
            'runnable': 1,
        }
        assert by['服务履约'] == {
            'total': 4,
            'verified': 4,
            'needs_params': 0,
            'runnable': 4,
        }
        assert by['商品供给'] == {
            'total': 12,
            'verified': 11,
            'needs_params': 1,
            'runnable': 11,
        }
        assert by['流量转化'] == {
            'total': 3,
            'verified': 2,
            'needs_params': 0,
            'runnable': 2,
        }
        assert by['运营推广'] == {
            'total': 2,
            'verified': 2,
            'needs_params': 0,
            'runnable': 2,
        }

        stats_no_auto = recipe_stats('taobao', auto_params=False)
        assert stats_no_auto['runnable'] == 2
        assert stats_no_auto['by_domain']['商品供给']['runnable'] == 0


class TestCrossPlatformAndSafetyHygiene:
    """Verify no Windows paths/binaries and action-table invariants."""

    def test_action_tables_cover_core_and_no_windows_literals(self):
        assert CORE_ACTIONS <= SUPPORTED_ACTIONS
        assert len(BUILTIN_RECIPES_DIR.parts) >= 2
        forbidden = re.compile(r'[A-Za-z]:\\\\|\.exe\b|taskkill', re.I)
        for py in (_ROOT / 'app' / 'taobao_collect').glob('*.py'):
            text = py.read_text(encoding='utf-8')
            assert not forbidden.search(text), f'Windows literal in {py}'
