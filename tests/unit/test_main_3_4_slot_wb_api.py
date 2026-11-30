"""Offline API, M34-seam, ZIP archive, and hygiene tests for M35 slot writeback."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from dataclasses import dataclass, field
import io
import json
from pathlib import Path
import re
from typing import Any
from urllib.parse import parse_qs
import zipfile

import httpx
from httpx import AsyncClient
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.main import app
from app.main_3_4 import (
    http_qianniu as qn,
    qianniu_spec,
    readback_slots,
    repository as repo,
    schemas,
    sucai_readback,
    sucai_steps,
    sucai_transport,
    wiring,
    writeback,
    writeback_slots,
)
from app.main_3_4.state import WorkbenchItemStatus
from app.main_3_4.sucai_transport import (
    SucaiSlotWriteDetail,
    SucaiWriteDetail,
    SucaiWriteOutcome,
)
from app.main_3_4.writeback import (
    MeasuredSlotImage,
    QianniuItemSnapshot,
    ReadbackStatus,
    VerifiedSession,
    WritebackContract,
    WritebackGate,
    WritebackGateCode,
    WritebackOutcome,
    WritebackStatus,
    WriteExecutionResult,
)
from app.models.main_3_4 import Main34Candidate, Main34Item
from app.models.store import Store
from app.routers import main_3_4 as r_m34
from app.taobao_publish.submit_contract import GateResolution

pytestmark = pytest.mark.unit

CDN = 'https://img.alicdn.test/bao/uploaded/i1'

ITEM_ID = '100000000905'


@pytest.fixture
def ws_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:

    monkeypatch.setattr(repo, 'VIBE_SELLER_DIR', tmp_path)

    for sub in ('main_3_4', 'tasks', 'stores', 'data'):
        (tmp_path / sub).mkdir(parents=True, exist_ok=True)

    return tmp_path


async def _mk_store(
    db: AsyncSession, name: str = 'acme-tb', platforms: list[str] | None = None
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


async def _mk_item_with_candidates(
    db: AsyncSession,
    ws_dir: Path,
    store: Store,
    *,
    item_id: str = ITEM_ID,
    status: str = WorkbenchItemStatus.PENDING_WRITEBACK.value,
    approved_slots: tuple[int, ...] = (1, 2, 3),
    unapproved_slots: tuple[int, ...] = (),
    rejected_slots: tuple[int, ...] = (),
    source_urls: list[str] | None = None,
) -> tuple[Main34Item, dict[int, Main34Candidate]]:

    srcs = source_urls or [f'{CDN}/src_{i}.jpg' for i in range(1, 6)]

    item = Main34Item(
        store_id=store.id,
        item_id=item_id,
        title=f'Acme Item {item_id}',
        source_images=json.dumps(srcs, ensure_ascii=False),
        current_3_4_images='[]',
        status=status,
    )

    db.add(item)

    await db.flush()

    out_dir = ws_dir / 'main_3_4' / 'acme-tb'

    out_dir.mkdir(parents=True, exist_ok=True)

    created: dict[int, Main34Candidate] = {}

    all_specs = [
        *((s, 'approve') for s in approved_slots),
        *((s, None) for s in unapproved_slots),
        *((s, 'reject') for s in rejected_slots),
    ]

    for slot_idx, decision in all_specs:
        fname = qianniu_spec.candidate_filename(item_id, slot_idx)

        fpath = out_dir / fname

        fpath.write_bytes(f'jpeg-bytes-slot-{slot_idx}'.encode())

        hr = (
            json.dumps({'decision': decision, 'note': 'checked'})
            if decision
            else None
        )

        ref = [srcs[slot_idx - 1]] if slot_idx <= len(srcs) else []

        cand = Main34Candidate(
            workbench_item_id=item.id,
            store_id=store.id,
            item_id=item_id,
            image_path=str(fpath),
            reference_images=json.dumps(ref, ensure_ascii=False),
            ai_review=json.dumps({'verdict': 'pass'}),
            human_review=hr,
        )

        db.add(cand)

        await db.flush()

        created[slot_idx] = cand

    await db.commit()

    await db.refresh(item)

    return item, created


@dataclass
class _ApiManyTransport:
    before: QianniuItemSnapshot

    after: QianniuItemSnapshot

    published: bool = True

    uploaded_urls: list[str] = field(default_factory=list)

    many_calls: list[tuple[list[str], list[int] | None]] = field(
        default_factory=list
    )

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
            f'{CDN}/O1CN01api{i + 1}_!!{item_id}.jpg'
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
                uploaded_image_id=f'api-id-{i + 1}',
                staged=True,
                published=self.published,
            )
            for i, path in enumerate(image_paths)
        )

        return SucaiWriteOutcome(
            result=WriteExecutionResult(
                uploaded_url=urls[0],
                uploaded_image_id='api-id-1',
                published=self.published,
            ),
            detail=SucaiWriteDetail(
                store_id=store_id,
                item_id=item_id,
                slots=slots,
                published=self.published,
            ),
        )


@contextmanager
def _override_deps(**mapping: Any):

    applied = []

    for name, factory in mapping.items():
        dep = getattr(r_m34, name)

        app.dependency_overrides[dep] = factory

        applied.append(dep)

    try:
        yield

    finally:
        for dep in applied:
            app.dependency_overrides.pop(dep, None)


def _vc(tr: Any, store_name: str) -> WritebackContract:

    async def _sess(sid: str) -> VerifiedSession:

        return VerifiedSession(
            store_id=sid,
            store_name=store_name,
            is_logged_in=True,
            verified_route=qianniu_spec.VERIFIED_ALL_SUCAI_ROUTE,
        )

    return WritebackContract(
        channel='cdp',
        transport=tr,
        verified_route=qianniu_spec.VERIFIED_ALL_SUCAI_ROUTE,
        session_provider=_sess,
    )


async def test_archive_packs_only_approved_candidates_with_1_itemid_n_names(
    authenticated_client: AsyncClient,
    async_db_session: AsyncSession,
    ws_dir: Path,
) -> None:
    """GET /items/{id}/candidates/archive zips only approved candidates as 1_<id>_<n>.jpg."""

    store = await _mk_store(async_db_session)

    await _mk_item_with_candidates(
        async_db_session,
        ws_dir,
        store,
        approved_slots=(2, 5),
        unapproved_slots=(1,),
        rejected_slots=(3,),
    )

    resp = await authenticated_client.get(
        f'/api/stores/{store.id}/main-3-4/items/{ITEM_ID}/candidates/archive'
    )

    assert resp.status_code == 200

    assert resp.headers['content-type'] == 'application/zip'

    assert 'attachment;' in resp.headers['content-disposition']

    with zipfile.ZipFile(io.BytesIO(resp.content), 'r') as zf:
        names = zf.namelist()

        assert names == [f'1_{ITEM_ID}_2.jpg', f'1_{ITEM_ID}_5.jpg']

        assert zf.read(f'1_{ITEM_ID}_2.jpg') == b'jpeg-bytes-slot-2'

        assert zf.read(f'1_{ITEM_ID}_5.jpg') == b'jpeg-bytes-slot-5'

    # Item with zero approved candidates -> 404.

    await _mk_item_with_candidates(
        async_db_session,
        ws_dir,
        store,
        item_id='100000000906',
        approved_slots=(),
        unapproved_slots=(1,),
    )

    empty_resp = await authenticated_client.get(
        f'/api/stores/{store.id}/main-3-4/items/100000000906/candidates/archive'
    )

    assert empty_resp.status_code == 404

    # Non-Taobao store -> 400.

    amz = await _mk_store(async_db_session, 'acme-amz', ['amazon'])

    amz_resp = await authenticated_client.get(
        f'/api/stores/{amz.id}/main-3-4/items/{ITEM_ID}/candidates/archive'
    )

    assert amz_resp.status_code == 400

    # Path containment: approved candidate outside authorized root -> 400.

    secret = ws_dir / 'data' / 'vibe_seller.db'

    secret.write_bytes(b'sqlite-secret')

    evil_item = Main34Item(
        store_id=store.id,
        item_id='100000000910',
        title='Containment Test',
        source_images='[]',
        current_3_4_images='[]',
        status=WorkbenchItemStatus.PENDING_WRITEBACK.value,
    )

    async_db_session.add(evil_item)

    await async_db_session.flush()

    async_db_session.add(
        Main34Candidate(
            workbench_item_id=evil_item.id,
            store_id=store.id,
            item_id='100000000910',
            image_path=str(secret),
            human_review=json.dumps({'decision': 'approve'}),
        )
    )

    await async_db_session.commit()

    evil_resp = await authenticated_client.get(
        f'/api/stores/{store.id}/main-3-4/items/100000000910/candidates/archive'
    )

    assert evil_resp.status_code == 400


async def test_writeback_requires_the_current_version_of_a_slot_candidate(
    authenticated_client, async_db_session, ws_dir, monkeypatch
):
    store = await _mk_store(async_db_session)
    item, previous = await _mk_item_with_candidates(
        async_db_session, ws_dir, store, approved_slots=(1, 2),
    )
    async_db_session.add(Main34Candidate(
        workbench_item_id=item.id,
        store_id=store.id,
        item_id=item.item_id,
        slot_index=1,
        image_path=previous[1].image_path,
        generation_method='ai',
        created_at='2090-01-01T00:00:00+00:00',
    ))
    await async_db_session.commit()

    async def local_transport(*_args):
        return WritebackOutcome(
            resolution=GateResolution.HUMAN_REQUIRED,
            item_status=WorkbenchItemStatus.PENDING_WRITEBACK,
            writeback_status=WritebackStatus.PENDING_WRITEBACK,
            readback_status=ReadbackStatus.NOT_RUN,
        )

    monkeypatch.setattr(r_m34, 'execute_writeback', local_transport)
    response = await authenticated_client.post(
        f'/api/stores/{store.id}/main-3-4/items/{ITEM_ID}/writeback',
        json={'candidate_id': previous[1].candidate_id},
    )
    assert response.status_code == 409, response.text


async def test_archive_keeps_both_aspects_of_the_same_slot(
    authenticated_client, async_db_session, ws_dir
):
    store = await _mk_store(async_db_session)
    item, portraits = await _mk_item_with_candidates(
        async_db_session, ws_dir, store, approved_slots=(5,),
        source_urls=[f'{CDN}/src_{slot}.jpg' for slot in range(1, 5)],
    )
    square_path = Path(portraits[5].image_path).with_name('local-square.png')
    square_path.write_bytes(b'square-fixture')
    square = Main34Candidate(
        workbench_item_id=item.id,
        store_id=store.id,
        item_id=item.item_id,
        image_path=str(square_path),
        slot_index=5,
        target_aspect='1:1',
        human_review='{"decision":"approve"}',
    )
    async_db_session.add(square)
    await async_db_session.commit()

    response = await authenticated_client.get(
        f'/api/stores/{store.id}/main-3-4/items/{ITEM_ID}/candidates/archive'
    )
    assert response.status_code == 200, response.text
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert archive.namelist() == [f'1_{ITEM_ID}_5.jpg', f'1_{ITEM_ID}_5_1x1.png']
        assert archive.read(f'1_{ITEM_ID}_5.jpg') == b'jpeg-bytes-slot-5'
        assert archive.read(f'1_{ITEM_ID}_5_1x1.png') == b'square-fixture'
    _, manual_slots = wiring.build_slot_targets(store.id, item, [portraits[5], square])
    assert [(row.filename, row.target_aspect) for row in manual_slots] == [
        (f'1_{ITEM_ID}_5.jpg', '3:4'), (f'1_{ITEM_ID}_5_1x1.png', '1:1'),
    ]


async def test_writeback_and_readback_multi_slot_api_persistence_and_compat(
    authenticated_client: AsyncClient,
    async_db_session: AsyncSession,
    ws_dir: Path,
) -> None:
    """Omitting candidate_id writes all approved slots; per_slot persists & hydrates."""

    store = await _mk_store(async_db_session)

    _item, cands = await _mk_item_with_candidates(
        async_db_session,
        ws_dir,
        store,
        approved_slots=(1, 2, 3),
        unapproved_slots=(4,),
    )

    # 1. Default fail-closed gate includes manual_slots, archive_url, and banner detail.

    gate_resp = await authenticated_client.post(
        f'/api/stores/{store.id}/main-3-4/items/{ITEM_ID}/writeback',
        json={},
    )

    assert gate_resp.status_code == 200

    gb = gate_resp.json()

    assert gb['gate_resolution'] == GateResolution.HUMAN_REQUIRED.value

    assert gb['archive_url'] == (
        f'/api/stores/{store.id}/main-3-4/items/{ITEM_ID}/candidates/archive'
    )

    assert [s['slot_index'] for s in gb['manual_slots']] == [1, 2, 3]

    assert [s['filename'] for s in gb['manual_slots']] == [
        f'1_{ITEM_ID}_1.jpg',
        f'1_{ITEM_ID}_2.jpg',
        f'1_{ITEM_ID}_3.jpg',
    ]

    assert [s['source_index'] for s in gb['manual_slots']] == [1, 2, 3]

    assert '本次需补 3 格' in gb['gate']['detail']

    assert f'1_{ITEM_ID}_2.jpg（对应第2张原图）' in gb['gate']['detail']

    # 2. Published=True but slot 2 has wrong image -> READBACK_FAILED + per_slot saved!

    urls = [f'{CDN}/O1CN01m{i}_!!{ITEM_ID}.jpg' for i in (1, 2, 3)]

    tr = _ApiManyTransport(
        before=QianniuItemSnapshot(
            store_name=store.name,
            item_id=ITEM_ID,
            images_3_4=(),
            empty_slot_count=5,
        ),
        after=QianniuItemSnapshot(
            store_name=store.name,
            item_id=ITEM_ID,
            images_3_4=(
                MeasuredSlotImage(
                    url=urls[0], width=240, height=320, image_id='api-id-1'
                ),
                MeasuredSlotImage(
                    url=f'{CDN}/O1CN01bad_!!{ITEM_ID}.jpg',
                    width=240,
                    height=320,
                    image_id='bad',
                ),
                MeasuredSlotImage(
                    url=urls[2], width=240, height=320, image_id='api-id-3'
                ),
            ),
            empty_slot_count=2,
            reloaded=True,
        ),
        uploaded_urls=urls,
    )

    with _override_deps(get_writeback_contract=lambda: _vc(tr, store.name)):
        wb_fail = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_ID}/writeback',
            json={},
        )

        assert wb_fail.status_code == 200

        fb = wb_fail.json()

        assert fb['item']['status'] == WorkbenchItemStatus.READBACK_FAILED.value

        assert fb['auto_reupload_allowed'] is False

        assert len(tr.many_calls) == 1

        assert tr.many_calls[0][1] == [1, 2, 3]

        assert [
            (s['slot_index'], s['matched'], s['reason']) for s in fb['per_slot']
        ] == [
            (1, True, None),
            (2, False, 'wrong_image'),
            (3, True, None),
        ]

        # Verify GET /items hydrates per_slot via WritebackOut validator.

        listed = (
            await authenticated_client.get(
                f'/api/stores/{store.id}/main-3-4/items'
            )
        ).json()

        latest_wb = listed['items'][0]['latest_writeback']

        assert len(latest_wb['per_slot']) == 3

        assert latest_wb['per_slot'][1]['matched'] is False

        assert latest_wb['archive_url'] == fb['archive_url']

        # Automatic reupload after mismatch is rejected with 409!

        reup = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_ID}/writeback',
            json={'automatic': True},
        )

        assert reup.status_code == 409

        # Fix slot 2 on Qianniu and run POST /readback -> DONE with all 3 matched!

        tr.after = QianniuItemSnapshot(
            store_name=store.name,
            item_id=ITEM_ID,
            images_3_4=(
                MeasuredSlotImage(
                    url=urls[0], width=240, height=320, image_id='api-id-1'
                ),
                MeasuredSlotImage(
                    url=urls[1], width=240, height=320, image_id='api-id-2'
                ),
                MeasuredSlotImage(
                    url=urls[2], width=240, height=320, image_id='api-id-3'
                ),
            ),
            empty_slot_count=2,
            reloaded=True,
        )

        rb_ok = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_ID}/readback',
            json={},
        )

        assert rb_ok.status_code == 200

        rb_body = rb_ok.json()

        assert rb_body['readback_status'] == 'matched'

        assert rb_body['item']['status'] == WorkbenchItemStatus.DONE.value

        assert len(rb_body['per_slot']) == 3

        assert all(s['matched'] for s in rb_body['per_slot'])

        assert len(rb_body['writeback']['after_snapshot']['per_slot']) == 3

    # 3. Single candidate_id request body backward compatibility (writeback + readback).

    _item2, cands2 = await _mk_item_with_candidates(
        async_db_session,
        ws_dir,
        store,
        item_id='100000000907',
        approved_slots=(1, 2),
    )

    single_url = f'{CDN}/O1CN01one_!!100000000907.jpg'

    tr_one = _ApiManyTransport(
        before=QianniuItemSnapshot(
            store_name=store.name,
            item_id='100000000907',
            images_3_4=(),
            empty_slot_count=5,
        ),
        after=QianniuItemSnapshot(
            store_name=store.name,
            item_id='100000000907',
            images_3_4=(
                MeasuredSlotImage(
                    url=single_url, width=240, height=320, image_id='api-id-1'
                ),
            ),
            empty_slot_count=4,
            reloaded=True,
        ),
        uploaded_urls=[single_url],
        published=False,
    )

    with _override_deps(get_writeback_contract=lambda: _vc(tr_one, store.name)):
        one_resp = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/100000000907/writeback',
            json={'candidate_id': cands2[2].candidate_id},
        )

        assert one_resp.status_code == 200

        assert tr_one.many_calls[0][1] == [2]

        assert (
            one_resp.json()['item']['status']
            == WorkbenchItemStatus.PENDING_PUBLISH.value
        )

        rb_one = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/100000000907/readback',
            json={'candidate_id': cands2[2].candidate_id},
        )

        assert rb_one.status_code == 200

        assert rb_one.json()['readback_status'] == 'matched'

        assert rb_one.json()['item']['status'] == WorkbenchItemStatus.DONE.value

        assert [s['slot_index'] for s in rb_one.json()['per_slot']] == [2]

    # 4. Explicit candidate_ids multi-select (sorted ascending) & unapproved -> 409.

    _item3, cands3 = await _mk_item_with_candidates(
        async_db_session,
        ws_dir,
        store,
        item_id='100000000911',
        approved_slots=(1, 3),
        unapproved_slots=(2,),
    )

    unapp_resp = await authenticated_client.post(
        f'/api/stores/{store.id}/main-3-4/items/100000000911/writeback',
        json={
            'candidate_ids': [
                cands3[3].candidate_id,
                cands3[2].candidate_id,
            ]
        },
    )

    assert unapp_resp.status_code == 409

    urls3 = [f'{CDN}/O1CN01sel{i}_!!100000000911.jpg' for i in (1, 3)]

    tr_sel = _ApiManyTransport(
        before=QianniuItemSnapshot(
            store_name=store.name,
            item_id='100000000911',
            images_3_4=(),
            empty_slot_count=5,
        ),
        after=QianniuItemSnapshot(
            store_name=store.name,
            item_id='100000000911',
            images_3_4=(
                MeasuredSlotImage(
                    url=urls3[0], width=240, height=320, image_id='api-id-1'
                ),
                MeasuredSlotImage(
                    url=urls3[1], width=240, height=320, image_id='api-id-2'
                ),
            ),
            empty_slot_count=3,
            reloaded=True,
        ),
        uploaded_urls=urls3,
        published=False,
    )

    with _override_deps(get_writeback_contract=lambda: _vc(tr_sel, store.name)):
        sel_wb = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/100000000911/writeback',
            json={
                'candidate_ids': [
                    cands3[3].candidate_id,
                    cands3[1].candidate_id,
                ]
            },
        )

        assert sel_wb.status_code == 200

        assert tr_sel.many_calls[0][1] == [1, 3]

        assert (
            sel_wb.json()['item']['status']
            == WorkbenchItemStatus.PENDING_PUBLISH.value
        )

        # Passing a batch candidate_id on readback still verifies ALL slots [1, 3].

        rb_batch = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/100000000911/readback',
            json={'candidate_id': cands3[1].candidate_id},
        )

        assert rb_batch.status_code == 200

        assert rb_batch.json()['readback_status'] == 'matched'

        assert [s['slot_index'] for s in rb_batch.json()['per_slot']] == [1, 3]


def test_slot_occupancy_helpers_handle_none_and_post_readback_serialization() -> (
    None
):
    """Verify slot_occupancy parsing (None => unknown) and 5-slot serialization."""

    class _ItemStub:
        slot_occupancy: Any = None

    occ_none, missing = wiring.parse_item_slot_occupancy(_ItemStub())  # type: ignore[arg-type]

    assert occ_none is None and missing is True

    raw_5 = json.dumps([
        {
            'slot_index': 1,
            'occupied': True,
            'url': f'{CDN}/s1.jpg',
            'width': 240,
            'height': 320,
        },
        {
            'slot_index': 2,
            'occupied': False,
            'url': None,
            'width': None,
            'height': None,
        },
        {
            'slot_index': 3,
            'occupied': False,
            'url': None,
            'width': None,
            'height': None,
        },
        {
            'slot_index': 4,
            'occupied': False,
            'url': None,
            'width': None,
            'height': None,
        },
        {
            'slot_index': 5,
            'occupied': False,
            'url': None,
            'width': None,
            'height': None,
        },
    ])

    _ItemStub.slot_occupancy = raw_5

    parsed, missing_after = wiring.parse_item_slot_occupancy(_ItemStub())  # type: ignore[arg-type]

    assert missing_after is False and parsed is not None and len(parsed) == 5

    assert parsed[0].occupied is True and parsed[1].occupied is False

    snap = QianniuItemSnapshot(
        store_name='acme-tb',
        item_id=ITEM_ID,
        images_3_4=(
            MeasuredSlotImage(
                url=f'{CDN}/s1.jpg', width=240, height=320, slot_index=1
            ),
            MeasuredSlotImage(
                url=f'{CDN}/s3.jpg', width=240, height=320, slot_index=3
            ),
        ),
        empty_slot_count=3,
        reloaded=True,
    )

    serialized = json.loads(wiring.snapshot_to_slot_occupancy_json(snap))

    assert len(serialized) == 5

    assert [e['occupied'] for e in serialized] == [
        True,
        False,
        True,
        False,
        False,
    ]


async def test_m34_seam_delegates_and_unindexed_multi_never_collapses_to_one(
    authenticated_client: AsyncClient,
    async_db_session: AsyncSession,
    ws_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Seam delegates to repo.approved_candidates_for_item; ambiguous multi -> HUMAN_REQUIRED."""

    store = await _mk_store(async_db_session)

    # Case A: M34 repo.approved_candidates_for_item exists -> delegates directly!

    _item_a, cands_a = await _mk_item_with_candidates(
        async_db_session,
        ws_dir,
        store,
        item_id='100000000908',
        approved_slots=(1, 3),
    )

    called_seam: list[str] = []

    async def _stub_m34_approved(_db: AsyncSession, item: Main34Item):

        called_seam.append(item.item_id)

        return [cands_a[1], cands_a[3]]

    monkeypatch.setattr(
        repo, 'approved_candidates_for_item', _stub_m34_approved, raising=False
    )

    seam_resp = await authenticated_client.post(
        f'/api/stores/{store.id}/main-3-4/items/100000000908/writeback',
        json={},
    )

    assert seam_resp.status_code == 200

    assert called_seam == ['100000000908']

    assert [s['slot_index'] for s in seam_resp.json()['manual_slots']] == [1, 3]

    monkeypatch.delattr(repo, 'approved_candidates_for_item')

    # Case B: No M34 seam & multiple approved candidates lack slot_index in filename ->

    # typed HUMAN_REQUIRED gate, NEVER silently collapsed to a single candidate!

    item_b = Main34Item(
        store_id=store.id,
        item_id='100000000909',
        title='Ambiguous Slots',
        source_images='[]',
        current_3_4_images='[]',
        status=WorkbenchItemStatus.PENDING_WRITEBACK.value,
    )

    async_db_session.add(item_b)

    await async_db_session.flush()

    for name in ('alpha.png', 'beta.png'):
        p = ws_dir / 'main_3_4' / name

        p.write_bytes(b'img')

        async_db_session.add(
            Main34Candidate(
                workbench_item_id=item_b.id,
                store_id=store.id,
                item_id='100000000909',
                image_path=str(p),
                human_review=json.dumps({'decision': 'approve'}),
            )
        )

    await async_db_session.commit()

    ambig_resp = await authenticated_client.post(
        f'/api/stores/{store.id}/main-3-4/items/100000000909/writeback',
        json={},
    )

    assert ambig_resp.status_code == 200

    ab = ambig_resp.json()

    assert ab['gate_resolution'] == GateResolution.HUMAN_REQUIRED.value

    assert ab['gate']['code'] == WritebackGateCode.ITEM_MISMATCH.value

    assert 'refusing to collapse' in ab['gate']['detail']

    assert ab['item']['status'] == WorkbenchItemStatus.PENDING_WRITEBACK.value


