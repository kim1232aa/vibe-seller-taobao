"""Independent REST API router for the Taobao main-image video studio."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
import subprocess
import sys
from typing import Any
import uuid

from fastapi import (
    APIRouter,
    Body,
    Depends,
    File,
    HTTPException,
    Query,
    Response,
    UploadFile,
)
from fastapi.responses import FileResponse
import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.database import get_db
from app.main_3_4.wiring import get_browser_manager
from app.models.user import User
from app.uploads import serve_file
from app.video_studio import (
    VideoStudioError,
    from_item,
    qianniu_video_writeback,
    recovery,
    script_export,
    script_gateway,
    script_review,
    service,
    stage7_remote,
    storage,
    video_api_settings,
    video_versions,
)
from app.video_studio.batch_extensions import build_last_assets_snapshot_sync
from app.video_studio.batch_models import (
    BatchPublicJob,
    BatchStartOptions,
)
from app.video_studio.batch_pipeline import (
    BatchPipelineAdapter,
    build_default_batch_runner,
    reconcile_interrupted_batch_sync,
)
from app.video_studio.batch_service import BatchService
from app.video_studio.batch_store import BatchStore
from app.video_studio.media import probe_media_sync
from app.video_studio.safe_paths import (
    MAX_ASSET_BYTES,
    get_video_studio_root,
    validate_safe_local_media_path,
)
from app.video_studio.schemas import (
    AddLocalAssetRequest,
    ClaimRemoteTaskRequest,
    ComposeVideoRequest,
    ConfirmImagesRequest,
    ConfirmOutputRequest,
    ConfirmScriptRequest,
    CreateDraftRequest,
    CreateProjectFromItemRequest,
    CreateProjectRequest,
    GenerateScriptRequest,
    GenerateTtsRequest,
    MediaMetadataOut,
    ProbeMediaRequest,
    PublishVideoRequest,
    RecommendStrategiesRequest,
    RecoveryScanResponse,
    Stage7SubmitRequest,
    UpdateScriptRequest,
    VideoProjectOut,
    VideoWritebackStatusResponse,
)
from app.video_studio.script_checks import ScriptChecksRequest
from app.video_studio.stage4_stage6_routes import stage4_stage6_router
from app.video_studio.workbench_routes import workbench_router

router = APIRouter(prefix='/api/video-studio', tags=['video-studio'])
_NO_CACHE = {'Cache-Control': 'no-store'}


def _to_http_error(exc: VideoStudioError) -> HTTPException:
    detail: dict[str, Any] = {
        'code': exc.code,
        'message': exc.message,
        **exc.detail_extra,
    }
    if exc.retryable:
        detail['retryable'] = True
    if exc.upstream_message:
        detail['upstream_message'] = exc.upstream_message
    return HTTPException(
        status_code=exc.status_code,
        detail=detail,
        headers=_NO_CACHE,
    )


_batch_services: dict[Path, BatchService] = {}
_batch_adapters: dict[Path, BatchPipelineAdapter] = {}


def get_batch_service() -> BatchService:
    root = get_video_studio_root()
    svc = _batch_services.get(root)
    if svc is None:
        store = BatchStore(root / 'batch-job.json')
        runner, adapter = build_default_batch_runner(
            root / 'batch-images',
            store,
        )
        svc = BatchService(store, runner.run_step)
        _batch_services[root] = svc
        _batch_adapters[root] = adapter
    return svc


def cached_batch_service_count() -> int:
    """Return number of cached per-root BatchService instances."""
    return len(_batch_services)


async def reconcile_video_studio_batch_on_boot() -> None:
    """Mark any stale running batch from an unclean exit as stopped."""
    root = get_video_studio_root()
    store = BatchStore(root / 'batch-job.json')
    await asyncio.to_thread(reconcile_interrupted_batch_sync, store)


async def shutdown_batch_services() -> None:
    """Stop active BatchService instances and drain Stage 7 background tasks."""
    services = list(_batch_services.items())
    adapters = list(_batch_adapters.items())
    _batch_services.clear()
    _batch_adapters.clear()
    for _root, svc in services:
        try:
            await svc.shutdown()
        except Exception:
            pass
    for _root, adapter in adapters:
        try:
            await adapter.shutdown()
        except Exception:
            pass


async def _read_upload_bounded(file: UploadFile) -> bytes:
    total = 0
    chunks: list[bytes] = []
    chunk_size = 1024 * 1024
    while chunk := await file.read(chunk_size):
        total += len(chunk)
        if total > MAX_ASSET_BYTES:
            raise HTTPException(
                status_code=413,
                detail={
                    'code': 'IMAGE_TOO_LARGE',
                    'message': '上传图片超过 20MB 上限',
                },
            )
        chunks.append(chunk)
    return b''.join(chunks)


@router.get('/catalog')
async def get_studio_catalog(
    response: Response,
    refresh_models: bool = Query(False),
    _user: User = Depends(get_current_user),
) -> dict[str, Any]:
    response.headers.update(_NO_CACHE)
    try:
        return await service.get_catalog(refresh_models=refresh_models)
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc


@router.post('/recommend-strategies')
async def recommend_studio_strategies(
    body: RecommendStrategiesRequest,
    _user: User = Depends(get_current_user),
) -> dict[str, Any]:
    return {'strategies': service.recommend_strategy_list(body)}


@router.post('/media/probe', response_model=MediaMetadataOut)
async def probe_local_media(
    body: ProbeMediaRequest,
    _user: User = Depends(get_current_user),
) -> MediaMetadataOut:
    try:
        safe_path = await asyncio.to_thread(
            validate_safe_local_media_path, body.path
        )
        return await asyncio.to_thread(probe_media_sync, safe_path)
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc


@router.post('/recovery/scan', response_model=RecoveryScanResponse)
async def scan_unfinished_projects(
    store_id: str | None = Query(None),
    _user: User = Depends(get_current_user),
) -> RecoveryScanResponse:
    try:
        return await recovery.scan_and_recover_projects(
            store_id=store_id, active_ids=service.active_project_ids
        )
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc


@router.get('/projects', response_model=list[VideoProjectOut])
async def list_projects(
    response: Response,
    store_id: str | None = Query(None),
    item_id: str | None = Query(None),
    unfinished_only: bool = Query(False),
    _user: User = Depends(get_current_user),
) -> list[VideoProjectOut]:
    response.headers.update(_NO_CACHE)
    try:
        return await asyncio.to_thread(
            storage.list_projects_sync,
            store_id=store_id,
            item_id=item_id,
            unfinished_only=unfinished_only,
        )
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc


@router.post('/projects/from-item', response_model=VideoProjectOut)
async def create_project_from_item(
    body: CreateProjectFromItemRequest,
    _user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> VideoProjectOut:
    try:
        return await from_item.create_project_from_item(db, body)
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc


@router.post('/projects', response_model=VideoProjectOut)
async def create_project(
    body: CreateProjectRequest,
    _user: User = Depends(get_current_user),
) -> VideoProjectOut:
    try:
        return await asyncio.to_thread(storage.create_project_sync, body)
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc


@router.get('/projects/{project_id}', response_model=VideoProjectOut)
async def get_project(
    project_id: str,
    response: Response,
    _user: User = Depends(get_current_user),
) -> VideoProjectOut:
    response.headers.update(_NO_CACHE)
    try:
        return await asyncio.to_thread(storage.get_project_sync, project_id)
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc


@router.delete('/projects/{project_id}')
async def delete_project(
    project_id: str,
    _user: User = Depends(get_current_user),
) -> dict[str, bool]:
    if project_id in service.active_project_ids:
        raise HTTPException(
            status_code=409,
            detail={'code': 'PROJECT_BUSY', 'message': '运行中的项目不能删除'},
        )
    try:
        await asyncio.to_thread(storage.delete_project_sync, project_id)
        return {'deleted': True}
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc


@router.post('/projects/{project_id}/assets/upload', response_model=VideoProjectOut)
async def upload_project_asset(
    project_id: str,
    file: UploadFile = File(...),
    _user: User = Depends(get_current_user),
) -> VideoProjectOut:
    raw = await _read_upload_bounded(file)
    try:
        return await service.import_uploaded_asset(
            project_id, file.filename, raw
        )
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc


@router.post('/projects/{project_id}/assets/local', response_model=VideoProjectOut)
async def add_local_project_asset(
    project_id: str,
    body: AddLocalAssetRequest,
    _user: User = Depends(get_current_user),
) -> VideoProjectOut:
    try:
        return await service.import_local_asset(project_id, body.path)
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc


@router.delete(
    '/projects/{project_id}/assets/{asset_id}',
    response_model=VideoProjectOut,
)
async def remove_project_asset(
    project_id: str,
    asset_id: str,
    _user: User = Depends(get_current_user),
) -> VideoProjectOut:
    try:
        return await asyncio.to_thread(
            storage.remove_project_asset_sync, project_id, asset_id
        )
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc


@router.get('/projects/{project_id}/assets/{asset_id}/file')
async def get_project_asset_file(
    project_id: str,
    asset_id: str,
    _user: User = Depends(get_current_user),
):
    try:
        project = await asyncio.to_thread(storage.get_project_sync, project_id)
        asset = next(
            (a for a in project.assets if a.asset_id == asset_id), None
        )
        if asset is None:
            raise VideoStudioError(
                'ASSET_NOT_FOUND', '商品图片素材不存在', status_code=404
            )
        path = await asyncio.to_thread(
            storage.resolve_project_file_sync, project_id, asset.rel_path
        )
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc

    mime = {
        'png': 'image/png',
        'jpg': 'image/jpeg',
        'jpeg': 'image/jpeg',
        'webp': 'image/webp',
    }.get(asset.format.lower(), 'application/octet-stream')
    return serve_file(path, asset.filename, mime)


@router.post('/projects/{project_id}/confirm-images', response_model=VideoProjectOut)
async def confirm_project_images(
    project_id: str,
    body: ConfirmImagesRequest = Body(default_factory=ConfirmImagesRequest),
    _user: User = Depends(get_current_user),
) -> VideoProjectOut:
    try:
        return await service.confirm_images(project_id, body)
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc


@router.post(
    '/projects/{project_id}/script/generate',
    response_model=VideoProjectOut,
)
async def generate_project_script(
    project_id: str,
    body: GenerateScriptRequest = Body(default_factory=GenerateScriptRequest),
    _user: User = Depends(get_current_user),
) -> VideoProjectOut:
    try:
        return await service.generate_script_for_project(project_id, body)
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc


@router.put('/projects/{project_id}/script', response_model=VideoProjectOut)
async def update_project_script(
    project_id: str,
    body: UpdateScriptRequest,
    _user: User = Depends(get_current_user),
) -> VideoProjectOut:
    try:
        return await service.update_script_for_project(project_id, body)
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc


@router.post('/projects/{project_id}/confirm-script', response_model=VideoProjectOut)
async def confirm_project_script(
    project_id: str,
    body: ConfirmScriptRequest = Body(default_factory=ConfirmScriptRequest),
    _user: User = Depends(get_current_user),
) -> VideoProjectOut:
    try:
        return await service.confirm_script_for_project(project_id, body)
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc


def get_script_check_gateway_client() -> Any:
    """Return optional injected httpx client for script review/repair tests."""
    return None


@router.post('/projects/{project_id}/script/checks')
async def check_project_script(
    project_id: str,
    response: Response,
    body: ScriptChecksRequest = Body(default_factory=ScriptChecksRequest),
    _user: User = Depends(get_current_user),
    gateway_client: Any = Depends(get_script_check_gateway_client),
) -> dict[str, Any]:
    response.headers.update(_NO_CACHE)
    try:
        project = await asyncio.to_thread(storage.get_project_sync, project_id)
        return await script_review.run_project_script_checks(
            project,
            body,
            resolve_gateway_bundle=script_gateway.resolve_script_gateway_bundle,
            gateway_client=gateway_client,
        )
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc


@router.get('/projects/{project_id}/script/export')
async def export_project_script(
    project_id: str,
    response: Response,
    format: str = Query('json', pattern='^(json|markdown)$'),
    _user: User = Depends(get_current_user),
):
    response.headers.update(_NO_CACHE)
    try:
        project = await asyncio.to_thread(storage.get_project_sync, project_id)
        exported = script_export.export_project_script_markdown(project)
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc

    if format == 'markdown':
        return Response(
            content=exported['markdown'],
            media_type='text/markdown; charset=utf-8',
            headers={
                'Content-Disposition': (
                    f'attachment; filename="{exported["filename"]}"'
                ),
                'X-Content-Type-Options': 'nosniff',
                **_NO_CACHE,
            },
        )
    return exported


@router.post('/projects/{project_id}/tts', response_model=VideoProjectOut)
async def generate_project_tts(
    project_id: str,
    body: GenerateTtsRequest = Body(default_factory=GenerateTtsRequest),
    _user: User = Depends(get_current_user),
) -> VideoProjectOut:
    try:
        return await service.generate_tts_for_project(project_id, body)
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail={'code': 'TTS_FAILED', 'message': f'TTS 生成失败：{exc}'},
        ) from exc


@router.get('/projects/{project_id}/tts/download')
async def download_project_tts(
    project_id: str,
    kind: str = Query('mp3', pattern='^(mp3|srt)$'),
    attachment: bool = Query(True),
    _user: User = Depends(get_current_user),
):
    try:
        project = await asyncio.to_thread(storage.get_project_sync, project_id)
        rel = (
            project.tts.mp3_rel_path
            if kind == 'mp3'
            else project.tts.srt_rel_path
        )
        if not rel:
            raise VideoStudioError(
                'TTS_NOT_FOUND', '该项目尚未生成对应的 TTS 文件', status_code=404
            )
        path: Path = await asyncio.to_thread(
            storage.resolve_project_file_sync, project_id, rel
        )
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc

    if kind == 'mp3' and not attachment:
        return FileResponse(
            path=str(path),
            filename=path.name,
            media_type='audio/mpeg',
            content_disposition_type='inline',
            headers={'X-Content-Type-Options': 'nosniff'},
        )
    media_type = 'audio/mpeg' if kind == 'mp3' else 'application/x-subrip'
    return FileResponse(
        path=str(path),
        filename=path.name,
        media_type=media_type,
        headers={'X-Content-Type-Options': 'nosniff'},
    )


@router.post('/projects/{project_id}/compose', response_model=VideoProjectOut)
async def compose_project_video(
    project_id: str,
    body: ComposeVideoRequest = Body(default_factory=ComposeVideoRequest),
    _user: User = Depends(get_current_user),
) -> VideoProjectOut:
    try:
        return await service.compose_video_for_project(project_id, body)
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc


@router.post('/projects/{project_id}/probe', response_model=MediaMetadataOut)
async def probe_project_video_route(
    project_id: str,
    _user: User = Depends(get_current_user),
) -> MediaMetadataOut:
    try:
        return await service.probe_project_video(project_id)
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc


@router.get('/projects/{project_id}/video/download')
async def download_project_video(
    project_id: str,
    attachment: bool = Query(True),
    _user: User = Depends(get_current_user),
):
    try:
        project = await asyncio.to_thread(storage.get_project_sync, project_id)
        if not project.video.rel_path:
            raise VideoStudioError(
                'VIDEO_NOT_FOUND', '该项目尚未生成短视频成片', status_code=404
            )
        path = await asyncio.to_thread(
            storage.resolve_project_file_sync, project_id, project.video.rel_path
        )
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc

    if not attachment:
        return FileResponse(
            path=str(path),
            filename=path.name,
            media_type='video/mp4',
            content_disposition_type='inline',
            headers={'X-Content-Type-Options': 'nosniff'},
        )
    return FileResponse(
        path=str(path),
        filename=f'{project.id}_{path.name}',
        media_type='application/octet-stream',
        headers={'X-Content-Type-Options': 'nosniff'},
    )


@router.post('/projects/{project_id}/draft', response_model=VideoProjectOut)
async def create_project_draft(
    project_id: str,
    body: CreateDraftRequest = Body(default_factory=CreateDraftRequest),
    _user: User = Depends(get_current_user),
) -> VideoProjectOut:
    try:
        return await service.create_draft_for_project(project_id, body)
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=404,
            detail={'code': 'ASSET_NOT_FOUND', 'message': str(exc)},
        ) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=503,
            detail={'code': 'DRAFT_UNAVAILABLE', 'message': str(exc)},
        ) from exc


@router.post('/projects/{project_id}/draft/open')
async def open_project_draft(
    project_id: str, _user: User = Depends(get_current_user)
):
    def reveal():
        project = storage.get_project_sync(project_id)
        root = storage.project_dir(project_id).resolve()
        draft = project.draft.draft_rel_dir
        path = (root / (draft or '')).resolve()
        if not draft or path.parent != root / 'drafts' or not path.is_dir():
            raise VideoStudioError(
                'DRAFT_NOT_FOUND', '请先生成此项目的草稿', status_code=404
            )
        if os.name == 'nt':
            os.startfile(str(path))
        else:
            subprocess.Popen([
                'open' if sys.platform == 'darwin' else 'xdg-open',
                str(path),
            ])

    try:
        await asyncio.to_thread(reveal)
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc
    except OSError as exc:
        raise HTTPException(
            status_code=503, detail='无法打开本机文件管理器，请下载草稿包'
        ) from exc
    return {'opened': True}


@router.get('/projects/{project_id}/draft/download')
async def download_project_draft_zip(
    project_id: str,
    _user: User = Depends(get_current_user),
):
    try:
        project = await asyncio.to_thread(storage.get_project_sync, project_id)
        if not project.draft.zip_rel_path:
            raise VideoStudioError(
                'DRAFT_NOT_FOUND', '该项目尚未生成剪映草稿包', status_code=404
            )
        path = await asyncio.to_thread(
            storage.resolve_project_file_sync,
            project_id,
            project.draft.zip_rel_path,
        )
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc

    return FileResponse(
        path=str(path),
        filename=path.name,
        media_type='application/zip',
        headers={'X-Content-Type-Options': 'nosniff'},
    )


@router.post('/projects/{project_id}/confirm-output', response_model=VideoProjectOut)
async def confirm_project_output(
    project_id: str,
    body: ConfirmOutputRequest = Body(default_factory=ConfirmOutputRequest),
    _user: User = Depends(get_current_user),
) -> VideoProjectOut:
    try:
        return await service.confirm_output_for_project(project_id, body)
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc


def get_video_writeback_transport_factory():
    """Return transport factory for Qianniu video writeback (overrideable)."""
    return qianniu_video_writeback.default_video_transport_factory


@router.get(
    '/projects/{project_id}/writeback',
    response_model=VideoWritebackStatusResponse,
)
async def get_project_writeback_status(
    project_id: str,
    response: Response,
    muse_group_id: str | None = Query(None),
    _user: User = Depends(get_current_user),
) -> VideoWritebackStatusResponse:
    response.headers.update(_NO_CACHE)
    try:
        return await qianniu_video_writeback.get_video_writeback_status(
            project_id, muse_group_id=muse_group_id
        )
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc


@router.post(
    '/projects/{project_id}/writeback',
    response_model=VideoWritebackStatusResponse,
)
async def publish_project_to_qianniu(
    project_id: str,
    response: Response,
    body: PublishVideoRequest = Body(default_factory=PublishVideoRequest),
    _user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    manager: Any = Depends(get_browser_manager),
    transport_factory: Any = Depends(get_video_writeback_transport_factory),
) -> VideoWritebackStatusResponse:
    response.headers.update(_NO_CACHE)
    try:
        return await qianniu_video_writeback.writeback_project_video(
            project_id,
            body,
            db=db,
            manager=manager,
            transport_factory=transport_factory,
        )
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc


@router.post('/projects/{project_id}/claim', response_model=VideoProjectOut)
async def claim_project_recovery_route(
    project_id: str,
    body: ClaimRemoteTaskRequest = Body(default_factory=ClaimRemoteTaskRequest),
    _user: User = Depends(get_current_user),
) -> VideoProjectOut:
    try:
        return await service.claim_project_recovery(project_id, body)
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc


@router.get('/batch/current', response_model=BatchPublicJob | None)
async def get_current_batch_job(
    response: Response,
    _user: User = Depends(get_current_user),
    svc: BatchService = Depends(get_batch_service),
) -> BatchPublicJob | None:
    response.headers.update(_NO_CACHE)
    try:
        return await svc.current()
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc


@router.post('/batch/start', response_model=BatchPublicJob)
async def start_batch_job(
    body: BatchStartOptions,
    _user: User = Depends(get_current_user),
    svc: BatchService = Depends(get_batch_service),
) -> BatchPublicJob:
    try:
        return await svc.start(body)
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc


@router.post('/batch/stop', response_model=BatchPublicJob)
async def stop_batch_job(
    _user: User = Depends(get_current_user),
    svc: BatchService = Depends(get_batch_service),
) -> BatchPublicJob:
    try:
        return await svc.stop()
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc


@router.post('/batch/resume', response_model=BatchPublicJob)
async def resume_batch_job(
    _user: User = Depends(get_current_user),
    svc: BatchService = Depends(get_batch_service),
) -> BatchPublicJob:
    try:
        return await svc.resume()
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc


@router.post('/batch/retry-failed', response_model=BatchPublicJob)
async def retry_failed_batch_items(
    item_index: int | None = Query(None, ge=0),
    _user: User = Depends(get_current_user),
    svc: BatchService = Depends(get_batch_service),
) -> BatchPublicJob:
    try:
        return await svc.retry_failed(item_index=item_index)
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc


@router.get('/batch/last-assets')
async def get_last_batch_assets(
    response: Response,
    _user: User = Depends(get_current_user),
    svc: BatchService = Depends(get_batch_service),
) -> dict[str, Any]:
    response.headers.update(_NO_CACHE)
    upload_dir = get_video_studio_root() / 'batch-images'
    return await asyncio.to_thread(
        build_last_assets_snapshot_sync, svc.store, upload_dir
    )


_REMOTE_TASKS: dict[str, asyncio.Task] = {}


def get_video_api_client() -> Any:
    """Return optional injected httpx client for video API routes/tests."""
    return None


@router.get('/video-api/settings')
async def get_video_api_settings(
    response: Response,
    _user: User = Depends(get_current_user),
) -> dict[str, Any]:
    response.headers.update(_NO_CACHE)
    try:
        return await asyncio.to_thread(video_api_settings.public_settings)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.put('/video-api/settings')
async def put_video_api_settings(
    body: dict,
    response: Response,
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    response.headers.update(_NO_CACHE)
    if current_user.role != 'admin':
        raise HTTPException(status_code=403, detail='Admin access required')
    try:
        return await asyncio.to_thread(video_api_settings.save_settings, body)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    except OSError:
        raise HTTPException(
            status_code=500, detail='视频接口加密配置保存失败'
        ) from None


@router.get('/video-api/models')
async def get_video_api_models(
    response: Response,
    _user: User = Depends(get_current_user),
    gateway_client: Any = Depends(get_video_api_client),
) -> dict[str, Any]:
    response.headers.update(_NO_CACHE)
    client = (
        gateway_client
        if hasattr(gateway_client, 'get') and hasattr(gateway_client, 'request')
        else None
    )
    try:
        config = await asyncio.to_thread(video_api_settings.resolve_config)
        origin = config.validate()
        result = await stage7_remote.fetch_video_models(config, client=client)
        await asyncio.to_thread(
            video_api_settings.cache_video_models, origin, result['models']
        )
        return result
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc


async def _run_project_stage7(
    project_id: str,
    *,
    config: stage7_remote.RemoteVideoConfig,
    model: str,
    prompt: str,
    ratio: str,
    duration: str,
    paths: list[Path],
    model_capabilities: dict[str, Any] | None = None,
    client: Any = None,
    request_id: str = '',
) -> stage7_remote.RemoteVideoResult:
    owns_client = client is None
    active = client or httpx.AsyncClient()
    try:
        return await stage7_remote.run_remote_video(
            project_id,
            request_id=request_id,
            config=config,
            model=model,
            prompt=prompt,
            ratio=ratio,
            duration=duration,
            reference_paths=paths,
            model_capabilities=model_capabilities,
            client=active,
        )
    finally:
        if owns_client:
            await active.aclose()


@router.post('/projects/{project_id}/stage7/submit')
async def submit_project_stage7(
    project_id: str,
    body: Stage7SubmitRequest,
    _user: User = Depends(get_current_user),
    gateway_client: Any = Depends(get_video_api_client),
) -> dict[str, Any]:
    client = (
        gateway_client
        if hasattr(gateway_client, 'request')
        and hasattr(gateway_client, 'stream')
        else None
    )
    try:
        project = await asyncio.to_thread(storage.get_project_sync, project_id)
        if not project.stage6_template.shot_prompts:
            raise VideoStudioError(
                'STAGE6_REQUIRED',
                '请先完成阶段 6 出片模板，再提交视频接口出片',
                status_code=409,
            )

        def _load_cfg_and_cap():
            cfg = video_api_settings.resolve_config()
            orig = cfg.validate()
            pub = video_api_settings.public_settings()
            eff_model = (
                body.model
                if 'model' in body.model_fields_set
                else (pub.get('default_model') or body.model)
            )
            cap = video_api_settings.get_cached_model_capability(
                eff_model, orig
            )
            return cfg, eff_model, cap

        config, effective_model, cap = await asyncio.to_thread(
            _load_cfg_and_cap
        )
        if effective_model == 'muse-video':
            raise VideoStudioError('MUSE_WORKFLOW_REQUIRED', '请选择 Muse 三段出片面板生成视频', status_code=409)
        model, ratio, duration, _proto = stage7_remote.validate_video_params(
            model=effective_model,
            ratio=body.ratio,
            duration=body.duration,
            protocol=config.protocol,
            capabilities=cap,
        )
        prompt = stage7_remote.compose_stage7_prompt(project)
        paths = await asyncio.to_thread(
            stage7_remote.stage7_reference_paths, project
        )
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc

    task_id = f'p7_{uuid.uuid4().hex[:10]}'
    run_kwargs: dict[str, Any] = {
        'config': config,
        'model': model,
        'prompt': prompt,
        'ratio': ratio,
        'duration': duration,
        'paths': paths,
    }
    if cap is not None:
        run_kwargs['model_capabilities'] = cap
    if client is not None:
        run_kwargs['client'] = client
    receipt = {'task_id': task_id, 'status': 'run', 'model': model, 'ratio': ratio,
               'duration': duration, 'created_at': storage.now_iso()}
    await asyncio.to_thread(video_versions.save, project_id, receipt)

    async def execute():
        try:
            result = await _run_project_stage7(
                project_id, request_id=task_id, **run_kwargs
            )
            if result is not None:
                receipt.update(
                    status='done',
                    upstream_task_id=result.task_id,
                    rel_path=result.rel_path,
                    message=result.message,
                )
        except Exception as exc:
            receipt.update(
                status='failed',
                message=str(exc)
                if isinstance(exc, VideoStudioError)
                else '视频生成失败',
            )
        finally:
            await asyncio.to_thread(video_versions.save, project_id, receipt)

    task = asyncio.create_task(execute())
    _REMOTE_TASKS[task_id] = task
    task.add_done_callback(lambda _t: _REMOTE_TASKS.pop(task_id, None))
    return {
        'task_id': task_id,
        'status': 'submitted',
        'model': model,
        'ratio': ratio,
        'duration': duration,
    }


@router.get('/projects/{project_id}/stage7')
async def list_project_video_versions(
    project_id: str, _user: User = Depends(get_current_user)
):
    try:
        return await asyncio.to_thread(video_versions.list_versions, project_id)
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc


@router.get('/projects/{project_id}/stage7/{task_id}/file')
async def download_video_version(
    project_id: str, task_id: str, _user: User = Depends(get_current_user)
):
    try:
        _, path = await asyncio.to_thread(
            video_versions.output_file, project_id, task_id
        )
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc
    return FileResponse(path, media_type='video/mp4', headers=_NO_CACHE)


@router.post('/projects/{project_id}/stage7/{task_id}/select', response_model=VideoProjectOut)
async def select_video_version(
    project_id: str, task_id: str, _user: User = Depends(get_current_user)
):
    try:
        return await asyncio.to_thread(
            video_versions.select, project_id, task_id
        )
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc


@router.get('/projects/{project_id}/stage7/{task_id}')
async def get_project_stage7_status(
    project_id: str,
    task_id: str,
    response: Response,
    _user: User = Depends(get_current_user),
) -> dict[str, Any]:
    response.headers.update(_NO_CACHE)
    try:
        receipt = await asyncio.to_thread(
            video_versions.read, project_id, task_id
        )
        if receipt and (receipt['status'] != 'run' or task_id in _REMOTE_TASKS):
            return receipt
        project = await asyncio.to_thread(storage.get_project_sync, project_id)
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc
    record = project.remote_tasks.get(stage7_remote.STEP)
    if record and record.request_id and record.request_id != task_id:
        raise HTTPException(status_code=404, detail='此项目没有该出片任务')
    if receipt and (not record or record.status not in ('completed', 'failed')):
        return {
            **receipt,
            'status': 'failed',
            'message': '服务曾中断，重新提交相同参数可恢复已登记的上游任务',
        }
    if record is None or record.provider != stage7_remote.PROVIDER:
        return {
            'task_id': task_id,
            'status': 'failed',
            'message': '未找到该出片任务，服务可能已重启',
        }
    if record.status == 'completed':
        return {
            'task_id': task_id,
            'status': 'done',
            'rel_path': record.output_path,
        }
    if record.status == 'failed':
        return {
            'task_id': task_id,
            'status': 'failed',
            'message': record.message or '视频生成失败',
        }
    return {
        'task_id': task_id,
        'status': 'run',
        'upstream_task_id': record.task_id,
    }


router.include_router(workbench_router)
router.include_router(stage4_stage6_router)
