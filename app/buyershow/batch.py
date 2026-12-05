"""Concurrent batch orchestration with semaphore, limit, and circuit breaker."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from app.buyershow.gateway import BuyerShowError
from app.buyershow.same_conv import CancellationRegistry
from app.buyershow.schemas import BatchGenerateResponse, BuyerShowTaskOut

MAX_CONCURRENCY = 8
DEFAULT_CONCURRENCY = 1
DEFAULT_CIRCUIT_BREAKER_THRESHOLD = 5

RunOneFn = Callable[
    [str, Callable[[], bool], Callable[[], str]],
    Awaitable[BuyerShowTaskOut],
]
MarkSkippedFn = Callable[[str, str], Awaitable[BuyerShowTaskOut | None]]
MarkStoppedFn = Callable[[str], Awaitable[BuyerShowTaskOut | None]]
GetTaskFn = Callable[[str], Awaitable[BuyerShowTaskOut | None]]


def _circuit_message(threshold: int) -> str:
    return f'连续失败达到 {threshold} 次触发自动熔断，本任务未执行'


async def run_batch_generation(
    *,
    task_ids: list[str],
    run_one: RunOneFn,
    mark_skipped: MarkSkippedFn,
    mark_stopped: MarkStoppedFn,
    get_task: GetTaskFn,
    cancellation: CancellationRegistry,
    concurrency: int = DEFAULT_CONCURRENCY,
    batch_limit: int = 0,
    circuit_breaker_threshold: int = DEFAULT_CIRCUIT_BREAKER_THRESHOLD,
) -> BatchGenerateResponse:
    """Execute *task_ids* bounded by semaphore, batch limit, and circuit breaker."""
    effective_concurrency = max(
        1, min(MAX_CONCURRENCY, int(concurrency or DEFAULT_CONCURRENCY))
    )
    effective_limit = max(0, int(batch_limit or 0))
    threshold = max(0, int(circuit_breaker_threshold))
    effective_ids = (
        list(task_ids[:effective_limit])
        if effective_limit > 0
        else list(task_ids)
    )
    bound_epoch = cancellation.current_epoch()
    if not effective_ids:
        return BatchGenerateResponse(
            ok=True,
            total=0,
            succeeded_count=0,
            failed_count=0,
            skipped_count=0,
            stopped_count=0,
            circuit_broken=False,
            circuit_breaker_threshold=threshold,
            consecutive_failures=0,
            stopped=False,
            tasks=[],
        )

    sem = asyncio.Semaphore(effective_concurrency)
    consecutive_failures = 0
    circuit_broken = False
    manual_stopped = cancellation.is_stopped(bound_epoch)
    outer_cancelled = False
    fatal_exc: BuyerShowError | None = None
    outcomes: dict[int, tuple[str, BuyerShowTaskOut | None]] = {}
    worker_tasks: list[asyncio.Task[None]] = []
    cancellable_workers: set[asyncio.Task[None]] = set()

    def _batch_stopped() -> bool:
        return (
            circuit_broken
            or outer_cancelled
            or fatal_exc is not None
            or cancellation.is_stopped(bound_epoch)
        )

    def _cancel_reason() -> str:
        if cancellation.is_stopped(bound_epoch) or outer_cancelled:
            return 'cancelled'
        if circuit_broken:
            return 'circuit_breaker'
        return 'cancelled'

    def _cancel_other_workers(exclude: asyncio.Task[Any] | None) -> None:
        for wt in list(cancellable_workers):
            if wt is not exclude and not wt.done():
                wt.cancel()

    async def _finalize_cancelled(
        idx: int, tid: str
    ) -> tuple[str, BuyerShowTaskOut | None]:
        existing = await asyncio.shield(get_task(tid))
        if existing is not None and existing.status == 'succeeded':
            return 'succeeded', existing
        if (
            circuit_broken
            and not cancellation.is_stopped(bound_epoch)
            and not outer_cancelled
        ):
            out = await asyncio.shield(
                mark_skipped(tid, _circuit_message(threshold))
            )
            return 'skipped', out
        out = await asyncio.shield(mark_stopped(tid))
        return 'stopped', out

    async def _worker(idx: int, tid: str) -> None:
        nonlocal consecutive_failures, circuit_broken, manual_stopped, fatal_exc
        current = asyncio.current_task()
        if current is not None:
            cancellable_workers.add(current)
        cancellation.track_async_task(current)
        try:
            async with sem:
                if cancellation.is_stopped(bound_epoch) or outer_cancelled:
                    if current is not None:
                        cancellable_workers.discard(current)
                    manual_stopped = True
                    out = await asyncio.shield(mark_stopped(tid))
                    outcomes[idx] = ('stopped', out)
                    return
                if circuit_broken:
                    if current is not None:
                        cancellable_workers.discard(current)
                    out = await asyncio.shield(
                        mark_skipped(tid, _circuit_message(threshold))
                    )
                    outcomes[idx] = ('skipped', out)
                    return
                if fatal_exc is not None:
                    if current is not None:
                        cancellable_workers.discard(current)
                    out = await asyncio.shield(mark_stopped(tid))
                    outcomes[idx] = ('stopped', out)
                    return

                try:
                    out = await run_one(tid, _batch_stopped, _cancel_reason)
                except BuyerShowError as exc:
                    if current is not None:
                        cancellable_workers.discard(current)
                    if exc.code == 'cancelled':
                        if (
                            circuit_broken
                            and not cancellation.is_stopped(bound_epoch)
                            and not outer_cancelled
                        ):
                            out_skip = await asyncio.shield(
                                mark_skipped(tid, _circuit_message(threshold))
                            )
                            outcomes[idx] = ('skipped', out_skip)
                        else:
                            manual_stopped = True
                            rb = await asyncio.shield(get_task(tid))
                            outcomes[idx] = ('stopped', rb)
                        return

                    if exc.code == 'not_found':
                        rb = await get_task(tid)
                        if rb is None:
                            fatal_exc = exc
                            _cancel_other_workers(current)
                            return

                    consecutive_failures += 1
                    if (
                        threshold > 0
                        and consecutive_failures >= threshold
                        and not circuit_broken
                    ):
                        circuit_broken = True
                        _cancel_other_workers(current)
                    rb = await asyncio.shield(get_task(tid))
                    if rb is None:
                        fatal_exc = exc
                        _cancel_other_workers(current)
                        return
                    outcomes[idx] = ('failed', rb)
                    return

                if current is not None:
                    cancellable_workers.discard(current)
                consecutive_failures = 0
                outcomes[idx] = ('succeeded', out)
        except asyncio.CancelledError:
            status_tag, out = await _finalize_cancelled(idx, tid)
            if status_tag == 'stopped':
                manual_stopped = True
            outcomes[idx] = (status_tag, out)
            if outer_cancelled:
                raise
        finally:
            if current is not None:
                cancellable_workers.discard(current)
            cancellation.track_async_task(current, unregister=True)

    worker_tasks = [
        asyncio.create_task(_worker(idx, tid))
        for idx, tid in enumerate(effective_ids)
    ]

    try:
        results = await asyncio.gather(*worker_tasks, return_exceptions=True)
        for item in results:
            if isinstance(item, Exception):
                raise item
    except asyncio.CancelledError:
        outer_cancelled = True
        for wt in worker_tasks:
            if not wt.done():
                wt.cancel()
        await asyncio.shield(
            asyncio.gather(*worker_tasks, return_exceptions=True)
        )
        for idx, tid in enumerate(effective_ids):
            if idx not in outcomes:
                await asyncio.shield(_finalize_cancelled(idx, tid))
        raise

    if fatal_exc is not None:
        raise fatal_exc

    tasks_out: list[BuyerShowTaskOut] = []
    succeeded = 0
    failed = 0
    skipped = 0
    stopped = 0
    for idx, tid in enumerate(effective_ids):
        tag, out = outcomes.get(idx, ('', None))
        if out is None:
            out = await get_task(tid)
        if out is not None:
            tasks_out.append(out)
        if tag == 'succeeded':
            succeeded += 1
        elif tag == 'failed':
            failed += 1
        elif tag == 'skipped':
            skipped += 1
        elif tag == 'stopped':
            stopped += 1

    if cancellation.is_stopped(bound_epoch):
        manual_stopped = True

    return BatchGenerateResponse(
        ok=(
            failed == 0
            and not circuit_broken
            and not manual_stopped
            and skipped == 0
            and stopped == 0
        ),
        total=len(tasks_out),
        succeeded_count=succeeded,
        failed_count=failed,
        skipped_count=skipped,
        stopped_count=stopped,
        circuit_broken=circuit_broken,
        circuit_breaker_threshold=threshold,
        consecutive_failures=consecutive_failures,
        stopped=manual_stopped,
        tasks=tasks_out,
    )
