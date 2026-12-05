"""Create product-bound video projects from human-confirmed main images."""

from __future__ import annotations

import asyncio
from collections import defaultdict

from sqlalchemy.ext.asyncio import AsyncSession

from app.main_3_4 import repository as repo
from app.main_3_4.slot_state import is_candidate_human_approved
from app.main_3_4.slot_utils import candidate_target_aspect
from app.models.main_3_4 import Main34Candidate
from app.taobao_publish.models import (
    DEFAULT_ASPECT_TOLERANCE,
    ImageAspect,
    image_aspect,
)
from app.video_studio import VideoStudioError, storage
from app.video_studio.safe_paths import (
    MAX_ASSET_BYTES,
    validate_and_decode_image_bytes,
)
from app.video_studio.schemas import (
    CreateProjectFromItemRequest,
    CreateProjectRequest,
    ProjectStatus,
    VideoProjectOut,
)

_item_locks: defaultdict[tuple[str, str], asyncio.Lock] = defaultdict(
    asyncio.Lock
)


def _create_with_images(
    request: CreateProjectRequest,
    candidates: list[Main34Candidate],
    project: VideoProjectOut | None = None,
) -> VideoProjectOut:
    images = []
    for candidate in candidates:
        path = repo.resolve_candidate_path(candidate, require_exists=True)
        with path.open('rb') as source:
            raw = source.read(MAX_ASSET_BYTES + 1)
        width, height, ext = validate_and_decode_image_bytes(
            raw, filename=path.name
        )
        if (
            image_aspect(width, height, DEFAULT_ASPECT_TOLERANCE)
            != ImageAspect.PORTRAIT
        ):
            raise VideoStudioError(
                'MAIN_IMAGE_ASPECT_INVALID',
                '已确认的主图文件不是 3:4，请重新核对主图',
                status_code=409,
            )
        images.append((raw, width, height, ext, path.name))

    project = project or storage.create_project_sync(request)
    for raw, width, height, ext, name in images:
        project, _asset = storage.store_project_asset_sync(
            project.id,
            raw_bytes=raw,
            width=width,
            height=height,
            ext=ext,
            source_type='local_path',
            source_name=name,
        )

    def inherit_image_confirmation(p: VideoProjectOut) -> VideoProjectOut:
        confirmation = p.confirmations.images.model_copy(
            update={
                'confirmed': True,
                'confirmed_at': storage.now_iso(),
                'asset_ids': [asset.asset_id for asset in p.assets],
                'note': '沿用主图补齐中已人工确认的 3:4 主图：'
                + ', '.join(c.candidate_id for c in candidates),
            }
        )
        return p.model_copy(
            update={
                'status': ProjectStatus.IMAGES_CONFIRMED,
                'confirmations': p.confirmations.model_copy(
                    update={'images': confirmation}
                ),
            }
        )

    return storage.update_project_sync(project.id, inherit_image_confirmation)


async def create_project_from_item(
    db: AsyncSession, body: CreateProjectFromItemRequest
) -> VideoProjectOut:
    item_id = (body.item_id or '').strip()
    store_id = (body.store_id or '').strip()
    if not item_id or not store_id:
        raise VideoStudioError(
            'TARGET_ITEM_REQUIRED',
            '从商品创建视频需要店铺和商品 ID',
            status_code=400,
        )
    await repo.require_taobao_store(db, store_id)
    item = await repo.find_item(db, store_id, item_id)
    async with _item_locks[(store_id, item.item_id)]:
        project = None
        if body.reuse_existing:
            existing = await asyncio.to_thread(
                storage.list_projects_sync,
                store_id=store_id,
                item_id=item.item_id,
            )
            if existing:
                project = existing[0]
                if project.assets or project.status not in (
                    ProjectStatus.DRAFT,
                    ProjectStatus.FAILED,
                ):
                    return project
        candidates = [
            candidate
            for candidate in await repo.active_candidates_for_item(db, item.id)
            if candidate_target_aspect(candidate) == '3:4'
            and is_candidate_human_approved(candidate)
        ]
        if not candidates:
            raise VideoStudioError(
                'CONFIRMED_MAIN_IMAGES_REQUIRED',
                '请先在主图补齐中人工确认至少一张 3:4 主图',
                status_code=409,
            )
        title = body.title or item.title[:120] or f'商品 {item.item_id}'
        request = CreateProjectRequest(
            **body.model_dump(
                exclude={
                    'title',
                    'product_name',
                    'store_id',
                    'item_id',
                    'reuse_existing',
                }
            ),
            title=title,
            product_name=body.product_name or item.title[:120] or title,
            store_id=store_id,
            item_id=item.item_id,
        )
        return await asyncio.to_thread(
            _create_with_images, request, candidates, project
        )
