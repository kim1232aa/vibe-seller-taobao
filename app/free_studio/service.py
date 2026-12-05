"""Session, turn, and concurrent batch-generation service for Free Studio."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from app.free_studio import FreeStudioError
from app.free_studio.canvas_service import FreeStudioCanvasService
from app.free_studio.gateway import (
    check_generation_credentials,
    generate_free_studio_image,
    models_overview,
    resolve_effective_aspect_ratio,
)
from app.free_studio.prompt_library import PromptLibrary
from app.free_studio.psd_codec import psd_bytes_to_png_bytes
from app.free_studio.reference_control import (
    inject_reference_instruction,
    normalize_reference_strengths,
)
from app.free_studio.schemas import (
    CreateTurnRequest,
    ReferenceAssetOut,
    SessionDetailOut,
    SessionSummaryOut,
    TurnActionResponse,
)
from app.free_studio.serializers import (
    serialize_reference as _serialize_reference,
    serialize_session as _serialize_session,
    serialize_summary as _serialize_summary,
)
from app.free_studio.sizes import validate_model_size_selection
from app.free_studio.storage import FreeStudioStorage, get_free_studio_root
from app.vision_magpie import MAX_CARD_REFERENCES

GenerateFn = Callable[..., Awaitable[bytes]]
_MAX_BATCH_CONCURRENCY = 4


def _build_api_prompt(
    *,
    prompt: str,
    references: list[dict[str, Any]],
    strengths: dict[str, int],
    reply_context: dict[str, Any] | None,
) -> str:
    clean = (prompt or '').strip()
    if reply_context:
        lines: list[str] = []
        src = str(reply_context.get('source_prompt') or '').strip()
        ai_msg = str(reply_context.get('ai_message') or '').strip()
        if src:
            lines.append(f'[上一轮我的请求] {src}')
        if ai_msg:
            lines.append(f'[你上一轮的反问] {ai_msg}')
        lines.append(f'[我的回答] {clean}')
        clean = '\n'.join(lines)
    return inject_reference_instruction(clean, references, strengths)


class FreeStudioService:
    """Async coordinator for Free Studio sessions & multi-image generation."""

    def __init__(
        self,
        root: Path | str,
        *,
        generate_fn: GenerateFn | None = None,
    ) -> None:
        self.storage = FreeStudioStorage(root)
        self.prompt_library = PromptLibrary(self.storage.root)
        self._generate_fn = generate_fn or generate_free_studio_image
        self._active_tasks: dict[str, asyncio.Task[None]] = {}
        self._cancelled_turns: set[str] = set()
        self.canvas_ops = FreeStudioCanvasService(self)

    def _active_turn_keys(self) -> set[str]:
        return {
            key for key, task in self._active_tasks.items() if not task.done()
        }

    async def get_models(self, *, refresh: bool = False) -> dict[str, Any]:
        return await models_overview(refresh=refresh)

    async def upload_reference(
        self, *, filename: str, raw_bytes: bytes, usage: str = 'general'
    ) -> ReferenceAssetOut:
        clean_raw = raw_bytes
        clean_name = filename
        if filename.lower().endswith('.psd') or raw_bytes[:4] == b'8BPS':
            clean_raw = await asyncio.to_thread(
                psd_bytes_to_png_bytes, raw_bytes
            )
            clean_name = f'{Path(filename).stem or "psd_import"}.png'
        rec = await asyncio.to_thread(
            self.storage.save_reference_sync,
            filename=clean_name,
            raw_bytes=clean_raw,
            usage=usage,
        )
        return _serialize_reference(rec)

    async def reference_from_image(
        self,
        *,
        session_id: str,
        turn_id: str,
        image_id: str,
        usage: str = 'general',
    ) -> ReferenceAssetOut:
        rec = await asyncio.to_thread(
            self.storage.copy_output_as_reference_sync,
            session_id=session_id,
            turn_id=turn_id,
            image_id=image_id,
            usage=usage,
        )
        return _serialize_reference(rec)

    async def list_sessions(self) -> list[SessionSummaryOut]:
        rows = await asyncio.to_thread(
            self.storage.list_sessions_sync, self._active_turn_keys()
        )
        return [_serialize_summary(s) for s in rows]

    async def get_session(self, session_id: str) -> SessionDetailOut:
        row = await asyncio.to_thread(
            self.storage.get_session_sync, session_id, self._active_turn_keys()
        )
        return _serialize_session(row)

    async def rename_session(
        self, session_id: str, title: str
    ) -> SessionDetailOut:
        row = await asyncio.to_thread(
            self.storage.rename_session_sync, session_id, title
        )
        return _serialize_session(row)

    async def delete_session(self, session_id: str) -> None:
        prefix = f'{session_id}:'
        for key in list(self._active_tasks):
            if key.startswith(prefix):
                self._cancelled_turns.add(key)
                self._active_tasks[key].cancel()
        await asyncio.to_thread(self.storage.delete_session_sync, session_id)

    async def clear_sessions(self) -> int:
        for key, task in list(self._active_tasks.items()):
            self._cancelled_turns.add(key)
            task.cancel()
        return await asyncio.to_thread(self.storage.clear_sessions_sync)

    async def delete_turn(
        self, session_id: str, turn_id: str, *, part: str = 'all'
    ) -> SessionDetailOut:
        if part in ('all', 'results'):
            key = f'{session_id}:{turn_id}'
            self._cancelled_turns.add(key)
            task = self._active_tasks.get(key)
            if task and not task.done():
                task.cancel()
        updated = await asyncio.to_thread(
            self.storage.delete_turn_part_sync, session_id, turn_id, part
        )
        assert updated is not None
        return _serialize_session(updated)

    async def cancel_turn(
        self, session_id: str, turn_id: str
    ) -> SessionDetailOut:
        key = f'{session_id}:{turn_id}'
        self._cancelled_turns.add(key)
        task = self._active_tasks.get(key)
        if task and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        session = await asyncio.to_thread(
            self.storage.get_session_sync, session_id, self._active_turn_keys()
        )
        for turn in session.get('turns') or []:
            if turn.get('id') != turn_id:
                continue
            for img in turn.get('images') or []:
                if img.get('status') == 'loading':
                    await asyncio.to_thread(
                        self.storage.record_image_failure_sync,
                        session_id,
                        turn_id,
                        str(img['id']),
                        '已取消生成',
                        canceled=True,
                    )
        return await self.get_session(session_id)

    async def create_turn(self, req: CreateTurnRequest) -> TurnActionResponse:
        prompt = (req.prompt or '').strip()
        if not prompt and req.prompt_template_id:
            template = await asyncio.to_thread(
                self.prompt_library.get_sync, req.prompt_template_id
            )
            prompt = template['prompt']
        if not prompt:
            raise FreeStudioError(
                'invalid_prompt', '请输入提示词', status_code=400
            )
        if len(req.references) > MAX_CARD_REFERENCES:
            raise FreeStudioError(
                'too_many_references',
                f'参考图最多支持 {MAX_CARD_REFERENCES} 张',
                status_code=400,
            )

        effective_mode = 'edit' if req.references else 'generate'
        if req.mode == 'edit' and not req.references:
            raise FreeStudioError(
                'missing_references',
                '图生图模式请至少上传 1 张参考图',
                status_code=400,
            )

        chosen_model, _resolved, provider = check_generation_credentials(
            req.model
        )
        norm_size, norm_aspect, target_pixels = validate_model_size_selection(
            chosen_model, req.output_size, req.aspect_ratio
        )

        ref_items = [r.model_dump() for r in req.references]
        resolved_refs, ref_paths = await asyncio.to_thread(
            self.storage.resolve_references_for_turn_sync, ref_items
        )
        resolved_aspect = await resolve_effective_aspect_ratio(
            model_id=chosen_model,
            output_size=norm_size,
            aspect_ratio=norm_aspect,
            reference_paths=ref_paths,
        )
        strengths = normalize_reference_strengths(
            req.reference_strengths.model_dump()
            if req.reference_strengths
            else None
        )
        reply_dict = (
            req.reply_context.model_dump() if req.reply_context else None
        )
        effective_prompt = _build_api_prompt(
            prompt=prompt,
            references=resolved_refs,
            strengths=strengths,
            reply_context=reply_dict,
        )

        session, turn = await asyncio.to_thread(
            self.storage.create_or_append_turn_sync,
            session_id=req.session_id,
            title=req.title,
            prompt=prompt,
            effective_prompt=effective_prompt,
            model=chosen_model,
            provider=provider,
            mode=effective_mode,
            output_size=norm_size,
            aspect_ratio=norm_aspect,
            resolved_aspect_ratio=resolved_aspect,
            target_pixels=target_pixels,
            count=req.count,
            references=resolved_refs,
            reference_strengths=strengths,
            reply_context=reply_dict,
        )
        sid = str(session['id'])
        tid = str(turn['id'])
        image_ids = [str(im['id']) for im in turn['images']]

        await self._dispatch_turn_images(
            session_id=sid,
            turn_id=tid,
            image_ids=image_ids,
            prompt=effective_prompt,
            model=chosen_model,
            provider=provider,
            output_size=norm_size,
            aspect_ratio=resolved_aspect,
            reference_paths=ref_paths,
            wait=req.wait,
        )
        latest = await self.get_session(sid)
        latest_turn = next(t for t in latest.turns if t.id == tid)
        return TurnActionResponse(session=latest, turn=latest_turn)

    async def regenerate_turn(
        self, session_id: str, turn_id: str, *, wait: bool = False
    ) -> TurnActionResponse:
        session = await asyncio.to_thread(
            self.storage.get_session_sync, session_id, self._active_turn_keys()
        )
        src = next(
            (t for t in session.get('turns') or [] if t.get('id') == turn_id),
            None,
        )
        if not isinstance(src, dict):
            raise FreeStudioError('not_found', '源轮次不存在', status_code=404)
        prompt = str(src.get('prompt') or '').strip()
        if not prompt:
            raise FreeStudioError(
                'prompt_deleted',
                '该轮提示词已删除，无法整轮重新生成',
                status_code=400,
            )
        req = CreateTurnRequest(
            session_id=session_id,
            prompt=prompt,
            model=src.get('model') or None,
            mode=src.get('mode') or 'generate',
            output_size=src.get('output_size') or '2k',
            aspect_ratio=src.get('aspect_ratio') or '',
            count=int(src.get('count') or 1),
            references=[
                {
                    'ref_id': r['ref_id'],
                    'usage': r.get('usage') or 'general',
                    'name': r.get('name'),
                }
                for r in (src.get('references') or [])
                if isinstance(r, dict) and r.get('ref_id')
            ],
            reference_strengths=src.get('reference_strengths'),
            reply_context=src.get('reply_context'),
            wait=wait,
        )
        return await self.create_turn(req)

    async def retry_image(
        self,
        session_id: str,
        turn_id: str,
        image_id: str,
        *,
        wait: bool = False,
    ) -> TurnActionResponse:
        session, turn, new_id = await asyncio.to_thread(
            self.storage.prepare_retry_image_sync,
            session_id,
            turn_id,
            image_id,
        )
        chosen_model, _resolved, provider = check_generation_credentials(
            turn.get('model')
        )
        validate_model_size_selection(
            chosen_model,
            turn.get('output_size'),
            turn.get('aspect_ratio'),
        )
        ref_items = [
            {
                'ref_id': r['ref_id'],
                'usage': r.get('usage') or 'general',
                'name': r.get('name'),
            }
            for r in (turn.get('references') or [])
            if isinstance(r, dict) and r.get('ref_id')
        ]
        _, ref_paths = await asyncio.to_thread(
            self.storage.resolve_references_for_turn_sync, ref_items
        )
        aspect = str(
            turn.get('resolved_aspect_ratio') or turn.get('aspect_ratio') or ''
        )
        await self._dispatch_turn_images(
            session_id=str(session['id']),
            turn_id=str(turn['id']),
            image_ids=[new_id],
            prompt=str(
                turn.get('effective_prompt') or turn.get('prompt') or ''
            ),
            model=chosen_model,
            provider=provider,
            output_size=str(turn.get('output_size') or '2k'),
            aspect_ratio=aspect,
            reference_paths=ref_paths,
            wait=wait,
        )
        latest = await self.get_session(session_id)
        latest_turn = next(t for t in latest.turns if t.id == turn_id)
        return TurnActionResponse(session=latest, turn=latest_turn)

    async def _dispatch_turn_images(
        self,
        *,
        session_id: str,
        turn_id: str,
        image_ids: list[str],
        prompt: str,
        model: str,
        provider: str,
        output_size: str,
        aspect_ratio: str,
        reference_paths: list[Path],
        wait: bool,
    ) -> None:
        key = f'{session_id}:{turn_id}'
        self._cancelled_turns.discard(key)
        existing = self._active_tasks.get(key)
        if existing and not existing.done():
            existing.cancel()

        async def _runner() -> None:
            ok = await asyncio.to_thread(
                self.storage.mark_turn_generating_sync, session_id, turn_id
            )
            if not ok:
                return
            sem = asyncio.Semaphore(_MAX_BATCH_CONCURRENCY)

            async def _one(iid: str) -> None:
                async with sem:
                    if key in self._cancelled_turns:
                        await asyncio.to_thread(
                            self.storage.record_image_failure_sync,
                            session_id,
                            turn_id,
                            iid,
                            '已取消生成',
                            canceled=True,
                        )
                        return
                    try:
                        raw = await self._generate_fn(
                            prompt=prompt,
                            model=model,
                            provider=provider,
                            aspect_ratio=aspect_ratio,
                            reference_paths=reference_paths,
                            staging_parent=self.storage.staging_dir,
                            output_size=output_size,
                            stop_checker=lambda: key in self._cancelled_turns,
                        )
                    except asyncio.CancelledError:
                        await asyncio.to_thread(
                            self.storage.record_image_failure_sync,
                            session_id,
                            turn_id,
                            iid,
                            '已取消生成',
                            canceled=True,
                        )
                        raise
                    except FreeStudioError as exc:
                        await asyncio.to_thread(
                            self.storage.record_image_failure_sync,
                            session_id,
                            turn_id,
                            iid,
                            exc.message,
                            canceled=exc.code == 'cancelled',
                        )
                    except Exception as exc:
                        await asyncio.to_thread(
                            self.storage.record_image_failure_sync,
                            session_id,
                            turn_id,
                            iid,
                            str(exc).strip() or type(exc).__name__,
                        )
                    else:
                        await asyncio.to_thread(
                            self.storage.record_image_success_sync,
                            session_id,
                            turn_id,
                            iid,
                            raw,
                        )

            await asyncio.gather(*(_one(iid) for iid in image_ids))

        task = asyncio.create_task(_runner())
        self._active_tasks[key] = task

        def _cleanup(done_task: asyncio.Task[None]) -> None:
            if self._active_tasks.get(key) is done_task:
                self._active_tasks.pop(key, None)

        task.add_done_callback(_cleanup)
        if wait:
            await task

    async def wait_idle(self) -> None:
        """Await all in-flight generation tasks (useful in offline tests)."""
        while True:
            pending = [t for t in self._active_tasks.values() if not t.done()]
            if not pending:
                break
            await asyncio.gather(*pending, return_exceptions=True)

    async def shutdown(self) -> None:
        for task in list(self._active_tasks.values()):
            if not task.done():
                task.cancel()
        if self._active_tasks:
            await asyncio.gather(
                *self._active_tasks.values(), return_exceptions=True
            )
        self._active_tasks.clear()


_SERVICE_SINGLETON: FreeStudioService | None = None
_SERVICE_ROOT: Path | None = None


def get_free_studio_service() -> FreeStudioService:
    global _SERVICE_SINGLETON, _SERVICE_ROOT
    root = get_free_studio_root()
    if _SERVICE_SINGLETON is None or root != _SERVICE_ROOT:
        _SERVICE_SINGLETON = FreeStudioService(root)
        _SERVICE_ROOT = root
    return _SERVICE_SINGLETON
