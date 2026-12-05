"""Unit tests for item-level status aggregation, per-slot human review, partial retry, and writeback plan."""

from __future__ import annotations

import asyncio
import io
import json
from pathlib import Path

from PIL import Image, ImageDraw
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import vision
from app.auth import create_token
from app.config import AI_BOT_ROLE, AI_BOT_USER_ID
from app.main_3_4 import repository as repo
from app.main_3_4.review import (
    AIReviewVerdict as AV,
    VisionCheckItem,
    VisionReviewOutcome,
)
from app.main_3_4.state import (
    AIOutcome,
    WorkbenchItemStatus,
    aggregate_item_ai_status,
)
from app.models.main_3_4 import Main34Item
from app.models.user import User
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


@pytest.mark.parametrize(
    ('verdicts', 'has_unreviewed', 'expected'),
    [
        (
            [AIOutcome.PASS, AIOutcome.PASS],
            False,
            WorkbenchItemStatus.PENDING_HUMAN_REVIEW,
        ),
        (
            [AIOutcome.PASS, AIOutcome.NEEDS_HUMAN],
            False,
            WorkbenchItemStatus.PENDING_HUMAN_REVIEW,
        ),
        (
            [AIOutcome.NEEDS_HUMAN, AIOutcome.NEEDS_HUMAN],
            False,
            WorkbenchItemStatus.PENDING_HUMAN_REVIEW,
        ),
        (
            [AIOutcome.PASS, AIOutcome.REJECT, AIOutcome.PASS],
            False,
            WorkbenchItemStatus.AI_REJECTED,
        ),
        (
            [AIOutcome.NEEDS_HUMAN, AIOutcome.REJECT],
            False,
            WorkbenchItemStatus.AI_REJECTED,
        ),
        ([AIOutcome.REJECT], True, WorkbenchItemStatus.AI_REJECTED),
        (
            [AIOutcome.PASS, AIOutcome.PASS],
            True,
            WorkbenchItemStatus.AI_REVIEWING,
        ),
        ([], False, WorkbenchItemStatus.MISSING_3_4),
    ],
)
def test_aggregate_item_ai_status_pure_rules(
    verdicts, has_unreviewed, expected
):
    """Partial pass + reject stays AI_REJECTED; all pass never auto-marks DONE."""
    got = aggregate_item_ai_status(
        verdicts, has_unreviewed_slots=has_unreviewed
    )
    assert got is expected
    assert (
        repo.aggregate_item_ai_status(
            verdicts, has_unreviewed_slots=has_unreviewed
        )
        is expected
    )
    assert got is not WorkbenchItemStatus.DONE
    assert got is not WorkbenchItemStatus.PENDING_WRITEBACK


def _partial_scan_payload(item_id: str, sources: list[str], filled: list[int]):
    td3_slots = [
        {
            'slot_index': i,
            'occupied': i in filled,
            'src': f'{CDN_BASE}/qn_{i}.jpg' if i in filled else None,
            'naturalWidth': 240 if i in filled else None,
            'naturalHeight': 320 if i in filled else None,
        }
        for i in range(1, 6)
    ]
    td3_images = [
        {
            'src': f'{CDN_BASE}/qn_{i}.jpg',
            'naturalWidth': 240,
            'naturalHeight': 320,
            'slot_index': i,
        }
        for i in filled
    ]
    return {
        'page_url': 'https://myseller.taobao.test/all_sucai?current=1&pageSize=20',
        'pagination_text': '共 1 件商品',
        'rows': [
            {
                'td_count': 5,
                'td1_text': f'Product {item_id}\nID:{item_id}',
                'td2_images': sources,
                'td3_images': td3_images,
                'td3_empty_count': 5 - len(filled),
                'td3_slots': td3_slots,
                'td4_text': '发布',
            }
        ],
    }


