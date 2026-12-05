"""End-to-end wiring tests for pure-AI borrowed-source slot completion."""

from __future__ import annotations

import json
from pathlib import Path

from PIL import Image
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.main_3_4 import orchestrator
from app.main_3_4.ai_orchestration import generate_candidates_with_ai
from app.main_3_4.orchestrator import (
    OrchestrationError,
    OrchestrationFailureReason,
)
from app.main_3_4.review import (
    AIReviewVerdict as AV,
    VisionCheckItem,
    VisionReviewOutcome,
)
from app.main_3_4.state import WorkbenchItemStatus
from app.models.main_3_4 import Main34Candidate
from app.routers import main_3_4_batch
from tests.unit.test_main_3_4_batch import (
    multi_conn_env as multi_conn_env,
    stub_full_image_ai as stub_full_image_ai,
)
from tests.unit.test_main_3_4_wiring_helpers import (
    CDN_BASE,
    ITEM_1,
    ITEM_2,
    FakeFetcher,
    FakeReviewer,
    FakeSyncDriver,
    dep_overrides,
    isolate_env_and_network as isolate_env_and_network,
    make_square_png,
    mk_item,
    mk_store,
    ws_dir as ws_dir,
)

pytestmark = pytest.mark.unit


async def test_orchestrator_records_borrowed_source_index_for_both_ai_aspects(
    async_db_session: AsyncSession, tmp_path: Path, stub_full_image_ai
):
    store = await mk_store(async_db_session, name='acme-borrow-orch')
    urls = [f'{CDN_BASE}/bsrc_{i}.png' for i in range(1, 4)]
    colors = [(220, 40, 40), (40, 190, 60), (40, 80, 220)]
    item = await mk_item(
        async_db_session,
        store.id,
        item_id=ITEM_1,
        status=WorkbenchItemStatus.MISSING_3_4.value,
        source_images=urls,
    )
    fetcher = FakeFetcher({
        u: make_square_png(800, c, f'B{i}')
        for i, (u, c) in enumerate(zip(urls, colors, strict=True), start=1)
    })

    # A 3:4 slot 5 borrows source slot 2 (0-based source_index=1).
    res = await orchestrator.generate_candidates_for_item(
        async_db_session,
        store.id,
        ITEM_1,
        fetcher=fetcher,
        output_dir=tmp_path / 'portrait',
        target_slots=[5],
        borrow_source_slot=2,
    )
    assert fetcher.called_urls == [urls[1]]
    assert len(res.candidates) == 1
    cand = res.candidates[0]
    assert cand.slot_index == 5
    assert cand.source_index == 1
    assert cand.source_url == urls[1]
    assert cand.filename == f'1_{ITEM_1}_5_ai.jpg'
    assert (cand.width, cand.height) == (1440, 1920)
    with Image.open(cand.image_path) as im:
        assert im.size == (1440, 1920)
        rgb = im.getpixel((720, 960))
        assert all(abs(rgb[k] - colors[1][k]) <= 6 for k in range(3))

    db_row = (
        await async_db_session.scalars(
            select(Main34Candidate).where(
                Main34Candidate.workbench_item_id == item.id
            )
        )
    ).one()
    assert db_row.slot_index == 5
    assert json.loads(db_row.reference_images) == [urls[1]]

    # A 1:1 slot 4 borrows source slot 1 (0-based source_index=0).
    item.status = WorkbenchItemStatus.PENDING_HUMAN_REVIEW.value
    await async_db_session.commit()
    fetcher.called_urls.clear()

    ai_wrapped = await generate_candidates_with_ai(
        async_db_session,
        store.id,
        ITEM_1,
        fetcher=fetcher,
        output_dir=tmp_path / 'square',
        target_slots=[4],
        borrow_source_slot=1,
        resume_missing_slots=True,
        target_aspect='1:1',
    )
    assert fetcher.called_urls == [urls[0]]
    assert len(ai_wrapped.result.candidates) == 1
    ai_cand = ai_wrapped.result.candidates[0]
    assert ai_cand.slot_index == 4
    assert ai_cand.source_index == 0
    assert ai_cand.source_url == urls[0]
    assert ai_cand.filename == f'1_{ITEM_1}_4_1x1_ai.jpg'
    assert (ai_cand.width, ai_cand.height) == (1440, 1440)
    with Image.open(ai_cand.image_path) as im:
        assert im.size == (1440, 1440)
        rgb = im.getpixel((720, 720))
        assert all(abs(rgb[k] - colors[0][k]) <= 6 for k in range(3))
    square_row = await async_db_session.get(
        Main34Candidate, ai_cand.candidate_id
    )
    assert square_row.slot_index == 4
    assert square_row.target_aspect == '1:1'
    assert square_row.generation_method == 'ai'
    assert json.loads(square_row.reference_images) == [urls[0]]

    # Failure on borrowed slot reports actual source_index, never slot - 1.
    await mk_item(
        async_db_session,
        store.id,
        item_id=ITEM_2,
        status=WorkbenchItemStatus.MISSING_3_4.value,
        source_images=urls,
    )
    bad_fetcher = FakeFetcher({urls[1]: RuntimeError('cdn down')})
    with pytest.raises(OrchestrationError) as exc_info:
        await orchestrator.generate_candidates_for_item(
            async_db_session,
            store.id,
            ITEM_2,
            fetcher=bad_fetcher,
            output_dir=tmp_path / 'fail',
            target_slots=[5],
            borrow_source_slot=2,
        )
    assert exc_info.value.reason is OrchestrationFailureReason.NO_USABLE_IMAGES
    assert exc_info.value.failed_slots[0].slot_index == 5
    assert exc_info.value.failed_slots[0].source_index == 1
    assert 'slot 5 (source[1])' in str(exc_info.value)


