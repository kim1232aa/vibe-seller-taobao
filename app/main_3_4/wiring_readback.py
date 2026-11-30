"""Archive packing and fact-based readback lock helpers.

Split out of ``app.main_3_4.wiring`` to keep that module under the 800-line
ceiling. ``wiring`` re-exports every name here, so ``wiring.<name>`` and
existing ``monkeypatch`` targets keep working.
"""

from __future__ import annotations

from collections.abc import Sequence
import io
from pathlib import Path
import zipfile

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.main_3_4 import repository as repo
from app.main_3_4.slot_utils import candidate_target_aspect
from app.main_3_4.writeback_slots import (
    READBACK_UNLOCK_GATE_CODE,
    ExpectedSlotImage,
    ReadbackLockState,
    WritebackSlotTarget,
    combine_readback_locks,
    evaluate_readback_lock,
    safe_slot_filename,
)
from app.models.main_3_4 import Main34Candidate, Main34Writeback


def resolve_and_pack_archive(
    entries: Sequence[tuple[Main34Candidate, int]],
    item_id: str,
) -> bytes:
    """Resolve contained paths and build a ZIP archive (run via ``to_thread``)."""
    resolved: list[tuple[Path, str]] = []
    for candidate, slot_idx in entries:
        path = repo.resolve_candidate_path(candidate, require_exists=True)
        arcname = safe_slot_filename(
            item_id,
            slot_idx,
            fallback_path=candidate.image_path,
            target_aspect=candidate_target_aspect(candidate),
        )
        resolved.append((path, arcname))

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode='w', compression=zipfile.ZIP_DEFLATED) as zf:
        for file_path, arcname in resolved:
            zf.writestr(arcname, file_path.read_bytes())
    return buf.getvalue()


def _row_touches_candidate(row: Main34Writeback, candidate_id: str) -> bool:
    if row.gate_code == READBACK_UNLOCK_GATE_CODE:
        return True
    if row.candidate_id == candidate_id:
        return True
    after = repo.parse_json_dict(row.after_snapshot) or {}
    batch_ids = after.get('candidate_ids')
    return isinstance(batch_ids, list) and candidate_id in batch_ids


async def resolve_item_readback_lock(
    db: AsyncSession,
    workbench_item_id: str,
    candidate_ids: Sequence[str] = (),
) -> tuple[ReadbackLockState, list[Main34Writeback]]:
    """Compute fact-based readback lock across item and candidate histories.

    Queries all ``Main34Writeback`` rows ordered deterministically by
    ``(created_at, writeback_id)`` and evaluates item-level and each candidate's
    history without ``or`` short-circuiting: if any scope is locked, the item
    is locked.
    """
    rows = list(
        (
            await db.execute(
                select(Main34Writeback)
                .where(Main34Writeback.workbench_item_id == workbench_item_id)
                .order_by(
                    Main34Writeback.created_at.asc(),
                    Main34Writeback.writeback_id.asc(),
                )
            )
        ).scalars()
    )
    states = [evaluate_readback_lock(rows)]
    for cid in candidate_ids:
        cand_rows = [r for r in rows if _row_touches_candidate(r, cid)]
        if cand_rows:
            states.append(evaluate_readback_lock(cand_rows))
    return combine_readback_locks(*states), rows


def extract_expected_slots_from_wb(
    wb: Main34Writeback | None,
    *,
    candidate_id: str | None,
    targets: Sequence[WritebackSlotTarget],
) -> tuple[ExpectedSlotImage, ...]:
    """Restore the full writeback batch, including sibling slots and ratios."""
    if wb is not None and wb.after_snapshot:
        raw_after = repo.parse_json_dict(wb.after_snapshot) or {}
        raw_expected = raw_after.get('expected_slots')
        if isinstance(raw_expected, list) and raw_expected:
            parsed: list[ExpectedSlotImage] = []
            by_id = {target.candidate_id: target for target in targets}
            for entry in raw_expected:
                if isinstance(entry, dict):
                    target = by_id.get(entry.get('candidate_id'))
                    if target is not None and 'target_aspect' not in entry:
                        entry = {**entry, 'target_aspect': target.target_aspect}
                    try:
                        parsed.append(ExpectedSlotImage.model_validate(entry))
                    except ValueError:
                        continue
            batch_ids = {exp.candidate_id for exp in parsed if exp.candidate_id}
            recorded = raw_after.get('candidate_ids')
            recorded_ids = (
                set(x for x in recorded if isinstance(x, str))
                if isinstance(recorded, list)
                else set()
            )
            if parsed and (
                candidate_id is None
                or candidate_id == wb.candidate_id
                or candidate_id in batch_ids | recorded_ids
            ):
                parsed.extend(
                    ExpectedSlotImage(
                        slot_index=t.slot_index,
                        candidate_id=t.candidate_id,
                        local_path=t.image_path,
                        target_aspect=t.target_aspect,
                    )
                    for t in targets
                    if t.candidate_id in recorded_ids - batch_ids
                )
                return tuple(parsed)
    if len(targets) > 1 or any(t.target_aspect == '1:1' for t in targets):
        return tuple(
            ExpectedSlotImage(
                slot_index=t.slot_index,
                candidate_id=t.candidate_id,
                local_path=t.image_path,
                target_aspect=t.target_aspect,
            )
            for t in targets
        )
    return ()


def _is_meaningful_readback_row(row: Main34Writeback) -> bool:
    if row.gate_code == READBACK_UNLOCK_GATE_CODE:
        return False
    if row.status in ('readback_failed', 'pending_publish', 'done'):
        return True
    if row.expected_url or row.expected_image_id:
        return True
    after = repo.parse_json_dict(row.after_snapshot) or {}
    return bool(after.get('expected_slots'))


def select_readback_writeback(
    all_rows: Sequence[Main34Writeback],
    *,
    candidate_ids: Sequence[str],
    explicit_candidate_id: str | None,
) -> Main34Writeback | None:
    """Pick the active writeback context for ``POST /readback`` without ``or`` gaps."""
    desc = list(reversed(all_rows))
    if not desc:
        return None
    if explicit_candidate_id:
        cand_rows = [
            r for r in desc if _row_touches_candidate(r, explicit_candidate_id)
        ]
        for row in cand_rows:
            if _is_meaningful_readback_row(row):
                return row
    for row in desc:
        if _is_meaningful_readback_row(row):
            return row
    for row in desc:
        if row.gate_code != READBACK_UNLOCK_GATE_CODE:
            return row
    return desc[0]
