"""The store's platform list — kept by the server, never by an agent."""

import asyncio
import json
import logging
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from app.browser.manager import atomic_write_json, store_slug
from app.models.store import Store
from app.models.task import Task
from app.workspace.manager import workspace_manager

logger = logging.getLogger(__name__)


class _LoopLocalLock:
    """An asyncio.Lock per running loop: a module-level Lock binds to the
    first loop that contends for it and then fails on any other loop."""

    def __init__(self) -> None:
        self._locks: dict[asyncio.AbstractEventLoop, asyncio.Lock] = {}

    def _lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        lock = self._locks.get(loop)
        if lock is None:
            for old in [k for k in self._locks if k.is_closed()]:
                del self._locks[old]
            lock = self._locks[loop] = asyncio.Lock()
        return lock

    async def __aenter__(self) -> None:
        await self._lock().acquire()

    async def __aexit__(self, *exc: object) -> None:
        self._lock().release()


store_write_lock = _LoopLocalLock()


def store_metadata_path(slug: str) -> Path:
    return workspace_manager.root / 'stores' / slug / 'metadata.json'


def read_store_metadata(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError('metadata.json must contain an object')
    return data


def save_market_edit(path: Path, platforms: dict[str, list[str]]) -> dict:
    previous = read_store_metadata(path)
    atomic_write_json(path, {**previous, 'platforms': platforms})
    return previous


def _merge_learned_markets(
    path: Path,
    stored: dict[str, list[str]],
    task_market: tuple[str, str] | None,
) -> dict[str, list[str]]:
    data = read_store_metadata(path)
    if not data and not task_market:
        return stored
    learned = data.get('platforms', {})
    if not isinstance(learned, dict):
        raise ValueError('metadata.json platforms must contain an object')

    merged = dict(stored)
    for raw_platform, countries in list(learned.items())[:50]:
        platform = raw_platform.strip().lower()
        if not platform or not isinstance(countries, list):
            continue
        sites = {
            c.strip().upper()
            for c in countries[:100]
            if isinstance(c, str) and c.strip()
        }
        merged[platform] = sorted(set(merged.get(platform, [])) | sites)
    if task_market and task_market[0]:
        platform, country = task_market
        sites = set(merged.get(platform, []))
        if country:
            sites.add(country)
        merged[platform] = sorted(sites)
    if learned != merged:
        atomic_write_json(path, {**data, 'platforms': merged})
    return merged


async def sync_store_metadata(
    store_id: str, db: AsyncSession, task_id: str | None = None
):
    """Merge the server's observed marketplace into the saved store map."""
    async with store_write_lock:
        try:
            store = await db.get(Store, store_id)
            if not store:
                return
            path = store_metadata_path(store_slug(store.name, store.id))
            task = await db.get(Task, task_id) if task_id else None
            task_market = None
            if task is not None and task.platform:
                task_market = (
                    task.platform.strip().lower(),
                    (task.country or '').strip().upper(),
                )
            stored = json.loads(store.platform_countries or '{}')
            merged = await asyncio.to_thread(
                _merge_learned_markets, path, stored, task_market
            )
            if merged != stored:
                store.platform_countries = json.dumps(merged)
                await db.commit()
        except Exception as e:
            logger.warning(
                'Metadata sync failed for store %s: %s', store_id, e
            )