async def test_per_slot_human_confirm_missing_slots_prompt_and_writeback_plan(
    authenticated_client, async_db_session: AsyncSession, ws_dir
):
    """Only enters pending_writeback once ALL required empty slots are confirmed."""
    store = await mk_store(async_db_session, name='acme-human')
    urls = [f'{CDN_BASE}/hm_{i}.png' for i in range(1, 6)]
    scan_driver = FakeSyncDriver([
        _partial_scan_payload(ITEM_1, urls, filled=[1, 2])
    ])
    fetcher = FakeFetcher({
        u: make_square_png(600, label=f'H{i}')
        for i, u in enumerate(urls, start=1)
    })
    pass_rev = FakeReviewer(
        VisionReviewOutcome(
            verdict=AV.PASS,
            checks=(VisionCheckItem(key='subject_intact', passed=True),),
        )
    )

    with dep_overrides(
        get_scan_driver=lambda: scan_driver,
        get_source_fetcher=lambda: fetcher,
        get_vision_reviewer=lambda: pass_rev,
    ):
        await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/scan', json={}
        )
        await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/generate'
        )
        ar = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/ai-review',
            json={},
        )
    assert ar.status_code == 200
    cands = {c['slot_index']: c for c in ar.json()['item']['candidates']}
    assert sorted(cands.keys()) == [3, 4, 5]

    # Confirm only slots 3 and 4 -> stays pending_human_review and names missing #5.
    hr1 = await authenticated_client.post(
        f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/human-review',
        json={
            'decision': 'approve',
            'candidate_ids': [
                cands[3]['candidate_id'],
                cands[4]['candidate_id'],
            ],
            'note': 'slots 3 and 4 look clean',
        },
    )
    assert hr1.status_code == 200
    b1 = hr1.json()
    assert b1['status'] == WorkbenchItemStatus.PENDING_HUMAN_REVIEW.value
    assert '#5' in (b1['last_error'] or '')
    by_slot1 = {c['slot_index']: c for c in b1['candidates']}
    assert by_slot1[3]['human_review']['decision'] == 'approve'
    assert by_slot1[4]['human_review']['decision'] == 'approve'
    assert by_slot1[5]['human_review'] is None
    # latest_candidate now points to the remaining unconfirmed slot 5!
    assert b1['latest_candidate']['slot_index'] == 5

    # Writeback plan reflects partial readiness (ready=False, missing=[5]).
    plan1 = await authenticated_client.get(
        f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/writeback-plan'
    )
    assert plan1.status_code == 200
    p1 = plan1.json()
    assert p1['ready'] is False
    assert p1['missing_slots'] == [5]
    assert [s['slot_index'] for s in p1['slots']] == [3, 4]

    # Confirm remaining slot 5 -> advances to pending_writeback!
    hr2 = await authenticated_client.post(
        f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/human-review',
        json={
            'decision': 'approve',
            'candidate_ids': [cands[5]['candidate_id']],
            'note': 'slot 5 good',
        },
    )
    assert hr2.status_code == 200
    b2 = hr2.json()
    assert b2['status'] == WorkbenchItemStatus.PENDING_WRITEBACK.value
    assert b2['last_error'] is None

    # Writeback plan is now ready with exact slots [3, 4, 5], local paths, and source URLs.
    plan2 = await authenticated_client.get(
        f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/writeback-plan'
    )
    assert plan2.status_code == 200
    p2 = plan2.json()
    assert p2['ready'] is True
    assert p2['missing_slots'] == []
    assert [s['slot_index'] for s in p2['slots']] == [3, 4, 5]
    assert [s['source_index'] for s in p2['slots']] == [2, 3, 4]
    assert [s['source_image_url'] for s in p2['slots']] == urls[2:]
    for entry in p2['slots']:
        slot = entry['slot_index']
        assert entry['filename'] == f'1_{ITEM_1}_{slot}_ai.jpg'
        assert await asyncio.to_thread(Path(entry['image_path']).is_file)
        assert entry['download_url'].endswith(
            f'/candidates/{entry["candidate_id"]}/download'
        )

    # Repository helper for M35 returns all approved candidates sorted by slot_index.
    db_item = (
        await async_db_session.scalars(
            select(Main34Item).where(Main34Item.item_id == ITEM_1)
        )
    ).one()
    approved = await repo.approved_candidates_for_item(
        async_db_session, db_item
    )
    assert [c.slot_index for c in approved] == [3, 4, 5]


