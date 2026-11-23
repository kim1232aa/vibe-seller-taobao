"""Unit tests for the qianniu-sycm skill (metrics, recipes, and ledger).

All test payloads and identifiers are synthetic placeholders (``acme-store``,
round numbers) — zero real store, brand, or customer metrics appear here.
"""

from datetime import UTC, datetime, timedelta, timezone
import importlib.util
import json
from pathlib import Path
import sys

import pytest

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[2]
_SKILL_DIR = _ROOT / 'app' / 'skills_v2' / 'qianniu-sycm'
_SCRIPTS_DIR = _SKILL_DIR / 'scripts'


def _load_script(name: str):
    path = _SCRIPTS_DIR / f'{name}.py'
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


sycm_metrics = _load_script('sycm_metrics')
recipe_loader = _load_script('recipe_loader')
coverage_ledger = _load_script('coverage_ledger')


def _sample_sycm_payload(
    *,
    days: int = 30,
    include_all_mapped: bool = False,
    extra_unknown_fields: int = 5,
) -> dict:
    """Build a synthetic ``content.data.self`` 30-day SYCM response."""
    base_dt = datetime(2026, 10, 15, 0, 0, tzinfo=UTC)
    dates_ms = [
        int((base_dt + timedelta(days=i)).timestamp() * 1000)
        for i in range(days)
    ]

    def series(start: float, step: float) -> list[float]:
        return [round(start + i * step, 4) for i in range(days)]

    self_data: dict = {
        'statDate': dates_ms,
        'userId': 100000001,
        'someText': ['ignore-me'] * days,
        'flagBool': [True] * days,
    }
    if include_all_mapped:
        for idx, field in enumerate(sycm_metrics.SYCM_FIELD_LABELS):
            self_data[field] = series(idx * 10.0, 1.0)
    else:
        self_data['payAmt'] = series(100.0, 10.0)
        self_data['payOrdCnt'] = series(5, 1)
        self_data['uv'] = series(200, 5)
        self_data['pv'] = series(500, 10)

    for idx in range(extra_unknown_fields):
        self_data[f'customMetric_{idx}'] = series(1.0 + idx, 0.5)

    return {
        'content': {
            'code': 0,
            'message': '调用成功',
            'data': {'self': self_data},
        },
        'hasError': False,
    }


class TestSycmMetricsParsing:
    """Verify SYCM 60+ metric mapping, daily series, and failure cases."""

    def test_parses_60_plus_metrics_across_30_day_series(self):
        payload = _sample_sycm_payload(
            days=30, include_all_mapped=True, extra_unknown_fields=5
        )
        parsed = sycm_metrics.parse_sycm_metrics(json.dumps(payload))
        assert parsed is not None
        assert len(sycm_metrics.SYCM_FIELD_LABELS) == 57
        # 57 mapped labels + 5 passthrough unknown fields = 62 metrics
        assert len(parsed['values']) == 62
        assert parsed['as_of'] == '2026-11-13'
        assert parsed['prev_date'] == '2026-11-12'
        assert len(parsed['dates']) == 30

        # Mapped keys use Chinese labels, never raw English keys
        assert 'payAmt' not in parsed['values']
        assert parsed['values']['成交金额'] == 29.0
        assert parsed['yesterday']['成交金额'] == 28.0
        assert parsed['values']['访客数'] == 149.0
        assert parsed['values']['单日签收订单数'] == 539.0
        # Unlisted fields pass through verbatim
        assert parsed['values']['customMetric_0'] == 15.5
        # Ignored / non-numeric fields excluded (including bools!)
        assert 'statDate' not in parsed['values']
        assert 'userId' not in parsed['values']
        assert 'someText' not in parsed['values']
        assert 'flagBool' not in parsed['values']

        # Full 30-day daily series conversion
        daily_items = sycm_metrics.extract_daily_items(parsed)
        assert len(daily_items) == 30
        assert daily_items[0]['bizDate'] == '2026-10-15'
        assert daily_items[-1]['bizDate'] == '2026-11-13'
        assert len(daily_items[-1]['values']) == 62

    def test_stat_date_cst_midnight_formats_consistently(self):
        cst = timezone(timedelta(hours=8))
        ts_ms = int(datetime(2026, 11, 1, 0, 0, tzinfo=cst).timestamp() * 1000)
        assert sycm_metrics.date_label(ts_ms) == '2026-11-01'
        assert sycm_metrics.date_label('2026-11-02') == '2026-11-02'
        assert sycm_metrics.date_label(None) == ''
        assert sycm_metrics.date_label(True) == ''

    def test_rejects_unrecognized_or_empty_payloads(self):
        assert sycm_metrics.parse_sycm_metrics('not-json') is None
        assert sycm_metrics.parse_sycm_metrics({'content': {'code': 0}}) is None
        assert (
            sycm_metrics.parse_sycm_metrics({'content': {'data': {'self': {}}}})
            is None
        )
        assert sycm_metrics.header_for('2026-11-13', '2026-11-12') == [
            '指标',
            '2026-11-13 值',
            '2026-11-12 值',
        ]
        assert sycm_metrics.header_for() == ['指标', '今日值', '昨日值']


