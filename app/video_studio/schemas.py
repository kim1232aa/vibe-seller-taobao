"""Pydantic schemas and state enums for Taobao main-image video studio."""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal

from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
)

from app.video_studio.workflow_schemas import (
    CharacterSheetBoardState,
    GridReferenceState,
    Stage6TemplateState,
)


class ProjectStatus(StrEnum):
    """Lifecycle states persisted step-by-step in user data storage."""

    DRAFT = 'draft'
    IMAGES_CONFIRMED = 'images_confirmed'
    SCRIPT_READY = 'script_ready'
    SCRIPT_CONFIRMED = 'script_confirmed'
    TTS_READY = 'tts_ready'
    VIDEO_READY = 'video_ready'
    DRAFT_READY = 'draft_ready'
    COMPLETED = 'completed'
    RUNNING = 'running'
    PAUSED_INTERRUPTED = 'paused_interrupted'
    FAILED = 'failed'


AspectRatioLiteral = Literal['3:4', '1:1', '9:16']
ResolutionLiteral = Literal['480p', '720p', '1080p']
PromptModeLiteral = Literal[
    'taobao_storyboard',
    'stage4_unified',
    'muse_9image_reverse',
    'muse_shot_locked_dialogue',
]


class MediaMetadataOut(BaseModel):
    """Normalized ffprobe stream/container metadata (fixed snake_case REST + camelCase helper)."""

    model_config = ConfigDict(extra='ignore', populate_by_name=True)

    duration: float = 0.0
    width: int = 0
    height: int = 0
    fps: float | None = None
    aspect: str = ''
    vcodec: str = ''
    acodec: str = ''
    has_audio: bool = Field(
        default=False,
        validation_alias=AliasChoices('has_audio', 'hasAudio'),
    )
    size_bytes: int = Field(
        default=0,
        validation_alias=AliasChoices('size_bytes', 'sizeBytes'),
    )

    def to_camel_dict(self) -> dict[str, Any]:
        """Explicit camelCase adapter matching tiktok-workbench probe.go."""
        return {
            'duration': self.duration,
            'width': self.width,
            'height': self.height,
            'fps': self.fps,
            'aspect': self.aspect,
            'vcodec': self.vcodec,
            'acodec': self.acodec,
            'hasAudio': self.has_audio,
            'sizeBytes': self.size_bytes,
        }


class ProductAssetOut(BaseModel):
    """One verified product image stored inside the project workspace."""

    model_config = ConfigDict(extra='ignore')

    asset_id: str
    filename: str
    rel_path: str
    preview_url: str = ''
    source_type: Literal['upload', 'local_path']
    source_name: str = ''
    width: int = 0
    height: int = 0
    format: str = 'jpg'
    size_bytes: int = 0
    sha256: str = ''
    created_at: str = ''


class Stage4ReverseResult(BaseModel):
    """Contract output of ``ecommerce_stage4_prompt_unified.md``."""

    model_config = ConfigDict(extra='ignore')

    reverse_analysis: dict[str, Any] = Field(default_factory=dict)
    rewritten_prompt: dict[str, Any] = Field(default_factory=dict)


class MuseScriptResult(BaseModel):
    """Structured output of ``muse_9image_reverse`` / ``muse_shot_locked_dialogue``."""

    model_config = ConfigDict(extra='ignore')

    storyline: str = ''
    voice_lock: str = ''
    image_analyses: list[dict[str, Any]] = Field(default_factory=list)
    segments: list[dict[str, Any]] = Field(default_factory=list)


class ScriptValidationIssueOut(BaseModel):
    """Structured validation issue persisted per attempt."""

    model_config = ConfigDict(extra='ignore')

    code: str
    path: str
    message: str
    expected: str | None = None
    actual: str | None = None
    rule: str | None = None


class ScriptRepairAttemptOut(BaseModel):
    """Per-attempt generation/validation/repair diagnostic record."""

    model_config = ConfigDict(extra='ignore')

    attempt: int
    round_index: int
    kind: Literal['initial', 'generate', 'repair']
    ok: bool = False
    is_refusal: bool = False
    issues: list[ScriptValidationIssueOut] = Field(default_factory=list)
    model_error: str | None = None
    duration_ms: float = 0.0
    prompt: str | None = None
    raw_output: str | None = None
    recorded_at: str = ''


