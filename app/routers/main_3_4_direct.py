"""The interactive writeback entry; automatic callers use the original route."""

from dataclasses import dataclass
import json
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.config import AI_BOT_ROLE, CORS_ORIGINS
from app.database import get_db
from app.main_3_4 import repository as repo
from app.main_3_4.human_direct import (
    DirectWritebackPlan,
    direct_approval_audit,
    preflight_direct_candidates,
    regular_workbench_status,
    select_direct_candidates,
)
from app.main_3_4.item_claims import claim_writeback_item
from app.main_3_4.schemas import (
    DirectWritebackActionResponse,
    DirectWritebackRequestBody,
    ManualFallbackSlotOut,
)
from app.main_3_4.state import (
    HUMAN_DIRECT_SOURCE,
    HumanDecision,
    StateTransitionError,
    WorkbenchItemStatus,
    WritebackStatus,
    approve_human_direct_writeback,
)
from app.main_3_4.wiring import (
    apply_readback_images,
    build_action_response,
    get_writeback_contract,
    monotonic_iso_clock,
    parse_item_slot_occupancy,
    resolve_item_readback_lock,
    serialize_after_snapshot,
)
from app.main_3_4.writeback import (
    AutomaticReuploadForbiddenError,
    ReadbackStatus,
    WritebackContract,
    WritebackOutcome,
    WritebackRequest,
    execute_writeback,
)
from app.main_3_4.writeback_slots import (
    SlotReadbackResult,
    WritebackSlotTarget,
)
from app.models.main_3_4 import Main34Candidate, Main34Item, Main34Writeback
from app.models.user import User
from app.taobao_publish.submit_contract import GateResolution

direct_writeback_router = APIRouter()


def _require_interactive_operator(request: Request, user: User) -> None:
    origin = request.headers.get('origin', '').strip()
    if (
        user.role == AI_BOT_ROLE
        or getattr(request.state, 'auth_via', '') not in ('session', 'no_auth')
        or request.headers.get('sec-fetch-site') == 'cross-site'
        or (
            origin
            and urlsplit(origin).netloc != request.headers.get('host')
            and origin not in CORS_ORIGINS
        )
    ):
        raise HTTPException(
            403, 'Direct writeback requires a human web session'
        )


async def _interactive_operator(
    request: Request, user: User = Depends(get_current_user)
) -> User:
    _require_interactive_operator(request, user)
    return user


@dataclass
class DirectReadback:
    audit: dict[str, Any]
    primary: Main34Candidate
    targets: tuple[WritebackSlotTarget, ...]
    manual_slots: list[ManualFallbackSlotOut]


async def resolve_direct_readback(
    db: AsyncSession,
    wb: Main34Writeback | None,
    *,
    request: Request,
    user: User,
    explicit_target_ids: list[str],
) -> DirectReadback | None:
    audit = direct_approval_audit(wb)
    if wb is None or audit is None:
        return None
    _require_interactive_operator(request, user)
    active = {
        c.candidate_id: c
        for c in await repo.active_candidates_for_item(db, wb.workbench_item_id)
    }
    audited_ids = set(audit['candidate_ids'])
    if (
        wb.status not in ('pending_publish', 'readback_failed', 'done')
        or not audited_ids <= active.keys()
        or not set(explicit_target_ids) <= audited_ids
    ):
        raise HTTPException(
            409, 'Readback requires the direct writeback targets'
        )
    slots = [
        ManualFallbackSlotOut.model_validate(slot)
        for slot in audit['manual_slots']
    ]
    targets = tuple(
        WritebackSlotTarget(
            slot_index=slot.slot_index,
            candidate_id=slot.candidate_id,
            image_path=active[slot.candidate_id].image_path,
            filename=slot.filename,
            source_index=slot.source_index,
            source_image_url=slot.source_image_url,
            target_aspect=slot.target_aspect,
        )
        for slot in slots
    )
    return DirectReadback(audit, active[wb.candidate_id], targets, slots)


