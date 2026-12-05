"""Unit tests for M34 slot_index migration/backfill, DOM scan occupancy, and item API shape."""

from __future__ import annotations

from datetime import UTC, datetime
import io
import json
import shutil
import subprocess

from PIL import Image, ImageDraw
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import database as app_db
from app.main_3_4 import repository as repo
from app.main_3_4.ai_orchestration import generate_candidates_with_ai
from app.main_3_4.scanner import ALL_SUCAI_SCAN_JS, parse_all_sucai_payload
from app.main_3_4.slot_utils import (
    UNPARSED_SLOT_NOTE,
    parse_slot_index_from_path,
)
from app.main_3_4.state import WorkbenchItemStatus
from app.models.main_3_4 import Main34Candidate, Main34Item
from tests.unit.test_main_3_4_wiring_helpers import (
    CDN_BASE,
    ITEM_1,
    ITEM_2,
    ITEM_3,
    FakeFetcher,
    FakeSyncDriver,
    dep_overrides,
    isolate_env_and_network as isolate_env_and_network,
    make_square_png,
    mk_item,
    mk_store,
    ws_dir as ws_dir,
)

pytestmark = pytest.mark.unit
FROZEN_NOW = datetime(2026, 11, 24, 12, 0, 0, tzinfo=UTC)


def _create_legacy_sqlite_schema(conn) -> None:
    """Create pre-M34 tables lacking slot_occupancy and candidate slot columns."""
    conn.exec_driver_sql(
        'CREATE TABLE schedules (id TEXT PRIMARY KEY, '
        'finalize_description TEXT)'
    )
    conn.exec_driver_sql('CREATE TABLE tasks (id TEXT PRIMARY KEY)')
    conn.exec_driver_sql('CREATE TABLE users (id TEXT PRIMARY KEY)')
    conn.exec_driver_sql('CREATE TABLE stores (id TEXT PRIMARY KEY)')
    conn.exec_driver_sql('CREATE TABLE wecom_bots (id TEXT PRIMARY KEY)')
    conn.exec_driver_sql('CREATE TABLE email_accounts (id TEXT PRIMARY KEY)')
    conn.exec_driver_sql(
        'CREATE TABLE main_3_4_items ('
        'id TEXT PRIMARY KEY, store_id TEXT NOT NULL, item_id TEXT NOT NULL, '
        'title TEXT NOT NULL, source_images TEXT NOT NULL, '
        'current_3_4_images TEXT NOT NULL, status TEXT NOT NULL, '
        'auto_retry_count INTEGER NOT NULL DEFAULT 0, last_error TEXT, '
        'last_scanned_at TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)'
    )
    conn.exec_driver_sql(
        'CREATE TABLE main_3_4_candidates ('
        'candidate_id TEXT PRIMARY KEY, workbench_item_id TEXT NOT NULL, '
        'store_id TEXT NOT NULL, item_id TEXT NOT NULL, task_id TEXT, '
        'image_path TEXT NOT NULL, prompt_version TEXT NOT NULL, '
        'model TEXT NOT NULL, reference_images TEXT NOT NULL, '
        'ai_review TEXT, human_review TEXT, created_at TEXT NOT NULL)'
    )


def test_parse_slot_index_from_path_and_edge_cases():
    assert (
        parse_slot_index_from_path('/tmp/1_100000000001_1.jpg', '100000000001')
        == 1
    )
    assert parse_slot_index_from_path('main_3_4/shop/1_100000000001_5.jpg') == 5
    assert (
        parse_slot_index_from_path('1_widget-006_3_ai.jpg', 'widget-006') == 3
    )
    assert (
        parse_slot_index_from_path('1_item_with_under_4.png', 'item_with_under')
        == 4
    )
    # Out-of-range or unparseable names must return None, never crash.
    assert parse_slot_index_from_path('1_100000000001_0.jpg') is None
    assert parse_slot_index_from_path('1_100000000001_6.jpg') is None
    assert parse_slot_index_from_path('manual_upload.png') is None
    assert parse_slot_index_from_path('') is None
    assert parse_slot_index_from_path(None) is None


