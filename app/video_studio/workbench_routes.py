"""Additional REST routes for batch image staging, acoustic analysis & Muse."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import re
import uuid

from fastapi import (
    APIRouter,
    Body,
    Depends,
    File,
    Form,
    HTTPException,
    UploadFile,
)

from app.auth import get_current_user
from app.models.user import User
from app.uploads import serve_file
from app.video_studio import VideoStudioError, acoustic_muse
from app.video_studio.batch_models import MAX_BATCH_IMAGES, BatchImage
from app.video_studio.safe_paths import (
    MAX_ASSET_BYTES,
    get_video_studio_root,
    validate_and_decode_image_bytes,
    validate_safe_local_image_path,
)
from app.video_studio.schemas import (
    AcousticAnalysisResponse,
    AcousticSegmentIn,
    AddLocalAssetRequest,
    AnalyzeAcousticRequest,
    AnalyzeProjectAcousticRequest,
    ImportMuseLocalRequest,
    VideoProjectOut,
)
from app.video_studio.storage import write_bytes_atomic_sync

workbench_router = APIRouter()
_BATCH_IMAGE_MIME = {
    'png': 'image/png',
    'jpg': 'image/jpeg',
    'jpeg': 'image/jpeg',
    'webp': 'image/webp',
}
_SAFE_IMG_NAME_RE = re.compile(
    r'^[A-Za-z0-9][A-Za-z0-9_-]{1,64}\.(?:png|jpg|jpeg|webp)$'
)


def _to_http_error(exc: VideoStudioError) -> HTTPException:
    detail: dict[str, object] = {
        'code': exc.code,
        'message': exc.message,
        **exc.detail_extra,
    }
    if exc.retryable:
        detail['retryable'] = True
    if exc.upstream_message:
        detail['upstream_message'] = exc.upstream_message
    return HTTPException(status_code=exc.status_code, detail=detail)


async def _read_bounded(file: UploadFile, max_bytes: int, err_code: str) -> bytes:
    total = 0
    chunks: list[bytes] = []
    while chunk := await file.read(1024 * 1024):
        total += len(chunk)
        if total > max_bytes:
            raise HTTPException(
                status_code=413,
                detail={'code': err_code, 'message': '上传文件超过大小上限'},
            )
        chunks.append(chunk)
    return b''.join(chunks)


def _save_batch_image_sync(raw_bytes: bytes, orig_name: str) -> BatchImage:
    _w, _h, ext = validate_and_decode_image_bytes(raw_bytes, filename=orig_name)
    upload_dir = get_video_studio_root() / 'batch-images'
    filename = f'batch_{uuid.uuid4().hex[:12]}.{ext}'
    write_bytes_atomic_sync(upload_dir / filename, raw_bytes)
    return BatchImage(
        file=filename,
        original_name=Path(orig_name or filename).name[:120],
        mime_type=_BATCH_IMAGE_MIME.get(ext, 'image/png'),
        size_bytes=len(raw_bytes),
    )


@workbench_router.post('/batch/images/upload')
async def upload_batch_images(
    files: list[UploadFile] = File(...),
    _user: User = Depends(get_current_user),
) -> dict[str, list[dict[str, object]]]:
    if not files:
        raise HTTPException(
            status_code=400,
            detail={'code': 'EMPTY_UPLOAD', 'message': '请至少选择 1 张产品图'},
        )
    if len(files) > MAX_BATCH_IMAGES:
        raise HTTPException(
            status_code=400,
            detail={
                'code': 'PRODUCT_IMAGE_LIMIT',
                'message': f'产品图片数量不能超过 {MAX_BATCH_IMAGES} 张',
            },
        )
    out: list[dict[str, object]] = []
    for file in files:
        raw = await _read_bounded(file, MAX_ASSET_BYTES, 'IMAGE_TOO_LARGE')
        try:
            img = await asyncio.to_thread(
                _save_batch_image_sync, raw, file.filename or 'product.png'
            )
        except VideoStudioError as exc:
            raise _to_http_error(exc) from exc
        out.append({
            **img.model_dump(mode='json'),
            'preview_url': f'/api/video-studio/batch/images/{img.file}',
        })
    return {'images': out}


@workbench_router.post('/batch/images/local')
async def add_local_batch_image(
    body: AddLocalAssetRequest,
    _user: User = Depends(get_current_user),
) -> dict[str, object]:
    def _work() -> BatchImage:
        safe_path = validate_safe_local_image_path(body.path)
        return _save_batch_image_sync(safe_path.read_bytes(), safe_path.name)

    try:
        img = await asyncio.to_thread(_work)
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc
    return {
        **img.model_dump(mode='json'),
        'preview_url': f'/api/video-studio/batch/images/{img.file}',
    }


@workbench_router.get('/batch/images/{filename}')
async def get_batch_image_file(
    filename: str,
    _user: User = Depends(get_current_user),
):
    clean = (filename or '').strip()
    if not _SAFE_IMG_NAME_RE.fullmatch(clean):
        raise HTTPException(
            status_code=400,
            detail={'code': 'INVALID_FILENAME', 'message': '非法的批量图片文件名'},
        )
    upload_dir = (get_video_studio_root() / 'batch-images').resolve()
    target = (upload_dir / clean).resolve()
    if not target.is_relative_to(upload_dir) or not target.is_file():
        raise HTTPException(
            status_code=404,
            detail={'code': 'IMAGE_NOT_FOUND', 'message': '批量图片不存在'},
        )
    ext = target.suffix.lstrip('.').lower()
    return serve_file(target, target.name, _BATCH_IMAGE_MIME.get(ext, 'image/png'))


@workbench_router.post('/acoustic/analyze', response_model=AcousticAnalysisResponse)
async def analyze_local_acoustic(
    body: AnalyzeAcousticRequest,
    _user: User = Depends(get_current_user),
) -> AcousticAnalysisResponse:
    try:
        return await acoustic_muse.analyze_local_media_acoustics(body)
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc


@workbench_router.post('/acoustic/upload', response_model=AcousticAnalysisResponse)
async def analyze_uploaded_acoustic(
    file: UploadFile = File(...),
    srt_text: str = Form(''),
    segments_json: str = Form(''),
    project_id: str = Form(''),
    slice_seconds: float = Form(3.0),
    _user: User = Depends(get_current_user),
) -> AcousticAnalysisResponse:
    raw = await _read_bounded(
        file, acoustic_muse.MAX_MEDIA_UPLOAD_BYTES, 'MEDIA_TOO_LARGE'
    )
    parsed_segs: list[AcousticSegmentIn] = []
    if segments_json.strip():
        try:
            raw_list = json.loads(segments_json)
            if isinstance(raw_list, list):
                parsed_segs = [
                    AcousticSegmentIn.model_validate(item) for item in raw_list
                ]
        except Exception as exc:
            raise HTTPException(
                status_code=400,
                detail={'code': 'INVALID_SEGMENTS', 'message': f'分段 JSON 无效：{exc}'},
            ) from exc
    try:
        return await acoustic_muse.analyze_uploaded_media_acoustics(
            file.filename,
            raw,
            srt_text=srt_text,
            raw_segments=parsed_segs,
            slice_seconds=max(0.5, min(30.0, float(slice_seconds))),
            project_id=project_id.strip() or None,
        )
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc


@workbench_router.post(
    '/projects/{project_id}/acoustic/analyze',
    response_model=AcousticAnalysisResponse,
)
async def analyze_project_acoustic_route(
    project_id: str,
    body: AnalyzeProjectAcousticRequest = Body(
        default_factory=AnalyzeProjectAcousticRequest
    ),
    _user: User = Depends(get_current_user),
) -> AcousticAnalysisResponse:
    try:
        return await acoustic_muse.analyze_project_acoustics(project_id, body)
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc


@workbench_router.post('/projects/{project_id}/muse/import', response_model=VideoProjectOut)
async def import_project_muse_upload(
    project_id: str,
    video: UploadFile = File(...),
    srt: UploadFile | None = File(None),
    group_id: str = Form(''),
    _user: User = Depends(get_current_user),
) -> VideoProjectOut:
    video_bytes = await _read_bounded(
        video, acoustic_muse.MAX_MEDIA_UPLOAD_BYTES, 'MEDIA_TOO_LARGE'
    )
    srt_bytes = (
        await _read_bounded(srt, 2 * 1024 * 1024, 'SRT_TOO_LARGE')
        if srt is not None
        else None
    )
    try:
        return await acoustic_muse.import_muse_group_upload(
            project_id,
            video_bytes=video_bytes,
            video_filename=video.filename,
            srt_bytes=srt_bytes,
            group_id=group_id.strip() or None,
        )
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc


@workbench_router.post(
    '/projects/{project_id}/muse/import-local',
    response_model=VideoProjectOut,
)
async def import_project_muse_local(
    project_id: str,
    body: ImportMuseLocalRequest,
    _user: User = Depends(get_current_user),
) -> VideoProjectOut:
    try:
        return await acoustic_muse.import_muse_group_local(project_id, body)
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc
