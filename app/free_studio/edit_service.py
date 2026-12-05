"""Local Pillow image-editing & PSD asset service for Free Studio."""

from __future__ import annotations

import asyncio
import base64
from pathlib import Path
from typing import Any

from app.free_studio import FreeStudioError
from app.free_studio.image_ops import (
    adjust_image_bytes,
    composite_layers_bytes,
    crop_image_bytes,
    purify_or_cutout_white_bytes,
    resize_image_bytes,
    rotate_image_bytes,
    split_image_bytes,
)
from app.free_studio.psd_codec import (
    image_bytes_to_psd_bytes,
    psd_bytes_to_png_bytes,
)
from app.free_studio.schemas import (
    ImageAdjustRequest,
    ImageCompositeLayerRequest,
    ImageCropRequest,
    ImageEditResultOut,
    ImageMaskSaveRequest,
    ImageResizeRequest,
    ImageRotateRequest,
    ImageSourceRefIn,
    ImageSplitRequest,
    ImageSplitResultOut,
    ImageWhiteProcessRequest,
    ReferenceAssetOut,
)
from app.free_studio.serializers import serialize_reference
from app.free_studio.storage import FreeStudioStorage
from app.free_studio.storage_utils import MAX_IMAGE_BYTES

_MAX_DATA_URL_BYTES = MAX_IMAGE_BYTES


def decode_image_data_url(data_url: str) -> bytes:
    cleaned = (data_url or '').strip()
    if ',' not in cleaned or not cleaned.startswith('data:image/'):
        raise FreeStudioError(
            'invalid_image', '无效的图片 DataURL 格式', status_code=400
        )
    header, b64 = cleaned.split(',', 1)
    if ';base64' not in header.lower():
        raise FreeStudioError(
            'invalid_image', '仅支持 Base64 图片数据', status_code=400
        )
    try:
        raw = base64.b64decode(b64, validate=True)
    except (ValueError, TypeError) as exc:
        raise FreeStudioError(
            'invalid_image', f'Base64 解码失败: {exc}', status_code=400
        ) from exc
    if not raw or len(raw) > _MAX_DATA_URL_BYTES:
        raise FreeStudioError(
            'invalid_image',
            '图层或蒙版图片大小不合法（≤20MB）',
            status_code=400,
        )
    return raw


