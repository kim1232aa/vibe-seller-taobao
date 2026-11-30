"""Offline unit tests for multi-slot writeback, partial-fill guards, and gates."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest

from app.main_3_4.qianniu_spec import (
    ALL_SUCAI_ROUTE_SPEC,
    VERIFIED_ALL_SUCAI_ROUTE,
)
from app.main_3_4.readback_slots import MISSING_OCCUPANCY_LIVE_NOTE
from app.main_3_4.state import (
    AIOutcome,
    HumanDecision,
    ItemStateSnapshot,
    WorkbenchItemStatus,
    WritebackStatus,
)
from app.main_3_4.sucai_transport import (
    SucaiSlotWriteDetail,
    SucaiWritebackTransport,
    SucaiWriteDetail,
    SucaiWriteOutcome,
)
from app.main_3_4.writeback import (
    ExpectedSlotImage,
    MeasuredSlotImage,
    QianniuItemSnapshot,
    ReadbackStatus,
    SlotOccupancyEntry,
    VerifiedSession,
    WritebackContract,
    WritebackGateCode,
    WritebackRequest,
    WritebackSlotTarget,
    WriteExecutionResult,
    WriteMode,
    execute_writeback,
)
from app.taobao_publish.submit_contract import GateResolution
from tests.unit.test_main_3_4_sucai_transport import (
    FakeSucaiDriver,
    _card,
    _scan_payload,
)

pytestmark = pytest.mark.unit

STORE_ID = 'store-acme-1'
STORE_NAME = 'acme-shop'
ITEM_ID = '100000000901'
CDN = 'https://img.alicdn.test/bao/uploaded/i1'


def _img(
    name: str,
    *,
    w: int = 240,
    h: int = 320,
    image_id: str | None = None,
    slot_index: int | None = None,
) -> MeasuredSlotImage:
    return MeasuredSlotImage(
        url=f'{CDN}/{name}',
        width=w,
        height=h,
        image_id=image_id,
        slot_index=slot_index,
    )


def _snap(
    *,
    images: tuple[MeasuredSlotImage, ...] = (),
    empty: int | None = None,
    reloaded: bool = False,
    store: str = STORE_NAME,
    item: str = ITEM_ID,
    occupancy: tuple[SlotOccupancyEntry, ...] = (),
) -> QianniuItemSnapshot:
    return QianniuItemSnapshot(
        store_name=store,
        item_id=item,
        title='Acme Tee',
        images_3_4=images,
        empty_slot_count=empty,
        reloaded=reloaded,
        slot_occupancy=occupancy,
    )


def _approved_state(
    status: WorkbenchItemStatus = WorkbenchItemStatus.PENDING_WRITEBACK,
) -> ItemStateSnapshot:
    return ItemStateSnapshot(
        status=status,
        ai_outcome=AIOutcome.PASS,
        human_decision=HumanDecision.APPROVE,
    )


def _contract(
    transport: Any,
    *,
    logged_in: bool = True,
    session_store: str = STORE_NAME,
    route: str | None = VERIFIED_ALL_SUCAI_ROUTE,
) -> WritebackContract:
    async def _sess(sid: str) -> VerifiedSession | None:
        if not logged_in:
            return None
        return VerifiedSession(
            store_id=sid,
            store_name=session_store,
            is_logged_in=True,
            verified_route=route,
        )

    return WritebackContract(
        channel='cdp',
        transport=transport,
        verified_route=route,
        session_provider=_sess,
    )


@dataclass
class _ManyFakeTransport:
    before: QianniuItemSnapshot
    after: QianniuItemSnapshot
    published: bool = True
    uploaded_urls: list[str] = field(default_factory=list)
    many_calls: list[tuple[list[str], list[int] | None]] = field(
        default_factory=list
    )
    single_calls: list[str] = field(default_factory=list)
    reloads: int = 0

    async def read_item_snapshot(
        self, _store_id: str, _item_id: str
    ) -> QianniuItemSnapshot:
        return self.before

    async def reload_and_read_snapshot(
        self, _store_id: str, _item_id: str
    ) -> QianniuItemSnapshot:
        self.reloads += 1
        return self.after

    async def write_main_3_4(
        self,
        _store_id: str,
        _item_id: str,
        image_path: str,
        _session: VerifiedSession,
    ) -> WriteExecutionResult:
        self.single_calls.append(image_path)
        return WriteExecutionResult(
            uploaded_url=f'{CDN}/single.jpg', published=self.published
        )

    async def write_main_3_4_many(
        self,
        store_id: str,
        item_id: str,
        image_paths: list[str],
        _session: VerifiedSession,
        *,
        slot_indices: list[int] | None = None,
    ) -> SucaiWriteOutcome:
        self.many_calls.append((list(image_paths), slot_indices))
        urls = self.uploaded_urls or [
            f'{CDN}/O1CN01up{i + 1}_!!{item_id}.jpg'
            for i in range(len(image_paths))
        ]
        slots = tuple(
            SucaiSlotWriteDetail(
                slot_index=(
                    slot_indices[i]
                    if slot_indices and i < len(slot_indices)
                    else i + 1
                ),
                local_path=path,
                uploaded_url=urls[i],
                uploaded_image_id=f'img-{i + 1}',
                staged=True,
                published=self.published,
            )
            for i, path in enumerate(image_paths)
        )
        expected_objs = tuple(
            ExpectedSlotImage(
                slot_index=s.slot_index,
                expected_url=s.uploaded_url,
                expected_image_id=s.uploaded_image_id,
                local_path=s.local_path,
            )
            for s in slots
        )
        return SucaiWriteOutcome(
            result=WriteExecutionResult(
                uploaded_url=urls[0],
                uploaded_image_id='img-1',
                published=self.published,
                uploaded_slots=expected_objs,
            ),
            detail=SucaiWriteDetail(
                store_id=store_id,
                item_id=item_id,
                slots=slots,
                published=self.published,
            ),
        )


@dataclass
class _SequentialOnlyTransport:
    """Transport without ``write_main_3_4_many`` to exercise fallback path."""

    before: QianniuItemSnapshot
    after: QianniuItemSnapshot
    url_by_path: dict[str, str] = field(default_factory=dict)
    published: bool = True
    single_calls: list[str] = field(default_factory=list)
    reloads: int = 0

    async def read_item_snapshot(
        self, _store_id: str, _item_id: str
    ) -> QianniuItemSnapshot:
        return self.before

    async def reload_and_read_snapshot(
        self, _store_id: str, _item_id: str
    ) -> QianniuItemSnapshot:
        self.reloads += 1
        return self.after

    async def write_main_3_4(
        self,
        _store_id: str,
        _item_id: str,
        image_path: str,
        _session: VerifiedSession,
    ) -> WriteExecutionResult:
        self.single_calls.append(image_path)
        url = self.url_by_path.get(
            image_path, f'{CDN}/seq_{len(self.single_calls)}.jpg'
        )
        return WriteExecutionResult(
            uploaded_url=url,
            uploaded_image_id=f'seq-{len(self.single_calls)}',
            published=self.published,
        )


async def test_write_many_sorts_paths_by_slot_index_ascending() -> None:
    """Out-of-order candidate paths are sorted by slot_index before dispatch."""
    p1 = f'/tmp/acme/1_{ITEM_ID}_1.jpg'
    p3 = f'/tmp/acme/1_{ITEM_ID}_3.jpg'
    p5 = f'/tmp/acme/1_{ITEM_ID}_5.jpg'
    urls = [
        f'{CDN}/O1CN01s1_!!{ITEM_ID}.jpg',
        f'{CDN}/O1CN01s3_!!{ITEM_ID}.jpg',
        f'{CDN}/O1CN01s5_!!{ITEM_ID}.jpg',
    ]
    tr = _ManyFakeTransport(
        before=_snap(empty=5),
        after=_snap(
            images=(
                _img(f'O1CN01s1_!!{ITEM_ID}.jpg', image_id='img-1'),
                _img(f'O1CN01s3_!!{ITEM_ID}.jpg', image_id='img-2'),
                _img(f'O1CN01s5_!!{ITEM_ID}.jpg', image_id='img-3'),
            ),
            empty=2,
            reloaded=True,
        ),
        uploaded_urls=urls,
    )
    req = WritebackRequest(
        store_id=STORE_ID,
        store_name=STORE_NAME,
        item_id=ITEM_ID,
        candidate_id='c1',
        candidate_image_path=p5,
        candidate_image_paths=(p5, p1, p3),
        state=_approved_state(),
    )
    out = await execute_writeback(req, _contract(tr))

    assert out.resolution is GateResolution.RESOLVED
    assert out.item_status is WorkbenchItemStatus.DONE
    assert out.readback_status is ReadbackStatus.MATCHED
    assert out.write_mode == WriteMode.MANY.value
    assert tr.single_calls == []
    assert tr.many_calls == [([p1, p3, p5], [1, 3, 5])]
    assert [s.slot_index for s in out.per_slot] == [1, 3, 5]
    assert all(s.matched for s in out.per_slot)


async def test_sequential_fallback_when_transport_lacks_write_many() -> None:
    """Transports without write_main_3_4_many fall back sequentially and say so."""
    p2 = f'/tmp/acme/1_{ITEM_ID}_2.jpg'
    p4 = f'/tmp/acme/1_{ITEM_ID}_4.jpg'
    u2 = f'{CDN}/O1CN01f2_!!{ITEM_ID}.jpg'
    u4 = f'{CDN}/O1CN01f4_!!{ITEM_ID}.jpg'
    tr = _SequentialOnlyTransport(
        before=_snap(empty=5),
        after=_snap(
            images=(
                _img(f'O1CN01f2_!!{ITEM_ID}.jpg', image_id='seq-1'),
                _img(f'O1CN01f4_!!{ITEM_ID}.jpg', image_id='seq-2'),
            ),
            empty=3,
            reloaded=True,
        ),
        url_by_path={p2: u2, p4: u4},
    )
    req = WritebackRequest(
        store_id=STORE_ID,
        store_name=STORE_NAME,
        item_id=ITEM_ID,
        candidate_id='c2',
        candidate_image_path=p4,
        candidate_image_paths=(p4, p2),
        state=_approved_state(),
    )
    out = await execute_writeback(req, _contract(tr))

    assert out.resolution is GateResolution.RESOLVED
    assert out.item_status is WorkbenchItemStatus.DONE
    assert out.write_mode == WriteMode.SEQUENTIAL_FALLBACK.value
    assert out.write_mode_detail is not None
    assert 'sequential' in out.write_mode_detail.lower()
    assert 'write_main_3_4_many' in out.write_mode_detail
    assert tr.single_calls == [p2, p4]
    assert tr.reloads == 1
    assert [s.slot_index for s in out.per_slot] == [2, 4]
    assert all(s.matched for s in out.per_slot)

    # Sequential fallback with published=False still parks at PENDING_PUBLISH.
    tr_unpub = _SequentialOnlyTransport(
        before=_snap(empty=5),
        after=_snap(empty=5, reloaded=True),
        url_by_path={p2: u2, p4: u4},
        published=False,
    )
    out_unpub = await execute_writeback(req, _contract(tr_unpub))
    assert out_unpub.item_status is WorkbenchItemStatus.PENDING_PUBLISH
    assert out_unpub.readback_status is ReadbackStatus.NOT_RUN
    assert out_unpub.per_slot == ()
    assert out_unpub.write_mode == WriteMode.SEQUENTIAL_FALLBACK.value
    assert len(out_unpub.expected_slots) == 2
    assert tr_unpub.reloads == 0


async def test_partial_fill_2_filled_plus_3_new_primary_case_succeeds() -> None:
    """Primary real-store path: 2 filled + 3 new == 5 succeeds without ALREADY_HAS_3_4."""
    pre1 = _img(f'O1CN01pre1_!!{ITEM_ID}.jpg', slot_index=1)
    pre2 = _img(f'O1CN01pre2_!!{ITEM_ID}.jpg', slot_index=2)
    occ = (
        SlotOccupancyEntry(
            slot_index=1, occupied=True, url=pre1.url, width=240, height=320
        ),
        SlotOccupancyEntry(
            slot_index=2, occupied=True, url=pre2.url, width=240, height=320
        ),
        SlotOccupancyEntry(slot_index=3, occupied=False),
        SlotOccupancyEntry(slot_index=4, occupied=False),
        SlotOccupancyEntry(slot_index=5, occupied=False),
    )
    new_paths = [f'/tmp/acme/1_{ITEM_ID}_{s}.jpg' for s in (3, 4, 5)]
    new_urls = [f'{CDN}/O1CN01new{s}_!!{ITEM_ID}.jpg' for s in (3, 4, 5)]
    after_occ = (
        *occ[:2],
        SlotOccupancyEntry(
            slot_index=3, occupied=True, url=new_urls[0], width=240, height=320
        ),
        SlotOccupancyEntry(
            slot_index=4, occupied=True, url=new_urls[1], width=240, height=320
        ),
        SlotOccupancyEntry(
            slot_index=5, occupied=True, url=new_urls[2], width=240, height=320
        ),
    )
    tr = _ManyFakeTransport(
        before=_snap(images=(pre1, pre2), empty=3, occupancy=occ),
        after=_snap(
            images=(
                pre1,
                pre2,
                _img(
                    f'O1CN01new3_!!{ITEM_ID}.jpg',
                    image_id='img-1',
                    slot_index=3,
                ),
                _img(
                    f'O1CN01new4_!!{ITEM_ID}.jpg',
                    image_id='img-2',
                    slot_index=4,
                ),
                _img(
                    f'O1CN01new5_!!{ITEM_ID}.jpg',
                    image_id='img-3',
                    slot_index=5,
                ),
            ),
            empty=0,
            reloaded=True,
            occupancy=after_occ,
        ),
        uploaded_urls=new_urls,
    )
    targets = tuple(
        WritebackSlotTarget(
            slot_index=s,
            candidate_id=f'cand-{s}',
            image_path=new_paths[idx],
        )
        for idx, s in enumerate((3, 4, 5))
    )
    req = WritebackRequest(
        store_id=STORE_ID,
        store_name=STORE_NAME,
        item_id=ITEM_ID,
        candidate_id='cand-3',
        candidate_image_path=new_paths[0],
        slot_targets=targets,
        recorded_slot_occupancy=occ,
        state=_approved_state(),
    )
    out = await execute_writeback(req, _contract(tr))

    assert out.resolution is GateResolution.RESOLVED
    assert out.item_status is WorkbenchItemStatus.DONE
    assert tr.many_calls == [(new_paths, [3, 4, 5])]
    assert [s.slot_index for s in out.per_slot] == [3, 4, 5]
    assert all(s.matched for s in out.per_slot)


async def test_partial_fill_1_plus_3_allowed_and_over_5_blocked_zero_writes() -> (
    None
):
    """1+3 <= 5 and 1+4 == 5 are allowed; 1+5 > 5 and 5+1 > 5 stop with writes==0."""
    pre1 = _img(f'O1CN01pre1_!!{ITEM_ID}.jpg')
    u_new = [f'{CDN}/O1CN01add{i}_!!{ITEM_ID}.jpg' for i in range(1, 5)]

    # 1 filled + 3 requested = 4 <= 5 -> allowed
    tr_1_3 = _ManyFakeTransport(
        before=_snap(images=(pre1,), empty=4),
        after=_snap(
            images=(
                pre1,
                _img(f'O1CN01add1_!!{ITEM_ID}.jpg', image_id='img-1'),
                _img(f'O1CN01add2_!!{ITEM_ID}.jpg', image_id='img-2'),
                _img(f'O1CN01add3_!!{ITEM_ID}.jpg', image_id='img-3'),
            ),
            empty=1,
            reloaded=True,
        ),
        uploaded_urls=u_new[:3],
    )
    req_1_3 = WritebackRequest(
        store_id=STORE_ID,
        store_name=STORE_NAME,
        item_id=ITEM_ID,
        candidate_id='c2',
        candidate_image_path=f'/tmp/1_{ITEM_ID}_2.jpg',
        candidate_image_paths=tuple(
            f'/tmp/1_{ITEM_ID}_{s}.jpg' for s in (2, 3, 4)
        ),
        state=_approved_state(),
    )
    out_1_3 = await execute_writeback(req_1_3, _contract(tr_1_3))
    assert out_1_3.item_status is WorkbenchItemStatus.DONE
    assert len(tr_1_3.many_calls) == 1

    # 1 filled + 4 requested = 5 == 5 -> allowed
    tr_1_4 = _ManyFakeTransport(
        before=_snap(images=(pre1,), empty=4),
        after=_snap(
            images=(
                pre1,
                _img(f'O1CN01add1_!!{ITEM_ID}.jpg', image_id='img-1'),
                _img(f'O1CN01add2_!!{ITEM_ID}.jpg', image_id='img-2'),
                _img(f'O1CN01add3_!!{ITEM_ID}.jpg', image_id='img-3'),
                _img(f'O1CN01add4_!!{ITEM_ID}.jpg', image_id='img-4'),
            ),
            empty=0,
            reloaded=True,
        ),
        uploaded_urls=u_new,
    )
    req_1_4 = WritebackRequest(
        store_id=STORE_ID,
        store_name=STORE_NAME,
        item_id=ITEM_ID,
        candidate_id='c2',
        candidate_image_path=f'/tmp/1_{ITEM_ID}_2.jpg',
        candidate_image_paths=tuple(
            f'/tmp/1_{ITEM_ID}_{s}.jpg' for s in (2, 3, 4, 5)
        ),
        state=_approved_state(),
    )
    out_1_4 = await execute_writeback(req_1_4, _contract(tr_1_4))
    assert out_1_4.item_status is WorkbenchItemStatus.DONE
    assert len(tr_1_4.many_calls) == 1

    # 1 filled + 5 requested = 6 > 5 -> ALREADY_HAS_3_4, 0 writes
    tr_1_5 = _ManyFakeTransport(
        before=_snap(images=(pre1,), empty=4),
        after=_snap(empty=0, reloaded=True),
    )
    req_1_5 = WritebackRequest(
        store_id=STORE_ID,
        store_name=STORE_NAME,
        item_id=ITEM_ID,
        candidate_id='c1',
        candidate_image_path=f'/tmp/1_{ITEM_ID}_1.jpg',
        candidate_image_paths=tuple(
            f'/tmp/1_{ITEM_ID}_{s}.jpg' for s in range(1, 6)
        ),
        state=_approved_state(),
    )
    out_1_5 = await execute_writeback(req_1_5, _contract(tr_1_5))
    assert out_1_5.resolution is GateResolution.HUMAN_REQUIRED
    assert out_1_5.gate is not None
    assert out_1_5.gate.code is WritebackGateCode.ALREADY_HAS_3_4
    assert out_1_5.item_status is WorkbenchItemStatus.PENDING_WRITEBACK
    assert tr_1_5.many_calls == [] and tr_1_5.single_calls == []

    # 5 filled + 1 requested = 6 > 5 -> ALREADY_HAS_3_4, 0 writes
    full5 = tuple(_img(f'O1CN01full{i}_!!{ITEM_ID}.jpg') for i in range(1, 6))
    tr_5_1 = _ManyFakeTransport(
        before=_snap(images=full5, empty=0),
        after=_snap(images=full5, empty=0, reloaded=True),
    )
    req_5_1 = WritebackRequest(
        store_id=STORE_ID,
        store_name=STORE_NAME,
        item_id=ITEM_ID,
        candidate_id='c1',
        candidate_image_path=f'/tmp/1_{ITEM_ID}_1.jpg',
        state=_approved_state(),
    )
    out_5_1 = await execute_writeback(req_5_1, _contract(tr_5_1))
    assert out_5_1.gate is not None
    assert out_5_1.gate.code is WritebackGateCode.ALREADY_HAS_3_4
    assert tr_5_1.many_calls == [] and tr_5_1.single_calls == []


async def test_occupancy_mismatch_and_target_collision_stop_with_item_mismatch() -> (
    None
):
    """Workbench vs Qianniu occupancy drift or colliding slot stops with ITEM_MISMATCH."""
    pre1 = _img(f'O1CN01pre1_!!{ITEM_ID}.jpg', slot_index=1)
    pre2 = _img(f'O1CN01pre2_!!{ITEM_ID}.jpg', slot_index=2)
    rec_occ = (
        SlotOccupancyEntry(
            slot_index=1, occupied=True, url=pre1.url, width=240, height=320
        ),
        SlotOccupancyEntry(slot_index=2, occupied=False),
        SlotOccupancyEntry(slot_index=3, occupied=False),
        SlotOccupancyEntry(slot_index=4, occupied=False),
        SlotOccupancyEntry(slot_index=5, occupied=False),
    )
    live_occ = (
        rec_occ[0],
        SlotOccupancyEntry(
            slot_index=2, occupied=True, url=pre2.url, width=240, height=320
        ),
        *rec_occ[2:],
    )
    tr_drift = _ManyFakeTransport(
        before=_snap(images=(pre1, pre2), empty=3, occupancy=live_occ),
        after=_snap(reloaded=True),
    )
    req_drift = WritebackRequest(
        store_id=STORE_ID,
        store_name=STORE_NAME,
        item_id=ITEM_ID,
        candidate_id='c3',
        candidate_image_path=f'/tmp/1_{ITEM_ID}_3.jpg',
        recorded_slot_occupancy=rec_occ,
        state=_approved_state(),
    )
    out_drift = await execute_writeback(req_drift, _contract(tr_drift))
    assert out_drift.gate is not None
    assert out_drift.gate.code is WritebackGateCode.ITEM_MISMATCH
    assert '[1, 2]' in out_drift.gate.detail and '[1]' in out_drift.gate.detail
    assert tr_drift.many_calls == []

    # Matching occupancy, but target tries to overwrite already-filled slot 1.
    tr_col = _ManyFakeTransport(
        before=_snap(images=(pre1,), empty=4, occupancy=rec_occ),
        after=_snap(reloaded=True),
    )
    req_col = WritebackRequest(
        store_id=STORE_ID,
        store_name=STORE_NAME,
        item_id=ITEM_ID,
        candidate_id='c1',
        candidate_image_path=f'/tmp/1_{ITEM_ID}_1.jpg',
        slot_targets=(
            WritebackSlotTarget(
                slot_index=1,
                candidate_id='c1',
                image_path=f'/tmp/1_{ITEM_ID}_1.jpg',
            ),
        ),
        recorded_slot_occupancy=rec_occ,
        state=_approved_state(),
    )
    out_col = await execute_writeback(req_col, _contract(tr_col))
    assert out_col.gate is not None
    assert out_col.gate.code is WritebackGateCode.ITEM_MISMATCH
    assert '[1]' in out_col.gate.detail
    assert tr_col.many_calls == []


async def test_missing_workbench_occupancy_uses_live_or_gates_when_unknown() -> (
    None
):
    """slot_occupancy=None never assumes all empty: uses live snapshot or fails closed."""
    pre1 = _img(f'O1CN01pre1_!!{ITEM_ID}.jpg')
    u2 = f'{CDN}/O1CN01new2_!!{ITEM_ID}.jpg'

    # Live snapshot has empty_slot_count -> trust live & record occupancy_note.
    tr_live = _ManyFakeTransport(
        before=_snap(images=(pre1,), empty=4),
        after=_snap(
            images=(
                pre1,
                _img(f'O1CN01new2_!!{ITEM_ID}.jpg', image_id='img-1'),
            ),
            empty=3,
            reloaded=True,
        ),
        uploaded_urls=[u2],
    )
    req_live = WritebackRequest(
        store_id=STORE_ID,
        store_name=STORE_NAME,
        item_id=ITEM_ID,
        candidate_id='c2',
        candidate_image_path=f'/tmp/1_{ITEM_ID}_2.jpg',
        recorded_slot_occupancy=None,
        recorded_occupancy_missing=True,
        state=_approved_state(),
    )
    out_live = await execute_writeback(req_live, _contract(tr_live))
    assert out_live.item_status is WorkbenchItemStatus.DONE
    assert out_live.occupancy_note == MISSING_OCCUPANCY_LIVE_NOTE

    # Live snapshot ALSO has no occupancy and empty_slot_count=None -> stop!
    tr_blind = _ManyFakeTransport(
        before=_snap(images=(), empty=None),
        after=_snap(reloaded=True),
    )
    out_blind = await execute_writeback(req_live, _contract(tr_blind))
    assert out_blind.resolution is GateResolution.HUMAN_REQUIRED
    assert out_blind.gate is not None
    assert out_blind.gate.code is WritebackGateCode.ITEM_MISMATCH
    assert out_blind.item_status is WorkbenchItemStatus.PENDING_WRITEBACK
    assert tr_blind.many_calls == []


async def test_human_required_gates_preserve_manual_fallback_banner_info() -> (
    None
):
    """All HUMAN_REQUIRED branches keep PENDING_WRITEBACK and list slot count/files/sources."""
    targets = (
        WritebackSlotTarget(
            slot_index=2,
            candidate_id='c2',
            image_path=f'/tmp/1_{ITEM_ID}_2.jpg',
            source_index=2,
        ),
        WritebackSlotTarget(
            slot_index=4,
            candidate_id='c4',
            image_path=f'/tmp/1_{ITEM_ID}_4.jpg',
            source_index=4,
        ),
    )
    req = WritebackRequest(
        store_id=STORE_ID,
        store_name=STORE_NAME,
        item_id=ITEM_ID,
        candidate_id='c2',
        candidate_image_path=targets[0].image_path,
        slot_targets=targets,
        state=_approved_state(),
    )
    tr = _ManyFakeTransport(
        before=_snap(item='other-item', empty=5),
        after=_snap(reloaded=True),
    )

    cases = [
        (WritebackContract(), WritebackGateCode.UNVERIFIED_WRITEBACK_ROUTE),
        (
            _contract(tr, logged_in=False),
            WritebackGateCode.SESSION_UNAVAILABLE,
        ),
        (
            _contract(tr, session_store='other-shop'),
            WritebackGateCode.STORE_MISMATCH,
        ),
        (_contract(tr), WritebackGateCode.ITEM_MISMATCH),
    ]
    for contract, expected_code in cases:
        out = await execute_writeback(req, contract)
        assert out.resolution is GateResolution.HUMAN_REQUIRED
        assert out.item_status is WorkbenchItemStatus.PENDING_WRITEBACK
        assert out.writeback_status is WritebackStatus.PENDING_WRITEBACK
        assert out.readback_status is ReadbackStatus.NOT_RUN
        assert out.gate is not None
        assert out.gate.code is expected_code
        assert '本次需补 2 格' in out.gate.detail
        assert f'1_{ITEM_ID}_2.jpg（对应第2张原图）' in out.gate.detail
        assert f'1_{ITEM_ID}_4.jpg（对应第4张原图）' in out.gate.detail
    assert tr.many_calls == []


async def test_sucai_transport_partial_fill_integration_2_filled_plus_3() -> (
    None
):
    """End-to-end SucaiWritebackTransport via execute_writeback: 2 pre + 3 new."""
    pre_imgs = [
        {
            'src': f'{CDN}/O1CN01pre{i}_!!{ITEM_ID}.jpg_320x320q80_.webp',
            'naturalWidth': 240,
            'naturalHeight': 320,
        }
        for i in (1, 2)
    ]
    new_cards = [
        _card(
            idx,
            src=f'{CDN}/O1CN01slot{slot}_!!{ITEM_ID}.jpg',
            image_id=f'img-slot-{slot}',
            text=f'1_{ITEM_ID}_{slot}.jpg',
        )
        for idx, slot in enumerate((3, 4, 5))
    ]
    after_imgs = [
        *pre_imgs,
        *[
            {
                'src': f'{c["src"]}_320x320q80_.webp',
                'naturalWidth': 240,
                'naturalHeight': 320,
                'image_id': c['image_id'],
            }
            for c in new_cards
        ],
    ]
    driver = FakeSucaiDriver(
        cards=new_cards,
        before_payload=_scan_payload(
            item_id=ITEM_ID, td3_images=pre_imgs, empty_count=3
        ),
        after_payload=_scan_payload(
            item_id=ITEM_ID, td3_images=after_imgs, empty_count=0
        ),
    )
    transport = SucaiWritebackTransport(driver, store_name=STORE_NAME)
    paths = [f'/tmp/acme/1_{ITEM_ID}_{s}.jpg' for s in (3, 4, 5)]
    req = WritebackRequest(
        store_id=STORE_ID,
        store_name=STORE_NAME,
        item_id=ITEM_ID,
        candidate_id='cand-3',
        candidate_image_path=paths[0],
        candidate_image_paths=tuple(paths),
        state=_approved_state(),
    )
    out = await execute_writeback(
        req,
        _contract(transport, route=ALL_SUCAI_ROUTE_SPEC.route_id),
    )
    assert out.resolution is GateResolution.RESOLVED
    assert out.item_status is WorkbenchItemStatus.DONE
    assert out.write_mode == WriteMode.MANY.value
    assert driver.chosen_files == paths
    assert [s.slot_index for s in out.per_slot] == [3, 4, 5]
    assert all(s.matched for s in out.per_slot)
