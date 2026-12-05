"""Persistence models for the independent Taobao Material Center workbench."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
import uuid

from sqlalchemy import (
    JSON,
    Boolean,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base
from app.text_utils import SafeText


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


class MaterialCenterItem(Base):
    """Per-item Material Center inventory, references, and copy drafts."""

    __tablename__ = 'material_center_items'
    __table_args__ = (
        UniqueConstraint(
            'store_id',
            'item_id',
            name='uq_material_center_store_item',
        ),
    )

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4())
    )
    store_id: Mapped[str] = mapped_column(
        String,
        ForeignKey('stores.id', ondelete='CASCADE'),
        nullable=False,
        index=True,
    )
    item_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    title: Mapped[str] = mapped_column(SafeText, nullable=False, default='')
    price: Mapped[str | None] = mapped_column(String, nullable=True)
    shelf_status: Mapped[str | None] = mapped_column(
        String, nullable=True, index=True
    )
    cover_url: Mapped[str | None] = mapped_column(SafeText, nullable=True)
    reference_images: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    qianniu_assets: Mapped[dict[str, Any]] = mapped_column(
        JSON, nullable=False, default=dict
    )
    copy_draft: Mapped[dict[str, str]] = mapped_column(
        JSON, nullable=False, default=dict
    )
    status: Mapped[str] = mapped_column(
        String, nullable=False, default='synced', index=True
    )
    last_error: Mapped[str | None] = mapped_column(SafeText, nullable=True)
    last_synced_at: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[str] = mapped_column(
        String, nullable=False, default=_now_iso
    )
    updated_at: Mapped[str] = mapped_column(
        String, nullable=False, default=_now_iso
    )


class MaterialCenterCandidate(Base):
    """One generated, cutout, purified, or uploaded Material Center image."""

    __tablename__ = 'material_center_candidates'

    candidate_id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4())
    )
    center_item_id: Mapped[str] = mapped_column(
        String,
        ForeignKey('material_center_items.id', ondelete='CASCADE'),
        nullable=False,
        index=True,
    )
    store_id: Mapped[str] = mapped_column(
        String,
        ForeignKey('stores.id', ondelete='CASCADE'),
        nullable=False,
        index=True,
    )
    item_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    material_type: Mapped[str] = mapped_column(
        String, nullable=False, index=True
    )
    image_path: Mapped[str] = mapped_column(SafeText, nullable=False)
    image_format: Mapped[str] = mapped_column(
        String, nullable=False, default='jpg'
    )
    width: Mapped[int] = mapped_column(Integer, nullable=False, default=1440)
    height: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=lambda ctx: (
            1920
            if ctx.get_current_parameters().get('target_aspect') == '3:4'
            else 1440
        ),
    )
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    has_alpha: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    target_aspect: Mapped[str] = mapped_column(
        String, nullable=False, default='1:1'
    )
    model: Mapped[str] = mapped_column(String, nullable=False, default='')
    generation_method: Mapped[str] = mapped_column(
        String, nullable=False, default='ai'
    )
    custom_prompt: Mapped[str | None] = mapped_column(SafeText, nullable=True)
    generation_note: Mapped[str | None] = mapped_column(SafeText, nullable=True)
    reference_images: Mapped[list[str]] = mapped_column(
        JSON, nullable=False, default=list
    )
    ai_review: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, nullable=True
    )
    human_review: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, nullable=True
    )
    created_at: Mapped[str] = mapped_column(
        String, nullable=False, default=_now_iso
    )


class MaterialCenterBatchJob(Base):
    """Durable store-isolated multi-item multi-slot batch job."""

    __tablename__ = 'material_center_batch_jobs'
    __table_args__ = (
        Index('ix_mc_batch_store_created', 'store_id', 'created_at'),
    )

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4())
    )
    store_id: Mapped[str] = mapped_column(
        String,
        ForeignKey('stores.id', ondelete='CASCADE'),
        nullable=False,
        index=True,
    )
    user_id: Mapped[str] = mapped_column(
        String, nullable=False, default='', index=True
    )
    status: Mapped[str] = mapped_column(
        String, nullable=False, default='queued', index=True
    )
    only_pending: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True
    )
    stop_requested: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    current_slot_key: Mapped[str | None] = mapped_column(String, nullable=True)
    slot_types: Mapped[list[str]] = mapped_column(
        JSON, nullable=False, default=list
    )
    options: Mapped[dict[str, Any]] = mapped_column(
        JSON, nullable=False, default=dict
    )
    slots: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    error: Mapped[str | None] = mapped_column(SafeText, nullable=True)
    created_at: Mapped[str] = mapped_column(
        String, nullable=False, default=_now_iso
    )
    updated_at: Mapped[str] = mapped_column(
        String, nullable=False, default=_now_iso
    )
    finished_at: Mapped[str | None] = mapped_column(String, nullable=True)
