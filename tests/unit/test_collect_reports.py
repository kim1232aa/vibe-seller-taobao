from __future__ import annotations

import importlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys

import pytest

from app.taobao_collect import compile_execution, load_recipe, run_dsl

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[2]
ADS_PATH = (
    ROOT / 'app' / 'skills_v2' / 'qianniu-ads' / 'scripts' / 'ads_report.py'
)


def test_top_recipe_is_own_shop_readonly_and_explicitly_unverified():
    loaded = load_recipe('tb_shop_top_items')
    assert loaded is not None, 'own-shop TOP recipe is missing'
    assert loaded['meta']['verified'] is False
    plan = compile_execution(
        loaded['raw'], start='2026-11-01', end='2026-11-07'
    )
    assert plan['postprocess'] == ['sycm_top']
    assert {op['op'] for op in plan['ops']} <= {
        'goto',
        'sleep',
        'eval',
        'wait',
        'assert',
    }
    assert plan['params']['pageSize'] == 10
    assert plan['params']['orderBy'] == 'payAmt'
    expression = next(
        op['expr']
        for op in plan['ops']
        if op.get('output_key') == 'sycm_top_response'
    )
    assert '/cc/item/view/excel/top.json' in expression
    assert 'shopId=' not in expression and 'sellerId=' not in expression


async def test_top_parser_runs_in_real_postprocess_and_keeps_zero_metrics():
    loaded = load_recipe('tb_shop_top_items')
    assert loaded is not None, 'own-shop TOP recipe is missing'
    raw = {
        'code': 0,
        'data': {
            'total': 1,
            'data': [
                {
                    'itemId': {'value': '100000000001'},
                    'title': 'widget-006',
                    'payAmt': {'value': 0},
                    'uv': {'value': 20},
                    'payItmCnt': {'value': 0},
                    'rank': 1,
                }
            ],
        },
    }

    async def send(method, params):
        if method == 'Page.navigate':
            return {'frameId': 'acme'}
        if params.get('expression') == 'location.href':
            return {
                'result': {'value': 'https://sycm.taobao.com/portal/home.htm'}
            }
        return {'result': {'value': {'ok': True, 'value': json.dumps(raw)}}}

    async def no_sleep(_ms):
        pass

    result = await run_dsl(loaded['raw'], send=send, sleep=no_sleep)
    assert result.ok, result.error
    top = result.outputs['sycm_top']
    assert top['scope'] == 'self'
    assert top['items'][0]['item_id'] == '100000000001'
    assert top['items'][0]['pay_amount'] == 0
    assert top['items'][0]['visitors'] == 20
    assert top['items'][0]['pay_items'] == 0


@pytest.mark.parametrize(
    'payload',
    [
        '<html>请拖动滑块完成验证</html>',
        {'code': 'FAIL_SYS_USER_VALIDATE', 'data': []},
        {'code': 0, 'data': {'unknown': 12}},
        {'code': 0, 'data': [{'itemId': 'not-a-product'}]},
        {'code': 0, 'data': [{'itemId': '100000000001', 'item': None}]},
        {'code': 0, 'data': [{'itemId': '100000000001', 'item': 'acme'}]},
    ],
)
def test_top_parser_refuses_invalid_or_challenge_responses(payload):
    assert importlib.util.find_spec('app.taobao_collect.sycm_top')
    parser = importlib.import_module('app.taobao_collect.sycm_top')
    with pytest.raises(ValueError):
        parser.parse_shop_top(payload)


@pytest.mark.parametrize(
    'kind,header,key,value',
    [
        ('keyword', '关键词', 'keyword', 'widget'),
        ('region', '地域', 'region', 'acme-region'),
        ('creative', '创意名称', 'creative', 'acme-creative'),
        ('audience', '人群名称', 'audience', 'acme-audience'),
        ('campaign', '计划名称', 'campaign', 'acme-campaign'),
        ('scene', '场景名称', 'scene', 'acme-scene'),
        ('coupon', '权益名称', 'coupon', 'acme-coupon'),
        ('content', '内容名称', 'content', 'acme-content'),
    ],
)
def test_ads_cli_supports_each_export_type_without_losing_columns(
    tmp_path,
    kind,
    header,
    key,
    value,
):
    source = tmp_path / 'report.csv'
    source.write_text(
        f'报表\n{header},平均点击花费,花费,总成交金额,直接成交金额,自定义指标\n'
        f'{value},2.00,20.00,50.00,30.00,9\n',
        encoding='utf-8-sig',
    )
    result = subprocess.run(
        [sys.executable, str(ADS_PATH), str(source), '--report-type', kind],
        capture_output=True,
        text=True,
        encoding='utf-8',
    )
    assert result.returncode == 0, result.stderr
    lines = result.stdout.strip().splitlines()
    row = dict(zip(lines[0].split('\t'), lines[1].split('\t'), strict=True))
    assert row[key] == value
    assert row['spend'] == '20.00'
    assert row['cpc'] == '2.00'
    assert row['gmv'] == '50.00'
    assert row['direct_gmv'] == '30.00'
    assert row['source:自定义指标'] == '9'


def test_ads_wrong_report_type_fails_instead_of_dropping_dimension(tmp_path):
    source = tmp_path / 'report.csv'
    source.write_text('地域,花费,点击量\nacme,10,2\n', encoding='gb18030')
    result = subprocess.run(
        [
            sys.executable,
            str(ADS_PATH),
            str(source),
            '--report-type',
            'keyword',
        ],
        capture_output=True,
        text=True,
        encoding='utf-8',
    )
    assert result.returncode != 0
    assert 'keyword' in result.stderr
