"""Offline unit tests for Buyer Show batch concurrency, limits, circuit breaker, and stop."""

from __future__ import annotations

import asyncio
import io
import json
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
from PIL import Image
import pytest

from app import config as app_config, vision
from app.auth import get_current_user
from app.buyershow.gateway import BuyerShowError, reverse_analyze_image
from app.buyershow.same_conv import CancellationRegistry
from app.buyershow.service import BuyerShowService, get_buyershow_service
from app.main_3_4 import gateway_health
from app.routers.buyershow import router as buyershow_router

pytestmark = pytest.mark.unit


def _png_bytes(width: int = 120, height: int = 160) -> bytes:
    img = Image.new('RGB', (width, height), (60, 90, 120))
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    return buf.getvalue()


async def _seed_color_and_tasks(
    svc: BuyerShowService, count: int
) -> list[str]:
    lib = await svc.add_color_queue(name='黑色', color_id='color_black')
    assert any(q.id == 'color_black' for q in lib.queues)
    await svc.upload_color_images(
        'color_black', [('ref_black.png', _png_bytes(100, 100))]
    )
    files = [(f'item_{i}.png', _png_bytes()) for i in range(count)]
    created = await svc.upload_tasks(files, mode='single')
    return [t.task_id for t in created]


@pytest.mark.asyncio
async def test_batch_semaphore_bounds_concurrency_and_preserves_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(app_config, 'VIBE_SELLER_DIR', tmp_path)
    root = tmp_path / 'buyershow'
    active = 0
    max_active = 0
    expected_peak = 3
    peak_reached = asyncio.Event()

    async def _fake_rev(_path: Path, *, review_model=None):
        return {
            'main_color': '黑色',
            'scene_prompt_cn': '客厅桌面实拍',
            'model_used': review_model or 'test-rev',
        }

    async def _slow_gen(
        *,
        prompt: str,
        reference_paths: list[Path],
        aspect_ratio: str,
        ai_model=None,
        staging_parent=None,
    ):
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        # Hold the slot until its peers arrive, so overlap does not depend
        # on how long each task's preparation takes.
        if active >= expected_peak:
            peak_reached.set()
        await asyncio.wait_for(peak_reached.wait(), timeout=5)
        await asyncio.sleep(0.03)
        active -= 1
        return _png_bytes(540, 960), ai_model or 'test-gen'

    svc = BuyerShowService(
        root,
        reverse_fn=_fake_rev,
        generate_fn=_slow_gen,
        cancellation=CancellationRegistry(),
    )
    task_ids = await _seed_color_and_tasks(svc, 8)

    res = await svc.batch_generate(
        task_ids=task_ids, mode='single', concurrency=3
    )
    assert res.ok is True
    assert res.total == 8
    assert res.succeeded_count == 8
    assert res.failed_count == 0
    assert max_active == 3
    assert [t.task_id for t in res.tasks] == task_ids

    # Sequential concurrency=1 keeps max_active == 1
    active = 0
    max_active = 0
    expected_peak = 1
    peak_reached.clear()
    task_ids_seq = await _seed_color_and_tasks(svc, 3)
    res_seq = await svc.batch_generate(
        task_ids=task_ids_seq, mode='single', concurrency=1
    )
    assert res_seq.succeeded_count == 3
    assert max_active == 1


@pytest.mark.asyncio
async def test_batch_limit_slices_execution_and_leaves_rest_pending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(app_config, 'VIBE_SELLER_DIR', tmp_path)
    root = tmp_path / 'buyershow'
    calls: list[str] = []

    async def _fake_rev(path: Path, *, review_model=None):
        calls.append(path.name)
        return {'main_color': '黑色', 'scene_prompt_cn': '实拍场景'}

    async def _fake_gen(**_kwargs):
        return _png_bytes(540, 960), 'test-gen'

    svc = BuyerShowService(
        root,
        reverse_fn=_fake_rev,
        generate_fn=_fake_gen,
        cancellation=CancellationRegistry(),
    )
    task_ids = await _seed_color_and_tasks(svc, 7)

    res = await svc.batch_generate(
        task_ids=task_ids, mode='single', concurrency=2, batch_limit=3
    )
    assert res.ok is True
    assert res.total == 3
    assert res.succeeded_count == 3
    assert len(calls) == 3

    all_tasks = {t.task_id: t for t in await svc.list_tasks()}
    for tid in task_ids[:3]:
        assert all_tasks[tid].status == 'succeeded'
    for tid in task_ids[3:]:
        assert all_tasks[tid].status == 'pending'


