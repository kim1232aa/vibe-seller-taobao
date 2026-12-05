"""Pydantic request and response schemas for the Material Center API."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

PresetContextKey = Literal[
    'prod_name',
    'style',
    'selling_str',
    'pain_test',
    'layers',
    'props_str',
    'primary_scene',
    'scenes_str',
]


class MaterialTextBlock(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    type: Literal['title', 'subtitle', 'tags']
    text: str = Field(min_length=1, max_length=28)

    @model_validator(mode='after')
    def validate_title_length(self) -> MaterialTextBlock:
        if self.type == 'title' and len(self.text) > 16:
            raise ValueError('叠字标题最多 16 字')
        return self


class SyncMaterialCenterRequest(BaseModel):
    query: str = ''
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=10, ge=1, le=20)
    fetch_slots: bool = True


class GenerateMaterialRequest(BaseModel):
    material_type: Literal['white_bg', 'transparent', 'scene']
    reference_slots: list[int] | None = None
    target_aspect: Literal['1:1', '3:4'] = '1:1'
    custom_prompt: str | None = None
    preset_slot_id: str | None = None
    preset_context: dict[PresetContextKey, str] = Field(default_factory=dict)
    text_mode: Literal['none', 'overlay'] = 'none'
    text_blocks: list[MaterialTextBlock] = Field(
        default_factory=list, max_length=3
    )
    ai_model: str | None = None
    review_model: str | None = None
    auto_review: bool = True


class CutoutTransparentRequest(BaseModel):
    source_candidate_id: str | None = None
    review_model: str | None = None
    auto_review: bool = True


class PurifyWhiteRequest(BaseModel):
    candidate_id: str | None = None
    review_model: str | None = None
    auto_review: bool = True


class GenerateCopyRequest(BaseModel):
    reference_slots: list[int] | None = None
    model: str | None = None


class UpdateCopyRequest(BaseModel):
    sell_point_1: str = ''
    sell_point_2: str = ''
    short_title: str = ''
    item_title_8: str = ''
    recommend_reason: str = ''


class ReviewCandidateRequest(BaseModel):
    review_model: str | None = None


class HumanReviewRequest(BaseModel):
    decision: Literal['approve', 'reject']
    note: str | None = None
    checklist: dict[str, bool] = Field(default_factory=dict)


class MaterialCenterCandidateOut(BaseModel):
    candidate_id: str
    item_id: str
    material_type: str
    image_url: str
    download_url: str
    image_format: str
    width: int
    height: int
    size_bytes: int
    has_alpha: bool
    target_aspect: str
    model: str
    generation_method: str
    custom_prompt: str | None = None
    generation_note: str | None = None
    reference_images: list[str] = Field(default_factory=list)
    ai_review: dict[str, Any] | None = None
    human_review: dict[str, Any] | None = None
    created_at: str


class MaterialCenterItemOut(BaseModel):
    id: str
    store_id: str
    item_id: str
    title: str
    price: str | None = None
    shelf_status: str | None = None
    cover_url: str | None = None
    reference_images: list[dict[str, Any]] = Field(default_factory=list)
    qianniu_assets: dict[str, Any] = Field(default_factory=dict)
    copy_draft: dict[str, str] = Field(default_factory=dict)
    status: str
    last_error: str | None = None
    last_synced_at: str | None = None
    candidates: list[MaterialCenterCandidateOut] = Field(default_factory=list)
    updated_at: str


class MaterialCenterListResponse(BaseModel):
    items: list[MaterialCenterItemOut]
    total: int
    counts: dict[str, int]
    last_synced_at: str | None = None


class MaterialCenterSyncResponse(BaseModel):
    synced_count: int
    total_remote: int
    items: list[MaterialCenterItemOut]


class MaterialCandidateActionResponse(BaseModel):
    candidate: MaterialCenterCandidateOut
    item: MaterialCenterItemOut


class WritebackMaterialCenterRequest(BaseModel):
    material_types: list[Literal['white_bg', 'transparent', 'scene']] | None = (
        None
    )
    include_copy: bool = True
    candidate_ids: dict[str, str] | None = None


class MaterialWritebackResponse(BaseModel):
    ok: bool
    readback_verified: bool
    written_images: list[str] = Field(default_factory=list)
    written_copy_fields: list[str] = Field(default_factory=list)
    platform_auditing: list[str] = Field(default_factory=list)
    message: str
    item: MaterialCenterItemOut


MaterialBatchSlotType = Literal['white_bg', 'transparent', 'scene', 'copy']


class MaterialBatchCreateRequest(BaseModel):
    item_ids: list[str] = Field(min_length=1, max_length=200)
    slot_types: list[MaterialBatchSlotType] = Field(
        default_factory=lambda: ['white_bg', 'transparent', 'scene', 'copy'],
        min_length=1,
        max_length=4,
    )
    only_pending: bool = True
    target_aspect: Literal['1:1', '3:4'] = '1:1'
    preset_slot_id: str | None = None
    preset_context: dict[PresetContextKey, str] = Field(default_factory=dict)
    text_mode: Literal['none', 'overlay'] = 'none'
    text_blocks: list[MaterialTextBlock] = Field(
        default_factory=list, max_length=3
    )
    ai_model: str | None = None
    review_model: str | None = None
    auto_review: bool = True


class MaterialBatchResumeRequest(BaseModel):
    only_pending: bool = True


class MaterialBatchSlotOut(BaseModel):
    slot_key: str
    center_item_id: str
    item_id: str
    item_title: str = ''
    slot_type: MaterialBatchSlotType
    status: Literal[
        'queued',
        'running',
        'succeeded',
        'failed',
        'skipped',
        'stopped',
        'interrupted',
    ]
    candidate_id: str | None = None
    skipped_reason: str | None = None
    error: str | None = None
    started_at: str | None = None
    finished_at: str | None = None


class MaterialBatchJobOut(BaseModel):
    job_id: str
    store_id: str
    status: Literal[
        'queued',
        'running',
        'stopping',
        'stopped',
        'completed',
        'interrupted',
        'failed',
    ]
    only_pending: bool
    stop_requested: bool
    current_slot_key: str | None = None
    slot_types: list[MaterialBatchSlotType]
    total: int
    completed: int
    succeeded: int
    failed: int
    skipped: int
    stopped: int
    interrupted: int
    queued: int
    running: int
    error: str | None = None
    slots: list[MaterialBatchSlotOut]
    created_at: str
    updated_at: str
    finished_at: str | None = None
