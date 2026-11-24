"""Unit tests for empty-slot-only generation, method-switch retry, and ledger resumability."""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageStat
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.main_3_4.generator import ExtensionMethod
from app.main_3_4.review import (
    AIReviewVerdict as AV,
    VisionCheckItem,
    VisionReviewOutcome,
)
from app.main_3_4.slot_utils import generate_main_3_4_image_with_method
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


def test_forced_method_switches_border_without_altering_source_pixels(tmp_path):
    """Pure white edge (edge_var==0) can still force blurred_cover while preserving center."""
    src = tmp_path / 'flat_white.png'
    img = Image.new('RGB', (1440, 1440), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    # Leave a pure-white 24px edge strip (edge_var == 0.0) while placing vivid
    # subject blocks close enough that cover-scale + blur tints the top/bottom.
    draw.rectangle([24, 24, 1416, 1416], fill=(20, 90, 210))
    draw.rectangle([200, 120, 1240, 320], fill=(220, 35, 35))
    img.save(src, format='PNG')

    out_flat = tmp_path / 'out_flat'
    out_blur = tmp_path / 'out_blur'
    res_flat = generate_main_3_4_image_with_method(
        src,
        ITEM_1,
        1,
        forced_method=ExtensionMethod.FLAT_GRADIENT,
        output_dir=out_flat,
    )
    res_blur = generate_main_3_4_image_with_method(
        src,
        ITEM_1,
        1,
        forced_method=ExtensionMethod.BLURRED_COVER,
        output_dir=out_blur,
    )
    assert res_flat.method is ExtensionMethod.FLAT_GRADIENT
    assert res_blur.method is ExtensionMethod.BLURRED_COVER
    assert res_flat.placed_box == res_blur.placed_box == (0, 240, 1440, 1680)

    with (
        Image.open(res_flat.output_path) as im_flat,
        Image.open(res_blur.output_path) as im_blur,
    ):
        # Top padding band genuinely differs (white flat vs blurred blue/red tint).
        top_diff = ImageChops.difference(
            im_flat.convert('RGB').crop((0, 0, 1440, 220)),
            im_blur.convert('RGB').crop((0, 0, 1440, 220)),
        )
        assert sum(ImageStat.Stat(top_diff).mean) / 3.0 > 5.0
        # Placed source rectangle stays bit-identical across both methods.
        assert (
            im_flat.convert('RGB').crop(res_flat.placed_box).tobytes()
            == im_blur.convert('RGB').crop(res_blur.placed_box).tobytes()
        )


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
        assert Path(cand['image_path']).name == f'1_{ITEM_1}_{slot}.jpg'
        with Image.open(cand['image_path']) as im:
            rgb = im.convert('RGB').getpixel((720, 960))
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
    ):
        await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/scan', json={}
        )
        g1 = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/generate'
        )
        assert g1.status_code == 200
        assert [c['slot_index'] for c in g1.json()['candidates']] == [1, 2, 3]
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


async def test_auto_retry_switches_method_and_only_redoes_rejected_slot(
    authenticated_client, async_db_session: AsyncSession, ws_dir
):
    """Auto-retry switches flat_gradient -> blurred_cover and never touches passing slots."""
    store = await mk_store(async_db_session, name='acme-switch')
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
        verdict=AV.REJECT, reasons=('visible border seam',)
    )
    # Round 1: slot 1 PASS, slot 2 REJECT, slot 3 PASS -> retries ONLY slot 2
    # Round 2: slot 2 PASS -> item moves to pending_human_review
    reviewer = FakeReviewer([pass_out, reject_out, pass_out, pass_out])

    with dep_overrides(
        get_source_fetcher=lambda: fetcher,
        get_vision_reviewer=lambda: reviewer,
    ):
        gen = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_3}/generate'
        )
        assert gen.status_code == 200
        initial_by_slot = {c['slot_index']: c for c in gen.json()['candidates']}
        assert 'extend:flat_gradient' in initial_by_slot[2]['generation_note']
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
        assert 'extend:blurred_cover' in after_r1[2]['generation_note']
        assert 'switched from flat_gradient' in after_r1[2]['generation_note']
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