def test_m35_files_cross_platform_no_playwright_and_line_limit() -> None:
    """Verify all M35 modules stay <= 800 lines and cross-platform clean."""

    drive_re = re.compile(r'(?:^|[\s\'"])[A-Za-z]:(?:\\|/(?!/))')

    exe_re = re.compile(r'[A-Za-z0-9_-]+\.exe\b', re.IGNORECASE)

    os_path_tok = 'os.' + 'path'

    for mod in (
        writeback,
        writeback_slots,
        readback_slots,
        sucai_transport,
        sucai_readback,
        sucai_steps,
        wiring,
        schemas,
        r_m34,
    ):
        path = Path(mod.__file__)

        text = path.read_text(encoding='utf-8')

        assert len(text.splitlines()) <= 800, path

        assert os_path_tok not in text, path

        assert not drive_re.search(text), path

        assert not exe_re.search(text), path

        assert 'import playwright' not in text, path

        assert 'from playwright' not in text, path


class _SlowHttpTransport:
    """HTTP writeback transport stub that blocks until ``release`` is set."""

    def __init__(self, delay: float = 0.2):

        self.delay = delay

        self.calls = 0

    async def execute(self, request, contract, targets):

        self.calls += 1

        await asyncio.sleep(self.delay)

        return WritebackOutcome(
            resolution=GateResolution.HUMAN_REQUIRED,
            item_status=WorkbenchItemStatus.PENDING_WRITEBACK,
            writeback_status=WritebackStatus.PENDING_WRITEBACK,
            readback_status=ReadbackStatus.NOT_RUN,
            write_mode='http',
            gate=WritebackGate(
                code=WritebackGateCode.UNVERIFIED_WRITEBACK_ROUTE,
                detail='stub',
            ),
            error='stub',
            state=request.state,
        )

    async def readback(
        self, request, contract, expected_slots, before_snapshot=None
    ):

        raise AssertionError('readback must not run in the mutex test')


