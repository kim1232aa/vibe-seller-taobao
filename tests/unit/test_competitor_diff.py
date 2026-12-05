"""Unit tests for snapshot diffing: 新上架 / 下架 / 改价 and coverage caveats."""

from __future__ import annotations

import pytest

from app.competitor.diff import diff_snapshots, price_value
from app.competitor.snapshot import ShopItem, ShopSnapshot

pytestmark = pytest.mark.unit


def _item(item_id: str, price: str | None, **kw) -> ShopItem:
    return ShopItem(
        item_id=item_id, title=kw.pop('title', f'acme {item_id}'),
        price=price, **kw
    )


def _snap(snapshot_id: str, items: list[ShopItem], **kw) -> ShopSnapshot:
    return ShopSnapshot(
        shop_key='shop-123456', snapshot_id=snapshot_id,
        scanned_at=kw.pop('scanned_at', f'2026-12-0{snapshot_id}T00:00:00+00:00'),
        items=items, pages=kw.pop('pages', 1), **kw
    )


class TestPriceValue:
    @pytest.mark.parametrize(
        ('text', 'expected'),
        [
            ('¥129.00', 129.0),
            ('￥1,299.00起', 1299.0),
            ('129', 129.0),
            ('价格面议', None),
            (None, None),
            ('', None),
        ],
    )
    def test_parses_displayed_prices(self, text, expected):
        assert price_value(text) == expected


class TestDiffSnapshots:
    def test_first_scan_marks_everything_new(self):
        target = _snap('2', [_item('100000000001', '129.00')])
        diff = diff_snapshots(None, target)
        assert len(diff.added) == 1
        assert diff.removed == []
        assert diff.base_snapshot_id is None
        assert any('第一次扫描' in w for w in diff.warnings)

    def test_added_removed_and_price_changed(self):
        base = _snap('1', [
            _item('100000000001', '129.00'),
            _item('100000000002', '59.00'),
            _item('100000000003', '10.00'),
        ])
        target = _snap('2', [
            _item('100000000001', '99.00'),
            _item('100000000003', '10.00'),
            _item('100000000004', '20.00'),
        ])
        diff = diff_snapshots(base, target)
        assert [r['item_id'] for r in diff.added] == ['100000000004']
        assert [r['item_id'] for r in diff.removed] == ['100000000002']
        assert len(diff.price_changed) == 1
        change = diff.price_changed[0]
        assert change['old_price'] == '129.00'
        assert change['new_price'] == '99.00'
        assert change['delta'] == -30.0
        assert diff.unchanged_count == 1
        assert diff.as_dict()['counts'] == {
            'added': 1, 'removed': 1, 'price_changed': 1, 'sold_changed': 0,
        }

    def test_sold_wording_change_is_reported_separately(self):
        base = _snap('1', [_item('1', '10.00', sold_text='月销 200+')])
        target = _snap('2', [_item('1', '10.00', sold_text='月销 500+')])
        diff = diff_snapshots(base, target)
        assert diff.price_changed == []
        assert len(diff.sold_changed) == 1
        assert diff.sold_changed[0]['new_sold_text'] == '月销 500+'

    def test_truncated_scan_warns_about_false_delistings(self):
        base = _snap('1', [_item('1', '10.00'), _item('2', '20.00')])
        target = _snap('2', [_item('1', '10.00')], truncated=True)
        diff = diff_snapshots(base, target)
        assert len(diff.removed) == 1
        assert any('可能只是这次没扫到' in w for w in diff.warnings)

    def test_different_page_counts_warn(self):
        base = _snap('1', [_item('1', '10.00')], pages=3)
        target = _snap('2', [_item('1', '10.00')], pages=1)
        diff = diff_snapshots(base, target)
        assert any('页数不同' in w for w in diff.warnings)

    def test_challenge_in_either_scan_warns(self):
        base = _snap('1', [_item('1', '10.00')], challenge={'reason': '滑块'})
        target = _snap('2', [_item('1', '10.00')])
        diff = diff_snapshots(base, target)
        assert any('风控拦截' in w for w in diff.warnings)

    def test_missing_price_on_one_side_is_a_change(self):
        base = _snap('1', [_item('1', None)])
        target = _snap('2', [_item('1', '10.00')])
        diff = diff_snapshots(base, target)
        assert len(diff.price_changed) == 1
        assert diff.price_changed[0]['delta'] is None

    def test_duplicate_ids_are_counted_once(self):
        target = _snap('2', [_item('1', '10.00'), _item('1', '12.00')])
        diff = diff_snapshots(None, target)
        assert len(diff.added) == 1
