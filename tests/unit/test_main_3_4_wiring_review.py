"""Offline wiring unit tests for AI review, auto-retry, and gates."""

from __future__ import annotations

import inspect
import io
from pathlib import Path

from PIL import Image, ImageDraw
import pytest
from sqlalchemy import select

from app import vision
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


@pytest.fixture(autouse=True)
def _stub_pure_ai_generation(monkeypatch):
    async def _stub_brief(*_args, **_kwargs) -> str:
        return (
            'Recompose the product photo into a full-bleed 3:4 main image '
            'while keeping the product and all existing copy intact.'
        )

    async def _stub_gen(**kwargs) -> bytes:
        aspect = kwargs.get('aspect_ratio', '3:4')
        w, h = (1024, 1024) if aspect == '1:1' else (1086, 1448)
        img = Image.new('RGB', (w, h), (242, 238, 232))
        draw = ImageDraw.Draw(img)
        draw.rectangle([w // 5, h // 5, 4 * w // 5, 4 * h // 5], fill=(45, 110, 190))
        draw.rectangle([w // 4, 4 * h // 5 + 20, 3 * w // 4, h - 40], fill=(220, 90, 60))
        buf = io.BytesIO()
        img.save(buf, format='JPEG')
        return buf.getvalue()

    monkeypatch.setattr(
        'app.main_3_4.ai_generator.write_auto_brief', _stub_brief
    )
    monkeypatch.setattr(vision, 'generate_image', _stub_gen)


@pytest.mark.parametrize('review_body', [{}, {'auto_retry': True}])
async def test_ai_reject_auto_retry_regenerates_twice_then_parks(
    authenticated_client, async_db_session, ws_dir, review_body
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
            json=review_body,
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
            json=review_body,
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
            json=review_body,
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
        sig = inspect.signature(orchestrator.generate_candidates_for_item)
        supported = {k: v for k, v in kwargs.items() if k in sig.parameters}
        return await orchestrator.generate_candidates_for_item(
            db, store_id, item_id, **supported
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

    # http(s) base URLs construct MagpieVisionReviewer; non-http(s) falls back to None.
    monkeypatch.setenv('MAGPIE_BASE_URL', 'http://127.0.0.1:34251')
    assert isinstance(r_m34.get_vision_reviewer(), MagpieVisionReviewer)
    monkeypatch.setenv('MAGPIE_BASE_URL', 'ftp://insecure.test')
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
        == WritebackGateCode.SESSION_UNAVAILABLE.value
    )
    assert (
        wb_body['item']['status'] == WorkbenchItemStatus.PENDING_WRITEBACK.value
    )


async def test_retry_endpoint_regenerates_candidates_and_reverts_typed_failures(
    authenticated_client, async_db_session, ws_dir
):
    """POST /retry actually runs orchestrator + fetcher and reverts typed failures."""
    store = await mk_store(async_db_session, name='acme-retry')
    url = f'{CDN_BASE}/retry_src.png'
    item = await mk_item(
        async_db_session,
        store.id,
        item_id=ITEM_1,
        status=WorkbenchItemStatus.MISSING_3_4.value,
        source_images=[url],
    )
    bad_path = ws_dir / 'main_3_4' / 'old_bad.png'
    bad_path.write_bytes(make_square_png(600, label='OLD'))
    att = await authenticated_client.post(
        f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/candidates',
        json={'image_path': str(bad_path)},
    )
    assert att.status_code == 200
    old_cand_id = att.json()['latest_candidate']['candidate_id']

    # Move item to ai_rejected via deterministic review failure on 1:1 image.
    rev = await authenticated_client.post(
        f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/ai-review',
        json={'auto_retry': False},
    )
    assert rev.status_code == 200
    assert rev.json()['item']['status'] == WorkbenchItemStatus.AI_REJECTED.value

    # 1. Typed failure on /retry reverts to ai_rejected with last_error, HTTP 200.
    bad_fetcher = FakeFetcher({url: RuntimeError('upstream 502')})
    with dep_overrides(get_source_fetcher=lambda: bad_fetcher):
        fail_ai = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/retry',
            json={'automatic': True},
        )
    assert fail_ai.status_code == 200
    fail_body = fail_ai.json()
    assert fail_body['status'] == WorkbenchItemStatus.AI_REJECTED.value
    assert fail_body['auto_retry_count'] == 1
    assert 'no_usable_images' in (fail_body['last_error'] or '')
    assert fail_body['latest_candidate']['candidate_id'] == old_cand_id

    # 2. Successful /retry from ai_rejected fetches & generates 1086x1448 candidate (never upscaled).
    good_fetcher = FakeFetcher({url: make_square_png(800, label='RETRY1')})
    with dep_overrides(get_source_fetcher=lambda: good_fetcher):
        ok_ai = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/retry',
            json={},
        )
    assert ok_ai.status_code == 200
    ok_body = ok_ai.json()
    assert ok_body['status'] == WorkbenchItemStatus.AI_REVIEWING.value
    assert ok_body['last_error'] is None
    assert good_fetcher.called_urls == [url]
    new_cand = ok_body['latest_candidate']
    assert new_cand['candidate_id'] != old_cand_id
    with Image.open(Path(new_cand['image_path'])) as im:
        assert im.size == (1086, 1448)

    # 3. Pass AI review -> human reject -> typed failure on /retry stays human_rejected.
    pass_rev = FakeReviewer(
        VisionReviewOutcome(
            verdict=AV.PASS,
            checks=(VisionCheckItem(key='subject_intact', passed=True),),
        )
    )
    with dep_overrides(get_vision_reviewer=lambda: pass_rev):
        ar = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/ai-review',
            json={},
        )
    assert ar.status_code == 200
    assert (
        ar.json()['item']['status']
        == WorkbenchItemStatus.PENDING_HUMAN_REVIEW.value
    )
    hr = await authenticated_client.post(
        f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/human-review',
        json={'decision': 'reject', 'note': 'background dark'},
    )
    assert hr.status_code == 200
    assert hr.json()['status'] == WorkbenchItemStatus.HUMAN_REJECTED.value

    with dep_overrides(get_source_fetcher=lambda: bad_fetcher):
        fail_hr = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/retry',
            json={},
        )
    assert fail_hr.status_code == 200
    assert fail_hr.json()['status'] == WorkbenchItemStatus.HUMAN_REJECTED.value
    assert 'no_usable_images' in (fail_hr.json()['last_error'] or '')

    # 4. Successful /retry from human_rejected produces another new candidate.
    with dep_overrides(get_source_fetcher=lambda: good_fetcher):
        ok_hr = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/retry',
            json={},
        )
    assert ok_hr.status_code == 200
    assert ok_hr.json()['status'] == WorkbenchItemStatus.AI_REVIEWING.value
    assert (
        ok_hr.json()['latest_candidate']['candidate_id']
        != new_cand['candidate_id']
    )
    await async_db_session.refresh(item)
    assert item.status == WorkbenchItemStatus.AI_REVIEWING.value


