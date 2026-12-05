"""Local Muse workflow and segment state."""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from app.muse import MuseError

SEGMENT_INDICES = (1, 2, 3)
SEGMENT_DURATION = 10
SHOTS_PER_SEGMENT = 3
GROUP_ID_PATTERN = re.compile(r'^vgrp_[0-9a-fA-F]{32}$')

MuseRatio = Literal['9:16', '16:9', '1:1']
GroupStatus = Literal[
    'preparing',
    'submitting',
    'queued',
    'processing',
    'paused',
    'completed',
    'active',
    'error',
]
SegmentStatus = Literal['idle', 'running', 'done', 'error']


def validate_group_id(group_id: str) -> str:
    if not isinstance(group_id, str) or not GROUP_ID_PATTERN.fullmatch(
        group_id
    ):
        raise MuseError(
            'INVALID_MUSE_GROUP_ID',
            'Muse 组 ID 必须为 vgrp_ 和 32 位十六进制字符',
        )
    return group_id


def validate_segment_index(index: int) -> int:
    if type(index) is not int or index not in SEGMENT_INDICES:
        raise MuseError('INVALID_MUSE_SEGMENT', 'Muse 片段编号必须为 1、2 或 3')
    return index


class MuseSegmentRequest(BaseModel):
    prompt: str = Field(min_length=1)
    images: list[str]
    duration: Literal[10] = SEGMENT_DURATION
    ratio: MuseRatio
    resolution: str = Field(min_length=1)


class _State(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)


class MuseIssue(_State):
    code: str
    message: str


class MuseSegmentState(_State):
    segment_index: int = Field(ge=1, le=3)
    time_range: str = ''
    status: SegmentStatus = 'idle'
    job_id: str | None = None
    task_id: str | None = None
    prompt: str = ''
    spoken_text: str = ''
    storyboard_files: list[str] = Field(default_factory=list)
    character_image_ids: list[str] = Field(default_factory=list)
    product_image_ids: list[str] = Field(default_factory=list)
    custom_image_files: list[str] = Field(default_factory=list)
    style_tail_file: str | None = None
    sent_reference_files: list[str] = Field(default_factory=list)
    references_configured: bool = Field(default=False, exclude=True)
    video_file: str | None = None
    srt_file: str | None = None
    actual_duration_sec: float | None = None
    has_audio: bool | None = None
    whisper_status: str | None = None
    transcript: str | None = None
    error: str | None = None
    error_code: str | None = None
    updated_at: str | None = None


def new_segment(index: int) -> MuseSegmentState:
    validate_segment_index(index)
    return MuseSegmentState(
        segment_index=index,
        time_range=f'{(index - 1) * SEGMENT_DURATION}-{index * SEGMENT_DURATION}s',
    )


class MuseGroupRun(_State):
    id: str | None = None
    status: GroupStatus = 'preparing'
    idempotency_key: str | None = Field(default=None, exclude=True, repr=False)
    gateway_identity: str | None = Field(default=None, exclude=True, repr=False)
    created_at: str | None = None
    updated_at: str | None = None


class MuseMergeState(_State):
    status: SegmentStatus = 'idle'
    video_file: str | None = None
    srt_file: str | None = None
    quality_report_file: str | None = None
    total_duration: float | None = None
    width: int | None = None
    height: int | None = None
    error: str | None = None
    error_code: str | None = None


class MuseWorkflowState(_State):
    project_id: str
    run_id: str | None = None
    status: Literal[
        'stage6_required', 'idle', 'generating', 'done', 'error'
    ] = 'idle'
    ratio: MuseRatio = '9:16'
    run_ratio: MuseRatio | None = None
    resolution: str = '1080p'
    segments: dict[int, MuseSegmentState] = Field(
        default_factory=lambda: {i: new_segment(i) for i in SEGMENT_INDICES}
    )
    manual_segments: dict[int, MuseSegmentState] = Field(default_factory=dict)
    group: MuseGroupRun | None = None
    merge: MuseMergeState = Field(default_factory=MuseMergeState)
    fallback: MuseIssue | None = None
    error: str | None = None
    error_code: str | None = None
    updated_at: str | None = None
