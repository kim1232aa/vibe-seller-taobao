"""Independent REST API router for the AI Buyer Show (买家秀) workbench."""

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
from app.buyershow.folders import (
    MAX_FOLDER_BYTES,
    import_folder_sync,
    pack_folder_sync,
)
from app.buyershow.gateway import BuyerShowError
from app.buyershow.schemas import (
    AddColorQueueRequest,
    BatchDeleteTasksRequest,
    BatchGenerateRequest,
    BatchGenerateResponse,
    BuyerShowStatusOut,
    BuyerShowTaskOut,
    ColorLibraryOut,
    ColorMatchPreviewRequest,
    DeleteColorImageRequest,
    FolderExportRequest,
    FolderImportOut,
    GenerateTaskRequest,
    HumanReviewRequest,
    IdentifyProductRequest,
    ProductProfile,
    ReverseTaskRequest,
    SaveProfileRequest,
    ScanColorFolderRequest,
)
from app.buyershow.service import BuyerShowService, get_buyershow_service
from app.buyershow.storage import MAX_IMAGE_BYTES
from app.main_3_4.gateway_models import refresh_gateway_catalog
from app.main_3_4.vision_models_export import all_model_options
from app.uploads import serve_file

router = APIRouter(
    prefix='/api/buyershow',
    tags=['buyershow'],
    dependencies=[Depends(get_current_user)],
)

_NO_CACHE = {'Cache-Control': 'no-store'}


def _translate_error(exc: BuyerShowError) -> HTTPException:
    return HTTPException(
        status_code=exc.status_code,
        detail={'code': exc.code, 'message': exc.message},
        headers=_NO_CACHE,
    )


async def _read_upload_files(
    files: list[UploadFile],
) -> list[tuple[str, bytes]]:
    out: list[tuple[str, bytes]] = []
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
        out.append((f.filename or 'image.png', raw))
    return out


@router.get('/ai-models')
async def get_buyershow_ai_models(
    response: Response,
    refresh: bool = Query(False),
    svc: BuyerShowService = Depends(get_buyershow_service),
) -> dict[str, Any]:
    response.headers.update(_NO_CACHE)
    await refresh_gateway_catalog(force=refresh)
    options = all_model_options()
    return {
        **options,
        'gateway': svc.gateway_status().model_dump(),
    }


@router.get('/status', response_model=BuyerShowStatusOut)
async def get_buyershow_status(
    response: Response,
    svc: BuyerShowService = Depends(get_buyershow_service),
) -> BuyerShowStatusOut:
    response.headers.update(_NO_CACHE)
    return await svc.get_status()


@router.post('/stop')
async def stop_buyershow_tasks(
    response: Response,
    svc: BuyerShowService = Depends(get_buyershow_service),
) -> dict[str, Any]:
    response.headers.update(_NO_CACHE)
    epoch = svc.stop_all_generations()
    return {
        'ok': True,
        'stop_epoch': epoch,
        'msg': '已发送停止信号并回收活跃会话',
    }


@router.post('/start')
async def start_buyershow_tasks(
    response: Response,
    svc: BuyerShowService = Depends(get_buyershow_service),
) -> dict[str, Any]:
    response.headers.update(_NO_CACHE)
    epoch = svc.reset_stop_signal()
    return {'ok': True, 'stop_epoch': epoch}


@router.get('/profile', response_model=ProductProfile)
async def get_product_profile(
    response: Response,
    svc: BuyerShowService = Depends(get_buyershow_service),
) -> ProductProfile:
    response.headers.update(_NO_CACHE)
    return await svc.get_profile()


@router.put('/profile', response_model=ProductProfile)
async def save_product_profile(
    body: SaveProfileRequest,
    response: Response,
    svc: BuyerShowService = Depends(get_buyershow_service),
) -> ProductProfile:
    response.headers.update(_NO_CACHE)
    return await svc.save_profile(body.product_profile)


