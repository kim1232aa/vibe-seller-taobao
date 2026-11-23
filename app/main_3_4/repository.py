"""Persistence mapping and store-platform guards for the 3:4 workbench."""

from __future__ import annotations

from datetime import UTC, datetime
import json
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import VIBE_SELLER_DIR
from app.main_3_4.schemas import (
    CandidateOut,
    GateOut,
    WorkbenchItemOut,
    WritebackActionResponse,
    WritebackOut,
)
from app.main_3_4.state import (
    DEFAULT_MAX_AUTO_RETRIES,
    AIOutcome,
    HumanDecision,
    ItemStateSnapshot,
    WorkbenchItemStatus,
)
from app.main_3_4.writeback import WritebackOutcome
from app.models.main_3_4 import (
    Main34Candidate,
    Main34Item,
    Main34Writeback,
)
from app.models.store import Store
from app.taobao_publish.models import (
    DEFAULT_ASPECT_TOLERANCE,
    ImageAspect,
    image_aspect,
)

SUPPORTED_PLATFORMS = frozenset({'taobao', 'tmall'})


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


def parse_json_list(raw: str | None) -> list[Any]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        return []
    return parsed if isinstance(parsed, list) else []


def parse_json_dict(raw: str | None) -> dict[str, Any] | None:
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def store_platforms(store: Store) -> list[str]:
    """Resolve normalized platforms matching ``app/routers/stores.py``."""
    try:
        pc = (
            json.loads(store.platform_countries)
            if store.platform_countries
            else {}
        )
    except (ValueError, TypeError):
        pc = {}
    if isinstance(pc, dict) and pc:
        raw = list(pc.keys())
    else:
        try:
            parsed = json.loads(store.platforms) if store.platforms else []
        except (ValueError, TypeError):
            parsed = []
        raw = parsed if isinstance(parsed, list) else []
    return [str(p).strip().lower() for p in raw if str(p).strip()]


def is_supported_store(store: Store) -> bool:
    """True only when the store targets Taobao or Tmall."""
    return bool(SUPPORTED_PLATFORMS & set(store_platforms(store)))


async def require_store(db: AsyncSession, store_id: str) -> Store:
    store = await db.get(Store, store_id)
    if store is None:
        raise HTTPException(status_code=404, detail='Store not found')
    return store


async def require_taobao_store(db: AsyncSession, store_id: str) -> Store:
    store = await require_store(db, store_id)
    if not is_supported_store(store):
        raise HTTPException(
            status_code=400,
            detail=(
                '3:4 main-image workbench is only supported for taobao or '
                'tmall stores'
            ),
        )
    return store


def candidate_to_out(store_id: str, candidate: Main34Candidate) -> CandidateOut:
    return CandidateOut(
        candidate_id=candidate.candidate_id,
        item_id=candidate.item_id,
        task_id=candidate.task_id,
        image_path=candidate.image_path,
        prompt_version=candidate.prompt_version,
        model=candidate.model,
        reference_images=parse_json_list(candidate.reference_images),
        ai_review=parse_json_dict(candidate.ai_review),
        human_review=parse_json_dict(candidate.human_review),
        download_url=(
            f'/api/stores/{store_id}/main-3-4/candidates/'
            f'{candidate.candidate_id}/download'
        ),
        created_at=candidate.created_at,
    )


def writeback_to_out(writeback: Main34Writeback) -> WritebackOut:
    return WritebackOut(
        writeback_id=writeback.writeback_id,
        candidate_id=writeback.candidate_id,
        before_snapshot=parse_json_dict(writeback.before_snapshot) or {},
        after_snapshot=parse_json_dict(writeback.after_snapshot) or {},
        status=writeback.status,
        auto_reupload_allowed=writeback.auto_reupload_allowed,
        error=writeback.error,
        created_at=writeback.created_at,
        updated_at=writeback.updated_at,
    )


def item_to_out(
    item: Main34Item,
    *,
    latest_candidate: Main34Candidate | None = None,
    latest_writeback: Main34Writeback | None = None,
) -> WorkbenchItemOut:
    return WorkbenchItemOut(
        id=item.id,
        store_id=item.store_id,
        item_id=item.item_id,
        title=item.title,
        source_images=parse_json_list(item.source_images),
        current_3_4_images=parse_json_list(item.current_3_4_images),
        status=item.status,
        auto_retry_count=item.auto_retry_count,
        max_auto_retries=DEFAULT_MAX_AUTO_RETRIES,
        last_error=item.last_error,
        last_scanned_at=item.last_scanned_at,
        created_at=item.created_at,
        updated_at=item.updated_at,
        latest_candidate=(
            candidate_to_out(item.store_id, latest_candidate)
            if latest_candidate is not None
            else None
        ),
        latest_writeback=(
            writeback_to_out(latest_writeback)
            if latest_writeback is not None
            else None
        ),
    )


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