async def test_writeback_route_rejects_concurrent_duplicate_with_409(
    authenticated_client: AsyncClient,
    async_db_session: AsyncSession,
    ws_dir: Path,
) -> None:
    """A double-clicked POST /writeback runs once; the twin gets 409."""

    store = await _mk_store(async_db_session)

    await _mk_item_with_candidates(
        async_db_session, ws_dir, store, approved_slots=(1,)
    )

    transport = _SlowHttpTransport()

    contract = WritebackContract(channel='http', http_transport=transport)

    path = f'/api/stores/{store.id}/main-3-4/items/{ITEM_ID}/writeback'

    with _override_deps(get_writeback_contract=lambda: contract):
        first, second = await asyncio.gather(
            authenticated_client.post(path, json={}),
            authenticated_client.post(path, json={}),
        )

    assert sorted((first.status_code, second.status_code)) == [200, 409]

    blocked = second if second.status_code == 409 else first

    assert '已有写回在进行' in blocked.json()['detail']

    assert transport.calls == 1

    # The lock is released afterwards, so a later writeback is accepted again.

    with _override_deps(get_writeback_contract=lambda: contract):
        again = await authenticated_client.post(path, json={})

    assert again.status_code == 200

    assert transport.calls == 2


async def test_http_unavailable_readback_persists_and_readback_route_settles(
    authenticated_client: AsyncClient,
    async_db_session: AsyncSession,
    ws_dir: Path,
) -> None:
    """Post-publish RGV587 is stored as done+unavailable, then /readback
    verifies over the same HTTP transport and moves the item to done."""
    store = await _mk_store(async_db_session)
    _item, cands = await _mk_item_with_candidates(
        async_db_session, ws_dir, store, approved_slots=(1,)
    )
    portrait = 'https://img.alicdn.com/imgextra/http-portrait.jpg'
    upload = {
        'object': {
            'fileId': 'fid-1',
            'folderId': '0',
            'url': portrait,
            'fileName': 'cover.jpg',
            'size': '393809',
            'pix': '1440x1920',
        },
        'success': True,
        'status': 0,
    }
    square = [
        {'url': f'//img.alicdn.com/imgextra/sq{i}.jpg', 'pix': '800x800'}
        for i in range(5)
    ]
    state = {'published': False, 'blocked': False}
    calls: list[str] = []

    def table(published: bool):
        return httpx.Response(
            200,
            json={
                'api': 'mtop.taobao.sell.pc.manage.async',
                'v': '1.0',
                'ret': ['SUCCESS::ok'],
                'data': {
                    'result': json.dumps({
                        'success': True,
                        'data': {
                            'table': {
                                'dataSource': [
                                    {
                                        'itemId': ITEM_ID,
                                        'images': {'value': square},
                                        'threeToFourImages': {
                                            'value': [
                                                {
                                                    'url': portrait.removeprefix(
                                                        'https:'
                                                    ),
                                                    'pix': '1440x1920',
                                                }
                                            ]
                                        }
                                        if published
                                        else None,
                                    }
                                ]
                            }
                        },
                    })
                },
            },
        )

    def respond(request):
        if request.url.host == 'stream-upload.taobao.com':
            calls.append('upload')
            return httpx.Response(200, json=upload)
        outer = json.loads(parse_qs(request.content.decode())['data'][0])
        if 'action=submit' in outer['url']:
            calls.append('publish')
            state['published'] = True
            return httpx.Response(
                200,
                json={
                    'ret': ['SUCCESS::ok'],
                    'data': {'result': '{"success": true}'},
                },
            )
        calls.append('table')
        if state['published'] and not state['blocked']:
            state['blocked'] = True
            return httpx.Response(
                200,
                json={'ret': ['FAIL_SYS_USER_VALIDATE', 'RGV587_ERROR::SM']},
            )
        return table(state['published'])

    async def cookies():
        return {
            '_m_h5_tk': 'demo_9999999999999',
            '_m_h5_tk_enc': 'fixture',
            'cookie2': 'fixture',
        }

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond)
    ) as client:
        transport = qn.HttpQianniuWritebackTransport(cookies, client=client)
        contract = WritebackContract(channel='http', http_transport=transport)
        base = f'/api/stores/{store.id}/main-3-4/items/{ITEM_ID}'
        with _override_deps(get_writeback_contract=lambda: contract):
            first = await authenticated_client.post(
                f'{base}/writeback', json={}
            )
            assert first.status_code == 200, first.text
            body = first.json()
            assert (
                body['item']['status']
                == WorkbenchItemStatus.READBACK_CHECKING.value
            )
            assert body['gate']['code'] == 'readback_unavailable'
            assert body['auto_reupload_allowed'] is True
            wb_row = body['writeback']
            assert wb_row['status'] == 'done'
            assert wb_row['gate_code'] == 'readback_unavailable'
            assert len(wb_row['after_snapshot']['expected_slots']) == 1
            assert contract._readback_locked_items == set()

            check = await authenticated_client.post(f'{base}/readback', json={})
            assert check.status_code == 200, check.text
            settled = check.json()
    assert calls == [
        'table',
        'upload',
        'table',
        'publish',
        'table',
        'table',
    ]
    assert settled['readback_status'] == 'matched'
    assert settled['item']['status'] == WorkbenchItemStatus.DONE.value
    assert settled['writeback']['status'] == 'done'
    assert settled['writeback']['gate_code'] is None
    assert all(slot['matched'] for slot in settled['per_slot'])
    assert len(settled['item']['source_images']) == 5
    assert (
        settled['item']['source_images'][4]['url']
        == 'https://img.alicdn.com/imgextra/sq4.jpg'
    )
    assert settled['item']['source_images'][4]['width'] == 800