@router.post('/identify-product', response_model=ProductProfile)
async def identify_product(
    body: IdentifyProductRequest,
    response: Response,
    svc: BuyerShowService = Depends(get_buyershow_service),
) -> ProductProfile:
    response.headers.update(_NO_CACHE)
    try:
        return await svc.identify_product(
            source_image_id=body.source_image_id,
            color_id=body.color_id,
            review_model=body.review_model,
        )
    except BuyerShowError as exc:
        raise _translate_error(exc) from exc


# ── Color Library ────────────────────────────────────────────────────────────


@router.get('/colors', response_model=ColorLibraryOut)
async def list_color_queues(
    response: Response,
    svc: BuyerShowService = Depends(get_buyershow_service),
) -> ColorLibraryOut:
    response.headers.update(_NO_CACHE)
    try:
        return await svc.get_color_library()
    except BuyerShowError as exc:
        raise _translate_error(exc) from exc


@router.post('/colors', response_model=ColorLibraryOut)
async def add_color_queue(
    body: AddColorQueueRequest,
    response: Response,
    svc: BuyerShowService = Depends(get_buyershow_service),
) -> ColorLibraryOut:
    response.headers.update(_NO_CACHE)
    try:
        return await svc.add_color_queue(
            name=body.name,
            color_id=body.color_id,
            folder=body.folder,
        )
    except BuyerShowError as exc:
        raise _translate_error(exc) from exc


@router.delete('/colors/{color_id}', response_model=ColorLibraryOut)
async def delete_color_queue(
    color_id: str,
    response: Response,
    svc: BuyerShowService = Depends(get_buyershow_service),
) -> ColorLibraryOut:
    response.headers.update(_NO_CACHE)
    try:
        return await svc.delete_color_queue(color_id)
    except BuyerShowError as exc:
        raise _translate_error(exc) from exc


@router.post('/colors/{color_id}/images', response_model=ColorLibraryOut)
async def upload_color_images(
    color_id: str,
    response: Response,
    files: list[UploadFile] = File(...),
    svc: BuyerShowService = Depends(get_buyershow_service),
) -> ColorLibraryOut:
    response.headers.update(_NO_CACHE)
    payloads = await _read_upload_files(files)
    try:
        return await svc.upload_color_images(color_id, payloads)
    except BuyerShowError as exc:
        raise _translate_error(exc) from exc


@router.delete('/colors/{color_id}/images', response_model=ColorLibraryOut)
async def delete_color_image(
    color_id: str,
    response: Response,
    index: int | None = Query(None, ge=0),
    image_name: str | None = Query(None),
    body: DeleteColorImageRequest | None = None,
    svc: BuyerShowService = Depends(get_buyershow_service),
) -> ColorLibraryOut:
    response.headers.update(_NO_CACHE)
    eff_index = index if index is not None else (body.index if body else None)
    eff_name = image_name or (body.image_name if body else None)
    try:
        return await svc.delete_color_image(
            color_id, index=eff_index, image_name=eff_name
        )
    except BuyerShowError as exc:
        raise _translate_error(exc) from exc


@router.post('/colors/{color_id}/scan', response_model=ColorLibraryOut)
async def scan_color_folder(
    color_id: str,
    body: ScanColorFolderRequest,
    response: Response,
    svc: BuyerShowService = Depends(get_buyershow_service),
) -> ColorLibraryOut:
    response.headers.update(_NO_CACHE)
    try:
        return await svc.scan_color_folder(color_id, body.folder)
    except BuyerShowError as exc:
        raise _translate_error(exc) from exc


@router.post('/colors/match-preview')
async def match_color_preview(
    body: ColorMatchPreviewRequest,
    response: Response,
    svc: BuyerShowService = Depends(get_buyershow_service),
) -> dict[str, Any]:
    response.headers.update(_NO_CACHE)
    try:
        return await svc.match_color_preview(body.detected_text, body.count)
    except BuyerShowError as exc:
        raise _translate_error(exc) from exc


# ── Tasks & Generation Pipeline ──────────────────────────────────────────────


