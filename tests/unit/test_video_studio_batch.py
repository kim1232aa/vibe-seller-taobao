"""Tests for the 10-step batch state machine, crash-recovery & Stage7 claim."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from app.auth import get_current_user
from app.routers.video_studio import (
    get_batch_service,
    router as video_studio_router,
)
from app.video_studio import VideoStudioError
from app.video_studio.batch_models import (
    PIPELINE_STEPS,
    BatchImage,
    BatchItem,
    BatchItemStatus,
    BatchJob,
    BatchStartOptions,
    BatchStep,
    err_step_unavailable,
    normalize_links,
    to_public_job,
    validate_batch_job,
)
from app.video_studio.batch_service import (
    BatchProductionRunner,
    BatchService,
    checkpoint_item,
    use_checkpointer,
)
from app.video_studio.batch_store import BatchStore

pytestmark = pytest.mark.unit


def _valid_job() -> BatchJob:
    return BatchJob(
        id='batch_1234abcd',
        status='running',
        output_dir=str(Path('/tmp/output').resolve()),
        model='seedance-2.5',
        ratio='9:16',
        duration='30',
        concurrency=1,
        images=[BatchImage(file='prod.jpg', original_name='prod.jpg', size_bytes=100)],
        items=[
            BatchItem(
                url='https://www.tiktok.com/@user/video/1000000000000000001',
                project_id='p_20261011_01020304',
                status=BatchItemStatus.RUNNING.value,
                step=BatchStep.STAGE1.value,
                done=[BatchStep.CREATE.value, BatchStep.RESOLVE.value],
                task_id='tk_1',
            )
        ],
    )


def test_batch_store_validates_monotonic_done_concurrency_images_and_corrupt_json(
    tmp_path: Path,
) -> None:
    store = BatchStore(tmp_path / 'batch-job.json')
    assert store.load() is None

    # Update on missing store returns 404 BATCH_NOT_FOUND
    with pytest.raises(VideoStudioError) as missing_err:
        store.update(lambda j: j)
    assert missing_err.value.code == 'BATCH_NOT_FOUND'
    assert missing_err.value.status_code == 404

    # Corrupt file is never overwritten
    corrupt_path = tmp_path / 'corrupt.json'
    corrupt_path.write_text('{ broken json', encoding='utf-8')
    corrupt_store = BatchStore(corrupt_path)
    with pytest.raises(VideoStudioError) as read_err:
        corrupt_store.load()
    assert read_err.value.code == 'BATCH_READ_FAILED'
    assert read_err.value.status_code == 500
    assert corrupt_path.read_text(encoding='utf-8') == '{ broken json'

    # Validation edge cases
    bad_order = _valid_job()
    bad_order.items[0].done = [BatchStep.RESOLVE.value, BatchStep.CREATE.value]
    with pytest.raises(VideoStudioError) as ord_err:
        validate_batch_job(bad_order)
    assert ord_err.value.code == 'BATCH_JOB_INVALID'

    dup_step = _valid_job()
    dup_step.items[0].done = [BatchStep.CREATE.value, BatchStep.CREATE.value]
    with pytest.raises(VideoStudioError):
        validate_batch_job(dup_step)

    too_many_imgs = _valid_job()
    too_many_imgs.images = [BatchImage(file=f'i{i}.jpg') for i in range(10)]
    with pytest.raises(VideoStudioError) as img_err:
        validate_batch_job(too_many_imgs)
    assert img_err.value.code == 'PRODUCT_IMAGE_LIMIT'

    bad_conc = _valid_job()
    bad_conc.concurrency = 4
    with pytest.raises(VideoStudioError) as conc_err:
        validate_batch_job(bad_conc)
    assert conc_err.value.code == 'BATCH_JOB_INVALID'

    # Save & public redaction
    good = _valid_job()
    store.save(good)
    loaded = store.load()
    assert loaded is not None
    loaded.items[0].note = 'mutated-local-copy'
    assert store.load().items[0].note != 'mutated-local-copy'

    pub = to_public_job(good)
    assert pub is not None
    dumped = pub.model_dump(mode='json')
    assert 'images' not in dumped
    assert 'task_id' not in dumped['items'][0]
    assert 'done' not in dumped['items'][0]
    assert pub.current == 0


def test_normalize_links_deduplicates_and_filters_unsupported() -> None:
    raw = '\n'.join([
        'https://www.tiktok.com/@u/video/123?a=1#frag',
        'https://www.tiktok.com/@u/video/123/',
        'https://v.douyin.com/abc/',
        'https://youtube.com/watch?v=1',
        'http://localhost/video/1',
        'http://127.0.0.1/video/1',
    ])
    got = normalize_links(raw)
    assert got == [
        'https://www.tiktok.com/@u/video/123?a=1',
        'https://v.douyin.com/abc',
    ]


@pytest.mark.asyncio
async def test_batch_service_conflict_stop_resume_shutdown_and_checkpoints(
    tmp_path: Path,
) -> None:
    store = BatchStore(tmp_path / 'batch-job.json')
    out_dir = str(tmp_path / 'out')

    # 1. Checkpoint immediately persists TaskID mid-step & every step persists before next
    seen_before: list[str] = []
    checkpoint_verified = False

    async def _runner(step: BatchStep, item: BatchItem, job: BatchJob) -> None:
        nonlocal checkpoint_verified
        del job
        disk = store.load()
        assert disk is not None
        assert disk.items[0].status == BatchItemStatus.RUNNING.value
        assert disk.items[0].step == step.value
        assert step.value not in disk.items[0].done
        assert disk.items[0].done == list(seen_before)
        if step == BatchStep.STAGE7:
            await checkpoint_item(lambda it: setattr(it, 'task_id', 's7_mid_1'))
            mid = store.load()
            assert mid is not None and mid.items[0].task_id == 's7_mid_1'
            checkpoint_verified = True
        seen_before.append(step.value)

    svc = BatchService(store, _runner)
    pub = await svc.start(
        BatchStartOptions(
            output_dir=out_dir,
            urls=['https://www.tiktok.com/@u/video/1000000000000000001'],
        )
    )
    assert pub.concurrency == 1
    await svc.wait()
    assert checkpoint_verified is True
    final_job = store.load()
    assert final_job is not None and final_job.status == 'done'
    assert final_job.items[0].done == [s.value for s in PIPELINE_STEPS]

    # Stop on terminal 'done' job must not mutate stop_requested
    stopped_terminal = await svc.stop()
    assert stopped_terminal.status == 'done'
    assert stopped_terminal.stop_requested is False

    # 2. Single-batch mutual exclusion + Stop + Resume skips completed steps
    started_evt = asyncio.Event()
    release_evt = asyncio.Event()
    executed_after_resume: list[str] = []

    async def _blocking_runner(
        step: BatchStep, item: BatchItem, job: BatchJob
    ) -> None:
        del job
        if step == BatchStep.RESOLVE and not release_evt.is_set():
            started_evt.set()
            await release_evt.wait()
        executed_after_resume.append(f'{item.url[-1]}:{step.value}')

    svc2 = BatchService(BatchStore(tmp_path / 'batch2.json'), _blocking_runner)
    await svc2.start(
        BatchStartOptions(
            output_dir=out_dir,
            concurrency=2,
            urls=[
                'https://www.tiktok.com/@u/video/1',
                'https://www.tiktok.com/@u/video/2',
                'https://www.tiktok.com/@u/video/3',
            ],
        )
    )
    await started_evt.wait()

    with pytest.raises(VideoStudioError) as conflict:
        await svc2.start(
            BatchStartOptions(
                output_dir=out_dir,
                urls=['https://www.tiktok.com/@u/video/4'],
            )
        )
    assert conflict.value.code == 'BATCH_CONFLICT'
    assert conflict.value.status_code == 409

    await svc2.stop()
    await svc2.wait()
    stopped_job = svc2.store.load()
    assert stopped_job is not None and stopped_job.status == 'stopped'
    assert all(
        it.status == BatchItemStatus.STOPPED.value for it in stopped_job.items
    )

    # Resume executes from stopped state without re-running 'create' on items that finished 'create'
    release_evt.set()
    executed_after_resume.clear()
    await svc2.resume()
    await svc2.wait()
    resumed_job = svc2.store.load()
    assert resumed_job is not None and resumed_job.status == 'done'
    assert '1:create' not in executed_after_resume
    assert '1:save' in executed_after_resume

    # Shutdown rejects subsequent start & resume with 503 SERVICE_STOPPED
    await svc2.shutdown()
    with pytest.raises(VideoStudioError) as shut_err:
        await svc2.start(
            BatchStartOptions(
                output_dir=out_dir,
                urls=['https://www.tiktok.com/@u/video/9'],
            )
        )
    assert shut_err.value.code == 'SERVICE_STOPPED'
    assert shut_err.value.status_code == 503


@pytest.mark.asyncio
async def test_batch_runner_stage7_claim_timeout_and_product_bounds(
    tmp_path: Path,
) -> None:
    upload_dir = tmp_path / 'uploads'
    upload_dir.mkdir()
    real_img = upload_dir / 'prod.jpg'
    real_img.write_bytes(b'jpg-bytes')
    outside_img = tmp_path / 'outside.jpg'
    outside_img.write_bytes(b'secret')

    now_dt = datetime(2026, 12, 3, 10, 0, 0, tzinfo=UTC)
    clock_state = {'now': now_dt}

    submit_calls = 0
    find_calls = 0

    async def _find_unfinished(_pid: str) -> str | None:
        nonlocal find_calls
        find_calls += 1
        return 'claimed_s7_task_007'

    async def _submit(_pid: str, _req: dict) -> str:
        nonlocal submit_calls
        submit_calls += 1
        return 'fresh_s7_task'

    async def _get_done(_pid: str, tid: str) -> dict:
        assert tid == 'claimed_s7_task_007'
        return {'status': 'done'}

    runner = BatchProductionRunner(
        upload_dir=upload_dir,
        stage7_find_unfinished=_find_unfinished,
        stage7_submit=_submit,
        stage7_get_job=_get_done,
        stage7_save=None,
        poll_interval_s=0.001,
        clock=lambda: clock_state['now'],
    )
    assert runner.poll_timeout_s == 1200.0
    default_runner = BatchProductionRunner(
        upload_dir=upload_dir,
        stage7_submit=_submit,
        stage7_get_job=_get_done,
    )
    assert default_runner.poll_interval_s == 2.0

    store = BatchStore(tmp_path / 'batch_runner.json')
    out_dir = str(tmp_path / 'out')
    job = BatchJob(
        id='batch_abcdef01',
        status='running',
        output_dir=out_dir,
        items=[
            BatchItem(
                url='https://www.tiktok.com/@u/video/1',
                project_id='p_20261203_abcdef01',
            )
        ],
    )
    store.save(job)

    # Unavailable step raises 501 BATCH_STEP_UNAVAILABLE
    with pytest.raises(VideoStudioError) as unavail:
        await runner.run_step(BatchStep.STAGE1, job.items[0], job)
    assert unavail.value.code == 'BATCH_STEP_UNAVAILABLE'
    assert unavail.value.status_code == 501

    # Product traversal rejected
    bad_job = job.clone()
    bad_job.images = [BatchImage(file='../outside.jpg')]
    with pytest.raises(VideoStudioError) as trav:
        await runner.run_step(BatchStep.PRODUCTS, bad_job.items[0], bad_job)
    assert trav.value.code == 'BATCH_IMAGE_PATH_INVALID'

    # Symlink rejected when OS allows symlink creation
    sym_path = upload_dir / 'sym.jpg'
    try:
        sym_path.symlink_to(outside_img)
    except OSError:
        sym_path = None
    if sym_path is not None:
        sym_job = job.clone()
        sym_job.images = [BatchImage(file='sym.jpg')]
        with pytest.raises(VideoStudioError) as sym_err:
            await runner.run_step(BatchStep.PRODUCTS, sym_job.items[0], sym_job)
        assert sym_err.value.code == 'BATCH_IMAGE_PATH_INVALID'

    # Stage7 crash-window claim before Submit -> checkpoints task_id & skips Submit
    saved_cp: list[str] = []

    async def _fake_cp(mutate) -> None:
        mutate(job.items[0])
        saved_cp.append(job.items[0].task_id)

    with use_checkpointer(_fake_cp):
        await runner.run_step(BatchStep.STAGE7, job.items[0], job)
    assert find_calls == 1
    assert submit_calls == 0
    assert saved_cp == ['claimed_s7_task_007']

    # Stage7 20-minute timeout preserves task_id
    async def _get_always_running(_pid: str, _tid: str) -> dict:
        clock_state['now'] = clock_state['now'] + timedelta(minutes=21)
        return {'status': 'running'}

    timeout_runner = BatchProductionRunner(
        upload_dir=upload_dir,
        stage7_submit=_submit,
        stage7_get_job=_get_always_running,
        poll_interval_s=0.001,
        clock=lambda: clock_state['now'],
    )
    timeout_item = BatchItem(
        url='https://www.tiktok.com/@u/video/1',
        project_id='p_20261203_abcdef01',
        task_id='existing_t_99',
    )
    with pytest.raises(VideoStudioError) as to_err:
        await timeout_runner.run_step(BatchStep.STAGE7, timeout_item, job)
    assert to_err.value.code == 'STAGE7_POLL_TIMEOUT'
    assert to_err.value.status_code == 504
    assert timeout_item.task_id == 'existing_t_99'


def test_batch_router_endpoints(tmp_path: Path) -> None:
    store = BatchStore(tmp_path / 'api_batch.json')

    async def _fast_runner(step: BatchStep, item: BatchItem, job: BatchJob) -> None:
        del job
        if step == BatchStep.STAGE6:
            raise err_step_unavailable(step.value)
        if step == BatchStep.SAVE:
            item.file = str(tmp_path / 'out.mp4')

    svc = BatchService(store, _fast_runner)
    app = FastAPI()
    app.include_router(video_studio_router)
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id='u-1', username='tester', role='admin'
    )
    app.dependency_overrides[get_batch_service] = lambda: svc

    with TestClient(app) as client:
        assert client.get('/api/video-studio/batch/current').json() is None
        res = client.post(
            '/api/video-studio/batch/start',
            json={
                'output_dir': str(tmp_path / 'out'),
                'urls': ['https://www.tiktok.com/@u/video/1000000000000000001'],
            },
        )
        assert res.status_code == 200
        assert res.json()['concurrency'] == 1
        assert 'items' in res.json()
