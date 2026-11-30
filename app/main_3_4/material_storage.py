"""Persist verified Qianniu material pages and read them without a session."""

from datetime import UTC, datetime
from typing import TypeVar

from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.main_3_4.persistence import Main34MaterialPage, Main34MaterialRecord
from app.main_3_4.qianniu_materials import (
    MaterialItem,
    MaterialPage,
    MaterialTest,
)

Row = TypeVar('Row', MaterialItem, MaterialTest)


class StoredMaterialPage(MaterialPage[Row]):
    fetched_at: str | None = None


async def save_material_page(
    db: AsyncSession,
    store_id: str,
    entry: str,
    requested_size: int,
    result: MaterialPage[Row],
    model: type[Row],
) -> StoredMaterialPage[Row]:
    fetched_at = datetime.now(UTC).isoformat()
    rows = {item.item_id: item.model_dump(mode='json') for item in result.items}
    if rows:
        values = [
            dict(
                store_id=store_id,
                entry=entry,
                item_id=item_id,
                payload=payload,
                fetched_at=fetched_at,
            )
            for item_id, payload in rows.items()
        ]
        record = insert(Main34MaterialRecord)
        await db.execute(
            record.values(values).on_conflict_do_update(
                index_elements=['store_id', 'entry', 'item_id'],
                set_={
                    'payload': record.excluded['payload'],
                    'fetched_at': record.excluded['fetched_at'],
                },
            )
        )
    page = insert(Main34MaterialPage).values(
        store_id=store_id,
        entry=entry,
        requested_size=requested_size,
        page=result.current_page,
        item_ids=list(rows),
        page_size=result.page_size,
        total=result.total,
        fetched_at=fetched_at,
    )
    await db.execute(
        page.on_conflict_do_update(
            index_elements=['store_id', 'entry', 'requested_size', 'page'],
            set_={
                key: page.excluded[key]
                for key in (
                    'item_ids',
                    'page_size',
                    'total',
                    'fetched_at',
                )
            },
        )
    )
    await db.commit()
    return StoredMaterialPage[model](
        **result.model_dump(), fetched_at=fetched_at
    )


async def load_material_page(
    db: AsyncSession,
    store_id: str,
    entry: str,
    page: int,
    requested_size: int,
    model: type[Row],
) -> StoredMaterialPage[Row]:
    record = await db.get(
        Main34MaterialPage, (store_id, entry, requested_size, page)
    )
    items = []
    if record is not None and record.item_ids:
        row = Main34MaterialRecord
        rows = await db.scalars(
            select(row).where(
                row.store_id == store_id,
                row.entry == entry,
                row.item_id.in_(record.item_ids),
            )
        )
        by_id = {r.item_id: r.payload for r in rows}
        items = [
            model.model_validate(by_id[item_id]) for item_id in record.item_ids
        ]
    latest = await db.scalar(
        select(Main34MaterialPage)
        .where(
            Main34MaterialPage.store_id == store_id,
            Main34MaterialPage.entry == entry,
            Main34MaterialPage.requested_size == requested_size,
        )
        .order_by(Main34MaterialPage.fetched_at.desc())
        .limit(1)
    )
    return StoredMaterialPage[model](
        current_page=page,
        page_size=latest.page_size if latest else requested_size,
        total=latest.total if latest else 0,
        items=items,
        fetched_at=record.fetched_at if record is not None else None,
    )
