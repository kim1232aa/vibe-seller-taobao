"""Exercise real official-workbook helpers and scored.json candidate rules."""

import base64
from io import BytesIO

import openpyxl
import pytest

from app.item_manage import excel, health
from app.item_manage.errors import ItemManageError

pytestmark = pytest.mark.unit


def workbook_bytes(rows=None):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = '商品'
    ws.append(['商品ID', '商品标题', '价格', '库存', '保留列'])
    for row in rows or [
        ['100000000001', 'widget-006', 10, 5, '=1+2'],
        ['100000000002', 'widget-007', 20, 8, 'untouched'],
    ]:
        ws.append(row)
    ws['C2'].number_format = '0.00'
    wb.create_sheet('SKU')['A1'] = 'preserved SKU sheet'
    buf = BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


def test_real_fill_preserves_unedited_cells_formulas_styles_and_sku_sheet():
    source = workbook_bytes()
    inspected = excel.inspect_workbook(source)
    assert inspected['identity_column'] == '商品ID'
    assert inspected['headers'] == [
        '商品ID',
        '商品标题',
        '价格',
        '库存',
        '保留列',
    ]
    plan = excel.preview_changes(
        source,
        {
            'columns': {'price': '价格', 'stock': '库存', 'title': '商品标题'},
            'item_ids': ['100000000001'],
            'rules': {
                'price_factor': '1.15',
                'stock_value': 0,
                'title_prefix': 'acme ',
                'title_find': '006',
                'title_replace': '008',
                'title_suffix': ' tail',
            },
            'edits': [],
        },
    )
    assert plan['rows'][0]['changes'] == {
        '价格': {'before': 10, 'after': '11.50'},
        '库存': {'before': 5, 'after': 0},
        '商品标题': {'before': 'widget-006', 'after': 'acme widget-008 tail'},
    }
    output = excel.generate_workbook(source, plan['spec'])
    wb = openpyxl.load_workbook(BytesIO(output))
    assert wb.active['C2'].value == '11.50'
    assert wb.active['D2'].value == 0
    assert wb.active['E2'].value == '=1+2'
    assert wb.active['C2'].number_format == '0.00'
    assert wb.active['C3'].value == 20
    assert wb['SKU']['A1'].value == 'preserved SKU sheet'
    wb.close()


@pytest.mark.parametrize(
    'rules',
    [
        {'price_factor': '-1'},
        {'price_factor': 'NaN'},
        {'stock_value': -1},
        {'stock_value': 1.5},
        {'title_prefix': '=HYPERLINK("x")'},
    ],
)
def test_rules_refuse_invalid_prices_stocks_and_formula_injection(rules):
    with pytest.raises(ItemManageError):
        excel.preview_changes(
            workbook_bytes(),
            {
                'columns': {
                    'price': '价格',
                    'stock': '库存',
                    'title': '商品标题',
                },
                'rules': rules,
                'item_ids': ['100000000001'],
                'edits': [],
            },
        )


def test_unknown_columns_duplicate_ids_and_missing_target_are_not_silently_skipped():
    for edits in [
        [{'item_id': '100000000001', 'fields': {'missing': 'x'}}],
        [{'item_id': '100000000003', 'fields': {'价格': '3'}}],
    ]:
        with pytest.raises(ItemManageError):
            excel.preview_changes(
                workbook_bytes(),
                {
                    'columns': {'price': '价格'},
                    'edits': edits,
                },
            )
    duplicate = workbook_bytes([
        ['100000000001', 'widget-006', 10, 5, 'a'],
        ['100000000001', 'widget-006 SKU', 20, 8, 'b'],
    ])
    with pytest.raises(ItemManageError, match='duplicate_identity'):
        excel.inspect_workbook(duplicate)


def test_result_workbook_requires_explicit_success_and_reports_each_id():
    data = workbook_bytes([
        ['100000000001', 'widget-006', 10, 5, ''],
    ])
    wb = openpyxl.load_workbook(BytesIO(data))
    ws = wb.active
    ws['F1'] = '导入结果'
    ws['G1'] = '失败原因'
    ws['F2'] = '成功'
    ws.append(['100000000002', 'widget-007', 20, 8, '', '失败', '库存无效'])
    ws.append(['100000000003', 'widget-008', 20, 8, '', '', ''])
    buf = BytesIO()
    wb.save(buf)
    result = excel.parse_import_results(buf.getvalue())
    assert [(r['item_id'], r['status']) for r in result['rows']] == [
        ('100000000001', 'reported_success'),
        ('100000000002', 'failed'),
        ('100000000003', 'unknown'),
    ]
    assert result['rows'][1]['reason'] == '库存无效'
    assert 'summary:' in result['helper_output']


def test_wrong_file_extension_and_corrupt_or_oversized_zip_fail_closed():
    with pytest.raises(ItemManageError):
        excel.decode_upload('file.xls', base64.b64encode(b'not xlsx').decode())
    with pytest.raises(ItemManageError):
        excel.inspect_workbook(b'not xlsx')


def test_health_candidates_keep_observation_and_already_offline_items_separate():
    current = {
        'items': [
            {
                'itemId': '100000000001',
                'itemName': 'widget-006',
                'tier': '滞销款',
                'action': '降低资源',
                'itemStatus': '出售中',
                'payAmt': 0,
                'payRate': 0,
                'score': {'scale': 10, 'efficiency': 20, 'growth': 10},
                'tags': ['衰退'],
            },
            {
                'itemId': '100000000002',
                'itemName': 'widget-007',
                'tier': '滞销款',
                'action': '观察',
                'itemStatus': '出售中',
                'score': {'scale': 10, 'efficiency': 48, 'growth': 60},
            },
            {
                'itemId': '100000000003',
                'itemName': 'widget-008',
                'tier': '滞销款',
                'action': '降低资源',
                'itemStatus': '下架',
                'tags': ['状态异常'],
            },
        ]
    }
    result = health.candidates(current)
    assert [r['selectable'] for r in result] == [True, False, False]
    assert '未提供历史复查' in ' '.join(result[0]['reasons'])
    assert '观察' in ' '.join(result[1]['reasons'])
    assert '已非在售' in ' '.join(result[2]['reasons'])


def test_health_history_never_invents_two_review_cycles_from_one_comparison():
    item = {
        'itemId': '100000000001',
        'tier': '滞销款',
        'action': '降低资源',
        'itemName': 'widget-006',
        'itemStatus': '出售中',
        'payAmt': 10,
        'payRate': 1,
        'score': {'scale': 10, 'efficiency': 20, 'growth': 10},
    }
    rows = health.candidates(
        {'items': [item]},
        {'items': [{**item, 'payAmt': 9}]},
        report_date='2026-12-01',
        previous_date='2026-11-01',
    )
    assert any('30 天' in r and '未改善' in r for r in rows[0]['reasons'])
    assert any('不能证明连续两期' in r for r in rows[0]['reasons'])
