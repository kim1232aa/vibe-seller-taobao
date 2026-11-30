"""Persistence models for collected source items and per-store publish logs."""

from __future__ import annotations

from datetime import UTC, datetime
import uuid

from sqlalchemy import ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base
from app.text_utils import SafeText


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


class CollectedItem(Base):
    """Persisted full-detail record for one collected product link."""

    __tablename__ = 'collected_items'
    __table_args__ = (
        UniqueConstraint(
            'platform',
            'item_id',
            name='uq_collected_item_platform_item',
        ),
    )

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4())
    )
    platform: Mapped[str] = mapped_column(
        String, nullable=False, default='taobao', index=True
    )
    item_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    source_url: Mapped[str] = mapped_column(
        SafeText, nullable=False, default='', index=True
    )
    canonical_url: Mapped[str] = mapped_column(
        SafeText, nullable=False, default='', index=True
    )
    collect_store_id: Mapped[str | None] = mapped_column(
        String,
        ForeignKey('stores.id', ondelete='SET NULL'),
        nullable=True,
        index=True,
    )
    collect_store_name: Mapped[str | None] = mapped_column(
        SafeText, nullable=True
    )
    title: Mapped[str] = mapped_column(SafeText, nullable=False, default='')
    price: Mapped[str | None] = mapped_column(String, nullable=True)
    origin_price: Mapped[str | None] = mapped_column(String, nullable=True)
    category_id: Mapped[str | None] = mapped_column(String, nullable=True)
    shop_name: Mapped[str | None] = mapped_column(SafeText, nullable=True)
    seller_nick: Mapped[str | None] = mapped_column(SafeText, nullable=True)
    images_json: Mapped[str] = mapped_column(
        SafeText, nullable=False, default='[]'
    )
    images_3_4_json: Mapped[str] = mapped_column(
        SafeText, nullable=False, default='[]'
    )
    sku_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    raw_source: Mapped[str | None] = mapped_column(String, nullable=True)
    # Full un-simplified normalised detail JSON (44+ fields, SKU/prop trees).
    detail_json: Mapped[str] = mapped_column(
        SafeText, nullable=False, default='{}'
    )
    collect_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1
    )
    collected_at: Mapped[str] = mapped_column(
        String, nullable=False, default=_now_iso, index=True
    )
    updated_at: Mapped[str] = mapped_column(
        String, nullable=False, default=_now_iso
    )


class PublishRecord(Base):
    """Per-store publish attempt and outcome tied to a collected link."""

    __tablename__ = 'publish_records'

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4())
    )
    collected_item_id: Mapped[str] = mapped_column(
        String,
        ForeignKey('collected_items.id', ondelete='CASCADE'),
        nullable=False,
        index=True,
    )
    store_id: Mapped[str] = mapped_column(
        String,
        ForeignKey('stores.id', ondelete='CASCADE'),
        nullable=False,
        index=True,
    )
    store_name: Mapped[str] = mapped_column(
        SafeText, nullable=False, default=''
    )
    source_platform: Mapped[str] = mapped_column(
        String, nullable=False, default='taobao', index=True
    )
    source_item_id: Mapped[str] = mapped_column(
        String, nullable=False, index=True
    )
    source_url: Mapped[str] = mapped_column(
        SafeText, nullable=False, default='', index=True
    )
    canonical_url: Mapped[str] = mapped_column(
        SafeText, nullable=False, default='', index=True
    )
    target_platform: Mapped[str] = mapped_column(
        String, nullable=False, default='taobao'
    )
    endpoint_mode: Mapped[str] = mapped_column(
        String, nullable=False, default='v2'
    )
    target_item_id: Mapped[str | None] = mapped_column(
        String, nullable=True, index=True
    )
    status: Mapped[str] = mapped_column(
        String, nullable=False, default='draft', index=True
    )
    payload_json: Mapped[str] = mapped_column(
        SafeText, nullable=False, default='{}'
    )
    filter_result_json: Mapped[str | None] = mapped_column(
        SafeText, nullable=True
    )
    fix_log_json: Mapped[str | None] = mapped_column(SafeText, nullable=True)
    gate_code: Mapped[str | None] = mapped_column(String, nullable=True)
    error: Mapped[str | None] = mapped_column(SafeText, nullable=True)
    response_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    response_body: Mapped[str | None] = mapped_column(SafeText, nullable=True)
    published_at: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[str] = mapped_column(
        String, nullable=False, default=_now_iso, index=True
    )
    updated_at: Mapped[str] = mapped_column(
        String, nullable=False, default=_now_iso
    )
