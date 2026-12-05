"""REST API router for the independent Free Studio workbench."""

from __future__ import annotations

import asyncio
import mimetypes
from typing import Any

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Response,
    UploadFile,
)

from app.auth import get_current_user
from app.free_studio import FreeStudioError
from app.free_studio.canvas_store import _MAX_ZIP_UPLOAD_BYTES
from app.free_studio.schemas import (
    AssistantAskRequest,
    AssistantAskResponse,
    CanvasNodeGenerateRequest,
    CanvasNodeGenerateResponse,
    CanvasNodePreviewOut,
    CanvasProjectCreate,
    CanvasProjectOut,
    CanvasProjectSave,
    CanvasSummaryOut,
    CapabilitiesResponseOut,
    CreateReferenceFromImageRequest,
    CreateTurnRequest,
    HistoryImageItemOut,
    ImageAdjustRequest,
    ImageCompositeLayerRequest,
    ImageCropRequest,
    ImageEditResultOut,
    ImageMaskSaveRequest,
    ImageResizeRequest,
    ImageRotateRequest,
    ImageSplitRequest,
    ImageSplitResultOut,
    ImageWhiteProcessRequest,
    ModelsResponseOut,
    PromptLibraryItemOut,
    ReferenceAssetOut,
    RegenerateTurnRequest,
    RenameSessionRequest,
    RetryImageRequest,
    SavePromptRequest,
    SessionDetailOut,
    SessionSummaryOut,
    TurnActionResponse,
)
from app.free_studio.service import FreeStudioService, get_free_studio_service
from app.free_studio.storage import MAX_IMAGE_BYTES
from app.uploads import serve_file

router = APIRouter(
    prefix='/api/free-studio',
    tags=['free-studio'],
    dependencies=[Depends(get_current_user)],
)

_NO_CACHE = {'Cache-Control': 'no-store'}


def _translate_error(exc: FreeStudioError) -> HTTPException:
    return HTTPException(
        status_code=exc.status_code,
        detail={'code': exc.code, 'message': exc.message},
        headers=_NO_CACHE,
    )


@router.get('/models', response_model=ModelsResponseOut)
async def get_free_studio_models(
    response: Response,
    refresh: bool = Query(False),
    svc: FreeStudioService = Depends(get_free_studio_service),
) -> dict[str, Any]:
    response.headers.update(_NO_CACHE)
    return await svc.get_models(refresh=refresh)


@router.get('/prompts', response_model=list[PromptLibraryItemOut])
async def list_free_studio_prompts(
    response: Response,
    svc: FreeStudioService = Depends(get_free_studio_service),
) -> list[dict]:
    response.headers.update(_NO_CACHE)
    try:
        return await asyncio.to_thread(svc.prompt_library.list_sync)
    except FreeStudioError as exc:
        raise _translate_error(exc) from exc


@router.post('/prompts', response_model=PromptLibraryItemOut, status_code=201)
async def create_free_studio_prompt(
    body: SavePromptRequest,
    response: Response,
    svc: FreeStudioService = Depends(get_free_studio_service),
) -> dict:
    response.headers.update(_NO_CACHE)
    try:
        return await asyncio.to_thread(
            svc.prompt_library.save_sync, body.model_dump()
        )
    except FreeStudioError as exc:
        raise _translate_error(exc) from exc


@router.get('/prompts/{prompt_id}', response_model=PromptLibraryItemOut)
async def get_free_studio_prompt(
    prompt_id: str,
    response: Response,
    svc: FreeStudioService = Depends(get_free_studio_service),
) -> dict:
    response.headers.update(_NO_CACHE)
    try:
        return await asyncio.to_thread(svc.prompt_library.get_sync, prompt_id)
    except FreeStudioError as exc:
        raise _translate_error(exc) from exc


@router.put('/prompts/{prompt_id}', response_model=PromptLibraryItemOut)
async def update_free_studio_prompt(
    prompt_id: str,
    body: SavePromptRequest,
    response: Response,
    svc: FreeStudioService = Depends(get_free_studio_service),
) -> dict:
    response.headers.update(_NO_CACHE)
    try:
        return await asyncio.to_thread(
            svc.prompt_library.save_sync, body.model_dump(), prompt_id
        )
    except FreeStudioError as exc:
        raise _translate_error(exc) from exc