async def test_partial_human_reject_and_targeted_retry_by_slot_indices_and_candidate_ids(
    authenticated_client, async_db_session: AsyncSession, ws_dir
):
    """Rejecting one slot leaves others intact; /retry redoes ONLY that slot."""
    store = await mk_store(async_db_session, name='acme-part-rej')
    urls = [f'{CDN_BASE}/pr_{i}.png' for i in range(1, 4)]
    await mk_item(
        async_db_session,
        store.id,
        item_id=ITEM_2,
        status=WorkbenchItemStatus.MISSING_3_4.value,
        source_images=urls,
    )
    fetcher = FakeFetcher({
        u: make_square_png(600, label=f'PR{i}')
        for i, u in enumerate(urls, start=1)
    })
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
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_2}/generate'
        )
        ar = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_2}/ai-review',
            json={},
        )
    cands = {c['slot_index']: c for c in ar.json()['item']['candidates']}

    # Approve slots 1 and 3, then reject ONLY slot 2.
    await authenticated_client.post(
        f'/api/stores/{store.id}/main-3-4/items/{ITEM_2}/human-review',
        json={
            'decision': 'approve',
            'candidate_ids': [
                cands[1]['candidate_id'],
                cands[3]['candidate_id'],
            ],
        },
    )
    rej = await authenticated_client.post(
        f'/api/stores/{store.id}/main-3-4/items/{ITEM_2}/human-review',
        json={
            'decision': 'reject',
            'candidate_ids': [cands[2]['candidate_id']],
            'note': 'redo background',
        },
    )
    assert rej.status_code == 200
    rb = rej.json()
    assert rb['status'] == WorkbenchItemStatus.PENDING_HUMAN_REVIEW.value
    assert '#2' in (rb['last_error'] or '')
    by_slot = {c['slot_index']: c for c in rb['candidates']}
    assert by_slot[1]['human_review']['decision'] == 'approve'
    assert by_slot[2]['human_review']['decision'] == 'reject'
    assert by_slot[3]['human_review']['decision'] == 'approve'

    # Targeted /retry with slot_indices=[2] redoes ONLY slot 2 via pure AI.
    fetcher.called_urls.clear()
    with dep_overrides(
        get_source_fetcher=lambda: fetcher,
        get_vision_reviewer=lambda: pass_rev,
    ):
        ret = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_2}/retry',
            json={'slot_indices': [2]},
        )
        assert ret.status_code == 200
        assert fetcher.called_urls == [urls[1]]
        after_ret = {c['slot_index']: c for c in ret.json()['candidates']}
        assert after_ret[1]['candidate_id'] == cands[1]['candidate_id']
        assert after_ret[1]['human_review']['decision'] == 'approve'
        assert after_ret[3]['candidate_id'] == cands[3]['candidate_id']
        assert after_ret[3]['human_review']['decision'] == 'approve'
        assert after_ret[2]['candidate_id'] != cands[2]['candidate_id']
        assert after_ret[2]['generation_method'] == 'ai'
        note = json.loads(after_ret[2]['generation_note'])
        assert note['generation_method'] == 'ai'
        assert note['ai_mode'] == 'full_image'
        assert note['prompt_style'] == 'auto'

        # Re-review only touches slot 2; then human confirms slot 2 -> pending_writeback!
        ar2 = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_2}/ai-review',
            json={},
        )
        assert ar2.status_code == 200
        hr_final = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_2}/human-review',
            json={
                'decision': 'approve',
                'candidate_ids': [after_ret[2]['candidate_id']],
            },
        )
        assert hr_final.status_code == 200
        assert (
            hr_final.json()['status']
            == WorkbenchItemStatus.PENDING_WRITEBACK.value
        )

    # Also verify candidate_ids targeting on /retry and 400 on occupied Qianniu slot.
    store2 = await mk_store(async_db_session, name='acme-cid-retry')
    scan_d = FakeSyncDriver([_partial_scan_payload(ITEM_3, urls, filled=[1])])
    with dep_overrides(
        get_scan_driver=lambda: scan_d,
        get_source_fetcher=lambda: fetcher,
        get_vision_reviewer=lambda: pass_rev,
    ):
        await authenticated_client.post(
            f'/api/stores/{store2.id}/main-3-4/scan', json={}
        )
        await authenticated_client.post(
            f'/api/stores/{store2.id}/main-3-4/items/{ITEM_3}/generate'
        )
        ar3 = await authenticated_client.post(
            f'/api/stores/{store2.id}/main-3-4/items/{ITEM_3}/ai-review',
            json={},
        )
        c3_map = {c['slot_index']: c for c in ar3.json()['item']['candidates']}
        # Refuses retrying slot 1 which is already filled on Qianniu.
        bad_ret = await authenticated_client.post(
            f'/api/stores/{store2.id}/main-3-4/items/{ITEM_3}/retry',
            json={'slot_indices': [1]},
        )
        assert bad_ret.status_code == 400

        fetcher.called_urls.clear()
        cid_ret = await authenticated_client.post(
            f'/api/stores/{store2.id}/main-3-4/items/{ITEM_3}/retry',
            json={'candidate_ids': [c3_map[3]['candidate_id']]},
        )
        assert cid_ret.status_code == 200
        assert fetcher.called_urls == [urls[2]]


