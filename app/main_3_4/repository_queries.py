"""Async SQLAlchemy query and item-hydration helpers for the 3:4 workbench."""

from __future__ import annotations

import asyncio

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.main_3_4.repository_helpers import (
    contain_candidate_path,
    parse_json_list,
)
from app.main_3_4.repository_serializers import item_to_out
from app.main_3_4.schemas import WorkbenchItemOut
from app.main_3_4.slot_state import (
    evaluate_human_confirm_completeness,
    parse_slot_occupancy,
    select_active_candidates_by_slot,
    select_primary_candidate,
)
from app.main_3_4.state import WorkbenchItemStatus
from app.main_3_4.upload_intake import probe_candidates_meta
from app.models.main_3_4 import Main34Candidate, Main34Item, Main34Writeback


async def find_item(
    db: AsyncSession, store_id: str, item_ref: str
) -> Main34Item:
    row = (
        await db.execute(
            select(Main34Item).where(
                Main34Item.store_id == store_id,
                (Main34Item.id == item_ref) | (Main34Item.item_id == item_ref),
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail='Workbench item not found')
    return row


async def list_candidates(
    db: AsyncSession, workbench_item_id: str
) -> list[Main34Candidate]:
    return list(
        (
            await db.execute(
                select(Main34Candidate)
                .where(Main34Candidate.workbench_item_id == workbench_item_id)
                .order_by(Main34Candidate.created_at.asc())
            )
        ).scalars()
    )


async def active_candidates_for_item(
    db: AsyncSession, workbench_item_id: str
) -> list[Main34Candidate]:
    return select_active_candidates_by_slot(
        await list_candidates(db, workbench_item_id)
    )


async def latest_candidate(
    db: AsyncSession, workbench_item_id: str
) -> Main34Candidate | None:
    return select_primary_candidate(
        await active_candidates_for_item(db, workbench_item_id)
    )


async def approved_candidates_for_item(
    db: AsyncSession, item: Main34Item
) -> list[Main34Candidate]:
    """Return all active human-approved candidates sorted by ``slot_index``."""
    active = await active_candidates_for_item(db, item.id)
    sources = parse_json_list(item.source_images)
    occupancy = parse_slot_occupancy(item.slot_occupancy)
    _, _, approved = evaluate_human_confirm_completeness(
        sources, occupancy, active
    )
    return approved


async def target_candidate(
    db: AsyncSession,
    item: Main34Item,
    candidate_id: str | None,
) -> Main34Candidate:
    if candidate_id:
        candidate = await db.get(Main34Candidate, candidate_id)
        if (
            candidate is None
            or candidate.workbench_item_id != item.id
            or candidate.store_id != item.store_id
        ):
            raise HTTPException(
                status_code=404, detail='Candidate not found for item'
            )
        return candidate
    candidate = await latest_candidate(db, item.id)
    if candidate is None:
        raise HTTPException(
            status_code=404, detail='No candidate image attached for item'
        )
    return candidate


async def latest_writeback(
    db: AsyncSession,
    workbench_item_id: str,
    candidate_id: str | None = None,
) -> Main34Writeback | None:
    stmt = select(Main34Writeback).where(
        Main34Writeback.workbench_item_id == workbench_item_id
    )
    if candidate_id is not None:
        stmt = stmt.where(Main34Writeback.candidate_id == candidate_id)
    return (
        await db.execute(
            stmt.order_by(Main34Writeback.created_at.desc()).limit(1)
        )
    ).scalar_one_or_none()


async def build_counts(db: AsyncSession, store_id: str) -> dict[str, int]:
    rows = (
        await db.execute(
            select(Main34Item.status).where(Main34Item.store_id == store_id)
        )
    ).scalars()
    counts = {st.value: 0 for st in WorkbenchItemStatus}
    total = 0
    for st in rows:
        counts[st] = counts.get(st, 0) + 1
        total += 1
    counts['total'] = total
    return counts


async def hydrate_item(db: AsyncSession, item: Main34Item) -> WorkbenchItemOut:
    return (await hydrate_items(db, [item]))[0]


async def hydrate_items(
    db: AsyncSession, items: list[Main34Item]
) -> list[WorkbenchItemOut]:
    if not items:
        return []
    item_ids = [item.id for item in items]
    cand_rows = list(
        (
            await db.execute(
                select(Main34Candidate)
                .where(Main34Candidate.workbench_item_id.in_(item_ids))
                .order_by(Main34Candidate.created_at.asc())
            )
        ).scalars()
    )
    cands_by_item: dict[str, list[Main34Candidate]] = {}
    for cand in cand_rows:
        cands_by_item.setdefault(cand.workbench_item_id, []).append(cand)
    active_all = [
        c
        for rows in cands_by_item.values()
        for c in select_active_candidates_by_slot(rows)
    ]
    dims_by_id = await asyncio.to_thread(
        probe_candidates_meta, active_all, contain_fn=contain_candidate_path
    )

    wb_rows = (
        await db.execute(
            select(Main34Writeback)
            .where(Main34Writeback.workbench_item_id.in_(item_ids))
            .order_by(Main34Writeback.created_at.desc())
        )
    ).scalars()
    latest_wbs: dict[str, Main34Writeback] = {}
    for wb in wb_rows:
        latest_wbs.setdefault(wb.workbench_item_id, wb)

    return [
        item_to_out(
            item,
            candidates=cands_by_item.get(item.id, []),
            dims_by_id=dims_by_id,
            latest_writeback=latest_wbs.get(item.id),
        )
        for item in items
    ]