def test_failed_api_response_is_not_parsed_as_data():
    payload = _sample_sycm_payload(days=2)
    payload['content']['code'] = 1003
    assert sycm_metrics.parse_sycm_metrics(payload) is None


def test_invalid_day_cannot_realign_numeric_series():
    payload = _sample_sycm_payload(days=2)
    payload['content']['data']['self']['statDate'].append(None)
    assert sycm_metrics.parse_sycm_metrics(payload) is None


def test_rejected_import_keeps_coverage_gap(tmp_path):
    ledger = coverage_ledger.CoverageLedger(tmp_path)
    result = ledger.import_records(
        '经营总览',
        [{'bizDate': '2026-10-08', 'metric': '访客数', 'value': True}],
        coverage_start='2026-10-08',
        coverage_end='2026-10-08',
    )
    assert not result['coverageRecorded']
    assert not ledger.coverage_path.exists()


class TestTrailingWindowQuery:
    """Verify single-day anchor formatting to prevent SYCM code:1003."""

    def test_trailing_window_uses_single_day_end_anchor(self):
        q = sycm_metrics.build_trailing_window_query(
            days=30, as_of='2026-11-03'
        )
        assert q['window_start'] == '2026-10-04'
        assert q['window_end'] == '2026-11-02'
        assert q['days'] == 30
        assert q['single_day'] is True
        assert q['query_start'] == '2026-11-02'
        assert q['query_end'] == '2026-11-02'
        assert q['date_range'] == '2026-11-02|2026-11-02'
        assert q['date_range_encoded'] == '2026-11-02%7C2026-11-02'
        assert q['url'] == (
            'https://sycm.taobao.com/portal/coreIndex/new/trend/v3.json'
            '?dateType=day&dateRange=2026-11-02%7C2026-11-02'
        )

    def test_start_anchor_and_period_mode(self):
        q_start = sycm_metrics.build_trailing_window_query(
            start='2026-10-04',
            end='2026-11-02',
            query_anchor='start',
        )
        assert q_start['date_range_encoded'] == '2026-10-04%7C2026-10-04'

        q_period = sycm_metrics.build_trailing_window_query(
            start='2026-10-04',
            end='2026-11-02',
            mode='period',
        )
        assert q_period['single_day'] is False
        assert q_period['date_range_encoded'] == '2026-10-04%7C2026-11-02'

    def test_invalid_window_inputs_raise(self):
        with pytest.raises(ValueError, match='together'):
            sycm_metrics.build_trailing_window_query(start='2026-10-01')
        with pytest.raises(ValueError, match='cannot follow'):
            sycm_metrics.build_trailing_window_query(
                start='2026-11-05', end='2026-11-01'
            )


