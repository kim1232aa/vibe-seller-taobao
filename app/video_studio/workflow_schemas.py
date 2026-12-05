"""Pydantic schemas for Stage 4 grid, character boards & Stage 6 templates."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

AspectRatioValue = Literal['3:4', '1:1', '9:16']
CharacterGenderLiteral = Literal['female', 'male', 'unspecified']
CharacterEthnicityLiteral = Literal[
    'asian',
    'european',
    'american',
    'african',
    'latino',
    'unspecified',
]
CharacterOriginLiteral = Literal[
    'none',
    'own_upload',
    'own_local',
    'synthetic_ai',
]
GridModeLiteral = Literal['none', 'ai_gateway', 'local_collage']

DEFAULT_GRID_REQUIREMENTS = (
    '同一主体与同一目标商品保持外观、材质、配色与比例高度一致；'
    '严格 3×3 九宫格布局，每格画面干净无文字、无水印、无编号角标；'
    '自然真实电商摄影与手机实拍光影质感。'
)

DEFAULT_STAGE6_CONSTRAINTS: list[str] = [
    'UGC 真实感来自看镜头说话与自然手部交互，避免僵硬站桩摆拍',
    '避免标准模特脸、刻意假笑、棚拍硬光与塑料磨皮质感',
    '禁止在视频画面中烧录任何字幕、花字、Logo 或水印（字幕独立走 SRT 轨道）',
    '有口播镜头保持说话人口型完全同步、节奏与时长窗口对齐；纯动作镜头保持无开口与自然环境声',
]


class GridReferenceState(BaseModel):
    """3x3 comprehensive consistency reference frame (stage4/grid)."""

    model_config = ConfigDict(extra='ignore')

    requirements: str = DEFAULT_GRID_REQUIREMENTS
    prompt: str = ''
    aspect_ratio: AspectRatioValue = '3:4'
    model_used: str | None = None
    generation_mode: GridModeLiteral = 'none'
    image_rel_path: str | None = None
    image_url: str | None = None
    download_url: str | None = None
    width: int = 0
    height: int = 0
    size_bytes: int = 0
    shot_count: int = 0
    source_asset_ids: list[str] = Field(default_factory=list)
    include_characters: bool = True
    updated_at: str | None = None
    generated_at: str | None = None


class CharacterProfile(BaseModel):
    """One authorized or synthetic character reference asset (max 4)."""

    model_config = ConfigDict(extra='ignore')

    char_id: str
    name: str
    gender: CharacterGenderLiteral = 'female'
    ethnicity: CharacterEthnicityLiteral = 'asian'
    age_range: str = '25-32岁'
    role_type: str = '主出镜达人'
    description: str = ''
    prompt_preview: str = ''
    source_origin: CharacterOriginLiteral = 'none'
    sheet_rel_path: str | None = None
    sheet_url: str | None = None
    sheet_download_url: str | None = None
    model_used: str | None = None
    width: int = 0
    height: int = 0
    size_bytes: int = 0
    enabled: bool = True
    updated_at: str = ''


class CharacterSheetBoardState(BaseModel):
    """Persisted character discovery & reference sheet board."""

    model_config = ConfigDict(extra='ignore')

    discovery_notes: str = ''
    discovery_model: str | None = None
    discovered_at: str | None = None
    characters: list[CharacterProfile] = Field(default_factory=list)


class Stage6ShotPromptItem(BaseModel):
    """Per-shot English prompt & timeline binding for editors / I2V."""

    model_config = ConfigDict(extra='ignore')

    shot_id: str
    shot_index: int = 1
    start_sec: float = 0.0
    end_sec: float = 3.0
    duration_sec: float = 3.0
    prompt_en: str = ''
    ref_order: str = ''
    lip_sync: str = '无口播'


class Stage6ReferenceOrderItem(BaseModel):
    """One ordered reference file packaged in the Stage 6 reference bundle."""

    model_config = ConfigDict(extra='ignore')

    order: int
    group: Literal['grid', 'product', 'character', 'reverse_frame']
    group_label: str
    label: str
    rel_path: str
    archive_path: str
    exists: bool = True


class Stage6TemplateState(BaseModel):
    """Exportable Stage 6 editor / external I2V production template pack."""

    model_config = ConfigDict(extra='ignore')

    target_model: str = 'seedance-2.5'
    render_mode_note: str = (
        '本机 Stage 7 默认产出 FFmpeg 图片轮播式短视频；'
        '本模板用于交付剪辑师、外包团队或外部 I2V 工具。'
    )
    constraints: list[str] = Field(
        default_factory=lambda: list(DEFAULT_STAGE6_CONSTRAINTS)
    )
    ten_section_prompt: str = ''
    shot_prompts: list[Stage6ShotPromptItem] = Field(default_factory=list)
    checklist_columns: list[str] = Field(default_factory=list)
    checklist_rows: list[dict[str, str]] = Field(default_factory=list)
    checklist_markdown: str = ''
    reference_order: list[Stage6ReferenceOrderItem] = Field(
        default_factory=list
    )
    markdown_rel_path: str | None = None
    markdown_download_url: str | None = None
    pack_zip_rel_path: str | None = None
    pack_zip_download_url: str | None = None
    pack_zip_size_bytes: int = 0
    model_used: str | None = None
    generated_at: str | None = None
    updated_at: str | None = None


class BuildGridPromptRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    requirements: str | None = Field(default=None, max_length=2000)
    aspect_ratio: AspectRatioValue | None = None
    asset_ids: list[str] = Field(default_factory=list, max_length=9)
    include_characters: bool = True


class SaveGridPromptRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    requirements: str = Field(default='', max_length=2000)
    prompt: str = Field(default='', max_length=8000)
    aspect_ratio: AspectRatioValue | None = None
    include_characters: bool = True


class GenerateGridImageRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    mode: Literal['ai', 'local_collage'] = 'ai'
    model: str | None = Field(default=None, max_length=120)
    aspect_ratio: AspectRatioValue | None = None
    requirements: str | None = Field(default=None, max_length=2000)
    prompt: str | None = Field(default=None, max_length=8000)
    asset_ids: list[str] = Field(default_factory=list, max_length=9)
    include_characters: bool = True


class DiscoverCharactersRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    use_ai: bool = False
    model: str | None = Field(default=None, max_length=120)


class SaveCharactersRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    discovery_notes: str = Field(default='', max_length=2000)
    characters: list[CharacterProfile] = Field(
        default_factory=list, max_length=4
    )


class AutoCompleteCharacterRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    model: str | None = Field(default=None, max_length=120)
    custom_prompt: str | None = Field(default=None, max_length=8000)
    gender: CharacterGenderLiteral | None = None
    ethnicity: CharacterEthnicityLiteral | None = None
    description: str | None = Field(default=None, max_length=1000)


class GenerateStage6TemplateRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    target_model: str = Field(default='seedance-2.5', max_length=80)
    constraints: list[str] | None = Field(default=None, max_length=20)
    use_ai: bool = False
    model: str | None = Field(default=None, max_length=120)


class SaveStage6TemplateRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    target_model: str | None = Field(default=None, max_length=80)
    constraints: list[str] = Field(default_factory=list, max_length=20)
    ten_section_prompt: str | None = Field(default=None, max_length=16000)
