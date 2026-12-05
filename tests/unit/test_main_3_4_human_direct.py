"""Verify the human-only writeback entry against real state and slot guards."""

import json
from pathlib import Path

from fastapi import HTTPException
from PIL import Image, ImageDraw
import pytest
from sqlalchemy import select

from app.config import AI_BOT_ROLE
from app.main_3_4 import http_qianniu, state
from app.main_3_4.writeback import (
    MeasuredSlotImage,
    QianniuItemSnapshot,
    WritebackContract,
)
from app.models.main_3_4 import Main34Candidate, Main34Writeback
from app.routers import main_3_4_direct
from tests.unit.test_main_3_4_slot_wb_api import _ApiManyTransport, _vc
from tests.unit.test_main_3_4_wiring_helpers import (
    isolate_env_and_network as isolate_env_and_network,
    mk_item,
    mk_store,
    ws_dir as ws_dir,
)

pytestmark = pytest.mark.unit
ITEM = 'widget-direct'
UPLOADED_URL = 'https://img.alicdn.test/acme/direct.jpg'


async def _seed(db, ws_dir, status):
    store = await mk_store(db)
    item = await mk_item(
        db,
        store.id,
        item_id=ITEM,
        status=status,
        source_images=[
            f'https://example.test/source-{n}.jpg' for n in (1, 2, 3)
        ],
    )
    path = f'/api/stores/{store.id}/main-3-4/items/{ITEM}'
    return store, item, path


def _image(path: Path, size: tuple[int, int]):
    with Image.new('RGB', size, 'white') as image:
        ImageDraw.Draw(image).rectangle((50, 50, 200, 200), fill='navy')
        image.save(path, format='PNG')


async def _candidate(
    db,
    ws_dir,
    item,
    slot,
    *,
    size=(750, 1000),
    ai=None,
    human=None,
    aspect='3:4',
    filename=None,
):
    path = ws_dir / 'main_3_4' / (filename or f'{aspect[0]}-{slot}.png')
    if size:
        _image(path, size)
    cand = Main34Candidate(
        workbench_item_id=item.id,
        store_id=item.store_id,
        item_id=item.item_id,
        slot_index=slot,
        image_path=str(path),
        generation_method='ai',
        target_aspect=aspect,
        ai_review=json.dumps({'verdict': ai}) if ai else None,
        human_review=json.dumps({'decision': human}) if human else None,
    )
    db.add(cand)
    await db.commit()
    return cand


def _transport(monkeypatch, store, *, published=True, mismatch=False):
    transport = _ApiManyTransport(
        before=QianniuItemSnapshot(
            item_id=ITEM,
            store_name=store.name,
            empty_slot_count=5,
        ),
        after=QianniuItemSnapshot(
            item_id=ITEM,
            store_name=store.name,
            reloaded=True,
            images_3_4=()
            if mismatch
            else (
                MeasuredSlotImage(
                    url=UPLOADED_URL,
                    image_id='api-id-1',
                    width=750,
                    height=1000,
                    slot_index=1,
                ),
            ),
        ),
        published=published,
        uploaded_urls=[UPLOADED_URL],
    )
    contract = _vc(transport, store.name)
    monkeypatch.delenv('VIBE_MAIN_3_4_WRITEBACK_CHANNEL', raising=False)
    monkeypatch.setattr(http_qianniu, 'http_contract', lambda *_: contract)
    return transport


async def _ledger(db, item):
    stmt = select(Main34Writeback).where(
        Main34Writeback.workbench_item_id == item.id
    )
    return list(
        (await db.execute(stmt.order_by(Main34Writeback.created_at))).scalars()
    )