@router.get('/tasks', response_model=list[BuyerShowTaskOut])
async def list_tasks(
    response: Response,
    svc: BuyerShowService = Depends(get_buyershow_service),
) -> list[BuyerShowTaskOut]:
    response.headers.update(_NO_CACHE)
    return await svc.list_tasks()


@router.post('/tasks/upload', response_model=list[BuyerShowTaskOut])
async def upload_task_sources(
    response: Response,
    files: list[UploadFile] = File(...),
    mode: str = Form('triptych'),
    engine_mode: str = Form('gateway'),
    aspect_ratio: str = Form('9:16'),
    draw_count: str = Form('1'),
    custom_prompt: str = Form(''),
    ai_model: str = Form(''),
    review_model: str = Form(''),
    enable_fission: bool = Form(False),
    svc: BuyerShowService = Depends(get_buyershow_service),
) -> list[BuyerShowTaskOut]:
    response.headers.update(_NO_CACHE)
    payloads = await _read_upload_files(files)
    try:
        return await svc.upload_tasks(
            payloads,
            mode='single' if mode == 'single' else 'triptych',
            engine_mode=(
                'chatgpt_same_conv'
                if engine_mode == 'chatgpt_same_conv'
                else 'gateway'
            ),
            aspect_ratio='16:9' if aspect_ratio == '16:9' else '9:16',
            draw_count=(
                draw_count if draw_count in ('1', '2', 'random') else '1'
            ),
            custom_prompt=custom_prompt,
            ai_model=ai_model,
            review_model=review_model,
            enable_fission=enable_fission,
        )
    except BuyerShowError as exc:
        raise _translate_error(exc) from exc


@router.post('/tasks/folder-import', response_model=list[FolderImportOut])
async def import_folder_tasks(
    response: Response,
    files: list[UploadFile] = File(...),
    paths: list[str] = Form(...),
    options: str = Form(''),
    mode: str = Form('triptych'),
    enable_fission: bool = Form(False),
    svc: BuyerShowService = Depends(get_buyershow_service),
) -> list[FolderImportOut]:
    response.headers.update(_NO_CACHE)
    if not files or len(files) != len(paths) or len(files) > 1000:
        raise HTTPException(
            status_code=400, detail='文件与相对路径数量不一致或超出限制'
        )
    if sum(file.size or 0 for file in files) > MAX_FOLDER_BYTES:
        raise HTTPException(status_code=413, detail='目录导入超出 256 MiB 上限')
    try:
        config = (
            GenerateTaskRequest.model_validate_json(options)
            if options
            else GenerateTaskRequest(mode=mode, enable_fission=enable_fission)
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=400, detail='无效的目录导入配置'
        ) from exc
    settings = config.model_dump(
        include={
            'mode',
            'engine_mode',
            'aspect_ratio',
            'draw_count',
            'custom_prompt',
            'ai_model',
            'review_model',
            'enable_fission',
        }
    )
    settings['ai_model'] = config.ai_model or ''
    settings['review_model'] = config.review_model or ''
    payloads = await _read_upload_files(files)
    try:
        return await asyncio.to_thread(
            import_folder_sync,
            svc.storage,
            [
                (path, data)
                for path, (_, data) in zip(paths, payloads, strict=True)
            ],
            settings,
        )
    except BuyerShowError as exc:
        raise _translate_error(exc) from exc


@router.post('/tasks/folder-export.zip')
async def export_folder_tasks(
    body: FolderExportRequest,
    svc: BuyerShowService = Depends(get_buyershow_service),
) -> Response:
    try:
        archive = await asyncio.to_thread(pack_folder_sync, svc.storage, body)
    except BuyerShowError as exc:
        raise _translate_error(exc) from exc
    return Response(
        archive,
        media_type='application/zip',
        headers={
            'Content-Disposition': 'attachment; filename="merchant-scenes.zip"',
            'X-Content-Type-Options': 'nosniff',
            **_NO_CACHE,
        },
    )


