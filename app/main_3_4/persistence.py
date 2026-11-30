"""SQLite models owned by the main-image workbench."""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import JSON, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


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
