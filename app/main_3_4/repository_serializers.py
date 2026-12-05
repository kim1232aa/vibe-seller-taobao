"""DTO serialization and snapshot mapping helpers for the 3:4 workbench."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from app.main_3_4.repository_helpers import parse_json_dict, parse_json_list
from app.main_3_4.schemas import (
    CandidateOut,
    GateOut,
    SlotStateOut,
    WorkbenchItemOut,
    WritebackActionResponse,
    WritebackOut,
)
from app.main_3_4.slot_state import (
    build_raw_slot_states,
    parse_slot_occupancy,
    select_active_candidates_by_slot,
    select_primary_candidate,
)
from app.main_3_4.state import (
    DEFAULT_MAX_AUTO_RETRIES,
    AIOutcome,
    HumanDecision,
    ItemStateSnapshot,
    WorkbenchItemStatus,
)
from app.main_3_4.upload_intake import build_candidate_out
from app.main_3_4.writeback import (
    DEFAULT_MANUAL_UPLOAD_URL,
    MeasuredSlotImage,
    QianniuItemSnapshot,
    WritebackOutcome,
)
from app.models.main_3_4 import Main34Candidate, Main34Item, Main34Writeback
from app.models.store import Store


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
        video_status=getattr(item, 'video_status', None) or 'unknown',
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
        if (
            ai_outcome is AIOutcome.REJECT
            and human_decision is HumanDecision.APPROVE
            and human_data.get('override_ai_reject') is True
        ):
            ai_outcome = AIOutcome.NEEDS_HUMAN
    return ItemStateSnapshot(
        status=WorkbenchItemStatus(item.status),
        auto_retry_count=item.auto_retry_count,
        ai_outcome=ai_outcome,
        human_decision=human_decision,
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