@router.post('/tasks/batch-generate', response_model=BatchGenerateResponse)
async def batch_generate_tasks(
    body: BatchGenerateRequest,
    response: Response,
    svc: BuyerShowService = Depends(get_buyershow_service),
) -> BatchGenerateResponse:
    response.headers.update(_NO_CACHE)
    try:
        return await svc.batch_generate(
            task_ids=body.task_ids,
            mode=body.mode,
            engine_mode=body.engine_mode,
            aspect_ratio=body.aspect_ratio,
            draw_count=body.draw_count,
            custom_prompt=body.custom_prompt,
            ai_model=body.ai_model,
            review_model=body.review_model,
            color_id=body.color_id,
            force_reverse=body.force_reverse,
            enable_fission=body.enable_fission,
            product_profile=body.product_profile,
            concurrency=body.concurrency,
            batch_limit=body.batch_limit,
            circuit_breaker_threshold=body.circuit_breaker_threshold,
        )
    except BuyerShowError as exc:
        raise _translate_error(exc) from exc


@router.post('/tasks/batch-delete')
async def batch_delete_tasks(
    body: BatchDeleteTasksRequest,
    response: Response,
    svc: BuyerShowService = Depends(get_buyershow_service),
) -> dict[str, Any]:
    response.headers.update(_NO_CACHE)
    deleted = await svc.delete_tasks(body.task_ids)
    return {'ok': True, 'deleted_ids': deleted, 'deleted_count': len(deleted)}


@router.get('/tasks/{task_id}', response_model=BuyerShowTaskOut)
async def get_task(
    task_id: str,
    response: Response,
    svc: BuyerShowService = Depends(get_buyershow_service),
) -> BuyerShowTaskOut:
    response.headers.update(_NO_CACHE)
    try:
        return await svc.get_task(task_id)
    except BuyerShowError as exc:
        raise _translate_error(exc) from exc


@router.post('/tasks/{task_id}/reverse', response_model=BuyerShowTaskOut)
async def reverse_task(
    task_id: str,
    response: Response,
    body: ReverseTaskRequest | None = None,
    svc: BuyerShowService = Depends(get_buyershow_service),
) -> BuyerShowTaskOut:
    response.headers.update(_NO_CACHE)
    try:
        return await svc.reverse_task(
            task_id,
            engine_mode=body.engine_mode if body else 'gateway',
            review_model=body.review_model if body else None,
        )
    except BuyerShowError as exc:
        raise _translate_error(exc) from exc


@router.post('/tasks/{task_id}/generate', response_model=BuyerShowTaskOut)
async def generate_task(
    task_id: str,
    body: GenerateTaskRequest,
    response: Response,
    svc: BuyerShowService = Depends(get_buyershow_service),
) -> BuyerShowTaskOut:
    response.headers.update(_NO_CACHE)
    try:
        return await svc.generate_task(
            task_id,
            mode=body.mode,
            engine_mode=body.engine_mode,
            aspect_ratio=body.aspect_ratio,
            draw_count=body.draw_count,
            custom_prompt=body.custom_prompt,
            ai_model=body.ai_model,
            review_model=body.review_model,
            color_id=body.color_id,
            force_reverse=body.force_reverse,
            enable_fission=body.enable_fission,
            product_profile=body.product_profile,
        )
    except BuyerShowError as exc:
        raise _translate_error(exc) from exc


@router.post('/tasks/{task_id}/regenerate', response_model=BuyerShowTaskOut)
async def regenerate_task(
    task_id: str,
    body: GenerateTaskRequest,
    response: Response,
    svc: BuyerShowService = Depends(get_buyershow_service),
) -> BuyerShowTaskOut:
    response.headers.update(_NO_CACHE)
    try:
        return await svc.generate_task(
            task_id,
            mode=body.mode,
            engine_mode=body.engine_mode,
            aspect_ratio=body.aspect_ratio,
            draw_count=body.draw_count,
            custom_prompt=body.custom_prompt,
            ai_model=body.ai_model,
            review_model=body.review_model,
            color_id=body.color_id,
            force_reverse=body.force_reverse,
            enable_fission=body.enable_fission,
            product_profile=body.product_profile,
        )
    except BuyerShowError as exc:
        raise _translate_error(exc) from exc


