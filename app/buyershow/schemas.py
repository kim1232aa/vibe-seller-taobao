"""Pydantic request and response schemas for the AI Buyer Show workbench."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from app.text_utils import SafeStr

TaskStatus = Literal[
    'pending', 'running', 'succeeded', 'failed', 'stopped', 'skipped'
]
PipelineMode = Literal['triptych', 'single']
EngineMode = Literal['gateway', 'chatgpt_same_conv']
DrawCountOption = Literal['1', '2', 'random']
HumanDecision = Literal['approve', 'reject']


class ProductProfile(BaseModel):
    """Merchant product identity constraint injected into image prompts."""

    enabled: bool = False
    category: SafeStr = ''
    name: SafeStr = ''
    usage: SafeStr = ''
    image_id: SafeStr | None = None
    image_url: SafeStr | None = None


class ReversePromptResult(BaseModel):
    """Structured output of visual reverse inference on a buyer-show photo."""

    raw_report: str = ''
    fields: dict[str, str] = Field(default_factory=dict)
    main_color: str = ''
    scene_prompt_cn: str = ''
    scene_prompt_en: str = ''
    model_used: str = ''
    conversation_id: str = ''
    message_id: str = ''
    token_id: str = ''


class DrawnImageRef(BaseModel):
    """Reference image drawn from a color-series queue."""

    name: str
    url: str
    color_id: str = ''
    color_name: str = ''


class SplitFrameOut(BaseModel):
    """One frame produced by triptych slicing or single generation."""

    index: int
    label: str
    filename: str
    url: str
    download_url: str
    width: int
    height: int


class HumanReviewOut(BaseModel):
    """Human confirmation gate required before export."""

    decision: HumanDecision
    note: str = ''
    reviewed_at: str


class BuyerShowTaskOut(BaseModel):
    """Full persisted buyer-show task snapshot returned to the frontend."""

    task_id: str
    title: str
    source_image_id: str
    source_filename: str
    source_url: str
    source_relative_path: str | None = None
    enable_fission: bool = False
    mode: PipelineMode = 'triptych'
    engine_mode: EngineMode = 'gateway'
    aspect_ratio: str = '9:16'
    status: TaskStatus = 'pending'
    error_code: str | None = None
    error_message: str | None = None
    reverse_info: ReversePromptResult | None = None
    conversation_id: str = ''
    message_id: str = ''
    detected_color: str = ''
    matched_color_id: str = ''
    matched_color_name: str = ''
    is_fallback_color: bool = False
    decision_reason: str = ''
    drawn_images: list[DrawnImageRef] = Field(default_factory=list)
    panorama_url: str | None = None
    panorama_download_url: str | None = None
    panorama_width: int | None = None
    panorama_height: int | None = None
    splits: list[SplitFrameOut] = Field(default_factory=list)
    generation_model: str = ''
    review_model: str = ''
    custom_prompt: str = ''
    draw_count: DrawCountOption = '1'
    product_profile: ProductProfile | None = None
    human_review: HumanReviewOut | None = None
    export_allowed: bool = False
    elapsed_s: float | None = None
    created_at: str
    updated_at: str


class ColorImageOut(BaseModel):
    """One reference image stored inside a color queue."""

    index: int
    name: str
    url: str
    exists: bool = True


class ColorQueueOut(BaseModel):
    """One color family queue with round-robin cursor."""

    id: str
    name: str
    folder: str = ''
    current_index: int = 0
    count: int = 0
    images: list[ColorImageOut] = Field(default_factory=list)


class ColorLibraryOut(BaseModel):
    """Color library payload."""

    draw_count_default: int = 1
    fallback_strategy: str = 'random'
    queues: list[ColorQueueOut] = Field(default_factory=list)


class GatewayStatusOut(BaseModel):
    """Non-sensitive gateway & same-conversation readiness summary."""

    vision_ready: bool
    generation_ready: bool
    vision_reason: str = ''
    generation_reason: str = ''
    same_conv_available: bool = False
    same_conv_reason: str = ''


class BuyerShowStatusOut(BaseModel):
    """Top-level status & saved profile for Buyer Show workbench."""

    ok: bool = True
    gateway: GatewayStatusOut
    product_profile: ProductProfile
    color_library_error: str | None = None
    task_count: int = 0
    succeeded_count: int = 0
    approved_count: int = 0
    failed_count: int = 0
    skipped_count: int = 0


class AddColorQueueRequest(BaseModel):
    name: SafeStr = Field(min_length=1, max_length=64)
    color_id: SafeStr = ''
    folder: SafeStr = ''


class ScanColorFolderRequest(BaseModel):
    folder: SafeStr = Field(min_length=1)


class DeleteColorImageRequest(BaseModel):
    image_name: SafeStr | None = None
    index: int | None = Field(default=None, ge=0)


class ColorMatchPreviewRequest(BaseModel):
    detected_text: str = ''
    count: int = Field(default=1, ge=1, le=2)


class SaveProfileRequest(BaseModel):
    product_profile: ProductProfile


class IdentifyProductRequest(BaseModel):
    source_image_id: SafeStr | None = None
    color_id: SafeStr | None = None
    review_model: SafeStr | None = None


class GenerateTaskRequest(BaseModel):
    mode: PipelineMode = 'triptych'
    engine_mode: EngineMode = 'gateway'
    aspect_ratio: Literal['9:16', '16:9'] = '9:16'
    draw_count: DrawCountOption = '1'
    custom_prompt: str = ''
    ai_model: SafeStr | None = None
    review_model: SafeStr | None = None
    color_id: SafeStr | None = None
    force_reverse: bool = False
    product_profile: ProductProfile | None = None
    enable_fission: bool = False


class ReverseTaskRequest(BaseModel):
    engine_mode: EngineMode = 'gateway'
    review_model: SafeStr | None = None


class HumanReviewRequest(BaseModel):
    decision: HumanDecision
    note: SafeStr = ''


class BatchGenerateRequest(BaseModel):
    task_ids: list[SafeStr] = Field(min_length=1)
    mode: PipelineMode = 'triptych'
    engine_mode: EngineMode = 'gateway'
    aspect_ratio: Literal['9:16', '16:9'] = '9:16'
    draw_count: DrawCountOption = '1'
    custom_prompt: str = ''
    ai_model: SafeStr | None = None
    review_model: SafeStr | None = None
    color_id: SafeStr | None = None
    force_reverse: bool = False
    product_profile: ProductProfile | None = None
    enable_fission: bool = False
    concurrency: int = Field(default=1, ge=1, le=8)
    batch_limit: int = Field(default=0, ge=0, le=999)
    circuit_breaker_threshold: int = Field(default=5, ge=0, le=100)


class BatchGenerateResponse(BaseModel):
    ok: bool
    total: int
    succeeded_count: int
    failed_count: int
    skipped_count: int = 0
    stopped_count: int = 0
    circuit_broken: bool = False
    circuit_breaker_threshold: int = 5
    consecutive_failures: int = 0
    stopped: bool = False
    tasks: list[BuyerShowTaskOut]


class BatchDeleteTasksRequest(BaseModel):
    task_ids: list[SafeStr] = Field(min_length=1)


class FolderImportOut(BaseModel):
    relative_path: str
    task: BuyerShowTaskOut
    reused: bool


class FolderExportEntry(BaseModel):
    task_id: SafeStr
    relative_path: str = Field(max_length=512)


class FolderExportRequest(BaseModel):
    directory: str = Field(default='merchant-scenes', max_length=80)
    keep_structure: bool = True
    entries: list[FolderExportEntry] = Field(min_length=1, max_length=1000)