async def test_single_item_routes_borrow_auto_retry_review_and_writeback_plan(
    authenticated_client,
    async_db_session: AsyncSession,
    ws_dir,
    stub_full_image_ai,
):
    store = await mk_store(async_db_session, name='acme-borrow-routes')
    urls = [f'{CDN_BASE}/rt_{i}.png' for i in range(1, 5)]
    await mk_item(
        async_db_session,
        store.id,
        item_id=ITEM_1,
        status=WorkbenchItemStatus.MISSING_3_4.value,
        source_images=urls,
    )
    fetcher = FakeFetcher({
        u: make_square_png(600, label=f'R{i}')
        for i, u in enumerate(urls, start=1)
    })
    pass_out = VisionReviewOutcome(
        verdict=AV.PASS,
        checks=(VisionCheckItem(key='subject_intact', passed=True),),
    )
    reject_out = VisionReviewOutcome(
        verdict=AV.REJECT, reasons=('border seam',)
    )
    # 4 initial passes, then slot 5 rejects once -> auto-retry -> passes,
    # then 1 more pass after manual borrow switch on /retry.
    reviewer = FakeReviewer([pass_out] * 4 + [reject_out] + [pass_out] * 2)
    base = f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}'

    with dep_overrides(
        get_source_fetcher=lambda: fetcher,
        get_vision_reviewer=lambda: reviewer,
    ):
        # Default generate produces only 1..4; slot 5 stays no_source.
        g1 = await authenticated_client.post(f'{base}/generate')
        assert g1.status_code == 200
        assert [c['slot_index'] for c in g1.json()['candidates']] == [
            1,
            2,
            3,
            4,
        ]
        assert g1.json()['slot_states'][4]['state'] == 'no_source'
        assert {
            (c['width'], c['height'], c['generation_method'])
            for c in g1.json()['candidates']
        } == {(1440, 1920, 'ai')}

        ar1 = await authenticated_client.post(f'{base}/ai-review', json={})
        assert ar1.status_code == 200
        assert (
            ar1.json()['item']['status']
            == WorkbenchItemStatus.PENDING_HUMAN_REVIEW.value
        )

        # Invalid borrow requests return 400 without mutating status.
        bad_no_slots = await authenticated_client.post(
            f'{base}/generate', json={'borrow_source_slot': 1}
        )
        assert bad_no_slots.status_code == 400
        assert 'explicit target slots' in bad_no_slots.json()['detail']

        bad_own_src = await authenticated_client.post(
            f'{base}/generate',
            json={'slot_indices': [2], 'borrow_source_slot': 1},
        )
        assert bad_own_src.status_code == 400
        assert 'already has its own source' in bad_own_src.json()['detail']

        bad_no_borrow = await authenticated_client.post(
            f'{base}/generate', json={'slot_indices': [5]}
        )
        assert bad_no_borrow.status_code == 400
        assert 'no corresponding 1:1 source' in bad_no_borrow.json()['detail']

        # Explicitly generate slot 5 borrowing source slot 2.
        fetcher.called_urls.clear()
        g5 = await authenticated_client.post(
            f'{base}/generate',
            json={'slot_indices': [5], 'borrow_source_slot': 2},
        )
        assert g5.status_code == 200, g5.text
        assert fetcher.called_urls == [urls[1]]
        b5 = g5.json()
        assert b5['slot_states'][4]['state'] == 'candidate'
        assert b5['slot_states'][4]['source_image_url'] == urls[1]
        assert b5['slot_states'][4]['candidate']['reference_images'] == [
            urls[1]
        ]

        # AI review rejects slot 5 -> auto-retry re-fetches borrowed urls[1].
        fetcher.called_urls.clear()
        ar_rej = await authenticated_client.post(
            f'{base}/ai-review', json={'auto_retry': True}
        )
        assert ar_rej.status_code == 200
        assert ar_rej.json()['auto_retried'] is True
        assert fetcher.called_urls == [urls[1]]
        c5_retry = next(
            c
            for c in ar_rej.json()['item']['candidates']
            if c['slot_index'] == 5
        )
        assert c5_retry['retry_count'] == 1
        assert c5_retry['reference_images'] == [urls[1]]

        ar_ok = await authenticated_client.post(
            f'{base}/ai-review', json={'auto_retry': True}
        )
        assert ar_ok.status_code == 200
        assert (
            ar_ok.json()['item']['status']
            == WorkbenchItemStatus.PENDING_HUMAN_REVIEW.value
        )

        # Approving slots 1..4 stays pending_human_review until #5 is approved.
        cands_by_slot = {
            c['slot_index']: c for c in ar_ok.json()['item']['candidates']
        }
        hr_partial = await authenticated_client.post(
            f'{base}/human-review',
            json={
                'decision': 'approve',
                'candidate_ids': [
                    cands_by_slot[i]['candidate_id'] for i in (1, 2, 3, 4)
                ],
            },
        )
        assert hr_partial.status_code == 200
        assert (
            hr_partial.json()['status']
            == WorkbenchItemStatus.PENDING_HUMAN_REVIEW.value
        )
        assert '#5' in (hr_partial.json()['last_error'] or '')

        # The row menu sends only the target; the API inherits the saved reference.
        unchanged = hr_partial.json()['slot_states'][:4]
        fetcher.called_urls.clear()
        redo = await authenticated_client.post(
            f'{base}/retry', json={'slot_indices': [5]}
        )
        assert redo.status_code == 200, redo.text
        redone = redo.json()
        assert redone['source_images'] == urls
        assert redone['slot_states'][:4] == unchanged
        new_cand = redone['slot_states'][4]['candidate']
        assert new_cand['candidate_id'] != c5_retry['candidate_id']
        assert new_cand['reference_images'] == [urls[1]]
        assert fetcher.called_urls == [urls[1]]
        reviewed = await authenticated_client.post(
            f'{base}/ai-review', json={'slot_indices': [5], 'auto_retry': False}
        )
        assert reviewed.status_code == 200, reviewed.text
        assert [r['slot_index'] for r in reviewed.json()['reviews']] == [5]
        assert reviewed.json()['item']['slot_states'][:4] == unchanged

        # Manual /retry can switch slot 5's borrowed source to slot 3.
        fetcher.called_urls.clear()
        ret5 = await authenticated_client.post(
            f'{base}/retry',
            json={'slot_indices': [5], 'borrow_source_slot': 3},
        )
        assert ret5.status_code == 200, ret5.text
        assert fetcher.called_urls == [urls[2]]
        c5_switched = next(
            c for c in ret5.json()['candidates'] if c['slot_index'] == 5
        )
        assert c5_switched['reference_images'] == [urls[2]]

        await authenticated_client.post(f'{base}/ai-review', json={})
        hr_final = await authenticated_client.post(
            f'{base}/human-review',
            json={
                'decision': 'approve',
                'candidate_ids': [c5_switched['candidate_id']],
            },
        )
        assert hr_final.status_code == 200
        assert (
            hr_final.json()['status']
            == WorkbenchItemStatus.PENDING_WRITEBACK.value
        )

    plan = (await authenticated_client.get(f'{base}/writeback-plan')).json()
    assert plan['ready'] is True
    assert [s['slot_index'] for s in plan['slots']] == [1, 2, 3, 4, 5]
    assert plan['slots'][4]['source_index'] == 2
    assert plan['slots'][4]['source_image_url'] == urls[2]

    wb = (await authenticated_client.post(f'{base}/writeback', json={})).json()
    assert wb['manual_slots'][4]['slot_index'] == 5
    assert wb['manual_slots'][4]['source_index'] == 3
    assert wb['manual_slots'][4]['source_image_url'] == urls[2]