def test_database_migration_adds_slot_columns_and_backfills_legacy_rows(
    tmp_path,
):
    db_file = tmp_path / 'legacy.db'
    eng = create_engine(f'sqlite:///{db_file}')
    with eng.begin() as conn:
        _create_legacy_sqlite_schema(conn)
        now = FROZEN_NOW.isoformat()
        conn.exec_driver_sql(
            'INSERT INTO main_3_4_items VALUES '
            "(?, ?, ?, ?, '[]', '[]', 'missing_3_4', 0, NULL, NULL, ?, ?)",
            ('wi-1', 's-1', ITEM_1, 'Legacy Item', now, now),
        )
        legacy_rows = [
            ('c-1', f'/ws/main_3_4/s/1_{ITEM_1}_1.jpg'),
            ('c-3', f'/ws/main_3_4/s/1_{ITEM_1}_3.jpg'),
            ('c-ai', f'/ws/main_3_4/s/1_{ITEM_1}_4_ai.jpg'),
            ('c-bad', '/ws/main_3_4/s/custom_manual_photo.png'),
            ('c-oor', f'/ws/main_3_4/s/1_{ITEM_1}_9.jpg'),
        ]
        for cid, path in legacy_rows:
            conn.exec_driver_sql(
                'INSERT INTO main_3_4_candidates VALUES '
                "(?, 'wi-1', 's-1', ?, NULL, ?, 'v1', '', '[]', NULL, NULL, ?)",
                (cid, ITEM_1, path, now),
            )

        # Run migration twice to prove idempotency.
        app_db._ensure_added_columns(conn)
        app_db._ensure_added_columns(conn)

        item_cols = {
            r[1]
            for r in conn.exec_driver_sql(
                'PRAGMA table_info(main_3_4_items)'
            ).fetchall()
        }
        cand_cols = {
            r[1]
            for r in conn.exec_driver_sql(
                'PRAGMA table_info(main_3_4_candidates)'
            ).fetchall()
        }
        assert 'slot_occupancy' in item_cols
        assert {
            'slot_index',
            'generation_method',
            'generation_note',
            'risk',
            'retry_count',
        }.issubset(cand_cols)

        got = {
            row[0]: (row[1], row[2])
            for row in conn.exec_driver_sql(
                'SELECT candidate_id, slot_index, generation_note '
                'FROM main_3_4_candidates'
            ).fetchall()
        }
        assert got['c-1'][0] == 1
        assert got['c-3'][0] == 3
        assert got['c-ai'][0] == 4
        assert got['c-bad'] == (None, UNPARSED_SLOT_NOTE)
        assert got['c-oor'] == (None, UNPARSED_SLOT_NOTE)
    eng.dispose()