class FreeStudioEditService:
    """Async wrapper over pure-Pillow image editing and PSD conversion."""

    def __init__(self, storage: FreeStudioStorage) -> None:
        self.storage = storage

    async def export_source_psd(
        self,
        *,
        ref_id: str | None = None,
        session_id: str | None = None,
        turn_id: str | None = None,
        image_id: str | None = None,
    ) -> tuple[str, bytes]:
        def _build() -> tuple[str, bytes]:
            raw, name = self.storage.read_source_bytes_sync(
                ref_id=ref_id,
                session_id=session_id,
                turn_id=turn_id,
                image_id=image_id,
            )
            stem = Path(name).stem or 'free_studio'
            psd = image_bytes_to_psd_bytes(raw, layer_name=stem[:80])
            return f'{stem[:60]}.psd', psd

        return await asyncio.to_thread(_build)

    async def _resolve_source_bytes(
        self, src: ImageSourceRefIn
    ) -> tuple[bytes, str, str | None]:
        def _read() -> tuple[bytes, str, str | None]:
            raw, name = self.storage.read_source_bytes_sync(
                ref_id=src.ref_id,
                session_id=src.session_id,
                turn_id=src.turn_id,
                image_id=src.image_id,
            )
            return raw, name, src.ref_id

        return await asyncio.to_thread(_read)

    async def _save_edited_asset(
        self,
        *,
        src: ImageSourceRefIn,
        raw_bytes: bytes,
        suffix_label: str,
        operation: str,
        note: str = '',
        source_ref_id: str | None = None,
    ) -> ImageEditResultOut:
        def _save() -> dict[str, Any]:
            base_name = src.name or (f'{src.image_id or src.ref_id or "image"}')
            stem = Path(base_name).stem or 'edited'
            return self.storage.save_reference_sync(
                filename=f'{stem}_{suffix_label}.png',
                raw_bytes=raw_bytes,
                usage=src.usage,
            )

        rec = await asyncio.to_thread(_save)
        return ImageEditResultOut(
            asset=serialize_reference(rec),
            source_ref_id=source_ref_id or src.ref_id,
            operation=operation,
            note=note,
        )

    async def edit_crop(self, req: ImageCropRequest) -> ImageEditResultOut:
        raw, _name, src_ref = await self._resolve_source_bytes(req)
        cropped = await asyncio.to_thread(
            crop_image_bytes,
            raw,
            x=req.x,
            y=req.y,
            width=req.width,
            height=req.height,
            normalized=req.normalized,
        )
        return await self._save_edited_asset(
            src=req,
            raw_bytes=cropped,
            suffix_label='crop',
            operation='crop',
            source_ref_id=src_ref,
        )

    async def edit_rotate(self, req: ImageRotateRequest) -> ImageEditResultOut:
        raw, _name, src_ref = await self._resolve_source_bytes(req)
        rotated = await asyncio.to_thread(
            rotate_image_bytes,
            raw,
            angle=req.angle,
            flip_x=req.flip_x,
            flip_y=req.flip_y,
            fill_white=req.fill_white,
        )
        return await self._save_edited_asset(
            src=req,
            raw_bytes=rotated,
            suffix_label='rot',
            operation='rotate',
            source_ref_id=src_ref,
        )

    async def edit_resize(self, req: ImageResizeRequest) -> ImageEditResultOut:
        raw, _name, src_ref = await self._resolve_source_bytes(req)
        resized = await asyncio.to_thread(
            resize_image_bytes, raw, width=req.width, height=req.height
        )
        return await self._save_edited_asset(
            src=req,
            raw_bytes=resized,
            suffix_label=f'{req.width}x{req.height}',
            operation='resize',
            note='常规 Lanczos 重采样缩放（非 AI 超分放大）',
            source_ref_id=src_ref,
        )

    async def edit_split(self, req: ImageSplitRequest) -> ImageSplitResultOut:
        raw, name, src_ref = await self._resolve_source_bytes(req)
        tiles = await asyncio.to_thread(
            split_image_bytes,
            raw,
            mode=req.mode,
            cols=req.cols,
            rows=req.rows,
        )

        def _save_all() -> list[ReferenceAssetOut]:
            stem = Path(req.name or name).stem or 'split'
            out: list[ReferenceAssetOut] = []
            for idx, tile in enumerate(tiles, start=1):
                rec = self.storage.save_reference_sync(
                    filename=f'{stem}_part{idx}.png',
                    raw_bytes=tile,
                    usage=req.usage,
                )
                out.append(serialize_reference(rec))
            return out

        assets = await asyncio.to_thread(_save_all)
        return ImageSplitResultOut(
            assets=assets, source_ref_id=src_ref, operation='split'
        )

    async def edit_white_bg(
        self, req: ImageWhiteProcessRequest
    ) -> ImageEditResultOut:
        raw, _name, src_ref = await self._resolve_source_bytes(req)
        processed = await asyncio.to_thread(
            purify_or_cutout_white_bytes,
            raw,
            action=req.action,
            tolerance=req.tolerance,
        )
        note = (
            '边缘白色连通泛洪透明抠图（非 AI 语义分割）'
            if req.action == 'cutout'
            else '边缘近白背景统一净化为纯白 #FFFFFF'
        )
        return await self._save_edited_asset(
            src=req,
            raw_bytes=processed,
            suffix_label=req.action,
            operation='white_bg',
            note=note,
            source_ref_id=src_ref,
        )

    async def edit_adjust(self, req: ImageAdjustRequest) -> ImageEditResultOut:
        raw, _name, src_ref = await self._resolve_source_bytes(req)
        adjusted = await asyncio.to_thread(
            adjust_image_bytes,
            raw,
            brightness=req.brightness,
            contrast=req.contrast,
            saturation=req.saturation,
            sharpness=req.sharpness,
        )
        return await self._save_edited_asset(
            src=req,
            raw_bytes=adjusted,
            suffix_label='adj',
            operation='adjust',
            source_ref_id=src_ref,
        )

    async def edit_composite(
        self, req: ImageCompositeLayerRequest
    ) -> ImageEditResultOut:
        base_bytes, _name, src_ref = await self._resolve_source_bytes(req.base)
        if req.overlay_ref_id:
            overlay_bytes, _ = await asyncio.to_thread(
                self.storage.read_source_bytes_sync, ref_id=req.overlay_ref_id
            )
        elif req.overlay_data_url:
            overlay_bytes = decode_image_data_url(req.overlay_data_url)
        else:
            raise FreeStudioError(
                'missing_overlay', '请提供要叠合的图层或涂鸦图', status_code=400
            )
        merged = await asyncio.to_thread(
            composite_layers_bytes,
            base_bytes,
            overlay_bytes,
            x=req.x,
            y=req.y,
            scale=req.scale,
            opacity=req.opacity,
        )
        synthetic_src = ImageSourceRefIn(
            ref_id=req.base.ref_id,
            usage=req.usage,
            name=req.name or req.base.name,
        )
        return await self._save_edited_asset(
            src=synthetic_src,
            raw_bytes=merged,
            suffix_label='layer',
            operation='composite',
            source_ref_id=src_ref,
        )

    async def edit_save_mask(
        self, req: ImageMaskSaveRequest
    ) -> ImageEditResultOut:
        mask_bytes = decode_image_data_url(req.mask_data_url)
        synthetic_src = ImageSourceRefIn(
            ref_id=req.source.ref_id,
            usage=req.usage,
            name=req.name or req.source.name or 'mask.png',
        )
        return await self._save_edited_asset(
            src=synthetic_src,
            raw_bytes=mask_bytes,
            suffix_label='mask',
            operation='mask',
            note='已保存选区蒙版，可用于确认重绘时的局部参考约束。',
            source_ref_id=req.source.ref_id,
        )

    async def decode_psd_to_png(self, raw_bytes: bytes) -> bytes:
        return await asyncio.to_thread(psd_bytes_to_png_bytes, raw_bytes)
