"""Unit tests for empty-slot-only generation, pure-AI slot retry, and ledger resumability."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.main_3_4.ai_orchestration import generate_candidates_with_ai
from app.main_3_4.orchestrator import OrchestrationResult, ProducedCandidate
from app.main_3_4.review import (
    AIReviewVerdict as AV,
    VisionCheckItem,
    VisionReviewOutcome,
)
from app.main_3_4.state import WorkbenchItemStatus
from app.models.main_3_4 import Main34Candidate
from tests.unit.test_main_3_4_wiring_helpers import (
    CDN_BASE,
    ITEM_1,
    ITEM_2,
    ITEM_3,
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


def _make_slots_payload(
    item_id: str,
    sources: list[str],
    filled_slots: dict[int, str],
) -> dict:
    td3_slots = []
    td3_images = []
    for idx in range(1, 6):
        if idx in filled_slots:
            td3_slots.append({
                'slot_index': idx,
                'occupied': True,
                'src': filled_slots[idx],
                'naturalWidth': 240,
                'naturalHeight': 320,
            })
            td3_images.append({
                'src': filled_slots[idx],
                'naturalWidth': 240,
                'naturalHeight': 320,
                'slot_index': idx,
            })
        else:
            td3_slots.append({
                'slot_index': idx,
                'occupied': False,
                'src': None,
                'naturalWidth': None,
                'naturalHeight': None,
            })
    return {
        'page_url': 'https://myseller.taobao.test/all_sucai?current=1&pageSize=20',
        'pagination_text': '共 1 件商品',
        'rows': [
            {
                'td_count': 5,
                'td1_text': f'Product {item_id}\nID:{item_id}',
                'td2_images': sources,
                'td3_images': td3_images,
                'td3_empty_count': 5 - len(filled_slots),
                'td3_slots': td3_slots,
                'td4_text': '发布',
            }
        ],
    }


async def _stub_brief(*_args, **_kwargs) -> str:
    return (
        'Recompose the product photo into a full-bleed 3:4 main image '
        'while keeping the product and all existing copy intact.'
    )


async def _stub_ai_generate(**kwargs) -> bytes:
    center_color = (30, 110, 200)
    ref_images = kwargs.get('reference_images') or []
    task_dir = kwargs.get('task_dir')
    if ref_images and task_dir:
        ref_path = Path(task_dir) / ref_images[0]
        with Image.open(ref_path) as ref_im:
            center_color = ref_im.convert('RGB').getpixel((
                ref_im.width // 2,
                ref_im.height // 2,
            ))
    aspect = kwargs.get('aspect_ratio', '3:4')
    width, height = (1024, 1024) if aspect == '1:1' else (1086, 1448)
    img = Image.new('RGB', (width, height), (248, 248, 248))
    draw = ImageDraw.Draw(img)
    draw.rectangle(
        [width // 5, height // 5, 4 * width // 5, 4 * height // 5],
        fill=center_color,
    )
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    return buf.getvalue()


def _path_is_file(raw_path: str) -> bool:
    return Path(raw_path).is_file()


def _make_ai_candidate_generator():
    async def _generate(
        db: AsyncSession,
        store_id: str,
        item_id: str,
        **kwargs: Any,
    ) -> OrchestrationResult:
        wrapped = await generate_candidates_with_ai(
            db,
            store_id,
            item_id,
            ai_generate_fn=_stub_ai_generate,
            brief_fn=_stub_brief,
            **kwargs,
        )
        assert isinstance(wrapped.result, OrchestrationResult)
        assert all(
            isinstance(cand, ProducedCandidate)
            for cand in wrapped.result.candidates
        )
        return wrapped.result

    return _generate


async def test_manual_slot_retry_preserves_pure_ai_and_increments_auto_retry(
    authenticated_client, async_db_session: AsyncSession, ws_dir
):
    """Pure-AI slot retry preserves method/mode, rejects extend/outpaint, and caps auto-retry."""
    store = await mk_store(async_db_session, name='acme-slot-retry')
    urls = [f'{CDN_BASE}/sr_{i}.png' for i in range(1, 3)]
    await mk_item(
        async_db_session,
        store.id,
        item_id=ITEM_1,
        status=WorkbenchItemStatus.MISSING_3_4.value,
        source_images=urls,
    )
    fetcher = FakeFetcher({
        u: make_square_png(600, label=f'SR{i}')
        for i, u in enumerate(urls, start=1)
    })
    pass_out = VisionReviewOutcome(
        verdict=AV.PASS,
        checks=(VisionCheckItem(key='subject_intact', passed=True),),
    )
    reject_out = VisionReviewOutcome(
        verdict=AV.REJECT, reasons=('border distortion',)
    )
    reviewer = FakeReviewer([
        pass_out,
        pass_out,
        reject_out,
        pass_out,
    ])
    base = f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}'

    with dep_overrides(
        get_candidate_generator=_make_ai_candidate_generator,
        get_source_fetcher=lambda: fetcher,
        get_vision_reviewer=lambda: reviewer,
    ):
        gen = await authenticated_client.post(f'{base}/generate')
        assert gen.status_code == 200
        initial = {c['slot_index']: c for c in gen.json()['candidates']}
        for slot in (1, 2):
            assert (
                Path(initial[slot]['image_path']).name
                == f'1_{ITEM_1}_{slot}_ai.jpg'
            )
            assert initial[slot]['generation_method'] == 'ai'
            note = json.loads(initial[slot]['generation_note'])
            assert note['generation_method'] == 'ai'
            assert note['ai_mode'] == 'full_image'
            assert note['prompt_style'] == 'auto'

        rev1 = await authenticated_client.post(f'{base}/ai-review', json={})
        assert rev1.status_code == 200
        assert (
            rev1.json()['item']['status']
            == WorkbenchItemStatus.PENDING_HUMAN_REVIEW.value
        )

        await authenticated_client.post(
            f'{base}/human-review',
            json={
                'decision': 'reject',
                'candidate_ids': [initial[2]['candidate_id']],
                'note': 'redo slot 2',
            },
        )
        for bad_payload in (
            {'slot_indices': [2], 'generation_method': 'extend'},
            {'slot_indices': [2], 'ai_modes': {'2': 'outpaint'}},
        ):
            bad = await authenticated_client.post(
                f'{base}/retry', json=bad_payload
            )
            assert bad.status_code == 422

        fetcher.called_urls.clear()
        manual_ret = await authenticated_client.post(
            f'{base}/retry',
            json={'slot_indices': [2], 'ai_model': 'gptfree-pool/gpt-image-2.6-flare'},
        )
        assert manual_ret.status_code == 200
        assert fetcher.called_urls == [urls[1]]
        after_manual = {
            c['slot_index']: c for c in manual_ret.json()['candidates']
        }
        assert after_manual[1]['candidate_id'] == initial[1]['candidate_id']
        assert after_manual[2]['candidate_id'] != initial[2]['candidate_id']
        assert after_manual[2]['generation_method'] == 'ai'
        assert after_manual[2]['model'] == 'gptfree-pool/gpt-image-2.6-flare'
        assert (
            Path(after_manual[2]['image_path']).name
            == f'1_{ITEM_1}_2_ai.jpg'
        )
        assert after_manual[2]['image_path'] != initial[2]['image_path']
        assert _path_is_file(initial[2]['image_path'])
        assert _path_is_file(after_manual[2]['image_path'])
        manual_note = json.loads(after_manual[2]['generation_note'])
        assert manual_note['generation_method'] == 'ai'
        assert manual_note['ai_mode'] == 'full_image'

        # Reject slot 2 in AI review with auto_retry=False, then test /retry automatic=True.
        rev2 = await authenticated_client.post(
            f'{base}/ai-review', json={'auto_retry': False}
        )
        assert rev2.status_code == 200
        assert (
            rev2.json()['item']['status']
            == WorkbenchItemStatus.AI_REJECTED.value
        )

        auto_ret = await authenticated_client.post(
            f'{base}/retry', json={'slot_indices': [2], 'automatic': True}
        )
        assert auto_ret.status_code == 200
        assert auto_ret.json()['auto_retry_count'] == 1
        after_auto = {
            c['slot_index']: c for c in auto_ret.json()['candidates']
        }
        assert after_auto[2]['retry_count'] == 1
        assert after_auto[2]['generation_method'] == 'ai'
        assert after_auto[2]['model'] == 'gptfree-pool/gpt-image-2.6-flare'
        auto_note = json.loads(after_auto[2]['generation_note'])
        assert auto_note['generation_method'] == 'ai'
        assert auto_note['ai_mode'] == 'full_image'
        assert auto_note['prompt_style'] == 'auto'


async def test_generate_only_fills_empty_qianniu_slots_and_preserves_i_to_i(
    authenticated_client, async_db_session: AsyncSession, ws_dir
):
    """Slots 1 & 2 filled on Qianniu -> generate ONLY slots 3, 4, 5 using source[2..4]."""
    store = await mk_store(async_db_session, name='acme-empty-only')
    urls = [f'{CDN_BASE}/src_{i}.png' for i in range(1, 6)]
    colors = [
        (220, 40, 40),
        (40, 200, 40),
        (40, 60, 220),
        (230, 190, 30),
        (180, 40, 210),
    ]
    scan_driver = FakeSyncDriver([
        _make_slots_payload(
            ITEM_1,
            urls,
            {1: f'{CDN_BASE}/qn_1.jpg', 2: f'{CDN_BASE}/qn_2.jpg'},
        )
    ])
    fetcher = FakeFetcher({
        u: make_square_png(600, c, f'S{i}')
        for i, (u, c) in enumerate(zip(urls, colors, strict=True), start=1)
    })

    with dep_overrides(
        get_scan_driver=lambda: scan_driver,
        get_source_fetcher=lambda: fetcher,
        get_candidate_generator=_make_ai_candidate_generator,
    ):
        scan_resp = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/scan', json={}
        )
        assert scan_resp.status_code == 200
        gen_resp = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/generate'
        )
    assert gen_resp.status_code == 200
    body = gen_resp.json()
    assert body['status'] == WorkbenchItemStatus.AI_REVIEWING.value
    assert fetcher.called_urls == urls[2:]
    assert [c['slot_index'] for c in body['candidates']] == [3, 4, 5]
    assert [s['state'] for s in body['slot_states']] == [
        'filled_on_qianniu',
        'filled_on_qianniu',
        'candidate',
        'candidate',
        'candidate',
    ]

    # Verify i-to-i reference and center pixel parity for slots 3, 4, 5.
    for cand in body['candidates']:
        slot = cand['slot_index']
        assert cand['reference_images'] == [urls[slot - 1]]
        assert Path(cand['image_path']).name == f'1_{ITEM_1}_{slot}_ai.jpg'
        assert cand['generation_method'] == 'ai'
        note = json.loads(cand['generation_note'])
        assert note['generation_method'] == 'ai'
        assert note['ai_mode'] == 'full_image'
        assert note['prompt_style'] == 'auto'
        with Image.open(cand['image_path']) as im:
            assert im.size == (1086, 1448)
            rgb = im.convert('RGB').getpixel((543, 724))
            expected = colors[slot - 1]
            assert all(abs(rgb[k] - expected[k]) <= 6 for k in range(3))


async def test_fewer_sources_than_5_never_pads_missing_slots(
    authenticated_client, async_db_session: AsyncSession, ws_dir
):
    """3 source images with slot 1 filled -> generate only slots 2 and 3; 4 & 5 are no_source."""
    store = await mk_store(async_db_session, name='acme-short')
    urls = [f'{CDN_BASE}/short_{i}.png' for i in range(1, 4)]
    scan_driver = FakeSyncDriver([
        _make_slots_payload(ITEM_2, urls, {1: f'{CDN_BASE}/qn_1.jpg'})
    ])
    fetcher = FakeFetcher({u: make_square_png(600, label='SH') for u in urls})
    with dep_overrides(
        get_scan_driver=lambda: scan_driver,
        get_source_fetcher=lambda: fetcher,
        get_candidate_generator=_make_ai_candidate_generator,
    ):
        await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/scan', json={}
        )
        gen_resp = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_2}/generate'
        )
    assert gen_resp.status_code == 200
    body = gen_resp.json()
    assert fetcher.called_urls == urls[1:]
    assert [c['slot_index'] for c in body['candidates']] == [2, 3]
    assert [Path(c['image_path']).name for c in body['candidates']] == [
        f'1_{ITEM_2}_2_ai.jpg',
        f'1_{ITEM_2}_3_ai.jpg',
    ]
    assert [s['state'] for s in body['slot_states']] == [
        'filled_on_qianniu',
        'candidate',
        'candidate',
        'no_source',
        'no_source',
    ]


async def test_ledger_resume_after_partial_3_slots_and_rescan_preserves_first_3(
    authenticated_client, async_db_session: AsyncSession, ws_dir
):
    """Generate 3 slots -> review -> interrupt -> rescan -> generate again only fills slots 4 & 5."""
    store = await mk_store(async_db_session, name='acme-resume')
    urls = [f'{CDN_BASE}/res_{i}.png' for i in range(1, 6)]
    scan_driver = FakeSyncDriver([
        _make_slots_payload(ITEM_1, urls, {}),
        _make_slots_payload(ITEM_1, urls, {}),
    ])
    partial_fetcher = FakeFetcher({
        urls[0]: make_square_png(600, (200, 50, 50), 'R1'),
        urls[1]: make_square_png(600, (50, 190, 50), 'R2'),
        urls[2]: make_square_png(600, (50, 70, 210), 'R3'),
        urls[3]: RuntimeError('network interrupted on slot 4'),
        urls[4]: RuntimeError('network interrupted on slot 5'),
    })
    reviewer = FakeReviewer([
        VisionReviewOutcome(
            verdict=AV.PASS,
            checks=(VisionCheckItem(key='subject_intact', passed=True),),
        ),
        VisionReviewOutcome(verdict=AV.NEEDS_HUMAN, reasons=('check badge',)),
        VisionReviewOutcome(
            verdict=AV.PASS,
            checks=(VisionCheckItem(key='subject_intact', passed=True),),
        ),
        VisionReviewOutcome(
            verdict=AV.PASS,
            checks=(VisionCheckItem(key='subject_intact', passed=True),),
        ),
        VisionReviewOutcome(
            verdict=AV.PASS,
            checks=(VisionCheckItem(key='subject_intact', passed=True),),
        ),
    ])

    with dep_overrides(
        get_scan_driver=lambda: scan_driver,
        get_source_fetcher=lambda: partial_fetcher,
        get_vision_reviewer=lambda: reviewer,
        get_candidate_generator=_make_ai_candidate_generator,
    ):
        await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/scan', json={}
        )
        g1 = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/generate'
        )
        assert g1.status_code == 200
        assert [c['slot_index'] for c in g1.json()['candidates']] == [1, 2, 3]
        assert [
            Path(c['image_path']).name for c in g1.json()['candidates']
        ] == [f'1_{ITEM_1}_{s}_ai.jpg' for s in (1, 2, 3)]
        first3_ids = {
            c['slot_index']: c['candidate_id'] for c in g1.json()['candidates']
        }

        ar1 = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/ai-review',
            json={},
        )
        assert ar1.status_code == 200
        assert (
            ar1.json()['item']['status']
            == WorkbenchItemStatus.PENDING_HUMAN_REVIEW.value
        )
        assert [r['verdict'] for r in ar1.json()['reviews']] == [
            'pass',
            'needs_human',
            'pass',
        ]

        # Re-scan while in progress: must NOT reset status or wipe first 3 slots.
        rescan = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/scan', json={}
        )
        assert rescan.status_code == 200
        rescanned_item = rescan.json()['items'][0]
        assert (
            rescanned_item['status']
            == WorkbenchItemStatus.PENDING_HUMAN_REVIEW.value
        )
        assert {
            c['slot_index']: c['candidate_id']
            for c in rescanned_item['candidates']
        } == first3_ids

    # Resume generate with working fetcher for all 5 URLs -> ONLY fetches slots 4 & 5.
    full_fetcher = FakeFetcher({
        u: make_square_png(600, label=f'F{i}')
        for i, u in enumerate(urls, start=1)
    })
    with dep_overrides(
        get_source_fetcher=lambda: full_fetcher,
        get_vision_reviewer=lambda: reviewer,
        get_candidate_generator=_make_ai_candidate_generator,
    ):
        g2 = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/generate'
        )
        assert g2.status_code == 200
        assert full_fetcher.called_urls == urls[3:]
        body2 = g2.json()
        assert [c['slot_index'] for c in body2['candidates']] == [1, 2, 3, 4, 5]
        for slot in (1, 2, 3):
            c = next(x for x in body2['candidates'] if x['slot_index'] == slot)
            assert c['candidate_id'] == first3_ids[slot]
            assert c['ai_review'] is not None

        # AI review now only inspects the 2 newly generated slots (4 & 5).
        calls_before = len(reviewer.calls)
        ar2 = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/ai-review',
            json={},
        )
        assert ar2.status_code == 200
        assert len(reviewer.calls) - calls_before == 2
        assert [r['slot_index'] for r in ar2.json()['reviews']] == [
            1,
            2,
            3,
            4,
            5,
        ]
        assert [r['verdict'] for r in ar2.json()['reviews']] == [
            'pass',
            'needs_human',
            'pass',
            'pass',
            'pass',
        ]


async def test_auto_retry_keeps_pure_ai_and_only_redoes_rejected_slot(
    authenticated_client, async_db_session: AsyncSession, ws_dir
):
    """Auto-retry keeps pure-AI full_image mode and never touches passing slots."""
    store = await mk_store(async_db_session, name='acme-pure-ai-retry')
    urls = [f'{CDN_BASE}/sw_{i}.png' for i in range(1, 4)]
    await mk_item(
        async_db_session,
        store.id,
        item_id=ITEM_3,
        status=WorkbenchItemStatus.MISSING_3_4.value,
        source_images=urls,
    )
    fetcher = FakeFetcher({
        u: make_square_png(600, label=f'SW{i}')
        for i, u in enumerate(urls, start=1)
    })
    pass_out = VisionReviewOutcome(
        verdict=AV.PASS,
        checks=(VisionCheckItem(key='subject_intact', passed=True),),
    )
    reject_out = VisionReviewOutcome(
        verdict=AV.REJECT, reasons=('visible distortion',)
    )
    # Round 1: slot 1 PASS, slot 2 REJECT, slot 3 PASS -> retries ONLY slot 2
    # Round 2: slot 2 PASS -> item moves to pending_human_review
    reviewer = FakeReviewer([pass_out, reject_out, pass_out, pass_out])

    with dep_overrides(
        get_source_fetcher=lambda: fetcher,
        get_vision_reviewer=lambda: reviewer,
        get_candidate_generator=_make_ai_candidate_generator,
    ):
        gen = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_3}/generate'
        )
        assert gen.status_code == 200
        initial_by_slot = {c['slot_index']: c for c in gen.json()['candidates']}
        for slot in (1, 2, 3):
            assert (
                Path(initial_by_slot[slot]['image_path']).name
                == f'1_{ITEM_3}_{slot}_ai.jpg'
            )
            init_note = json.loads(initial_by_slot[slot]['generation_note'])
            assert init_note['generation_method'] == 'ai'
            assert init_note['ai_mode'] == 'full_image'
            assert init_note['prompt_style'] == 'auto'
        fetcher.called_urls.clear()

        r1 = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_3}/ai-review',
            json={'auto_retry': True},
        )
        assert r1.status_code == 200
        b1 = r1.json()
        assert b1['auto_retried'] is True
        assert b1['parked'] is False
        assert b1['item']['status'] == WorkbenchItemStatus.AI_REVIEWING.value
        assert b1['item']['auto_retry_count'] == 1
        # Only slot 2 was re-fetched!
        assert fetcher.called_urls == [urls[1]]

        after_r1 = {c['slot_index']: c for c in b1['item']['candidates']}
        assert after_r1[1]['candidate_id'] == initial_by_slot[1]['candidate_id']
        assert after_r1[3]['candidate_id'] == initial_by_slot[3]['candidate_id']
        assert after_r1[2]['candidate_id'] != initial_by_slot[2]['candidate_id']
        assert after_r1[2]['generation_method'] == 'ai'
        assert (
            Path(after_r1[2]['image_path']).name == f'1_{ITEM_3}_2_ai.jpg'
        )
        assert after_r1[2]['image_path'] != initial_by_slot[2]['image_path']
        retry_note = json.loads(after_r1[2]['generation_note'])
        assert retry_note['generation_method'] == 'ai'
        assert retry_note['ai_mode'] == 'full_image'
        assert retry_note['prompt_style'] == 'auto'
        assert after_r1[2]['retry_count'] == 1

        # Round 2 reviews ONLY slot 2 (reviewer called 1 more time -> total 4).
        r2 = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_3}/ai-review',
            json={'auto_retry': True},
        )
        assert r2.status_code == 200
        assert len(reviewer.calls) == 4
        b2 = r2.json()
        assert b2['auto_retried'] is False
        assert (
            b2['item']['status']
            == WorkbenchItemStatus.PENDING_HUMAN_REVIEW.value
        )
        assert [x['verdict'] for x in b2['reviews']] == ['pass', 'pass', 'pass']


async def test_per_slot_ai_review_persists_each_slot_before_next_slot(
    authenticated_client, async_db_session: AsyncSession, ws_dir
):
    """Per-slot ledger: slot 1's ai_review is already committed before slot 2 finishes."""
    store = await mk_store(async_db_session, name='acme-durable')
    urls = [f'{CDN_BASE}/dur_{i}.png' for i in range(1, 4)]
    item = await mk_item(
        async_db_session,
        store.id,
        item_id=ITEM_2,
        status=WorkbenchItemStatus.MISSING_3_4.value,
        source_images=urls,
    )
    fetcher = FakeFetcher({u: make_square_png(600, label='D') for u in urls})
    observed_committed_on_slot_3: list[int] = []

    class _CheckingReviewer:
        supports_image_input = True
        model = 'stub-durable'

        async def inspect(self, review_input):
            if review_input.slot_index == 3:
                rows = list(
                    (
                        await async_db_session.scalars(
                            select(Main34Candidate).where(
                                Main34Candidate.workbench_item_id == item.id
                            )
                        )
                    ).all()
                )
                done = sorted(
                    c.slot_index
                    for c in rows
                    if c.ai_review is not None and c.slot_index is not None
                )
                observed_committed_on_slot_3.extend(done)
            return VisionReviewOutcome(
                verdict=AV.PASS,
                checks=(VisionCheckItem(key='subject_intact', passed=True),),
            )

    with dep_overrides(
        get_source_fetcher=lambda: fetcher,
        get_vision_reviewer=lambda: _CheckingReviewer(),
        get_candidate_generator=_make_ai_candidate_generator,
    ):
        await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_2}/generate'
        )
        resp = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_2}/ai-review',
            json={},
        )
    assert resp.status_code == 200
    assert observed_committed_on_slot_3 == [1, 2]
