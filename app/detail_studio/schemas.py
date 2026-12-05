"""Pydantic v2 request and response schemas for the 7-slot Detail Studio."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.detail_studio.spec import (
    DETAIL_STUDIO_DEFAULT_ASPECT,
    DETAIL_STUDIO_DEFAULT_WIDTH_PX,
)

SlotStatus = Literal['idle', 'generating', 'succeeded', 'failed', 'stopped']
ReviewVerdict = Literal['pass', 'reject', 'needs_human']
HumanDecision = Literal['approve', 'reject']


class DetailReferenceOut(BaseModel):
    """One uploaded or imported reference image for a detail project."""

    ref_id: str
    filename: str
    rel_path: str = ''
    width: int = 0
    height: int = 0
    size_bytes: int = 0
    source_url: str | None = None
    preview_url: str = ''
    created_at: str = ''


class DetailReviewDeterministicOut(BaseModel):
    ok: bool
    reasons: list[str] = Field(default_factory=list)
    width: int | None = None
    height: int | None = None
    image_format: str | None = None
    size_bytes: int = 0
    expected_aspect: str = ''
    requested_resolution: str = ''


class DetailAIReviewOut(BaseModel):
    verdict: ReviewVerdict
    reasons: list[str] = Field(default_factory=list)
    checks: dict[str, bool] = Field(default_factory=dict)
    observed_subject: str = ''
    compliance_issues: list[str] = Field(default_factory=list)
    model: str | None = None
    deterministic: DetailReviewDeterministicOut | None = None


class DetailHumanReviewOut(BaseModel):
    decision: HumanDecision
    note: str | None = None
    checklist: dict[str, bool] = Field(default_factory=dict)
    reviewed_at: str = ''


class DetailSlotOut(BaseModel):
    """One of the fixed 7 detail-page slots (detail_01 .. detail_07)."""

    slot_id: str
    index: int
    stage_name: str
    title: str
    desc: str
    template: str = ''
    default_template: str = ''
    is_custom: bool = False
    prompt: str = ''
    aspect_ratio: str = DETAIL_STUDIO_DEFAULT_ASPECT
    resolution: str = ''
    ref_image_index: int = 0
    status: SlotStatus = 'idle'
    error_code: str | None = None
    error_message: str | None = None
    image_rel_path: str | None = None
    image_url: str | None = None
    download_url: str | None = None
    width: int | None = None
    height: int | None = None
    raw_width: int | None = None
    raw_height: int | None = None
    size_bytes: int | None = None
    model_used: str | None = None
    ai_review: DetailAIReviewOut | None = None
    human_review: DetailHumanReviewOut | None = None
    updated_at: str = ''


class DetailBatchStateOut(BaseModel):
    running: bool = False
    stop_requested: bool = False
    total: int = 7
    completed: int = 0
    succeeded: int = 0
    failed: int = 0
    current_slot_ids: list[str] = Field(default_factory=list)
    started_at: str | None = None
    finished_at: str | None = None


class DetailProductProfileOut(BaseModel):
    category: str = ''
    materials: str = ''
    pain_point_test: str = ''
    layer_structure: str = ''
    scale_props: list[str] = Field(default_factory=list)
    primary_scene: str = ''
    sub_scenes: list[str] = Field(default_factory=list)
    style_recommend: str = ''
    source: Literal['vision', 'ocr_fallback'] | None = None


CompositionRole = Literal['prefix', 'long', 'suffix']


class DetailCompositionImage(BaseModel):
    filename: str
    rel_path: str
    width: int
    height: int
    url: str = ''


class DetailComposition(BaseModel):
    prefix: DetailCompositionImage | None = None
    long: DetailCompositionImage | None = None
    suffix: DetailCompositionImage | None = None


class DetailProjectOut(BaseModel):
    id: str
    store_id: str = 'default'
    store_slug: str = 'default'
    item_id: str = ''
    title: str = ''
    product_name: str = ''
    selling_points: list[str] = Field(default_factory=list)
    preset_style: str = '现代极简商业风'
    user_hints: str = ''
    target_width_px: int = DETAIL_STUDIO_DEFAULT_WIDTH_PX
    default_aspect_ratio: str = DETAIL_STUDIO_DEFAULT_ASPECT
    default_resolution: str = ''
    ai_model: str = ''
    review_model: str = ''
    auto_review: bool = True
    profile: DetailProductProfileOut = Field(
        default_factory=DetailProductProfileOut
    )
    references: list[DetailReferenceOut] = Field(default_factory=list)
    composition: DetailComposition = Field(default_factory=DetailComposition)
    slots: list[DetailSlotOut] = Field(default_factory=list)
    batch_state: DetailBatchStateOut = Field(
        default_factory=DetailBatchStateOut
    )
    created_at: str = ''
    updated_at: str = ''


class CreateDetailProjectRequest(BaseModel):
    model_config = ConfigDict(extra='ignore')

    store_id: str | None = None
    item_id: str = ''
    title: str = ''
    product_name: str = ''
    selling_points: list[str] = Field(default_factory=list)
    preset_style: str = '现代极简商业风'
    user_hints: str = ''
    target_width_px: int = DETAIL_STUDIO_DEFAULT_WIDTH_PX
    default_aspect_ratio: str = DETAIL_STUDIO_DEFAULT_ASPECT
    default_resolution: str | None = None
    ai_model: str = ''
    review_model: str = ''
    auto_review: bool = True


class UpdateDetailProjectRequest(BaseModel):
    model_config = ConfigDict(extra='ignore')

    item_id: str | None = None
    title: str | None = None
    product_name: str | None = None
    selling_points: list[str] | None = None
    preset_style: str | None = None
    user_hints: str | None = None
    target_width_px: int | None = None
    default_aspect_ratio: str | None = None
    default_resolution: str | None = None
    ai_model: str | None = None
    review_model: str | None = None
    auto_review: bool | None = None


class ImportReferencesFromUrlsRequest(BaseModel):
    urls: list[str] = Field(..., min_length=1, max_length=14)


class PlanDetailSlotsRequest(BaseModel):
    model_config = ConfigDict(extra='ignore')

    use_ai_extract: bool = True
    product_name: str | None = None
    selling_points: list[str] | None = None
    preset_style: str | None = None
    user_hints: str | None = None
    pain_point_test: str | None = None
    layer_structure: str | None = None
    scale_props: list[str] | None = None
    primary_scene: str | None = None
    sub_scenes: list[str] | None = None
    review_model: str | None = None
    preserve_edited_prompts: bool = False


class UpdateDetailSlotRequest(BaseModel):
    model_config = ConfigDict(extra='ignore')

    prompt: str | None = None
    aspect_ratio: str | None = None
    resolution: str | None = None
    ref_image_index: int | None = Field(default=None, ge=0, le=50)


class BatchUpdateDetailSlotSizesRequest(BaseModel):
    model_config = ConfigDict(extra='ignore')

    aspect_ratio: str
    resolution: str | None = None
    slot_ids: list[str] | None = None


class RefineDetailSlotRequest(BaseModel):
    feedback: str = ''
    review_model: str | None = None


class GenerateDetailSlotRequest(BaseModel):
    model_config = ConfigDict(extra='ignore')

    prompt: str | None = None
    aspect_ratio: str | None = None
    resolution: str | None = None
    ref_image_index: int | None = Field(default=None, ge=0, le=50)
    target_width_px: int | None = None
    ai_model: str | None = None
    review_model: str | None = None
    auto_review: bool | None = None


class ReviewDetailSlotRequest(BaseModel):
    review_model: str | None = None


class HumanReviewDetailSlotRequest(BaseModel):
    decision: HumanDecision
    note: str | None = None
    checklist: dict[str, bool] = Field(default_factory=dict)


class BatchGenerateDetailRequest(BaseModel):
    model_config = ConfigDict(extra='ignore')

    slot_ids: list[str] | None = None
    only_pending: bool = True
    only_failed: bool = False
    concurrency: int = Field(default=2, ge=1, le=4)
    target_width_px: int | None = None
    resolution: str | None = None
    ai_model: str | None = None
    review_model: str | None = None
    auto_review: bool | None = None
    wait: bool = False


class StoreItemSummaryOut(BaseModel):
    source: Literal['material_center', 'main_3_4']
    item_id: str
    title: str
    cover_url: str | None = None
    reference_urls: list[str] = Field(default_factory=list)
    selling_points: list[str] = Field(default_factory=list)


class DetailProjectActionResponse(BaseModel):
    project: DetailProjectOut
    extra: dict[str, Any] = Field(default_factory=dict)