class StoryboardShot(BaseModel):
    """One editable storyboard shot & voiceover line."""

    model_config = ConfigDict(extra='ignore')

    shot_id: str = ''
    shot_index: int = Field(ge=1, le=20)
    start_sec: float = Field(default=0.0, ge=0.0)
    end_sec: float = Field(default=3.0, ge=0.0)
    duration_sec: float = Field(default=3.0, ge=0.5, le=30.0)
    camera_move: str = '固定机位'
    visual_prompt: str = ''
    spoken_line: str = ''
    subtitle_text: str = ''
    image_asset_id: str | None = None


class ScriptStrategySnapshot(BaseModel):
    """Snapshot of the selected or recommended marketing strategy."""

    model_config = ConfigDict(extra='ignore')

    id: str
    num: int
    hook: str
    pain: str
    solution: str
    formula: str
    script_pattern: str = ''


class ScriptPresetSnapshot(BaseModel):
    """Snapshot of the selected e-commerce visual preset & style."""

    model_config = ConfigDict(extra='ignore')

    slot_id: str
    title: str
    style: str = ''
    rendered_prompt: str = ''


class ScriptDraftState(BaseModel):
    """Generated and/or user-edited storyboard and voiceover script."""

    model_config = ConfigDict(extra='ignore')

    model_used: str | None = None
    prompt_mode: PromptModeLiteral = 'taobao_storyboard'
    has_spoken_line: bool = True
    summary: str = ''
    voiceover_script: str = ''
    strategy: ScriptStrategySnapshot | None = None
    preset: ScriptPresetSnapshot | None = None
    creative_prompt_key: str = 'taobao_storyboard_adapter'
    stage4_result: Stage4ReverseResult | None = None
    muse_result: MuseScriptResult | None = None
    shots: list[StoryboardShot] = Field(default_factory=list)
    repair_max_rounds: int = 2
    repair_rounds_used: int = 0
    repair_error_summary: str = ''
    repair_attempts: list[ScriptRepairAttemptOut] = Field(default_factory=list)
    input_hash: str = ''
    generated_at: str | None = None
    updated_at: str | None = None


class TtsState(BaseModel):
    """Generated Edge-TTS MP3 + SRT state."""

    model_config = ConfigDict(extra='ignore')

    voice: str = 'zh-CN-XiaoxiaoNeural'
    rate: str = '+0%'
    mp3_rel_path: str | None = None
    srt_rel_path: str | None = None
    mp3_download_url: str | None = None
    srt_download_url: str | None = None
    size_bytes: int = 0
    duration_sec: float | None = None
    srt_cues_count: int = 0
    srt_preview: list[str] = Field(default_factory=list)
    input_hash: str = ''
    generated_at: str | None = None


class VideoState(BaseModel):
    """Synthesized short video state and ffprobe metadata."""

    model_config = ConfigDict(extra='ignore')

    rel_path: str | None = None
    video_url: str | None = None
    download_url: str | None = None
    aspect_ratio: Literal['3:4', '1:1', '9:16', '16:9'] = '3:4'
    resolution: ResolutionLiteral = '1080p'
    include_audio: bool = True
    meta: MediaMetadataOut | None = None
    input_hash: str = ''
    composed_at: str | None = None


class DraftState(BaseModel):
    """JianYing/CapCut draft export state (auto-install off by default)."""

    model_config = ConfigDict(extra='ignore')

    draft_name: str | None = None
    draft_rel_dir: str | None = None
    zip_rel_path: str | None = None
    zip_download_url: str | None = None
    zip_size_bytes: int = 0
    install_into_editor: bool = False
    copied_targets: list[str] = Field(default_factory=list)
    skipped_targets: list[str] = Field(default_factory=list)
    summary_json: str = ''
    input_hash: str = ''
    created_at: str | None = None


class ImageConfirmationState(BaseModel):
    model_config = ConfigDict(extra='ignore')

    confirmed: bool = False
    confirmed_at: str | None = None
    note: str | None = None
    asset_ids: list[str] = Field(default_factory=list)


