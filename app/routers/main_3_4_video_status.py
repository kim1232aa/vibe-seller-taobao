"""Enrich completed main-image inventory scans with observed video status."""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.main_3_4.qianniu_material_browser import MaterialReadError
from app.main_3_4.repository import now_iso
from app.main_3_4.schemas import ScanResponse
from app.material_center.qianniu_sync import fetch_material_center_page
from app.models.main_3_4 import Main34Item
from app.models.store import Store

logger = logging.getLogger(__name__)


async def apply_scanned_video_status(
    db: AsyncSession, store: Store, manager: Any, scan: ScanResponse
) -> ScanResponse:
    if not scan.ok or not scan.items or manager is None:
        return scan

    observed_at = now_iso()
    observed: dict[str, str] = {}
    page = 1
    while True:
        try:
            remote = await fetch_material_center_page(store, manager, page=page)
        except (MaterialReadError, ValueError) as exc:
            logger.info(
                'main_3_4 video status scan stopped at page %s: %s',
                page,
                getattr(exc, 'code', 'parse_error'),
            )
            break
        for item in remote.items:
            video = item.qianniu_assets.get('video')
            if video and video.get('observed') is True:
                observed[item.item_id] = (
                    'present' if video['count'] else 'missing'
                )
        if page * remote.page_size >= remote.total:
            break
        page += 1

    if not observed:
        return scan

    changed: dict[str, str] = {}
    for status in ('present', 'missing'):
        item_ids = [
            item_id for item_id, value in observed.items() if value == status
        ]
        for offset in range(0, len(item_ids), 500):
            updated = await db.scalars(
                update(Main34Item)
                .where(
                    Main34Item.store_id == store.id,
                    Main34Item.item_id.in_(item_ids[offset : offset + 500]),
                    Main34Item.last_scanned_at.is_not(None),
                    Main34Item.shelf_status.is_distinct_from('delisted'),
                    Main34Item.updated_at <= observed_at,
                    Main34Item.video_status != status,
                )
                .values(video_status=status, updated_at=observed_at)
                .returning(Main34Item.item_id)
            )
            changed.update(dict.fromkeys(updated, status))
    await db.commit()
    for item in scan.items:
        if item.item_id in changed:
            item.video_status = changed[item.item_id]
            item.updated_at = observed_at
    return scan