async def test_partial_pass_with_exhausted_reject_parks_at_ai_rejected_and_blocks_bot(
    authenticated_client, async_db_session: AsyncSession, ws_dir
):
    """2 passing slots + 1 slot rejecting 3x parks item at ai_rejected (never done)."""
    store = await mk_store(async_db_session, name='acme-park')
    urls = [f'{CDN_BASE}/pk_{i}.png' for i in range(1, 4)]
    await mk_item(
        async_db_session,
        store.id,
        item_id=ITEM_1,
        status=WorkbenchItemStatus.MISSING_3_4.value,
        source_images=urls,
    )
    fetcher = FakeFetcher({u: make_square_png(600, label='PK') for u in urls})
    pass_out = VisionReviewOutcome(
        verdict=AV.PASS,
        checks=(VisionCheckItem(key='subject_intact', passed=True),),
    )
    rej_out = VisionReviewOutcome(verdict=AV.REJECT, reasons=('artifact',))
    # Round 1: 1 pass, 2 reject, 3 pass -> retry 1 (slot 2)
    # Round 2: slot 2 reject -> retry 2 (slot 2)
    # Round 3: slot 2 reject -> parked at ai_rejected
    reviewer = FakeReviewer([pass_out, rej_out, pass_out, rej_out, rej_out])

    with dep_overrides(
        get_source_fetcher=lambda: fetcher,
        get_vision_reviewer=lambda: reviewer,
    ):
        await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/generate'
        )
        r1 = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/ai-review',
            json={'auto_retry': True},
        )
        assert r1.json()['auto_retried'] is True
        r2 = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/ai-review',
            json={'auto_retry': True},
        )
        assert r2.json()['auto_retried'] is True
        r3 = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/ai-review',
            json={'auto_retry': True},
        )
    b3 = r3.json()
    assert b3['auto_retried'] is False
    assert b3['parked'] is True
    assert b3['item']['status'] == WorkbenchItemStatus.AI_REJECTED.value
    assert b3['item']['auto_retry_count'] == 2
    assert [x['verdict'] for x in b3['reviews']] == ['pass', 'reject', 'pass']

    # Human cannot approve while item is ai_rejected.
    c_pass = next(c for c in b3['item']['candidates'] if c['slot_index'] == 1)
    hr_blocked = await authenticated_client.post(
        f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/human-review',
        json={'decision': 'approve', 'candidate_ids': [c_pass['candidate_id']]},
    )
    assert hr_blocked.status_code == 409

    # AI bot is still refused 403 on human-review.
    async_db_session.add(
        User(
            id=AI_BOT_USER_ID,
            username='bot_slot',
            email='bot_slot@example.test',
            password_hash='x',
            role=AI_BOT_ROLE,
        )
    )
    await async_db_session.commit()
    authenticated_client.cookies.set(
        'auth_token', create_token(AI_BOT_USER_ID, AI_BOT_ROLE)
    )
    bot_resp = await authenticated_client.post(
        f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/human-review',
        json={'decision': 'approve', 'candidate_ids': [c_pass['candidate_id']]},
    )
    assert bot_resp.status_code == 403
