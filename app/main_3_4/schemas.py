"""Pydantic request and response schemas for the 3:4 workbench API."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from app.main_3_4.review import (
    AIReviewResult,
    DeterministicCheckResult,
    VisionCheckItem,
    VisionReviewOutcome,
)
from app.main_3_4.writeback import DEFAULT_MANUAL_UPLOAD_URL
from app.text_utils import SafeStr


class ScanItemInput(BaseModel):
    item_id: SafeStr = Field(min_length=1)
    title: SafeStr = ''
    source_images: list[Any] = Field(default_factory=list)
    current_3_4_images: list[Any] = Field(default_factory=list)
    slot_occupancy: list[dict[str, Any]] | None = None


class ScanRequest(BaseModel):
    items: list[ScanItemInput] = Field(default_factory=list)


class AttachCandidateRequest(BaseModel):
    image_path: SafeStr = Field(min_length=1)
    slot_index: int | None = Field(default=None, ge=1, le=5)
    task_id: SafeStr | None = None
    prompt_version: SafeStr = 'v1'
    model: SafeStr = ''
    reference_images: list[SafeStr] = Field(default_factory=list)
    automatic: bool = False


class AIReviewRequest(BaseModel):
    candidate_id: SafeStr | None = None
    auto_retry: bool = False


class RetryRequest(BaseModel):
    automatic: bool = False
    candidate_ids: list[SafeStr] | None = None
    slot_indices: list[int] | None = None


class HumanReviewRequest(BaseModel):
    decision: Literal['approve', 'reject']
    note: SafeStr = ''
    candidate_id: SafeStr | None = None
    candidate_ids: list[SafeStr] | None = None
    checklist: dict[str, bool] | None = None


class WritebackRequestBody(BaseModel):
    candidate_id: SafeStr | None = None
    automatic: bool = False


class ReadbackRequestBody(BaseModel):
    candidate_id: SafeStr | None = None


class CandidateOut(BaseModel):
    candidate_id: str
    item_id: str
    slot_index: int | None = None
    task_id: str | None
    image_path: str
    prompt_version: str
    model: str
    generation_method: str | None = None
    generation_note: str | None = None
    risk: str | None = None
    retry_count: int = 0
    reference_images: list[Any]
    ai_review: dict[str, Any] | None
    human_review: dict[str, Any] | None
    download_url: str
    created_at: str


class SlotStateOut(BaseModel):
    slot_index: int
    qianniu_image_url: str | None = None
    candidate: CandidateOut | None = None
    state: Literal['filled_on_qianniu', 'candidate', 'empty', 'no_source']
    source_image_url: str | None = None
    retry_count: int = 0


class WritebackOut(BaseModel):
    writeback_id: str
    candidate_id: str
    before_snapshot: dict[str, Any]
    after_snapshot: dict[str, Any]
    status: str
    gate_resolution: str | None = None
    gate_code: str | None = None
    download_url: str
    manual_upload_url: str
    expected_url: str | None = None
    expected_image_id: str | None = None
    auto_reupload_allowed: bool
    error: str | None
    created_at: str
    updated_at: str


class GateOut(BaseModel):
    code: str
    resolution: str
    detail: str
    download_path: str | None = None
    download_url: str | None = None
    manual_upload_url: str | None = None


class WorkbenchItemOut(BaseModel):
    id: str
    store_id: str
    item_id: str
    title: str
    source_images: list[Any]
    current_3_4_images: list[Any]
    slot_occupancy_known: bool = False
    status: str
    auto_retry_count: int
    max_auto_retries: int
    last_error: str | None
    last_scanned_at: str | None
    created_at: str
    updated_at: str
    latest_candidate: CandidateOut | None = None
    candidates: list[CandidateOut] = Field(default_factory=list)
    slot_states: list[SlotStateOut] = Field(default_factory=list)
    latest_writeback: WritebackOut | None = None


class WorkbenchListResponse(BaseModel):
    store_id: str
    supported: bool
    platforms: list[str]
    last_scanned_at: str | None
    counts: dict[str, int]
    items: list[WorkbenchItemOut]


class ScanResponse(BaseModel):
    ok: bool
    store_id: str
    scanned_count: int
    gate_resolution: str
    detail: str | None = None
    last_scanned_at: str | None = None
    counts: dict[str, int]
    items: list[WorkbenchItemOut]


class SlotAIReviewOut(BaseModel):
    slot_index: int | None = None
    candidate_id: str
    verdict: str
    reasons: list[str] = Field(default_factory=list)
    checks: list[VisionCheckItem] = Field(default_factory=list)
    deterministic: DeterministicCheckResult | None = None
    vision: VisionReviewOutcome | None = None


class AIReviewResponse(BaseModel):
    item: WorkbenchItemOut
    candidate: CandidateOut
    review: AIReviewResult
    reviews: list[SlotAIReviewOut] = Field(default_factory=list)
    auto_retry_eligible: bool
    auto_retried: bool
    parked: bool


class WritebackPlanSlotOut(BaseModel):
    slot_index: int | None = None
    candidate_id: str
    image_path: str
    filename: str
    download_url: str
    source_index: int | None = None
    source_image_url: str | None = None


class WritebackPlanResponse(BaseModel):
    store_id: str
    item_id: str
    status: str
    ready: bool
    missing_slots: list[int] = Field(default_factory=list)
    slots: list[WritebackPlanSlotOut] = Field(default_factory=list)


class WritebackActionResponse(BaseModel):
    gate_resolution: str
    readback_status: str
    auto_reupload_allowed: bool
    gate: GateOut | None = None
    download_path: str | None = None
    download_url: str | None = None
    manual_upload_url: str = DEFAULT_MANUAL_UPLOAD_URL
    writeback: WritebackOut | None = None
    item: WorkbenchItemOut
