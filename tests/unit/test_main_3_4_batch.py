"""Exercise background batch jobs, 5x5 concurrency, progress, and cancel."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
import io
import json
from uuid import uuid4

from httpx import ASGITransport, AsyncClient
from PIL import Image, ImageDraw
import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app import vision
from app.auth import create_token
from app.database import get_db
from app.events.bus import event_bus
from app.main import app
from app.main_3_4 import ai_generator
from app.main_3_4.batch import BatchItem, BatchManager
from app.main_3_4.batch_storage import save_batch
from app.main_3_4.review import (
    AIReviewVerdict,
    VisionReviewOutcome,
)
from app.models.base import Base
from app.models.main_3_4 import Main34Candidate
from app.models.user import User
from app.routers import main_3_4 as router_module, main_3_4_batch
from tests.unit.test_main_3_4_wiring_helpers import (
    CDN_BASE,
    ITEM_1,
    ITEM_2,
    ITEM_3,
    FakeReviewer,
    dep_overrides,
    isolate_env_and_network as isolate_env_and_network,
    make_square_png,
    mk_item,
    mk_store,
    ws_dir as ws_dir,
)

pytestmark = pytest.mark.unit


def make_ai_jpeg(
    size: tuple[int, int], color: tuple[int, int, int] = (30, 110, 200)
) -> bytes:
    width, height = size
    buf = io.BytesIO()
    with Image.new('RGB', size, (248, 248, 248)) as image:
        draw = ImageDraw.Draw(image)
        draw.rectangle(
            (width // 6, height // 6, 5 * width // 6, 5 * height // 6),
            fill=color,
        )
        if width == height:
            # A 1:1 render must not read as a copy of its square reference.
            draw.rectangle((0, 0, width // 2, height // 8), fill=(20, 20, 20))
        image.save(buf, format='JPEG')
    return buf.getvalue()


@pytest.fixture
def stub_full_image_ai(monkeypatch):
    def prompt_for(aspect):
        return f'Compose a new {aspect} main image preserving the product.'

    async def write_brief(_reference, *, target_aspect, **_kwargs):
        return prompt_for(target_aspect)

    def render_reference(reference, size):
        with Image.open(reference) as image:
            color = image.getpixel((image.width // 2, image.height // 2))
        return make_ai_jpeg(size, color)

    async def generate_image(
        *, prompt, aspect_ratio, reference_images, task_dir, **_kwargs
    ):
        assert prompt == prompt_for(aspect_ratio)
        size = {'3:4': (1440, 1920), '1:1': (1440, 1440)}[aspect_ratio]
        return await asyncio.to_thread(
            render_reference, task_dir / reference_images[0], size
        )

    monkeypatch.setattr(ai_generator, 'write_auto_brief', write_brief)
    monkeypatch.setattr(vision, 'generate_image', generate_image)


@pytest_asyncio.fixture
async def multi_conn_env(tmp_path, monkeypatch):
    engine = create_async_engine(
        f'sqlite+aiosqlite:///{tmp_path / "batch.db"}', echo=False
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(
        engine, class_=AsyncSession, expire_on_commit=False
    )
    if hasattr(router_module, 'batch_router'):
        monkeypatch.setattr(main_3_4_batch, 'async_session', session_factory)

    async def _get_db():
        session = session_factory()
        try:
            yield session
        finally:
            await session.close()

    app.dependency_overrides[get_db] = _get_db
    async with session_factory() as db:
        user = User(
            id=str(uuid4()),
            username='batchuser',
            email='batch@example.test',
            password_hash='$2b$12$test_hash',
            role='user',
            is_active=True,
            created_at=datetime.now(UTC).isoformat(),
        )
        db.add(user)
        await db.commit()
        await db.refresh(user)
        token = create_token(user.id, 'user')
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url='http://test'
        ) as client:
            client.cookies.set('auth_token', token)
            yield client, db
    app.dependency_overrides.clear()
    await engine.dispose()


async def test_batch_acknowledges_while_blocked_then_completes_from_server(
    multi_conn_env, ws_dir, stub_full_image_ai
):
    api, db = multi_conn_env
    store = await mk_store(db)
    other_store = await mk_store(db, name='acme-other')
    good_url = f'{CDN_BASE}/good.png'
    broken_url = f'{CDN_BASE}/missing.png'
    good = await mk_item(db, store.id, item_id=ITEM_1, source_images=[good_url])
    failed = await mk_item(
        db, store.id, item_id=ITEM_2, source_images=[broken_url]
    )
    skipped = await mk_item(db, store.id, item_id=ITEM_3, status='done')
    entered = asyncio.Event()
    release = asyncio.Event()
    reviewed = []
    fetch_count = 0
    image = make_square_png()

    async def fetch(url):
        nonlocal fetch_count
        if url == broken_url:
            raise ValueError('fixture image unavailable')
        fetch_count += 1
        entered.set()
        await release.wait()
        return image

    class Reviewer:
        supports_image_input = True

        async def inspect(self, review_input):
            reviewed.append(review_input.item_id)
            verdict = (
                AIReviewVerdict.REJECT
                if len(reviewed) == 1
                else AIReviewVerdict.PASS
            )
            return VisionReviewOutcome(verdict=verdict)

    base = f'/api/stores/{store.id}/main-3-4'
    listing = await api.get(f'{base}/items')
    assert listing.status_code == 200
    body = {'item_ids': [good.id, failed.id, skipped.id, good.item_id]}
    reviewer = Reviewer()
    with dep_overrides(
        get_source_fetcher=lambda: fetch,
        get_vision_reviewer=lambda: reviewer,
    ):
        created = await api.post(f'{base}/batch-jobs', json=body)
        assert created.status_code == 202, created.text
        job_id = created.json()['job_id']
        assert created.json()['total'] == 3
        assert listing.json()['batch_jobs_supported'] is True
        manager = main_3_4_batch.get_batch_manager(api._transport.app)
        task = manager.tasks[job_id]
        try:
            await entered.wait()
            get_job = f'{base}/batch-jobs/{job_id}'
            active = (await api.get(get_job)).json()
            assert active['status'] == 'running'
            assert active['items'][0]['status'] == 'generating'
            assert (await api.get(f'{base}/batch-jobs/latest')).json()[
                'job_id'
            ] == job_id
            assert (
                await api.post(f'{base}/batch-jobs', json=body)
            ).status_code == 409
            one = f'{base}/items/{good.item_id}/generate'
            assert (await api.post(one)).status_code == 409
            review = f'{base}/items/{good.item_id}/ai-review'
            assert (await api.post(review)).status_code == 409
            other = f'/api/stores/{other_store.id}/main-3-4/batch-jobs'
            assert (await api.get(f'{other}/{job_id}')).status_code == 404
        finally:
            release.set()
            await task

    result = (await api.get(get_job)).json()
    assert result['status'] == 'completed'
    assert result['completed'] == 3
    assert result['succeeded'] == result['failed'] == result['skipped'] == 1
    assert [r['status'] for r in result['items']] == [
        'succeeded',
        'failed',
        'skipped',
    ]
    assert 'fixture image unavailable' in result['items'][1]['detail']
    assert fetch_count == 2
    assert reviewed == [good.item_id, good.item_id]
    await db.refresh(good)
    assert good.status == 'pending_human_review'
    assert good.auto_retry_count == 1
    assert json.loads(good.current_3_4_images) == []


async def test_batch_rejects_invalid_review_model_before_enqueue(
    multi_conn_env,
):
    authenticated_client, db = multi_conn_env
    store = await mk_store(db)
    item = await mk_item(db, store.id)
    base = f'/api/stores/{store.id}/main-3-4/batch-jobs'
    response = await authenticated_client.post(
        base,
        json={'item_ids': [item.id], 'review_model': 'unsupported-fixture'},
    )
    assert response.status_code == 400, response.text
    assert (await authenticated_client.get(f'{base}/latest')).json() is None


async def test_batch_five_items_five_slots_progress_and_sse_events(
    multi_conn_env, ws_dir, stub_full_image_ai
):
    api, db = multi_conn_env
    store = await mk_store(db, name='acme-5x5')
    items = []
    for idx in range(1, 6):
        code = f'10000000010{idx}'
        urls = [f'{CDN_BASE}/b{idx}_{slot}.png' for slot in range(1, 6)]
        items.append(
            await mk_item(db, store.id, item_id=code, source_images=urls)
        )

    all_slots_started = asyncio.Event()
    release_fetch = asyncio.Event()
    fetch_hits: set[str] = set()
    image = make_square_png()

    async def fetch(url):
        fetch_hits.add(url)
        if len(fetch_hits) == 25:
            all_slots_started.set()
        await release_fetch.wait()
        return image

    review_started = asyncio.Event()
    release_review = asyncio.Event()
    reviewing_items: set[str] = set()

    class Reviewer:
        supports_image_input = True

        async def inspect(self, review_input):
            reviewing_items.add(review_input.item_id)
            if len(reviewing_items) == 5:
                review_started.set()
            await release_review.wait()
            return VisionReviewOutcome(verdict=AIReviewVerdict.PASS)

    queue = event_bus.subscribe()
    base = f'/api/stores/{store.id}/main-3-4'
    try:
        with dep_overrides(
            get_source_fetcher=lambda: fetch,
            get_vision_reviewer=lambda: Reviewer(),
        ):
            created = await api.post(
                f'{base}/batch-jobs',
                json={'item_ids': [it.id for it in items]},
            )
            assert created.status_code == 202, created.text
            init_snap = created.json()
            assert init_snap['total'] == 5
            assert init_snap['slots_total'] == 25
            job_id = init_snap['job_id']
            manager = main_3_4_batch.get_batch_manager(api._transport.app)
            task = manager.tasks[job_id]
            try:
                await asyncio.wait_for(all_slots_started.wait(), timeout=10)
                mid_gen = (await api.get(f'{base}/batch-jobs/{job_id}')).json()
                assert mid_gen['running'] == 5
                assert mid_gen['queued'] == 0
                assert len(fetch_hits) >= 5
                release_fetch.set()

                review_waiter = asyncio.create_task(review_started.wait())
                try:
                    done, _ = await asyncio.wait(
                        (review_waiter, task),
                        timeout=10,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    mid_rev = (
                        await api.get(f'{base}/batch-jobs/{job_id}')
                    ).json()
                    assert review_waiter in done, mid_rev['items']
                finally:
                    review_waiter.cancel()
                    await asyncio.gather(review_waiter, return_exceptions=True)
                assert all(row['target_slots'] == 5 for row in mid_rev['items'])
                assert (
                    sum(row['produced_slots'] for row in mid_rev['items']) == 25
                )
            finally:
                release_fetch.set()
                release_review.set()
                await task
    finally:
        event_bus.unsubscribe(queue)

    final_snap = (await api.get(f'{base}/batch-jobs/{job_id}')).json()
    assert final_snap['status'] == 'completed'
    assert final_snap['running'] == 0
    assert final_snap['queued'] == 0
    assert final_snap['succeeded'] == 5
    assert final_snap['slots_total'] == 25
    assert final_snap['slots_completed'] == 25
    assert all(row['produced_slots'] == 5 for row in final_snap['items'])
    assert all(row['reviewed_slots'] == 5 for row in final_snap['items'])

    events = []
    while not queue.empty():
        events.append(json.loads(queue.get_nowait()))
    progress_events = [
        ev for ev in events if ev.get('type') == 'main_3_4_batch_progress'
    ]
    assert len(progress_events) >= 5
    assert progress_events[-1]['job_id'] == job_id
    assert progress_events[-1]['slots_completed'] == 25


async def test_batch_cancel_skips_queued_items_and_recovers_active_items(
    multi_conn_env, monkeypatch, ws_dir, stub_full_image_ai
):
    api, db = multi_conn_env
    store = await mk_store(db, name='acme-cancel')
    other_store = await mk_store(db, name='acme-other-cancel')
    items = []
    for idx in range(1, 8):
        code = f'10000000020{idx}'
        urls = [f'{CDN_BASE}/c{idx}_1.png']
        items.append(
            await mk_item(db, store.id, item_id=code, source_images=urls)
        )

    five_running = asyncio.Event()
    release = asyncio.Event()
    started = 0

    async def fetch(_url):
        nonlocal started
        started += 1
        if started == 5:
            five_running.set()
        await release.wait()
        return make_square_png()

    async def fail_emit(*_args, **_kwargs):
        raise RuntimeError('sse bus unavailable')

    monkeypatch.setattr(event_bus, 'emit', fail_emit)

    reviewer = FakeReviewer(VisionReviewOutcome(verdict=AIReviewVerdict.PASS))

    base = f'/api/stores/{store.id}/main-3-4'
    with dep_overrides(
        get_source_fetcher=lambda: fetch, get_vision_reviewer=lambda: reviewer
    ):
        created = await api.post(
            f'{base}/batch-jobs',
            json={'item_ids': [it.id for it in items]},
        )
        assert created.status_code == 202
        job_id = created.json()['job_id']
        await five_running.wait()

        other_cancel = await api.post(
            f'/api/stores/{other_store.id}/main-3-4/batch-jobs/{job_id}/cancel'
        )
        assert other_cancel.status_code == 404

        cancelled = await api.post(f'{base}/batch-jobs/{job_id}/cancel')
        assert cancelled.status_code == 200, cancelled.text
        snap = cancelled.json()
        assert snap['status'] == 'cancelled'
        assert snap['running'] == 0
        assert snap['queued'] == 0
        assert snap['skipped'] == 7
        assert [row['detail'] for row in snap['items'][5:]] == [
            'Cancelled by user',
            'Cancelled by user',
        ]

        # Idempotent cancel on an already-cancelled job returns snapshot.
        again = await api.post(f'{base}/batch-jobs/{job_id}/cancel')
        assert again.status_code == 200
        assert again.json()['status'] == 'cancelled'

        # Active items were reverted from 'generating' so a new batch works.
        release.set()
        for it in items:
            await db.refresh(it)
            assert it.status == 'missing_3_4'

        requeued = await api.post(
            f'{base}/batch-jobs',
            json={'item_ids': [items[0].id]},
        )
        assert requeued.status_code == 202
        manager = main_3_4_batch.get_batch_manager(api._transport.app)
        requeued_id = requeued.json()['job_id']
        await manager.tasks[requeued_id]
        recovered = (await api.get(f'{base}/batch-jobs/{requeued_id}')).json()
        assert recovered['succeeded'] == 1, recovered['items']


@pytest.mark.parametrize(
    ('progress_status', 'expected'),
    [
        (main_3_4_batch.BatchItemStatus.GENERATING, 'pending_human_review'),
        (main_3_4_batch.BatchItemStatus.INTERRUPTED, 'ai_reviewing'),
    ],
)
async def test_cancelled_item_with_unreviewed_image_leaves_generating(
    multi_conn_env, ws_dir, progress_status, expected
):
    _api, db = multi_conn_env
    store = await mk_store(db)
    item = await mk_item(db, store.id, item_id=ITEM_1, status='generating')
    db.add(
        Main34Candidate(
            workbench_item_id=item.id,
            store_id=store.id,
            item_id=item.item_id,
            slot_index=1,
            image_path=str(ws_dir / 'candidate.jpg'),
            prompt_version='v1',
            model='pillow',
            generation_method='ai',
            reference_images='[]',
        )
    )
    await db.commit()

    await main_3_4_batch._recover_cancelled_item(
        store.id,
        BatchItem(id=item.id, item_id=item.item_id, status=progress_status),
        'Cancelled by user',
    )

    await db.refresh(item)
    assert item.status == expected


def test_batch_manager_isolated_across_event_loops(tmp_path):
    engine = create_async_engine(f'sqlite+aiosqlite:///{tmp_path / "loops.db"}')
    manager = BatchManager(async_sessionmaker(engine, expire_on_commit=False))

    async def run_once(idx: int) -> str:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        item = BatchItem(id=f'id-{idx}', item_id=f'item-{idx}')

        async def process(target: BatchItem) -> None:
            target.status = main_3_4_batch.BatchItemStatus.SUCCEEDED

        job = await manager.submit('store-1', 'user-1', [item], process)
        await manager.tasks[job.job_id]
        saved = await manager.get('store-1', 'user-1', job.job_id)
        await engine.dispose()
        assert saved is not None
        return saved.status.value

    assert asyncio.run(run_once(1)) == 'completed'
    assert asyncio.run(run_once(2)) == 'completed'


async def test_batch_restart_restores_snapshot_and_resumes_unfinished(
    multi_conn_env, ws_dir, stub_full_image_ai
):
    api, db = multi_conn_env
    store = await mk_store(db)
    finished = await mk_item(db, store.id, item_id=ITEM_1, status='done')
    url = f'{CDN_BASE}/resume.png'
    pending = await mk_item(db, store.id, item_id=ITEM_2, source_images=[url])
    user_id = await db.scalar(select(User.id))
    job_id = str(uuid4())
    await save_batch(
        db,
        job_id=job_id,
        store_id=store.id,
        user_id=user_id,
        status='running',
        items=[
            {
                'id': it.id,
                'item_id': it.item_id,
                'status': status,
                'item_status': it.status,
                'detail': None,
                'review_verdict': None,
                'auto_retry_count': 0,
                'target_slots': 1,
            }
            for it, status in [(finished, 'succeeded'), (pending, 'generating')]
        ],
        options={
            'generation_method': 'extend',
            'generation_methods': {'1': 'extend'},
            'ai_mode': 'outpaint',
            'ai_modes': {'1': 'outpaint'},
            'prompt_style': 'extend',
        },
    )
    manager = BatchManager(main_3_4_batch.async_session)
    api._transport.app.state.main_3_4_batches = manager
    await manager.recover()
    base = f'/api/stores/{store.id}/main-3-4/batch-jobs'
    old = (await api.get(f'{base}/{job_id}')).json()
    assert old == (await api.get(f'{base}/latest')).json()
    assert old['status'] == 'interrupted' and old['running'] == 0
    assert [i['status'] for i in old['items']] == ['succeeded', 'interrupted']
    assert await manager.get(store.id, 'not-the-owner', job_id) is None

    hits = []

    async def fetch(ref):
        hits.append(ref)
        return make_square_png()

    reviewer = FakeReviewer(VisionReviewOutcome(verdict=AIReviewVerdict.PASS))

    with dep_overrides(
        get_source_fetcher=lambda: fetch, get_vision_reviewer=lambda: reviewer
    ):
        response = await api.post(f'{base}/{job_id}/resume')
        assert response.status_code == 202, response.text
        resumed = response.json()
        assert [i['id'] for i in resumed['items']] == [pending.id]
        await manager.tasks[resumed['job_id']]
    assert hits == [url]
    latest = (await api.get(f'{base}/latest')).json()
    assert latest['status'] == 'completed'
    assert latest['succeeded'] == 1, latest['items']
    assert latest['items'][0]['reviewed_slots'] == 1
    await db.refresh(pending)
    assert pending.status == 'pending_human_review'
    assert (await api.post(f'{base}/{job_id}/resume')).status_code == 409
