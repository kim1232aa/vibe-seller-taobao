"""Durable, store-isolated multi-item multi-slot Material Center batch jobs."""

from __future__ import annotations

import asyncio
from contextlib import nullcontext
from dataclasses import dataclass, field
import logging
from uuid import uuid4

from fastapi import (
    APIRouter,
    Depends,
    FastAPI,
    HTTPException,
    Request,
    Response,
)
from sqlalchemy import desc, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.auth import get_current_user
from app.database import async_session, engine as default_engine, get_db
from app.events.bus import event_bus
from app.main_3_4.repository import require_taobao_store
from app.material_center.batch_helpers import (
    ACTIVE_JOB_STATUSES,
    ACTIVE_SLOT_STATUSES,
    canonical_slot_types,
    check_slot_valid_artifact,
    claim_material_item as claim_material_item,
    execute_batch_slot,
    interrupt_batch_row,
    rebuild_resume_slots,
    resolve_store_items,
    serialize_batch_job,
)
from app.material_center.generation_options import resolve_generation_preset
from app.material_center.schemas import (
    MaterialBatchCreateRequest,
    MaterialBatchJobOut,
    MaterialBatchResumeRequest,
    MaterialBatchSlotType,
)
from app.material_center.service_helpers import (
    load_item_and_candidates,
    now_iso,
    resolve_generation_provider,
)
from app.material_center.spec import MaterialSpecError, MaterialType
from app.models.material_center import (
    MaterialCenterBatchJob,
)
from app.models.store import Store
from app.models.user import User

logger = logging.getLogger(__name__)