@pytest.mark.parametrize(
    'status,ai,human',
    [
        ('pending_human_review', 'pass', None),
        ('ai_rejected', 'reject', None),
        ('missing_3_4', None, None),
        ('human_rejected', 'pass', 'reject'),
        ('ai_reviewing', None, None),
    ],
)
async def test_human_direct_reuses_writeback_and_keeps_regular_review_unchanged(
    authenticated_client,
    async_db_session,
    test_user,
    ws_dir,
    monkeypatch,
    status,
    ai,
    human,
):
    db = async_db_session
    api = authenticated_client
    store, item, path = await _seed(db, ws_dir, status)
    good = await _candidate(db, ws_dir, item, 1, ai=ai, human=human)
    bad = await _candidate(db, ws_dir, item, 2, size=(300, 400), ai='pass')
    prior_reviews = (good.human_review, good.ai_review)
    transport = _transport(monkeypatch, store)

    result = await api.post(f'{path}/direct-writeback')
    assert result.status_code == 200, result.text
    body = result.json()
    assert body['item']['status'] == 'done'
    assert body['readback_status'] == 'matched'
    assert [
        (slot['slot_index'], slot['matched']) for slot in body['per_slot']
    ] == [(1, True)]
    skipped = body['skipped_slots']
    assert skipped == [
        {
            'slot_index': 2,
            'target_aspect': '3:4',
            'candidate_id': bad.id,
            'reasons': ['undersized_image'],
        },
        {
            'slot_index': 3,
            'target_aspect': '3:4',
            'candidate_id': None,
            'reasons': ['no_candidate'],
        },
    ]
    assert transport.many_calls == [([good.image_path], [1])]
    [row] = await _ledger(db, item)
    audit = json.loads(row.after_snapshot)
    assert audit['human_direct'] is True
    assert audit['operator'] == test_user.id
    assert audit['skipped_slots'] == skipped
    assert audit['candidate_ids'] == [good.id]
    assert audit['human_approval']['decision'] == 'approve'
    assert audit['human_approval']['source'] == 'human_direct'
    assert audit['human_approval']['operator'] == test_user.id
    await db.refresh(good)
    assert (good.human_review, good.ai_review) == prior_reviews

    repeat = await api.post(f'{path}/direct-writeback')
    assert repeat.status_code == 200, repeat.text
    assert repeat.json()['writeback']['writeback_id'] == row.id
    assert repeat.json()['per_slot'] == body['per_slot']
    assert repeat.json()['skipped_slots'] == skipped
    assert len(await _ledger(db, item)) == len(transport.many_calls) == 1

    automatic = await api.post(
        f'{path}/writeback', json={'candidate_id': good.id, 'automatic': True}
    )
    assert automatic.status_code == 409, automatic.text
    assert len(await _ledger(db, item)) == len(transport.many_calls) == 1


@pytest.mark.parametrize('actor', ['bot', 'service', 'cross_site', 'origin'])
async def test_direct_route_rejects_noninteractive_callers(
    authenticated_client,
    async_db_session,
    test_user,
    auth_token,
    ws_dir,
    monkeypatch,
    actor,
):
    api = authenticated_client
    db = async_db_session
    store, item, path = await _seed(db, ws_dir, 'missing_3_4')
    await _candidate(db, ws_dir, item, 1)
    transport = _transport(monkeypatch, store)
    headers = {}
    if actor == 'bot':
        test_user.role = AI_BOT_ROLE
        await db.commit()
    elif actor == 'service':
        api.cookies.clear()
        headers['Authorization'] = f'Bearer {auth_token}'
    elif actor == 'cross_site':
        headers['Sec-Fetch-Site'] = 'cross-site'
    else:
        headers['Origin'] = 'https://unrelated.example.test'
    result = await api.post(f'{path}/direct-writeback', headers=headers)
    assert result.status_code == 403, result.text
    assert await _ledger(db, item) == []
    assert not transport.many_calls


@pytest.mark.parametrize(
    'role,source',
    [
        (AI_BOT_ROLE, 'human_direct'),
        ('member', 'automatic'),
    ],
)
def test_state_transition_requires_human_direct_source(role, source):
    snapshot = state.ItemStateSnapshot(state.WorkbenchItemStatus.AI_REJECTED)
    with pytest.raises(state.StateTransitionError):
        state.approve_human_direct_writeback(
            snapshot,
            operator='operator-example',
            role=role,
            source=source,
            validated_candidate_ids=('candidate-example',),
        )