class TestDeclarativeRecipes:
    """Verify built-in tb/tmall recipes + optional external DSL directory."""

    def test_builtin_recipes_present_validated_and_compilable(self):
        items = recipe_loader.list_recipes()
        by_id = {item['id']: item for item in items}
        assert {'tb_shop_overview', 'tmall_shop_overview'} <= set(by_id)

        for rid, plat in (
            ('tb_shop_overview', 'taobao'),
            ('tmall_shop_overview', 'tmall'),
        ):
            meta = by_id[rid]
            assert meta['platform'] == plat
            assert meta['origin'] == 'builtin'
            assert meta['verified'] is True
            assert meta['has_login_guard'] is True
            assert meta['uses_same_origin_xhr'] is True
            assert meta['schedule_mode'] == 'trailing_window'
            assert meta['query_anchor'] == 'end'

            loaded = recipe_loader.load_recipe(rid)
            assert loaded is not None
            compiled = recipe_loader.compile_recipe_query(
                loaded['raw'], as_of='2026-11-03'
            )
            steps_json = json.dumps(compiled['steps'], ensure_ascii=False)
            assert '2026-11-02%7C2026-11-02' in steps_json
            assert '{dateRange}' not in steps_json
            assert 'LOGIN_REQUIRED' in steps_json
            assert 'sycm.taobao.com/portal/home.htm' in steps_json

    def test_external_recipes_dir_via_env_and_arg(
        self, tmp_path, monkeypatch, capsys
    ):
        ext_dir = tmp_path / 'external_dsls' / 'taobao'
        ext_dir.mkdir(parents=True)

        custom_recipe = {
            'id': 'custom_sycm_probe',
            'platform': 'taobao',
            'domains': ['经营总览'],
            'template': {
                'steps': [
                    {
                        'id': 'custom:goto',
                        'action': 'goto',
                        'url': 'https://sycm.taobao.com/portal/home.htm',
                    },
                    {
                        'id': 'custom:LOGIN_REQUIRED',
                        'action': 'evaluate',
                        'outputKey': 'overviewResponse',
                        'expression': (
                            'const x = new XMLHttpRequest();'
                            'x.withCredentials = true;'
                            "x.open('GET', '...dateRange={dateRange}', false);"
                        ),
                    },
                ]
            },
            'collection': {
                'schedule': {
                    'mode': 'trailing_window',
                    'days': 30,
                    'query_anchor': 'end',
                },
                'artifacts': [
                    {'kind': 'json_string', 'output_key': 'overviewResponse'}
                ],
            },
        }
        (ext_dir / 'custom_sycm_probe.json').write_text(
            json.dumps(custom_recipe), encoding='utf-8'
        )
        # Same id as built-in must NOT shadow built-in recipe
        shadow = dict(custom_recipe, id='tb_shop_overview', platform='custom')
        (ext_dir / 'shadow.json').write_text(
            json.dumps(shadow), encoding='utf-8'
        )

        monkeypatch.setenv(
            'QIANNIU_SYCM_DSL_DIR', str(tmp_path / 'external_dsls')
        )
        items = recipe_loader.list_recipes()
        by_id = {it['id']: it for it in items}
        assert by_id['custom_sycm_probe']['origin'] == 'external'
        assert by_id['tb_shop_overview']['origin'] == 'builtin'
        assert by_id['tb_shop_overview']['platform'] == 'taobao'

        # Explicit arg overrides env and fails loudly if missing
        loaded = recipe_loader.load_recipe(
            'custom_sycm_probe', recipes_dir=tmp_path / 'external_dsls'
        )
        assert loaded is not None
        recipe_loader.main([
            '--recipes-dir',
            str(tmp_path / 'external_dsls'),
            '--id',
            'custom_sycm_probe',
            '--compile',
            '--today',
            '2026-11-03',
        ])
        compiled_cli = json.loads(capsys.readouterr().out)
        assert compiled_cli['query']['date_range_encoded'] == (
            '2026-11-02%7C2026-11-02'
        )
        with pytest.raises(FileNotFoundError):
            recipe_loader.list_recipes(recipes_dir=tmp_path / 'does_not_exist')

    def test_invalid_recipe_rejected(self):
        with pytest.raises(
            recipe_loader.RecipeValidationError, match='unsupported'
        ):
            recipe_loader.validate_recipe({
                'id': 'bad_recipe',
                'platform': 'taobao',
                'template': {
                    'steps': [{'action': 'evalDangerousUnknownAction'}]
                },
            })


