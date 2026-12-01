"""Persistence mapping and store-platform guards for the 3:4 workbench."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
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
    SlotStateOut,
    WorkbenchItemOut,
    WritebackActionResponse,
    WritebackOut,
    WritebackPlanResponse,
    WritebackPlanSlotOut,
)
from app.main_3_4.slot_state import (
    build_raw_slot_states,
    evaluate_human_confirm_completeness,
    parse_slot_occupancy,
    select_active_candidates_by_slot,
    select_primary_candidate,
)
from app.main_3_4.slot_utils import (
    candidate_target_aspect,
    effective_slot_index,
    extract_source_url,
    resolve_candidate_source_index,
)
from app.main_3_4.state import (
    DEFAULT_MAX_AUTO_RETRIES,
    AIOutcome,
    HumanDecision,
    ItemStateSnapshot,
    WorkbenchItemStatus,
    aggregate_item_ai_status as aggregate_item_ai_status,
)
from app.main_3_4.upload_intake import (
    build_candidate_out,
    probe_candidates_meta,
)
from app.main_3_4.writeback import (
    DEFAULT_MANUAL_UPLOAD_URL,
    MeasuredSlotImage,
    QianniuItemSnapshot,
    WritebackOutcome,
)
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
VALID_SHELF_STATUSES = frozenset({'on_sale', 'in_stock', 'delisted'})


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


def candidate_to_out(
    store_id: str,
    candidate: Main34Candidate,
    **kwargs: Any,
) -> CandidateOut:
    return build_candidate_out(
        store_id,
        candidate,
        parse_list_fn=parse_json_list,
        parse_dict_fn=parse_json_dict,
        **kwargs,
    )


def writeback_to_out(writeback: Main34Writeback) -> WritebackOut:
    download_url = (
        f'/api/stores/{writeback.store_id}/main-3-4/candidates/'
        f'{writeback.candidate_id}/download'
    )
    return WritebackOut(
        writeback_id=writeback.writeback_id,
        candidate_id=writeback.candidate_id,
        before_snapshot=parse_json_dict(writeback.before_snapshot) or {},
        after_snapshot=parse_json_dict(writeback.after_snapshot) or {},
        status=writeback.status,
        gate_resolution=writeback.gate_resolution,
        gate_code=writeback.gate_code,
        download_url=download_url,
        manual_upload_url=(
            writeback.manual_upload_url or DEFAULT_MANUAL_UPLOAD_URL
        ),
        expected_url=writeback.expected_url,
        expected_image_id=writeback.expected_image_id,
        auto_reupload_allowed=writeback.auto_reupload_allowed,
        error=writeback.error,
        created_at=writeback.created_at,
        updated_at=writeback.updated_at,
    )


def item_to_out(
    item: Main34Item,
    *,
    latest_candidate: Main34Candidate | None = None,
    candidates: Sequence[Main34Candidate] | None = None,
    dims_by_id: dict[str, tuple[int | None, int | None, int | None]]
    | None = None,
    latest_writeback: Main34Writeback | None = None,
) -> WorkbenchItemOut:
    sources = parse_json_list(item.source_images)
    cur_3_4 = parse_json_list(item.current_3_4_images)
    occupancy = parse_slot_occupancy(item.slot_occupancy)

    if candidates is not None:
        active = select_active_candidates_by_slot(candidates)
        primary = select_primary_candidate(active)
    elif latest_candidate is not None:
        active = [latest_candidate]
        primary = latest_candidate
    else:
        active = []
        primary = None

    dims_map = dims_by_id or {}

    def _to_out(cand: Main34Candidate) -> CandidateOut:
        return candidate_to_out(
            item.store_id, cand, dims=dims_map.get(cand.candidate_id)
        )

    raw_slots = build_raw_slot_states(sources, occupancy, cur_3_4, active)
    slot_states = [
        SlotStateOut(
            slot_index=entry['slot_index'],
            qianniu_image_url=entry['qianniu_image_url'],
            candidate=(
                _to_out(entry['candidate'])
                if entry['candidate'] is not None
                else None
            ),
            square_candidate=(
                _to_out(entry['square_candidate'])
                if entry.get('square_candidate') is not None
                else None
            ),
            state=entry['state'],
            source_image_url=entry['source_image_url'],
            retry_count=entry['retry_count'],
        )
        for entry in raw_slots
    ]

    return WorkbenchItemOut(
        id=item.id,
        store_id=item.store_id,
        item_id=item.item_id,
        title=item.title,
        source_images=sources,
        current_3_4_images=cur_3_4,
        slot_occupancy_known=occupancy is not None,
        shelf_status=getattr(item, 'shelf_status', None),
        status=item.status,
        auto_retry_count=item.auto_retry_count,
        max_auto_retries=DEFAULT_MAX_AUTO_RETRIES,
        last_error=item.last_error,
        last_scanned_at=item.last_scanned_at,
        created_at=item.created_at,
        updated_at=item.updated_at,
        latest_candidate=_to_out(primary) if primary is not None else None,
        candidates=[_to_out(c) for c in active],
        slot_states=slot_states,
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


def build_writeback_plan(
    item: Main34Item,
    all_candidates: Sequence[Main34Candidate],
) -> WritebackPlanResponse:
    """Build the ordered per-slot writeback plan from confirmed candidates."""
    sources = parse_json_list(item.source_images)
    occupancy = parse_slot_occupancy(item.slot_occupancy)
    active = select_active_candidates_by_slot(all_candidates)
    all_confirmed, missing_slots, approved = (
        evaluate_human_confirm_completeness(sources, occupancy, active)
    )
    plan_slots: list[WritebackPlanSlotOut] = []
    file_missing: list[int] = []
    for cand in approved:
        slot = effective_slot_index(cand)
        try:
            resolve_candidate_path(cand, require_exists=True)
        except HTTPException:
            # Approved on paper but the image file is gone from disk —
            # the slot is not writable until a fresh candidate exists.
            if slot is not None:
                file_missing.append(slot)
            continue
        refs = parse_json_list(cand.reference_images)
        src_url = extract_source_url(refs[0]) if refs else None
        if src_url is None and slot is not None and slot <= len(sources):
            src_url = extract_source_url(sources[slot - 1])
        plan_slots.append(
            WritebackPlanSlotOut(
                slot_index=slot,
                candidate_id=cand.candidate_id,
                image_path=cand.image_path,
                filename=Path(cand.image_path.replace('\\', '/')).name,
                download_url=(
                    f'/api/stores/{item.store_id}/main-3-4/candidates/'
                    f'{cand.candidate_id}/download'
                ),
                source_index=resolve_candidate_source_index(cand, sources),
                source_image_url=src_url,
                target_aspect=candidate_target_aspect(cand),
            )
        )
    return WritebackPlanResponse(
        store_id=item.store_id,
        item_id=item.item_id,
        status=item.status,
        ready=all_confirmed and not file_missing and bool(plan_slots),
        missing_slots=sorted({*missing_slots, *file_missing}),
        slots=plan_slots,
    )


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


def count_valid_3_4_images(entries: list[Any]) -> int:
    """Count entries with a URL and verified portrait dimensions."""
    count = 0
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
            count += 1
    return count


_SKIP_NAMES = frozenset({'.claude', '.mcp.json', 'CLAUDE.md'})
_AUTHORIZED_SUBDIRS = ('tasks', 'stores', 'main_3_4')


def _has_forbidden_segment(parts: tuple[str, ...]) -> bool:
    return any(
        not part or part == '..' or part.startswith('.') or part in _SKIP_NAMES
        for part in parts
    )


def _has_symlink_inside(root: Path, rel_parts: tuple[str, ...]) -> bool:
    for idx in range(1, len(rel_parts) + 1):
        if (root / Path(*rel_parts[:idx])).is_symlink():
            return True
    return False


def _authorized_roots(task_id: str | None) -> list[tuple[Path, Path]]:
    tasks_unres = VIBE_SELLER_DIR / 'tasks'
    tasks_res = tasks_unres.resolve()
    if task_id and task_id.strip():
        tid = task_id.strip()
        if (
            '/' in tid
            or '\\' in tid
            or '..' in tid
            or tid.startswith('.')
            or tid in _SKIP_NAMES
        ):
            raise HTTPException(status_code=400, detail='Invalid task id')
        unres = tasks_unres / tid
        if unres.is_symlink():
            raise HTTPException(status_code=400, detail='Invalid task id')
        res = unres.resolve()
        if not res.is_relative_to(tasks_res) or res == tasks_res:
            raise HTTPException(status_code=400, detail='Invalid task id')
        return [(unres, res)]
    roots: list[tuple[Path, Path]] = []
    for sub in _AUTHORIZED_SUBDIRS:
        unres = VIBE_SELLER_DIR / sub
        if not unres.is_symlink():
            roots.append((unres, unres.resolve()))
    return roots


def contain_candidate_path(
    raw: str,
    *,
    task_id: str | None = None,
    require_exists: bool = False,
) -> Path:
    """Resolve *raw* strictly within authorized workspace directories.

    Mirrors ``app.routers.tasks_files`` (``_safe_task_file`` /
    ``_contained_result_file``): rejects traversal, dotfiles, symlinks,
    and paths outside ``tasks/``, ``stores/``, or ``main_3_4/``.
    """
    if not (
        isinstance(raw, str)
        and 0 < len(raw.strip()) <= 512
        and '\n' not in raw
        and '\x00' not in raw
    ):
        raise HTTPException(
            status_code=400, detail='Invalid candidate image path'
        )
    probe = raw.strip()
    if len(probe) >= 2 and probe[0] == probe[-1] and probe[0] in ('"', "'"):
        probe = probe[1:-1].strip()
    if not probe or '..' in Path(probe).parts:
        raise HTTPException(
            status_code=400, detail='Path traversal is not allowed'
        )
    roots = _authorized_roots(task_id)
    if not roots:
        raise HTTPException(
            status_code=400, detail='No authorized candidate image root'
        )

    cand_input = Path(probe)
    target: Path | None = None
    if cand_input.is_absolute():
        if cand_input.is_symlink():
            raise HTTPException(
                status_code=400,
                detail='Symlinks are not allowed in candidate image paths',
            )
        try:
            resolved = cand_input.resolve()
        except OSError as exc:
            raise HTTPException(
                status_code=400, detail='Invalid candidate image path'
            ) from exc
        for unres_root, res_root in roots:
            if resolved.is_relative_to(res_root) and resolved != res_root:
                rel_res = resolved.relative_to(res_root).parts
                if _has_forbidden_segment(rel_res):
                    raise HTTPException(
                        status_code=400, detail='Invalid candidate image path'
                    )
                if cand_input.is_relative_to(
                    unres_root
                ) and _has_symlink_inside(
                    unres_root, cand_input.relative_to(unres_root).parts
                ):
                    raise HTTPException(
                        status_code=400,
                        detail=(
                            'Symlinks are not allowed in candidate image paths'
                        ),
                    )
                if cand_input.is_relative_to(res_root) and _has_symlink_inside(
                    res_root, cand_input.relative_to(res_root).parts
                ):
                    raise HTTPException(
                        status_code=400,
                        detail=(
                            'Symlinks are not allowed in candidate image paths'
                        ),
                    )
                target = resolved
                break
        if target is None:
            raise HTTPException(
                status_code=400,
                detail=(
                    'Candidate image path must stay inside an authorized '
                    'workspace directory'
                ),
            )
    else:
        rel = probe[2:] if probe.startswith('./') else probe
        rel_path = Path(rel)
        if not rel_path.parts or _has_forbidden_segment(rel_path.parts):
            raise HTTPException(
                status_code=400, detail='Invalid relative candidate image path'
            )
        chosen = roots[-1]
        if len(roots) > 1:
            for root_pair in roots:
                probe_path = root_pair[0] / rel_path
                if (
                    probe_path.is_symlink()
                    or probe_path.exists()
                    or (root_pair[0] / rel_path.parts[0]).exists()
                ):
                    chosen = root_pair
                    break
        unres_root, res_root = chosen
        if _has_symlink_inside(unres_root, rel_path.parts):
            raise HTTPException(
                status_code=400,
                detail='Symlinks are not allowed in candidate image paths',
            )
        try:
            resolved = (unres_root / rel_path).resolve()
        except OSError as exc:
            raise HTTPException(
                status_code=400, detail='Invalid candidate image path'
            ) from exc
        if not resolved.is_relative_to(res_root) or resolved == res_root:
            raise HTTPException(
                status_code=400, detail='Invalid candidate image path'
            )
        if _has_forbidden_segment(resolved.relative_to(res_root).parts):
            raise HTTPException(
                status_code=400, detail='Invalid candidate image path'
            )
        target = resolved

    if require_exists and not target.is_file():
        raise HTTPException(
            status_code=404, detail='Candidate image file not found'
        )
    return target


def resolve_candidate_path(
    candidate: Main34Candidate,
    *,
    require_exists: bool = False,
) -> Path:
    """Resolve an attached candidate path within authorized workspace roots."""
    return contain_candidate_path(
        candidate.image_path,
        task_id=candidate.task_id,
        require_exists=require_exists,
    )


def baseline_before_snapshot(
    store: Store,
    item: Main34Item,
    writeback: Main34Writeback | None,
) -> QianniuItemSnapshot:
    """Return stored writeback pre-snapshot or item's scanned 3:4 baseline."""
    if writeback is not None and writeback.before_snapshot:
        raw = parse_json_dict(writeback.before_snapshot) or {}
        if any(k in raw for k in ('item_id', 'images_3_4', 'empty_slot_count')):
            try:
                return QianniuItemSnapshot.model_validate(raw)
            except ValueError:
                pass
    scanned_images: list[MeasuredSlotImage] = []
    for entry in parse_json_list(item.current_3_4_images):
        if not isinstance(entry, dict):
            continue
        url = entry.get('url') or entry.get('src') or entry.get('picture_path')
        if not isinstance(url, str) or not url.strip():
            continue
        scanned_images.append(
            MeasuredSlotImage(
                url=url,
                width=(
                    entry.get('width')
                    if isinstance(entry.get('width'), int)
                    else None
                ),
                height=(
                    entry.get('height')
                    if isinstance(entry.get('height'), int)
                    else None
                ),
                image_id=(
                    entry.get('image_id')
                    if isinstance(entry.get('image_id'), str)
                    else None
                ),
            )
        )
    return QianniuItemSnapshot(
        store_name=store.name,
        item_id=item.item_id,
        title=item.title,
        images_3_4=tuple(scanned_images),
    )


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
