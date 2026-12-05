"""Orchestration service for the independent AI Buyer Show workbench."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import Depends

from app import config as app_config
from app.buyershow.batch import (
    DEFAULT_CIRCUIT_BREAKER_THRESHOLD,
    DEFAULT_CONCURRENCY,
    run_batch_generation,
)
from app.buyershow.burst import validate_burst
from app.buyershow.colors import ColorLibraryService
from app.buyershow.gateway import (
    BuyerShowError,
    gateway_readiness,
    generate_buyershow_image,
    identify_product_image,
    reverse_analyze_image,
)
from app.buyershow.pipeline import (
    mark_task_unexecuted_sync,
    run_generate_task,
    run_reverse_task,
)
from app.buyershow.same_conv import (
    CancellationRegistry,
    ChatGPTSameConvAdapter,
    get_shared_cancellation,
)
from app.buyershow.schemas import (
    BatchGenerateResponse,
    BuyerShowStatusOut,
    BuyerShowTaskOut,
    ColorLibraryOut,
    GatewayStatusOut,
    HumanDecision,
    ProductProfile,
)
from app.buyershow.serializers import serialize_task
from app.buyershow.storage import BuyerShowStorage, ColorConfigCorruptedError

ReverseFn = Callable[..., Awaitable[dict[str, Any]]]
IdentifyFn = Callable[..., Awaitable[dict[str, str]]]
GenerateFn = Callable[..., Awaitable[tuple[bytes, str]]]


def get_buyershow_root() -> Path:
    """Default data root inside ``VIBE_SELLER_DIR``, never inside the repo."""
    return Path(app_config.VIBE_SELLER_DIR) / 'buyershow'


class BuyerShowService:
    """Async-safe orchestration for reverse inference, color matching, and slicing."""

    def __init__(
        self,
        root: Path | str,
        *,
        reverse_fn: ReverseFn | None = None,
        identify_fn: IdentifyFn | None = None,
        generate_fn: GenerateFn | None = None,
        same_conv_adapter: ChatGPTSameConvAdapter | None = None,
        cancellation: CancellationRegistry | None = None,
    ) -> None:
        self.storage = BuyerShowStorage(root)
        self.colors = ColorLibraryService(self.storage)
        self.cancellation = cancellation or get_shared_cancellation(
            self.storage.root
        )
        self.same_conv = same_conv_adapter or ChatGPTSameConvAdapter(
            cancellation=self.cancellation
        )
        self._reverse_fn = reverse_fn or reverse_analyze_image
        self._identify_fn = identify_fn or identify_product_image
        self._generate_fn = generate_fn or generate_buyershow_image

    def gateway_status(self) -> GatewayStatusOut:
        sc_ok, sc_reason = self.same_conv.availability()
        return GatewayStatusOut(
            **gateway_readiness(
                same_conv_available=sc_ok,
                same_conv_reason=sc_reason,
            )
        )

    def stop_all_generations(self) -> int:
        return self.cancellation.stop_all()

    def reset_stop_signal(self) -> int:
        return self.cancellation.reset()

    async def get_status(self) -> BuyerShowStatusOut:
        state = await asyncio.to_thread(self.storage.load_state_sync)
        color_err: str | None = None
        try:
            await asyncio.to_thread(self.storage.get_color_manager_sync)
        except ColorConfigCorruptedError as exc:
            color_err = str(exc)

        tasks = list((state.get('tasks') or {}).values())
        succeeded = sum(1 for t in tasks if t.get('status') == 'succeeded')
        failed = sum(1 for t in tasks if t.get('status') == 'failed')
        skipped = sum(1 for t in tasks if t.get('status') == 'skipped')
        approved = sum(
            1
            for t in tasks
            if t.get('status') == 'succeeded'
            and isinstance(t.get('human_review'), dict)
            and t['human_review'].get('decision') == 'approve'
        )
        profile = ProductProfile(**(state.get('product_profile') or {}))
        return BuyerShowStatusOut(
            ok=True,
            gateway=self.gateway_status(),
            product_profile=profile,
            color_library_error=color_err,
            task_count=len(tasks),
            succeeded_count=succeeded,
            approved_count=approved,
            failed_count=failed,
            skipped_count=skipped,
        )

    async def get_profile(self) -> ProductProfile:
        raw = await asyncio.to_thread(self.storage.get_profile_sync)
        return ProductProfile(**raw)

    async def save_profile(self, profile: ProductProfile) -> ProductProfile:
        saved = await asyncio.to_thread(
            self.storage.save_profile_sync, profile.model_dump()
        )
        return ProductProfile(**saved)

    async def identify_product(
        self,
        *,
        source_image_id: str | None = None,
        color_id: str | None = None,
        review_model: str | None = None,
    ) -> ProductProfile:
        target_path, hint, img_id, img_url = await asyncio.to_thread(
            self._resolve_identify_target_sync, source_image_id, color_id
        )
        if target_path is None:
            raise BuyerShowError(
                'invalid_request',
                '请先上传商品参考图或为色系库添加参考图后再识别',
                status_code=400,
            )
        identified = await self._identify_fn(
            target_path,
            color_hint=hint,
            review_model=review_model,
        )
        profile = ProductProfile(
            enabled=True,
            category=identified.get('category', ''),
            name=identified.get('name', ''),
            usage=identified.get('usage', ''),
            image_id=img_id,
            image_url=img_url,
        )
        await self.save_profile(profile)
        return profile

    def _resolve_identify_target_sync(
        self, source_image_id: str | None, color_id: str | None
    ) -> tuple[Path | None, str, str | None, str | None]:
        if source_image_id:
            p = self.storage.get_source_path_sync(source_image_id)
            if p is not None:
                return (
                    p,
                    '',
                    source_image_id,
                    f'/api/buyershow/assets/source/{quote(source_image_id)}',
                )
        try:
            mgr = self.storage.get_color_manager_sync()
        except ColorConfigCorruptedError as exc:
            raise BuyerShowError(
                'color_config_corrupted', str(exc), status_code=409
            ) from exc
        if color_id:
            q = mgr.get_color_queue(color_id)
            if q:
                for idx, raw_p in enumerate(q.images):
                    cand = Path(raw_p)
                    if cand.is_file():
                        return (
                            cand,
                            q.name,
                            None,
                            f'/api/buyershow/assets/color/{quote(q.color_id)}/{idx}',
                        )
        for q in mgr.queues.values():
            for idx, raw_p in enumerate(q.images):
                cand = Path(raw_p)
                if cand.is_file():
                    return (
                        cand,
                        q.name,
                        None,
                        f'/api/buyershow/assets/color/{quote(q.color_id)}/{idx}',
                    )
        found = self.storage.get_first_source_path_sync()
        if found is not None:
            sid, spath = found
            return (
                spath,
                '',
                sid,
                f'/api/buyershow/assets/source/{quote(sid)}',
            )
        return None, '', None, None

    # ── Color Library Delegation ───────────────────────────────────────────

    async def get_color_library(self) -> ColorLibraryOut:
        return await self.colors.get_library()

    async def add_color_queue(
        self, *, name: str, color_id: str = '', folder: str = ''
    ) -> ColorLibraryOut:
        return await self.colors.add_queue(
            name=name, color_id=color_id, folder=folder
        )

    async def delete_color_queue(self, color_id: str) -> ColorLibraryOut:
        return await self.colors.delete_queue(color_id)

    async def upload_color_images(
        self, color_id: str, files: list[tuple[str, bytes]]
    ) -> ColorLibraryOut:
        return await self.colors.upload_images(color_id, files)

    async def delete_color_image(
        self,
        color_id: str,
        *,
        index: int | None = None,
        image_name: str | None = None,
    ) -> ColorLibraryOut:
        return await self.colors.delete_image(
            color_id, index=index, image_name=image_name
        )

    async def scan_color_folder(
        self, color_id: str, folder: str
    ) -> ColorLibraryOut:
        return await self.colors.scan_folder(color_id, folder)

    async def match_color_preview(
        self, detected_text: str, count: int = 1
    ) -> dict[str, Any]:
        return await self.colors.match_preview(detected_text, count)

    # ── Tasks & Pipeline ───────────────────────────────────────────────────

    async def list_tasks(self) -> list[BuyerShowTaskOut]:
        raw_tasks = await asyncio.to_thread(self.storage.list_tasks_sync)
        return [serialize_task(t) for t in raw_tasks]

    async def get_task(self, task_id: str) -> BuyerShowTaskOut:
        raw = await asyncio.to_thread(self.storage.get_task_sync, task_id)
        if raw is None:
            raise BuyerShowError(
                'not_found', f'任务不存在: {task_id}', status_code=404
            )
        return serialize_task(raw)

    async def upload_tasks(
        self,
        files: list[tuple[str, bytes]],
        *,
        mode: str = 'triptych',
        engine_mode: str = 'gateway',
        aspect_ratio: str = '9:16',
        draw_count: str = '1',
        custom_prompt: str = '',
        ai_model: str = '',
        review_model: str = '',
        enable_fission: bool = False,
    ) -> list[BuyerShowTaskOut]:
        validate_burst(enable_fission, mode, engine_mode, aspect_ratio)
        if not files:
            raise BuyerShowError(
                'invalid_request', '请至少上传一张参考图片', status_code=400
            )
        created: list[BuyerShowTaskOut] = []
        for fname, raw_bytes in files:
            try:
                task = await asyncio.to_thread(
                    self.storage.save_source_and_create_task_sync,
                    filename=fname,
                    raw_bytes=raw_bytes,
                    mode=mode,
                    engine_mode=engine_mode,
                    aspect_ratio=aspect_ratio,
                    draw_count=draw_count,
                    custom_prompt=custom_prompt,
                    ai_model=ai_model,
                    review_model=review_model,
                    enable_fission=enable_fission,
                )
            except ValueError as exc:
                raise BuyerShowError(
                    'invalid_request', str(exc), status_code=400
                ) from exc
            created.append(serialize_task(task))
        return created

    async def _get_task_or_none(self, task_id: str) -> BuyerShowTaskOut | None:
        raw = await asyncio.to_thread(self.storage.get_task_sync, task_id)
        return serialize_task(raw) if raw is not None else None

    async def _mark_task_skipped(
        self, task_id: str, reason: str
    ) -> BuyerShowTaskOut | None:
        raw = await asyncio.to_thread(
            mark_task_unexecuted_sync,
            self,
            task_id,
            status='skipped',
            error_code='circuit_breaker',
            error_message=reason,
            clear_outputs=False,
        )
        return serialize_task(raw) if raw is not None else None

    async def _mark_task_stopped(self, task_id: str) -> BuyerShowTaskOut | None:
        raw = await asyncio.to_thread(
            mark_task_unexecuted_sync,
            self,
            task_id,
            status='stopped',
            error_code='cancelled',
            error_message='任务已被用户手动停止',
            clear_outputs=False,
        )
        return serialize_task(raw) if raw is not None else None

    async def reverse_task(
        self,
        task_id: str,
        *,
        engine_mode: str = 'gateway',
        review_model: str | None = None,
    ) -> BuyerShowTaskOut:
        return await run_reverse_task(
            self,
            task_id,
            engine_mode=engine_mode,
            review_model=review_model,
            reverse_fn=self._reverse_fn,
        )

    async def generate_task(
        self,
        task_id: str,
        *,
        mode: str = 'triptych',
        engine_mode: str = 'gateway',
        aspect_ratio: str = '9:16',
        draw_count: str = '1',
        custom_prompt: str = '',
        ai_model: str | None = None,
        review_model: str | None = None,
        color_id: str | None = None,
        force_reverse: bool = False,
        product_profile: ProductProfile | None = None,
        batch_stop_checker: Callable[[], bool] | None = None,
        cancel_reason_fn: Callable[[], str] | None = None,
        enable_fission: bool = False,
    ) -> BuyerShowTaskOut:
        return await run_generate_task(
            self,
            task_id,
            mode=mode,
            engine_mode=engine_mode,
            aspect_ratio=aspect_ratio,
            draw_count=draw_count,
            custom_prompt=custom_prompt,
            ai_model=ai_model,
            review_model=review_model,
            color_id=color_id,
            force_reverse=force_reverse,
            product_profile=product_profile,
            reverse_fn=self._reverse_fn,
            generate_fn=self._generate_fn,
            batch_stop_checker=batch_stop_checker,
            cancel_reason_fn=cancel_reason_fn,
            enable_fission=enable_fission,
        )

    async def batch_generate(
        self,
        *,
        task_ids: list[str],
        mode: str = 'triptych',
        engine_mode: str = 'gateway',
        aspect_ratio: str = '9:16',
        draw_count: str = '1',
        custom_prompt: str = '',
        ai_model: str | None = None,
        review_model: str | None = None,
        color_id: str | None = None,
        force_reverse: bool = False,
        product_profile: ProductProfile | None = None,
        concurrency: int = DEFAULT_CONCURRENCY,
        batch_limit: int = 0,
        circuit_breaker_threshold: int = DEFAULT_CIRCUIT_BREAKER_THRESHOLD,
        enable_fission: bool = False,
    ) -> BatchGenerateResponse:
        validate_burst(enable_fission, mode, engine_mode, aspect_ratio)

        async def _run_one(
            tid: str,
            batch_stop_checker: Callable[[], bool],
            cancel_reason_fn: Callable[[], str],
        ) -> BuyerShowTaskOut:
            return await self.generate_task(
                tid,
                mode=mode,
                engine_mode=engine_mode,
                aspect_ratio=aspect_ratio,
                draw_count=draw_count,
                custom_prompt=custom_prompt,
                ai_model=ai_model,
                review_model=review_model,
                color_id=color_id,
                force_reverse=force_reverse,
                product_profile=product_profile,
                batch_stop_checker=batch_stop_checker,
                cancel_reason_fn=cancel_reason_fn,
                enable_fission=enable_fission,
            )

        return await run_batch_generation(
            task_ids=task_ids,
            run_one=_run_one,
            mark_skipped=self._mark_task_skipped,
            mark_stopped=self._mark_task_stopped,
            get_task=self._get_task_or_none,
            cancellation=self.cancellation,
            concurrency=concurrency,
            batch_limit=batch_limit,
            circuit_breaker_threshold=circuit_breaker_threshold,
        )

    async def trim_task_borders(self, task_id: str) -> dict[str, Any]:
        try:
            res = await asyncio.to_thread(
                self.storage.trim_task_borders_sync, task_id
            )
        except FileNotFoundError as exc:
            raise BuyerShowError(
                'not_found', str(exc), status_code=404
            ) from exc
        return {
            'ok': True,
            'trimmed_count': res['trimmed_count'],
            'task': serialize_task(res['task']),
        }

    async def human_review_task(
        self, task_id: str, *, decision: HumanDecision, note: str = ''
    ) -> BuyerShowTaskOut:
        task = await asyncio.to_thread(self.storage.get_task_sync, task_id)
        if task is None:
            raise BuyerShowError(
                'not_found', f'任务不存在: {task_id}', status_code=404
            )
        if task.get('status') != 'succeeded' or not task.get('splits'):
            raise BuyerShowError(
                'invalid_request',
                '仅已生成成功的买家秀结果支持人工审核',
                status_code=409,
            )
        review_payload = {
            'decision': decision,
            'note': note.strip(),
            'reviewed_at': datetime.now(UTC).isoformat(),
        }
        updated = await asyncio.to_thread(
            self.storage.update_task_sync,
            task_id,
            {'human_review': review_payload},
        )
        assert updated is not None
        return serialize_task(updated)

    async def export_task_zip(self, task_id: str) -> tuple[str, bytes]:
        task = await asyncio.to_thread(self.storage.get_task_sync, task_id)
        if task is None:
            raise BuyerShowError(
                'not_found', f'任务不存在: {task_id}', status_code=404
            )
        out = serialize_task(task)
        if not out.export_allowed:
            raise BuyerShowError(
                'export_requires_human_review',
                '导出前必须先由人工审核确认结果通过',
                status_code=409,
            )
        return await asyncio.to_thread(self.storage.pack_export_zip_sync, task)

    async def resolve_task_asset(
        self, task_id: str, filename: str, *, download: bool = False
    ) -> Path:
        task = await asyncio.to_thread(self.storage.get_task_sync, task_id)
        if task is None:
            raise BuyerShowError(
                'not_found', f'任务不存在: {task_id}', status_code=404
            )
        if download and not serialize_task(task).export_allowed:
            raise BuyerShowError(
                'export_requires_human_review',
                '请先完成人工审核确认后再下载导出图片',
                status_code=409,
            )
        path = await asyncio.to_thread(
            self.storage.resolve_task_asset_sync, task_id, filename
        )
        if path is None:
            raise BuyerShowError('not_found', '结果图片不存在', status_code=404)
        return path

    async def resolve_source_asset(self, image_id: str) -> Path:
        path = await asyncio.to_thread(
            self.storage.get_source_path_sync, image_id
        )
        if path is None:
            raise BuyerShowError('not_found', '原参考图不存在', status_code=404)
        return path

    async def resolve_color_asset(self, color_id: str, index: int) -> Path:
        path = await asyncio.to_thread(
            self.colors.resolve_asset_sync, color_id, index
        )
        if path is None:
            raise BuyerShowError(
                'not_found', '色系参考图不存在', status_code=404
            )
        return path

    async def delete_tasks(self, task_ids: list[str]) -> list[str]:
        return await asyncio.to_thread(self.storage.delete_tasks_sync, task_ids)


def get_buyershow_service(
    root: Path = Depends(get_buyershow_root),
) -> BuyerShowService:
    """FastAPI dependency returning a BuyerShowService bound to ``root``."""
    return BuyerShowService(root)
