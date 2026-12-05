"""REST routes for Stage 4 nine-grid, character boards & Stage 6 templates."""

from __future__ import annotations

import asyncio
from typing import Any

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

from app.auth import get_current_user
from app.models.user import User
from app.uploads import serve_file
from app.video_studio import (
    VideoStudioError,
    character_discovery,
    character_service,
    grid_service,
    stage6_template,
    storage,
)
from app.video_studio.safe_paths import MAX_ASSET_BYTES
from app.video_studio.schemas import AddLocalAssetRequest, VideoProjectOut
from app.video_studio.workflow_schemas import (
    AutoCompleteCharacterRequest,
    BuildGridPromptRequest,
    DiscoverCharactersRequest,
    GenerateGridImageRequest,
    GenerateStage6TemplateRequest,
    SaveCharactersRequest,
    SaveGridPromptRequest,
    SaveStage6TemplateRequest,
)

stage4_stage6_router = APIRouter()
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


def get_grid_gateway_client() -> Any:
    """Optional httpx client override for Stage 4 grid tests."""
    return None


def get_grid_image_generator() -> Any:
    """Optional image generator override for Stage 4 grid tests."""
    return None


def get_character_gateway_client() -> Any:
    """Optional httpx client override for character discovery tests."""
    return None


def get_character_image_generator() -> Any:
    """Optional image generator override for character sheet tests."""
    return None


def get_stage6_gateway_client() -> Any:
    """Optional httpx client override for Stage 6 AI enrichment tests."""
    return None


async def _read_image_bounded(file: UploadFile) -> bytes:
    total = 0
    chunks: list[bytes] = []
    while chunk := await file.read(1024 * 1024):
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


# ── Stage 4 Nine-Grid Reference Frame ───────────────────────


@stage4_stage6_router.post(
    '/projects/{project_id}/stage4/grid/prompt',
    response_model=VideoProjectOut,
)
async def build_stage4_grid_prompt(
    project_id: str,
    body: BuildGridPromptRequest = Body(default_factory=BuildGridPromptRequest),
    _user: User = Depends(get_current_user),
) -> VideoProjectOut:
    try:
        return await grid_service.build_grid_prompt(project_id, body)
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc


@stage4_stage6_router.put(
    '/projects/{project_id}/stage4/grid/prompt',
    response_model=VideoProjectOut,
)
async def save_stage4_grid_prompt(
    project_id: str,
    body: SaveGridPromptRequest,
    _user: User = Depends(get_current_user),
) -> VideoProjectOut:
    try:
        return await grid_service.save_grid_prompt(project_id, body)
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc


@stage4_stage6_router.post(
    '/projects/{project_id}/stage4/grid/generate',
    response_model=VideoProjectOut,
)
async def generate_stage4_grid_image(
    project_id: str,
    body: GenerateGridImageRequest = Body(
        default_factory=GenerateGridImageRequest
    ),
    _user: User = Depends(get_current_user),
    client: Any = Depends(get_grid_gateway_client),
    gen_fn: Any = Depends(get_grid_image_generator),
) -> VideoProjectOut:
    try:
        return await grid_service.generate_grid_frame(
            project_id, body, client=client, generate_fn=gen_fn
        )
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc


@stage4_stage6_router.get('/projects/{project_id}/stage4/grid/image')
async def get_stage4_grid_image(
    project_id: str,
    attachment: bool = Query(False),
    _user: User = Depends(get_current_user),
):
    try:
        proj = await asyncio.to_thread(storage.get_project_sync, project_id)
        if not proj.grid.image_rel_path:
            raise VideoStudioError(
                'GRID_IMAGE_NOT_FOUND', '尚未生成九宫格参考帧', status_code=404
            )
        path = await asyncio.to_thread(
            storage.resolve_project_file_sync,
            project_id,
            proj.grid.image_rel_path,
        )
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc
    if attachment:
        return FileResponse(
            path=str(path),
            filename=f'{project_id}-grid-frame.png',
            media_type='image/png',
            headers={'X-Content-Type-Options': 'nosniff', **_NO_CACHE},
        )
    return serve_file(path, f'{project_id}-grid-frame.png', 'image/png')


# ── Character Asset Sheet Board ─────────────────────────────


@stage4_stage6_router.get('/characters/fragments')
async def get_character_fragments(
    response: Response,
    _user: User = Depends(get_current_user),
) -> dict[str, Any]:
    response.headers.update(_NO_CACHE)
    return await asyncio.to_thread(
        character_service.load_character_fragments_sync
    )


@stage4_stage6_router.post(
    '/projects/{project_id}/characters/discover',
    response_model=VideoProjectOut,
)
async def discover_project_characters(
    project_id: str,
    body: DiscoverCharactersRequest = Body(
        default_factory=DiscoverCharactersRequest
    ),
    _user: User = Depends(get_current_user),
    client: Any = Depends(get_character_gateway_client),
) -> VideoProjectOut:
    try:
        return await character_discovery.discover_characters(
            project_id, body, client=client
        )
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc


@stage4_stage6_router.put(
    '/projects/{project_id}/characters',
    response_model=VideoProjectOut,
)
async def save_project_characters(
    project_id: str,
    body: SaveCharactersRequest,
    _user: User = Depends(get_current_user),
) -> VideoProjectOut:
    try:
        return await character_service.save_characters(project_id, body)
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc


