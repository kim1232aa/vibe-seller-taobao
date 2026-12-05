"""Offline checks for 5-slot concurrency, ordered DB writes, and caps."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.main_3_4 import ai_generator, orchestrator, vision_reviewer
from app.main_3_4.concurrency import REVIEW_SLOT_CONCURRENCY
from app.main_3_4.review import (
    VISION_CHECK_KEYS,
    AIReviewResult,
    AIReviewVerdict,
    DeterministicCheckResult,
    VisionReviewInput,
)
from app.main_3_4.vision_reviewer import MagpieVisionReviewer
from app.models.main_3_4 import Main34Candidate
from app.routers import main_3_4_actions
from tests.unit.test_main_3_4_batch import (
    make_ai_jpeg,
    stub_full_image_ai as stub_full_image_ai,
)
from tests.unit.test_main_3_4_wiring_helpers import (
    CDN_BASE,
    ITEM_1,
    FakeFetcher,
    dep_overrides,
    isolate_env_and_network as isolate_env_and_network,
    make_square_png,
    mk_item,
    mk_store,
    ws_dir as ws_dir,
)

pytestmark = pytest.mark.unit
_URLS = [f'{CDN_BASE}/sample-{i}.png' for i in range(1, 6)]


async def test_generation_overlaps_five_slots_and_persists_in_slot_order(
    async_db_session, ws_dir, stub_full_image_ai
):
    db = async_db_session
    store = await mk_store(db)
    item = await mk_item(db, store.id, item_id=ITEM_1, source_images=_URLS)
    image = make_square_png()
    all_entered = asyncio.Event()
    release = asyncio.Event()
    started: list[str] = []

    async def fetch(url):
        started.append(url)
        if len(started) == 5:
            all_entered.set()
        if url == _URLS[0]:
            await release.wait()
        return image

    run = asyncio.create_task(
        orchestrator.generate_candidates_for_item(
            db, store.id, ITEM_1, fetcher=fetch
        )
    )
    try:
        await asyncio.wait_for(all_entered.wait(), timeout=10)
        assert started == _URLS
    finally:
        release.set()
        result = await run

    assert [c.slot_index for c in result.candidates] == [1, 2, 3, 4, 5]
    assert [(c.width, c.height) for c in result.candidates] == [
        (1440, 1920)
    ] * 5
    db_rows = list(
        (
            await db.scalars(
                select(Main34Candidate)
                .where(Main34Candidate.workbench_item_id == item.id)
                .order_by(Main34Candidate.created_at.asc())
            )
        ).all()
    )
    assert [row.slot_index for row in db_rows] == [1, 2, 3, 4, 5]


async def test_review_overlaps_one_window_and_keeps_result_order(
    authenticated_client,
    async_db_session,
    monkeypatch,
    ws_dir,
    stub_full_image_ai,
):
    db = async_db_session
    store = await mk_store(db)
    await mk_item(db, store.id, item_id=ITEM_1, source_images=_URLS)
    image = make_square_png()
    fetcher = FakeFetcher(dict.fromkeys(_URLS, image))
    base = f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}'
    with dep_overrides(get_source_fetcher=lambda: fetcher):
        response = await authenticated_client.post(f'{base}/generate')
    assert response.status_code == 200, response.text
    assert [c['slot_index'] for c in response.json()['candidates']] == [
        1,
        2,
        3,
        4,
        5,
    ]

    all_entered = asyncio.Event()
    release = asyncio.Event()
    started: list[int] = []

    async def resolve_inline(fn, *args):
        return fn(*args)

    async def review(_path, *, slot_index, **_kwargs):
        started.append(slot_index)
        if len(started) == REVIEW_SLOT_CONCURRENCY:
            all_entered.set()
        if slot_index == 1:
            await release.wait()
        return AIReviewResult(
            verdict=AIReviewVerdict.PASS,
            deterministic=DeterministicCheckResult(ok=True),
        )

    monkeypatch.setattr(
        main_3_4_actions, 'asyncio', SimpleNamespace(to_thread=resolve_inline)
    )
    monkeypatch.setattr(main_3_4_actions, 'run_ai_review', review)
    run = asyncio.create_task(authenticated_client.post(f'{base}/ai-review'))
    try:
        await asyncio.wait_for(all_entered.wait(), timeout=10)
        await asyncio.sleep(0)
        # A window must commit before the next one starts.
        assert started == list(range(1, REVIEW_SLOT_CONCURRENCY + 1))
    finally:
        release.set()
        response = await run

    assert response.status_code == 200, response.text
    assert [r['slot_index'] for r in response.json()['reviews']] == [
        1,
        2,
        3,
        4,
        5,
    ]
    assert response.json()['item']['status'] == 'pending_human_review'


async def test_generation_semaphore_caps_concurrency_via_env(
    monkeypatch, tmp_path, stub_full_image_ai
):
    monkeypatch.setenv('VIBE_MAIN_3_4_GEN_CONCURRENCY', '3')
    source_bytes = make_square_png(800, label='CAP')
    portrait = make_ai_jpeg((1440, 1920))
    in_flight = 0
    peak = 0
    three_active = asyncio.Event()
    release = asyncio.Event()

    async def stub_gen(**_kwargs):
        nonlocal in_flight, peak
        in_flight += 1
        peak = max(peak, in_flight)
        if in_flight == 3:
            three_active.set()
        await release.wait()
        in_flight -= 1
        return portrait

    tasks = [
        asyncio.create_task(
            ai_generator.generate_ai_3_4_image(
                source_bytes,
                f'10000000000{item_num}',
                slot,
                output_dir=tmp_path / 'out',
                staging_dir=tmp_path / 'stage',
                generate_image_fn=stub_gen,
            )
        )
        for item_num in (1, 2)
        for slot in (1, 2, 3)
    ]
    waiter = asyncio.create_task(three_active.wait())
    try:
        done, _ = await asyncio.wait(
            [waiter, *tasks], return_when=asyncio.FIRST_COMPLETED
        )
        if waiter not in done:
            await asyncio.gather(*tasks)
        assert peak == 3
        assert in_flight == 3
    finally:
        waiter.cancel()
        release.set()
        results = await asyncio.gather(*tasks)

    assert len(results) == 6
    assert {(result.width, result.height) for result in results} == {
        (1440, 1920)
    }
    assert peak == 3


async def test_review_semaphore_caps_concurrency_via_env(monkeypatch, tmp_path):
    monkeypatch.setenv('VIBE_MAIN_3_4_REVIEW_CONCURRENCY', '2')
    cand = tmp_path / '1_100000000001_1.jpg'
    cand.write_bytes(make_ai_jpeg((750, 1000)))
    in_flight = 0
    peak = 0
    two_active = asyncio.Event()
    release = asyncio.Event()

    class _Client:
        async def post(self, url, headers=None, json=None):
            nonlocal in_flight, peak
            in_flight += 1
            peak = max(peak, in_flight)
            if in_flight == 2:
                two_active.set()
            await release.wait()
            in_flight -= 1
            payload = {
                'choices': [
                    {
                        'message': {
                            'content': (
                                '{"verdict":"pass","product":"sample",'
                                '"text_seen":["OK"],"checks":{'
                                + ','.join(
                                    f'"{k}":true' for k in VISION_CHECK_KEYS
                                )
                                + '}}'
                            )
                        }
                    }
                ],
                'usage': {'prompt_tokens': 2000},
            }
            return SimpleNamespace(status_code=200, json=lambda: payload)

    reviewer = MagpieVisionReviewer(
        api_key='sk-test-0000',
        base_url='https://magpie.test',
        client=_Client(),
    )
    tasks = [
        asyncio.create_task(
            reviewer.inspect(
                VisionReviewInput(
                    item_id=ITEM_1,
                    title='Sample item',
                    candidate_image_path=str(cand),
                    slot_index=slot,
                )
            )
        )
        for slot in range(1, 6)
    ]
    try:
        await two_active.wait()
        assert peak == 2
        assert in_flight == 2
    finally:
        release.set()
        outcomes = await asyncio.gather(*tasks)

    assert all(o.verdict is AIReviewVerdict.PASS for o in outcomes)
    assert peak == 2


def test_semaphores_are_isolated_across_consecutive_event_loops():
    async def acquire_both():
        gen_sem = ai_generator.get_generation_semaphore()
        rev_sem = vision_reviewer.get_review_semaphore()
        async with gen_sem:
            async with rev_sem:
                return id(gen_sem), id(rev_sem)

    first = asyncio.run(acquire_both())
    second = asyncio.run(acquire_both())
    assert first != second
