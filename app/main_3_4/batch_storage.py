"""Durable workbench batch snapshots, separate from worker sessions."""

from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.main_3_4.persistence import Main34BatchJob


async def save_batch(
    db: AsyncSession,
    *,
    job_id: str,
    store_id: str,
    user_id: str,
    status: str,
    items: list[dict],
    options: dict,
) -> None:
    stmt = insert(Main34BatchJob).values(
        id=job_id,
        store_id=store_id,
        user_id=user_id,
        status=status,
        items=items,
        options=options,
    )
    await db.execute(
        stmt.on_conflict_do_update(
            index_elements=[Main34BatchJob.id],
            set_={
                'status': stmt.excluded.status,
                'items': stmt.excluded['items'],
            },
        )
    )
    await db.commit()


async def load_batch(
    db: AsyncSession,
    store_id: str,
    user_id: str,
    job_id: str | None = None,
) -> Main34BatchJob | None:
    stmt = select(Main34BatchJob).where(
        Main34BatchJob.store_id == store_id,
        Main34BatchJob.user_id == user_id,
    )
    if job_id is not None:
        stmt = stmt.where(Main34BatchJob.id == job_id)
    return await db.scalar(
        stmt.order_by(
            Main34BatchJob.created_at.desc(),
            Main34BatchJob.id.desc(),
        ).limit(1)
    )
