"""Scan/ingest integrity guards against false-DONE ghosts and stale state.

Covers the audit findings around "looks done but isn't":
- occupancy-less ingest must not mark an item DONE for a single valid 3:4
  image when fewer than MAX_SLOTS verified portraits exist;
- a rescan without slot occupancy must not keep the previous scan's stale
  occupancy while overwriting the image list;
- the writeback plan must verify candidate files still exist on disk;
- retry history must inherit slash-less model ids (e.g. kie catalog ids).
"""

from __future__ import annotations

import json

import pytest
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession

from app.main_3_4 import repository as repo
from app.main_3_4.ai_orchestration import infer_history_generation_kwargs
from app.main_3_4.scan_transport import upsert_scan_entries
from app.main_3_4.schemas import ScanItemInput
from app.main_3_4.slot_state import MAX_SLOTS, normalize_scan_entry
from app.main_3_4.state import WorkbenchItemStatus
from app.models.main_3_4 import Main34Candidate, Main34Item

pytestmark = pytest.mark.unit

_NOW = '2026-01-01T00:00:00+00:00'
_LATER = '2026-01-02T00:00:00+00:00'


def _img(i: int) -> dict:
    return {
        'url': f'https://img.example.test/{i}.jpg',
        'width': 750,
        'height': 1000,
    }


def _normalize(entry: ScanItemInput) -> str:
    *_, status = normalize_scan_entry(
        entry, count_valid_3_4_fn=repo.count_valid_3_4_images
    )
    return status


class TestFallbackDoneSemantics:
    def test_single_valid_portrait_is_not_done(self):
        entry = ScanItemInput(
            item_id='w1', current_3_4_images=[_img(1)]
        )
        assert _normalize(entry) == WorkbenchItemStatus.MISSING_3_4.value

    def test_partially_filled_item_is_not_done(self):
        entry = ScanItemInput(
            item_id='w1',
            current_3_4_images=[_img(i) for i in range(MAX_SLOTS - 1)],
        )
        assert _normalize(entry) == WorkbenchItemStatus.MISSING_3_4.value

    def test_all_slots_with_valid_portraits_are_done(self):
        entry = ScanItemInput(
            item_id='w1',
            current_3_4_images=[_img(i) for i in range(MAX_SLOTS)],
        )
        assert _normalize(entry) == WorkbenchItemStatus.DONE.value

    def test_ghost_entries_without_dimensions_never_count(self):
        ghosts = [
            {'url': f'https://img.example.test/ghost-{i}.jpg'}
            for i in range(MAX_SLOTS)
        ]
        entry = ScanItemInput(item_id='w1', current_3_4_images=ghosts)
        assert _normalize(entry) == WorkbenchItemStatus.MISSING_3_4.value


class TestUpsertStaleOccupancy:
    async def test_rescan_without_occupancy_clears_stale_slot_occupancy(
        self, async_db_session: AsyncSession
    ):
        db = async_db_session
        occ = [{'slot_index': i, 'occupied': True, **_img(i)} for i in range(1, MAX_SLOTS + 1)]
        rows = await upsert_scan_entries(
            db, 's1', [ScanItemInput(item_id='w', slot_occupancy=occ)], _NOW
        )
        assert rows[0].slot_occupancy is not None
        assert rows[0].status == WorkbenchItemStatus.DONE.value

        rows = await upsert_scan_entries(
            db, 's1', [ScanItemInput(item_id='w')], _LATER
        )
        assert rows[0].slot_occupancy is None
        assert rows[0].status == WorkbenchItemStatus.MISSING_3_4.value

    async def test_rescan_with_occupancy_still_replaces_it(
        self, async_db_session: AsyncSession
    ):
        db = async_db_session
        full = [
            {'slot_index': i, 'occupied': True, **_img(i)}
            for i in range(1, MAX_SLOTS + 1)
        ]
        await upsert_scan_entries(
            db, 's1', [ScanItemInput(item_id='w', slot_occupancy=full)], _NOW
        )
        partial = [
            {'slot_index': 1, 'occupied': True, **_img(1)},
            *[{'slot_index': i, 'occupied': False} for i in range(2, MAX_SLOTS + 1)],
        ]
        rows = await upsert_scan_entries(
            db, 's1', [ScanItemInput(item_id='w', slot_occupancy=partial)], _LATER
        )
        assert rows[0].slot_occupancy is not None
        assert rows[0].status == WorkbenchItemStatus.MISSING_3_4.value