async def latest_candidate(
    db: AsyncSession, workbench_item_id: str
) -> Main34Candidate | None:
    return (
        await db.execute(
            select(Main34Candidate)
            .where(Main34Candidate.workbench_item_id == workbench_item_id)
            .order_by(Main34Candidate.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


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


async def hydrate_items(
    db: AsyncSession, items: list[Main34Item]
) -> list[WorkbenchItemOut]:
    if not items:
        return []
    item_ids = [item.id for item in items]
    cand_rows = (
        await db.execute(
            select(Main34Candidate)
            .where(Main34Candidate.workbench_item_id.in_(item_ids))
            .order_by(Main34Candidate.created_at.desc())
        )
    ).scalars()
    latest_cands: dict[str, Main34Candidate] = {}
    for cand in cand_rows:
        latest_cands.setdefault(cand.workbench_item_id, cand)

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
            latest_candidate=latest_cands.get(item.id),
            latest_writeback=latest_wbs.get(item.id),
        )
        for item in items
    ]


def snapshot_from_records(
    item: Main34Item,
    candidate: Main34Candidate | None,
) -> ItemStateSnapshot:
    ai_outcome: AIOutcome | None = None
    human_decision: HumanDecision | None = None
    if candidate is not None:
        ai_data = parse_json_dict(candidate.ai_review) or {}
        verdict = ai_data.get('verdict')
        if verdict in (
            AIOutcome.PASS.value,
            AIOutcome.REJECT.value,
            AIOutcome.NEEDS_HUMAN.value,
        ):
            ai_outcome = AIOutcome(verdict)
        human_data = parse_json_dict(candidate.human_review) or {}
        decision = human_data.get('decision')
        if decision in (
            HumanDecision.APPROVE.value,
            HumanDecision.REJECT.value,
        ):
            human_decision = HumanDecision(decision)
    return ItemStateSnapshot(
        status=WorkbenchItemStatus(item.status),
        auto_retry_count=item.auto_retry_count,
        ai_outcome=ai_outcome,
        human_decision=human_decision,
    )


def has_valid_3_4_image(entries: list[Any]) -> bool:
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        url = (
            entry.get('url')
            or entry.get('src')
            or entry.get('picture_path')
            or ''
        )
        width = entry.get('width')
        height = entry.get('height')
        if not isinstance(url, str) or not url.strip():
            continue
        if not isinstance(width, int) or not isinstance(height, int):
            continue
        if width <= 0 or height <= 0:
            continue
        if (
            image_aspect(width, height, DEFAULT_ASPECT_TOLERANCE)
            == ImageAspect.PORTRAIT
        ):
            return True
    return False


def resolve_candidate_path(candidate: Main34Candidate) -> Path:
    raw = candidate.image_path.strip()
    candidate_path = Path(raw)
    if candidate_path.is_absolute():
        return candidate_path
    if '..' in candidate_path.parts:
        raise HTTPException(
            status_code=400, detail='Invalid relative candidate image path'
        )
    if candidate.task_id:
        task_rel = (
            VIBE_SELLER_DIR / 'tasks' / candidate.task_id / candidate_path
        )
        if task_rel.is_file():
            return task_rel
    home_rel = VIBE_SELLER_DIR / candidate_path
    if home_rel.is_file():
        return home_rel
    return candidate_path


def writeback_action_response(
    outcome: WritebackOutcome,
    *,
    store_id: str,
    candidate: Main34Candidate,
    writeback: Main34Writeback | None,
    item_out: WorkbenchItemOut,
    manual_upload_url: str,
) -> WritebackActionResponse:
    download_url = (
        f'/api/stores/{store_id}/main-3-4/candidates/'
        f'{candidate.candidate_id}/download'
    )
    gate_out = (
        GateOut(
            code=outcome.gate.code.value,
            resolution=outcome.gate.resolution.value,
            detail=outcome.gate.detail,
            download_path=outcome.gate.download_path,
            download_url=download_url,
            manual_upload_url=outcome.gate.manual_upload_url,
        )
        if outcome.gate is not None
        else None
    )
    return WritebackActionResponse(
        gate_resolution=outcome.resolution.value,
        readback_status=outcome.readback_status.value,
        auto_reupload_allowed=outcome.auto_reupload_allowed,
        gate=gate_out,
        download_path=candidate.image_path,
        download_url=download_url,
        manual_upload_url=manual_upload_url,
        writeback=(
            writeback_to_out(writeback) if writeback is not None else None
        ),
        item=item_out,
    )