@router.delete('/prompts/{prompt_id}')
async def delete_free_studio_prompt(
    prompt_id: str,
    response: Response,
    svc: FreeStudioService = Depends(get_free_studio_service),
) -> dict[str, bool]:
    response.headers.update(_NO_CACHE)
    try:
        await asyncio.to_thread(svc.prompt_library.delete_sync, prompt_id)
    except FreeStudioError as exc:
        raise _translate_error(exc) from exc
    return {'ok': True}


@router.get('/sessions', response_model=list[SessionSummaryOut])
async def list_free_studio_sessions(
    response: Response,
    svc: FreeStudioService = Depends(get_free_studio_service),
) -> list[SessionSummaryOut]:
    response.headers.update(_NO_CACHE)
    return await svc.list_sessions()


@router.delete('/sessions')
async def clear_free_studio_sessions(
    response: Response,
    svc: FreeStudioService = Depends(get_free_studio_service),
) -> dict[str, Any]:
    response.headers.update(_NO_CACHE)
    removed = await svc.clear_sessions()
    return {'ok': True, 'removed': removed}


@router.get('/sessions/{session_id}', response_model=SessionDetailOut)
async def get_free_studio_session(
    session_id: str,
    response: Response,
    svc: FreeStudioService = Depends(get_free_studio_service),
) -> SessionDetailOut:
    response.headers.update(_NO_CACHE)
    try:
        return await svc.get_session(session_id)
    except FreeStudioError as exc:
        raise _translate_error(exc) from exc


@router.patch('/sessions/{session_id}', response_model=SessionDetailOut)
async def rename_free_studio_session(
    session_id: str,
    body: RenameSessionRequest,
    response: Response,
    svc: FreeStudioService = Depends(get_free_studio_service),
) -> SessionDetailOut:
    response.headers.update(_NO_CACHE)
    try:
        return await svc.rename_session(session_id, body.title)
    except FreeStudioError as exc:
        raise _translate_error(exc) from exc


@router.delete('/sessions/{session_id}')
async def delete_free_studio_session(
    session_id: str,
    response: Response,
    svc: FreeStudioService = Depends(get_free_studio_service),
) -> dict[str, Any]:
    response.headers.update(_NO_CACHE)
    try:
        await svc.delete_session(session_id)
    except FreeStudioError as exc:
        raise _translate_error(exc) from exc
    return {'ok': True}


@router.post('/references', response_model=list[ReferenceAssetOut])
async def upload_free_studio_references(
    response: Response,
    files: list[UploadFile] = File(...),
    usage: str = Form('general'),
    svc: FreeStudioService = Depends(get_free_studio_service),
) -> list[ReferenceAssetOut]:
    response.headers.update(_NO_CACHE)
    if not files:
        raise HTTPException(
            status_code=400,
            detail={'code': 'missing_files', 'message': '请先选择参考图'},
        )
    out: list[ReferenceAssetOut] = []
    for f in files:
        raw = await f.read(MAX_IMAGE_BYTES + 1)
        if len(raw) > MAX_IMAGE_BYTES:
            raise HTTPException(
                status_code=413,
                detail={
                    'code': 'file_too_large',
                    'message': f'文件 {f.filename or ""} 超过 20MB 上限',
                },
            )
        try:
            out.append(
                await svc.upload_reference(
                    filename=f.filename or 'reference.png',
                    raw_bytes=raw,
                    usage=usage,
                )
            )
        except FreeStudioError as exc:
            raise _translate_error(exc) from exc
    return out


@router.post('/references/from-image', response_model=ReferenceAssetOut)
async def create_reference_from_image(
    body: CreateReferenceFromImageRequest,
    response: Response,
    svc: FreeStudioService = Depends(get_free_studio_service),
) -> ReferenceAssetOut:
    response.headers.update(_NO_CACHE)
    try:
        return await svc.reference_from_image(
            session_id=body.session_id,
            turn_id=body.turn_id,
            image_id=body.image_id,
            usage=body.usage,
        )
    except FreeStudioError as exc:
        raise _translate_error(exc) from exc