def test_all_sucai_scan_js_dom_order_via_node():
    """Verify ALL_SUCAI_SCAN_JS emits 5 DOM-ordered td3_slots + compat fields."""
    assert shutil.which('node'), 'node is required to verify ALL_SUCAI_SCAN_JS'
    harness = r"""
const vm = require('vm');
const fs = require('fs');
const script = fs.readFileSync(0, 'utf8');
function makeNode(tag, cls, attrs, children, parent) {
  const n = {
    tagName: tag.toUpperCase(),
    className: cls || '',
    classList: { contains: (c) => (cls || '').split(/\s+/).includes(c) },
    src: (attrs && attrs.src) || '',
    naturalWidth: (attrs && attrs.w) || 0,
    naturalHeight: (attrs && attrs.h) || 0,
    innerText: (attrs && attrs.text) || '',
    children: [],
    parentElement: parent || null,
    closest(sel) {
      let cur = this;
      while (cur) {
        if (sel === '.image-empty' && cur.classList.contains('image-empty')) return cur;
        cur = cur.parentElement;
      }
      return null;
    },
    querySelectorAll(sel) {
      const sels = sel.split(',').map(s => s.trim());
      const out = [];
      const matches = (el) => sels.some(s => {
        if (s === '#icestarkNode') return el.id === 'icestarkNode';
        if (s === 'table tbody tr') return el.tagName === 'TR';
        if (s === 'td') return el.tagName === 'TD';
        if (s === 'img.image-item') return el.tagName === 'IMG' && el.classList.contains('image-item');
        if (s === 'img') return el.tagName === 'IMG';
        if (s === '.image-empty') return el.classList.contains('image-empty');
        if (s === '.next-pagination') return el.classList.contains('next-pagination');
        return false;
      });
      const walk = (el) => {
        for (const ch of el.children) {
          if (matches(ch)) out.push(ch);
          walk(ch);
        }
      };
      walk(this);
      return out;
    },
    querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  };
  if (attrs && attrs.id) n.id = attrs.id;
  for (const spec of (children || [])) {
    n.children.push(makeNode(spec.tag, spec.cls, spec.attrs, spec.children, n));
  }
  return n;
}
const mkRow = (id, title, td3Specs) => ({
  tag: 'tr', children: [
    { tag: 'td' },
    { tag: 'td', attrs: { text: title + '\nID:' + id } },
    { tag: 'td', children: [1,2,3,4,5].map(i => ({ tag: 'img', cls: 'image-item', attrs: { src: 'https://img.alicdn.test/s' + i + '.jpg_320x320q80_.webp' } })) },
    { tag: 'td', children: td3Specs },
    { tag: 'td', attrs: { text: '发布' } },
  ]
});
const root = makeNode('div', '', {}, [{
  tag: 'div', attrs: { id: 'icestarkNode', text: '共 3 件商品' }, children: [
    { tag: 'div', cls: 'next-pagination', attrs: { text: '共 3 件商品' } },
    { tag: 'table', children: [{ tag: 'tbody', children: [
      mkRow('100000000001', 'First Two Filled', [
        { tag: 'div', cls: 'wrap', children: [{ tag: 'img', cls: 'image-item', attrs: { src: 'https://img.alicdn.test/a1.jpg_320x320q80_.webp', w: 240, h: 320 } }] },
        { tag: 'div', cls: 'wrap', children: [{ tag: 'img', cls: 'image-item', attrs: { src: 'https://img.alicdn.test/a2.jpg_320x320q80_.webp', w: 240, h: 320 } }] },
        { tag: 'div', cls: 'image-empty', attrs: { text: '上传图片' } },
        { tag: 'div', cls: 'image-empty', attrs: { text: '上传图片' } },
        { tag: 'div', cls: 'image-empty', attrs: { text: '上传图片' } },
      ]),
      mkRow('100000000002', 'Interleaved Slots', [
        { tag: 'img', cls: 'image-item', attrs: { src: 'https://img.alicdn.test/b1.jpg', w: 240, h: 320 } },
        { tag: 'div', cls: 'image-empty', children: [{ tag: 'img', cls: 'plus-icon', attrs: { src: 'https://img.alicdn.test/plus.png' } }] },
        { tag: 'img', cls: 'image-item', attrs: { src: 'https://img.alicdn.test/b3.jpg', w: 240, h: 320 } },
        { tag: 'div', cls: 'image-empty' },
        { tag: 'img', cls: 'image-item', attrs: { src: 'https://img.alicdn.test/b5.jpg', w: 240, h: 320 } },
      ]),
      mkRow('100000000003', 'Full Five', [1,2,3,4,5].map(i => (
        { tag: 'img', cls: 'image-item', attrs: { src: 'https://img.alicdn.test/c' + i + '.jpg', w: 240, h: 320 } }
      ))),
    ]}]}
  ]
}]);
const ctx = {
  window: { location: { href: 'https://myseller.taobao.test/home.htm/SellManage/all_sucai?current=1&pageSize=20' } },
  document: { body: { innerText: '共 3 件商品' }, querySelector: (s) => root.querySelector(s), querySelectorAll: (s) => root.querySelectorAll(s) },
};
console.log(JSON.stringify(vm.runInNewContext(script, ctx)));
"""
    proc = subprocess.run(
        ['node', '-e', harness],
        input=ALL_SUCAI_SCAN_JS.encode('utf-8'),
        capture_output=True,
        check=True,
    )
    payload = json.loads(proc.stdout.decode('utf-8'))
    # Raw JS preserves legacy fields alongside td3_slots.
    assert payload['rows'][0]['td3_empty_count'] == 3
    assert len(payload['rows'][0]['td3_images']) == 2
    assert len(payload['rows'][0]['td3_slots']) == 5

    res = parse_all_sucai_payload(payload)
    assert res.ok and len(res.items) == 3

    first_two, interleaved, full_five = res.items
    assert first_two.status == WorkbenchItemStatus.MISSING_3_4.value
    assert [(s.slot_index, s.occupied) for s in first_two.slot_occupancy] == [
        (1, True),
        (2, True),
        (3, False),
        (4, False),
        (5, False),
    ]
    assert [i.slot_index for i in first_two.current_3_4_images] == [1, 2]

    assert interleaved.status == WorkbenchItemStatus.MISSING_3_4.value
    assert [(s.slot_index, s.occupied) for s in interleaved.slot_occupancy] == [
        (1, True),
        (2, False),
        (3, True),
        (4, False),
        (5, True),
    ]
    assert [i.slot_index for i in interleaved.current_3_4_images] == [1, 3, 5]

    assert full_five.status == WorkbenchItemStatus.DONE.value
    assert full_five.empty_slot_count == 0


