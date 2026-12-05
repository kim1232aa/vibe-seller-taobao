from __future__ import annotations

import asyncio
from datetime import date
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
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.background import BackgroundTask

from app.auth import get_current_user
from app.database import get_db
from app.image_library.assets import add_import, favorites, set_favorite
from app.image_library.catalog import catalog_page, find_record, load_records
from app.image_library.media import (
    archive_chunks,
    fill_file_meta,
    image_mime,
    pack_archive,
    thumbnail,
)
from app.image_library.paths import (
    LibraryPaths,
    get_library_paths,
    resolve_image_path,
)
from app.image_library.psd import MAX_PSD_BYTES, export_psd
from app.image_library.schemas import (
    DownloadRequest,
    ImageFilters,
    ReviewFilter,
    SetFavoriteRequest,
    SetTagsRequest,
    SourceFilter,
    TagRequest,
)
from app.image_library.tags import (
    affected_images,
    list_tags,
    remove_tag,
    replace_tags,
)
from app.uploads import serve_file

router = APIRouter(
    prefix='/api/image-library',
    tags=['image-library'],
    dependencies=[Depends(get_current_user)],
)
_NO_CACHE = {'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'}
Db = Annotated[AsyncSession, Depends(get_db)]
Paths = Annotated[LibraryPaths, Depends(get_library_paths)]
User = Annotated[object, Depends(get_current_user)]


def image_filters(
    store_id: str = Query('', max_length=256),
    source: SourceFilter = Query(''),
    review_status: ReviewFilter = Query(''),
    start_date: date | None = Query(None),
    end_date: date | None = Query(None),
    timezone_offset: int = Query(480, ge=-720, le=840),
    tag: list[str] = Query(default=[], max_length=32),
    q: str = Query('', max_length=500),
    prompt_only: bool = Query(False),
    favorites_only: bool = Query(False),
    offset: int = Query(0, ge=0),
    limit: int = Query(24, ge=1, le=100),
) -> ImageFilters:
    if start_date and end_date and start_date > end_date:
        raise HTTPException(422, '开始日期不能晚于结束日期')
    return ImageFilters(
        store_id=store_id,
        source=source,
        review_status=review_status,
        start_date=start_date,
        end_date=end_date,
        timezone_offset=timezone_offset,
        tag=tag,
        q=q,
        prompt_only=prompt_only,
        favorites_only=favorites_only,
        offset=offset,
        limit=limit,
    )


@router.get('/images')
@router.get('/traces')
async def list_images(
    response: Response,
    db: Db,
    paths: Paths,
    user: User,
    request: Request,
    filters: ImageFilters = Depends(image_filters),
):
    response.headers.update(_NO_CACHE)
    records = await load_records(db, paths)
    starred = await favorites(db, user.id)
    if request.url.path.endswith('/traces'):
        records = [record for record in records if record.source != 'imported']
    for record in records:
        record.favorite = record.id in starred
    return await asyncio.to_thread(catalog_page, records, filters, paths)


@router.get('/tags')
async def get_tags(response: Response, db: Db):
    response.headers.update(_NO_CACHE)
    return await list_tags(db)


@router.post('/tags/delete-preview')
async def preview_delete_tag(body: TagRequest, db: Db):
    return {
        'tag': body.tag,
        'affected_images': await affected_images(db, body.tag),
    }


@router.delete('/tags')
async def delete_tag(body: TagRequest, db: Db):
    return await remove_tag(db, body.tag)


@router.put('/images/{image_id}/tags')
async def put_tags(image_id: str, body: SetTagsRequest, db: Db, paths: Paths):
    await find_record(db, paths, image_id)
    return await replace_tags(db, image_id, body.tags)


def archive_response(archive, filename: str):
    return StreamingResponse(
        archive_chunks(archive),
        media_type='application/zip',
        headers={
            **_NO_CACHE,
            'Content-Disposition': f'attachment; filename="{filename}"',
        },
        background=BackgroundTask(archive.close),
    )


@router.post('/download.zip')
async def download_images(body: DownloadRequest, db: Db, paths: Paths):
    requested = list(dict.fromkeys(body.image_ids))
    records = {r.id: r for r in await load_records(db, paths)}
    if any(key not in records for key in requested):
        raise HTTPException(404, '部分图片记录已不存在，请刷新后重新选择')
    archive = await asyncio.to_thread(
        pack_archive, [records[key] for key in requested], paths
    )
    return archive_response(archive, 'image_library.zip')


@router.get('/traces/{image_id}/archive.zip')
async def download_trace(image_id: str, db: Db, paths: Paths):
    record = await find_record(db, paths, image_id)
    archive = await asyncio.to_thread(pack_archive, [record], paths, trace=True)
    return archive_response(archive, 'image_trace.zip')


@router.post('/import.psd', status_code=201)
async def import_image_psd(
    response: Response,
    db: Db,
    paths: Paths,
    file: UploadFile = File(...),
    store_id: str = Form('', max_length=256),
):
    response.headers.update(_NO_CACHE)
    data = await file.read(MAX_PSD_BYTES + 1)
    return (await add_import(db, paths, data, store_id)).public()


@router.get('/images/{image_id}/export.psd')
async def export_image_psd(image_id: str, db: Db, paths: Paths):
    record = await find_record(db, paths, image_id)
    path = await asyncio.to_thread(resolve_image_path, record, paths)
    payload = await asyncio.to_thread(export_psd, path)
    return Response(
        payload,
        media_type='image/vnd.adobe.photoshop',
        headers={
            **_NO_CACHE,
            'Content-Disposition': 'attachment; filename="image.psd"',
        },
    )


@router.put('/images/{image_id}/favorite')
async def favorite_image(
    image_id: str, body: SetFavoriteRequest, db: Db, paths: Paths, user: User
):
    if body.favorite:
        await find_record(db, paths, image_id)
    return await set_favorite(db, user.id, image_id, body.favorite)


@router.get('/images/{image_id}/redraw')
async def redraw_image(image_id: str, db: Db, paths: Paths):
    record = await find_record(db, paths, image_id)
    await asyncio.to_thread(resolve_image_path, record, paths)
    return record.redraw()


@router.get('/images/{image_id}/thumbnail')
async def image_thumbnail(image_id: str, db: Db, paths: Paths):
    record = await find_record(db, paths, image_id)
    path = await asyncio.to_thread(thumbnail, record, paths)
    response = serve_file(path, path.name, 'image/png')
    response.headers.update(_NO_CACHE)
    return response


@router.get('/images/{image_id}/file')
@router.get('/images/{image_id}/download')
async def image_file(
    image_id: str,
    request: Request,
    db: Db,
    paths: Paths,
    attachment: bool = Query(False),
):
    record = await find_record(db, paths, image_id)
    path = await asyncio.to_thread(resolve_image_path, record, paths)
    attachment = attachment or request.url.path.endswith('/download')
    mime = 'application/octet-stream' if attachment else image_mime(path)
    response = serve_file(path, path.name, mime)
    response.headers.update(_NO_CACHE)
    return response


@router.get('/images/{image_id}')
@router.get('/traces/{image_id}')
async def image_detail(
    image_id: str, response: Response, db: Db, paths: Paths, user: User
):
    response.headers.update(_NO_CACHE)
    record = await find_record(db, paths, image_id)
    record.favorite = record.id in await favorites(db, user.id)
    await asyncio.to_thread(fill_file_meta, record, paths)
    return record.public()
