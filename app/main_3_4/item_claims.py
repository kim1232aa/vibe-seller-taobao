"""Give manual actions and background jobs the same per-item owner."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from collections.abc import AsyncIterator, Generator
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager

from fastapi import Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.main_3_4 import repository as repo
from app.models.main_3_4 import Main34Item

_active_items: set[tuple[str, str]] = set()
_writeback_locks: defaultdict[tuple[str, str], asyncio.Lock] = defaultdict(
    asyncio.Lock
)


def _claim(store_id: str, workbench_item_id: str) -> None:
    key = (store_id, workbench_item_id)
    if key in _active_items:
        raise HTTPException(status_code=409, detail='Item is being processed')
    _active_items.add(key)


@contextmanager
def claim_item(
    store_id: str, workbench_item_id: str
) -> Generator[None, None, None]:
    _claim(store_id, workbench_item_id)
    try:
        yield
    finally:
        _active_items.remove((store_id, workbench_item_id))


@asynccontextmanager
async def one_writeback_at_a_time(store_id: str, item_id: str):
    """Serialize writeback per item; a second concurrent request gets 409."""
    lock = _writeback_locks[(store_id, item_id)]
    if lock.locked():
        raise HTTPException(
            status_code=409, detail='已有写回在进行，请勿重复提交'
        )
    async with lock:
        yield


async def claim_writeback_item(
    store_id: str, item_id: str, db: AsyncSession = Depends(get_db),
) -> AsyncIterator[Main34Item]:
    await repo.require_taobao_store(db, store_id)
    item = await repo.find_item(db, store_id, item_id)
    stack = AsyncExitStack()
    try:
        await stack.enter_async_context(
            one_writeback_at_a_time(store_id, item.item_id)
        )
        stack.enter_context(claim_item(store_id, item.id))
        await db.refresh(item)
        yield item
    finally:
        await stack.aclose()


async def claim_workbench_item(
    store_id: str, item_id: str, db: AsyncSession = Depends(get_db)
) -> AsyncIterator[Main34Item]:
    await repo.require_taobao_store(db, store_id)
    item = await repo.find_item(db, store_id, item_id)
    _claim(store_id, item.id)
    try:
        await db.refresh(item)
        yield item
    finally:
        _active_items.discard((store_id, item.id))
