"""Offline wiring unit tests for AI review, auto-retry, and gates."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.main_3_4 import orchestrator, wiring
from app.main_3_4.review import (
    AIReviewVerdict as AV,
    VisionCheckItem,
    VisionReviewOutcome,
)
from app.main_3_4.state import DEFAULT_MAX_AUTO_RETRIES, WorkbenchItemStatus
from app.main_3_4.vision_reviewer import MagpieVisionReviewer
from app.main_3_4.writeback import WritebackGateCode
from app.models.main_3_4 import Main34Candidate
from app.routers import main_3_4 as r_m34
from app.taobao_publish.submit_contract import GateResolution
from tests.unit.test_main_3_4_wiring_helpers import (
    CDN_BASE,
    ITEM_1,
    ITEM_2,
    ITEM_3,
    FakeFetcher,
    FakeReviewer,
    dep_overrides,
    isolate_env_and_network as isolate_env_and_network,
    make_square_png,
    mk_item,
    mk_store,
    ws_dir as ws_dir,
)

pytestmark = pytest.mark.unit


async def test_ai_reject_auto_retry_regenerates_twice_then_parks(
    authenticated_client, async_db_session, ws_dir
):
    """Negative control 3: auto_retry regenerates via orchestrator & parks at 2."""
    store = await mk_store(async_db_session, name='acme-shop')
    url = f'{CDN_BASE}/item_1.png'
    await mk_item(
        async_db_session,
        store.id,
        item_id=ITEM_1,
        status=WorkbenchItemStatus.MISSING_3_4.value,
        source_images=[url],
    )
    fetcher = FakeFetcher({url: make_square_png(600, label='GEN')})
    reject = VisionReviewOutcome(
        verdict=AV.REJECT, reasons=('garbled chinese text',)
    )
    reviewer = FakeReviewer([reject, reject, reject])

    with dep_overrides(
        get_source_fetcher=lambda: fetcher,
        get_vision_reviewer=lambda: reviewer,
    ):
        gen = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/generate'
        )
        assert gen.status_code == 200
        cand0 = gen.json()['latest_candidate']['candidate_id']

        # Rejection 1 -> auto-retry 1 regenerates new candidate -> ai_reviewing.
        r1 = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/ai-review',
            json={'auto_retry': True},
        )
        assert r1.status_code == 200
        b1 = r1.json()
        assert b1['auto_retried'] is True
        assert b1['parked'] is False
        assert b1['item']['status'] == WorkbenchItemStatus.AI_REVIEWING.value
        assert b1['item']['auto_retry_count'] == 1
        cand1 = b1['item']['latest_candidate']['candidate_id']
        assert cand1 != cand0

        # Rejection 2 -> auto-retry 2 regenerates new candidate -> ai_reviewing.
        r2 = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/ai-review',
            json={'auto_retry': True},
        )
        assert r2.status_code == 200
        b2 = r2.json()
        assert b2['auto_retried'] is True
        assert b2['parked'] is False
        assert b2['item']['status'] == WorkbenchItemStatus.AI_REVIEWING.value
        assert b2['item']['auto_retry_count'] == DEFAULT_MAX_AUTO_RETRIES == 2
        cand2 = b2['item']['latest_candidate']['candidate_id']
        assert cand2 != cand1

        # Rejection 3 -> exhausted 2 auto retries -> parks at ai_rejected.
        r3 = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/ai-review',
            json={'auto_retry': True},
        )
        assert r3.status_code == 200
        b3 = r3.json()
        assert b3['auto_retried'] is False
        assert b3['parked'] is True
        assert b3['auto_retry_eligible'] is False
        assert b3['item']['status'] == WorkbenchItemStatus.AI_REJECTED.value
        assert b3['item']['auto_retry_count'] == 2
        assert b3['item']['latest_candidate']['candidate_id'] == cand2

    cands = list(
        (
            await async_db_session.scalars(
                select(Main34Candidate).where(Main34Candidate.item_id == ITEM_1)
            )
        ).all()
    )
    assert len(cands) == 3
    assert len(fetcher.called_urls) == 3


async def test_ai_reject_auto_retry_passes_allow_retry_to_injected_orchestrator(
    authenticated_client, async_db_session, ws_dir
):
    store = await mk_store(async_db_session, name='acme-shop')
    url = f'{CDN_BASE}/spy.png'
    await mk_item(
        async_db_session,
        store.id,
        item_id=ITEM_2,
        status=WorkbenchItemStatus.MISSING_3_4.value,
        source_images=[url],
    )
    fetcher = FakeFetcher({url: make_square_png(600, label='SPY')})
    reject = VisionReviewOutcome(verdict=AV.REJECT, reasons=('bad edge',))
    reviewer = FakeReviewer(reject)
    calls: list[dict] = []

    async def _spy_orchestrate(db, store_id, item_id, **kwargs):
        calls.append({'store_id': store_id, 'item_id': item_id, **kwargs})
        return await orchestrator.generate_candidates_for_item(
            db, store_id, item_id, **kwargs
        )

    with dep_overrides(
        get_source_fetcher=lambda: fetcher,
        get_vision_reviewer=lambda: reviewer,
        get_candidate_generator=lambda: _spy_orchestrate,
    ):
        await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_2}/generate'
        )
        await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_2}/ai-review',
            json={'auto_retry': True},
        )
        await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_2}/ai-review',
            json={'auto_retry': True},
        )
        await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_2}/ai-review',
            json={'auto_retry': True},
        )

    assert len(calls) == 3
    assert calls[0].get('allow_retry') is not True
    assert calls[1]['allow_retry'] is True
    assert calls[2]['allow_retry'] is True


async def test_ai_review_auto_retry_regenerates_rather_than_flipping_status(
    authenticated_client, async_db_session, ws_dir
):
    """Negative control 3b: ai-review auto_retry produces a new candidate."""
    store = await mk_store(async_db_session, name='acme-shop')
    url = f'{CDN_BASE}/re_ctrl.png'
    await mk_item(
        async_db_session,
        store.id,
        item_id=ITEM_3,
        status=WorkbenchItemStatus.MISSING_3_4.value,
        source_images=[url],
    )
    bad_path = ws_dir / 'main_3_4' / 'bad_ctrl.png'
    bad_path.write_bytes(make_square_png(600, label='SQ'))
    att = await authenticated_client.post(
        f'/api/stores/{store.id}/main-3-4/items/{ITEM_3}/candidates',
        json={'image_path': str(bad_path)},
    )
    assert att.status_code == 200
    old_cand_id = att.json()['latest_candidate']['candidate_id']

    fetcher = FakeFetcher({url: make_square_png(600, label='REGEN')})
    with dep_overrides(get_source_fetcher=lambda: fetcher):
        resp = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_3}/ai-review',
            json={'auto_retry': True},
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body['auto_retried'] is True
    assert body['item']['status'] == WorkbenchItemStatus.AI_REVIEWING.value
    assert body['item']['latest_candidate']['candidate_id'] != old_cand_id


async def test_vision_reviewer_wiring_and_none_fallback_keeps_needs_human(
    authenticated_client, async_db_session, ws_dir, monkeypatch
):
    assert wiring.get_vision_reviewer() is None
    assert r_m34.get_vision_reviewer() is None

    store = await mk_store(async_db_session, name='acme-shop')
    url = f'{CDN_BASE}/rev.png'
    await mk_item(
        async_db_session,
        store.id,
        item_id=ITEM_3,
        status=WorkbenchItemStatus.MISSING_3_4.value,
        source_images=[url],
    )
    fetcher = FakeFetcher({url: make_square_png(600, label='REV')})

    with dep_overrides(get_source_fetcher=lambda: fetcher):
        await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_3}/generate'
        )
        rev_resp = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_3}/ai-review',
            json={},
        )
    assert rev_resp.status_code == 200
    body = rev_resp.json()
    assert body['review']['verdict'] == AV.NEEDS_HUMAN.value
    assert 'vision_reviewer_unavailable' in body['review']['reasons']
    assert (
        body['item']['status'] == WorkbenchItemStatus.PENDING_HUMAN_REVIEW.value
    )

    # When Magpie key + https base are set, construct MagpieVisionReviewer
    # dynamically (never with a real key in source).
    monkeypatch.setenv('MAGPIE_API_KEY', 'sk-test-0000')
    monkeypatch.setenv('MAGPIE_BASE_URL', 'https://magpie.test')
    built = r_m34.get_vision_reviewer()
    assert isinstance(built, MagpieVisionReviewer)
    assert built._api_key is None
    assert built._base_url is None

    # Non-https base falls back safely to None.
    monkeypatch.setenv('MAGPIE_BASE_URL', 'http://insecure.test')
    assert r_m34.get_vision_reviewer() is None


async def test_writeback_typed_gate_and_human_review_remain_fail_closed(
    authenticated_client, async_db_session, ws_dir
):
    store = await mk_store(async_db_session, name='acme-shop')
    url = f'{CDN_BASE}/gate.png'
    await mk_item(
        async_db_session,
        store.id,
        item_id=ITEM_3,
        status=WorkbenchItemStatus.MISSING_3_4.value,
        source_images=[url],
    )
    fetcher = FakeFetcher({url: make_square_png(600, label='GATE')})
    pass_rev = FakeReviewer(
        VisionReviewOutcome(
            verdict=AV.PASS,
            checks=(VisionCheckItem(key='subject_intact', passed=True),),
        )
    )
    with dep_overrides(
        get_source_fetcher=lambda: fetcher,
        get_vision_reviewer=lambda: pass_rev,
    ):
        await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_3}/generate'
        )
        await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_3}/ai-review',
            json={},
        )
    hr = await authenticated_client.post(
        f'/api/stores/{store.id}/main-3-4/items/{ITEM_3}/human-review',
        json={'decision': 'approve', 'note': 'looks intact'},
    )
    assert hr.status_code == 200
    assert hr.json()['status'] == WorkbenchItemStatus.PENDING_WRITEBACK.value

    wb = await authenticated_client.post(
        f'/api/stores/{store.id}/main-3-4/items/{ITEM_3}/writeback',
        json={},
    )
    assert wb.status_code == 200
    wb_body = wb.json()
    assert wb_body['gate_resolution'] == GateResolution.HUMAN_REQUIRED.value
    assert (
        wb_body['gate']['code']
        == WritebackGateCode.UNVERIFIED_WRITEBACK_ROUTE.value
    )
    assert (
        wb_body['item']['status'] == WorkbenchItemStatus.PENDING_WRITEBACK.value
    )
