"""Pydantic schemas for the Free Studio REST API."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.free_studio.reference_control import DEFAULT_REFERENCE_STRENGTHS

ReferenceUsageLiteral = Literal[
    'general', 'person', 'style', 'pose', 'composition', 'product'
]
TurnModeLiteral = Literal['generate', 'edit']
TurnStatusLiteral = Literal[
    'queued', 'generating', 'success', 'error', 'canceled'
]
ImageStatusLiteral = Literal['loading', 'success', 'error', 'canceled']


class ReferenceImageIn(BaseModel):
    ref_id: str = Field(..., min_length=1, max_length=64)
    usage: ReferenceUsageLiteral = 'general'
    name: str | None = Field(default=None, max_length=120)


class ReferenceStrengthsModel(BaseModel):
    person: int = Field(
        default=DEFAULT_REFERENCE_STRENGTHS['person'], ge=0, le=100
    )
    style: int = Field(
        default=DEFAULT_REFERENCE_STRENGTHS['style'], ge=0, le=100
    )
    pose: int = Field(default=DEFAULT_REFERENCE_STRENGTHS['pose'], ge=0, le=100)
    composition: int = Field(
        default=DEFAULT_REFERENCE_STRENGTHS['composition'], ge=0, le=100
    )
    product: int = Field(
        default=DEFAULT_REFERENCE_STRENGTHS['product'], ge=0, le=100
    )
    general: int = Field(
        default=DEFAULT_REFERENCE_STRENGTHS['general'], ge=0, le=100
    )


class ReplyContextIn(BaseModel):
    source_turn_id: str = ''
    source_prompt: str = ''
    ai_message: str = ''


class CreateTurnRequest(BaseModel):
    session_id: str | None = Field(default=None, max_length=64)
    title: str | None = Field(default=None, max_length=100)
    prompt: str | None = Field(default=None, min_length=1, max_length=8000)
    prompt_template_id: str | None = Field(default=None, min_length=1, max_length=64)
    model: str | None = Field(default=None, max_length=120)
    mode: TurnModeLiteral | None = None
    output_size: str | None = Field(default=None, max_length=16)
    aspect_ratio: str = Field(default='', max_length=16)
    count: int = Field(default=1, ge=1, le=20)
    references: list[ReferenceImageIn] = Field(default_factory=list)
    reference_strengths: ReferenceStrengthsModel | None = None
    reply_context: ReplyContextIn | None = None
    wait: bool = False

    @model_validator(mode='after')
    def require_prompt_source(self) -> CreateTurnRequest:
        if self.prompt is None and self.prompt_template_id is None:
            raise ValueError('请输入提示词或选择提示词模板')
        return self


class RenameSessionRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=100)


class CreateReferenceFromImageRequest(BaseModel):
    session_id: str = Field(..., min_length=1, max_length=64)
    turn_id: str = Field(..., min_length=1, max_length=64)
    image_id: str = Field(..., min_length=1, max_length=64)
    usage: ReferenceUsageLiteral = 'general'


class RetryImageRequest(BaseModel):
    wait: bool = False


class RegenerateTurnRequest(BaseModel):
    wait: bool = False


class ReferenceAssetOut(BaseModel):
    ref_id: str
    name: str
    usage: ReferenceUsageLiteral = 'general'
    width: int = 0
    height: int = 0
    size_bytes: int = 0
    url: str


class GeneratedImageOut(BaseModel):
    id: str
    index: int
    status: ImageStatusLiteral
    image_url: str | None = None
    download_url: str | None = None
    width: int = 0
    height: int = 0
    size_bytes: int = 0
    error: str | None = None


class TurnOut(BaseModel):
    id: str
    prompt: str
    effective_prompt: str = ''
    model: str
    provider: str = ''
    mode: TurnModeLiteral
    output_size: str
    aspect_ratio: str
    resolved_aspect_ratio: str = ''
    target_pixels: list[int] | None = None
    count: int
    references: list[ReferenceAssetOut] = Field(default_factory=list)
    reference_strengths: ReferenceStrengthsModel = Field(
        default_factory=ReferenceStrengthsModel
    )
    images: list[GeneratedImageOut] = Field(default_factory=list)
    status: TurnStatusLiteral
    error: str | None = None
    prompt_deleted: bool = False
    results_deleted: bool = False
    reply_context: ReplyContextIn | None = None
    created_at: str
    updated_at: str


class SessionSummaryOut(BaseModel):
    id: str
    title: str
    turn_count: int
    active_count: int = 0
    created_at: str
    updated_at: str


class SessionDetailOut(BaseModel):
    id: str
    title: str
    created_at: str
    updated_at: str
    turns: list[TurnOut] = Field(default_factory=list)


class TurnActionResponse(BaseModel):
    session: SessionDetailOut
    turn: TurnOut


class ResolutionOptionOut(BaseModel):
    value: str
    label: str
    aspects: list[str] = Field(default_factory=list)


class ModelCapabilityOut(BaseModel):
    known_profile: bool
    is_video: bool
    unsupported_model_tier: bool = False
    resolutions: list[ResolutionOptionOut] = Field(default_factory=list)
    default_resolution: str = ''
    default_aspect: str = ''
    allows_auto_aspect: bool = True


class ModelsResponseOut(BaseModel):
    generation_models: list[str] = Field(default_factory=list)
    default_generation_model: str = ''
    model_labels: dict[str, str] = Field(default_factory=dict)
    provider_names: dict[str, str] = Field(default_factory=dict)
    model_capabilities: dict[str, ModelCapabilityOut] = Field(
        default_factory=dict
    )
    gateway_statuses: list[dict[str, Any]] = Field(default_factory=list)
    gateway_health: list[dict[str, Any]] = Field(default_factory=list)
    gateway_ready: bool = False
    gateway_reason: str = ''
    chatgpt_pool: dict[str, Any] | None = None
    fake: bool = False


CanvasNodeKindLiteral = Literal[
    'reference', 'character', 'scene', 'prop', 'image'
]
EdgeUsageLiteral = Literal[
    'auto', 'general', 'person', 'style', 'pose', 'composition', 'product'
]


class CanvasViewportModel(BaseModel):
    x: float = 0.0
    y: float = 0.0
    zoom: float = Field(default=1.0, ge=0.25, le=2.0)


class CanvasNodeModel(BaseModel):
    id: str = Field(..., min_length=1, max_length=64)
    kind: CanvasNodeKindLiteral = 'image'
    title: str = Field(default='', max_length=80)
    x: float = 0.0
    y: float = 0.0
    width: float = Field(default=290.0, ge=200.0, le=640.0)
    description: str = Field(default='', max_length=4000)
    prompt: str = Field(default='', max_length=8000)
    usage: ReferenceUsageLiteral = 'general'
    ref_id: str | None = Field(default=None, max_length=64)
    source_ref_id: str | None = Field(default=None, max_length=64)
    width_px: int = 0
    height_px: int = 0
    model: str = Field(default='', max_length=120)
    output_size: str = Field(default='2k', max_length=16)
    aspect_ratio: str = Field(default='', max_length=16)
    count: int = Field(default=1, ge=1, le=20)
    reference_strengths: ReferenceStrengthsModel = Field(
        default_factory=ReferenceStrengthsModel
    )
    turn_id: str | None = Field(default=None, max_length=64)
    image_id: str | None = Field(default=None, max_length=64)
    metadata: dict[str, Any] = Field(default_factory=dict)
    image_url: str | None = None
    source_image_url: str | None = None


class CanvasEdgeModel(BaseModel):
    id: str = Field(..., min_length=1, max_length=64)
    source: str = Field(..., min_length=1, max_length=64)
    target: str = Field(..., min_length=1, max_length=64)
    usage: EdgeUsageLiteral = 'auto'
    label: str = Field(default='', max_length=60)


class CanvasProjectCreate(BaseModel):
    title: str = Field(default='新建节点画布', max_length=100)
    session_id: str | None = Field(default=None, max_length=64)
    viewport: CanvasViewportModel = Field(default_factory=CanvasViewportModel)
    nodes: list[CanvasNodeModel] = Field(default_factory=list)
    edges: list[CanvasEdgeModel] = Field(default_factory=list)


class CanvasProjectSave(BaseModel):
    title: str | None = Field(default=None, max_length=100)
    session_id: str | None = Field(default=None, max_length=64)
    viewport: CanvasViewportModel | None = None
    nodes: list[CanvasNodeModel] = Field(default_factory=list)
    edges: list[CanvasEdgeModel] = Field(default_factory=list)


class CanvasSummaryOut(BaseModel):
    id: str
    title: str
    session_id: str | None = None
    node_count: int = 0
    edge_count: int = 0
    created_at: str
    updated_at: str


class CanvasProjectOut(BaseModel):
    id: str
    title: str
    session_id: str | None = None
    viewport: CanvasViewportModel
    nodes: list[CanvasNodeModel] = Field(default_factory=list)
    edges: list[CanvasEdgeModel] = Field(default_factory=list)
    session: SessionDetailOut | None = None
    created_at: str
    updated_at: str


class CanvasNodeGenerateRequest(BaseModel):
    nodes: list[CanvasNodeModel] | None = None
    edges: list[CanvasEdgeModel] | None = None
    viewport: CanvasViewportModel | None = None
    confirmed: bool = True
    wait: bool = False


class CanvasNodePreviewOut(BaseModel):
    node_id: str
    mode: TurnModeLiteral
    prompt: str
    effective_prompt: str
    model: str
    provider: str = ''
    output_size: str
    aspect_ratio: str
    count: int
    references: list[ReferenceAssetOut] = Field(default_factory=list)
    reference_strengths: ReferenceStrengthsModel = Field(
        default_factory=ReferenceStrengthsModel
    )
    gateway_ready: bool = False
    gateway_reason: str = ''


class CanvasNodeGenerateResponse(BaseModel):
    canvas: CanvasProjectOut
    session: SessionDetailOut
    turn: TurnOut


class ImageSourceRefIn(BaseModel):
    ref_id: str | None = Field(default=None, max_length=64)
    session_id: str | None = Field(default=None, max_length=64)
    turn_id: str | None = Field(default=None, max_length=64)
    image_id: str | None = Field(default=None, max_length=64)
    usage: ReferenceUsageLiteral = 'general'
    name: str | None = Field(default=None, max_length=120)


class ImageCropRequest(ImageSourceRefIn):
    x: float = Field(..., ge=0.0)
    y: float = Field(..., ge=0.0)
    width: float = Field(..., gt=0.0)
    height: float = Field(..., gt=0.0)
    normalized: bool = True


class ImageRotateRequest(ImageSourceRefIn):
    angle: float = Field(default=0.0, ge=-360.0, le=360.0)
    flip_x: bool = False
    flip_y: bool = False
    fill_white: bool = False


class ImageResizeRequest(ImageSourceRefIn):
    width: int = Field(..., ge=16, le=4096)
    height: int = Field(..., ge=16, le=4096)


class ImageSplitRequest(ImageSourceRefIn):
    mode: Literal['grid', 'triptych'] = 'grid'
    cols: int = Field(default=2, ge=1, le=4)
    rows: int = Field(default=2, ge=1, le=4)


class ImageWhiteProcessRequest(ImageSourceRefIn):
    action: Literal['cutout', 'purify'] = 'cutout'
    tolerance: int = Field(default=27, ge=5, le=70)


class ImageAdjustRequest(ImageSourceRefIn):
    brightness: float = Field(default=1.0, ge=0.2, le=2.0)
    contrast: float = Field(default=1.0, ge=0.2, le=2.0)
    saturation: float = Field(default=1.0, ge=0.0, le=2.0)
    sharpness: float = Field(default=1.0, ge=0.0, le=2.0)


class ImageCompositeLayerRequest(BaseModel):
    base: ImageSourceRefIn
    overlay_ref_id: str | None = Field(default=None, max_length=64)
    overlay_data_url: str | None = None
    x: float = 0.0
    y: float = 0.0
    scale: float = Field(default=1.0, ge=0.05, le=3.0)
    opacity: float = Field(default=1.0, ge=0.0, le=1.0)
    usage: ReferenceUsageLiteral = 'general'
    name: str | None = Field(default=None, max_length=120)


class ImageMaskSaveRequest(BaseModel):
    source: ImageSourceRefIn
    mask_data_url: str = Field(..., min_length=16)
    usage: ReferenceUsageLiteral = 'composition'
    name: str | None = Field(default=None, max_length=120)


class ImageEditResultOut(BaseModel):
    asset: ReferenceAssetOut
    source_ref_id: str | None = None
    operation: str
    note: str = ''


class ImageSplitResultOut(BaseModel):
    assets: list[ReferenceAssetOut] = Field(default_factory=list)
    source_ref_id: str | None = None
    operation: str = 'split'


class HistoryImageItemOut(BaseModel):
    session_id: str
    session_title: str
    turn_id: str
    image_id: str
    prompt: str
    model: str
    mode: TurnModeLiteral
    output_size: str
    aspect_ratio: str
    width: int = 0
    height: int = 0
    size_bytes: int = 0
    references: list[ReferenceAssetOut] = Field(default_factory=list)
    reference_strengths: ReferenceStrengthsModel = Field(
        default_factory=ReferenceStrengthsModel
    )
    image_url: str
    download_url: str
    created_at: str


class CapabilityOperationOut(BaseModel):
    id: str
    label: str
    available: bool
    kind: str
    status: str
    note: str = ''


class PromptTemplateOut(BaseModel):
    id: str
    category: str
    title: str
    prompt: str


class SavePromptRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    title: str = Field(min_length=1, max_length=100)
    category: str = Field(default='', max_length=80)
    prompt: str = Field(min_length=1, max_length=8000)


class PromptLibraryItemOut(PromptTemplateOut):
    source: Literal['builtin', 'user']
    created_at: str | None = None
    updated_at: str | None = None


class CapabilitiesResponseOut(BaseModel):
    fake: bool = False
    gateway_ready: bool = False
    gateway_reason: str = ''
    assistant_ready: bool = False
    assistant_model: str = ''
    assistant_reason: str = ''
    online_gateways: list[str] = Field(default_factory=list)
    operations: list[CapabilityOperationOut] = Field(default_factory=list)
    prompt_templates: list[PromptTemplateOut] = Field(default_factory=list)


class AssistantAskRequest(BaseModel):
    mode: Literal['ask', 'image'] = 'ask'
    message: str = Field(..., min_length=1, max_length=4000)
    node_context: str = Field(default='', max_length=4000)


class AssistantDraftOut(BaseModel):
    prompt: str = ''
    aspect_ratio: str = ''
    output_size: str = '2k'


class AssistantAskResponse(BaseModel):
    mode: Literal['ask', 'image']
    reply: str
    model: str = ''
    fake: bool = False
    draft: AssistantDraftOut | None = None
