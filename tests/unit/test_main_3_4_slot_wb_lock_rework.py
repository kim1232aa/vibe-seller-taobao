"""Offline rework tests for persistent readback lock, P2-1 identity, and P2-2 slots."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from httpx import AsyncClient
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import create_token
from app.config import AI_BOT_ROLE, AI_BOT_USER_ID
from app.main import app
from app.main_3_4 import qianniu_spec, repository as repo
from app.main_3_4.state import (
    AIOutcome,
    HumanDecision,
    ItemStateSnapshot,
    WorkbenchItemStatus,
)
from app.main_3_4.sucai_transport import (
    SucaiSlotWriteDetail,
    SucaiWriteDetail,
    SucaiWriteOutcome,
)
from app.main_3_4.writeback import (
    AutomaticReuploadForbiddenError,
    MeasuredSlotImage,
    QianniuItemSnapshot,
    SlotOccupancyEntry,
    VerifiedSession,
    WritebackContract,
    WritebackGateCode,
    WritebackRequest,
    WriteExecutionResult,
    execute_writeback,
)
from app.main_3_4.writeback_slots import (
    READBACK_UNLOCK_GATE_CODE,
    combine_readback_locks,
    evaluate_readback_lock,
)
from app.models.main_3_4 import Main34Candidate, Main34Item, Main34Writeback
from app.models.store import Store
from app.models.user import User
from app.routers import main_3_4 as r_m34
from app.taobao_publish.submit_contract import GateResolution

pytestmark = pytest.mark.unit

STORE_ID = 'store-acme-rework'
STORE_NAME = 'acme-rework'
ITEM_ID = '100000000951'
CDN = 'https://img.alicdn.test/bao/uploaded/i1'
ROUTE = qianniu_spec.VERIFIED_ALL_SUCAI_ROUTE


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
    empty: int | None = 5,
    reloaded: bool = True,
    store: str = STORE_NAME,
    item: str = ITEM_ID,
    occupancy: tuple[SlotOccupancyEntry, ...] = (),
) -> QianniuItemSnapshot:
    return QianniuItemSnapshot(
        store_name=store,
        item_id=item,
        title='Acme Coat',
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
    transport: Any, store_name: str = STORE_NAME
) -> WritebackContract:
    async def _sess(sid: str) -> VerifiedSession:
        return VerifiedSession(
            store_id=sid,
            store_name=store_name,
            is_logged_in=True,
            verified_route=ROUTE,
        )

    return WritebackContract(
        channel='cdp', transport=transport, verified_route=ROUTE,
        session_provider=_sess,
    )


@dataclass
class _ProbeTransport:
    before: QianniuItemSnapshot
    after: QianniuItemSnapshot
    return_scalar_only: bool = False
    return_result_list: bool = False
    uploaded_urls: list[str] = field(default_factory=list)
    writes: int = 0
    seen_slot_indices: list[list[int] | None] = field(default_factory=list)

    async def read_item_snapshot(
        self, _store_id: str, _item_id: str
    ) -> QianniuItemSnapshot:
        return self.before

    async def reload_and_read_snapshot(
        self, _store_id: str, _item_id: str
    ) -> QianniuItemSnapshot:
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
            uploaded_url=f'{CDN}/single_{self.writes}.jpg', published=True
        )

    async def write_main_3_4_many(
        self,
        store_id: str,
        item_id: str,
        image_paths: list[str],
        _session: VerifiedSession,
        *,
        slot_indices: list[int] | None = None,
    ) -> Any:
        self.writes += 1
        self.seen_slot_indices.append(slot_indices)
        urls = self.uploaded_urls or [
            f'{CDN}/O1CN01rw{i + 1}_!!{item_id}.jpg'
            for i in range(len(image_paths))
        ]
        if self.return_scalar_only:
            return WriteExecutionResult(uploaded_url=urls[0], published=True)
        if self.return_result_list:
            return [
                WriteExecutionResult(
                    uploaded_url=urls[i],
                    uploaded_image_id=f'list-id-{i + 1}',
                    published=True,
                )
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
                uploaded_image_id=f'rw-id-{i + 1}',
                staged=True,
                published=True,
            )
            for i, path in enumerate(image_paths)
        )
        return SucaiWriteOutcome(
            result=WriteExecutionResult(
                uploaded_url=urls[0],
                uploaded_image_id='rw-id-1',
                published=True,
            ),
            detail=SucaiWriteDetail(
                store_id=store_id,
                item_id=item_id,
                slots=slots,
                published=True,
            ),
        )


@pytest.fixture
def ws_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(repo, 'VIBE_SELLER_DIR', tmp_path)
    for sub in ('main_3_4', 'tasks', 'stores', 'data'):
        (tmp_path / sub).mkdir(parents=True, exist_ok=True)
    return tmp_path


@contextmanager
def _wb_override(tr: Any, store_name: str):
    app.dependency_overrides[r_m34.get_writeback_contract] = lambda: _contract(
        tr, store_name=store_name
    )
    try:
        yield
    finally:
        app.dependency_overrides.pop(r_m34.get_writeback_contract, None)


async def _mk_store(
    db: AsyncSession, name: str = STORE_NAME, platforms: list[str] | None = None
) -> Store:
    store = Store(
        name=name,
        browser_backend='chrome',
        browser_config='{}',
        platforms=json.dumps(platforms or ['taobao']),
        countries=json.dumps(['CN']),
        platform_countries='{}',
    )
    db.add(store)
    await db.commit()
    await db.refresh(store)
    return store


async def test_fact_lock_cases_with_readback_locked_and_manual_unlock() -> None:
    """Extended lock probe: readback_locked=True on fresh contract + unlock matrix."""
    paths = (f'g/1_{ITEM_ID}_1.jpg', f'g/1_{ITEM_ID}_2.jpg')
    urls = [
        f'{CDN}/O1CN01lk1_!!{ITEM_ID}.jpg',
        f'{CDN}/O1CN01lk2_!!{ITEM_ID}.jpg',
    ]
    good_after = _snap(
        images=(
            _img(f'O1CN01lk1_!!{ITEM_ID}.jpg', image_id='rw-id-1'),
            _img(f'O1CN01lk2_!!{ITEM_ID}.jpg', image_id='rw-id-2'),
        ),
        empty=3,
        reloaded=True,
    )

    def _req(
        *,
        status: WorkbenchItemStatus = WorkbenchItemStatus.PENDING_WRITEBACK,
        automatic: bool = False,
        auto_allowed: bool = True,
        readback_locked: bool = False,
        manual_unlock: bool = False,
    ) -> WritebackRequest:
        return WritebackRequest(
            store_id=STORE_ID,
            store_name=STORE_NAME,
            item_id=ITEM_ID,
            candidate_id='c1',
            candidate_image_path=paths[0],
            candidate_image_paths=paths,
            state=_approved_state(status),
            automatic=automatic,
            auto_reupload_allowed=auto_allowed,
            readback_locked=readback_locked,
            manual_unlock_confirmed=manual_unlock,
        )

    # 1) readback_locked=True + status left READBACK_FAILED + automatic=True -> REFUSED
    tr_auto = _ProbeTransport(
        before=_snap(empty=5, reloaded=False),
        after=good_after,
        uploaded_urls=urls,
    )
    with pytest.raises(AutomaticReuploadForbiddenError):
        await execute_writeback(
            _req(automatic=True, readback_locked=True),
            _contract(tr_auto),
        )
    # Even if manual_unlock=True, automatic=True is STILL refused!
    with pytest.raises(AutomaticReuploadForbiddenError):
        await execute_writeback(
            _req(automatic=True, readback_locked=True, manual_unlock=True),
            _contract(tr_auto),
        )
    assert tr_auto.writes == 0

    # 2) readback_locked=True + manual WITHOUT unlock -> REFUSED
    with pytest.raises(AutomaticReuploadForbiddenError):
        await execute_writeback(
            _req(automatic=False, readback_locked=True, manual_unlock=False),
            _contract(tr_auto),
        )
    assert tr_auto.writes == 0

    # 3) readback_locked=True + manual WITH explicit human unlock -> ALLOWED
    out_ok = await execute_writeback(
        _req(automatic=False, readback_locked=True, manual_unlock=True),
        _contract(tr_auto),
    )
    assert tr_auto.writes == 1
    assert out_ok.resolution is GateResolution.RESOLVED
    assert out_ok.item_status is WorkbenchItemStatus.DONE

    # 4) Same contract after mismatch: cases 5 & 6 MUST stay refused (writes == 1)
    tr_mismatch = _ProbeTransport(
        before=_snap(empty=5, reloaded=False),
        after=_snap(images=(), empty=5, reloaded=True),
        uploaded_urls=urls,
    )
    ctr = _contract(tr_mismatch)
    first = await execute_writeback(_req(), ctr)
    assert first.item_status is WorkbenchItemStatus.READBACK_FAILED
    assert tr_mismatch.writes == 1
    with pytest.raises(AutomaticReuploadForbiddenError):
        await execute_writeback(_req(automatic=False, auto_allowed=True), ctr)
    with pytest.raises(AutomaticReuploadForbiddenError):
        await execute_writeback(_req(automatic=True, auto_allowed=False), ctr)
    assert tr_mismatch.writes == 1


def test_evaluate_readback_lock_non_latest_failed_row_and_tiebreaker() -> None:
    """Lock persists even when newer non-locked gate rows follow readback_failed."""
    row_fail = SimpleNamespace(
        writeback_id='wb-01',
        status='readback_failed',
        gate_code=WritebackGateCode.READBACK_MISMATCH_LOCKED.value,
        auto_reupload_allowed=False,
        after_snapshot='{}',
        created_at='2026-11-24T01:00:00+00:00',
    )
    row_gate = SimpleNamespace(
        writeback_id='wb-02',
        status='pending_writeback',
        gate_code=WritebackGateCode.SESSION_UNAVAILABLE.value,
        auto_reupload_allowed=True,
        after_snapshot='{}',
        created_at='2026-11-24T01:01:00+00:00',
    )
    # Non-latest failed row followed by unlocked pure-gate row -> STILL LOCKED!
    st_still = evaluate_readback_lock([row_gate, row_fail])
    assert st_still.locked is True
    assert st_still.manual_unlock_confirmed is False
    assert st_still.locked_writeback_id == 'wb-01'

    # Explicit human unlock after failed row -> locked=True, manual_unlock=True
    row_unlock = SimpleNamespace(
        writeback_id='wb-03',
        status='pending_writeback',
        gate_code=READBACK_UNLOCK_GATE_CODE,
        auto_reupload_allowed=False,
        after_snapshot=json.dumps({
            'readback_unlock': {
                'unlocked_by': 'user-1',
                'unlocked_at': '2026-11-24T01:02:00+00:00',
                'note': 'checked qianniu',
            }
        }),
        created_at='2026-11-24T01:02:00+00:00',
    )
    st_unlocked = evaluate_readback_lock([row_fail, row_gate, row_unlock])
    assert st_unlocked.locked is True
    assert st_unlocked.manual_unlock_confirmed is True
    assert st_unlocked.unlocked_by == 'user-1'

    # A second readback failure after unlock revokes manual_unlock_confirmed
    row_fail2 = SimpleNamespace(
        writeback_id='wb-04',
        status='readback_failed',
        gate_code=WritebackGateCode.READBACK_MISMATCH_LOCKED.value,
        auto_reupload_allowed=False,
        after_snapshot='{}',
        created_at='2026-11-24T01:02:00+00:00',  # same timestamp, tie-break id!
    )
    st_relocked = evaluate_readback_lock([row_fail, row_unlock, row_fail2])
    assert st_relocked.locked is True
    assert st_relocked.manual_unlock_confirmed is False
    assert st_relocked.locked_writeback_id == 'wb-04'

    # Subsequent MATCHED ('done') clears the lock completely
    row_done = SimpleNamespace(
        writeback_id='wb-05',
        status='done',
        gate_code=None,
        auto_reupload_allowed=False,
        after_snapshot='{}',
        created_at='2026-11-24T01:03:00+00:00',
    )
    st_cleared = evaluate_readback_lock([row_fail, row_fail2, row_done])
    assert st_cleared.locked is False
    assert st_cleared.manual_unlock_confirmed is False

    # combine_readback_locks: any locked scope locks the result (no short-circuit)
    combined = combine_readback_locks(st_cleared, st_still)
    assert combined.locked is True and combined.manual_unlock_confirmed is False


async def test_api_state_loop_and_non_latest_lock_still_block_and_human_unlock_flow(
    authenticated_client: AsyncClient,
    async_db_session: AsyncSession,
    ws_dir: Path,
) -> None:
    """Full DB regression: READBACK_FAILED -> reject -> re-approve -> still 409; unlock -> review -> manual OK."""
    c, db = authenticated_client, async_db_session
    store = await _mk_store(db)
    out_dir = ws_dir / 'main_3_4' / 'acme-rework'
    out_dir.mkdir(parents=True, exist_ok=True)

    item = Main34Item(
        store_id=store.id,
        item_id=ITEM_ID,
        title='Acme Jacket',
        source_images=json.dumps([f'{CDN}/src_1.jpg', f'{CDN}/src_2.jpg']),
        current_3_4_images='[]',
        status=WorkbenchItemStatus.PENDING_WRITEBACK.value,
    )
    db.add(item)
    await db.flush()

    cands: list[Main34Candidate] = []
    for slot in (1, 2):
        fp = out_dir / qianniu_spec.candidate_filename(ITEM_ID, slot)
        fp.write_bytes(b'fake-jpeg')
        cand = Main34Candidate(
            workbench_item_id=item.id,
            store_id=store.id,
            item_id=ITEM_ID,
            image_path=str(fp),
            ai_review=json.dumps({'verdict': 'pass'}),
            human_review=json.dumps({'decision': 'approve', 'note': 'ok'}),
        )
        db.add(cand)
        await db.flush()
        cands.append(cand)
    await db.commit()

    urls = [
        f'{CDN}/O1CN01u1_!!{ITEM_ID}.jpg',
        f'{CDN}/O1CN01u2_!!{ITEM_ID}.jpg',
    ]
    tr = _ProbeTransport(
        before=_snap(empty=5, reloaded=False),
        after=_snap(images=(), empty=5, reloaded=True),
        uploaded_urls=urls,
    )
    base = f'/api/stores/{store.id}/main-3-4/items/{ITEM_ID}'

    # Step 1: initial writeback fails readback -> READBACK_FAILED (writes=1).
    with _wb_override(tr, store.name):
        r1 = await c.post(f'{base}/writeback', json={})
    assert r1.status_code == 200
    assert (
        r1.json()['item']['status'] == WorkbenchItemStatus.READBACK_FAILED.value
    )
    assert tr.writes == 1

    # Step 2: Insert a NEWER non-locked pure-gate record on cand 2 (so locked row
    # is NOT latest AND candidate 2 has an unlocked latest record).
    db.add(
        Main34Writeback(
            workbench_item_id=item.id,
            store_id=store.id,
            item_id=ITEM_ID,
            candidate_id=cands[1].candidate_id,
            before_snapshot='{}',
            after_snapshot='{}',
            status='pending_writeback',
            gate_resolution='human_required',
            gate_code=WritebackGateCode.SESSION_UNAVAILABLE.value,
            auto_reupload_allowed=True,
            created_at='2099-01-01T00:00:00+00:00',
            updated_at='2099-01-01T00:00:00+00:00',
        )
    )
    # Also move item through state loop: READBACK_FAILED -> PENDING_HUMAN_REVIEW
    # -> human reject -> human re-approve -> PENDING_WRITEBACK (without unlock!).
    item.status = WorkbenchItemStatus.PENDING_HUMAN_REVIEW.value
    await db.commit()

    rej = await c.post(
        f'{base}/human-review',
        json={
            'decision': 'reject',
            'candidate_id': cands[0].candidate_id,
            'note': 'recheck',
        },
    )
    assert rej.status_code == 200
    item.status = WorkbenchItemStatus.PENDING_HUMAN_REVIEW.value
    await db.commit()
    reapp = await c.post(
        f'{base}/human-review',
        json={
            'decision': 'approve',
            'candidate_id': cands[0].candidate_id,
            'note': 're-approved without unlock',
        },
    )
    assert reapp.status_code == 200
    assert reapp.json()['status'] == WorkbenchItemStatus.PENDING_WRITEBACK.value

    # Step 3: Even back in PENDING_WRITEBACK with a newer unlocked cand-2 row:
    # - automatic=True -> 409!
    # - switching candidate_id to cands[1] -> STILL 409!
    # - manual without unlock -> STILL 409!
    with _wb_override(tr, store.name):
        assert (
            await c.post(f'{base}/writeback', json={'automatic': True})
        ).status_code == 409
        assert (
            await c.post(
                f'{base}/writeback',
                json={
                    'candidate_id': cands[1].candidate_id,
                    'automatic': True,
                },
            )
        ).status_code == 409
        assert (
            await c.post(f'{base}/writeback', json={'automatic': False})
        ).status_code == 409
    assert tr.writes == 1

    # Step 4: ai_bot is forbidden (403) from calling POST /readback-unlock.
    db.add(
        User(
            id=AI_BOT_USER_ID,
            username='bot-rw',
            email='bot-rw@example.test',
            password_hash='x',
            role=AI_BOT_ROLE,
        )
    )
    await db.commit()
    c.cookies.set('auth_token', create_token(AI_BOT_USER_ID, AI_BOT_ROLE))
    bot_unlock = await c.post(f'{base}/readback-unlock', json={'note': 'bot'})
    assert bot_unlock.status_code == 403

    # Step 5: Human calls POST /readback-unlock -> returns to pending_human_review!
    human_uid = (
        await db.scalars(select(User.id).where(User.role == 'user'))
    ).one()
    c.cookies.set('auth_token', create_token(human_uid, 'user'))
    unlock = await c.post(
        f'{base}/readback-unlock',
        json={'note': '已人工核对千牛页面现状，允许重新手动补图'},
    )
    assert unlock.status_code == 200
    ub = unlock.json()
    assert ub['unlocked'] is True
    assert ub['unlocked_by'] == human_uid
    assert ub['readback_locked'] is True
    assert ub['manual_unlock_confirmed'] is True
    assert (
        ub['item']['status'] == WorkbenchItemStatus.PENDING_HUMAN_REVIEW.value
    )

    # Cannot writeback directly after unlock before re-approving in human review.
    with _wb_override(tr, store.name):
        assert (await c.post(f'{base}/writeback', json={})).status_code == 409
    assert tr.writes == 1

    # Step 6: Human re-approves -> pending_writeback; automatic STILL 409, manual OK!
    reapp2 = await c.post(
        f'{base}/human-review',
        json={
            'decision': 'approve',
            'candidate_id': cands[0].candidate_id,
            'note': 'confirmed after unlock',
        },
    )
    assert reapp2.status_code == 200
    assert (
        reapp2.json()['status'] == WorkbenchItemStatus.PENDING_WRITEBACK.value
    )

    tr.after = _snap(
        images=(
            _img(f'O1CN01u1_!!{ITEM_ID}.jpg', image_id='rw-id-1'),
            _img(f'O1CN01u2_!!{ITEM_ID}.jpg', image_id='rw-id-2'),
        ),
        empty=3,
        reloaded=True,
    )
    with _wb_override(tr, store.name):
        assert (
            await c.post(f'{base}/writeback', json={'automatic': True})
        ).status_code == 409
        assert tr.writes == 1

        ok_wb = await c.post(f'{base}/writeback', json={'automatic': False})
        assert ok_wb.status_code == 200
        assert ok_wb.json()['item']['status'] == WorkbenchItemStatus.DONE.value
        assert tr.writes == 2

    # Unlocking an already-cleared (non-locked) item returns 409.
    assert (await c.post(f'{base}/readback-unlock', json={})).status_code == 409
