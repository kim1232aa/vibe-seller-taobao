"""Offline unit tests for per-slot readback, publish invariants, and lock guards."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest

from app.main_3_4.qianniu_spec import VERIFIED_ALL_SUCAI_ROUTE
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
    AutomaticReuploadForbiddenError,
    ExpectedSlotImage,
    MeasuredSlotImage,
    QianniuItemSnapshot,
    ReadbackStatus,
    VerifiedSession,
    WritebackContract,
    WritebackGateCode,
    WritebackRequest,
    WriteExecutionResult,
    execute_readback,
    execute_writeback,
    verify_readback_slots,
    verify_readback_snapshot,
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
ITEM_ID = '100000000902'
CDN_I1 = 'https://img.alicdn.test/bao/uploaded/i1'
CDN_GD2 = 'https://gd2.alicdn.test/bao/uploaded/i1'


def _img(
    name: str,
    *,
    base: str = CDN_I1,
    w: int | None = 240,
    h: int | None = 320,
    image_id: str | None = None,
    slot_index: int | None = None,
) -> MeasuredSlotImage:
    return MeasuredSlotImage(
        url=f'{base}/{name}',
        width=w,
        height=h,
        image_id=image_id,
        slot_index=slot_index,
    )


def _snap(
    *,
    images: tuple[MeasuredSlotImage, ...] = (),
    empty: int | None = 0,
    reloaded: bool = True,
) -> QianniuItemSnapshot:
    return QianniuItemSnapshot(
        store_name=STORE_NAME,
        item_id=ITEM_ID,
        title='Acme Jacket',
        images_3_4=images,
        empty_slot_count=empty,
        reloaded=reloaded,
    )


def _state(
    status: WorkbenchItemStatus = WorkbenchItemStatus.PENDING_WRITEBACK,
) -> ItemStateSnapshot:
    return ItemStateSnapshot(
        status=status,
        ai_outcome=AIOutcome.PASS,
        human_decision=HumanDecision.APPROVE,
    )


def _contract(transport: Any) -> WritebackContract:
    async def _sess(sid: str) -> VerifiedSession:
        return VerifiedSession(
            store_id=sid,
            store_name=STORE_NAME,
            is_logged_in=True,
            verified_route=VERIFIED_ALL_SUCAI_ROUTE,
        )

    return WritebackContract(
        channel='cdp',
        transport=transport,
        verified_route=VERIFIED_ALL_SUCAI_ROUTE,
        session_provider=_sess,
    )


@dataclass
class _ReadbackFakeTransport:
    before: QianniuItemSnapshot
    after: QianniuItemSnapshot | None = None
    published: bool = True
    uploaded_urls: list[str] = field(default_factory=list)
    reload_error: Exception | None = None
    writes: int = 0
    reloads: int = 0

    async def read_item_snapshot(
        self, _store_id: str, _item_id: str
    ) -> QianniuItemSnapshot:
        return self.before

    async def reload_and_read_snapshot(
        self, _store_id: str, _item_id: str
    ) -> QianniuItemSnapshot:
        self.reloads += 1
        if self.reload_error is not None:
            raise self.reload_error
        assert self.after is not None
        return self.after

    async def write_main_3_4(
        self,
        _store_id: str,
        _item_id: str,
        _image_path: str,
        _session: VerifiedSession,
    ) -> WriteExecutionResult:
        self.writes += 1
        return WriteExecutionResult(
            uploaded_url=self.uploaded_urls[0]
            if self.uploaded_urls
            else f'{CDN_I1}/up1.jpg',
            published=self.published,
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
        self.writes += 1
        urls = self.uploaded_urls or [
            f'{CDN_I1}/O1CN01up{i + 1}_!!{item_id}.jpg'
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
                uploaded_image_id=f'id-{i + 1}',
                staged=True,
                published=self.published,
            )
            for i, path in enumerate(image_paths)
        )
        return SucaiWriteOutcome(
            result=WriteExecutionResult(
                uploaded_url=urls[0],
                uploaded_image_id='id-1',
                published=self.published,
            ),
            detail=SucaiWriteDetail(
                store_id=store_id,
                item_id=item_id,
                slots=slots,
                published=self.published,
            ),
        )


def test_verify_readback_slots_all_matched_with_cdn_shard_and_thumb() -> None:
    """Reuses sucai_readback.images_match_identity across CDN shards & thumbs."""
    expected = (
        ExpectedSlotImage(
            slot_index=1,
            expected_url=f'{CDN_I1}/O1CN01a1_!!{ITEM_ID}.jpg',
            expected_image_id='img-a1',
        ),
        ExpectedSlotImage(
            slot_index=2,
            expected_url=f'{CDN_I1}/O1CN01a2_!!{ITEM_ID}.jpg',
        ),
        ExpectedSlotImage(
            slot_index=3,
            expected_image_id='O1CN01a3',
        ),
    )
    after = _snap(
        images=(
            _img(
                f'O1CN01a1_!!{ITEM_ID}.jpg_320x320q80_.webp',
                base=CDN_GD2,
                slot_index=1,
            ),
            _img(
                f'O1CN01a2_!!{ITEM_ID}.jpg_320x320q80_.webp',
                base=CDN_GD2,
                slot_index=2,
            ),
            _img(
                f'O1CN01a3_!!{ITEM_ID}.jpg_320x320q80_.webp',
                base=CDN_GD2,
                slot_index=3,
            ),
        ),
        empty=2,
        reloaded=True,
    )
    ev = verify_readback_slots(
        after,
        expected_item_id=ITEM_ID,
        expected_store_name=STORE_NAME,
        before_snapshot=_snap(images=(), empty=5, reloaded=False),
        expected_slots=expected,
    )
    assert ev.status is ReadbackStatus.MATCHED
    assert ev.error is None
    assert len(ev.per_slot) == 3
    assert all(r.matched and r.reason is None for r in ev.per_slot)

    status, err = verify_readback_snapshot(
        after,
        expected_item_id=ITEM_ID,
        expected_store_name=STORE_NAME,
        before_snapshot=_snap(images=(), empty=5, reloaded=False),
        expected_slots=expected,
    )
    assert status is ReadbackStatus.MATCHED and err is None


def test_verify_readback_slots_single_wrong_slot_names_slot_expected_actual() -> (
    None
):
    """One wrong slot -> MISMATCH naming exact slot index, expected, and actual."""
    expected = (
        ExpectedSlotImage(
            slot_index=1, expected_url=f'{CDN_I1}/O1CN01ok1_!!{ITEM_ID}.jpg'
        ),
        ExpectedSlotImage(
            slot_index=2, expected_url=f'{CDN_I1}/O1CN01ok2_!!{ITEM_ID}.jpg'
        ),
        ExpectedSlotImage(
            slot_index=3, expected_url=f'{CDN_I1}/O1CN01ok3_!!{ITEM_ID}.jpg'
        ),
    )
    after = _snap(
        images=(
            _img(f'O1CN01ok1_!!{ITEM_ID}.jpg', slot_index=1),
            _img(f'O1CN01wrong_!!{ITEM_ID}.jpg', slot_index=2),
            _img(f'O1CN01ok3_!!{ITEM_ID}.jpg', slot_index=3),
        ),
        empty=2,
        reloaded=True,
    )
    ev = verify_readback_slots(
        after,
        expected_item_id=ITEM_ID,
        before_snapshot=_snap(images=(), empty=5, reloaded=False),
        expected_slots=expected,
    )
    assert ev.status is ReadbackStatus.MISMATCH
    assert ev.error is not None
    assert 'Slot 2' in ev.error
    assert f'O1CN01ok2_!!{ITEM_ID}.jpg' in ev.error
    assert f'O1CN01wrong_!!{ITEM_ID}.jpg' in ev.error
    assert [(r.slot_index, r.matched, r.reason) for r in ev.per_slot] == [
        (1, True, None),
        (2, False, 'wrong_image'),
        (3, True, None),
    ]


def test_verify_readback_slots_missing_images_partial_publish_loss() -> None:
    """SKILL.md real-world case: 3 uploaded, only 1 survived reload -> 2 missing_slot."""
    expected = tuple(
        ExpectedSlotImage(
            slot_index=i, expected_url=f'{CDN_I1}/O1CN01pub{i}_!!{ITEM_ID}.jpg'
        )
        for i in (1, 2, 3)
    )
    after = _snap(
        images=(_img(f'O1CN01pub1_!!{ITEM_ID}.jpg'),),
        empty=4,
        reloaded=True,
    )
    ev = verify_readback_slots(
        after,
        expected_item_id=ITEM_ID,
        before_snapshot=_snap(images=(), empty=5, reloaded=False),
        expected_slots=expected,
    )
    assert ev.status is ReadbackStatus.MISMATCH
    assert len(ev.per_slot) == 3
    assert [(r.slot_index, r.matched, r.reason) for r in ev.per_slot] == [
        (1, True, None),
        (2, False, 'missing_slot'),
        (3, False, 'missing_slot'),
    ]
    assert (
        ev.error is not None and 'Slot 2' in ev.error and 'Slot 3' in ev.error
    )


def test_verify_readback_slots_non_3_4_and_not_reloaded_and_baseline_loss() -> (
    None
):
    """Non-3:4 slot, missing reload flag, and lost baseline all report MISMATCH."""
    expected = (
        ExpectedSlotImage(
            slot_index=2, expected_url=f'{CDN_I1}/O1CN01s2_!!{ITEM_ID}.jpg'
        ),
        ExpectedSlotImage(
            slot_index=3, expected_url=f'{CDN_I1}/O1CN01s3_!!{ITEM_ID}.jpg'
        ),
    )
    pre1 = _img(f'O1CN01pre1_!!{ITEM_ID}.jpg', slot_index=1)
    before = _snap(images=(pre1,), empty=4, reloaded=False)

    # Non-3:4 ratio on slot 3 (square 240x240)
    ev_ratio = verify_readback_slots(
        _snap(
            images=(
                pre1,
                _img(f'O1CN01s2_!!{ITEM_ID}.jpg', slot_index=2),
                _img(f'O1CN01s3_!!{ITEM_ID}.jpg', w=240, h=240, slot_index=3),
            ),
            empty=2,
            reloaded=True,
        ),
        expected_item_id=ITEM_ID,
        before_snapshot=before,
        expected_slots=expected,
    )
    assert ev_ratio.status is ReadbackStatus.MISMATCH
    assert [(r.slot_index, r.matched, r.reason) for r in ev_ratio.per_slot] == [
        (2, True, None),
        (3, False, 'non_3_4_ratio'),
    ]

    # Reload flag False -> every slot rejected as not_reloaded (form state != readback)
    ev_no_rel = verify_readback_slots(
        _snap(
            images=(
                pre1,
                _img(f'O1CN01s2_!!{ITEM_ID}.jpg', slot_index=2),
                _img(f'O1CN01s3_!!{ITEM_ID}.jpg', slot_index=3),
            ),
            empty=2,
            reloaded=False,
        ),
        expected_item_id=ITEM_ID,
        before_snapshot=before,
        expected_slots=expected,
    )
    assert ev_no_rel.status is ReadbackStatus.MISMATCH
    assert all(
        not r.matched and r.reason == 'not_reloaded' for r in ev_no_rel.per_slot
    )

    # Pre-existing baseline image vanished after reload -> MISMATCH
    ev_base = verify_readback_slots(
        _snap(
            images=(
                _img(f'O1CN01s2_!!{ITEM_ID}.jpg', slot_index=2),
                _img(f'O1CN01s3_!!{ITEM_ID}.jpg', slot_index=3),
            ),
            empty=3,
            reloaded=True,
        ),
        expected_item_id=ITEM_ID,
        before_snapshot=before,
        expected_slots=expected,
    )
    assert ev_base.status is ReadbackStatus.MISMATCH
    assert ev_base.error is not None and 'baseline' in ev_base.error.lower()


async def test_slotted_unpublished_parks_pending_publish_then_lost_on_reload() -> (
    None
):
    """published=False parks at PENDING_PUBLISH with empty per_slot; reload loss -> READBACK_FAILED."""
    paths = tuple(f'/tmp/acme/1_{ITEM_ID}_{i}.jpg' for i in (1, 2, 3))
    urls = [f'{CDN_I1}/O1CN01np{i}_!!{ITEM_ID}.jpg' for i in (1, 2, 3)]
    tr = _ReadbackFakeTransport(
        before=_snap(images=(), empty=5, reloaded=False),
        after=_snap(images=(), empty=5, reloaded=True),
        published=False,
        uploaded_urls=urls,
    )
    req = WritebackRequest(
        store_id=STORE_ID,
        store_name=STORE_NAME,
        item_id=ITEM_ID,
        candidate_id='c1',
        candidate_image_path=paths[0],
        candidate_image_paths=paths,
        state=_state(),
    )
    out = await execute_writeback(req, _contract(tr))
    assert out.resolution is GateResolution.HUMAN_REQUIRED
    assert out.item_status is WorkbenchItemStatus.PENDING_PUBLISH
    assert out.writeback_status is WritebackStatus.PENDING_PUBLISH
    assert out.readback_status is ReadbackStatus.NOT_RUN
    assert out.per_slot == ()
    assert len(out.expected_slots) == 3
    assert out.gate is not None
    assert out.gate.code is WritebackGateCode.PUBLISH_CONFIRMATION_REQUIRED
    assert tr.reloads == 0

    # User refreshed without clicking 发布 -> all 3 slots lost on reload!
    rb = await execute_readback(
        WritebackRequest(
            store_id=STORE_ID,
            store_name=STORE_NAME,
            item_id=ITEM_ID,
            candidate_id='c1',
            candidate_image_path=paths[0],
            candidate_image_paths=paths,
            state=_state(WorkbenchItemStatus.PENDING_PUBLISH),
            auto_reupload_allowed=False,
        ),
        _contract(tr),
        before_snapshot=out.before_snapshot,
        expected_slots=out.expected_slots,
    )
    assert rb.item_status is WorkbenchItemStatus.READBACK_FAILED
    assert rb.readback_status is ReadbackStatus.MISMATCH
    assert rb.auto_reupload_allowed is False
    assert rb.gate is not None
    assert rb.gate.code is WritebackGateCode.READBACK_MISMATCH_LOCKED
    assert len(rb.per_slot) == 3
    assert all(
        not r.matched and r.reason == 'missing_slot' for r in rb.per_slot
    )


async def test_sucai_transport_publish_cancelled_parks_pending_publish() -> (
    None
):
    """When SucaiWritebackTransport stages slots but publish fails -> PENDING_PUBLISH."""
    cards = [
        _card(
            idx,
            src=f'{CDN_I1}/O1CN01st{i}_!!{ITEM_ID}.jpg',
            image_id=f'id-{i}',
            text=f'1_{ITEM_ID}_{i}.jpg',
        )
        for idx, i in enumerate((1, 2))
    ]
    driver = FakeSucaiDriver(
        cards=cards,
        before_payload=_scan_payload(item_id=ITEM_ID, empty_count=5),
        publish_confirm_clickable=False,
    )
    transport = SucaiWritebackTransport(driver, store_name=STORE_NAME)
    paths = (f'/tmp/1_{ITEM_ID}_1.jpg', f'/tmp/1_{ITEM_ID}_2.jpg')
    req = WritebackRequest(
        store_id=STORE_ID,
        store_name=STORE_NAME,
        item_id=ITEM_ID,
        candidate_id='c1',
        candidate_image_path=paths[0],
        candidate_image_paths=paths,
        state=_state(),
    )
    out = await execute_writeback(req, _contract(transport))
    assert out.item_status is WorkbenchItemStatus.PENDING_PUBLISH
    assert out.readback_status is ReadbackStatus.NOT_RUN
    assert out.per_slot == ()
    assert len(out.expected_slots) == 2
    assert out.gate is not None
    assert out.gate.code is WritebackGateCode.PUBLISH_CONFIRMATION_REQUIRED
    assert 'reload' not in driver.events


async def test_mismatch_forbids_auto_reupload_and_reload_error_covers_all_slots() -> (
    None
):
    """After mismatch, automatic reupload raises AutomaticReuploadForbiddenError."""
    paths = (f'/tmp/1_{ITEM_ID}_1.jpg', f'/tmp/1_{ITEM_ID}_2.jpg')
    tr_err = _ReadbackFakeTransport(
        before=_snap(images=(), empty=5, reloaded=False),
        reload_error=RuntimeError('cdp tab closed during reload'),
    )
    req = WritebackRequest(
        store_id=STORE_ID,
        store_name=STORE_NAME,
        item_id=ITEM_ID,
        candidate_id='c1',
        candidate_image_path=paths[0],
        candidate_image_paths=paths,
        state=_state(),
    )
    out = await execute_writeback(req, _contract(tr_err))
    assert out.item_status is WorkbenchItemStatus.READBACK_FAILED
    assert out.auto_reupload_allowed is False
    assert out.gate is not None
    assert out.gate.code is WritebackGateCode.READBACK_MISMATCH_LOCKED
    assert len(out.per_slot) == 2
    assert all(
        not r.matched and r.reason == 'readback_error' for r in out.per_slot
    )
    assert tr_err.writes == 1

    with pytest.raises(AutomaticReuploadForbiddenError):
        await execute_writeback(
            WritebackRequest(
                store_id=STORE_ID,
                store_name=STORE_NAME,
                item_id=ITEM_ID,
                candidate_id='c1',
                candidate_image_path=paths[0],
                candidate_image_paths=paths,
                state=_state(WorkbenchItemStatus.READBACK_FAILED),
                automatic=True,
                auto_reupload_allowed=False,
            ),
            _contract(tr_err),
        )
    assert tr_err.writes == 1