async def test_full_generate_ai_review_auto_retry_park_and_manual_recovery_loop(
    authenticated_client, async_db_session, ws_dir
):
    """Full loop: generate -> reject x2 (auto-retry orchestrates) -> reject #3 parks -> manual retry recovers."""
    store = await mk_store(async_db_session, name='acme-loop')
    url = f'{CDN_BASE}/loop.png'
    await mk_item(
        async_db_session,
        store.id,
        item_id=ITEM_2,
        status=WorkbenchItemStatus.MISSING_3_4.value,
        source_images=[url],
    )
    fetcher = FakeFetcher({url: make_square_png(600, label='LOOP')})
    reviewer = FakeReviewer([
        VisionReviewOutcome(verdict=AV.REJECT, reasons=('garbled text 1',)),
        VisionReviewOutcome(verdict=AV.REJECT, reasons=('garbled text 2',)),
        VisionReviewOutcome(verdict=AV.REJECT, reasons=('garbled text 3',)),
        VisionReviewOutcome(
            verdict=AV.PASS,
            checks=(VisionCheckItem(key='subject_intact', passed=True),),
        ),
    ])
    orch_calls: list[dict] = []

    async def _spy_orchestrate(db, store_id, item_id, **kwargs):
        orch_calls.append({'store_id': store_id, 'item_id': item_id, **kwargs})
        sig = inspect.signature(orchestrator.generate_candidates_for_item)
        supported = {k: v for k, v in kwargs.items() if k in sig.parameters}
        return await orchestrator.generate_candidates_for_item(
            db, store_id, item_id, **supported
        )

    with dep_overrides(
        get_source_fetcher=lambda: fetcher,
        get_vision_reviewer=lambda: reviewer,
        get_candidate_generator=lambda: _spy_orchestrate,
    ):
        # Initial generation -> ai_reviewing (orchestrator call #1)
        gen = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_2}/generate'
        )
        assert gen.status_code == 200
        assert gen.json()['status'] == WorkbenchItemStatus.AI_REVIEWING.value
        cand0 = gen.json()['latest_candidate']['candidate_id']

        # Rejection 1 -> auto-retry 1 regenerates (orchestrator call #2) -> ai_reviewing
        r1 = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_2}/ai-review',
            json={'auto_retry': True},
        )
        assert r1.status_code == 200 and r1.json()['auto_retried'] is True
        assert r1.json()['parked'] is False
        assert r1.json()['item']['auto_retry_count'] == 1
        assert (
            r1.json()['item']['status']
            == WorkbenchItemStatus.AI_REVIEWING.value
        )
        cand1 = r1.json()['item']['latest_candidate']['candidate_id']
        assert cand1 != cand0

        # Rejection 2 -> auto-retry 2 regenerates (orchestrator call #3) -> ai_reviewing
        r2 = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_2}/ai-review',
            json={'auto_retry': True},
        )
        assert r2.status_code == 200 and r2.json()['auto_retried'] is True
        assert r2.json()['parked'] is False
        assert r2.json()['item']['auto_retry_count'] == 2
        assert (
            r2.json()['item']['status']
            == WorkbenchItemStatus.AI_REVIEWING.value
        )
        cand2 = r2.json()['item']['latest_candidate']['candidate_id']
        assert cand2 != cand1

        # Rejection 3 -> no orchestrator call; parked at ai_rejected
        r3 = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_2}/ai-review',
            json={'auto_retry': True},
        )
        assert r3.status_code == 200
        b3 = r3.json()
        assert b3['auto_retried'] is False
        assert b3['parked'] is True
        assert b3['item']['status'] == WorkbenchItemStatus.AI_REJECTED.value
        assert b3['item']['auto_retry_count'] == 2
        assert b3['item']['last_error'] == 'garbled text 3'
        assert len(orch_calls) == 3

        # Manual retry from parked ai_rejected -> orchestrator call #4 -> AI pass
        manual = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_2}/retry',
            json={'automatic': False},
        )
        assert manual.status_code == 200
        assert manual.json()['status'] == WorkbenchItemStatus.AI_REVIEWING.value
        cand3 = manual.json()['latest_candidate']['candidate_id']
        assert cand3 != cand2
        assert len(orch_calls) == 4
        assert orch_calls[3]['allow_retry'] is True
        assert orch_calls[3]['automatic'] is False

        r4 = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_2}/ai-review',
            json={'auto_retry': True},
        )
        assert r4.status_code == 200
        assert (
            r4.json()['item']['status']
            == WorkbenchItemStatus.PENDING_HUMAN_REVIEW.value
        )
        assert r4.json()['review']['verdict'] == AV.PASS.value

    cands = list(
        (
            await async_db_session.scalars(
                select(Main34Candidate).where(Main34Candidate.item_id == ITEM_2)
            )
        ).all()
    )
    assert len(cands) == 4
    assert len(fetcher.called_urls) == 4


