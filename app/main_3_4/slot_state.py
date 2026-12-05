"""Pure per-slot occupancy, candidate ordering, and status aggregation."""

from __future__ import annotations

from app.main_3_4.ai_orchestration import (
    resolve_candidate_generation_method as resolve_candidate_generation_method,
)
from app.main_3_4.slot_state_candidates import (
    MAX_SLOTS as MAX_SLOTS,
    SlotOccupancy as SlotOccupancy,
    build_reusable_candidates_by_slot as build_reusable_candidates_by_slot,
    can_approve_candidate as can_approve_candidate,
    candidate_ai_verdict as candidate_ai_verdict,
    candidate_human_decision as candidate_human_decision,
    compute_human_review_item_outcome as compute_human_review_item_outcome,
    evaluate_human_confirm_completeness as evaluate_human_confirm_completeness,
    has_human_ai_override as has_human_ai_override,
    is_candidate_human_approved as is_candidate_human_approved,
    parse_slot_occupancy as parse_slot_occupancy,
    parse_td3_slots_from_raw as parse_td3_slots_from_raw,
    reviewable_candidates as reviewable_candidates,
    select_active_candidates_by_slot as select_active_candidates_by_slot,
    select_primary_candidate as select_primary_candidate,
    target_empty_slots_for_generation as target_empty_slots_for_generation,
)
from app.main_3_4.slot_state_planning import (
    infer_implicit_retry_slots as infer_implicit_retry_slots,
    missing_unfilled_slots_for_resume as missing_unfilled_slots_for_resume,
    plan_generation_slots as plan_generation_slots,
    resolve_retry_next_snapshot as resolve_retry_next_snapshot,
    validate_explicit_retry_slots as validate_explicit_retry_slots,
)
from app.main_3_4.slot_state_summary import (
    build_raw_slot_states as build_raw_slot_states,
    format_slot_failures_error as format_slot_failures_error,
    normalize_scan_entry as normalize_scan_entry,
)
from app.main_3_4.slot_utils import (
    candidate_ref_url as candidate_ref_url,
    candidate_target_aspect as candidate_target_aspect,
    effective_slot_index as effective_slot_index,
    extract_borrowed_sources_by_slot as extract_borrowed_sources_by_slot,
    extract_source_url as extract_source_url,
)
from app.main_3_4.state import (
    AIOutcome as AIOutcome,
    HumanDecision as HumanDecision,
    WorkbenchItemStatus as WorkbenchItemStatus,
    aggregate_item_ai_status as aggregate_item_ai_status,
)

__all__ = [
    'AIOutcome',
    'HumanDecision',
    'MAX_SLOTS',
    'SlotOccupancy',
    'WorkbenchItemStatus',
    'aggregate_item_ai_status',
    'build_raw_slot_states',
    'build_reusable_candidates_by_slot',
    'can_approve_candidate',
    'candidate_ai_verdict',
    'candidate_human_decision',
    'candidate_ref_url',
    'candidate_target_aspect',
    'compute_human_review_item_outcome',
    'effective_slot_index',
    'evaluate_human_confirm_completeness',
    'extract_borrowed_sources_by_slot',
    'extract_source_url',
    'format_slot_failures_error',
    'has_human_ai_override',
    'infer_implicit_retry_slots',
    'is_candidate_human_approved',
    'missing_unfilled_slots_for_resume',
    'normalize_scan_entry',
    'parse_slot_occupancy',
    'parse_td3_slots_from_raw',
    'plan_generation_slots',
    'resolve_candidate_generation_method',
    'resolve_retry_next_snapshot',
    'reviewable_candidates',
    'select_active_candidates_by_slot',
    'select_primary_candidate',
    'target_empty_slots_for_generation',
    'validate_explicit_retry_slots',
]