@router.get('/references/{ref_id}/file')
async def serve_free_studio_reference(
    ref_id: str,
    svc: FreeStudioService = Depends(get_free_studio_service),
):
    try:
        path = await asyncio.to_thread(
            svc.storage.resolve_reference_path_sync, ref_id
        )
    except FreeStudioError as exc:
        raise _translate_error(exc) from exc
    media_type, _ = mimetypes.guess_type(path.name)
    return serve_file(path, path.name, media_type or 'image/png')


@router.post('/turns', response_model=TurnActionResponse)
async def create_free_studio_turn(
    body: CreateTurnRequest,
    response: Response,
    svc: FreeStudioService = Depends(get_free_studio_service),
) -> TurnActionResponse:
    response.headers.update(_NO_CACHE)
    try:
        return await svc.create_turn(body)
    except FreeStudioError as exc:
        raise _translate_error(exc) from exc


@router.delete(
    '/sessions/{session_id}/turns/{turn_id}',
    response_model=SessionDetailOut,
)
async def delete_free_studio_turn(
    session_id: str,
    turn_id: str,
    response: Response,
    part: str = Query('all'),
    svc: FreeStudioService = Depends(get_free_studio_service),
) -> SessionDetailOut:
    response.headers.update(_NO_CACHE)
    try:
        return await svc.delete_turn(session_id, turn_id, part=part)
    except FreeStudioError as exc:
        raise _translate_error(exc) from exc


@router.post(
    '/sessions/{session_id}/turns/{turn_id}/regenerate',
    response_model=TurnActionResponse,
)
async def regenerate_free_studio_turn(
    session_id: str,
    turn_id: str,
    response: Response,
    body: RegenerateTurnRequest | None = None,
    svc: FreeStudioService = Depends(get_free_studio_service),
) -> TurnActionResponse:
    response.headers.update(_NO_CACHE)
    try:
        return await svc.regenerate_turn(
            session_id, turn_id, wait=bool(body.wait if body else False)
        )
    except FreeStudioError as exc:
        raise _translate_error(exc) from exc


@router.post(
    '/sessions/{session_id}/turns/{turn_id}/cancel',
    response_model=SessionDetailOut,
)
async def cancel_free_studio_turn(
    session_id: str,
    turn_id: str,
    response: Response,
    svc: FreeStudioService = Depends(get_free_studio_service),
) -> SessionDetailOut:
    response.headers.update(_NO_CACHE)
    try:
        return await svc.cancel_turn(session_id, turn_id)
    except FreeStudioError as exc:
        raise _translate_error(exc) from exc


@router.post(
    '/sessions/{session_id}/turns/{turn_id}/images/{image_id}/retry',
    response_model=TurnActionResponse,
)
async def retry_free_studio_image(
    session_id: str,
    turn_id: str,
    image_id: str,
    response: Response,
    body: RetryImageRequest | None = None,
    svc: FreeStudioService = Depends(get_free_studio_service),
) -> TurnActionResponse:
    response.headers.update(_NO_CACHE)
    try:
        return await svc.retry_image(
            session_id,
            turn_id,
            image_id,
            wait=bool(body.wait if body else False),
        )
    except FreeStudioError as exc:
        raise _translate_error(exc) from exc


@router.get('/sessions/{session_id}/turns/{turn_id}/download.zip')
async def download_free_studio_turn_zip(
    session_id: str,
    turn_id: str,
    svc: FreeStudioService = Depends(get_free_studio_service),
):
    try:
        zip_name, payload = await asyncio.to_thread(
            svc.storage.build_turn_zip_sync, session_id, turn_id
        )
    except FreeStudioError as exc:
        raise _translate_error(exc) from exc
    return Response(
        content=payload,
        media_type='application/zip',
        headers={
            'Content-Disposition': f'attachment; filename="{zip_name}"',
            'X-Content-Type-Options': 'nosniff',
            **_NO_CACHE,
        },
    )


