"""Unit tests for human override of AI-rejected 3:4 slots and idempotent writeback."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import create_token
from app.config import AI_BOT_ROLE, AI_BOT_USER_ID
from app.main_3_4 import resume_review
from app.main_3_4.review import AIReviewResult, DeterministicCheckResult
from app.main_3_4.state import WorkbenchItemStatus
from app.main_3_4.writeback import WritebackOutcome
from app.models.main_3_4 import Main34Candidate, Main34Writeback
from app.models.user import User
from app.taobao_publish.submit_contract import GateResolution
from tests.unit.test_main_3_4_wiring_helpers import (
    CDN_BASE,
    ITEM_1,
    isolate_env_and_network as isolate_env_and_network,
    make_square_png,
    mk_item,
    mk_store,
    ws_dir as ws_dir,
)

pytestmark = pytest.mark.unit


async def _seed_partial_ai_rejected(
    db: AsyncSession, tmp_path: Path, *, deterministic_ok: bool = True
):
    store = await mk_store(db, name='acme-override')
    urls = [f'{CDN_BASE}/ov_{i}.png' for i in range(1, 3)]
    item = await mk_item(
        db,
        store.id,
        item_id=ITEM_1,
        status=WorkbenchItemStatus.AI_REJECTED.value,
        source_images=urls,
    )
    img_bytes = make_square_png(600, label='OV')
    cands = []
    for slot in (1, 2):
        p = tmp_path / 'main_3_4' / f'1_{ITEM_1}_{slot}_ai.jpg'
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(img_bytes)
        verdict = 'pass' if slot == 1 else 'reject'
        ai_review = {
            'verdict': verdict,
            'reasons': [] if verdict == 'pass' else ['missing_watermark'],
            'deterministic': {'ok': deterministic_ok if slot == 2 else True},
        }
        c = Main34Candidate(
            workbench_item_id=item.id,
            store_id=store.id,
            item_id=ITEM_1,
            slot_index=slot,
            image_path=str(p),
            generation_method='ai',
            target_aspect='3:4',
            ai_review=json.dumps(ai_review, ensure_ascii=False),
            created_at=f'2026-12-01T00:0{slot}:00+00:00',
        )
        db.add(c)
        cands.append(c)
    await db.commit()
    return store, item, cands


async def test_human_can_explicitly_override_ai_reject_when_deterministic_ok(
    authenticated_client, async_db_session: AsyncSession, ws_dir: Path
):
    store, _item, cands = await _seed_partial_ai_rejected(
        async_db_session, ws_dir, deterministic_ok=True
    )
    c1, c2 = cands

    # Default human-review without override still stays blocked (409).
    blocked = await authenticated_client.post(
        f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/human-review',
        json={'decision': 'approve', 'candidate_ids': [c2.candidate_id]},
    )
    assert blocked.status_code == 409

    # Explicit override on AI-rejected slot #2 succeeds and advances to pending_human_review.
    ov = await authenticated_client.post(
        f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/override-ai-reject',
        json={
            'decision': 'approve',
            'candidate_ids': [c2.candidate_id],
            'note': '去水印更干净，人工确认可用',
        },
    )
    assert ov.status_code == 200
    body = ov.json()
    assert body['status'] == WorkbenchItemStatus.PENDING_HUMAN_REVIEW.value
    by_slot = {c['slot_index']: c for c in body['candidates']}
    assert by_slot[2]['human_review']['decision'] == 'approve'
    assert by_slot[2]['human_review']['override_ai_reject'] is True
    assert by_slot[2]['ai_review']['verdict'] == 'reject'

    # Confirming remaining slot #1 moves item cleanly into pending_writeback.
    hr1 = await authenticated_client.post(
        f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/human-review',
        json={'decision': 'approve', 'candidate_ids': [c1.candidate_id]},
    )
    assert hr1.status_code == 200
    assert hr1.json()['status'] == WorkbenchItemStatus.PENDING_WRITEBACK.value

    # And AI bot is forbidden 403 on override-ai-reject.
    async_db_session.add(
        User(
            id=AI_BOT_USER_ID,
            username='bot_ov',
            email='bot_ov@example.test',
            password_hash='x',
            role=AI_BOT_ROLE,
        )
    )
    await async_db_session.commit()
    authenticated_client.cookies.set(
        'auth_token', create_token(AI_BOT_USER_ID, AI_BOT_ROLE)
    )
    bot_resp = await authenticated_client.post(
        f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/override-ai-reject',
        json={'decision': 'approve', 'candidate_ids': [c2.candidate_id]},
    )
    assert bot_resp.status_code == 403


async def test_override_ai_reject_refuses_when_deterministic_spec_failed(
    authenticated_client, async_db_session: AsyncSession, ws_dir: Path
):
    store, _item, cands = await _seed_partial_ai_rejected(
        async_db_session, ws_dir, deterministic_ok=False
    )
    resp = await authenticated_client.post(
        f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/override-ai-reject',
        json={'decision': 'approve', 'candidate_ids': [cands[1].candidate_id]},
    )
    assert resp.status_code == 409


async def test_writeback_is_idempotent_when_item_is_already_done_for_same_candidates(
    authenticated_client, async_db_session: AsyncSession, ws_dir: Path, monkeypatch
):
    store = await mk_store(async_db_session, name='acme-done-wb')
    item = await mk_item(
        async_db_session,
        store.id,
        item_id=ITEM_1,
        status=WorkbenchItemStatus.DONE.value,
        source_images=[f'{CDN_BASE}/done_1.png'],
    )
    p = ws_dir / 'main_3_4' / f'1_{ITEM_1}_1_ai.jpg'
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(make_square_png(600, label='D'))
    cand = Main34Candidate(
        workbench_item_id=item.id,
        store_id=store.id,
        item_id=ITEM_1,
        slot_index=1,
        image_path=str(p),
        generation_method='ai',
        target_aspect='3:4',
        ai_review=json.dumps({'verdict': 'pass'}),
        human_review=json.dumps({'decision': 'approve'}),
        created_at='2026-12-01T01:00:00+00:00',
    )
    async_db_session.add(cand)
    await async_db_session.flush()
    wb = Main34Writeback(
        workbench_item_id=item.id,
        store_id=store.id,
        item_id=ITEM_1,
        candidate_id=cand.candidate_id,
        before_snapshot='{}',
        after_snapshot=json.dumps({'candidate_ids': [cand.candidate_id]}),
        status='done',
        gate_resolution=GateResolution.RESOLVED.value,
        created_at='2026-12-01T02:00:00+00:00',
        updated_at='2026-12-01T02:00:00+00:00',
    )
    async_db_session.add(wb)
    await async_db_session.commit()

    called = False

    async def _fail_if_called(*_args, **_kwargs) -> WritebackOutcome:
        nonlocal called
        called = True
        raise AssertionError('execute_writeback must not re-run when already done')

    monkeypatch.setattr('app.routers.main_3_4.execute_writeback', _fail_if_called)
    resp = await authenticated_client.post(
        f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/writeback',
        json={'candidate_id': cand.candidate_id},
    )
    assert resp.status_code == 200
    assert called is False
    assert resp.json()['gate_resolution'] == 'resolved'
    assert resp.json()['item']['status'] == 'done'


async def test_recover_missing_ai_review_after_partial_human_override(
    authenticated_client,
    async_db_session: AsyncSession,
    ws_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    store, _item, (unreviewed, rejected) = await _seed_partial_ai_rejected(
        async_db_session, ws_dir
    )
    unreviewed.ai_review = None
    await async_db_session.commit()
    root = f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}'
    override = await authenticated_client.post(
        f'{root}/override-ai-reject',
        json={'decision': 'approve', 'candidate_id': rejected.candidate_id},
    )
    assert override.status_code == 200
    assert override.json()['status'] == 'pending_human_review'
    assert override.json()['last_error'] == '还差格位未确认: #1'
    approval = {'decision': 'approve', 'candidate_id': unreviewed.candidate_id}
    blocked = await authenticated_client.post(
        f'{root}/human-review', json=approval
    )
    assert blocked.status_code == 409
    rejected_id = rejected.candidate_id
    calls = []

    async def fake_review(_path, *, slot_index, **_kwargs):
        calls.append(slot_index)
        return AIReviewResult(
            verdict='pass', deterministic=DeterministicCheckResult(ok=True)
        )

    monkeypatch.setattr(
        resume_review, 'run_ai_review', fake_review, raising=False
    )
    recovered = await authenticated_client.post(f'{root}/resume-ai-review')

    assert recovered.status_code == 200, recovered.text
    assert calls == [1]
    item = recovered.json()
    assert item['status'] == 'pending_human_review'
    candidates = {c['candidate_id']: c for c in item['candidates']}
    assert candidates[rejected_id]['human_review']['override_ai_reject']
    assert candidates[unreviewed.candidate_id]['human_review'] is None
    plan = await authenticated_client.get(f'{root}/writeback-plan')
    assert plan.json()['ready'] is False
    approved = await authenticated_client.post(
        f'{root}/human-review', json=approval
    )
    assert approved.status_code == 200
    assert approved.json()['status'] == 'pending_writeback'