class TestUpsertQueryCount:
    async def test_a_page_costs_two_reads_however_many_rows(
        self, async_db_session: AsyncSession
    ):
        db = async_db_session
        reads: list[str] = []

        def _record(_conn, _cursor, statement, *_args):
            if statement.lstrip().upper().startswith('SELECT'):
                reads.append(statement)

        engine = db.get_bind()
        entries = [ScanItemInput(item_id=f'w{i}') for i in range(20)]
        event.listen(engine, 'before_cursor_execute', _record)
        try:
            rows = await upsert_scan_entries(db, 's1', entries, _NOW)
        finally:
            event.remove(engine, 'before_cursor_execute', _record)

        assert len(rows) == 20
        assert all(row.id and row.status for row in rows)
        # One lookup of the page's existing rows, one reload after commit.
        assert len(reads) == 2, len(reads)


class TestWritebackPlanFileCheck:
    def _item(self) -> Main34Item:
        return Main34Item(
            store_id='s1',
            item_id='w',
            title='t',
            source_images=json.dumps(['https://img.example.test/s1.jpg']),
            status=WorkbenchItemStatus.PENDING_WRITEBACK.value,
        )

    def _approved(self, image_path: str) -> Main34Candidate:
        return Main34Candidate(
            candidate_id='cand-1',
            workbench_item_id='wi',
            store_id='s1',
            item_id='w',
            slot_index=1,
            generation_method='upload',
            target_aspect='3:4',
            image_path=image_path,
            human_review=json.dumps({'decision': 'approve'}),
        )

    def test_deleted_candidate_file_makes_plan_not_ready(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr(repo, 'VIBE_SELLER_DIR', tmp_path)
        (tmp_path / 'main_3_4').mkdir()
        gone = str(tmp_path / 'main_3_4' / 'gone.jpg')
        plan = repo.build_writeback_plan(
            self._item(), [self._approved(gone)]
        )
        assert plan.ready is False
        assert plan.slots == []
        assert plan.missing_slots == [1]

    def test_present_candidate_file_keeps_plan_ready(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr(repo, 'VIBE_SELLER_DIR', tmp_path)
        target = tmp_path / 'main_3_4' / 'here.jpg'
        target.parent.mkdir(parents=True)
        target.write_bytes(b'jpeg-bytes')
        plan = repo.build_writeback_plan(
            self._item(), [self._approved(str(target))]
        )
        assert plan.ready is True
        assert [s.slot_index for s in plan.slots] == [1]
        assert plan.missing_slots == []


class TestRetryModelMemory:
    def test_slashless_kie_model_id_is_inherited_per_slot(self):
        cand = Main34Candidate(
            workbench_item_id='wi',
            store_id='s1',
            item_id='w',
            slot_index=2,
            generation_method='ai',
            model='nano-banana-pro-2k',
            image_path='main_3_4/1_w_2_ai.jpg',
        )
        out = infer_history_generation_kwargs([cand])
        assert out['ai_models'] == {'2': 'nano-banana-pro-2k'}

    def test_slashless_kie_model_id_is_inherited_without_slot(self):
        cand = Main34Candidate(
            workbench_item_id='wi',
            store_id='s1',
            item_id='w',
            slot_index=None,
            generation_method='ai',
            model='nano-banana-pro-2k',
            image_path='main_3_4/candidate.jpg',
        )
        out = infer_history_generation_kwargs([cand])
        assert out['ai_model'] == 'nano-banana-pro-2k'