def _direct_response(
    item: Main34Item,
    primary: Main34Candidate,
    active: list[Main34Candidate],
    ledger: Main34Writeback,
    contract: WritebackContract,
    plan: DirectWritebackPlan,
    outcome: WritebackOutcome,
) -> DirectWritebackActionResponse:
    response = build_action_response(
        outcome,
        store_id=item.store_id,
        item_id=item.item_id,
        primary_candidate=primary,
        writeback=ledger,
        item_out=repo.item_to_out(
            item, candidates=active, latest_writeback=ledger
        ),
        manual_upload_url=contract.manual_upload_url,
        manual_slots=plan.manual_slots,
    )
    response.archive_url = None
    if response.gate is not None:
        response.gate.archive_url = None
    return DirectWritebackActionResponse(
        **response.model_dump(),
        skipped_slots=plan.skipped_slots,
    )


@dataclass
class _CompletedTargets:
    ids: set[str]
    row: Main34Writeback | None
    per_slot: tuple[SlotReadbackResult, ...]


def _completed_targets(
    rows: list[Main34Writeback],
    selected: set[str],
    item: Main34Item,
) -> _CompletedTargets:
    if item.status != WorkbenchItemStatus.DONE.value:
        return _CompletedTargets(set(), None, ())
    completed: set[str] = set()
    matched: Main34Writeback | None = None
    per_slot: dict[tuple[int, str], SlotReadbackResult] = {}
    for row in reversed(rows):
        if (
            row.status != WritebackStatus.DONE.value
            or row.gate_resolution != GateResolution.RESOLVED.value
        ):
            continue
        after = repo.parse_json_dict(row.after_snapshot) or {}
        row_ids = set(after.get('candidate_ids') or [row.candidate_id])
        repeated = (row_ids & selected) - completed
        if not repeated:
            continue
        matched = matched or row
        completed.update(repeated)
        keys = {
            (entry.get('slot_index'), entry.get('target_aspect', '3:4'))
            for entry in after.get('expected_slots', ())
            if entry.get('candidate_id') in repeated
        }
        for entry in after.get('per_slot', ()):
            key = entry.get('slot_index'), entry.get('target_aspect', '3:4')
            if entry.get('matched') and (key in keys or repeated == row_ids):
                per_slot.setdefault(
                    key, SlotReadbackResult.model_validate(entry)
                )
    return _CompletedTargets(
        completed, matched, tuple(per_slot[key] for key in sorted(per_slot))
    )


def _approve_attempt(
    db: AsyncSession,
    item: Main34Item,
    primary: Main34Candidate,
    audit: dict[str, Any],
    now: str,
) -> Main34Writeback:
    row = Main34Writeback(
        workbench_item_id=item.id,
        store_id=item.store_id,
        item_id=item.item_id,
        candidate_id=primary.candidate_id,
        after_snapshot=json.dumps(audit, ensure_ascii=False),
        status=WritebackStatus.PENDING_WRITEBACK.value,
        created_at=now,
        updated_at=now,
    )
    db.add(row)
    item.status = WorkbenchItemStatus.PENDING_WRITEBACK.value
    item.last_error = None
    item.updated_at = now
    return row


