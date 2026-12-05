"""Store-scoped, read-only platform checks and local media preparation."""

import asyncio
from hashlib import sha256
from typing import Annotated

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
)
from fastapi.routing import APIRoute
import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.database import get_db
from app.main_3_4.repository import require_taobao_store
from app.main_3_4.wiring import get_browser_manager
from app.merchant_media import MediaError, crop, quota, video_reuse
from app.models.store import Store
from app.models.user import User
from app.open_platform import video_channel
from app.open_platform.base import GatewayError
from app.routers.open_platform import get_transport as get_top_transport
from app.video_studio import VideoStudioError

_NO_CACHE = {'Cache-Control': 'no-store'}


class MediaRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request: Request):
            try:
                response = await handler(request)
            except MediaError as exc:
                raise HTTPException(
                    exc.status,
                    detail={
                        'code': exc.code,
                        'message': str(exc),
                    },
                    headers=_NO_CACHE,
                ) from None
            response.headers.update(_NO_CACHE)
            return response

        return handle


router = APIRouter(
    prefix='/api/stores/{store_id}/merchant-media',
    tags=['merchant-media'],
    route_class=MediaRoute,
)


async def get_store(
    store_id: str,
    _user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Store:
    return await require_taobao_store(db, store_id)


@router.get('/capabilities')
async def capabilities(store: Store = Depends(get_store)) -> dict:
    direct_video = await asyncio.to_thread(
        video_channel.direct_video_capability, store.id,
    )
    return {
        'quota': {
            'source': quota.SOURCE,
            'store_bound': quota.configured_seller_for(store.id) is not None,
            'default_warn_at': 80,
        },
        'crop': {
            'available': await asyncio.to_thread(crop.local_crop_available),
            'mode': 'local_center_crop',
            'platform_verified': False,
            'max_bytes': crop.MAX_IMAGE_BYTES,
            'max_output_width': crop.MAX_OUTPUT_WIDTH,
        },
        'direct_video': direct_video,
        'video_reuse': {
            'adapter_configured': direct_video['adapter_configured'],
            'requires_confirm_reuse': True,
            'platform_verified': False,
            'max_bytes': video_reuse.MAX_VIDEO_BYTES,
        },
    }


@router.get('/quota')
async def picture_quota(
    store: Store = Depends(get_store),
    warn_at: Annotated[int, Query(ge=1, le=100)] = 80,
    transport=Depends(get_top_transport),
) -> dict:
    seller_id = quota.configured_seller_for(store.id)
    if seller_id is None:
        raise MediaError('quota_unconfigured', quota.UNCONFIGURED, 503)
    client = await asyncio.to_thread(quota.top_client, transport)
    try:
        return await quota.read_top_quota(client, seller_id, warn_at)
    except (GatewayError, httpx.HTTPError):
        raise MediaError(
            'quota_query_failed',
            '图片空间查询失败。请检查淘宝授权、接口权限与网络。',
            502,
        ) from None


@router.post('/crop')
async def crop_local_image(
    file: Annotated[UploadFile, File()],
    output_width: Annotated[int | None, Form()] = None,
    _store: Store = Depends(get_store),
) -> Response:
    if file.size is not None and file.size > crop.MAX_IMAGE_BYTES:
        raise MediaError('crop_too_large', '图片文件超过 20 MiB。', 413)
    data = await file.read(crop.MAX_IMAGE_BYTES + 1)
    image = await asyncio.to_thread(crop.crop_image, data, output_width)
    return Response(
        image.content,
        media_type=image.media_type,
        headers={
            'Content-Disposition': f'attachment; filename="{image.filename}"',
            'X-Image-Width': str(image.width),
            'X-Image-Height': str(image.height),
            'X-Content-Type-Options': 'nosniff',
        },
    )


@router.post('/video/reuse-check')
async def check_video_reuse(
    file: Annotated[UploadFile, File()],
    store: Store = Depends(get_store),
    manager=Depends(get_browser_manager),
) -> dict:
    direct_video = await asyncio.to_thread(
        video_channel.direct_video_capability, store.id,
    )
    if not direct_video['available']:
        raise HTTPException(
            status_code=503,
            detail={
                'code': 'DIRECT_VIDEO_UNCONFIGURED',
                'message': direct_video['reason'],
                'direct_video': direct_video,
            },
            headers=_NO_CACHE,
        )
    if file.size is not None and file.size > video_reuse.MAX_VIDEO_BYTES:
        raise MediaError('video_too_large', '视频文件超过 500 MiB。', 413)
    digest = sha256()
    count = 0
    while block := await file.read(video_reuse.CHUNK_BYTES):
        count += len(block)
        if count > video_reuse.MAX_VIDEO_BYTES:
            raise MediaError('video_too_large', '视频文件超过 500 MiB。', 413)
        digest.update(block)
    if not count:
        raise MediaError('video_empty', '请选择非空视频文件。', 422)
    try:
        return await video_channel.check_configured_direct_video_reuse(
            store,
            manager,
            digest.hexdigest(),
        )
    except VideoStudioError as exc:
        if exc.code in ('DIRECT_VIDEO_UNCONFIGURED', 'DIRECT_VIDEO_ADAPTER_FAILED'):
            raise HTTPException(
                status_code=exc.status_code,
                detail={
                    'code': exc.code,
                    'message': exc.message,
                    'direct_video': {**direct_video, **exc.detail_extra},
                },
                headers=_NO_CACHE,
            ) from None
        message = (
            '请在已授权的店铺页面人工完成验证后重试。'
            if exc.code == 'HUMAN_REQUIRED'
            else '未能确认同店视频，请检查授权与适配器。'
        )
        raise MediaError(exc.code, message, exc.status_code) from None
    except Exception:
        raise MediaError(
            'video_query_failed',
            '视频查询失败。未上传或绑定视频。',
            502,
        ) from None