@pytest.mark.asyncio
async def test_circuit_breaker_trips_at_threshold_and_marks_skipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(app_config, 'VIBE_SELLER_DIR', tmp_path)
    root = tmp_path / 'buyershow'
    gen_calls = 0

    async def _fake_rev(_path: Path, *, review_model=None):
        return {'main_color': '黑色', 'scene_prompt_cn': '场景'}

    async def _failing_gen(**_kwargs):
        nonlocal gen_calls
        gen_calls += 1
        raise BuyerShowError('generation_failed', '模拟上游超时', status_code=502)

    svc = BuyerShowService(
        root,
        reverse_fn=_fake_rev,
        generate_fn=_failing_gen,
        cancellation=CancellationRegistry(),
    )
    task_ids = await _seed_color_and_tasks(svc, 8)

    # Default threshold = 5: 5 failed, remaining 3 never execute & marked skipped
    res = await svc.batch_generate(
        task_ids=task_ids, mode='single', concurrency=1
    )
    assert res.ok is False
    assert res.circuit_broken is True
    assert res.circuit_breaker_threshold == 5
    assert res.consecutive_failures == 5
    assert res.succeeded_count == 0
    assert res.failed_count == 5
    assert res.skipped_count == 3
    assert gen_calls == 5

    for idx, t in enumerate(res.tasks):
        if idx < 5:
            assert t.status == 'failed'
            assert t.error_code == 'generation_failed'
        else:
            assert t.status == 'skipped'
            assert t.error_code == 'circuit_breaker'
            assert '熔断' in (t.error_message or '')

    status = await svc.get_status()
    assert status.failed_count == 5
    assert status.skipped_count == 3


