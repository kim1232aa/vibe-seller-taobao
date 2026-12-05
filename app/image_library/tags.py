from __future__ import annotations

from fastapi import HTTPException
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.image_library.models import ImageLibraryTag, ImageLibraryTagLink


async def image_tags(
    db: AsyncSession,
    image_id: str | None = None,
) -> dict[str, list[str]]:
    stmt = (
        select(ImageLibraryTagLink.image_id, ImageLibraryTag.name)
        .join(ImageLibraryTag, ImageLibraryTagLink.tag_id == ImageLibraryTag.id)
        .order_by(ImageLibraryTag.name)
    )
    if image_id is not None:
        stmt = stmt.where(ImageLibraryTagLink.image_id == image_id)
    result: dict[str, list[str]] = {}
    for key, name in await db.execute(stmt):
        result.setdefault(key, []).append(name)
    return result


async def list_tags(db: AsyncSession) -> dict:
    stmt = (
        select(
            ImageLibraryTag.name,
            func.count(ImageLibraryTagLink.image_id),
        )
        .join(
            ImageLibraryTagLink,
            ImageLibraryTagLink.tag_id == ImageLibraryTag.id,
        )
        .group_by(ImageLibraryTag.id, ImageLibraryTag.name)
        .order_by(ImageLibraryTag.name)
    )
    return {
        'tags': [
            {'name': name, 'count': count}
            for name, count in await db.execute(stmt)
        ]
    }


async def replace_tags(
    db: AsyncSession,
    image_id: str,
    tags: list[str],
) -> dict:
    try:
        await db.execute(
            delete(ImageLibraryTagLink).where(
                ImageLibraryTagLink.image_id == image_id
            )
        )
        for name in tags:
            tag = await db.scalar(
                select(ImageLibraryTag).where(ImageLibraryTag.name == name)
            )
            if tag is None:
                tag = ImageLibraryTag(name=name)
                db.add(tag)
                await db.flush()
            db.add(ImageLibraryTagLink(image_id=image_id, tag_id=tag.id))
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(
            409, '标签正在被其他操作更新，请刷新后重试'
        ) from exc
    return {'tags': tags}


async def affected_images(db: AsyncSession, name: str) -> int:
    return int(
        await db.scalar(
            select(func.count(ImageLibraryTagLink.image_id))
            .join(
                ImageLibraryTag,
                ImageLibraryTag.id == ImageLibraryTagLink.tag_id,
            )
            .where(ImageLibraryTag.name == name)
        )
        or 0
    )


async def remove_tag(db: AsyncSession, name: str) -> dict:
    tag = await db.scalar(
        select(ImageLibraryTag).where(ImageLibraryTag.name == name)
    )
    if tag is None:
        return {'ok': True, 'removed_from': 0}
    result = await db.execute(
        delete(ImageLibraryTagLink).where(ImageLibraryTagLink.tag_id == tag.id)
    )
    count = result.rowcount
    await db.delete(tag)
    await db.commit()
    return {'ok': True, 'removed_from': count}
