"""Reference-video analysis state, kept separate from editable studio scripts."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

TranscribeMode = Literal['auto', 'model', 'local', 'cloud']


class TranscribeAttempt(BaseModel):
    method: str
    status: Literal['ok', 'skipped', 'failed']
    message: str = ''


class TranscriptSegment(BaseModel):
    start: float = Field(ge=0)
    end: float = Field(ge=0)
    text: str


class TranscriptionResult(BaseModel):
    status: Literal['ok', 'skipped', 'failed']
    method: str = ''
    text: str = ''
    language: str = ''
    segments: list[TranscriptSegment] = Field(default_factory=list)
    message: str = ''
    attempts: list[TranscribeAttempt] = Field(default_factory=list)


class ReferenceFrame(BaseModel):
    shot_id: str
    timestamp_sec: float
    rel_path: str
    preview_url: str = ''


class ReverseResult(BaseModel):
    tables: dict[str, Any]
    markdown: str = ''
    model_used: str = ''
    duration_sec: float = 0
    transcription: TranscriptionResult | None = None
    frames: list[ReferenceFrame] = Field(default_factory=list)
    repair_rounds_used: int = 0
    attempts: list[dict[str, Any]] = Field(default_factory=list)
    asset_ids: list[str] = Field(default_factory=list)
    input_hash: str = ''
    batch_request_hash: str = ''
    created_at: str = ''


class ReverseOptions(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    batch_enabled: bool = False
    model: str | None = Field(default=None, max_length=120)
    transcribe_mode: TranscribeMode = 'auto'
    cloud_model: str = Field(default='whisper-1', min_length=1, max_length=120)
    local_model: str = Field(default='base', min_length=1, max_length=80)
    language: str | None = Field(default=None, max_length=30)
    repair_max_rounds: int = Field(default=2, ge=0, le=4)


class ReferenceSource(BaseModel):
    filename: str
    rel_path: str
    sha256: str


class ReverseState(BaseModel):
    options: ReverseOptions = Field(default_factory=ReverseOptions)
    reference: ReferenceSource | None = None
    stage1: ReverseResult | None = None
    stage2: ReverseResult | None = None
    transcription: TranscriptionResult | None = None
    last_error: str = ''
    last_issues: list[dict[str, Any]] = Field(default_factory=list)
    updated_at: str = ''


class ReverseRunRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    path: str | None = Field(default=None, max_length=512)
    options: ReverseOptions | None = None


class MigrateRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    model: str | None = Field(default=None, max_length=120)
    product_facts: str = Field(default='', max_length=12000)
    asset_ids: list[str] = Field(default_factory=list, max_length=9)
    repair_max_rounds: int = Field(default=2, ge=0, le=4)


class ApplyMigrationRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')

    asset_ids: list[str] = Field(default_factory=list, max_length=9)