@pytest.mark.parametrize('with_candidates', [False, True])
async def test_no_qualified_images_returns_per_slot_reasons_without_ledger(
    authenticated_client,
    async_db_session,
    ws_dir,
    monkeypatch,
    with_candidates,
):
    db = async_db_session
    store, item, path = await _seed(db, ws_dir, 'ai_rejected')
    transport = _transport(monkeypatch, store)
    if with_candidates:
        await _candidate(db, ws_dir, item, 1, filename='unsupported.bmp')
        await _candidate(db, ws_dir, item, 2, size=None)
        await _candidate(db, ws_dir, item, 3, size=(800, 800))
    response = await authenticated_client.post(f'{path}/direct-writeback')
    assert response.status_code == 409, response.text
    detail = response.json()['detail']
    assert detail['code'] == 'no_qualified_candidates'
    assert [s['slot_index'] for s in detail['skipped_slots']] == [1, 2, 3]
    by_slot = [s['reasons'] for s in detail['skipped_slots']]
    if with_candidates:
        assert by_slot[0] == ['unsupported_format']
        assert by_slot[1] == ['image_not_found']
        assert 'square_aspect_for_3_4_slot' in by_slot[2]
    else:
        assert by_slot == [['no_candidate']] * 3
    assert await _ledger(db, item) == []
    assert not transport.many_calls
    await db.refresh(item)
    assert item.status == 'ai_rejected'


async def test_direct_preserves_readback_lock_until_explicit_unlock(
    authenticated_client,
    async_db_session,
    ws_dir,
    monkeypatch,
):
    db = async_db_session
    api = authenticated_client
    store, item, path = await _seed(db, ws_dir, 'missing_3_4')
    await _candidate(db, ws_dir, item, 1, ai='reject')
    transport = _transport(monkeypatch, store, mismatch=True)
    first = await api.post(f'{path}/direct-writeback')
    assert first.status_code == 200, first.text
    assert first.json()['item']['status'] == 'readback_failed'

    blocked = await api.post(f'{path}/direct-writeback')
    assert blocked.status_code == 409, blocked.text
    assert blocked.json()['detail']['code'] == 'readback_unlock_required'
    assert len(await _ledger(db, item)) == len(transport.many_calls) == 1

    unlocked = await api.post(f'{path}/readback-unlock')
    assert unlocked.status_code == 200, unlocked.text
    transport = _transport(monkeypatch, store)
    retried = await api.post(f'{path}/direct-writeback')
    assert retried.status_code == 200, retried.text
    assert retried.json()['readback_status'] == 'matched'
    assert len(await _ledger(db, item)) == 3
    assert len(transport.many_calls) == 1


@pytest.mark.parametrize('ai,human', [('pass', None), ('reject', 'approve')])
@pytest.mark.parametrize('automatic', [False, True])
async def test_regular_writeback_still_requires_approval_and_ai_gate(
    authenticated_client,
    async_db_session,
    ws_dir,
    monkeypatch,
    ai,
    human,
    automatic,
):
    db = async_db_session
    store, item, path = await _seed(db, ws_dir, 'pending_writeback')
    cand = await _candidate(db, ws_dir, item, 1, ai=ai, human=human)
    transport = _transport(monkeypatch, store)
    response = await authenticated_client.post(
        f'{path}/writeback',
        json={'candidate_id': cand.id, 'automatic': automatic},
    )
    assert response.status_code == 409, response.text
    assert await _ledger(db, item) == []
    assert not transport.many_calls


async def test_direct_approval_is_scoped_to_that_writeback_and_its_readback(
    authenticated_client,
    async_db_session,
    ws_dir,
    monkeypatch,
):
    db = async_db_session
    api = authenticated_client
    store, item, path = await _seed(db, ws_dir, 'ai_rejected')
    rejected = await _candidate(db, ws_dir, item, 1, ai='reject')
    other = await _candidate(db, ws_dir, item, 2, ai='pass')
    transport = _transport(monkeypatch, store, published=False)
    response = await api.post(
        f'{path}/direct-writeback',
        json={'candidate_ids': [rejected.id]},
    )
    assert response.status_code == 200, response.text
    assert response.json()['item']['status'] == 'pending_publish'
    assert response.json()['skipped_slots'] == []
    assert transport.many_calls == [([rejected.image_path], [1])]

    auto = await api.post(
        f'{path}/writeback',
        json={'candidate_id': rejected.id, 'automatic': True},
    )
    assert auto.status_code == 409, auto.text
    wrong_readback = await api.post(
        f'{path}/readback', json={'candidate_id': other.id}
    )
    assert wrong_readback.status_code == 409, wrong_readback.text
    checked = await api.post(
        f'{path}/readback', json={'candidate_id': rejected.id}
    )
    assert checked.status_code == 200, checked.text
    assert checked.json()['readback_status'] == 'matched'
    [row] = await _ledger(db, item)
    assert json.loads(row.after_snapshot)['human_direct'] is True
    assert row.status == 'done'
    assert len(transport.many_calls) == 1


