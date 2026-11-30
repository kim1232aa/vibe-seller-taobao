"""Background per-store inventory scan jobs with durable progress and resume."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
import logging
import math
from uuid import uuid4

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.events.bus import event_bus
from app.main_3_4.persistence import Main34ScanJob
from app.main_3_4.scan_transport import (
    ScanCheckpoint,
    ScanProgressUpdate,
    load_scan_checkpoint,
)
from app.main_3_4.scanner import ScanErrorCode
from app.main_3_4.schemas import ScanRequest, ScanResponse
from app.taobao_publish.submit_contract import GateResolution

logger = logging.getLogger(__name__)


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


class ScanJobStatus(StrEnum):
    QUEUED = 'queued'
    RUNNING = 'running'
    COMPLETED = 'completed'
    HUMAN_REQUIRED = 'human_required'
    LOGIN_REQUIRED = 'login_required'
    FAILED = 'failed'
    INTERRUPTED = 'interrupted'
    CANCELLED = 'cancelled'


class ScanJobPhase(StrEnum):
    PREPARING = 'preparing'
    SCANNING_PAGES = 'scanning_pages'
    SCANNING_SHELF = 'scanning_shelf'
    RECONCILING = 'reconciling'
    DONE = 'done'


ACTIVE_SCAN_STATUSES = frozenset({
    ScanJobStatus.QUEUED,
    ScanJobStatus.RUNNING,
})
RESUMABLE_SCAN_STATUSES = frozenset({
    ScanJobStatus.HUMAN_REQUIRED,
    ScanJobStatus.LOGIN_REQUIRED,
    ScanJobStatus.FAILED,
    ScanJobStatus.INTERRUPTED,
    ScanJobStatus.CANCELLED,
})


def _compute_total_pages(
    total_items: int | None, page_size: int | None
) -> int | None:
    if total_items is None or total_items < 0:
        return None
    size = page_size if page_size and page_size > 0 else 20
    if total_items == 0:
        return 0
    return math.ceil(total_items / size)


def classify_scan_error_code(detail: str | None) -> str | None:
    if not detail:
        return None
    prefix, sep, _ = detail.partition(':')
    code = prefix.strip().upper()
    if sep and code and code.replace('_', '').isalnum():
        return code
    return None


def status_for_scan_failure(detail: str | None) -> ScanJobStatus:
    code = classify_scan_error_code(detail)
    if code == ScanErrorCode.LOGIN_REQUIRED.value:
        return ScanJobStatus.LOGIN_REQUIRED
    if code == ScanErrorCode.HUMAN_REQUIRED.value:
        return ScanJobStatus.HUMAN_REQUIRED
    return ScanJobStatus.FAILED


class ScanJobOut(BaseModel):
    job_id: str
    store_id: str
    status: ScanJobStatus
    phase: ScanJobPhase
    mode: str = 'auto'
    start_page: int = 1
    last_completed_page: int | None = None
    next_page: int | None = None
    pages_scanned: int = 0
    total_pages: int | None = None
    total_items: int | None = None
    page_size: int = 20
    persisted_count: int = 0
    gate_resolution: str | None = None
    error_code: str | None = None
    detail: str | None = None
    resumable: bool = False
    created_at: str
    updated_at: str
    completed_at: str | None = None


@dataclass
class ScanJobState:
    job_id: str
    store_id: str
    user_id: str
    mode: str = 'auto'
    start_page: int = 1
    status: ScanJobStatus = ScanJobStatus.QUEUED
    phase: ScanJobPhase = ScanJobPhase.PREPARING
    last_completed_page: int | None = None
    next_page: int | None = None
    pages_scanned: int = 0
    total_items: int | None = None
    page_size: int = 20
    persisted_count: int = 0
    gate_resolution: str | None = None
    error_code: str | None = None
    detail: str | None = None
    created_at: str = field(default_factory=_now_iso)
    updated_at: str = field(default_factory=_now_iso)
    completed_at: str | None = None
    save_lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    @classmethod
    def from_record(cls, row: Main34ScanJob) -> ScanJobState:
        return cls(
            job_id=row.id,
            store_id=row.store_id,
            user_id=row.user_id,
            mode=row.mode,
            start_page=row.start_page,
            status=ScanJobStatus(row.status),
            phase=ScanJobPhase(row.phase),
            last_completed_page=row.last_completed_page,
            next_page=row.next_page,
            pages_scanned=row.pages_scanned,
            total_items=row.total_items,
            page_size=row.page_size,
            persisted_count=row.persisted_count,
            gate_resolution=row.gate_resolution,
            error_code=row.error_code,
            detail=row.detail,
            created_at=row.created_at,
            updated_at=row.updated_at,
            completed_at=row.completed_at,
        )

    @classmethod
    def from_checkpoint(cls, ckpt: ScanCheckpoint) -> ScanJobState:
        stamp = ckpt.updated_at or _now_iso()
        return cls(
            job_id=f'checkpoint-{ckpt.store_id[:8]}',
            store_id=ckpt.store_id,
            user_id='',
            mode=ckpt.mode or 'auto',
            start_page=1,
            status=ScanJobStatus.INTERRUPTED,
            phase=ScanJobPhase.SCANNING_PAGES,
            last_completed_page=ckpt.last_completed_page,
            next_page=ckpt.next_page,
            pages_scanned=ckpt.last_completed_page or 0,
            total_items=ckpt.total_items,
            page_size=ckpt.page_size or 20,
            persisted_count=ckpt.persisted_count,
            gate_resolution=GateResolution.HUMAN_REQUIRED.value,
            error_code='SCAN_INTERRUPTED',
            detail=None,
            created_at=stamp,
            updated_at=stamp,
            completed_at=None,
        )

    def apply_progress(self, update: ScanProgressUpdate) -> None:
        self.start_page = update.start_page
        self.last_completed_page = update.last_completed_page
        self.next_page = update.next_page
        self.pages_scanned = update.pages_scanned
        self.total_items = update.total_items
        self.page_size = update.page_size or 20
        self.persisted_count = update.persisted_count
        if update.phase in {p.value for p in ScanJobPhase}:
            self.phase = ScanJobPhase(update.phase)
        self.updated_at = _now_iso()

    def snapshot(self) -> ScanJobOut:
        resumable = (
            self.status in RESUMABLE_SCAN_STATUSES
            and self.next_page is not None
            and self.next_page >= 1
        )
        return ScanJobOut(
            job_id=self.job_id,
            store_id=self.store_id,
            status=self.status,
            phase=self.phase,
            mode=self.mode,
            start_page=self.start_page,
            last_completed_page=self.last_completed_page,
            next_page=self.next_page,
            pages_scanned=self.pages_scanned,
            total_pages=_compute_total_pages(self.total_items, self.page_size),
            total_items=self.total_items,
            page_size=self.page_size,
            persisted_count=self.persisted_count,
            gate_resolution=self.gate_resolution,
            error_code=self.error_code,
            detail=self.detail,
            resumable=resumable,
            created_at=self.created_at,
            updated_at=self.updated_at,
            completed_at=self.completed_at,
        )


async def save_scan_job(db: AsyncSession, job: ScanJobState) -> None:
    stmt = insert(Main34ScanJob).values(
        id=job.job_id,
        store_id=job.store_id,
        user_id=job.user_id,
        status=job.status.value,
        phase=job.phase.value,
        mode=job.mode,
        start_page=job.start_page,
        last_completed_page=job.last_completed_page,
        next_page=job.next_page,
        pages_scanned=job.pages_scanned,
        total_items=job.total_items,
        page_size=job.page_size,
        persisted_count=job.persisted_count,
        gate_resolution=job.gate_resolution,
        error_code=job.error_code,
        detail=job.detail,
        created_at=job.created_at,
        updated_at=job.updated_at,
        completed_at=job.completed_at,
    )
    await db.execute(
        stmt.on_conflict_do_update(
            index_elements=[Main34ScanJob.id],
            set_={
                'status': stmt.excluded.status,
                'phase': stmt.excluded.phase,
                'start_page': stmt.excluded.start_page,
                'last_completed_page': stmt.excluded.last_completed_page,
                'next_page': stmt.excluded.next_page,
                'pages_scanned': stmt.excluded.pages_scanned,
                'total_items': stmt.excluded.total_items,
                'page_size': stmt.excluded.page_size,
                'persisted_count': stmt.excluded.persisted_count,
                'gate_resolution': stmt.excluded.gate_resolution,
                'error_code': stmt.excluded.error_code,
                'detail': stmt.excluded.detail,
                'updated_at': stmt.excluded.updated_at,
                'completed_at': stmt.excluded.completed_at,
            },
        )
    )
    await db.commit()


async def load_scan_job(
    db: AsyncSession, store_id: str, job_id: str
) -> Main34ScanJob | None:
    return await db.scalar(
        select(Main34ScanJob).where(
            Main34ScanJob.store_id == store_id,
            Main34ScanJob.id == job_id,
        )
    )


async def load_latest_scan_job(
    db: AsyncSession, store_id: str
) -> Main34ScanJob | None:
    return await db.scalar(
        select(Main34ScanJob)
        .where(Main34ScanJob.store_id == store_id)
        .order_by(Main34ScanJob.created_at.desc(), Main34ScanJob.id.desc())
        .limit(1)
    )


async def latest_completed_scan_at(
    db: AsyncSession, store_id: str
) -> str | None:
    return await db.scalar(
        select(Main34ScanJob.completed_at)
        .where(
            Main34ScanJob.store_id == store_id,
            Main34ScanJob.status == ScanJobStatus.COMPLETED.value,
            Main34ScanJob.completed_at.is_not(None),
        )
        .order_by(Main34ScanJob.completed_at.desc())
        .limit(1)
    )


async def resolve_store_last_scanned_at(
    db: AsyncSession, store_id: str
) -> str | None:
    from app.models.main_3_4 import Main34Item  # noqa: PLC0415

    item_ts = (
        await db.execute(
            select(Main34Item.last_scanned_at)
            .where(
                Main34Item.store_id == store_id,
                Main34Item.last_scanned_at.is_not(None),
            )
            .order_by(Main34Item.last_scanned_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    job_ts = await latest_completed_scan_at(db, store_id)
    return max((ts for ts in (item_ts, job_ts) if ts), default=None)


ScanProgressCallback = Callable[[ScanProgressUpdate], Awaitable[None]]
ScanRunner = Callable[
    [ScanRequest, ScanProgressCallback], Awaitable[ScanResponse]
]


class ScanJobManager:
    """In-process per-store scan scheduler backed by SQLite snapshots."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.session_factory = sessions
        self.jobs: dict[str, ScanJobState] = {}
        self.tasks: dict[str, asyncio.Task[None]] = {}
        self._submission = asyncio.Lock()

    def _prune_tasks(self) -> None:
        loop = asyncio.get_running_loop()
        stale = [
            key
            for key, task in self.tasks.items()
            if task.done() or task.get_loop() is not loop
        ]
        for key in stale:
            self.tasks.pop(key, None)

    def _active_job_for_store(self, store_id: str) -> ScanJobState | None:
        self._prune_tasks()
        for job_id in self.tasks:
            job = self.jobs.get(job_id)
            if (
                job is not None
                and job.store_id == store_id
                and job.status in ACTIVE_SCAN_STATUSES
            ):
                return job
        return None

    async def recover(self) -> None:
        async with self.session_factory() as db:
            rows = list(
                await db.scalars(
                    select(Main34ScanJob).where(
                        Main34ScanJob.status.in_((
                            ScanJobStatus.QUEUED.value,
                            ScanJobStatus.RUNNING.value,
                        ))
                    )
                )
            )
            now = _now_iso()
            for row in rows:
                row.status = ScanJobStatus.INTERRUPTED.value
                row.error_code = 'SERVER_INTERRUPTED'
                row.detail = (
                    '服务端重启中断了盘点，已保存的数据已保留，可继续盘点'
                )
                row.updated_at = now
                if row.next_page is None:
                    row.next_page = (
                        row.last_completed_page + 1
                        if row.last_completed_page
                        else row.start_page
                    )
            if rows:
                await db.commit()

    async def _save(self, job: ScanJobState) -> ScanJobOut:
        async with job.save_lock, self.session_factory() as db:
            await save_scan_job(db, job)
            return job.snapshot()

    async def _emit(self, job: ScanJobState) -> ScanJobOut:
        snap = await self._save(job)
        try:
            await event_bus.emit(
                'main_3_4_scan_progress',
                {
                    'job_id': snap.job_id,
                    'store_id': snap.store_id,
                    'status': snap.status.value,
                    'phase': snap.phase.value,
                    'last_completed_page': snap.last_completed_page,
                    'persisted_count': snap.persisted_count,
                },
            )
        except Exception:
            logger.debug('Failed to emit main_3_4_scan_progress', exc_info=True)
        return snap

    async def submit(
        self,
        store_id: str,
        user_id: str,
        body: ScanRequest,
        runner: ScanRunner,
    ) -> ScanJobOut:
        async with self._submission:
            existing = self._active_job_for_store(store_id)
            if existing is not None:
                return existing.snapshot()

            start_page = body.start_page
            prior_last_page: int | None = None
            prior_persisted = 0
            prior_total: int | None = None
            prior_page_size = 20
            if body.resume:
                ckpt = await load_scan_checkpoint(store_id)
                if ckpt is not None and ckpt.next_page >= 1:
                    if body.start_page == 1:
                        start_page = ckpt.next_page
                    prior_last_page = ckpt.last_completed_page
                    prior_persisted = max(0, ckpt.persisted_count)
                    prior_total = ckpt.total_items
                    prior_page_size = ckpt.page_size or 20

            job = ScanJobState(
                job_id=str(uuid4()),
                store_id=store_id,
                user_id=user_id,
                mode=body.mode,
                start_page=start_page,
                status=ScanJobStatus.QUEUED,
                phase=ScanJobPhase.PREPARING,
                last_completed_page=prior_last_page,
                next_page=start_page,
                total_items=prior_total,
                page_size=prior_page_size,
                persisted_count=prior_persisted,
            )
            snap = await self._save(job)
            self.jobs[job.job_id] = job
            self.tasks[job.job_id] = asyncio.create_task(
                self._run(job, body, runner)
            )
            return snap

    async def get(self, store_id: str, job_id: str) -> ScanJobOut | None:
        live = self.jobs.get(job_id)
        if live is not None and live.store_id == store_id:
            return live.snapshot()
        async with self.session_factory() as db:
            row = await load_scan_job(db, store_id, job_id)
            return ScanJobState.from_record(row).snapshot() if row else None

    async def get_latest(self, store_id: str) -> ScanJobOut | None:
        live = self._active_job_for_store(store_id)
        if live is not None:
            return live.snapshot()
        async with self.session_factory() as db:
            row = await load_latest_scan_job(db, store_id)
        ckpt = await load_scan_checkpoint(store_id)
        if row is not None:
            state = ScanJobState.from_record(row)
            if (
                ckpt is not None
                and ckpt.next_page >= 1
                and state.status is ScanJobStatus.COMPLETED
                and ckpt.updated_at > (state.completed_at or state.updated_at)
            ):
                return ScanJobState.from_checkpoint(ckpt).snapshot()
            if (
                ckpt is not None
                and ckpt.next_page >= 1
                and state.status in RESUMABLE_SCAN_STATUSES
            ):
                if state.next_page is None:
                    state.next_page = ckpt.next_page
                state.last_completed_page = (
                    state.last_completed_page or ckpt.last_completed_page
                )
                state.total_items = state.total_items or ckpt.total_items
                state.persisted_count = max(
                    state.persisted_count, ckpt.persisted_count
                )
            return state.snapshot()
        if ckpt is not None and ckpt.next_page >= 1:
            return ScanJobState.from_checkpoint(ckpt).snapshot()
        return None

    async def cancel(self, store_id: str, job_id: str) -> ScanJobOut | None:
        job = self.jobs.get(job_id)
        if job is None or job.store_id != store_id:
            return await self.get(store_id, job_id)
        if job.status not in ACTIVE_SCAN_STATUSES:
            return job.snapshot()
        job.status = ScanJobStatus.CANCELLED
        job.error_code = 'CANCELLED'
        job.detail = '已取消盘点，已保存的数据已保留，可随时继续'
        job.updated_at = _now_iso()
        if job.next_page is None:
            job.next_page = (
                job.last_completed_page + 1
                if job.last_completed_page
                else job.start_page
            )
        task = self.tasks.get(job_id)
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.tasks.pop(job_id, None)
        self.jobs.pop(job_id, None)
        return await self._emit(job)

    async def stop(self) -> None:
        jobs = list(self.jobs.values())
        tasks = list(self.tasks.values())
        now = _now_iso()
        for job in jobs:
            if job.status in ACTIVE_SCAN_STATUSES:
                job.status = ScanJobStatus.INTERRUPTED
                job.error_code = 'SERVER_INTERRUPTED'
                job.detail = (
                    '服务端停止中断了盘点，已保存的数据已保留，可继续盘点'
                )
                job.updated_at = now
                if job.next_page is None:
                    job.next_page = (
                        job.last_completed_page + 1
                        if job.last_completed_page
                        else job.start_page
                    )
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for job in jobs:
            if job.status is ScanJobStatus.INTERRUPTED:
                await self._save(job)
        self.tasks.clear()
        self.jobs.clear()

    async def _run(
        self, job: ScanJobState, body: ScanRequest, runner: ScanRunner
    ) -> None:
        job.status = ScanJobStatus.RUNNING
        job.updated_at = _now_iso()

        async def on_progress(update: ScanProgressUpdate) -> None:
            if job.status not in ACTIVE_SCAN_STATUSES:
                return
            job.apply_progress(update)
            await self._emit(job)

        try:
            await self._emit(job)
            result = await runner(body, on_progress)
            if job.status is ScanJobStatus.CANCELLED:
                return
            now = _now_iso()
            job.gate_resolution = result.gate_resolution
            job.last_completed_page = (
                result.last_completed_page
                if result.last_completed_page is not None
                else job.last_completed_page
            )
            if result.next_page is not None:
                job.next_page = result.next_page
            if result.total_items is not None:
                job.total_items = result.total_items
            job.persisted_count = max(
                job.persisted_count, result.persisted_count
            )
            job.detail = result.detail
            job.updated_at = now
            if result.ok:
                job.status = ScanJobStatus.COMPLETED
                job.phase = ScanJobPhase.DONE
                job.next_page = None
                job.error_code = None
                job.completed_at = result.last_scanned_at or now
            else:
                job.error_code = classify_scan_error_code(result.detail)
                job.status = status_for_scan_failure(result.detail)
                total_pg = _compute_total_pages(job.total_items, job.page_size)
                if (
                    result.next_page is None
                    and job.last_completed_page
                    and total_pg
                    and job.last_completed_page >= total_pg
                ):
                    job.next_page = total_pg
                elif job.next_page is None:
                    job.next_page = (
                        job.last_completed_page + 1
                        if job.last_completed_page
                        else job.start_page
                    )
        except asyncio.CancelledError:
            if job.status is ScanJobStatus.RUNNING:
                job.status = ScanJobStatus.INTERRUPTED
                job.error_code = 'SERVER_INTERRUPTED'
                job.detail = (
                    '服务端停止中断了盘点，已保存的数据已保留，可继续盘点'
                )
                job.updated_at = _now_iso()
        except Exception as exc:
            logger.exception(
                'main_3_4 scan job failed: store=%s job=%s',
                job.store_id[:8],
                job.job_id[:8],
            )
            job.status = ScanJobStatus.FAILED
            job.error_code = 'SCAN_EXCEPTION'
            job.detail = f'SCAN_EXCEPTION: {type(exc).__name__}'
            job.updated_at = _now_iso()
            if job.next_page is None:
                job.next_page = (
                    job.last_completed_page + 1
                    if job.last_completed_page
                    else job.start_page
                )
        finally:
            try:
                if job.status is not ScanJobStatus.CANCELLED:
                    await self._emit(job)
            finally:
                self.tasks.pop(job.job_id, None)
                self.jobs.pop(job.job_id, None)
