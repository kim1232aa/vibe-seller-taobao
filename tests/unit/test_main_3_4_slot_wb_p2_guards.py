"""Offline unit tests for M35 P2-1 identity fail-closed and P2-2 unindexed slots."""

from __future__ import annotations

import pytest

from app.main_3_4.readback_slots import INFERRED_SINGLE_SLOT_NOTE
from app.main_3_4.state import WorkbenchItemStatus
from app.main_3_4.writeback import (
    ExpectedSlotImage,
    ReadbackStatus,
    SlotOccupancyEntry,
    WritebackGateCode,
    WritebackRequest,
    execute_writeback,
    verify_readback_slots,
)
from app.taobao_publish.submit_contract import GateResolution
from tests.unit.test_main_3_4_slot_wb_lock_rework import (
    CDN,
    ITEM_ID,
    STORE_ID,
    STORE_NAME,
    _approved_state,
    _contract,
    _img,
    _ProbeTransport,
    _snap,
)

pytestmark = pytest.mark.unit


async def test_p2_1_missing_identity_on_new_slot_fails_closed_even_with_baseline() -> (
    None
):
    """P2-1: new slots lacking expected_url/id fail closed (identity_unknown)."""
    pre1 = _img(f'O1CN01pre1_!!{ITEM_ID}.jpg', slot_index=1)
    before = _snap(images=(pre1,), empty=4, reloaded=False)
    after = _snap(
        images=(
            pre1,
            _img(f'O1CN01up2_!!{ITEM_ID}.jpg', slot_index=2),
            _img(f'O1CN01unrelated3_!!{ITEM_ID}.jpg', slot_index=3),
        ),
        empty=2,
        reloaded=True,
    )
    ev = verify_readback_slots(
        after,
        expected_item_id=ITEM_ID,
        before_snapshot=before,
        expected_slots=(
            ExpectedSlotImage(
                slot_index=2, expected_url=f'{CDN}/O1CN01up2_!!{ITEM_ID}.jpg'
            ),
            ExpectedSlotImage(slot_index=3),
        ),
    )
    assert ev.status is ReadbackStatus.MISMATCH
    assert [(r.slot_index, r.matched, r.reason) for r in ev.per_slot] == [
        (2, True, None),
        (3, False, 'identity_unknown'),
    ]

    # Scalar-only multi-slot transport result must NOT pass slots 2..3!
    paths = tuple(f'g/1_{ITEM_ID}_{s}.jpg' for s in (1, 2, 3))
    urls = [f'{CDN}/O1CN01sc{s}_!!{ITEM_ID}.jpg' for s in (1, 2, 3)]
    tr_scalar = _ProbeTransport(
        before=_snap(images=(), empty=5, reloaded=False),
        after=_snap(
            images=(
                _img(f'O1CN01sc1_!!{ITEM_ID}.jpg'),
                _img(f'O1CN01random2_!!{ITEM_ID}.jpg'),
                _img(f'O1CN01random3_!!{ITEM_ID}.jpg'),
            ),
            empty=2,
            reloaded=True,
        ),
        return_scalar_only=True,
        uploaded_urls=urls,
    )
    out_scalar = await execute_writeback(
        WritebackRequest(
            store_id=STORE_ID,
            store_name=STORE_NAME,
            item_id=ITEM_ID,
            candidate_id='c1',
            candidate_image_path=paths[0],
            candidate_image_paths=paths,
            state=_approved_state(),
        ),
        _contract(tr_scalar),
    )
    assert out_scalar.item_status is WorkbenchItemStatus.READBACK_FAILED
    assert [
        (r.slot_index, r.matched, r.reason) for r in out_scalar.per_slot
    ] == [
        (1, True, None),
        (2, False, 'identity_unknown'),
        (3, False, 'identity_unknown'),
    ]

    # Transport returning per-slot Sequence[WriteExecutionResult] passes all 3!
    tr_list = _ProbeTransport(
        before=_snap(images=(), empty=5, reloaded=False),
        after=_snap(
            images=(
                _img(f'O1CN01sc1_!!{ITEM_ID}.jpg', image_id='list-id-1'),
                _img(f'O1CN01sc2_!!{ITEM_ID}.jpg', image_id='list-id-2'),
                _img(f'O1CN01sc3_!!{ITEM_ID}.jpg', image_id='list-id-3'),
            ),
            empty=2,
            reloaded=True,
        ),
        return_result_list=True,
        uploaded_urls=urls,
    )
    out_list = await execute_writeback(
        WritebackRequest(
            store_id=STORE_ID,
            store_name=STORE_NAME,
            item_id=ITEM_ID,
            candidate_id='c1',
            candidate_image_path=paths[0],
            candidate_image_paths=paths,
            state=_approved_state(),
        ),
        _contract(tr_list),
    )
    assert out_list.item_status is WorkbenchItemStatus.DONE
    assert all(r.matched for r in out_list.per_slot)


async def test_p2_2_unindexed_multi_refused_and_single_uses_first_empty_slot() -> (
    None
):
    """P2-2: multi unindexed + occupancy -> ITEM_MISMATCH; single -> first empty + note."""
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

    tr_multi = _ProbeTransport(
        before=_snap(
            images=(pre1, pre2), empty=3, reloaded=False, occupancy=occ
        ),
        after=_snap(reloaded=True),
    )
    out_multi = await execute_writeback(
        WritebackRequest(
            store_id=STORE_ID,
            store_name=STORE_NAME,
            item_id=ITEM_ID,
            candidate_id='c1',
            candidate_image_path='custom_a.jpg',
            candidate_image_paths=('custom_a.jpg', 'custom_b.jpg'),
            recorded_slot_occupancy=occ,
            state=_approved_state(),
        ),
        _contract(tr_multi),
    )
    assert out_multi.resolution is GateResolution.HUMAN_REQUIRED
    assert out_multi.gate is not None
    assert out_multi.gate.code is WritebackGateCode.ITEM_MISMATCH
    assert 'refusing to fabricate' in out_multi.gate.detail
    assert tr_multi.writes == 0

    new3_url = f'{CDN}/O1CN01new3_!!{ITEM_ID}.jpg'
    tr_single = _ProbeTransport(
        before=_snap(
            images=(pre1, pre2), empty=3, reloaded=False, occupancy=occ
        ),
        after=_snap(
            images=(
                pre1,
                pre2,
                _img(
                    f'O1CN01new3_!!{ITEM_ID}.jpg',
                    image_id='rw-id-1',
                    slot_index=3,
                ),
            ),
            empty=2,
            reloaded=True,
        ),
        uploaded_urls=[new3_url],
    )
    out_single = await execute_writeback(
        WritebackRequest(
            store_id=STORE_ID,
            store_name=STORE_NAME,
            item_id=ITEM_ID,
            candidate_id='c3',
            candidate_image_path='custom_single.jpg',
            recorded_slot_occupancy=occ,
            state=_approved_state(),
        ),
        _contract(tr_single),
    )
    assert out_single.item_status is WorkbenchItemStatus.DONE
    assert tr_single.seen_slot_indices == [[3]]
    assert out_single.occupancy_note is not None
    assert INFERRED_SINGLE_SLOT_NOTE in out_single.occupancy_note
    assert '第3格' in out_single.occupancy_note
    assert [s.slot_index for s in out_single.per_slot] == [3]
    assert out_single.per_slot[0].matched is True
