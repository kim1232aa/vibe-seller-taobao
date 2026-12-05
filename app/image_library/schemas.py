from __future__ import annotations

from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints, field_validator

TagName = Annotated[
    str, StringConstraints(strip_whitespace=True, max_length=64)
]


class SetTagsRequest(BaseModel):
    tags: list[TagName] = Field(default_factory=list, max_length=32)

    @field_validator('tags')
    @classmethod
    def normalize_tags(cls, tags: list[str]) -> list[str]:
        if any(any(ord(c) < 32 for c in tag) for tag in tags):
            raise ValueError('标签不能含控制字符')
        return list(dict.fromkeys(tag for tag in tags if tag))


class TagRequest(BaseModel):
    tag: TagName = Field(min_length=1)

    @field_validator('tag')
    @classmethod
    def validate_tag(cls, tag: str) -> str:
        if any(ord(c) < 32 for c in tag):
            raise ValueError('标签不能含控制字符')
        return tag


class DownloadRequest(BaseModel):
    image_ids: list[Annotated[str, Field(min_length=1, max_length=256)]] = (
        Field(min_length=1, max_length=100)
    )


class SetFavoriteRequest(BaseModel):
    favorite: bool


SourceFilter = Literal[
    '', 'main34', 'material', 'buyershow', 'free_studio', 'imported'
]
ReviewFilter = Literal[
    '',
    'unreviewed',
    'pending_human',
    'approved',
    'ai_rejected',
    'human_rejected',
]


class ImageFilters(BaseModel):
    store_id: str = ''
    source: SourceFilter = ''
    review_status: ReviewFilter = ''
    start_date: date | None = None
    end_date: date | None = None
    timezone_offset: int = Field(480, ge=-720, le=840)
    tag: list[str] = Field(default_factory=list)
    q: str = ''
    prompt_only: bool = False
    favorites_only: bool = False
    offset: int = Field(0, ge=0)
    limit: int = Field(24, ge=1, le=100)