async def test_generate_followed_by_auto_retry_ai_review_when_reviewer_none(
    authenticated_client, async_db_session, ws_dir
):
    """When reviewer is None, generate -> ai-review(auto_retry=True) stops honestly at pending_human_review."""
    store = await mk_store(async_db_session, name='acme-norev')
    url = f'{CDN_BASE}/norev.png'
    await mk_item(
        async_db_session,
        store.id,
        item_id=ITEM_3,
        status=WorkbenchItemStatus.MISSING_3_4.value,
        source_images=[url],
    )
    fetcher = FakeFetcher({url: make_square_png(600, label='NR')})
    with dep_overrides(
        get_source_fetcher=lambda: fetcher,
        get_vision_reviewer=lambda: None,
    ):
        gen = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_3}/generate'
        )
        assert gen.status_code == 200
        assert gen.json()['status'] == WorkbenchItemStatus.AI_REVIEWING.value

        rev = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_3}/ai-review',
            json={'auto_retry': True},
        )
    assert rev.status_code == 200
    body = rev.json()
    assert body['auto_retried'] is False
    assert body['parked'] is False
    assert body['review']['verdict'] == AV.NEEDS_HUMAN.value
    assert 'vision_reviewer_unavailable' in body['review']['reasons']
    assert (
        body['item']['status'] == WorkbenchItemStatus.PENDING_HUMAN_REVIEW.value
    )
