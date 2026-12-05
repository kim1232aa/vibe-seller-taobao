"""Unit tests for the local competitor snapshot store (offline, tmp dirs)."""

from __future__ import annotations

import json

import pytest

from app.competitor.shop_url import parse_shop_input
from app.competitor.snapshot import ShopItem, ShopSnapshot
from app.competitor.store import ShopRecord, SnapshotStore, safe_key

pytestmark = pytest.mark.unit


def _snapshot(shop_key: str, snapshot_id: str, *, item_id: str = '1') -> ShopSnapshot:
    return ShopSnapshot(
        shop_key=shop_key, snapshot_id=snapshot_id,
        scanned_at=f'2026-12-0{snapshot_id[-1]}T00:00:00+00:00',
        items=[ShopItem(item_id=item_id, title='acme', price='10.00')],
        pages=1,
    )


class TestSafeKey:
    def test_path_traversal_is_neutralized(self):
        assert safe_key('../../etc') == 'etc'
        assert safe_key('') == 'shop'
        assert safe_key('shop-123456') == 'shop-123456'


class TestSnapshotStore:
    async def test_shop_roundtrip_and_label(self, tmp_path):
        store = SnapshotStore(tmp_path)
        ref = parse_shop_input('123456')
        record = await store.save_shop(ShopRecord.from_ref(ref, label='acme 同行'))
        assert record.key == 'shop-123456'
        loaded = await store.get_shop('shop-123456')
        assert loaded is not None
        assert loaded.label == 'acme 同行'
        assert loaded.template_used is True
        assert len(await store.list_shops()) == 1

    async def test_re_saving_keeps_pause_and_scan_time(self, tmp_path):
        store = SnapshotStore(tmp_path)
        ref = parse_shop_input('123456')
        await store.save_shop(ShopRecord.from_ref(ref))
        await store.set_pause('shop-123456', '拖动滑块')
        await store.touch_scan('shop-123456', '2026-12-01T00:00:00+00:00')
        await store.save_shop(ShopRecord.from_ref(ref, label='新标签'))
        loaded = await store.get_shop('shop-123456')
        assert loaded is not None
        assert loaded.paused is True
        assert loaded.pause_reason == '拖动滑块'
        assert loaded.last_scan_at == '2026-12-01T00:00:00+00:00'
        assert loaded.label == '新标签'

    async def test_clear_pause(self, tmp_path):
        store = SnapshotStore(tmp_path)
        await store.save_shop(ShopRecord.from_ref(parse_shop_input('123456')))
        await store.set_pause('shop-123456', '安全验证')
        await store.clear_pause('shop-123456')
        loaded = await store.get_shop('shop-123456')
        assert loaded is not None and loaded.paused is False
        assert loaded.pause_reason is None

    async def test_snapshot_save_list_get_latest(self, tmp_path):
        store = SnapshotStore(tmp_path)
        await store.save_snapshot(_snapshot('shop-1', '20261201T000000-aaa'))
        await store.save_snapshot(_snapshot('shop-1', '20261202T000000-bbb'))
        rows = await store.list_snapshots('shop-1')
        assert [r['snapshot_id'] for r in rows] == [
            '20261202T000000-bbb', '20261201T000000-aaa',
        ]
        assert rows[0]['item_count'] == 1
        full = await store.get_snapshot('shop-1', '20261201T000000-aaa')
        assert full is not None and full.items[0].title == 'acme'
        latest = await store.latest_snapshot('shop-1')
        assert latest is not None
        assert latest.snapshot_id == '20261202T000000-bbb'
        older = await store.latest_snapshot(
            'shop-1', exclude='20261202T000000-bbb'
        )
        assert older is not None
        assert older.snapshot_id == '20261201T000000-aaa'

    async def test_generated_snapshot_id_is_sortable(self, tmp_path):
        store = SnapshotStore(tmp_path)
        snap = ShopSnapshot(
            shop_key='shop-1', snapshot_id='', scanned_at='2026-12-03T00:00:00+00:00'
        )
        saved = await store.save_snapshot(snap)
        assert saved.snapshot_id
        assert (await store.get_snapshot('shop-1', saved.snapshot_id)) is not None

    async def test_missing_snapshot_returns_none(self, tmp_path):
        store = SnapshotStore(tmp_path)
        assert await store.get_snapshot('shop-1', 'nope') is None
        assert await store.list_snapshots('shop-1') == []
        assert await store.get_shop('shop-1') is None

    async def test_writes_leave_no_temp_files(self, tmp_path):
        store = SnapshotStore(tmp_path)
        await store.save_shop(ShopRecord.from_ref(parse_shop_input('123456')))
        await store.save_snapshot(_snapshot('shop-123456', '20261201T000000-aaa'))
        leftovers = [p.name for p in tmp_path.rglob('*.tmp')]
        assert leftovers == []
        raw = json.loads((tmp_path / 'shops.json').read_text(encoding='utf-8'))
        assert raw[0]['key'] == 'shop-123456'

    async def test_corrupt_registry_degrades_to_empty(self, tmp_path):
        (tmp_path / 'shops.json').write_text('{not json', encoding='utf-8')
        store = SnapshotStore(tmp_path)
        assert await store.list_shops() == []