@pytest.mark.parametrize('target_verdict', [AV.PASS, AV.REJECT])
async def test_scoped_review_does_not_regenerate_a_previously_rejected_sibling(
    authenticated_client,
    async_db_session,
    ws_dir,
    target_verdict,
    stub_full_image_ai,
):
    store = await mk_store(async_db_session)
    urls = [f'{CDN_BASE}/scope-{n}.png' for n in (1, 2)]
    await mk_item(
        async_db_session, store.id, item_id=ITEM_1, source_images=urls
    )
    fetcher = FakeFetcher(dict.fromkeys(urls, make_square_png()))
    reviewer = FakeReviewer([
        VisionReviewOutcome(verdict=AV.REJECT, reasons=('slot one',)),
        VisionReviewOutcome(verdict=target_verdict),
    ])
    base = f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}'
    with dep_overrides(
        get_source_fetcher=lambda: fetcher, get_vision_reviewer=lambda: reviewer
    ):
        generated = await authenticated_client.post(f'{base}/generate')
        assert generated.status_code == 200, generated.text
        first = await authenticated_client.post(
            f'{base}/ai-review', json={'slot_indices': [1], 'auto_retry': False}
        )
        assert first.status_code == 200, first.text
        old_sibling = first.json()['item']['slot_states'][0]
        assert old_sibling['candidate']['ai_review']['verdict'] == 'reject'
        redone = await authenticated_client.post(
            f'{base}/retry', json={'slot_indices': [2]}
        )
        assert redone.status_code == 200, redone.text
        fetcher.called_urls.clear()
        before_calls = len(reviewer.calls)
        result = await authenticated_client.post(
            f'{base}/ai-review', json={'slot_indices': [2], 'auto_retry': True}
        )
    assert result.status_code == 200, result.text
    retried = target_verdict is AV.REJECT
    assert fetcher.called_urls == ([urls[1]] if retried else [])
    assert reviewer.calls[before_calls:] == [
        redone.json()['slot_states'][1]['candidate']['image_path']
    ]
    payload = result.json()
    assert payload['auto_retried'] is retried
    assert [r['slot_index'] for r in payload['reviews']] == [2]
    assert payload['item']['slot_states'][0] == old_sibling
    if not retried:
        assert payload['item']['status'] == 'ai_rejected'