async def test_a_direct_platform_gate_cannot_promote_an_automatic_writeback(
    authenticated_client,
    async_db_session,
    ws_dir,
    monkeypatch,
):
    db = async_db_session
    api = authenticated_client
    store, item, path = await _seed(db, ws_dir, 'pending_human_review')
    prior = await _candidate(db, ws_dir, item, 1, ai='pass', human='approve')
    pending = await _candidate(db, ws_dir, item, 2, ai='pass')
    monkeypatch.setattr(
        http_qianniu, 'http_contract', lambda *_: WritebackContract()
    )
    direct = await api.post(
        f'{path}/direct-writeback', json={'candidate_id': pending.id}
    )
    assert direct.status_code == 200, direct.text
    assert direct.json()['gate_resolution'] == 'human_required'
    [audit] = await _ledger(db, item)
    assert json.loads(audit.after_snapshot)['human_direct'] is True

    _transport(monkeypatch, store)
    automatic = await api.post(
        f'{path}/writeback',
        json={
            'candidate_id': prior.id,
            'automatic': True,
        },
    )
    assert automatic.status_code == 409, automatic.text
    assert len(await _ledger(db, item)) == 1
    await db.refresh(item)
    assert item.status == 'pending_human_review'


async def test_interrupted_direct_approval_is_not_an_automatic_approval(
    authenticated_client,
    async_db_session,
    ws_dir,
    monkeypatch,
):
    db, api = async_db_session, authenticated_client
    store, item, path = await _seed(db, ws_dir, 'pending_human_review')
    prior = await _candidate(db, ws_dir, item, 1, ai='pass', human='approve')
    target = await _candidate(db, ws_dir, item, 2, ai='reject')
    transport = _transport(monkeypatch, store)
    execute = main_3_4_direct.execute_writeback

    async def interrupted(request, _contract):
        [row] = await _ledger(db, item)
        assert item.status == 'pending_writeback'
        assert request.state.human_decision is state.HumanDecision.APPROVE
        assert json.loads(row.after_snapshot)['candidate_ids'] == [target.id]
        raise HTTPException(500, 'Fixture interrupted after approval')

    monkeypatch.setattr(main_3_4_direct, 'execute_writeback', interrupted)
    direct = await api.post(
        f'{path}/direct-writeback',
        json={'candidate_id': target.id},
    )
    assert direct.status_code == 500
    monkeypatch.setattr(main_3_4_direct, 'execute_writeback', execute)
    item.updated_at = '2099-01-01T00:00:00+00:00'
    await db.commit()

    blocked = await api.post(
        f'{path}/writeback',
        json={
            'candidate_id': prior.id,
            'automatic': True,
        },
    )
    assert blocked.status_code == 409, blocked.text
    assert not transport.many_calls
    assert len(await _ledger(db, item)) == 1


async def test_direct_skips_ambiguous_legacy_image_not_the_known_slot(
    authenticated_client,
    async_db_session,
    ws_dir,
    monkeypatch,
):
    db = async_db_session
    store, item, path = await _seed(db, ws_dir, 'missing_3_4')
    good = await _candidate(db, ws_dir, item, 1, ai='reject')
    legacy = await _candidate(db, ws_dir, item, None)
    item.slot_occupancy = '[{"slot_index": 1, "occupied": false}]'
    await db.commit()
    transport = _transport(monkeypatch, store)

    result = await authenticated_client.post(f'{path}/direct-writeback')
    assert result.status_code == 200, result.text
    assert result.json()['readback_status'] == 'matched'
    assert transport.many_calls == [([good.image_path], [1])]
    assert any(
        row['candidate_id'] == legacy.id
        and row['reasons'] == ['slot_unassigned']
        for row in result.json()['skipped_slots']
    )