async def test_scan_persists_consistent_slot_occupancy_and_current_3_4_images(
    authenticated_client, async_db_session: AsyncSession, ws_dir
):
    """Single scan writes consistent slot_occupancy and current_3_4_images[].slot_index."""
    store = await mk_store(async_db_session, name='acme-occ')
    payload = {
        'page_url': 'https://myseller.taobao.test/all_sucai?current=1&pageSize=20',
        'pagination_text': '共 1 件商品',
        'rows': [
            {
                'td_count': 5,
                'td1_text': f'Acme Shirt\nID:{ITEM_1}',
                'td2_images': [f'{CDN_BASE}/src_{i}.jpg' for i in range(1, 6)],
                'td3_images': [
                    {
                        'src': f'{CDN_BASE}/qn_1.jpg_320x320q80_.webp',
                        'naturalWidth': 240,
                        'naturalHeight': 320,
                        'slot_index': 1,
                    },
                    {
                        'src': f'{CDN_BASE}/qn_4.jpg_320x320q80_.webp',
                        'naturalWidth': 240,
                        'naturalHeight': 320,
                        'slot_index': 4,
                    },
                ],
                'td3_empty_count': 3,
                'td3_slots': [
                    {
                        'slot_index': 1,
                        'occupied': True,
                        'src': f'{CDN_BASE}/qn_1.jpg_320x320q80_.webp',
                        'naturalWidth': 240,
                        'naturalHeight': 320,
                    },
                    {'slot_index': 2, 'occupied': False, 'src': None},
                    {'slot_index': 3, 'occupied': False, 'src': None},
                    {
                        'slot_index': 4,
                        'occupied': True,
                        'src': f'{CDN_BASE}/qn_4.jpg_320x320q80_.webp',
                        'naturalWidth': 240,
                        'naturalHeight': 320,
                    },
                    {'slot_index': 5, 'occupied': False, 'src': None},
                ],
                'td4_text': '发布',
            }
        ],
    }
    driver = FakeSyncDriver([payload])
    with dep_overrides(get_scan_driver=lambda: driver):
        resp = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/scan', json={}
        )
    assert resp.status_code == 200
    item_out = resp.json()['items'][0]
    assert item_out['slot_occupancy_known'] is True
    assert item_out['status'] == WorkbenchItemStatus.MISSING_3_4.value
    assert [s['state'] for s in item_out['slot_states']] == [
        'filled_on_qianniu',
        'empty',
        'empty',
        'filled_on_qianniu',
        'empty',
    ]

    db_item = (
        await async_db_session.scalars(
            select(Main34Item).where(Main34Item.item_id == ITEM_1)
        )
    ).one()
    occ = json.loads(db_item.slot_occupancy)
    cur = json.loads(db_item.current_3_4_images)
    occ_filled_slots = {s['slot_index'] for s in occ if s['occupied']}
    cur_slots = {img['slot_index'] for img in cur}
    assert occ_filled_slots == cur_slots == {1, 4}


