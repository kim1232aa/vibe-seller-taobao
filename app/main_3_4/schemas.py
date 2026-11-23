"""Pydantic request and response schemas for the 3:4 workbench API."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from app.main_3_4.review import AIReviewResult
from app.main_3_4.writeback import DEFAULT_MANUAL_UPLOAD_URL
from app.text_utils import SafeStr


class ScanItemInput(BaseModel):
    item_id: SafeStr = Field(min_length=1)
    title: SafeStr = ''
    source_images: list[Any] = Field(default_factory=list)
    current_3_4_images: list[Any] = Field(default_factory=list)


class ScanRequest(BaseModel):
    items: list[ScanItemInput] = Field(default_factory=list)


class AttachCandidateRequest(BaseModel):
    image_path: SafeStr = Field(min_length=1)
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


class HumanReviewRequest(BaseModel):
    decision: Literal['approve', 'reject']
    note: SafeStr = ''
    candidate_id: SafeStr | None = None
    checklist: dict[str, bool] | None = None


class WritebackRequestBody(BaseModel):
    candidate_id: SafeStr | None = None
    automatic: bool = False


class ReadbackRequestBody(BaseModel):
    candidate_id: SafeStr | None = None


class CandidateOut(BaseModel):
    candidate_id: str
    item_id: str
    task_id: str | None
    image_path: str
    prompt_version: str
    model: str
    reference_images: list[Any]
    ai_review: dict[str, Any] | None
    human_review: dict[str, Any] | None
    download_url: str
    created_at: str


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
    status: str
    auto_retry_count: int
    max_auto_retries: int
    last_error: str | None
    last_scanned_at: str | None
    created_at: str
    updated_at: str
    latest_candidate: CandidateOut | None = None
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


class AIReviewResponse(BaseModel):
    item: WorkbenchItemOut
    candidate: CandidateOut
    review: AIReviewResult
    auto_retry_eligible: bool
    auto_retried: bool
    parked: bool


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