class ScriptConfirmationState(BaseModel):
    model_config = ConfigDict(extra='ignore')

    confirmed: bool = False
    confirmed_at: str | None = None
    note: str | None = None


class OutputConfirmationState(BaseModel):
    model_config = ConfigDict(extra='ignore')

    confirmed: bool = False
    confirmed_at: str | None = None
    note: str | None = None
    confirm_video: bool = False
    confirm_draft: bool = False


class ConfirmationsState(BaseModel):
    """Separate human confirmation gates: images, script, and final output."""

    model_config = ConfigDict(extra='ignore')

    images: ImageConfirmationState = Field(
        default_factory=ImageConfirmationState
    )
    script: ScriptConfirmationState = Field(
        default_factory=ScriptConfirmationState
    )
    output: OutputConfirmationState = Field(
        default_factory=OutputConfirmationState
    )


class RemoteTaskRecord(BaseModel):
    """Persisted remote/async task reference used for claim before re-bill."""

    model_config = ConfigDict(extra='ignore')

    step: str
    task_id: str
    request_id: str = ''
    provider: str = ''
    status: str = 'submitted'
    input_hash: str = ''
    output_path: str | None = None
    message: str | None = None
    created_at: str = ''
    updated_at: str = ''
    checked_at: str | None = None


class RecoveryInfo(BaseModel):
    """Restart scan & recovery claim summary."""

    model_config = ConfigDict(extra='ignore')

    needs_recovery: bool = False
    recovered_at: str | None = None
    claim_action: str | None = None
    detail: str | None = None


VideoWritebackStatusLiteral = Literal[
    'idle',
    'running',
    'succeeded',
    'human_required',
    'failed',
]


class TaobaoVideoValidationOut(BaseModel):
    """ffprobe-backed validation outcome against Taobao main-video rules."""

    model_config = ConfigDict(extra='ignore')

    ok: bool = False
    video_rel_path: str | None = None
    resolved_aspect: str | None = None
    meta: MediaMetadataOut | None = None
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    checked_at: str = ''


class VideoWritebackState(BaseModel):
    """Persisted state of publishing the project video to Qianniu."""

    model_config = ConfigDict(extra='ignore')

    status: VideoWritebackStatusLiteral = 'idle'
    step: str = ''
    store_id: str | None = None
    item_id: str | None = None
    video_rel_path: str | None = None
    muse_group_id: str | None = None
    video_id: str | None = None
    video_url: str | None = None
    audit_status: str | None = None
    before_video_ids: list[str] = Field(default_factory=list)
    observed_video_ids: list[str] = Field(default_factory=list)
    readback_verified: bool = False
    human_required: bool = False
    punish_url: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    validation: TaobaoVideoValidationOut | None = None
    started_at: str | None = None
    completed_at: str | None = None
    updated_at: str | None = None


class VideoProjectOut(BaseModel):
    """Full persisted state of a Taobao main-image video project."""

    model_config = ConfigDict(extra='ignore')

    id: str
    store_id: str | None = None
    item_id: str | None = None
    title: str
    product_name: str
    selling_points: list[str] = Field(default_factory=list)
    pain_points: list[str] = Field(default_factory=list)
    aspect_ratio: AspectRatioLiteral = '3:4'
    resolution: ResolutionLiteral = '1080p'
    style: str = '现代极简商业风'
    strategy_id: str = 'auto'
    preset_slot_id: str = 'main_01'
    prompt_mode: PromptModeLiteral = 'taobao_storyboard'
    creative_prompt_key: str = 'taobao_storyboard_adapter'
    has_spoken_line: bool = True
    status: ProjectStatus = ProjectStatus.DRAFT
    current_step: str = ''
    completed_steps: list[str] = Field(default_factory=list)
    assets: list[ProductAssetOut] = Field(default_factory=list)
    confirmations: ConfirmationsState = Field(
        default_factory=ConfirmationsState
    )
    script: ScriptDraftState = Field(default_factory=ScriptDraftState)
    tts: TtsState = Field(default_factory=TtsState)
    video: VideoState = Field(default_factory=VideoState)
    draft: DraftState = Field(default_factory=DraftState)
    grid: GridReferenceState = Field(default_factory=GridReferenceState)
    characters: CharacterSheetBoardState = Field(
        default_factory=CharacterSheetBoardState
    )
    stage6_template: Stage6TemplateState = Field(
        default_factory=Stage6TemplateState
    )
    writeback: VideoWritebackState = Field(default_factory=VideoWritebackState)
    remote_tasks: dict[str, RemoteTaskRecord] = Field(default_factory=dict)
    recovery_info: RecoveryInfo = Field(default_factory=RecoveryInfo)
    source_url: str | None = None
    muse: dict[str, Any] | None = None
    acoustic_analysis: dict[str, Any] | None = None
    last_error: str | None = None
    created_at: str = ''
    updated_at: str = ''


