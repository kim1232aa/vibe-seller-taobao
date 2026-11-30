"""Ported Qwen store-operations scripts keep their deterministic outputs."""

import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
SKILLS = ROOT / 'app' / 'skills_v2'


def _run(skill, script, data, tmp_path):
    source = tmp_path / 'input.json'
    output = tmp_path / 'output.json'
    source.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    args = [str(SKILLS / skill / 'scripts' / script), str(source)]
    if script == 'score_items.py':
        args.extend(['-o', str(output)])
    else:
        args.append(str(output))
    subprocess.run(
        [sys.executable, *args],
        check=True,
        capture_output=True,
        text=True,
        encoding='utf-8',
    )
    return json.loads(output.read_text(encoding='utf-8'))


def test_item_health_scores_and_tiers(tmp_path):
    result = _run(
        'qianniu-store-health',
        'score_items.py',
        [
            {
                'itemId': 'A',
                'payAmt': 1000,
                'uv': 1000,
                'payItmCnt': 10,
                'payRate': 0.02,
                'uvValue': 1.0,
                'pDROI': 3,
                'refundAmt': 0,
                'cartByrCnt': 100,
                'favorCnt': 100,
            },
            {
                'itemId': 'B',
                'payAmt': 100,
                'uv': 100,
                'payItmCnt': 1,
                'payRate': 0.01,
                'uvValue': 0.5,
                'pDROI': 0,
                'refundAmt': 20,
                'cartByrCnt': 5,
                'favorCnt': 5,
            },
            {
                'itemId': 'C',
                'payAmt': 0,
                'uv': 50,
                'payItmCnt': 0,
                'payRate': 0,
                'uvValue': 0,
                'pDROI': 0,
                'refundAmt': 0,
                'cartByrCnt': 0,
                'favorCnt': 0,
            },
        ],
        tmp_path,
    )

    by_id = {item['itemId']: item for item in result['items']}
    assert result['summary']['count'] == 3
    assert by_id['A']['tier'] == '爆款'
    assert by_id['B']['tier'] == '风险款'
    assert by_id['C']['action'] == '降低资源'
    assert result['meta']['dimensionWeights']['scale'] == 0.30


def test_periodic_review_layers_and_tasks(tmp_path):
    result = _run(
        'qianniu-store-review',
        'periodic_review.py',
        {
            'current': {
                'pay_amt': 1200,
                'pay_buyers': 10,
                'new_buyers': 4,
            },
            'previous': {'pay_amt': 1000, 'pay_buyers': 8},
            'channels': [
                {
                    'name': '搜索',
                    'pay_amt': 800,
                    'pay_amt_prev': 600,
                },
                {
                    'name': '推荐',
                    'pay_amt': 100,
                    'pay_amt_prev': 300,
                },
            ],
            'items': [
                {
                    'item_id': 'A',
                    'pay_amt': 500,
                    'pay_amt_prev': 400,
                    'refund_amt': 0,
                    'ad_cost': 100,
                    'ad_roi': 2,
                },
                {
                    'item_id': 'B',
                    'pay_amt': 100,
                    'pay_amt_prev': 200,
                    'refund_amt': 20,
                    'ad_cost': 50,
                    'ad_roi': 0.2,
                },
            ],
            'shop_ad_roi_avg': 2,
        },
        tmp_path,
    )

    assert result['summary']['pay_delta'] == 200
    assert result['summary']['top_growth_channel'] == '搜索'
    assert result['summary']['top_loss_channel'] == '推荐'
    assert result['next_period_tasks']['continue'][0]['object'] == '搜索'
    assert any(
        task['object'] == 'B'
        for task in result['next_period_tasks']['reduce']
    )


def test_daily_operations_decomposes_and_prioritizes(tmp_path):
    result = _run(
        'qianniu-store-daily',
        'operations_analysis.py',
        {
            'current': {'uv': 1000, 'pay_rate': 0.02, 'aov': 50},
            'baseline': {'uv': 900, 'pay_rate': 0.02, 'aov': 50},
            'sources': [
                {'name': '搜索', 'uv': 600, 'uv_prev': 500},
                {'name': '推荐', 'uv': 100, 'uv_prev': 200},
            ],
            'shop_avg': {
                'cvr': 0.02,
                'cart_pay_ratio': 0.5,
                'ad_roi': 2,
                'ad_ctr': 0.05,
            },
            'items': [
                {
                    'item_id': 'A',
                    'pay_amt': 1000,
                    'pay_amt_prev': 800,
                    'cvr': 0.03,
                    'cart': 20,
                    'pay_buyers': 5,
                    'refund_amt': 0,
                    'ad_cost': 100,
                    'ad_roi': 3,
                    'ad_ctr': 0.06,
                },
                {
                    'item_id': 'B',
                    'pay_amt': 100,
                    'pay_amt_prev': 200,
                    'cvr': 0.01,
                    'cart': 20,
                    'pay_buyers': 1,
                    'refund_amt': 20,
                    'ad_cost': 50,
                    'ad_roi': 1,
                    'ad_ctr': 0.02,
                },
            ],
        },
        tmp_path,
    )

    assert result['gmv_decomposition']['delta'] == 100
    assert result['actions']['top_gain_source'] == '搜索'
    assert result['item_layers']['risk'][0]['item_id'] == 'B'
    assert result['item_layers']['amplify'][0]['item_id'] == 'A'
    assert result['actions']['top_loss_source'] == '推荐'


def test_ported_skills_declare_project_frontmatter():
    for slug in (
        'qianniu-store-health',
        'qianniu-store-daily',
        'qianniu-store-review',
        'qianniu-store-traffic',
        'qianniu-store-campaign',
    ):
        text = (SKILLS / slug / 'SKILL.md').read_text(encoding='utf-8')
        assert text.startswith('---\n')
        assert f'name: {slug}\n' in text
        assert '千问「淘宝天猫商家端」MCP 未内置' in text
        assert 'requires: [qianniu-shared]' in text


def test_traffic_attribution_finds_loss_and_weak_items(tmp_path):
    result = _run(
        'qianniu-store-traffic',
        'traffic_attribution.py',
        {
            'shop': {'pay_rate': 0.02, 'aov': 50},
            'sources': [
                {'path': '搜索', 'uv': 600, 'uv_prev': 500},
                {'path': '推荐', 'uv': 100, 'uv_prev': 200},
            ],
            'items': [
                {
                    'item_id': 'A',
                    'search_uv': 300,
                    'search_uv_prev': 600,
                    'search_cvr': 0.005,
                },
                {
                    'item_id': 'B',
                    'search_uv': 100,
                    'search_uv_prev': 100,
                    'search_cvr': 0.02,
                },
            ],
            'item_search_uv_median': 200,
            'item_search_cvr_median': 0.01,
        },
        tmp_path,
    )

    assert result['top_gain_sources'][0]['path'] == '搜索'
    assert result['top_loss_sources'][0]['path'] == '推荐'
    assert result['search_items_double'][0]['item_id'] == 'A'
    assert result['recovery_priority'][0]['object'] == '推荐'
