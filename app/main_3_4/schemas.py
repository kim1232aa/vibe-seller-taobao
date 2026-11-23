"""Pydantic request and response schemas for the 3:4 workbench API."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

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


class GenerateRequest(BaseModel):
    generation_method: Literal['extend', 'ai'] | None = None
    generation_methods: dict[str, Literal['extend', 'ai']] | None = None
    ai_mode: Literal['crop_recomposite', 'full_image'] | None = None
    ai_modes: dict[str, Literal['crop_recomposite', 'full_image']] | None = None
    ai_model: SafeStr | None = None
    top_band_ratio: float | None = Field(default=None, ge=0.0, lt=0.45)
    bottom_band_ratio: float | None = Field(default=None, ge=0.0, lt=0.45)


class RetryRequest(BaseModel):
    automatic: bool = False
    candidate_ids: list[SafeStr] | None = None
    slot_indices: list[int] | None = None
    generation_method: Literal['extend', 'ai'] | None = None
    generation_methods: dict[str, Literal['extend', 'ai']] | None = None
    ai_mode: Literal['crop_recomposite', 'full_image'] | None = None
    ai_modes: dict[str, Literal['crop_recomposite', 'full_image']] | None = None
    ai_model: SafeStr | None = None
    top_band_ratio: float | None = Field(default=None, ge=0.0, lt=0.45)
    bottom_band_ratio: float | None = Field(default=None, ge=0.0, lt=0.45)


class HumanReviewRequest(BaseModel):
    decision: Literal['approve', 'reject']
    note: SafeStr = ''
    candidate_id: SafeStr | None = None
    candidate_ids: list[SafeStr] | None = None
    checklist: dict[str, bool] | None = None


class WritebackRequestBody(BaseModel):
    candidate_id: SafeStr | None = None
    candidate_ids: list[SafeStr] | None = None
    automatic: bool = False


class ReadbackRequestBody(BaseModel):
    candidate_id: SafeStr | None = None
    candidate_ids: list[SafeStr] | None = None


class ReadbackUnlockRequestBody(BaseModel):
    note: SafeStr = ''


class SlotReadbackOut(BaseModel):
    slot_index: int
    matched: bool
    reason: str | None = None
    expected_url: str | None = None
    expected_image_id: str | None = None
    observed_url: str | None = None
    observed_image_id: str | None = None
    observed_width: int | None = None
    observed_height: int | None = None
    detail: str = ''


class ManualFallbackSlotOut(BaseModel):
    slot_index: int
    candidate_id: str
    filename: str
    source_index: int
    source_image_url: str | None = None
    download_url: str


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
    archive_url: str | None = None
    manual_upload_url: str
    expected_url: str | None = None
    expected_image_id: str | None = None
    auto_reupload_allowed: bool
    error: str | None
    per_slot: list[SlotReadbackOut] = Field(default_factory=list)
    write_mode: str | None = None
    write_mode_detail: str | None = None
    occupancy_note: str | None = None
    manual_slots: list[ManualFallbackSlotOut] = Field(default_factory=list)
    created_at: str
    updated_at: str

    @model_validator(mode='after')
    def _hydrate_from_after_snapshot(self) -> WritebackOut:
        snap = self.after_snapshot
        if not isinstance(snap, dict):
            return self
        if not self.per_slot and isinstance(snap.get('per_slot'), list):
            self.per_slot = [
                SlotReadbackOut.model_validate(entry)
                for entry in snap['per_slot']
                if isinstance(entry, dict)
            ]
        if self.write_mode is None and isinstance(snap.get('write_mode'), str):
            self.write_mode = snap['write_mode']
        if self.write_mode_detail is None and isinstance(
            snap.get('write_mode_detail'), str
        ):
            self.write_mode_detail = snap['write_mode_detail']
        if self.occupancy_note is None and isinstance(
            snap.get('occupancy_note'), str
        ):
            self.occupancy_note = snap['occupancy_note']
        if self.archive_url is None and isinstance(
            snap.get('archive_url'), str
        ):
            self.archive_url = snap['archive_url']
        if not self.manual_slots and isinstance(snap.get('manual_slots'), list):
            self.manual_slots = [
                ManualFallbackSlotOut.model_validate(entry)
                for entry in snap['manual_slots']
                if isinstance(entry, dict)
            ]
        return self


class GateOut(BaseModel):
    code: str
    resolution: str
    detail: str
    download_path: str | None = None
    download_url: str | None = None
    archive_url: str | None = None
    manual_upload_url: str | None = None
    manual_slots: list[ManualFallbackSlotOut] = Field(default_factory=list)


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
    archive_url: str | None = None
    manual_upload_url: str = DEFAULT_MANUAL_UPLOAD_URL
    manual_slots: list[ManualFallbackSlotOut] = Field(default_factory=list)
    per_slot: list[SlotReadbackOut] = Field(default_factory=list)
    write_mode: str | None = None
    write_mode_detail: str | None = None
    occupancy_note: str | None = None
    writeback: WritebackOut | None = None
    item: WorkbenchItemOut


class ReadbackUnlockResponse(BaseModel):
    unlocked: bool
    unlocked_by: str
    unlocked_at: str
    note: str
    readback_locked: bool
    manual_unlock_confirmed: bool
    item: WorkbenchItemOut
