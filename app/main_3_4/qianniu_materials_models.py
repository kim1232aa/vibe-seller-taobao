"""Pydantic response models for Qianniu material queries."""

from typing import Generic, TypeVar

from pydantic import BaseModel, Field


class MaterialImage(BaseModel):
    url: str
    kind: str | None = None
    status: str | None = None


class MaterialSummary(BaseModel):
    group: str = ''
    name: str = ''
    label: str = ''
    status: str | None = None
    text: str | None = None
    count: int | None = None
    image_url: str | None = None


class MaterialItem(BaseModel):
    item_id: str
    title: str = ''
    status: str | None = None
    cover_url: str | None = None
    price: str | None = None
    materials: list[MaterialImage] = Field(default_factory=list)
    summaries: list[MaterialSummary] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)


class MaterialExperiment(BaseModel):
    task_id: str | None = None
    source: str | None = None
    status: str | None = None
    images_1_1: list[str] = Field(default_factory=list)
    images_3_4: list[str] = Field(default_factory=list)


class MaterialTest(BaseModel):
    task_id: str | None = None
    item_id: str | None = None
    title: str = ''
    item_status: str | None = None
    status: str | None = None
    origin_1_1_url: str | None = None
    origin_3_4_url: str | None = None
    materials: list[MaterialImage] = Field(default_factory=list)
    experiments: list[MaterialExperiment] = Field(default_factory=list)


_Row = TypeVar('_Row', MaterialItem, MaterialTest)


class MaterialPage(BaseModel, Generic[_Row]):
    current_page: int
    page_size: int
    total: int
    items: list[_Row]


class MaterialSlots(BaseModel):
    item_id: str
    square: list[str | None]
    portrait: list[str | None]