@router.get('/images/{session_id}/{turn_id}/{image_id}')
async def serve_free_studio_image(
    session_id: str,
    turn_id: str,
    image_id: str,
    download: bool = Query(False),
    svc: FreeStudioService = Depends(get_free_studio_service),
):
    try:
        path = await asyncio.to_thread(
            svc.storage.resolve_output_path_sync,
            session_id,
            turn_id,
            image_id,
        )
    except FreeStudioError as exc:
        raise _translate_error(exc) from exc
    media_type, _ = mimetypes.guess_type(path.name)
    if download:
        return serve_file(path, path.name, 'application/octet-stream')
    return serve_file(path, path.name, media_type or 'image/png')


@router.get('/capabilities', response_model=CapabilitiesResponseOut)
async def get_free_studio_capabilities_route(
    response: Response,
    svc: FreeStudioService = Depends(get_free_studio_service),
) -> dict[str, Any]:
    response.headers.update(_NO_CACHE)
    return await svc.canvas_ops.get_capabilities()


@router.get('/references', response_model=list[ReferenceAssetOut])
async def list_free_studio_references(
    response: Response,
    svc: FreeStudioService = Depends(get_free_studio_service),
) -> list[ReferenceAssetOut]:
    response.headers.update(_NO_CACHE)
    return await svc.canvas_ops.list_references()


@router.get('/references/{ref_id}/psd')
async def export_reference_psd(
    ref_id: str,
    svc: FreeStudioService = Depends(get_free_studio_service),
):
    try:
        psd_name, payload = await svc.canvas_ops.export_source_psd(
            ref_id=ref_id
        )
    except FreeStudioError as exc:
        raise _translate_error(exc) from exc
    return Response(
        content=payload,
        media_type='application/octet-stream',
        headers={
            'Content-Disposition': f'attachment; filename="{psd_name}"',
            'X-Content-Type-Options': 'nosniff',
            **_NO_CACHE,
        },
    )


@router.get('/images/{session_id}/{turn_id}/{image_id}/psd')
async def export_output_psd(
    session_id: str,
    turn_id: str,
    image_id: str,
    svc: FreeStudioService = Depends(get_free_studio_service),
):
    try:
        psd_name, payload = await svc.canvas_ops.export_source_psd(
            session_id=session_id, turn_id=turn_id, image_id=image_id
        )
    except FreeStudioError as exc:
        raise _translate_error(exc) from exc
    return Response(
        content=payload,
        media_type='application/octet-stream',
        headers={
            'Content-Disposition': f'attachment; filename="{psd_name}"',
            'X-Content-Type-Options': 'nosniff',
            **_NO_CACHE,
        },
    )


@router.get('/history-images', response_model=list[HistoryImageItemOut])
async def list_free_studio_history_images(
    response: Response,
    session_id: str | None = Query(None),
    limit: int = Query(80, ge=1, le=200),
    svc: FreeStudioService = Depends(get_free_studio_service),
) -> list[HistoryImageItemOut]:
    response.headers.update(_NO_CACHE)
    try:
        return await svc.canvas_ops.list_history_images(
            session_id=session_id, limit=limit
        )
    except FreeStudioError as exc:
        raise _translate_error(exc) from exc


@router.post('/edits/crop', response_model=ImageEditResultOut)
async def edit_free_studio_crop(
    body: ImageCropRequest,
    response: Response,
    svc: FreeStudioService = Depends(get_free_studio_service),
) -> ImageEditResultOut:
    response.headers.update(_NO_CACHE)
    try:
        return await svc.canvas_ops.edit_crop(body)
    except FreeStudioError as exc:
        raise _translate_error(exc) from exc


@router.post('/edits/rotate', response_model=ImageEditResultOut)
async def edit_free_studio_rotate(
    body: ImageRotateRequest,
    response: Response,
    svc: FreeStudioService = Depends(get_free_studio_service),
) -> ImageEditResultOut:
    response.headers.update(_NO_CACHE)
    try:
        return await svc.canvas_ops.edit_rotate(body)
    except FreeStudioError as exc:
        raise _translate_error(exc) from exc