@dataclass
class _ActiveRun:
    job_id: str
    store_id: str
    stop_requested: bool = False
    task: asyncio.Task[None] | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class MaterialCenterBatchManager:
    """In-process coordinator backed by SQLite MaterialCenterBatchJob rows."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.session_factory = sessions
        self._active: dict[str, _ActiveRun] = {}
        self._submission = asyncio.Lock()

    def _prune_active(self) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        stale = [
            jid
            for jid, run in self._active.items()
            if run.task is not None
            and (
                run.task.done()
                or (loop is not None and run.task.get_loop() is not loop)
            )
        ]
        for jid in stale:
            self._active.pop(jid, None)

    def _has_active_run(self, store_id: str) -> bool:
        return any(
            run.store_id == store_id
            for run in self._active.values()
            if run.task is None or not run.task.done()
        )

    async def _emit(self, out: MaterialBatchJobOut) -> None:
        try:
            await event_bus.emit(
                'material_center_batch_progress',
                {
                    'store_id': out.store_id,
                    'job_id': out.job_id,
                    'status': out.status,
                    'completed': out.completed,
                    'total': out.total,
                },
            )
        except Exception:
            logger.debug(
                'Failed to emit material_center_batch_progress', exc_info=True
            )

    async def recover(self) -> None:
        now = now_iso()
        async with self.session_factory() as db:
            table = await db.scalar(
                text(
                    'SELECT 1 FROM sqlite_master '
                    "WHERE type='table' AND name='material_center_batch_jobs'"
                )
            )
            if table is None:
                return
            rows = list(
                await db.scalars(
                    select(MaterialCenterBatchJob).where(
                        MaterialCenterBatchJob.status.in_(ACTIVE_JOB_STATUSES)
                    )
                )
            )
            if not rows:
                return
            for row in rows:
                interrupt_batch_row(row, now)
            await db.commit()

    async def stop(self) -> None:
        runs = list(self._active.values())
        tasks = [
            r.task for r in runs if r.task is not None and not r.task.done()
        ]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        await self.recover()
        self._active.clear()

    async def get_latest(self, store_id: str) -> MaterialBatchJobOut | None:
        async with self.session_factory() as db:
            row = await db.scalar(
                select(MaterialCenterBatchJob)
                .where(MaterialCenterBatchJob.store_id == store_id)
                .order_by(
                    desc(MaterialCenterBatchJob.created_at),
                    desc(MaterialCenterBatchJob.id),
                )
                .limit(1)
            )
            return serialize_batch_job(row) if row is not None else None

    async def get(
        self, store_id: str, job_id: str
    ) -> MaterialBatchJobOut | None:
        async with self.session_factory() as db:
            row = await db.scalar(
                select(MaterialCenterBatchJob).where(
                    MaterialCenterBatchJob.id == job_id,
                    MaterialCenterBatchJob.store_id == store_id,
                )
            )
            return serialize_batch_job(row) if row is not None else None

    async def _validate_options(
        self,
        slot_types: list[MaterialBatchSlotType],
        body: MaterialBatchCreateRequest,
    ) -> None:
        if any(s != 'copy' for s in slot_types):
            await asyncio.to_thread(resolve_generation_provider, body.ai_model)
        if 'scene' in slot_types:
            await resolve_generation_preset(
                MaterialType.SCENE,
                body.preset_slot_id,
                body.preset_context,
                body.text_mode,
                [b.model_dump() for b in body.text_blocks],
            )
        elif 'white_bg' in slot_types and body.preset_slot_id == 'sku_01':
            await resolve_generation_preset(
                MaterialType.WHITE_BG,
                body.preset_slot_id,
                body.preset_context,
                'none',
                [],
            )

    async def create_job(
        self,
        store: Store,
        user_id: str,
        body: MaterialBatchCreateRequest,
    ) -> MaterialBatchJobOut:
        slot_types = canonical_slot_types(body.slot_types)
        if not slot_types:
            raise HTTPException(
                status_code=400, detail='请至少选择一个卡位类型'
            )
        try:
            await self._validate_options(slot_types, body)
        except MaterialSpecError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        async with self._submission:
            self._prune_active()
            if self._has_active_run(store.id):
                raise HTTPException(
                    status_code=409,
                    detail='当前店铺已有正在执行的素材批量任务，请等待或先停止',
                )
            async with self.session_factory() as db:
                existing_active = await db.scalar(
                    select(MaterialCenterBatchJob.id).where(
                        MaterialCenterBatchJob.store_id == store.id,
                        MaterialCenterBatchJob.status.in_(ACTIVE_JOB_STATUSES),
                    )
                )
                if existing_active is not None:
                    raise HTTPException(
                        status_code=409,
                        detail='当前店铺已有未结束的素材批量任务，请恢复或先停止',
                    )
                items = await resolve_store_items(db, store.id, body.item_ids)
                now = now_iso()
                slots = [
                    {
                        'slot_key': f'{item.item_id}:{st}',
                        'center_item_id': item.id,
                        'item_id': item.item_id,
                        'item_title': item.title,
                        'slot_type': st,
                        'status': 'queued',
                        'candidate_id': None,
                        'skipped_reason': None,
                        'error': None,
                        'started_at': None,
                        'finished_at': None,
                        **(
                            {'force_regen': True}
                            if not body.only_pending
                            else {}
                        ),
                    }
                    for item in items
                    for st in slot_types
                ]
                options = body.model_dump(
                    exclude={'item_ids', 'slot_types'}, mode='json'
                )
                row = MaterialCenterBatchJob(
                    id=str(uuid4()),
                    store_id=store.id,
                    user_id=user_id,
                    status='queued',
                    only_pending=bool(body.only_pending),
                    stop_requested=False,
                    current_slot_key=None,
                    slot_types=list(slot_types),
                    options=options,
                    slots=slots,
                    created_at=now,
                    updated_at=now,
                )
                db.add(row)
                await db.commit()
                await db.refresh(row)
                out = serialize_batch_job(row)

            run = _ActiveRun(job_id=out.job_id, store_id=store.id)
            self._active[out.job_id] = run
            run.task = asyncio.create_task(self._run_job(run))
        await self._emit(out)
        return out

    async def stop_job(self, store_id: str, job_id: str) -> MaterialBatchJobOut:
        run = self._active.get(job_id)
        if run is not None and run.store_id == store_id:
            run.stop_requested = True

        now = now_iso()
        async with self.session_factory() as db:
            row = await db.scalar(
                select(MaterialCenterBatchJob).where(
                    MaterialCenterBatchJob.id == job_id,
                    MaterialCenterBatchJob.store_id == store_id,
                )
            )
            if row is None:
                raise HTTPException(status_code=404, detail='批量任务不存在')
            if row.status in ACTIVE_JOB_STATUSES:
                row.stop_requested = True
                if (
                    run is not None
                    and run.task is not None
                    and not run.task.done()
                ):
                    row.status = 'stopping'
                else:
                    row.status = 'stopped'
                    row.current_slot_key = None
                    row.finished_at = now
                    row.slots = [
                        {**dict(s), 'status': 'stopped', 'finished_at': now}
                        if s.get('status') in ACTIVE_SLOT_STATUSES
                        else dict(s)
                        for s in (row.slots or [])
                    ]
                row.updated_at = now
                await db.commit()
                await db.refresh(row)
            out = serialize_batch_job(row)
        await self._emit(out)
        return out

    async def resume_job(
        self,
        store: Store,
        job_id: str,
        body: MaterialBatchResumeRequest,
    ) -> MaterialBatchJobOut:
        async with self._submission:
            self._prune_active()
            if self._has_active_run(store.id):
                raise HTTPException(
                    status_code=409,
                    detail='当前店铺已有正在执行的素材批量任务，请等待或先停止',
                )
            async with self.session_factory() as db:
                row = await db.scalar(
                    select(MaterialCenterBatchJob).where(
                        MaterialCenterBatchJob.id == job_id,
                        MaterialCenterBatchJob.store_id == store.id,
                    )
                )
                if row is None:
                    raise HTTPException(
                        status_code=404, detail='批量任务不存在'
                    )
                if row.status in ACTIVE_JOB_STATUSES:
                    raise HTTPException(
                        status_code=409, detail='批量任务仍在运行中'
                    )
                active_other = await db.scalar(
                    select(MaterialCenterBatchJob.id).where(
                        MaterialCenterBatchJob.store_id == store.id,
                        MaterialCenterBatchJob.id != job_id,
                        MaterialCenterBatchJob.status.in_(ACTIVE_JOB_STATUSES),
                    )
                )
                if active_other is not None:
                    raise HTTPException(
                        status_code=409,
                        detail='当前店铺已有其他未结束的批量任务',
                    )

                now = now_iso()
                only_pending = bool(body.only_pending)
                (
                    rebuilt,
                    queued_count,
                    was_redo_all,
                ) = await rebuild_resume_slots(
                    db, store.id, row, only_pending=only_pending
                )

                row.slots = rebuilt
                row.only_pending = only_pending and not was_redo_all
                row.stop_requested = False
                row.current_slot_key = None
                row.error = None
                row.updated_at = now
                if queued_count == 0:
                    row.status = 'completed'
                    row.finished_at = now
                    await db.commit()
                    await db.refresh(row)
                    out = serialize_batch_job(row)
                    await self._emit(out)
                    return out

                row.status = 'queued'
                row.finished_at = None
                await db.commit()
                await db.refresh(row)
                out = serialize_batch_job(row)

            run = _ActiveRun(job_id=out.job_id, store_id=store.id)
            self._active[out.job_id] = run
            run.task = asyncio.create_task(self._run_job(run))
        await self._emit(out)
        return out

    async def _finalize_stopped(
        self, run: _ActiveRun, idx_from: int = 0
    ) -> MaterialBatchJobOut | None:
        now = now_iso()
        async with run.lock, self.session_factory() as db:
            row = await db.get(MaterialCenterBatchJob, run.job_id)
            if row is None:
                return None
            slots = [dict(s) for s in (row.slots or [])]
            for idx in range(idx_from, len(slots)):
                if slots[idx].get('status') in ACTIVE_SLOT_STATUSES:
                    slots[idx]['status'] = 'stopped'
                    slots[idx]['finished_at'] = now
            row.slots = slots
            row.status = 'stopped'
            row.stop_requested = True
            row.current_slot_key = None
            row.updated_at = now
            row.finished_at = now
            await db.commit()
            await db.refresh(row)
            out = serialize_batch_job(row)
        await self._emit(out)
        return out

    async def _mark_slot_terminal(
        self,
        run: _ActiveRun,
        idx: int,
        *,
        status: str,
        candidate_id: str | None = None,
        skipped_reason: str | None = None,
        error: str | None = None,
        item_id: str | None = None,
        slot_session: AsyncSession | None = None,
    ) -> MaterialBatchJobOut | None:
        now = now_iso()
        session_scope = (
            self.session_factory()
            if slot_session is None
            else nullcontext(slot_session)
        )
        async with run.lock, session_scope as db:
            row = await db.get(MaterialCenterBatchJob, run.job_id)
            if row is None:
                if slot_session is not None:
                    await db.rollback()
                return None
            if error and item_id:
                try:
                    item_row, _ = await load_item_and_candidates(
                        db, run.store_id, item_id
                    )
                    item_row.last_error = error[:500]
                    item_row.updated_at = now
                except HTTPException:
                    pass
            slots = [dict(s) for s in (row.slots or [])]
            slot = dict(slots[idx])
            slot['status'] = status
            slot['finished_at'] = now
            slot.pop('force_regen', None)
            if candidate_id is not None or status == 'succeeded':
                slot['candidate_id'] = candidate_id
            if skipped_reason is not None:
                slot['skipped_reason'] = skipped_reason
            slot['error'] = error[:500] if error else None
            slots[idx] = slot
            row.slots = slots
            row.current_slot_key = None
            row.updated_at = now
            await db.commit()
            await db.refresh(row)
            if run.stop_requested or row.stop_requested:
                run.stop_requested = True
            return serialize_batch_job(row)

    async def _run_job(self, run: _ActiveRun) -> None:
        try:
            async with run.lock, self.session_factory() as db:
                row = await db.get(MaterialCenterBatchJob, run.job_id)
                if row is None:
                    return
                if run.stop_requested or row.stop_requested:
                    run.stop_requested = True
                else:
                    row.status = 'running'
                    row.updated_at = now_iso()
                    await db.commit()
                    await db.refresh(row)
                    await self._emit(serialize_batch_job(row))
                slot_count = len(row.slots or [])
                only_pending = bool(row.only_pending)
                options = dict(row.options or {})

            if run.stop_requested:
                await self._finalize_stopped(run, 0)
                return

            for idx in range(slot_count):
                prepare_out: MaterialBatchJobOut | None = None
                skip_reason: tuple[str | None, str | None] | None = None
                fail_msg: str | None = None
                item_id = ''
                slot_type = ''
                async with run.lock, self.session_factory() as db:
                    row = await db.get(MaterialCenterBatchJob, run.job_id)
                    if row is None:
                        return
                    if run.stop_requested or row.stop_requested:
                        run.stop_requested = True
                        break
                    slots = [dict(s) for s in (row.slots or [])]
                    slot = slots[idx]
                    if slot.get('status') != 'queued':
                        continue

                    item_id = str(slot['item_id'])
                    slot_type = str(slot['slot_type'])
                    store = await db.get(Store, run.store_id)
                    if store is None:
                        fail_msg = '店铺不存在'
                    else:
                        try:
                            item, cands = await load_item_and_candidates(
                                db, run.store_id, item_id
                            )
                        except HTTPException as exc:
                            fail_msg = str(exc.detail)
                        else:
                            if only_pending and not slot.get('force_regen'):
                                (
                                    valid,
                                    cid,
                                    reason,
                                ) = await check_slot_valid_artifact(
                                    item, cands, slot_type
                                )
                                if valid:
                                    skip_reason = (cid, reason)
                            if fail_msg is None and skip_reason is None:
                                now = now_iso()
                                slot['status'] = 'running'
                                slot['started_at'] = now
                                slot['error'] = None
                                slots[idx] = slot
                                row.slots = slots
                                row.current_slot_key = slot['slot_key']
                                row.updated_at = now
                                await db.commit()
                                await db.refresh(row)
                                prepare_out = serialize_batch_job(row)

                if fail_msg is not None:
                    out = await self._mark_slot_terminal(
                        run, idx, status='failed', error=fail_msg
                    )
                    if out is not None:
                        await self._emit(out)
                    continue
                if skip_reason is not None:
                    out = await self._mark_slot_terminal(
                        run,
                        idx,
                        status='skipped',
                        candidate_id=skip_reason[0],
                        skipped_reason=skip_reason[1],
                    )
                    if out is not None:
                        await self._emit(out)
                    continue
                if prepare_out is not None:
                    await self._emit(prepare_out)

                out: MaterialBatchJobOut | None = None
                slot_error: str | None = None
                try:
                    async with self.session_factory() as db:
                        store = await db.get(Store, run.store_id)
                        if store is None:
                            raise RuntimeError('店铺不存在')
                        item, cands = await load_item_and_candidates(
                            db, run.store_id, item_id
                        )
                        with claim_material_item(run.store_id, item.item_id):
                            cand_id = await execute_batch_slot(
                                db, store, item, cands, slot_type, options
                            )
                            item.last_error = None
                            out = await self._mark_slot_terminal(
                                run,
                                idx,
                                status='succeeded',
                                candidate_id=cand_id,
                                slot_session=db,
                            )
                except asyncio.CancelledError:
                    raise
                except HTTPException as exc:
                    detail = exc.detail
                    slot_error = (
                        detail.get('message')
                        if isinstance(detail, dict)
                        else str(detail)
                    ) or str(exc)
                except MaterialSpecError as exc:
                    slot_error = str(exc)
                except Exception as exc:
                    logger.exception(
                        'Material batch slot failed: %s:%s', item_id, slot_type
                    )
                    slot_error = str(exc) or type(exc).__name__

                if slot_error:
                    out = await self._mark_slot_terminal(
                        run,
                        idx,
                        status='failed',
                        error=slot_error,
                        item_id=item_id,
                    )
                if out is not None:
                    await self._emit(out)
                if run.stop_requested:
                    await self._finalize_stopped(run, idx + 1)
                    return

            if run.stop_requested:
                await self._finalize_stopped(run, slot_count)
                return

            now = now_iso()
            async with run.lock, self.session_factory() as db:
                row = await db.get(MaterialCenterBatchJob, run.job_id)
                if row is None:
                    return
                row.status = 'stopped' if row.stop_requested else 'completed'
                row.current_slot_key = None
                row.updated_at = now
                row.finished_at = now
                await db.commit()
                await db.refresh(row)
                out = serialize_batch_job(row)
            await self._emit(out)
        except asyncio.CancelledError:
            async with self.session_factory() as db:
                row = await db.get(MaterialCenterBatchJob, run.job_id)
                if row is not None and row.status in ACTIVE_JOB_STATUSES:
                    interrupt_batch_row(row, now_iso())
                    await db.commit()
            raise
        except Exception as exc:
            logger.exception('Material batch job crashed: %s', run.job_id)
            now = now_iso()
            async with self.session_factory() as db:
                row = await db.get(MaterialCenterBatchJob, run.job_id)
                if row is not None:
                    row.status = 'failed'
                    row.error = str(exc)[:500]
                    row.current_slot_key = None
                    row.updated_at = now
                    row.finished_at = now
                    await db.commit()
                    await db.refresh(row)
                    await self._emit(serialize_batch_job(row))
        finally:
            self._active.pop(run.job_id, None)


def resolve_session_factory(
    app: FastAPI, db: AsyncSession | None = None
) -> async_sessionmaker[AsyncSession]:
    configured = getattr(app.state, 'session_maker', None)
    if configured is not None:
        return configured
    if db is not None:
        bind = db.bind
        if bind is not default_engine:
            cached = getattr(app.state, '_mc_test_session_maker', None)
            if (
                cached is None
                or getattr(cached, 'kw', {}).get('bind') is not bind
            ):
                cached = async_sessionmaker(
                    bind, class_=AsyncSession, expire_on_commit=False
                )
                app.state._mc_test_session_maker = cached
            return cached
    return async_session


def get_batch_manager(
    app: FastAPI, db: AsyncSession | None = None
) -> MaterialCenterBatchManager:
    factory = resolve_session_factory(app, db)
    manager = getattr(app.state, 'material_center_batches', None)
    if manager is None or manager.session_factory is not factory:
        manager = MaterialCenterBatchManager(factory)
        app.state.material_center_batches = manager
    return manager


batch_router = APIRouter(prefix='/batch-jobs')


@batch_router.post('', response_model=MaterialBatchJobOut, status_code=202)
async def create_material_batch_job(
    store_id: str,
    body: MaterialBatchCreateRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> MaterialBatchJobOut:
    store = await require_taobao_store(db, store_id)
    return await get_batch_manager(request.app, db).create_job(
        store, user.id, body
    )


@batch_router.get('/latest', response_model=MaterialBatchJobOut | None)
async def get_latest_material_batch_job(
    store_id: str,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
) -> MaterialBatchJobOut | None:
    response.headers['Cache-Control'] = 'no-store'
    await require_taobao_store(db, store_id)
    return await get_batch_manager(request.app, db).get_latest(store_id)


@batch_router.get('/{job_id}', response_model=MaterialBatchJobOut)
async def get_material_batch_job(
    store_id: str,
    job_id: str,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
) -> MaterialBatchJobOut:
    response.headers['Cache-Control'] = 'no-store'
    await require_taobao_store(db, store_id)
    job = await get_batch_manager(request.app, db).get(store_id, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail='批量任务不存在')
    return job


@batch_router.post('/{job_id}/stop', response_model=MaterialBatchJobOut)
async def stop_material_batch_job(
    store_id: str,
    job_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
) -> MaterialBatchJobOut:
    await require_taobao_store(db, store_id)
    return await get_batch_manager(request.app, db).stop_job(store_id, job_id)


@batch_router.post(
    '/{job_id}/resume', response_model=MaterialBatchJobOut, status_code=202
)
async def resume_material_batch_job(
    store_id: str,
    job_id: str,
    request: Request,
    body: MaterialBatchResumeRequest | None = None,
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
) -> MaterialBatchJobOut:
    store = await require_taobao_store(db, store_id)
    return await get_batch_manager(request.app, db).resume_job(
        store, job_id, body or MaterialBatchResumeRequest()
    )
