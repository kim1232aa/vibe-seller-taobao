"""Schedule in-process workers and keep durable workbench batch snapshots."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
import inspect
import logging
from uuid import uuid4

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.events.bus import event_bus
from app.main_3_4.batch_storage import load_batch, save_batch
from app.main_3_4.concurrency import make_loop_semaphore
from app.main_3_4.persistence import Main34BatchJob
from app.models.main_3_4 import Main34Item

logger = logging.getLogger(__name__)

BATCH_ITEM_CONCURRENCY = 5
MAX_TRACKED_JOBS = 32

_get_batch_slots = make_loop_semaphore(
    'VIBE_MAIN_3_4_BATCH_CONCURRENCY', BATCH_ITEM_CONCURRENCY
)


class BatchItemStatus(StrEnum):
    QUEUED = 'queued'
    GENERATING = 'generating'
    REVIEWING = 'reviewing'
    SUCCEEDED = 'succeeded'
    FAILED = 'failed'
    SKIPPED = 'skipped'
    INTERRUPTED = 'interrupted'


class BatchStatus(StrEnum):
    QUEUED = 'queued'
    RUNNING = 'running'
    COMPLETED = 'completed'
    CANCELLED = 'cancelled'
    INTERRUPTED = 'interrupted'


@dataclass
class BatchItem:
    id: str
    item_id: str
    status: BatchItemStatus = BatchItemStatus.QUEUED
    detail: str | None = None
    item_status: str | None = None
    review_verdict: str | None = None
    auto_retry_count: int = 0
    target_slots: int = 0
    produced_slots: int = 0
    reviewed_slots: int = 0


class BatchItemOut(BaseModel, from_attributes=True):
    id: str
    item_id: str
    status: BatchItemStatus
    detail: str | None
    item_status: str | None
    review_verdict: str | None
    auto_retry_count: int
    target_slots: int = 0
    produced_slots: int = 0
    reviewed_slots: int = 0


class BatchJobOut(BaseModel):
    job_id: str
    status: BatchStatus
    total: int
    completed: int
    succeeded: int
    failed: int
    skipped: int
    running: int = 0
    queued: int = 0
    slots_total: int = 0
    slots_completed: int = 0
    items: list[BatchItemOut]


def _item_slots_completed(item: BatchItem) -> int:
    if item.status is BatchItemStatus.SUCCEEDED:
        return item.target_slots
    if item.status is BatchItemStatus.SKIPPED or item.target_slots <= 0:
        return 0
    return min(
        item.target_slots,
        (item.produced_slots + item.reviewed_slots) // 2,
    )


@dataclass
class BatchJob:
    job_id: str
    store_id: str
    user_id: str
    items: Sequence[BatchItem]
    status: BatchStatus = BatchStatus.QUEUED
    options: dict = field(default_factory=dict)
    save_lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    @classmethod
    def from_record(cls, row: Main34BatchJob) -> BatchJob:
        return cls(
            row.id,
            row.store_id,
            row.user_id,
            [
                BatchItem(**BatchItemOut.model_validate(i).model_dump())
                for i in row.items
            ],
            BatchStatus(row.status),
            row.options,
        )

    def snapshot(self) -> BatchJobOut:
        succeeded = sum(
            i.status is BatchItemStatus.SUCCEEDED for i in self.items
        )
        failed = sum(i.status is BatchItemStatus.FAILED for i in self.items)
        skipped = sum(i.status is BatchItemStatus.SKIPPED for i in self.items)
        running = sum(
            i.status in (BatchItemStatus.GENERATING, BatchItemStatus.REVIEWING)
            for i in self.items
        )
        queued = sum(i.status is BatchItemStatus.QUEUED for i in self.items)
        return BatchJobOut(
            job_id=self.job_id,
            status=self.status,
            total=len(self.items),
            completed=succeeded + failed + skipped,
            succeeded=succeeded,
            failed=failed,
            skipped=skipped,
            running=running,
            queued=queued,
            slots_total=sum(i.target_slots for i in self.items),
            slots_completed=sum(_item_slots_completed(i) for i in self.items),
            items=[BatchItemOut.model_validate(i) for i in self.items],
        )


class BatchBusyError(Exception):
    pass


class BatchCapacityError(Exception):
    pass


NotifyProgress = Callable[[], Awaitable[None]]
ProcessItem = (
    Callable[[BatchItem], Awaitable[None]]
    | Callable[[BatchItem, NotifyProgress], Awaitable[None]]
)


def _accepts_notify(process: ProcessItem) -> bool:
    params = [
        p
        for p in inspect.signature(process).parameters.values()
        if p.kind
        in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        )
        and p.default is inspect.Parameter.empty
    ]
    return len(params) >= 2


class BatchManager:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.session_factory = sessions
        self.jobs: dict[str, BatchJob] = {}
        self.tasks: dict[str, asyncio.Task[None]] = {}
        self._submission = asyncio.Lock()

    @staticmethod
    def _interrupt(job: BatchJob) -> None:
        job.status = BatchStatus.INTERRUPTED
        for item in job.items:
            if item.status in (
                BatchItemStatus.QUEUED,
                BatchItemStatus.GENERATING,
                BatchItemStatus.REVIEWING,
            ):
                item.status = BatchItemStatus.INTERRUPTED
                item.detail = 'Server interrupted batch processing'

    async def recover(self) -> None:
        async with self.session_factory() as db:
            rows = list(
                await db.scalars(
                    select(Main34BatchJob).where(
                        Main34BatchJob.status.in_((
                            BatchStatus.QUEUED,
                            BatchStatus.RUNNING,
                        ))
                    )
                )
            )
            for row in rows:
                job = BatchJob.from_record(row)
                self._interrupt(job)
                for progress in job.items:
                    if progress.status is BatchItemStatus.INTERRUPTED:
                        current = await db.get(Main34Item, progress.id)
                        if (
                            current is not None
                            and current.store_id == job.store_id
                        ):
                            progress.item_status = current.status
                row.status = job.status
                row.items = [
                    i.model_dump(mode='json') for i in job.snapshot().items
                ]
            await db.commit()

    def _prune_tasks(self) -> None:
        loop = asyncio.get_running_loop()
        stale = [
            key
            for key, task in self.tasks.items()
            if task.done() or task.get_loop() is not loop
        ]
        for key in stale:
            self.tasks.pop(key, None)

    async def _save(self, job: BatchJob) -> BatchJobOut:
        async with job.save_lock, self.session_factory() as db:
            snapshot = job.snapshot()
            await save_batch(
                db,
                job_id=job.job_id,
                store_id=job.store_id,
                user_id=job.user_id,
                status=snapshot.status,
                items=[i.model_dump(mode='json') for i in snapshot.items],
                options=job.options,
            )
            return snapshot

    async def emit_progress(self, job: BatchJob) -> None:
        snapshot = await self._save(job)
        try:
            await event_bus.emit(
                'main_3_4_batch_progress',
                {
                    'job_id': job.job_id,
                    'slots_completed': snapshot.slots_completed,
                },
            )
        except Exception:
            logger.debug(
                'Failed to emit main_3_4_batch_progress', exc_info=True
            )

    async def submit(
        self,
        store_id: str,
        user_id: str,
        items: Sequence[BatchItem],
        process: ProcessItem,
        *,
        options: dict | None = None,
    ) -> BatchJob:
        async with self._submission:
            self._prune_tasks()
            if any(self.jobs[key].store_id == store_id for key in self.tasks):
                raise BatchBusyError
            if len(self.tasks) >= MAX_TRACKED_JOBS:
                raise BatchCapacityError
            job = BatchJob(
                str(uuid4()), store_id, user_id, items, options=options or {}
            )
            await self._save(job)
            self.jobs[job.job_id] = job
            self.tasks[job.job_id] = asyncio.create_task(
                self._run(job, process)
            )
            return job

    async def get(
        self,
        store_id: str,
        user_id: str,
        job_id: str | None = None,
    ) -> BatchJob | None:
        async with self.session_factory() as db:
            row = await load_batch(db, store_id, user_id, job_id)
            return BatchJob.from_record(row) if row is not None else None

    async def cancel(
        self, store_id: str, user_id: str, job_id: str
    ) -> BatchJob | None:
        job = self.jobs.get(job_id)
        if job is None or (job.store_id, job.user_id) != (store_id, user_id):
            return await self.get(store_id, user_id, job_id)
        if job.status not in (BatchStatus.QUEUED, BatchStatus.RUNNING):
            return job
        job.status = BatchStatus.CANCELLED
        for item in job.items:
            if item.status is BatchItemStatus.QUEUED:
                item.status = BatchItemStatus.SKIPPED
                item.detail = 'Cancelled by user'
        task = self.tasks.get(job_id)
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        for item in job.items:
            if item.status is BatchItemStatus.QUEUED:
                item.status = BatchItemStatus.SKIPPED
                item.detail = 'Cancelled by user'
        self.tasks.pop(job_id, None)
        self.jobs.pop(job_id, None)
        await self.emit_progress(job)
        return job

    async def stop(self) -> None:
        jobs = list(self.jobs.values())
        tasks = list(self.tasks.values())
        for job in jobs:
            if job.status in (BatchStatus.QUEUED, BatchStatus.RUNNING):
                self._interrupt(job)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for job in jobs:
            if job.status is BatchStatus.INTERRUPTED:
                await self.emit_progress(job)
        self.tasks.clear()
        self.jobs.clear()

    async def _run(self, job: BatchJob, process: ProcessItem) -> None:
        pending = iter(job.items)
        with_notify = _accepts_notify(process)

        async def notify() -> None:
            await self.emit_progress(job)

        async def worker() -> None:
            for item in pending:
                if job.status is BatchStatus.CANCELLED:
                    break
                async with _get_batch_slots():
                    if job.status is BatchStatus.CANCELLED:
                        break
                    try:
                        if with_notify:
                            await process(item, notify)  # type: ignore[misc]
                        else:
                            await process(item)  # type: ignore[call-arg]
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        logger.exception('3:4 batch item processing failed')
                        item.status = BatchItemStatus.FAILED
                        item.detail = 'Unexpected error during item processing'
                    await self.emit_progress(job)

        job.status = BatchStatus.RUNNING
        try:
            await self.emit_progress(job)
            async with asyncio.TaskGroup() as group:
                for _ in range(min(BATCH_ITEM_CONCURRENCY, len(job.items))):
                    group.create_task(worker())
            if job.status is BatchStatus.RUNNING:
                job.status = BatchStatus.COMPLETED
        finally:
            try:
                if job.status is BatchStatus.RUNNING:
                    self._interrupt(job)
                if job.status is not BatchStatus.CANCELLED:
                    await self.emit_progress(job)
            finally:
                self.tasks.pop(job.job_id, None)
                self.jobs.pop(job.job_id, None)
