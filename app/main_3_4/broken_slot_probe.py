"""Probe and prune broken (404 / 1x1 placeholder) Qianniu 3:4 slot URLs."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import replace
import json
import logging

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.main_3_4 import repository as repo
from app.main_3_4.scanner import MAX_MAIN_3_4_SLOTS, ScannedWorkbenchItem
from app.main_3_4.slot_state import SlotOccupancy
from app.main_3_4.source_fetcher import (
    UnsafeSourceUrlError,
    validate_source_image_url,
)
from app.main_3_4.state import WorkbenchItemStatus
from app.models.main_3_4 import Main34Item

logger = logging.getLogger(__name__)
_PROBE_TIMEOUT_S = 5.0
_SPACER_GIF_MAX_BYTES = 100


def is_broken_cdn_response(
    status_code: int,
    content_type: str | None,
    content_length: int | None,
) -> bool:
    """Return True when CDN response represents a deleted or 1x1 placeholder."""
    if status_code in (404, 410):
        return True
    ct = (content_type or '').split(';', 1)[0].strip().lower()
    return bool(
        status_code == 200
        and ct == 'image/gif'
        and content_length is not None
        and content_length <= _SPACER_GIF_MAX_BYTES
    )


def _normalize_probe_url(url: str) -> str:
    stripped = (url or '').strip()
    return f'https:{stripped}' if stripped.startswith('//') else stripped


async def check_portrait_url_broken(
    url: str, *, client: httpx.AsyncClient
) -> bool:
    """HEAD *url* safely; return True only when CDN confirms 404/1x1 dead."""
    normalized = _normalize_probe_url(url)
    if not normalized:
        return True
    try:
        validated = await validate_source_image_url(normalized)
    except UnsafeSourceUrlError:
        return False
    try:
        resp = await client.head(
            validated, follow_redirects=True, timeout=_PROBE_TIMEOUT_S
        )
    except (httpx.HTTPError, OSError):
        return False
    raw_len = resp.headers.get('content-length')
    try:
        parsed_len = int(raw_len) if raw_len is not None else None
    except ValueError:
        parsed_len = None
    return is_broken_cdn_response(
        resp.status_code, resp.headers.get('content-type'), parsed_len
    )


async def prune_broken_3_4_slots_in_items(
    items: Sequence[ScannedWorkbenchItem],
    *,
    client: httpx.AsyncClient,
) -> list[ScannedWorkbenchItem]:
    """Verify missing-dimension 3:4 slots and strip CDN-confirmed dead URLs."""
    suspect_urls: dict[str, list[tuple[int, int]]] = {}
    for item_idx, item in enumerate(items):
        for img in item.current_3_4_images:
            if (
                img.url
                and (img.width is None or img.height is None)
                and img.slot_index is not None
            ):
                suspect_urls.setdefault(img.url, []).append(
                    (item_idx, img.slot_index)
                )
    if not suspect_urls:
        return list(items)

    urls = list(suspect_urls)
    results = await asyncio.gather(
        *(check_portrait_url_broken(u, client=client) for u in urls)
    )
    broken_slots_by_item: dict[int, set[int]] = {}
    for url, is_broken in zip(urls, results, strict=True):
        if not is_broken:
            continue
        for item_idx, slot_idx in suspect_urls[url]:
            broken_slots_by_item.setdefault(item_idx, set()).add(slot_idx)
    if not broken_slots_by_item:
        return list(items)

    updated: list[ScannedWorkbenchItem] = []
    for item_idx, item in enumerate(items):
        broken_slots = broken_slots_by_item.get(item_idx)
        if not broken_slots:
            updated.append(item)
            continue
        valid_images = [
            img
            for img in item.current_3_4_images
            if img.slot_index not in broken_slots
        ]
        new_occ = [
            SlotOccupancy(slot_index=occ.slot_index, occupied=False)
            if occ.slot_index in broken_slots
            else occ
            for occ in item.slot_occupancy
        ]
        empty = max(0, MAX_MAIN_3_4_SLOTS - len(valid_images))
        status = (
            WorkbenchItemStatus.MISSING_3_4.value
            if empty
            else WorkbenchItemStatus.DONE.value
        )
        updated.append(
            replace(
                item,
                current_3_4_images=valid_images,
                empty_slot_count=empty,
                status=status,
                slot_occupancy=new_occ,
            )
        )
    return updated


async def repair_store_broken_3_4_items(
    db: AsyncSession,
    store_id: str,
    *,
    client: httpx.AsyncClient | None = None,
) -> list[str]:
    """Repair stored items whose Qianniu 3:4 slots contain 404 dead URLs."""
    rows = list(
        (
            await db.scalars(
                select(Main34Item).where(Main34Item.store_id == store_id)
            )
        ).all()
    )
    candidates: list[tuple[Main34Item, list[dict], set[int]]] = []
    suspect_urls: set[str] = set()
    for row in rows:
        imgs = repo.parse_json_list(row.current_3_4_images)
        missing_urls = [
            (idx + 1, entry)
            for idx, entry in enumerate(imgs)
            if isinstance(entry, dict)
            and isinstance(entry.get('url'), str)
            and entry.get('url', '').strip()
            and (
                not isinstance(entry.get('width'), int)
                or not isinstance(entry.get('height'), int)
            )
        ]
        if missing_urls:
            slots = {
                int(entry.get('slot_index') or fallback_idx)
                for fallback_idx, entry in missing_urls
            }
            for _fallback_idx, entry in missing_urls:
                suspect_urls.add(str(entry['url']).strip())
            candidates.append((row, imgs, slots))
    if not candidates:
        return []

    async def _run_checks(http: httpx.AsyncClient) -> dict[str, bool]:
        urls = list(suspect_urls)
        res = await asyncio.gather(
            *(check_portrait_url_broken(u, client=http) for u in urls)
        )
        return dict(zip(urls, res, strict=True))

    if client is not None:
        broken_map = await _run_checks(client)
    else:
        async with httpx.AsyncClient(trust_env=False) as http:
            broken_map = await _run_checks(http)

    repaired_ids: list[str] = []
    now = repo.now_iso()
    for row, imgs, _slots in candidates:
        broken_slots: set[int] = set()
        kept_imgs: list[dict] = []
        for idx, entry in enumerate(imgs, start=1):
            if not isinstance(entry, dict):
                continue
            slot_idx = int(entry.get('slot_index') or idx)
            url = str(entry.get('url') or '').strip()
            if url and broken_map.get(url):
                broken_slots.add(slot_idx)
            else:
                kept_imgs.append(entry)
        if not broken_slots:
            continue
        occ_raw = repo.parse_json_list(row.slot_occupancy)
        if occ_raw:
            new_occ = []
            for idx, entry in enumerate(occ_raw, start=1):
                if not isinstance(entry, dict):
                    continue
                slot_idx = int(entry.get('slot_index') or idx)
                if slot_idx in broken_slots:
                    new_occ.append({'slot_index': slot_idx, 'occupied': False})
                else:
                    new_occ.append(entry)
            row.slot_occupancy = json.dumps(new_occ, ensure_ascii=False)
        row.current_3_4_images = json.dumps(kept_imgs, ensure_ascii=False)
        if row.status == WorkbenchItemStatus.DONE.value:
            row.status = WorkbenchItemStatus.MISSING_3_4.value
        row.updated_at = now
        repaired_ids.append(row.item_id)

    if repaired_ids:
        await db.commit()
    return repaired_ids