@router.post('/edits/resize', response_model=ImageEditResultOut)
async def edit_free_studio_resize(
    body: ImageResizeRequest,
    response: Response,
    svc: FreeStudioService = Depends(get_free_studio_service),
) -> ImageEditResultOut:
    response.headers.update(_NO_CACHE)
    try:
        return await svc.canvas_ops.edit_resize(body)
    except FreeStudioError as exc:
        raise _translate_error(exc) from exc


@router.post('/edits/split', response_model=ImageSplitResultOut)
async def edit_free_studio_split(
    body: ImageSplitRequest,
    response: Response,
    svc: FreeStudioService = Depends(get_free_studio_service),
) -> ImageSplitResultOut:
    response.headers.update(_NO_CACHE)
    try:
        return await svc.canvas_ops.edit_split(body)
    except FreeStudioError as exc:
        raise _translate_error(exc) from exc


@router.post('/edits/white-bg', response_model=ImageEditResultOut)
async def edit_free_studio_white_bg(
    body: ImageWhiteProcessRequest,
    response: Response,
    svc: FreeStudioService = Depends(get_free_studio_service),
) -> ImageEditResultOut:
    response.headers.update(_NO_CACHE)
    try:
        return await svc.canvas_ops.edit_white_bg(body)
    except FreeStudioError as exc:
        raise _translate_error(exc) from exc


@router.post('/edits/adjust', response_model=ImageEditResultOut)
async def edit_free_studio_adjust(
    body: ImageAdjustRequest,
    response: Response,
    svc: FreeStudioService = Depends(get_free_studio_service),
) -> ImageEditResultOut:
    response.headers.update(_NO_CACHE)
    try:
        return await svc.canvas_ops.edit_adjust(body)
    except FreeStudioError as exc:
        raise _translate_error(exc) from exc


@router.post('/edits/composite', response_model=ImageEditResultOut)
async def edit_free_studio_composite(
    body: ImageCompositeLayerRequest,
    response: Response,
    svc: FreeStudioService = Depends(get_free_studio_service),
) -> ImageEditResultOut:
    response.headers.update(_NO_CACHE)
    try:
        return await svc.canvas_ops.edit_composite(body)
    except FreeStudioError as exc:
        raise _translate_error(exc) from exc


@router.post('/edits/mask', response_model=ImageEditResultOut)
async def edit_free_studio_mask(
    body: ImageMaskSaveRequest,
    response: Response,
    svc: FreeStudioService = Depends(get_free_studio_service),
) -> ImageEditResultOut:
    response.headers.update(_NO_CACHE)
    try:
        return await svc.canvas_ops.edit_save_mask(body)
    except FreeStudioError as exc:
        raise _translate_error(exc) from exc


@router.get('/canvases', response_model=list[CanvasSummaryOut])
async def list_free_studio_canvases(
    response: Response,
    svc: FreeStudioService = Depends(get_free_studio_service),
) -> list[CanvasSummaryOut]:
    response.headers.update(_NO_CACHE)
    return await svc.canvas_ops.list_canvases()


@router.post('/canvases', response_model=CanvasProjectOut)
async def create_free_studio_canvas(
    body: CanvasProjectCreate,
    response: Response,
    svc: FreeStudioService = Depends(get_free_studio_service),
) -> CanvasProjectOut:
    response.headers.update(_NO_CACHE)
    try:
        return await svc.canvas_ops.create_canvas(body)
    except FreeStudioError as exc:
        raise _translate_error(exc) from exc


@router.post('/canvases/import', response_model=CanvasProjectOut)
async def import_free_studio_canvas(
    response: Response,
    file: UploadFile = File(...),
    svc: FreeStudioService = Depends(get_free_studio_service),
) -> CanvasProjectOut:
    response.headers.update(_NO_CACHE)
    raw = await file.read(_MAX_ZIP_UPLOAD_BYTES + 1)
    if len(raw) > _MAX_ZIP_UPLOAD_BYTES:
        raise HTTPException(
            status_code=413,
            detail={
                'code': 'archive_too_large',
                'message': '导入包超过 120MB 上限',
            },
        )
    try:
        return await svc.canvas_ops.import_canvas_zip(raw)
    except FreeStudioError as exc:
        raise _translate_error(exc) from exc