@stage4_stage6_router.post(
    '/projects/{project_id}/characters/{char_id}/upload',
    response_model=VideoProjectOut,
)
async def upload_project_character_sheet(
    project_id: str,
    char_id: str,
    file: UploadFile = File(...),
    _user: User = Depends(get_current_user),
) -> VideoProjectOut:
    raw = await _read_image_bounded(file)
    try:
        return await character_service.upload_character_sheet(
            project_id, char_id, file.filename, raw
        )
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc


@stage4_stage6_router.post(
    '/projects/{project_id}/characters/{char_id}/local',
    response_model=VideoProjectOut,
)
async def import_local_project_character_sheet(
    project_id: str,
    char_id: str,
    body: AddLocalAssetRequest,
    _user: User = Depends(get_current_user),
) -> VideoProjectOut:
    try:
        return await character_service.import_local_character_sheet(
            project_id, char_id, body.path
        )
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc


@stage4_stage6_router.post(
    '/projects/{project_id}/characters/{char_id}/auto-complete',
    response_model=VideoProjectOut,
)
async def auto_complete_project_character_sheet(
    project_id: str,
    char_id: str,
    body: AutoCompleteCharacterRequest = Body(
        default_factory=AutoCompleteCharacterRequest
    ),
    _user: User = Depends(get_current_user),
    client: Any = Depends(get_character_gateway_client),
    gen_fn: Any = Depends(get_character_image_generator),
) -> VideoProjectOut:
    try:
        return await character_service.auto_complete_character_sheet(
            project_id, char_id, body, client=client, generate_fn=gen_fn
        )
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc


@stage4_stage6_router.delete(
    '/projects/{project_id}/characters/{char_id}',
    response_model=VideoProjectOut,
)
async def delete_project_character(
    project_id: str,
    char_id: str,
    _user: User = Depends(get_current_user),
) -> VideoProjectOut:
    try:
        return await asyncio.to_thread(
            character_service.delete_character_sync, project_id, char_id
        )
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc


@stage4_stage6_router.get('/projects/{project_id}/characters/{char_id}/image')
async def get_project_character_image(
    project_id: str,
    char_id: str,
    attachment: bool = Query(False),
    _user: User = Depends(get_current_user),
):
    try:
        path = await asyncio.to_thread(
            character_service.resolve_character_image_sync, project_id, char_id
        )
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc
    ext = path.suffix.lstrip('.').lower()
    mime = {
        'png': 'image/png',
        'jpg': 'image/jpeg',
        'jpeg': 'image/jpeg',
        'webp': 'image/webp',
    }.get(ext, 'image/png')
    if attachment:
        return FileResponse(
            path=str(path),
            filename=f'{project_id}-{char_id}-sheet.{ext or "png"}',
            media_type=mime,
            headers={'X-Content-Type-Options': 'nosniff', **_NO_CACHE},
        )
    return serve_file(path, path.name, mime)


# ── Stage 6 Editor / External I2V Template & Reference Pack ──


@stage4_stage6_router.post(
    '/projects/{project_id}/stage6/template',
    response_model=VideoProjectOut,
)
async def generate_project_stage6_template(
    project_id: str,
    body: GenerateStage6TemplateRequest = Body(
        default_factory=GenerateStage6TemplateRequest
    ),
    _user: User = Depends(get_current_user),
    client: Any = Depends(get_stage6_gateway_client),
) -> VideoProjectOut:
    try:
        return await stage6_template.generate_stage6_template(
            project_id, body, client=client
        )
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc


@stage4_stage6_router.put(
    '/projects/{project_id}/stage6/template',
    response_model=VideoProjectOut,
)
async def save_project_stage6_template(
    project_id: str,
    body: SaveStage6TemplateRequest,
    _user: User = Depends(get_current_user),
) -> VideoProjectOut:
    try:
        return await stage6_template.save_stage6_template(project_id, body)
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc


@stage4_stage6_router.get('/projects/{project_id}/stage6/export')
async def export_project_stage6_template(
    project_id: str,
    response: Response,
    format: str = Query('json', pattern='^(json|markdown)$'),
    _user: User = Depends(get_current_user),
):
    response.headers.update(_NO_CACHE)
    try:
        proj = await asyncio.to_thread(storage.get_project_sync, project_id)
        exported = await asyncio.to_thread(
            stage6_template.export_stage6_markdown_sync, proj
        )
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


@stage4_stage6_router.get('/projects/{project_id}/stage6/pack')
async def download_project_stage6_pack(
    project_id: str,
    _user: User = Depends(get_current_user),
):
    try:
        proj = await asyncio.to_thread(storage.get_project_sync, project_id)
        rel = proj.stage6_template.pack_zip_rel_path
        if not rel:
            raise VideoStudioError(
                'STAGE6_PACK_NOT_FOUND',
                '尚未生成 Stage 6 参考图顺序打包文件',
                status_code=404,
            )
        path = await asyncio.to_thread(
            storage.resolve_project_file_sync, project_id, rel
        )
    except VideoStudioError as exc:
        raise _to_http_error(exc) from exc
    return FileResponse(
        path=str(path),
        filename=f'{project_id}-stage6-editor-pack.zip',
        media_type='application/zip',
        headers={'X-Content-Type-Options': 'nosniff', **_NO_CACHE},
    )