class TestRangeMergeAndGaps:
    """Verify date range merging, gap calculation, and window bounds."""

    def test_merge_ranges_merges_adjacent_and_overlapping(self):
        merged = coverage_ledger.merge_ranges([
            {'start': '2026-10-05', 'end': '2026-10-07'},
            {'start': '2026-10-01', 'end': '2026-10-03'},
            {'start': '2026-10-04', 'end': '2026-10-05'},
            {'start': '2026-10-10', 'end': '2026-10-12'},
            {'start': 'bad-date', 'end': '2026-10-15'},
        ])
        assert merged == [
            {'start': '2026-10-01', 'end': '2026-10-07'},
            {'start': '2026-10-10', 'end': '2026-10-12'},
        ]

    def test_coverage_gaps_splits_uncovered_runs(self):
        covered = [{'start': '2026-10-05', 'end': '2026-10-07'}]
        gaps = coverage_ledger.coverage_gaps(
            covered, '2026-10-01', '2026-10-10'
        )
        assert gaps == [
            {'start': '2026-10-01', 'end': '2026-10-04'},
            {'start': '2026-10-08', 'end': '2026-10-10'},
        ]
        assert (
            coverage_ledger.coverage_gaps(
                [{'start': '2026-10-01', 'end': '2026-10-10'}],
                '2026-10-01',
                '2026-10-10',
            )
            == []
        )

    def test_window_exceeding_366_days_rejected(self):
        with pytest.raises(ValueError, match='366'):
            coverage_ledger.normalize_window('2024-01-01', '2026-12-31')


