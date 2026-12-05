"""Resolve store-bound image library assets for the portrait slot picker."""

from pathlib import Path
from urllib.parse import quote

from fastapi import HTTPException

from app.browser.wrapper import store_slug
from app.image_library.paths import LibraryPaths, resolve_image_path
from app.image_library.records import ImageRecord, parse_timestamp
from app.main_3_4.review import MIN_HEIGHT, MIN_WIDTH
from app.main_3_4.upload_intake import (
    ALLOWED_UPLOAD_EXTENSIONS,
    MAX_UPLOAD_BYTES,
    probe_image_meta,
)
from app.models.store import Store
from app.taobao_publish.models import (
    DEFAULT_ASPECT_TOLERANCE,
    ImageAspect,
    image_aspect,
)


def resolve_store_image(
    record: ImageRecord, store: Store, paths: LibraryPaths
) -> Path:
    path = resolve_image_path(record, paths)
    slug = store_slug(store.name, store.id)
    if record.source == 'main34':
        roots = (
            ((paths.home / 'tasks', record.task_id),)
            if record.task_id
            else (
                (paths.home / 'main_3_4', slug),
                (paths.home / 'stores', slug),
                (paths.downloads, slug),
            )
        )
    else:
        roots = ((paths.materials, slug), (paths.downloads, slug))
    for base, segment in roots:
        root = base / segment
        expected_root = base.resolve() / segment
        if (
            not base.is_symlink()
            and root.resolve() == expected_root
            and path.is_relative_to(expected_root)
        ):
            return path
    raise HTTPException(404, '图片不属于当前店铺或已不可用')


def portrait_gallery_page(
    records: list[ImageRecord],
    store: Store,
    item_id: str,
    paths: LibraryPaths,
    *,
    offset: int,
    limit: int,
) -> dict:
    thumbnail_base = (
        f'/api/stores/{quote(store.id, safe="")}/main-3-4/items/'
        f'{quote(item_id, safe="")}/library'
    )
    records.sort(
        key=lambda row: (
            row.item_id == item_id,
            parse_timestamp(row.created_at),
            row.id,
        ),
        reverse=True,
    )
    total = 0
    items = []
    for record in records:
        try:
            path = resolve_store_image(record, store, paths)
        except HTTPException:
            continue
        if path.suffix.lower() not in ALLOWED_UPLOAD_EXTENSIONS:
            continue
        width, height, size = probe_image_meta(str(path))
        if (
            not width
            or not height
            or not size
            or size > MAX_UPLOAD_BYTES
            or width < MIN_WIDTH
            or height < MIN_HEIGHT
            or image_aspect(width, height, DEFAULT_ASPECT_TOLERANCE)
            != ImageAspect.PORTRAIT
        ):
            continue
        if offset <= total < offset + limit:
            items.append({
                'id': record.id,
                'title': record.title,
                'name': path.name,
                'source': record.source,
                'item_id': record.item_id,
                'width': width,
                'height': height,
                'size_bytes': size,
                'thumbnail_url': (
                    f'{thumbnail_base}/{quote(record.id, safe="")}/thumbnail'
                ),
            })
        total += 1
    return {'items': items, 'total': total, 'offset': offset, 'limit': limit}


def read_store_image(
    record: ImageRecord, store: Store, paths: LibraryPaths
) -> tuple[str, bytes]:
    path = resolve_store_image(record, store, paths)
    try:
        with path.open('rb') as image:
            content = image.read(MAX_UPLOAD_BYTES + 1)
    except OSError as exc:
        raise HTTPException(404, '图片文件不可用') from exc
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, '图片超过 20MB（file_too_large）')
    return path.name, content
