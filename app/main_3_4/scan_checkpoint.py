"""On-disk per-store checkpoint persistence for progressive 3:4 inventory scans."""

from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass
import json
from pathlib import Path
import re
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.main_3_4 import repository as repo
from app.main_3_4.state import WorkbenchItemStatus
from app.models.main_3_4 import Main34Item

_SAFE_STORE_ID_RE = re.compile(r'^[A-Za-z0-9_-]{1,128}$')


@dataclass(frozen=True)
class ScanCheckpoint:
    """Per-store progressive scan checkpoint for manual resume after block."""

    store_id: str
    mode: str
    next_page: int
    last_completed_page: int | None
    total_items: int | None
    page_size: int
    persisted_count: int
    updated_at: str


def _checkpoint_path(store_id: str) -> Path | None:
    if not isinstance(store_id, str) or not _SAFE_STORE_ID_RE.fullmatch(
        store_id
    ):
        return None
    root = repo.VIBE_SELLER_DIR / 'data' / 'main_3_4_scan_checkpoints'
    return root / f'{store_id}.json'


def _read_checkpoint_sync(path: Path) -> ScanCheckpoint | None:
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(raw, dict):
            return None
        return ScanCheckpoint(
            store_id=str(raw['store_id']),
            mode=str(raw.get('mode') or 'auto'),
            next_page=int(raw['next_page']),
            last_completed_page=(
                int(raw['last_completed_page'])
                if raw.get('last_completed_page') is not None
                else None
            ),
            total_items=(
                int(raw['total_items'])
                if raw.get('total_items') is not None
                else None
            ),
            page_size=int(raw.get('page_size') or 20),
            persisted_count=int(raw.get('persisted_count') or 0),
            updated_at=str(raw.get('updated_at') or ''),
        )
    except (OSError, KeyError, TypeError, ValueError):
        return None


def _write_checkpoint_sync(path: Path, checkpoint: ScanCheckpoint) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(asdict(checkpoint), ensure_ascii=False),
        encoding='utf-8',
    )


def _delete_checkpoint_sync(path: Path) -> None:
    if path.exists():
        path.unlink()


async def load_scan_checkpoint(store_id: str) -> ScanCheckpoint | None:
    """Load the saved scan checkpoint for *store_id*, if any."""
    path = _checkpoint_path(store_id)
    if path is None:
        return None
    return await asyncio.to_thread(_read_checkpoint_sync, path)


async def save_scan_checkpoint(checkpoint: ScanCheckpoint) -> None:
    """Persist *checkpoint* off the event loop for subsequent resume."""
    path = _checkpoint_path(checkpoint.store_id)
    if path is None:
        return
    await asyncio.to_thread(_write_checkpoint_sync, path, checkpoint)


async def clear_scan_checkpoint(store_id: str) -> None:
    """Remove any saved scan checkpoint after a complete scan."""
    path = _checkpoint_path(store_id)
    if path is None:
        return
    await asyncio.to_thread(_delete_checkpoint_sync, path)


def apply_item_filters(
    stmt: Any,
    *,
    status: str | None = None,
    shelf_status: str | None = None,
    q: str | None = None,
) -> Any:
    """Apply validated status/shelf_status/search filters to item query."""
    if status:
        if status not in {s.value for s in WorkbenchItemStatus}:
            raise HTTPException(400, detail=f'Invalid status filter: {status}')
        stmt = stmt.where(Main34Item.status == status)
    if shelf_status is not None and shelf_status != '':
        if shelf_status not in repo.VALID_SHELF_STATUSES:
            raise HTTPException(
                400, detail=f'Invalid shelf_status filter: {shelf_status}'
            )
        stmt = stmt.where(Main34Item.shelf_status == shelf_status)
    if q and q.strip():
        needle = f'%{q.strip()}%'
        stmt = stmt.where(
            Main34Item.title.ilike(needle) | Main34Item.item_id.ilike(needle)
        )
    return stmt


async def build_shelf_counts(db: AsyncSession, store_id: str) -> dict[str, int]:
    """Count items by ``shelf_status`` (on_sale/in_stock/delisted/unknown)."""
    rows = (
        await db.execute(
            select(Main34Item.shelf_status).where(
                Main34Item.store_id == store_id
            )
        )
    ).scalars()
    counts = {'on_sale': 0, 'in_stock': 0, 'delisted': 0, 'unknown': 0}
    total = 0
    for shelf in rows:
        key = shelf if shelf in counts else 'unknown'
        counts[key] += 1
        total += 1
    counts['total'] = total
    return counts