class TestCoverageLedgerInvariants:
    """Verify JSONL store, empty-result recording, SHA-256 dedup, and CSV."""

    def test_empty_result_invariant(self, tmp_path):
        ledger = coverage_ledger.CoverageLedger(
            tmp_path / 'acme-store', store_id='acme-store'
        )
        # Empty items WITHOUT paired coverage window must fail loudly
        with pytest.raises(ValueError, match='coverage_start'):
            ledger.import_records('经营总览', [])
        with pytest.raises(ValueError, match='together'):
            ledger.import_records('经营总览', [], coverage_start='2026-10-08')

        # Empty items WITH coverage window records coverage without fake rows
        res = ledger.import_records(
            '经营总览',
            [],
            coverage_start='2026-10-08',
            coverage_end='2026-10-10',
            note='valid empty window',
        )
        assert res['ok'] is True
        assert res['imported'] == 0
        assert res['coverageRecorded'] is True
        assert not ledger.records_path.exists()

        plan = ledger.plan_collection(
            '2026-10-08', '2026-10-10', domains=['经营总览']
        )
        assert plan['status'] == 'NO_COLLECTION_REQUIRED'
        assert plan['awaitCollect'] == []

    def test_sha256_dedup_and_per_item_rejection(self, tmp_path):
        ledger = coverage_ledger.CoverageLedger(
            tmp_path / 'acme-store', store_id='acme-store'
        )
        parsed = sycm_metrics.parse_sycm_metrics(_sample_sycm_payload(days=5))
        assert parsed is not None
        items = sycm_metrics.extract_daily_items(parsed)

        first = ledger.import_records(
            '经营总览',
            items,
            coverage_start='2026-10-15',
            coverage_end='2026-10-19',
        )
        assert first['ok'] is True
        assert first['imported'] == 5
        assert first['duplicates'] == 0

        # Re-importing exact same values is idempotent (0 added, 5 duplicates)
        second = ledger.import_records(
            '经营总览',
            items,
            coverage_start='2026-10-15',
            coverage_end='2026-10-19',
        )
        assert second['ok'] is True
        assert second['imported'] == 0
        assert second['duplicates'] == 5

        # Changed value yields a new hash and imports 1 new record
        updated = [{'bizDate': '2026-10-19', 'metric': '访客数', 'value': 999}]
        third = ledger.import_records('经营总览', updated)
        assert third['imported'] == 1

        # Mixed valid & invalid items keep valid items and report rejections
        mixed = ledger.import_records(
            '经营总览',
            [
                {'bizDate': '2026-13-01', 'metric': '访客数', 'value': 1},
                {'bizDate': '2026-10-20', 'metric': '访客数', 'value': True},
                {'bizDate': '2026-10-20', 'metric': '访客数', 'value': 250},
            ],
        )
        assert mixed['ok'] is True
        assert mixed['imported'] == 1
        assert len(mixed['rejected']) == 2

        # Corrupt JSONL line is skipped gracefully on read/query
        with ledger.records_path.open('a', encoding='utf-8') as fh:
            fh.write('{corrupt-json-line\n')
        queried = ledger.query_records(domain='经营总览', metric='访客数')
        assert queried['count'] == 7

    def test_csv_export_utf8_sig_and_gb18030(self, tmp_path):
        ledger = coverage_ledger.CoverageLedger(
            tmp_path / 'acme-store', store_id='acme-store'
        )
        ledger.import_records(
            '经营总览',
            [
                {
                    'bizDate': '2026-10-15',
                    'values': {'成交金额': 100.5, '访客数': 200},
                },
                {
                    'bizDate': '2026-10-16',
                    'values': {'成交金额': 150.0, '访客数': 260},
                },
            ],
            coverage_start='2026-10-15',
            coverage_end='2026-10-16',
        )

        utf8_csv = tmp_path / 'out_utf8_sig.csv'
        res_utf8 = ledger.export_csv(utf8_csv, encoding='utf-8-sig')
        assert res_utf8['rows'] == 2
        raw_utf8 = utf8_csv.read_bytes()
        assert raw_utf8.startswith(b'\xef\xbb\xbf')
        decoded_utf8 = raw_utf8.decode('utf-8-sig')
        assert '日期,平台,采集域,商品ID,成交金额,访客数' in decoded_utf8
        assert '2026-10-15,taobao,经营总览,,100.5,200' in decoded_utf8

        gb_csv = tmp_path / 'out_gb18030.csv'
        res_gb = ledger.export_csv(gb_csv, encoding='gb18030', layout='long')
        assert res_gb['rows'] == 4
        raw_gb = gb_csv.read_bytes()
        assert not raw_gb.startswith(b'\xef\xbb\xbf')
        with pytest.raises(UnicodeDecodeError):
            raw_gb.decode('utf-8')
        decoded_gb = raw_gb.decode('gb18030')
        assert '日期,平台,采集域,商品ID,指标,数值,指标ID,周期' in decoded_gb
        assert '2026-10-16,taobao,经营总览,,成交金额,150.0,,d' in decoded_gb

        with pytest.raises(ValueError, match='unsupported CSV encoding'):
            ledger.export_csv(tmp_path / 'bad.csv', encoding='latin-1')

    def test_cli_entrypoints_round_trip(self, tmp_path, capsys):
        raw_file = tmp_path / 'sycm_raw.json'
        raw_file.write_text(
            json.dumps(_sample_sycm_payload(days=3)), encoding='utf-8'
        )
        sycm_metrics.main(['parse', str(raw_file), '--daily'])
        items_json = capsys.readouterr().out
        items_file = tmp_path / 'items.json'
        items_file.write_text(items_json, encoding='utf-8')

        store_dir = tmp_path / 'ledger' / 'acme-store'
        coverage_ledger.main([
            'import',
            '--store-id',
            'acme-store',
            '--store-dir',
            str(store_dir),
            '--file',
            str(items_file),
            '--coverage-start',
            '2026-10-15',
            '--coverage-end',
            '2026-10-17',
        ])
        capsys.readouterr()
        out_csv = tmp_path / 'cli_export.csv'
        coverage_ledger.main([
            'export',
            '--store-id',
            'acme-store',
            '--store-dir',
            str(store_dir),
            '--out',
            str(out_csv),
            '--encoding',
            'gb18030',
        ])
        capsys.readouterr()
        assert '成交金额' in out_csv.read_text(encoding='gb18030')


class TestSkillAndManifestAlignment:
    """Verify SKILL.md metadata, script paths, and MANIFEST registration."""

    def test_skill_files_registered_in_manifest(self):
        manifest = set(
            (_ROOT / 'app' / 'skills_v2' / 'MANIFEST.txt')
            .read_text(encoding='utf-8')
            .split()
        )
        for path in _SKILL_DIR.rglob('*'):
            if not path.is_file() or '__pycache__' in path.parts:
                continue
            rel = path.relative_to(_ROOT / 'app' / 'skills_v2').as_posix()
            assert rel in manifest, f'{rel} missing from MANIFEST.txt'

        skill_md = (_SKILL_DIR / 'SKILL.md').read_text(encoding='utf-8')
        assert 'requires: [qianniu-shared]' in skill_md
        assert 'LOGIN_REQUIRED' in skill_md
        assert 'code: 1003' in skill_md
        assert '.claude/skills/qianniu-sycm/scripts/sycm_metrics.py' in skill_md
        assert (
            '.claude/skills/qianniu-sycm/scripts/recipe_loader.py' in skill_md
        )
        assert (
            '.claude/skills/qianniu-sycm/scripts/coverage_ledger.py' in skill_md
        )
