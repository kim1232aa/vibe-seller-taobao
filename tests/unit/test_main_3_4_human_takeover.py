"""Human recovery of 3:4 candidates whose AI review has not finished."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
import json

import pytest

from app.auth import get_current_user
from app.config import AI_BOT_ROLE
from app.main import app
from app.main_3_4.review import AIReviewResult, DeterministicCheckResult
from app.main_3_4.state import WorkbenchItemStatus as St
from app.models.user import User
from app.routers import main_3_4_actions
from tests.unit.test_main_3_4_stuck_recovery import _add_candidate
from tests.unit.test_main_3_4_wiring_helpers import (
    ITEM_1,
    dep_overrides,
    mk_item,
    mk_store,
    ws_dir as ws_dir,
)

pytestmark = pytest.mark.unit


@pytest.fixture
async def reviewing_item(async_db_session, ws_dir):
    store = await mk_store(async_db_session, name='acme-human-takeover')
    item = await mk_item(
        async_db_session,
        store.id,
        item_id=ITEM_1,
        status=St.AI_REVIEWING.value,
        source_images=['https://example.com/source.jpg'],
    )
    candidate = await _add_candidate(
        async_db_session,
        item,
        slot_index=1,
        ai_review=None,
        ws_root=ws_dir,
        label='unreviewed',
    )
    return f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}', item, candidate


async def test_human_can_take_over_a_young_review(
    authenticated_client, async_db_session, reviewing_item, test_user
):
    route, item, candidate = reviewing_item
    young_reset = await authenticated_client.post(f'{route}/reset')
    assert young_reset.status_code == 409, young_reset.text

    response = await authenticated_client.post(f'{route}/human-takeover')

    assert response.status_code == 200, response.text
    assert response.json()['status'] == St.PENDING_HUMAN_REVIEW.value
    await async_db_session.refresh(item)
    await async_db_session.refresh(candidate)
    assert item.status == St.PENDING_HUMAN_REVIEW.value
    assert candidate.ai_review is None
    review = json.loads(candidate.human_review)
    assert 'decision' not in review
    assert review['takeover']['by'] == test_user.id
    assert review['takeover']['at']

    response = await authenticated_client.post(
        f'{route}/human-review',
        json={'decision': 'approve', 'candidate_id': candidate.candidate_id},
    )
    assert response.status_code == 200, response.text
    assert response.json()['status'] == St.PENDING_WRITEBACK.value


async def test_human_approval_requires_takeover_for_an_unreviewed_candidate(
    authenticated_client, async_db_session, reviewing_item
):
    route, item, candidate = reviewing_item
    approval = {'decision': 'approve', 'candidate_id': candidate.candidate_id}
    blocked = await authenticated_client.post(
        f'{route}/human-review', json=approval
    )
    assert blocked.status_code == 409, blocked.text

    item.status = St.PENDING_HUMAN_REVIEW.value
    await async_db_session.commit()
    blocked = await authenticated_client.post(
        f'{route}/human-review', json=approval
    )
    assert blocked.status_code == 409, blocked.text

    candidate.human_review = json.dumps({
        'takeover': {
            'by': 'test-operator',
            'at': datetime.now(UTC).isoformat(),
        }
    })
    await async_db_session.commit()
    response = await authenticated_client.post(
        f'{route}/human-review', json=approval
    )

    assert response.status_code == 200, response.text
    assert response.json()['status'] == St.PENDING_WRITEBACK.value
    approved = response.json()['candidates'][0]
    assert approved['ai_review'] is None
    assert approved['human_review']['decision'] == 'approve'
    assert approved['human_review']['takeover']['by'] == 'test-operator'
    plan = await authenticated_client.get(f'{route}/writeback-plan')
    assert plan.status_code == 200, plan.text
    assert plan.json()['ready'] is True


async def test_live_ai_review_blocks_takeover_and_unreviewed_approval(
    authenticated_client, reviewing_item, monkeypatch
):
    route, _, candidate = reviewing_item
    started, finish = asyncio.Event(), asyncio.Event()

    async def held_review(_path, **_kwargs):
        started.set()
        await finish.wait()
        return AIReviewResult(
            verdict='pass', deterministic=DeterministicCheckResult(ok=True)
        )

    monkeypatch.setattr(main_3_4_actions, 'run_ai_review', held_review)
    with dep_overrides(get_vision_reviewer=lambda: None):
        review = asyncio.create_task(
            authenticated_client.post(f'{route}/ai-review')
        )
        entered = asyncio.create_task(started.wait())
        try:
            done, _ = await asyncio.wait(
                {review, entered}, return_when=asyncio.FIRST_COMPLETED
            )
            assert entered in done
            takeover = await authenticated_client.post(
                f'{route}/human-takeover'
            )
            approval = await authenticated_client.post(
                f'{route}/human-review',
                json={
                    'decision': 'approve',
                    'candidate_id': candidate.candidate_id,
                },
            )
        finally:
            entered.cancel()
            finish.set()
            completed = await review

    assert takeover.status_code == 409, takeover.text
    assert approval.status_code == 409, approval.text
    assert completed.status_code == 200, completed.text
    assert completed.json()['item']['status'] == St.PENDING_HUMAN_REVIEW.value
    assert completed.json()['candidate']['human_review'] is None


async def test_review_of_a_new_slot_does_not_reopen_an_existing_takeover(
    authenticated_client, async_db_session, reviewing_item, ws_dir, monkeypatch
):
    route, item, taken_over = reviewing_item
    response = await authenticated_client.post(f'{route}/human-takeover')
    assert response.status_code == 200, response.text

    item.status = St.AI_REVIEWING.value
    next_slot = await _add_candidate(
        async_db_session,
        item,
        slot_index=2,
        ai_review=None,
        ws_root=ws_dir,
        label='new-slot',
    )
    calls = []

    async def passed_review(_path, *, slot_index, **_kwargs):
        calls.append(slot_index)
        return AIReviewResult(
            verdict='pass', deterministic=DeterministicCheckResult(ok=True)
        )

    monkeypatch.setattr(main_3_4_actions, 'run_ai_review', passed_review)
    with dep_overrides(get_vision_reviewer=lambda: None):
        response = await authenticated_client.post(
            f'{route}/ai-review', json={'candidate_id': next_slot.candidate_id}
        )

    assert response.status_code == 200, response.text
    assert response.json()['item']['status'] == St.PENDING_HUMAN_REVIEW.value
    assert calls == [2]
    await async_db_session.refresh(taken_over)
    assert taken_over.ai_review is None


async def test_ai_role_cannot_take_over_or_reset_review(
    authenticated_client, async_db_session, reviewing_item, monkeypatch
):
    route, item, candidate = reviewing_item
    item.updated_at = (datetime.now(UTC) - timedelta(hours=2)).isoformat()
    await async_db_session.commit()
    monkeypatch.setitem(
        app.dependency_overrides,
        get_current_user,
        lambda: User(id='test-ai', role=AI_BOT_ROLE),
    )
    for action in ('human-takeover', 'reset'):
        response = await authenticated_client.post(f'{route}/{action}')
        assert response.status_code == 403, response.text
    await async_db_session.refresh(item)
    await async_db_session.refresh(candidate)
    assert item.status == St.AI_REVIEWING.value
    assert candidate.human_review is None


async def test_ai_role_cannot_approve_after_human_takeover(
    authenticated_client, reviewing_item, monkeypatch
):
    route, _, candidate = reviewing_item
    taken_over = await authenticated_client.post(f'{route}/human-takeover')
    assert taken_over.status_code == 200, taken_over.text
    monkeypatch.setitem(
        app.dependency_overrides,
        get_current_user,
        lambda: User(id='test-ai', role=AI_BOT_ROLE),
    )
    response = await authenticated_client.post(
        f'{route}/human-review',
        json={'decision': 'approve', 'candidate_id': candidate.candidate_id},
    )

    assert response.status_code == 403, response.text


@pytest.mark.parametrize('from_status', [St.AI_REVIEWING, St.GENERATING])
async def test_reset_routes_unreviewed_item_to_a_human(
    authenticated_client, async_db_session, reviewing_item, from_status
):
    route, item, candidate = reviewing_item
    item.status = from_status.value
    item.updated_at = (datetime.now(UTC) - timedelta(hours=2)).isoformat()
    await async_db_session.commit()

    response = await authenticated_client.post(f'{route}/reset')

    assert response.status_code == 200, response.text
    assert response.json()['status'] == St.PENDING_HUMAN_REVIEW.value
    await async_db_session.refresh(item)
    await async_db_session.refresh(candidate)
    assert item.status == St.PENDING_HUMAN_REVIEW.value
    assert candidate.ai_review is None
    assert 'decision' not in json.loads(candidate.human_review)
    approved = await authenticated_client.post(
        f'{route}/human-review',
        json={
            'decision': 'approve',
            'candidate_id': candidate.candidate_id,
        },
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()['status'] == St.PENDING_WRITEBACK.value