async def test_workbench_item_out_ordering_deterministic_latest_and_unparsed_legacy(
    authenticated_client, async_db_session: AsyncSession, ws_dir
):
    """Same created_at across 5 slots still orders candidates 1..5 deterministically."""
    store = await mk_store(async_db_session, name='acme-order')
    urls = [f'{CDN_BASE}/ord_{i}.png' for i in range(1, 6)]
    item = await mk_item(
        async_db_session,
        store.id,
        item_id=ITEM_2,
        status=WorkbenchItemStatus.MISSING_3_4.value,
        source_images=urls,
    )
    fetcher = FakeFetcher({
        u: make_square_png(600, label=f'O{i}')
        for i, u in enumerate(urls, start=1)
    })

    async def _stub_brief(*_args, **_kwargs) -> str:
        return 'Recompose the product into a full-bleed 3:4 main image.'

    async def _stub_ai_generate(**_kwargs) -> bytes:
        img = Image.new('RGB', (1086, 1448), (242, 238, 232))
        draw = ImageDraw.Draw(img)
        draw.rectangle([220, 300, 866, 1148], fill=(45, 110, 190))
        draw.rectangle([280, 1200, 806, 1280], fill=(220, 90, 60))
        buf = io.BytesIO()
        img.save(buf, format='JPEG')
        return buf.getvalue()

    res = (
        await generate_candidates_with_ai(
            async_db_session,
            store.id,
            ITEM_2,
            fetcher=fetcher,
            clock=lambda: FROZEN_NOW,
            ai_generate_fn=_stub_ai_generate,
            brief_fn=_stub_brief,
        )
    ).result
    assert res.produced_count == 5

    listing = await authenticated_client.get(
        f'/api/stores/{store.id}/main-3-4/items'
    )
    assert listing.status_code == 200
    row = listing.json()['items'][0]
    assert row['slot_occupancy_known'] is False
    assert [c['slot_index'] for c in row['candidates']] == [1, 2, 3, 4, 5]
    assert row['latest_candidate']['slot_index'] == 1
    for cand in row['candidates']:
        assert cand['generation_method'] == 'ai'
        note = json.loads(cand['generation_note'])
        assert note['generation_method'] == 'ai'
        assert note['ai_mode'] == 'full_image'
        assert cand['risk'] == 'full_image_text_distortion'
        assert cand['retry_count'] == 0

    # Approve slot 1 -> latest_candidate advances deterministically to slot 2.
    c1_row = (
        await async_db_session.scalars(
            select(Main34Candidate).where(
                Main34Candidate.workbench_item_id == item.id,
                Main34Candidate.slot_index == 1,
            )
        )
    ).one()
    c1_row.ai_review = json.dumps({'verdict': 'pass'})
    c1_row.human_review = json.dumps({'decision': 'approve', 'note': 'ok'})
    await async_db_session.commit()

    listing2 = await authenticated_client.get(
        f'/api/stores/{store.id}/main-3-4/items'
    )
    assert listing2.json()['items'][0]['latest_candidate']['slot_index'] == 2

    # Legacy item with unparseable filename must still hydrate without crashing.
    legacy = await mk_item(
        async_db_session,
        store.id,
        item_id=ITEM_3,
        status=WorkbenchItemStatus.PENDING_HUMAN_REVIEW.value,
        source_images=[],
    )
    async_db_session.add(
        Main34Candidate(
            workbench_item_id=legacy.id,
            store_id=store.id,
            item_id=ITEM_3,
            slot_index=None,
            image_path=str(ws_dir / 'main_3_4' / 'unparseable_name.png'),
            generation_note=UNPARSED_SLOT_NOTE,
            created_at=FROZEN_NOW.isoformat(),
        )
    )
    await async_db_session.commit()
    out = await repo.hydrate_item(async_db_session, legacy)
    assert out.latest_candidate is not None
    assert out.latest_candidate.slot_index is None
    assert out.latest_candidate.generation_note == UNPARSED_SLOT_NOTE