async def test_batch_route_accepts_explicit_borrow_and_rejects_implicit(
    multi_conn_env, ws_dir, stub_full_image_ai
):
    api, db = multi_conn_env
    store = await mk_store(db, name='acme-batch-borrow')
    urls = [f'{CDN_BASE}/bb_{i}.png' for i in range(1, 5)]
    occupied_slots = [
        {
            'slot_index': i,
            'occupied': True,
            'src': f'{CDN_BASE}/qn_{i}.jpg',
            'naturalWidth': 240,
            'naturalHeight': 320,
        }
        for i in range(1, 5)
    ]
    scan_driver = FakeSyncDriver({
        'page_url': 'https://myseller.taobao.test/all_sucai?current=1&pageSize=20',
        'pagination_text': '共 1 件商品',
        'rows': [
            {
                'td_count': 5,
                'td1_text': f'Product {ITEM_1}\nID:{ITEM_1}',
                'td2_images': urls,
                'td3_images': occupied_slots,
                'td3_empty_count': 1,
                'td3_slots': [
                    *occupied_slots,
                    {'slot_index': 5, 'occupied': False},
                ],
                'td4_text': '发布',
            }
        ],
    })
    fetcher = FakeFetcher({u: make_square_png(600, label='BB') for u in urls})
    reviewer = FakeReviewer(
        VisionReviewOutcome(
            verdict=AV.PASS,
            checks=(VisionCheckItem(key='subject_intact', passed=True),),
        )
    )
    base = f'/api/stores/{store.id}/main-3-4'

    with dep_overrides(
        get_scan_driver=lambda: scan_driver,
        get_source_fetcher=lambda: fetcher,
        get_vision_reviewer=lambda: reviewer,
    ):
        scan = await api.post(f'{base}/scan', json={})
        assert scan.status_code == 200
        item_row = scan.json()['items'][0]
        assert item_row['slot_states'][4]['state'] == 'no_source'

        # Batch without slot_indices refuses borrow_source_slot before enqueue.
        bad = await api.post(
            f'{base}/batch-jobs',
            json={'item_ids': [item_row['id']], 'borrow_source_slot': 1},
        )
        assert bad.status_code == 400
        assert 'explicit target slots' in bad.json()['detail']

        fetcher.called_urls.clear()
        created = await api.post(
            f'{base}/batch-jobs',
            json={
                'item_ids': [item_row['id']],
                'slot_indices': [5],
                'borrow_source_slot': 1,
            },
        )
        assert created.status_code == 202, created.text
        snap = created.json()
        assert snap['slots_total'] == 1
        job_id = snap['job_id']
        manager = main_3_4_batch.get_batch_manager(api._transport.app)
        await manager.tasks[job_id]

    done = (await api.get(f'{base}/batch-jobs/{job_id}')).json()
    assert done['status'] == 'completed'
    assert done['succeeded'] == 1
    assert done['slots_completed'] == 1
    assert fetcher.called_urls == [urls[0]]

    listed = (await api.get(f'{base}/items')).json()['items'][0]
    slot5 = listed['slot_states'][4]
    assert slot5['state'] == 'candidate'
    assert slot5['source_image_url'] == urls[0]
    assert slot5['candidate']['reference_images'] == [urls[0]]
    assert (slot5['candidate']['width'], slot5['candidate']['height']) == (
        1440,
        1920,
    )