@router.post('/tasks/{task_id}/trim-borders')
async def trim_task_borders(
    task_id: str,
    response: Response,
    svc: BuyerShowService = Depends(get_buyershow_service),
) -> dict[str, Any]:
    response.headers.update(_NO_CACHE)
    try:
        return await svc.trim_task_borders(task_id)
    except BuyerShowError as exc:
        raise _translate_error(exc) from exc


@router.post('/tasks/{task_id}/human-review', response_model=BuyerShowTaskOut)
async def human_review_task(
    task_id: str,
    body: HumanReviewRequest,
    response: Response,
    svc: BuyerShowService = Depends(get_buyershow_service),
) -> BuyerShowTaskOut:
    response.headers.update(_NO_CACHE)
    try:
        return await svc.human_review_task(
            task_id, decision=body.decision, note=body.note
        )
    except BuyerShowError as exc:
        raise _translate_error(exc) from exc


@router.get('/tasks/{task_id}/export.zip')
async def export_task_zip(
    task_id: str,
    svc: BuyerShowService = Depends(get_buyershow_service),
) -> Response:
    try:
        filename, zip_bytes = await svc.export_task_zip(task_id)
    except BuyerShowError as exc:
        raise _translate_error(exc) from exc
    return Response(
        content=zip_bytes,
        media_type='application/zip',
        headers={
            'Content-Disposition': f'attachment; filename="{filename}"',
            'X-Content-Type-Options': 'nosniff',
            **_NO_CACHE,
        },
    )


@router.delete('/tasks/{task_id}')
async def delete_task(
    task_id: str,
    response: Response,
    svc: BuyerShowService = Depends(get_buyershow_service),
) -> dict[str, Any]:
    response.headers.update(_NO_CACHE)
    deleted = await svc.delete_tasks([task_id])
    if not deleted:
        raise HTTPException(
            status_code=404,
            detail={'code': 'not_found', 'message': f'任务不存在: {task_id}'},
        )
    return {'ok': True, 'deleted_id': task_id}


# ── Safe Image Asset Serving ─────────────────────────────────────────────────


def _guess_image_mime(filename: str) -> str:
    mime, _ = mimetypes.guess_type(filename)
    if mime in ('image/png', 'image/jpeg', 'image/webp', 'image/gif'):
        return mime
    return 'image/png' if filename.lower().endswith('.png') else 'image/jpeg'


@router.get('/assets/source/{image_id}')
async def serve_source_asset(
    image_id: str,
    svc: BuyerShowService = Depends(get_buyershow_service),
):
    try:
        path = await svc.resolve_source_asset(image_id)
    except BuyerShowError as exc:
        raise _translate_error(exc) from exc
    return serve_file(path, path.name, _guess_image_mime(path.name))


@router.get('/assets/color/{color_id}/{index}')
async def serve_color_asset(
    color_id: str,
    index: int,
    svc: BuyerShowService = Depends(get_buyershow_service),
):
    try:
        path = await svc.resolve_color_asset(color_id, index)
    except BuyerShowError as exc:
        raise _translate_error(exc) from exc
    return serve_file(path, path.name, _guess_image_mime(path.name))


@router.get('/assets/task/{task_id}/{filename}')
async def serve_task_asset(
    task_id: str,
    filename: str,
    download: bool = Query(False),
    svc: BuyerShowService = Depends(get_buyershow_service),
):
    try:
        path = await svc.resolve_task_asset(
            task_id, filename, download=download
        )
    except BuyerShowError as exc:
        raise _translate_error(exc) from exc
    if download:
        return serve_file(path, path.name, 'application/octet-stream')
    return serve_file(path, path.name, _guess_image_mime(path.name))
