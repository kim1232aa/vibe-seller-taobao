from __future__ import annotations

import asyncio
from datetime import UTC, datetime
import os
from pathlib import Path
import tempfile
import uuid

from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.image_library.models import ImageLibraryFavorite, ImageLibraryImport
from app.image_library.paths import LibraryPaths, contained_path
from app.image_library.psd import import_psd
from app.image_library.records import ImageRecord, set_limitations
from app.models.store import Store


def import_record(
    row: ImageLibraryImport, store: Store | None, paths: LibraryPaths
):
    record = ImageRecord(
        id=f'imported:{row.id}',
        source='imported',
        candidate_id=row.id,
        image_path=str(import_root(paths) / f'{row.id}.png'),
        created_at=row.created_at,
        title='PSD',
        time_origin='imported_at',
        generation_method='psd_import',
        store_id=row.store_id,
        store_name=store.name if store else None,
        width=row.width,
        height=row.height,
        size_bytes=row.size_bytes,
        limitations=['psd_flattened'],
    )
    set_limitations(record)
    return record


def import_root(paths: LibraryPaths) -> Path:
    return paths.data / 'image_library' / 'imports'


def _write_png(paths: LibraryPaths, asset_id: str, data: bytes):
    png, width, height = import_psd(data)
    path = contained_path(
        str(import_root(paths) / f'{asset_id}.png'),
        (paths.data,),
        require_exists=False,
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
            temp = Path(f.name)
            f.write(png)
        os.replace(temp, path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
    return path, width, height, len(png)


async def add_import(
    db: AsyncSession, paths: LibraryPaths, data: bytes, store_id: str
):
    store = await db.get(Store, store_id) if store_id else None
    if store_id and store is None:
        raise HTTPException(404, '店铺不存在')
    asset_id = str(uuid.uuid4())
    path, width, height, size = await asyncio.to_thread(
        _write_png, paths, asset_id, data
    )
    row = ImageLibraryImport(
        id=asset_id,
        store_id=store_id or None,
        created_at=datetime.now(UTC).isoformat(),
        width=width,
        height=height,
        size_bytes=size,
    )
    record = import_record(row, store, paths)
    db.add(row)
    try:
        await db.commit()
    except Exception:
        await asyncio.to_thread(path.unlink, missing_ok=True)
        raise
    return record


async def favorites(db: AsyncSession, user_id: str) -> set[str]:
    return set(
        await db.scalars(
            select(ImageLibraryFavorite.image_id).where(
                ImageLibraryFavorite.user_id == user_id,
            )
        )
    )


async def set_favorite(
    db: AsyncSession, user_id: str, image_id: str, favorite: bool
):
    if favorite:
        query = (
            insert(ImageLibraryFavorite)
            .values(user_id=user_id, image_id=image_id)
            .on_conflict_do_nothing()
        )
    else:
        query = delete(ImageLibraryFavorite).where(
            ImageLibraryFavorite.user_id == user_id,
            ImageLibraryFavorite.image_id == image_id,
        )
    await db.execute(query)
    await db.commit()
    return {'favorite': favorite}