@pytest.mark.asyncio
async def test_circuit_breaker_resets_on_success_and_works_with_concurrency(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(app_config, 'VIBE_SELLER_DIR', tmp_path)
    root = tmp_path / 'buyershow'
    seq_outcomes = [False, False, True, False, False, True, False]
    idx_counter = 0

    async def _fake_rev(_path: Path, *, review_model=None):
        return {'main_color': '黑色', 'scene_prompt_cn': '场景'}

    async def _mixed_gen(**_kwargs):
        nonlocal idx_counter
        ok = seq_outcomes[idx_counter]
        idx_counter += 1
        if not ok:
            raise BuyerShowError('generation_failed', '单次失败', status_code=502)
        return _png_bytes(540, 960), 'test-gen'

    svc = BuyerShowService(
        root,
        reverse_fn=_fake_rev,
        generate_fn=_mixed_gen,
        cancellation=CancellationRegistry(),
    )
    tids = await _seed_color_and_tasks(svc, len(seq_outcomes))
    res = await svc.batch_generate(
        task_ids=tids,
        mode='single',
        concurrency=1,
        circuit_breaker_threshold=3,
    )
    assert res.circuit_broken is False
    assert res.succeeded_count == 2
    assert res.failed_count == 5
    assert res.skipped_count == 0

    # Concurrent circuit breaker: threshold=2 with concurrency=3
    conc_calls = 0

    async def _slow_fail(**_kwargs):
        nonlocal conc_calls
        conc_calls += 1
        if conc_calls <= 2:
            await asyncio.sleep(0.01)
            raise BuyerShowError('generation_failed', '并发失败', status_code=502)
        await asyncio.sleep(0.3)
        return _png_bytes(540, 960), 'test-gen'

    svc._generate_fn = _slow_fail
    tids_conc = await _seed_color_and_tasks(svc, 7)
    res_conc = await svc.batch_generate(
        task_ids=tids_conc,
        mode='single',
        concurrency=3,
        circuit_breaker_threshold=2,
    )
    assert res_conc.circuit_broken is True
    assert res_conc.failed_count == 2
    assert res_conc.skipped_count == 5
    # Queued tasks 4..7 never entered _slow_fail
    assert conc_calls <= 3


@pytest.mark.asyncio
async def test_stop_cancels_inflight_asyncio_tasks_across_service_instances(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(app_config, 'VIBE_SELLER_DIR', tmp_path)
    root = tmp_path / 'buyershow'
    entered = asyncio.Event()
    started_count = 0
    cancelled_in_gen = 0

    async def _fake_rev(_path: Path, *, review_model=None):
        return {'main_color': '黑色', 'scene_prompt_cn': '场景'}

    async def _blocking_gen(**_kwargs):
        nonlocal started_count, cancelled_in_gen
        started_count += 1
        if started_count >= 2:
            entered.set()
        try:
            await asyncio.sleep(5.0)
        except asyncio.CancelledError:
            cancelled_in_gen += 1
            raise
        return _png_bytes(540, 960), 'test-gen'

    def _new_svc() -> BuyerShowService:
        return BuyerShowService(
            root, reverse_fn=_fake_rev, generate_fn=_blocking_gen
        )

    seed_svc = _new_svc()
    seed_svc.reset_stop_signal()
    task_ids = await _seed_color_and_tasks(seed_svc, 5)

    # Simulate per-request BuyerShowService instances (as FastAPI Depends does)
    batch_svc = _new_svc()
    stop_svc = _new_svc()
    batch_coro = batch_svc.batch_generate(
        task_ids=task_ids, mode='single', concurrency=2
    )
    batch_task = asyncio.create_task(batch_coro)

    await asyncio.wait_for(entered.wait(), timeout=2.0)
    stop_svc.stop_all_generations()

    res = await asyncio.wait_for(batch_task, timeout=2.0)
    assert res.ok is False
    assert res.stopped is True
    assert res.failed_count == 0
    assert res.stopped_count == 5
    assert cancelled_in_gen == 2
    assert started_count == 2
    for t in res.tasks:
        assert t.status == 'stopped'
        assert t.error_code == 'cancelled'

    # Resetting stop signal allows subsequent batch to run normally
    async def _fast_gen(**_kwargs):
        return _png_bytes(540, 960), 'test-gen'

    stop_svc.reset_stop_signal()
    resume_svc = BuyerShowService(
        root, reverse_fn=_fake_rev, generate_fn=_fast_gen
    )
    res_next = await resume_svc.batch_generate(
        task_ids=task_ids[:2], mode='single', concurrency=2
    )
    assert res_next.ok is True
    assert res_next.succeeded_count == 2

    # Direct asyncio.Task.cancel() on outer batch task cleans up in-flight state
    slow_svc = BuyerShowService(
        root, reverse_fn=_fake_rev, generate_fn=_blocking_gen
    )
    started_count = 0
    entered.clear()
    outer_task = asyncio.create_task(
        slow_svc.batch_generate(task_ids=task_ids[2:], mode='single', concurrency=2)
    )
    await asyncio.wait_for(entered.wait(), timeout=2.0)
    outer_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await outer_task
    final_tasks = {t.task_id: t for t in await slow_svc.list_tasks()}
    for tid in task_ids[2:]:
        assert final_tasks[tid].status == 'stopped'


def test_router_passes_batch_params_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(app_config, 'VIBE_SELLER_DIR', tmp_path)
    root = tmp_path / 'buyershow'
    calls = 0

    async def _fake_rev(_path: Path, *, review_model=None):
        return {'main_color': '黑色', 'scene_prompt_cn': '场景'}

    async def _fake_gen(**_kwargs):
        nonlocal calls
        calls += 1
        if calls <= 2:
            raise BuyerShowError('generation_failed', '连续错误', status_code=502)
        return _png_bytes(540, 960), 'test-gen'

    svc = BuyerShowService(
        root,
        reverse_fn=_fake_rev,
        generate_fn=_fake_gen,
        cancellation=CancellationRegistry(),
    )
    app = FastAPI()
    app.include_router(buyershow_router)
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id='u-1', username='tester', role='admin'
    )
    app.dependency_overrides[get_buyershow_service] = lambda: svc

    with TestClient(app) as client:
        colors = client.get('/api/buyershow/colors').json()['queues']
        black_id = next(q['id'] for q in colors if q['name'] == '黑色')
        client.post(
            f'/api/buyershow/colors/{black_id}/images',
            files=[('files', ('b.png', _png_bytes(), 'image/png'))],
        )
        up = client.post(
            '/api/buyershow/tasks/upload',
            files=[
                ('files', (f'src_{i}.png', _png_bytes(), 'image/png'))
                for i in range(6)
            ],
            data={'mode': 'single'},
        )
        tids = [t['task_id'] for t in up.json()]

        res = client.post(
            '/api/buyershow/tasks/batch-generate',
            json={
                'task_ids': tids,
                'mode': 'single',
                'concurrency': 1,
                'batch_limit': 4,
                'circuit_breaker_threshold': 2,
            },
        )
        assert res.status_code == 200
        body = res.json()
        assert body['total'] == 4
        assert body['failed_count'] == 2
        assert body['skipped_count'] == 2
        assert body['circuit_broken'] is True
        assert body['circuit_breaker_threshold'] == 2


@pytest.mark.asyncio
async def test_concurrent_reverse_uses_gateway_health_and_cooldown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(vision, 'VISION_CONFIG_PATH', tmp_path / 'vision.json')
    monkeypatch.setattr(app_config, 'VIBE_SELLER_DIR', tmp_path)
    monkeypatch.setattr(
        gateway_health, 'COOLDOWN_PATH', tmp_path / 'cooldowns.json'
    )
    gateway_health.reset_default_coordinator()
    monkeypatch.setenv('MAGPIE_BASE_URL', 'https://gateway.example.com')
    monkeypatch.setenv('MAGPIE_API_KEY', 'sk-quota-key-1,sk-healthy-key-2')

    img_path = tmp_path / 'sample.png'
    img_path.write_bytes(_png_bytes())

    seen_auth: list[str] = []

    async def _handler(request: httpx.Request) -> httpx.Response:
        auth = request.headers.get('Authorization', '')
        seen_auth.append(auth)
        if auth == 'Bearer sk-quota-key-1':
            return httpx.Response(
                429,
                json={
                    'error': {
                        'code': 'file_upload_throttled',
                        'message': '文件上传上限',
                    }
                },
            )
        return httpx.Response(
            200,
            json={
                'choices': [
                    {
                        'message': {
                            'content': json.dumps(
                                {'主色调': '黑色', '中文场景提示词': '桌面'}
                            )
                        }
                    }
                ]
            },
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(_handler)
    ) as client:
        results = await asyncio.gather(
            *[
                reverse_analyze_image(
                    img_path, review_model='auto/qwen4-max', client=client
                )
                for _ in range(4)
            ]
        )
    assert len(results) == 4
    # Key 1 cooled down on first 429; subsequent calls went straight to key 2
    assert seen_auth.count('Bearer sk-quota-key-1') <= 4
    assert seen_auth.count('Bearer sk-healthy-key-2') >= 4
    coord = gateway_health.get_default_coordinator()
    assert coord.is_blocked(gateway_health.key_identity('sk-quota-key-1'))
    assert not coord.is_blocked(
        gateway_health.key_identity('sk-healthy-key-2')
    )
    gateway_health.reset_default_coordinator()