class CreateProjectFromItemRequest(BaseModel):
    """Start a video project from a workbench item (store + item required)."""

    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    store_id: str | None = Field(default=None, max_length=64)
    item_id: str | None = Field(default=None, max_length=64)
    title: str = Field(default='', max_length=120)
    reuse_existing: bool = False
    product_name: str = Field(default='', max_length=120)
    selling_points: list[str] = Field(default_factory=list, max_length=10)
    pain_points: list[str] = Field(default_factory=list, max_length=10)
    aspect_ratio: AspectRatioLiteral = '3:4'
    resolution: ResolutionLiteral = '1080p'
    style: str = Field(default='现代极简商业风', max_length=80)
    strategy_id: str = Field(default='auto', max_length=32)
    preset_slot_id: str = Field(default='main_01', max_length=32)
    prompt_mode: PromptModeLiteral = 'taobao_storyboard'
    has_spoken_line: bool = True


class CreateProjectRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    title: str = Field(min_length=1, max_length=120)
    product_name: str = Field(default='', max_length=120)
    store_id: str | None = Field(default=None, max_length=64)
    item_id: str | None = Field(default=None, max_length=64)
    selling_points: list[str] = Field(default_factory=list, max_length=10)
    pain_points: list[str] = Field(default_factory=list, max_length=10)
    aspect_ratio: AspectRatioLiteral = '3:4'
    resolution: ResolutionLiteral = '1080p'
    style: str = Field(default='现代极简商业风', max_length=80)
    strategy_id: str = Field(default='auto', max_length=32)
    preset_slot_id: str = Field(default='main_01', max_length=32)
    prompt_mode: PromptModeLiteral = 'taobao_storyboard'
    creative_prompt_key: str = Field(
        default='taobao_storyboard_adapter', max_length=64
    )
    has_spoken_line: bool = True


class AddLocalAssetRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    path: str = Field(min_length=1, max_length=512)


class ConfirmImagesRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    asset_ids: list[str] = Field(default_factory=list)
    note: str | None = Field(default=None, max_length=300)


class RecommendStrategiesRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    product_name: str = ''
    selling_points: list[str] = Field(default_factory=list)
    pain_points: list[str] = Field(default_factory=list)
    content_type: str = ''
    video_style: str = ''
    overall_tone: str = ''


class GenerateScriptRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    model: str | None = Field(default=None, max_length=120)
    strategy_id: str | None = Field(default=None, max_length=32)
    preset_slot_id: str | None = Field(default=None, max_length=32)
    style: str | None = Field(default=None, max_length=80)
    prompt_mode: PromptModeLiteral | None = None
    creative_prompt_key: str | None = Field(default=None, max_length=64)
    has_spoken_line: bool | None = None
    aspect_ratio: AspectRatioLiteral | None = None
    selling_points: list[str] | None = None
    pain_points: list[str] | None = None
    extra_instructions: str = Field(default='', max_length=800)
    repair_max_rounds: int | None = Field(default=None, ge=0, le=4)
    force_recreate: bool = False


class UpdateScriptRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    summary: str = Field(default='', max_length=1000)
    voiceover_script: str = Field(default='', max_length=4000)
    shots: list[StoryboardShot] = Field(default_factory=list, max_length=20)


class ConfirmScriptRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    note: str | None = Field(default=None, max_length=300)


class GenerateTtsRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    voice: str = Field(default='zh-CN-XiaoxiaoNeural', max_length=80)
    rate: str = Field(default='+0%', max_length=16)
    force_recreate: bool = False


class ComposeVideoRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    mode: Literal['auto', 'carousel', 'static'] = 'auto'
    aspect_ratio: AspectRatioLiteral | None = None
    resolution: ResolutionLiteral | None = None
    fps: int = Field(default=30, ge=15, le=60)
    default_shot_duration: float = Field(default=3.0, ge=1.0, le=15.0)
    include_audio: bool = True
    force_recreate: bool = False


class Stage7SubmitRequest(BaseModel):
    """Single-project remote video submission (the original Stage 7 dialog)."""

    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    model: str = Field(
        default='seedance-2.5',
        min_length=1,
        max_length=80,
        pattern=r'^[A-Za-z0-9._:-]{1,80}$',
    )
    ratio: str = Field(default='9:16', min_length=1, max_length=16)
    duration: str = Field(default='10', min_length=1, max_length=8)

    @field_validator('model')
    @classmethod
    def _reject_dotdot_model(cls, value: str) -> str:
        if '..' in value:
            raise ValueError('model contains invalid sequence')
        return value


class CreateDraftRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    draft_name: str = Field(default='', max_length=80)
    mode: Literal['auto', 'seedance', 'muse'] = 'auto'
    export_zip: bool = True
    install_into_editor: bool = False
    allow_replace: bool = False
    force_recreate: bool = False


class ConfirmOutputRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    confirm_video: bool = True
    confirm_draft: bool = True
    note: str | None = Field(default=None, max_length=300)


class ProbeMediaRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    path: str = Field(min_length=1, max_length=512)


class ClaimRemoteTaskRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    step: str = Field(default='', max_length=32)


class RecoveryScanResponse(BaseModel):
    model_config = ConfigDict(extra='ignore')

    scanned_count: int
    recovered_count: int
    unfinished_projects: list[VideoProjectOut]
    actions: list[dict[str, Any]] = Field(default_factory=list)


class PublishVideoRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    upload_channel: Literal['page', 'direct'] = 'page'

    store_id: str | None = Field(default=None, max_length=64)
    item_id: str | None = Field(default=None, max_length=64)
    muse_group_id: str | None = Field(default=None, max_length=64)


class VideoWritebackStatusResponse(BaseModel):
    model_config = ConfigDict(extra='ignore')

    direct_available: bool = False

    project: VideoProjectOut
    writeback: VideoWritebackState
    validation: TaobaoVideoValidationOut
    can_publish: bool
    block_reason: str | None = None
    block_code: str | None = None
    edit_url: str | None = None
    challenge_action_url: str | None = None


class AcousticSegmentIn(BaseModel):
    model_config = ConfigDict(extra='ignore')

    start: float | str = 0.0
    end: float | str = 0.0
    text: str = ''


class AnalyzeAcousticRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    path: str = Field(min_length=1, max_length=512)
    project_id: str | None = Field(default=None, max_length=64)
    srt_text: str = Field(default='', max_length=64000)
    segments: list[AcousticSegmentIn] = Field(default_factory=list, max_length=200)
    slice_seconds: float = Field(default=3.0, ge=0.5, le=30.0)


class AnalyzeProjectAcousticRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    source: Literal['auto', 'tts', 'video'] = 'auto'
    slice_seconds: float = Field(default=3.0, ge=0.5, le=30.0)


class AcousticSentenceOut(BaseModel):
    model_config = ConfigDict(extra='ignore')

    sentence_id: str
    start_sec: str
    end_sec: str
    duration_sec: str
    f0_hz: float
    gender: str
    speaker_source: str
    voice_id: str
    speaking_style: str = ''
    audio_emotion: str = ''
    emotion_intensity: str = ''
    speech_pace: str = ''
    continuity: str = ''
    text: str = ''


class AcousticAnalysisResponse(BaseModel):
    model_config = ConfigDict(extra='ignore')

    source_name: str
    duration_sec: float = 0.0
    has_dialogue: bool = False
    dialogue_type: str = '未知'
    sentences: list[AcousticSentenceOut] = Field(default_factory=list)
    summary: str = ''
    project_id: str | None = None


class ImportMuseLocalRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    video_path: str = Field(min_length=1, max_length=512)
    srt_path: str | None = Field(default=None, max_length=512)
    group_id: str | None = Field(default=None, max_length=64)
