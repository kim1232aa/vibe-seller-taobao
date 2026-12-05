"""Opt-in competitor reverse/migration routes; register router in main app."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    Query,
    Response,
    UploadFile,
)
from fastapi.responses import FileResponse

from app.auth import get_current_user
from app.models.user import User
from app.video_studio import VideoStudioError
from app.video_studio.acoustic_muse import MAX_MEDIA_UPLOAD_BYTES
from app.video_studio.reverse_models import (
    ApplyMigrationRequest,
    MigrateRequest,
    ReverseOptions,
    ReverseRunRequest,
    ReverseState,
)
from app.video_studio.reverse_service import (
    apply_migration,
    get_state,
    import_reference_upload,
    run_migration,
    run_stage1,
    transcribe_reference,
)
from app.video_studio.reverse_store import frame_path_sync, update_state_sync
from app.video_studio.schemas import VideoProjectOut
from app.video_studio.transcribe import local_whisper_capability

router = APIRouter(
    prefix='/api/video-studio',
    tags=['video-reverse'],
    dependencies=[Depends(get_current_user)],
)
_ROOT = '/projects/{project_id}/reverse'
_NO_STORE = {'Cache-Control': 'no-store'}


def get_reverse_gateway_client() -> Any:
    return None


def _error(exc: VideoStudioError) -> HTTPException:
    return HTTPException(
        status_code=exc.status_code,
        detail={'code': exc.code, 'message': exc.message, **exc.detail_extra},
        headers=_NO_STORE,
    )


@router.get('/reverse/capabilities')
async def capabilities(
    response: Response,
    local_model: str = Query('base', min_length=1, max_length=80),
) -> dict[str, Any]:
    response.headers.update(_NO_STORE)
    local = await asyncio.to_thread(local_whisper_capability, local_model)
    return {
        'local': {'available': local['available'], 'message': local['message']},
        'modes': ['auto', 'model', 'local', 'cloud'],
        'cloud_verified': False,
        'cloud_message': '云端与多模态能力以调用结果为准，当前未验证网关支持',
    }


@router.get(_ROOT, response_model=ReverseState)
async def get_reverse_state(project_id: str, response: Response):
    response.headers.update(_NO_STORE)
    try:
        return await get_state(project_id)
    except VideoStudioError as exc:
        raise _error(exc) from exc


@router.put(_ROOT + '/options', response_model=ReverseState)
async def save_reverse_options(project_id: str, body: ReverseOptions):
    try:
        return await asyncio.to_thread(
            update_state_sync,
            project_id,
            lambda state: state.model_copy(update={'options': body}),
        )
    except VideoStudioError as exc:
        raise _error(exc) from exc


@router.post(_ROOT + '/reference', response_model=ReverseState)
async def upload_reference(
    project_id: str,
    file: UploadFile = File(...),
    _user: User = Depends(get_current_user),
):
    chunks, total = [], 0
    while chunk := await file.read(1024 * 1024):
        total += len(chunk)
        if total > MAX_MEDIA_UPLOAD_BYTES:
            raise HTTPException(
                413,
                detail={
                    'code': 'MEDIA_TOO_LARGE',
                    'message': '参考视频超过80MB',
                },
            )
        chunks.append(chunk)
    try:
        return await import_reference_upload(
            project_id,
            file.filename or 'reference.mp4',
            b''.join(chunks),
        )
    except VideoStudioError as exc:
        raise _error(exc) from exc


@router.post(_ROOT + '/analyze', response_model=ReverseState)
async def analyze_reference_route(
    project_id: str,
    body: ReverseRunRequest,
    client: Any = Depends(get_reverse_gateway_client),
):
    try:
        return await run_stage1(
            project_id,
            path=body.path,
            options=body.options,
            client=client,
        )
    except VideoStudioError as exc:
        raise _error(exc) from exc


@router.post(_ROOT + '/transcribe', response_model=ReverseState)
async def transcribe_reference_route(
    project_id: str,
    client: Any = Depends(get_reverse_gateway_client),
):
    try:
        return await transcribe_reference(project_id, client=client)
    except VideoStudioError as exc:
        raise _error(exc) from exc


@router.post(_ROOT + '/migrate', response_model=ReverseState)
async def migrate_route(
    project_id: str,
    body: MigrateRequest,
    client: Any = Depends(get_reverse_gateway_client),
):
    try:
        return await run_migration(project_id, body, client=client)
    except VideoStudioError as exc:
        raise _error(exc) from exc


@router.post(_ROOT + '/apply', response_model=VideoProjectOut)
async def apply_route(project_id: str, body: ApplyMigrationRequest):
    try:
        return await apply_migration(project_id, body.asset_ids)
    except VideoStudioError as exc:
        raise _error(exc) from exc


@router.get(_ROOT + '/frames/{frame_index}')
async def reference_frame(project_id: str, frame_index: int):
    try:
        path = await asyncio.to_thread(frame_path_sync, project_id, frame_index)
    except VideoStudioError as exc:
        raise _error(exc) from exc
    return FileResponse(
        path,
        media_type='image/jpeg',
        headers={
            **_NO_STORE,
            'X-Content-Type-Options': 'nosniff',
        },
    )