@direct_writeback_router.post(
    '/items/{item_id}/direct-writeback',
    response_model=DirectWritebackActionResponse,
)
async def request_direct_writeback(
    store_id: str,
    body: DirectWritebackRequestBody = Body(
        default_factory=DirectWritebackRequestBody
    ),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(_interactive_operator),
    item: Main34Item = Depends(claim_writeback_item),
    contract: WritebackContract = Depends(get_writeback_contract),
):
    store = await repo.require_taobao_store(db, store_id)
    active = await repo.active_candidates_for_item(db, item.id)
    selected = await select_direct_candidates(db, item, active, body)
    selected_ids = {c.candidate_id for c in selected}
    lock, rows = await resolve_item_readback_lock(
        db, item.id, sorted(selected_ids)
    )
    if item.status == WorkbenchItemStatus.READBACK_FAILED.value or (
        lock.locked and not lock.manual_unlock_confirmed
    ):
        raise HTTPException(
            409,
            {
                'code': 'readback_unlock_required',
                'message': 'Explicit human readback unlock is required.',
            },
        )
    completed = _completed_targets(rows, selected_ids, item)
    plan = await preflight_direct_candidates(
        item,
        selected,
        all_slots=not (body.candidate_id or body.candidate_ids),
        square_supported=contract.channel == 'http',
        completed_ids=completed.ids,
    )
    candidates = {candidate.candidate_id: candidate for candidate in selected}
    if not plan.targets:
        if completed.row is not None:
            primary = candidates[next(iter(sorted(completed.ids)))]
            outcome = WritebackOutcome(
                resolution=GateResolution.RESOLVED,
                item_status=WorkbenchItemStatus.DONE,
                writeback_status=WritebackStatus.DONE,
                readback_status=ReadbackStatus.MATCHED,
                auto_reupload_allowed=False,
                per_slot=completed.per_slot,
            )
            return _direct_response(
                item,
                primary,
                active,
                completed.row,
                contract,
                plan,
                outcome,
            )
        raise HTTPException(
            409,
            {
                'code': 'no_qualified_candidates',
                'message': 'No qualified images to upload.',
                'skipped_slots': [
                    s.model_dump(mode='json') for s in plan.skipped_slots
                ],
            },
        )
    primary = candidates[plan.targets[0].candidate_id]
    target_ids = [target.candidate_id for target in plan.targets]
    try:
        approved = approve_human_direct_writeback(
            repo.snapshot_from_records(item, primary),
            operator=user.id,
            role=user.role,
            source=HUMAN_DIRECT_SOURCE,
            validated_candidate_ids=target_ids,
        )
    except StateTransitionError as exc:
        raise HTTPException(
            409,
            {
                'code': 'direct_writeback_conflict',
                'message': str(exc),
            },
        ) from exc

    now = monotonic_iso_clock(rows[-1].created_at if rows else None)()
    audit = {
        'human_direct': True,
        'operator': user.id,
        'previous_status': regular_workbench_status(
            item,
            rows[-1] if rows else None,
            active,
        ),
        'human_approval': {
            'decision': HumanDecision.APPROVE.value,
            'source': HUMAN_DIRECT_SOURCE,
            'operator': user.id,
            'decided_at': now,
        },
        'candidate_ids': target_ids,
        'skipped_slots': [
            s.model_dump(mode='json') for s in plan.skipped_slots
        ],
        'manual_slots': [s.model_dump(mode='json') for s in plan.manual_slots],
    }
    occupancy, missing = parse_item_slot_occupancy(item)
    request = WritebackRequest(
        store_id=store_id,
        store_name=store.name,
        item_id=item.item_id,
        candidate_id=primary.candidate_id,
        candidate_image_path=plan.targets[0].image_path,
        state=approved,
        automatic=False,
        auto_reupload_allowed=not lock.locked,
        readback_locked=lock.locked,
        manual_unlock_confirmed=lock.manual_unlock_confirmed,
        slot_targets=tuple(plan.targets),
        recorded_slot_occupancy=occupancy,
        recorded_occupancy_missing=missing,
    )
    row = _approve_attempt(db, item, primary, audit, now)
    await db.commit()
    try:
        outcome = await execute_writeback(request, contract)
    except AutomaticReuploadForbiddenError as exc:
        raise HTTPException(
            409,
            {
                'code': 'readback_unlock_required',
                'message': str(exc),
            },
        ) from exc
    except StateTransitionError as exc:
        raise HTTPException(409, str(exc)) from exc

    after = json.loads(
        serialize_after_snapshot(
            outcome,
            manual_slots=plan.manual_slots,
            archive_link='',
            candidate_ids=target_ids,
        )
    )
    row.before_snapshot = (
        outcome.before_snapshot.model_dump_json()
        if outcome.before_snapshot is not None
        else '{}'
    )
    row.after_snapshot = json.dumps({**after, **audit}, ensure_ascii=False)
    row.status = outcome.writeback_status.value
    row.gate_resolution = outcome.resolution.value
    row.gate_code = outcome.gate.code.value if outcome.gate else None
    row.manual_upload_url = (
        outcome.gate.manual_upload_url if outcome.gate else None
    ) or contract.manual_upload_url
    row.expected_url = outcome.expected_url
    row.expected_image_id = outcome.expected_image_id
    row.auto_reupload_allowed = outcome.auto_reupload_allowed
    row.error = item.last_error = outcome.error
    row.updated_at = item.updated_at = monotonic_iso_clock(now)()
    item.status = (
        audit['previous_status']
        if outcome.item_status is WorkbenchItemStatus.PENDING_WRITEBACK
        else outcome.item_status.value
    )
    if (
        outcome.readback_status == ReadbackStatus.MATCHED
        and outcome.after_snapshot is not None
    ):
        apply_readback_images(item, outcome.after_snapshot)
    await db.commit()
    return _direct_response(item, primary, active, row, contract, plan, outcome)
