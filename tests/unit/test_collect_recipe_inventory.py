"""Unit tests for Taobao collect recipes, selection, and CDP RPA executor.

All tests run completely offline using an injected fake CDP ``send`` transport
and no-op millisecond ``sleep``. All test identifiers and payloads are
synthetic placeholders (``acme``, ``widget-006``, ``100000000001``).
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from app.taobao_collect import (
    RPA_CODES,
    NoRunnableRecipesError,
    RpaError,
    build_execution,
    compile_execution,
    list_recipes,
    load_recipe,
    recipe_stats,
    select_recipes_for_account,
    select_runnable_recipes,
    trailing_window,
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
    'tb_shop_top_items',
})


class TestRecipeAssetsAndManifest:
    """Verify the recipe inventory and MANIFEST registration."""

    def test_all_16_recipes_exist_and_keep_upstream_metadata(self):
        files = sorted(_RECIPES_TAOBAO.glob('*.json'))
        assert len(files) == 16
        by_id = {m['id']: m for m in list_recipes(platform='taobao')}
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


class TestSelectionAndStats:
    """Verify pure selection filters, per-domain stats, and empty refusal."""

    def test_unverified_excluded_by_default_included_when_requested(self):
        inv = list_recipes(platform='taobao')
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
        inv = list_recipes(platform='taobao') + [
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
        inv = list_recipes(platform='taobao')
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
        inv = list_recipes(platform='taobao')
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
        assert stats['total'] == 16
        assert stats['verified'] == 13
        assert stats['runnable'] == 13
        by = stats['by_domain']
        assert by['经营总览'] == {
            'total': 2,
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
            'total': 13,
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
