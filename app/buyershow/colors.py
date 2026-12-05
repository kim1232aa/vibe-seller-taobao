"""Async-safe color-series library operations backed by ``ColorManager``."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from urllib.parse import quote
import uuid

from app.buyershow.gateway import BuyerShowError
from app.buyershow.schemas import ColorLibraryOut
from app.buyershow.serializers import serialize_color_library
from app.buyershow.storage import BuyerShowStorage, ColorConfigCorruptedError
from app.main_3_4.ai_generator_prompts import ensure_outside_repo
from app.main_3_4.color_library import ColorManager


def _annotate_queues_dict(mgr: ColorManager) -> dict[str, Any]:
    raw = mgr.to_dict()
    for q in raw.get('queues') or []:
        paths = list(q.get('images') or [])
        q['exists_flags'] = [Path(p).is_file() for p in paths]
    return raw


class ColorLibraryService:
    """Thread-offloaded CRUD, folder scanning, and round-robin drawing."""

    def __init__(self, storage: BuyerShowStorage) -> None:
        self.storage = storage

    def _mgr(self) -> ColorManager:
        try:
            return self.storage.get_color_manager_sync()
        except ColorConfigCorruptedError as exc:
            raise BuyerShowError(
                'color_config_corrupted', str(exc), status_code=409
            ) from exc

    async def get_library(self) -> ColorLibraryOut:
        raw = await asyncio.to_thread(self._get_library_sync)
        return serialize_color_library(raw)

    def _get_library_sync(self) -> dict[str, Any]:
        return _annotate_queues_dict(self._mgr())

    async def add_queue(
        self, *, name: str, color_id: str = '', folder: str = ''
    ) -> ColorLibraryOut:
        raw = await asyncio.to_thread(
            self._add_queue_sync,
            name.strip(),
            color_id.strip(),
            folder.strip(),
        )
        return serialize_color_library(raw)

    def _add_queue_sync(
        self, name: str, color_id: str, folder: str
    ) -> dict[str, Any]:
        if folder:
            target = Path(folder)
            if not target.is_dir():
                raise BuyerShowError(
                    'invalid_request',
                    f'指定文件夹不存在: {folder}',
                    status_code=400,
                )
            ensure_outside_repo(target)
            folder = str(target)
        mgr = self._mgr()
        effective_id = color_id or f'c_{uuid.uuid4().hex[:10]}'
        mgr.add_color_queue(color_id=effective_id, name=name, folder=folder)
        return _annotate_queues_dict(mgr)

    async def delete_queue(self, color_id: str) -> ColorLibraryOut:
        removed, raw = await asyncio.to_thread(
            self._delete_queue_sync, color_id
        )
        if not removed:
            raise BuyerShowError(
                'not_found', f'色系不存在: {color_id}', status_code=404
            )
        return serialize_color_library(raw)

    def _delete_queue_sync(self, color_id: str) -> tuple[bool, dict[str, Any]]:
        mgr = self._mgr()
        q = mgr.get_color_queue(color_id)
        if q is None:
            return False, _annotate_queues_dict(mgr)
        for img_p in list(q.images):
            self.storage.unlink_managed_color_image_sync(img_p)
        ok = mgr.remove_color_queue(color_id)
        return ok, _annotate_queues_dict(mgr)

    async def upload_images(
        self, color_id: str, files: list[tuple[str, bytes]]
    ) -> ColorLibraryOut:
        if not files:
            raise BuyerShowError(
                'invalid_request', '请至少选择一张参考图片', status_code=400
            )
        raw = await asyncio.to_thread(
            self._upload_images_sync, color_id, files
        )
        return serialize_color_library(raw)

    def _upload_images_sync(
        self, color_id: str, files: list[tuple[str, bytes]]
    ) -> dict[str, Any]:
        mgr = self._mgr()
        if mgr.get_color_queue(color_id) is None:
            raise BuyerShowError(
                'not_found', f'色系不存在: {color_id}', status_code=404
            )
        for fname, raw_bytes in files:
            try:
                saved_path = self.storage.save_color_image_sync(
                    color_id, fname, raw_bytes
                )
            except ValueError as exc:
                raise BuyerShowError(
                    'invalid_request', str(exc), status_code=400
                ) from exc
            mgr.add_image_to_queue(color_id, str(saved_path))
        return _annotate_queues_dict(mgr)

    async def delete_image(
        self,
        color_id: str,
        *,
        index: int | None = None,
        image_name: str | None = None,
    ) -> ColorLibraryOut:
        raw = await asyncio.to_thread(
            self._delete_image_sync, color_id, index, image_name
        )
        return serialize_color_library(raw)

    def _delete_image_sync(
        self, color_id: str, index: int | None, image_name: str | None
    ) -> dict[str, Any]:
        mgr = self._mgr()
        q = mgr.get_color_queue(color_id)
        if q is None:
            raise BuyerShowError(
                'not_found', f'色系不存在: {color_id}', status_code=404
            )
        target_path: str | None = None
        if index is not None and 0 <= index < len(q.images):
            target_path = q.images[index]
        elif image_name:
            target_path = next(
                (p for p in q.images if Path(p).name == image_name), None
            )
        if not target_path:
            raise BuyerShowError(
                'not_found', '待删除的色系参考图不存在', status_code=404
            )
        mgr.remove_image_from_queue(color_id, target_path)
        self.storage.unlink_managed_color_image_sync(target_path)
        return _annotate_queues_dict(mgr)

    async def scan_folder(
        self, color_id: str, folder: str
    ) -> ColorLibraryOut:
        raw = await asyncio.to_thread(
            self._scan_folder_sync, color_id, folder.strip()
        )
        return serialize_color_library(raw)

    def _scan_folder_sync(
        self, color_id: str, folder: str
    ) -> dict[str, Any]:
        target = Path(folder)
        if not target.is_dir():
            raise BuyerShowError(
                'invalid_request', f'文件夹不存在: {folder}', status_code=400
            )
        ensure_outside_repo(target)
        mgr = self._mgr()
        q = mgr.get_color_queue(color_id)
        if q is None:
            raise BuyerShowError(
                'not_found', f'色系不存在: {color_id}', status_code=404
            )
        q.scan_folder(str(target))
        mgr.save()
        return _annotate_queues_dict(mgr)

    async def match_preview(
        self, detected_text: str, count: int = 1
    ) -> dict[str, Any]:
        return await asyncio.to_thread(
            self._match_preview_sync, detected_text, count
        )

    def _match_preview_sync(
        self, detected_text: str, count: int
    ) -> dict[str, Any]:
        try:
            mgr = ColorManager(
                self.storage.color_config_file, initialize_missing=False
            )
        except ValueError as exc:
            raise BuyerShowError(
                'color_config_corrupted', str(exc), status_code=409
            ) from exc
        queue, is_fallback, reason = mgr.match_color_queue(detected_text)
        live_entries = (
            [
                (idx, img_p)
                for idx, img_p in enumerate(queue.images)
                if Path(img_p).is_file()
            ]
            if queue
            else []
        )
        if not queue or not live_entries:
            return {
                'ok': False,
                'matched_color_id': queue.color_id if queue else '',
                'matched_color_name': queue.name if queue else '',
                'is_fallback': is_fallback,
                'decision_reason': reason,
                'preview_images': [],
            }
        n = len(live_entries)
        take = max(1, min(count, n))
        preview: list[dict[str, Any]] = []
        for offset in range(take):
            pos = (queue.current_index + offset) % n
            orig_idx, img_p = live_entries[pos]
            preview.append({
                'name': Path(img_p).name,
                'url': (
                    f'/api/buyershow/assets/color/'
                    f'{quote(queue.color_id)}/{orig_idx}'
                ),
                'color_id': queue.color_id,
                'color_name': queue.name,
            })
        return {
            'ok': True,
            'matched_color_id': queue.color_id,
            'matched_color_name': queue.name,
            'is_fallback': is_fallback,
            'decision_reason': reason,
            'preview_images': preview,
        }

    def draw_reference_images_sync(
        self,
        detected_color: str,
        count: int,
        explicit_color_id: str | None,
    ) -> dict[str, Any]:
        mgr = self._mgr()
        with mgr._lock:
            if explicit_color_id:
                q = mgr.get_color_queue(explicit_color_id)
                if q is None:
                    return {
                        'ok': False,
                        'msg': f'指定色系不存在: {explicit_color_id}',
                    }
                picked = q.draw(count=count)
                if not picked:
                    return {
                        'ok': False,
                        'msg': f'色系 [{q.name}] 无可用在线参考图',
                    }
                mgr.save()
                color_id = q.color_id
                color_name = q.name
                is_fallback = False
                reason = f'用户手动指定色系 [{q.name}]'
            else:
                res = mgr.draw_reference_images(
                    detected_text=detected_color, count=count
                )
                if not res.get('ok'):
                    return {
                        'ok': False,
                        'msg': (
                            res.get('msg')
                            or '多色系参考图库为空，请先上传商品参考图'
                        ),
                    }
                picked = list(res.get('images') or [])
                color_id = str(res.get('color_id') or '')
                color_name = str(res.get('color_name') or '')
                is_fallback = bool(res.get('is_fallback', False))
                reason = str(res.get('decision_reason') or '')

            q_obj = mgr.get_color_queue(color_id)
            q_imgs = list(q_obj.images) if q_obj else []
        drawn_refs: list[dict[str, str]] = []
        for p_str in picked:
            idx = q_imgs.index(p_str) if p_str in q_imgs else 0
            drawn_refs.append({
                'name': Path(p_str).name,
                'url': f'/api/buyershow/assets/color/{quote(color_id)}/{idx}',
                'color_id': color_id,
                'color_name': color_name,
            })
        return {
            'ok': True,
            'paths': picked,
            'color_id': color_id,
            'color_name': color_name,
            'is_fallback': is_fallback,
            'decision_reason': reason,
            'drawn_refs': drawn_refs,
        }

    def resolve_asset_sync(self, color_id: str, index: int) -> Path | None:
        mgr = self._mgr()
        q = mgr.get_color_queue(color_id)
        if q is None or index < 0 or index >= len(q.images):
            return None
        candidate = Path(q.images[index])
        return candidate if candidate.is_file() else None
