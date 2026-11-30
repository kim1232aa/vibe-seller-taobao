"""SQLite models owned by the main-image workbench."""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import JSON, ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base
from app.text_utils import SafeText


class Main34BatchJob(Base):
    __tablename__ = 'main_3_4_batch_jobs'
    __table_args__ = (
        Index('ix_main_3_4_batch_owner', 'store_id', 'user_id', 'created_at'),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True)
    store_id: Mapped[str] = mapped_column(
        ForeignKey('stores.id', ondelete='CASCADE')
    )
    user_id: Mapped[str] = mapped_column(
        ForeignKey('users.id', ondelete='CASCADE')
    )
    status: Mapped[str] = mapped_column(String, index=True)
    items: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    options: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[str] = mapped_column(
        String, default=lambda: datetime.now(UTC).isoformat()
    )


class Main34MaterialRecord(Base):
    __tablename__ = 'main_3_4_material_records'

    store_id: Mapped[str] = mapped_column(
        ForeignKey('stores.id', ondelete='CASCADE'), primary_key=True
    )
    entry: Mapped[str] = mapped_column(String, primary_key=True)
    item_id: Mapped[str] = mapped_column(String, primary_key=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)
    fetched_at: Mapped[str] = mapped_column(String)


class Main34MaterialPage(Base):
    __tablename__ = 'main_3_4_material_pages'

    store_id: Mapped[str] = mapped_column(
        ForeignKey('stores.id', ondelete='CASCADE'), primary_key=True
    )
    entry: Mapped[str] = mapped_column(String, primary_key=True)
    requested_size: Mapped[int] = mapped_column(primary_key=True)
    page: Mapped[int] = mapped_column(primary_key=True)
    item_ids: Mapped[list[str]] = mapped_column(JSON)
    page_size: Mapped[int]
    total: Mapped[int]
    fetched_at: Mapped[str] = mapped_column(String)


class Main34ScanJob(Base):
    __tablename__ = 'main_3_4_scan_jobs'
    __table_args__ = (
        Index('ix_main_3_4_scan_store_created', 'store_id', 'created_at'),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True)
    store_id: Mapped[str] = mapped_column(
        ForeignKey('stores.id', ondelete='CASCADE'), index=True
    )
    user_id: Mapped[str] = mapped_column(
        ForeignKey('users.id', ondelete='CASCADE')
    )
    status: Mapped[str] = mapped_column(String, index=True)
    phase: Mapped[str] = mapped_column(String, default='preparing')
    mode: Mapped[str] = mapped_column(String, default='auto')
    start_page: Mapped[int] = mapped_column(Integer, default=1)
    last_completed_page: Mapped[int | None] = mapped_column(
        Integer, nullable=True
    )
    next_page: Mapped[int | None] = mapped_column(Integer, nullable=True)
    pages_scanned: Mapped[int] = mapped_column(Integer, default=0)
    total_items: Mapped[int | None] = mapped_column(Integer, nullable=True)
    page_size: Mapped[int] = mapped_column(Integer, default=20)
    persisted_count: Mapped[int] = mapped_column(Integer, default=0)
    gate_resolution: Mapped[str | None] = mapped_column(String, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String, nullable=True)
    detail: Mapped[str | None] = mapped_column(SafeText, nullable=True)
    created_at: Mapped[str] = mapped_column(
        String, default=lambda: datetime.now(UTC).isoformat()
    )
    updated_at: Mapped[str] = mapped_column(
        String, default=lambda: datetime.now(UTC).isoformat()
    )
    completed_at: Mapped[str | None] = mapped_column(String, nullable=True)
