"""Persistence mapping and store-platform guards for the 3:4 workbench."""

from __future__ import annotations

from app.config import VIBE_SELLER_DIR as VIBE_SELLER_DIR
from app.main_3_4.repository_helpers import (
    SUPPORTED_PLATFORMS as SUPPORTED_PLATFORMS,
    VALID_SHELF_STATUSES as VALID_SHELF_STATUSES,
    build_writeback_plan as build_writeback_plan,
    contain_candidate_path as contain_candidate_path,
    count_valid_3_4_images as count_valid_3_4_images,
    is_supported_store as is_supported_store,
    now_iso as now_iso,
    parse_json_dict as parse_json_dict,
    parse_json_list as parse_json_list,
    require_store as require_store,
    require_taobao_store as require_taobao_store,
    resolve_candidate_path as resolve_candidate_path,
    store_platforms as store_platforms,
)
from app.main_3_4.repository_queries import (
    active_candidates_for_item as active_candidates_for_item,
    approved_candidates_for_item as approved_candidates_for_item,
    build_counts as build_counts,
    find_item as find_item,
    hydrate_item as hydrate_item,
    hydrate_items as hydrate_items,
    latest_candidate as latest_candidate,
    latest_writeback as latest_writeback,
    list_candidates as list_candidates,
    target_candidate as target_candidate,
)
from app.main_3_4.repository_serializers import (
    baseline_before_snapshot as baseline_before_snapshot,
    candidate_to_out as candidate_to_out,
    item_to_out as item_to_out,
    snapshot_from_records as snapshot_from_records,
    writeback_action_response as writeback_action_response,
    writeback_to_out as writeback_to_out,
)
from app.main_3_4.state import (
    aggregate_item_ai_status as aggregate_item_ai_status,
)

__all__ = [
    'SUPPORTED_PLATFORMS',
    'VALID_SHELF_STATUSES',
    'VIBE_SELLER_DIR',
    'active_candidates_for_item',
    'aggregate_item_ai_status',
    'approved_candidates_for_item',
    'baseline_before_snapshot',
    'build_counts',
    'build_writeback_plan',
    'candidate_to_out',
    'contain_candidate_path',
    'count_valid_3_4_images',
    'find_item',
    'hydrate_item',
    'hydrate_items',
    'is_supported_store',
    'item_to_out',
    'latest_candidate',
    'latest_writeback',
    'list_candidates',
    'now_iso',
    'parse_json_dict',
    'parse_json_list',
    'require_store',
    'require_taobao_store',
    'resolve_candidate_path',
    'snapshot_from_records',
    'store_platforms',
    'target_candidate',
    'writeback_action_response',
    'writeback_to_out',
]