@router.get('/canvases/{canvas_id}', response_model=CanvasProjectOut)
async def get_free_studio_canvas(
    canvas_id: str,
    response: Response,
    svc: FreeStudioService = Depends(get_free_studio_service),
) -> CanvasProjectOut:
    response.headers.update(_NO_CACHE)
    try:
        return await svc.canvas_ops.get_canvas(canvas_id)
    except FreeStudioError as exc:
        raise _translate_error(exc) from exc


@router.put('/canvases/{canvas_id}', response_model=CanvasProjectOut)
async def save_free_studio_canvas(
    canvas_id: str,
    body: CanvasProjectSave,
    response: Response,
    svc: FreeStudioService = Depends(get_free_studio_service),
) -> CanvasProjectOut:
    response.headers.update(_NO_CACHE)
    try:
        return await svc.canvas_ops.save_canvas(canvas_id, body)
    except FreeStudioError as exc:
        raise _translate_error(exc) from exc


@router.delete('/canvases/{canvas_id}')
async def delete_free_studio_canvas(
    canvas_id: str,
    response: Response,
    svc: FreeStudioService = Depends(get_free_studio_service),
) -> dict[str, Any]:
    response.headers.update(_NO_CACHE)
    try:
        await svc.canvas_ops.delete_canvas(canvas_id)
    except FreeStudioError as exc:
        raise _translate_error(exc) from exc
    return {'ok': True}


@router.get('/canvases/{canvas_id}/export.zip')
async def export_free_studio_canvas_zip(
    canvas_id: str,
    svc: FreeStudioService = Depends(get_free_studio_service),
):
    try:
        zip_name, payload = await svc.canvas_ops.export_canvas_zip(canvas_id)
    except FreeStudioError as exc:
        raise _translate_error(exc) from exc
    return Response(
        content=payload,
        media_type='application/zip',
        headers={
            'Content-Disposition': f'attachment; filename="{zip_name}"',
            'X-Content-Type-Options': 'nosniff',
            **_NO_CACHE,
        },
    )


@router.post(
    '/canvases/{canvas_id}/nodes/{node_id}/preview',
    response_model=CanvasNodePreviewOut,
)
async def preview_free_studio_canvas_node(
    canvas_id: str,
    node_id: str,
    response: Response,
    body: CanvasNodeGenerateRequest | None = None,
    svc: FreeStudioService = Depends(get_free_studio_service),
) -> CanvasNodePreviewOut:
    response.headers.update(_NO_CACHE)
    try:
        return await svc.canvas_ops.preview_node_generation(
            canvas_id, node_id, body
        )
    except FreeStudioError as exc:
        raise _translate_error(exc) from exc


@router.post(
    '/canvases/{canvas_id}/nodes/{node_id}/generate',
    response_model=CanvasNodeGenerateResponse,
)
async def generate_free_studio_canvas_node(
    canvas_id: str,
    node_id: str,
    body: CanvasNodeGenerateRequest,
    response: Response,
    svc: FreeStudioService = Depends(get_free_studio_service),
) -> CanvasNodeGenerateResponse:
    response.headers.update(_NO_CACHE)
    try:
        return await svc.canvas_ops.generate_node(canvas_id, node_id, body)
    except FreeStudioError as exc:
        raise _translate_error(exc) from exc


@router.post('/assistant/ask', response_model=AssistantAskResponse)
async def free_studio_assistant_ask(
    body: AssistantAskRequest,
    response: Response,
    svc: FreeStudioService = Depends(get_free_studio_service),
) -> AssistantAskResponse:
    response.headers.update(_NO_CACHE)
    try:
        return await svc.canvas_ops.assistant_ask(body)
    except FreeStudioError as exc:
        raise _translate_error(exc) from exc
