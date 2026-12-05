"""Batch state-machine service and 10-step crash-recovery runner."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
import os
from pathlib import Path
from typing import Any

from app.video_studio import VideoStudioError, stage7_remote, video_api_settings
from app.video_studio.batch_extensions import (
    prepare_retry_failed_mutation,
    validate_batch_image_paths_sync,
)
from app.video_studio.batch_models import (
    MAX_BATCH_CHARACTERS_PER_GENDER,
    MAX_BATCH_IMAGES,
    PIPELINE_STEPS,
    BatchItem,
    BatchItemStatus,
    BatchJob,
    BatchPublicJob,
    BatchStartOptions,
    BatchStep,
    err_batch_conflict,
    err_service_stopped,
    err_step_unavailable,
    is_root_dir,
    new_batch_id,
    normalize_links,
    resolve_max_batch_concurrency,
    to_public_job,
    valid_batch_project_id,
    validate_batch_job,
)
from app.video_studio.batch_store import BatchStore

CheckpointerFn = Callable[[Callable[[BatchItem], None]], Awaitable[None]]
_checkpoint_var: ContextVar[CheckpointerFn | None] = ContextVar(
    'video_studio_batch_checkpointer', default=None
)


@contextmanager
def use_checkpointer(cp: CheckpointerFn) -> Generator[None, None, None]:
    """Bind *cp* into the current async context (mirroring WithItemCheckpointer)."""
    token = _checkpoint_var.set(cp)
    try:
        yield
    finally:
        _checkpoint_var.reset(token)


async def checkpoint_item(mutate: Callable[[BatchItem], None]) -> None:
    """Persist mid-step mutations (e.g. Stage 7 TaskID) atomically to disk."""
    cp = _checkpoint_var.get()
    if cp is None:
        raise RuntimeError('checkpointer not found in context')
    await cp(mutate)


StepRunnerFn = Callable[[BatchStep, BatchItem, BatchJob], Awaitable[None]]


class BatchService:
    """Single-batch lifecycle manager (Start/Stop/Resume/Shutdown, 1..3 workers)."""

    def __init__(
        self,
        store: BatchStore,
        runner: StepRunnerFn,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self.store = store
        self.runner = runner
        self._now = now_fn or (lambda: datetime.now(UTC))
        self._lock = asyncio.Lock()
        self._running = False
        self._shutting_down = False
        self._stop_requested = False
        self._active_job_id = ''
        self._active_tasks: dict[int, asyncio.Task[None]] = {}
        self._batch_task: asyncio.Task[None] | None = None
        self._first_exec_err: Exception | None = None

    def _record_exec_err(self, exc: Exception) -> None:
        if self._first_exec_err is None:
            self._first_exec_err = exc

    @property
    def last_error(self) -> Exception | None:
        return self._first_exec_err

    @property
    def is_stop_requested(self) -> bool:
        return self._stop_requested

    async def current(self) -> BatchPublicJob | None:
        job = await asyncio.to_thread(self.store.load)
        return to_public_job(job)

    async def start(self, opts: BatchStartOptions) -> BatchPublicJob:
        urls = (
            list(opts.urls)
            if opts.urls
            else normalize_links(opts.raw_links)
            if opts.raw_links.strip()
            else []
        )
        if not urls:
            raise VideoStudioError(
                'BATCH_JOB_INVALID', '任务链接不能为空', status_code=400
            )
        if opts.reverse_reference and not opts.reference_video_path:
            raise VideoStudioError(
                'REFERENCE_REQUIRED', '按原片改写需要参考视频', status_code=400
            )
        max_conc = resolve_max_batch_concurrency()
        concurrency = opts.concurrency if opts.concurrency > 0 else 1
        if concurrency > max_conc:
            raise VideoStudioError(
                'BATCH_JOB_INVALID',
                f'并发数必须在 1 到 {max_conc} 之间',
                status_code=400,
            )
        model = (opts.model or 'seedance-2.5').strip()
        if not stage7_remote.is_valid_model_id(model):
            raise VideoStudioError(
                'BATCH_MODEL_INVALID', '出片模型无效', status_code=400
            )
        ratio = (opts.ratio or '9:16').strip()
        duration = (opts.duration or '30').strip()
        if model == 'muse-video' and (
            ratio not in ('9:16', '16:9', '1:1') or duration != '30'
        ):
            raise VideoStudioError(
                'BATCH_JOB_INVALID',
                'Muse 使用三段十秒，画幅支持 9:16、16:9 或 1:1',
                status_code=400,
            )
        if (
            model not in (stage7_remote.LOCAL_VIDEO_MODEL, 'muse-video')
            and not opts.stop_after_stage6
        ):

            def _load_video_meta():
                cfg = video_api_settings.resolve_config()
                origin = ''
                try:
                    origin = cfg.validate()
                except VideoStudioError:
                    pass
                cap = (
                    video_api_settings.get_cached_model_capability(
                        model, origin
                    )
                    if origin
                    else None
                )
                return cfg.protocol, cap

            proto, cap = await asyncio.to_thread(_load_video_meta)
            stage7_remote.validate_video_params(
                model=model,
                ratio=ratio,
                duration=duration,
                protocol=proto,
                capabilities=cap,
            )
        output_dir = opts.output_dir.strip()
        if not output_dir or not os.path.isabs(output_dir):
            raise VideoStudioError(
                'BATCH_DIR_REQUIRED',
                '成片保存文件夹必须为绝对路径',
                status_code=400,
            )
        if len(opts.images) > MAX_BATCH_IMAGES:
            raise VideoStudioError(
                'PRODUCT_IMAGE_LIMIT',
                f'产品图片数量不能超过 {MAX_BATCH_IMAGES} 张',
                status_code=400,
            )
        if (
            len(opts.female_characters) > MAX_BATCH_CHARACTERS_PER_GENDER
            or len(opts.male_characters) > MAX_BATCH_CHARACTERS_PER_GENDER
        ):
            raise VideoStudioError(
                'CHARACTER_IMAGE_LIMIT',
                f'女/男角色参考图每类最多 {MAX_BATCH_CHARACTERS_PER_GENDER} 张',
                status_code=400,
            )

        now_str = self._now().astimezone(UTC).isoformat()
        job = BatchJob(
            id=new_batch_id(),
            status='running',
            output_dir=output_dir,
            model=model,
            ratio=opts.ratio or '9:16',
            duration=opts.duration or '30',
            concurrency=concurrency,
            stop_requested=False,
            created_at=now_str,
            updated_at=now_str,
            images=list(opts.images),
            female_characters=list(opts.female_characters),
            male_characters=list(opts.male_characters),
            store_id=opts.store_id,
            product_name=opts.product_name,
            selling_points=list(opts.selling_points),
            pain_points=list(opts.pain_points),
            style=opts.style,
            strategy_id=opts.strategy_id,
            preset_slot_id=opts.preset_slot_id,
            prompt_mode=opts.prompt_mode,
            has_spoken_line=opts.has_spoken_line,
            script_model=opts.script_model,
            voice=opts.voice,
            rate=opts.rate,
            resolution=opts.resolution,
            fps=opts.fps,
            include_audio=opts.include_audio,
            export_draft=opts.export_draft,
            stop_after_stage6=opts.stop_after_stage6,
            reference_video_path=opts.reference_video_path,
            reverse_reference=opts.reverse_reference,
            local_asset_paths=list(opts.local_asset_paths),
            items=[
                BatchItem(
                    url=u,
                    status=BatchItemStatus.WAITING.value,
                    note='等待',
                )
                for u in urls
            ],
        )
        validate_batch_job(job)

        async with self._lock:
            if self._shutting_down:
                raise err_service_stopped()
            if self._running:
                raise err_batch_conflict()
            self._running = True

        try:
            await asyncio.to_thread(self.store.save, job)
        except Exception:
            async with self._lock:
                self._running = False
            raise

        async with self._lock:
            if self._shutting_down:
                self._running = False
                await self._finalize_job_status(job.id)
                raise err_service_stopped()
            self._stop_requested = False
            self._active_job_id = job.id
            self._active_tasks = {}
            self._first_exec_err = None
            self._batch_task = asyncio.create_task(self._execute_batch(job))

        pub = to_public_job(job)
        assert pub is not None
        return pub

    async def stop(self) -> BatchPublicJob:
        async with self._lock:
            self._stop_requested = True
            for task in list(self._active_tasks.values()):
                task.cancel()

        def _mutate_stop(j: BatchJob) -> None:
            if j.status in ('done', 'failed'):
                return
            j.stop_requested = True
            for it in j.items:
                if it.status == BatchItemStatus.WAITING.value:
                    it.status = BatchItemStatus.STOPPED.value
                    it.note = '未开始'
            if not any(
                it.status == BatchItemStatus.RUNNING.value for it in j.items
            ):
                j.status = 'stopped'

        updated = await asyncio.to_thread(self.store.update, _mutate_stop)
        if updated.status in ('done', 'failed'):
            async with self._lock:
                self._stop_requested = False
        pub = to_public_job(updated)
        assert pub is not None
        return pub

    async def _launch_requeued(
        self, prep_fn: Callable[[BatchJob], None]
    ) -> BatchPublicJob:
        async with self._lock:
            if self._shutting_down:
                raise err_service_stopped()
            if self._running:
                raise err_batch_conflict()
            self._running = True

        async def _rollback() -> None:
            async with self._lock:
                self._running = False

        try:
            updated = await asyncio.to_thread(self.store.update, prep_fn)
        except Exception:
            await _rollback()
            raise

        async with self._lock:
            if self._shutting_down:
                self._running = False
                await self._finalize_job_status(updated.id)
                raise err_service_stopped()
            self._stop_requested = False
            self._active_job_id = updated.id
            self._active_tasks = {}
            self._first_exec_err = None
            self._batch_task = asyncio.create_task(self._execute_batch(updated))

        pub = to_public_job(updated)
        assert pub is not None
        return pub

    async def resume(self) -> BatchPublicJob:
        job = await asyncio.to_thread(self.store.load)
        if job is None:
            raise VideoStudioError(
                'BATCH_NOT_FOUND', '批量任务不存在', status_code=404
            )
        runnable = sum(
            1
            for it in job.items
            if it.status
            not in (BatchItemStatus.DONE.value, BatchItemStatus.FAILED.value)
        )
        if runnable == 0:
            if job.status not in ('done', 'failed'):
                def _fin(j: BatchJob) -> None:
                    has_fail = any(
                        it.status == BatchItemStatus.FAILED.value
                        for it in j.items
                    )
                    j.status = 'failed' if has_fail else 'done'

                job = await asyncio.to_thread(self.store.update, _fin)
            pub = to_public_job(job)
            assert pub is not None
            return pub

        def _prep_resume(j: BatchJob) -> None:
            j.stop_requested = False
            j.status = 'running'
            for it in j.items:
                if it.status in (
                    BatchItemStatus.STOPPED.value,
                    BatchItemStatus.RUNNING.value,
                ):
                    it.status = BatchItemStatus.WAITING.value
                    it.note = '等待'

        return await self._launch_requeued(_prep_resume)

    async def retry_failed(self, *, item_index: int | None = None) -> BatchPublicJob:
        """Retry failed batch item(s) starting from their last uncompleted step."""
        return await self._launch_requeued(
            lambda j: prepare_retry_failed_mutation(j, item_index=item_index)
        )

    async def shutdown(self) -> None:
        async with self._lock:
            self._shutting_down = True
            self._stop_requested = True
            for task in list(self._active_tasks.values()):
                task.cancel()
            batch_task = self._batch_task

        def _mark_shutdown(j: BatchJob) -> None:
            if j.status in ('done', 'failed'):
                return
            j.stop_requested = True
            for it in j.items:
                if it.status in (
                    BatchItemStatus.WAITING.value,
                    BatchItemStatus.RUNNING.value,
                ):
                    it.status = BatchItemStatus.STOPPED.value
                    it.note = '未开始' if it.note == '等待' else '已停止'
            j.status = 'stopped'

        try:
            await asyncio.to_thread(self.store.update, _mark_shutdown)
        except VideoStudioError as exc:
            if exc.code != 'BATCH_NOT_FOUND':
                self._record_exec_err(exc)
                if batch_task is not None and not batch_task.done():
                    await asyncio.gather(batch_task, return_exceptions=True)
                raise

        if batch_task is not None and not batch_task.done():
            await asyncio.gather(batch_task, return_exceptions=True)
        if self._first_exec_err is not None:
            raise self._first_exec_err

    async def wait(self) -> None:
        batch_task = self._batch_task
        if batch_task is not None and not batch_task.done():
            await asyncio.gather(batch_task, return_exceptions=True)
        if self._first_exec_err is not None:
            raise self._first_exec_err

    async def _execute_batch(self, job: BatchJob) -> None:
        try:
            max_conc = resolve_max_batch_concurrency()
            concurrency = max(1, min(max_conc, job.concurrency))
            candidates = [
                idx
                for idx, it in enumerate(job.items)
                if it.status
                not in (
                    BatchItemStatus.DONE.value,
                    BatchItemStatus.FAILED.value,
                )
            ]
            if not candidates:
                await self._finalize_job_status(job.id)
                return

            queue: asyncio.Queue[int] = asyncio.Queue()
            for idx in candidates:
                queue.put_nowait(idx)

            async def _worker() -> None:
                while not queue.empty():
                    if self._stop_requested or self._shutting_down:
                        return
                    try:
                        idx = queue.get_nowait()
                    except asyncio.QueueEmpty:
                        return
                    try:
                        await self._run_item(job.id, idx)
                    finally:
                        queue.task_done()

            worker_count = min(concurrency, len(candidates))
            workers = [
                asyncio.create_task(_worker()) for _ in range(worker_count)
            ]
            await asyncio.gather(*workers, return_exceptions=True)
            await self._finalize_job_status(job.id)
        finally:
            async with self._lock:
                self._running = False

    async def _run_item(self, job_id: str, item_idx: int) -> None:
        if self._stop_requested or self._shutting_down:
            return
        try:
            job = await asyncio.to_thread(self.store.load)
        except Exception as exc:
            self._record_exec_err(exc)
            return
        if job is None or item_idx >= len(job.items):
            return
        item = job.items[item_idx]
        if item.status in (
            BatchItemStatus.DONE.value,
            BatchItemStatus.FAILED.value,
            BatchItemStatus.STOPPED.value,
        ):
            return

        done_set = set(item.done)
        current_item: BatchItem | None = None

        async def _cp(mutate: Callable[[BatchItem], None]) -> None:
            def _update_cp(j: BatchJob) -> None:
                if j.id != job_id or item_idx >= len(j.items):
                    raise VideoStudioError(
                        'BATCH_ITEM_REQUIRED', '任务项不存在', status_code=404
                    )
                mutate(j.items[item_idx])

            await asyncio.to_thread(self.store.update, _update_cp)
            if current_item is not None:
                mutate(current_item)

        token = _checkpoint_var.set(_cp)
        task = asyncio.current_task()
        if task is not None:
            async with self._lock:
                self._active_tasks[item_idx] = task
        try:
            for step in PIPELINE_STEPS:
                if step.value in done_set:
                    continue
                if self._stop_requested or self._shutting_down:
                    await self._mark_item_stopped(job_id, item_idx)
                    return

                def _prep_step(
                    j: BatchJob, s: BatchStep = step
                ) -> None:
                    if j.id != job_id or item_idx >= len(j.items):
                        raise VideoStudioError(
                            'BATCH_JOB_INVALID',
                            '任务状态异常',
                            status_code=400,
                        )
                    it = j.items[item_idx]
                    if j.stop_requested:
                        it.status = BatchItemStatus.STOPPED.value
                        it.note = '已停止'
                        return
                    it.status = BatchItemStatus.RUNNING.value
                    it.step = s.value
                    it.note = s.label

                try:
                    curr_job = await asyncio.to_thread(
                        self.store.update, _prep_step
                    )
                except Exception as exc:
                    self._record_exec_err(exc)
                    return
                current_item = curr_job.items[item_idx]
                if (
                    curr_job.stop_requested
                    or current_item.status == BatchItemStatus.STOPPED.value
                ):
                    return

                try:
                    await self.runner(step, current_item, curr_job)
                except asyncio.CancelledError:
                    await self._mark_item_stopped(job_id, item_idx)
                    return
                except Exception as exc:
                    err_text = str(exc)

                    def _mark_fail(
                        j: BatchJob, msg: str = err_text
                    ) -> None:
                        if j.id == job_id and item_idx < len(j.items):
                            j.items[item_idx].status = (
                                BatchItemStatus.FAILED.value
                            )
                            j.items[item_idx].note = msg

                    await asyncio.to_thread(self.store.update, _mark_fail)
                    return

                def _mark_step_done(
                    j: BatchJob, s: BatchStep = step, ci: BatchItem = current_item
                ) -> None:
                    if j.id != job_id or item_idx >= len(j.items):
                        return
                    it = j.items[item_idx]
                    if s.value not in it.done:
                        it.done.append(s.value)
                    if ci.project_id:
                        it.project_id = ci.project_id
                    if ci.task_id:
                        it.task_id = ci.task_id
                    if ci.file:
                        it.file = ci.file
                    if ci.note and ci.note != s.label:
                        it.note = ci.note
                    if s == BatchStep.SAVE:
                        it.status = BatchItemStatus.DONE.value
                        it.note = f'已保存 {it.file}' if it.file else '已保存'
                    elif s == BatchStep.STAGE6 and j.stop_after_stage6:
                        it.status = BatchItemStatus.DONE.value
                        if not it.note or it.note == s.label:
                            it.note = '已止步阶段 6 · 出片模板就绪'

                try:
                    await asyncio.to_thread(self.store.update, _mark_step_done)
                except Exception as exc:
                    self._record_exec_err(exc)
                    return
                done_set.add(step.value)
                if step == BatchStep.STAGE6 and curr_job.stop_after_stage6:
                    return
        finally:
            _checkpoint_var.reset(token)
            async with self._lock:
                self._active_tasks.pop(item_idx, None)

    async def _mark_item_stopped(self, job_id: str, item_idx: int) -> None:
        def _stop(j: BatchJob) -> None:
            if j.id != job_id or item_idx >= len(j.items):
                return
            it = j.items[item_idx]
            if it.status not in (
                BatchItemStatus.DONE.value,
                BatchItemStatus.FAILED.value,
            ):
                it.status = BatchItemStatus.STOPPED.value
                it.note = '已停止'

        try:
            await asyncio.to_thread(self.store.update, _stop)
        except Exception as exc:
            self._record_exec_err(exc)

    async def _finalize_job_status(self, job_id: str) -> None:
        def _fin(j: BatchJob) -> None:
            if j.id != job_id:
                return
            if j.stop_requested or self._stop_requested or self._shutting_down:
                j.stop_requested = True
                for it in j.items:
                    if it.status in (
                        BatchItemStatus.RUNNING.value,
                        BatchItemStatus.WAITING.value,
                    ):
                        it.status = BatchItemStatus.STOPPED.value
                        it.note = '未开始' if it.note == '等待' else '已停止'
                j.status = 'stopped'
                return
            statuses = {it.status for it in j.items}
            if BatchItemStatus.RUNNING.value in statuses or BatchItemStatus.WAITING.value in statuses:
                j.status = 'running'
            elif BatchItemStatus.STOPPED.value in statuses:
                j.status = 'stopped'
            elif BatchItemStatus.FAILED.value in statuses:
                j.status = 'failed'
            else:
                j.status = 'done'

        try:
            await asyncio.to_thread(self.store.update, _fin)
        except Exception as exc:
            self._record_exec_err(exc)


class BatchProductionRunner:
    """10-step batch runner enforcing Stage7 claim, 2s/20m poll & image bounds."""

    def __init__(
        self,
        *,
        upload_dir: str | Path,
        stage7_submit: Callable[[str, dict[str, Any]], Awaitable[str]],
        stage7_get_job: Callable[[str, str], Awaitable[dict[str, Any]]],
        stage7_find_unfinished: Callable[[str], Awaitable[str | None]]
        | None = None,
        stage7_save: Callable[[str, str, str], Awaitable[str]] | None = None,
        step_handlers: dict[BatchStep, StepRunnerFn] | None = None,
        poll_interval_s: float = 2.0,
        poll_timeout_s: float = 20 * 60.0,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        clean_dir = str(upload_dir).strip()
        if not clean_dir:
            raise ValueError('upload directory is required')
        self.upload_dir = Path(clean_dir).resolve()
        self.stage7_submit = stage7_submit
        self.stage7_get_job = stage7_get_job
        self.stage7_find_unfinished = stage7_find_unfinished
        self.stage7_save = stage7_save
        self.step_handlers = step_handlers or {}
        self.poll_interval_s = poll_interval_s if poll_interval_s > 0 else 2.0
        self.poll_timeout_s = poll_timeout_s if poll_timeout_s > 0 else 1200.0
        self.now = clock or (lambda: datetime.now(UTC))

    async def run_step(
        self, step: BatchStep, item: BatchItem | None, job: BatchJob
    ) -> None:
        if item is None:
            raise VideoStudioError(
                'BATCH_ITEM_REQUIRED', '批处理任务项不能为空', status_code=400
            )
        if step == BatchStep.PRODUCTS:
            await self._step_products(item, job)
            return
        if (
            step == BatchStep.STAGE7
            and job.model == 'muse-video'
            and step in self.step_handlers
        ):
            await self.step_handlers[step](step, item, job)
            return
        if step == BatchStep.STAGE7:
            await self._step_stage7(item, job)
            return
        if step == BatchStep.SAVE:
            await self._step_save(item, job)
            return
        handler = self.step_handlers.get(step)
        if handler is None:
            raise err_step_unavailable(step.value)
        await handler(step, item, job)

    def _validate_product_paths_sync(self, job: BatchJob) -> list[bytes]:
        return validate_batch_image_paths_sync(self.upload_dir, job)

    async def _step_products(self, item: BatchItem, job: BatchJob) -> None:
        if (
            not job.images
            and not job.female_characters
            and not job.male_characters
        ):
            return
        if not valid_batch_project_id(item.project_id):
            raise VideoStudioError(
                'PROJECT_ID_INVALID', '项目 ID 格式无效', status_code=400
            )
        await asyncio.to_thread(self._validate_product_paths_sync, job)
        handler = self.step_handlers.get(BatchStep.PRODUCTS)
        if handler is not None:
            await handler(BatchStep.PRODUCTS, item, job)

    async def _step_stage7(self, item: BatchItem, job: BatchJob) -> None:
        if not valid_batch_project_id(item.project_id):
            raise VideoStudioError(
                'PROJECT_ID_INVALID', '项目 ID 格式无效', status_code=400
            )

        # Crash window recovery: claim unfinished job BEFORE any submit
        if not item.task_id.strip() and self.stage7_find_unfinished is not None:
            existing_id = await self.stage7_find_unfinished(item.project_id)
            if existing_id and existing_id.strip():
                clean_existing = existing_id.strip()
                item.task_id = clean_existing
                await checkpoint_item(
                    lambda it, tid=clean_existing: setattr(it, 'task_id', tid)
                    or setattr(it, 'note', f'任务已恢复 ({tid})')
                )

        if not item.task_id.strip():
            new_tid = await self.stage7_submit(
                item.project_id,
                {
                    'model': job.model,
                    'ratio': job.ratio,
                    'duration': job.duration,
                },
            )
            clean_tid = (new_tid or '').strip()
            if not clean_tid:
                raise VideoStudioError(
                    'STAGE7_SUBMIT_FAILED',
                    '提交阶段七任务未返回任务标识',
                    status_code=502,
                )
            item.task_id = clean_tid
            await checkpoint_item(
                lambda it, tid=clean_tid: setattr(it, 'task_id', tid)
                or setattr(it, 'note', f'已提交 ({tid})')
            )

        deadline = self.now() + timedelta(seconds=self.poll_timeout_s)
        while True:
            if self.now() > deadline:
                raise VideoStudioError(
                    'STAGE7_POLL_TIMEOUT',
                    '阶段七等待超时',
                    status_code=504,
                )
            view = await self.stage7_get_job(item.project_id, item.task_id)
            status = str((view or {}).get('status') or '').lower()
            if status == 'done':
                return
            if status == 'failed':
                msg = str((view or {}).get('message') or '视频生成失败')
                raise VideoStudioError(
                    'STAGE7_UPSTREAM_FAILED', msg, status_code=502
                )
            await asyncio.sleep(self.poll_interval_s)

    async def _step_save(self, item: BatchItem, job: BatchJob) -> None:
        if not valid_batch_project_id(item.project_id):
            raise VideoStudioError(
                'PROJECT_ID_INVALID', '项目 ID 格式无效', status_code=400
            )
        if not item.task_id.strip():
            raise VideoStudioError(
                'BATCH_TASK_ID_REQUIRED', '任务标识不能为空', status_code=400
            )
        if not job.output_dir.strip() or is_root_dir(job.output_dir):
            raise VideoStudioError(
                'BATCH_DIR_REQUIRED',
                '成片保存文件夹必须为非根绝对路径',
                status_code=400,
            )
        if self.stage7_save is None:
            raise err_step_unavailable(BatchStep.SAVE.value)
        saved = await self.stage7_save(
            item.project_id, item.task_id.strip(), job.output_dir.strip()
        )
        item.file = saved
        item.note = f'已保存 {saved}'
