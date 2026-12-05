"""Persistence models for the Taobao/Tmall 3:4 main-image workbench."""

from datetime import UTC, datetime
import uuid

from sqlalchemy import (
    Boolean,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base
from app.text_utils import SafeText


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


class Main34Item(Base):
    """Per-item workbench state for 3:4 main-image completion."""

    __tablename__ = 'main_3_4_items'
    __table_args__ = (
        UniqueConstraint(
            'store_id',
            'item_id',
            name='uq_main_3_4_item_store_item',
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
    # JSON list of original 1:1 main images observed on scan.
    source_images: Mapped[str] = mapped_column(
        SafeText, nullable=False, default='[]'
    )
    # JSON list of 3:4 main images observed on scan or readback.
    current_3_4_images: Mapped[str] = mapped_column(
        SafeText, nullable=False, default='[]'
    )
    # JSON list of 5 per-slot occupancy records from all_sucai DOM scan.
    slot_occupancy: Mapped[str | None] = mapped_column(SafeText, nullable=True)
    # Shelf state from Qianniu tabs ('on_sale', 'in_stock', 'delisted') or None.
    shelf_status: Mapped[str | None] = mapped_column(
        String, nullable=True, index=True
    )
    # unknown / missing / present. Unknown means the scan did not observe it.
    video_status: Mapped[str] = mapped_column(
        String, nullable=False, default='unknown'
    )
    status: Mapped[str] = mapped_column(
        String, nullable=False, default='unscanned', index=True
    )
    auto_retry_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    last_error: Mapped[str | None] = mapped_column(SafeText, nullable=True)
    last_scanned_at: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[str] = mapped_column(
        String, nullable=False, default=_now_iso
    )
    updated_at: Mapped[str] = mapped_column(
        String, nullable=False, default=_now_iso
    )


class Main34Candidate(Base):
    """One generated or attached 3:4 candidate image for an item."""

    __tablename__ = 'main_3_4_candidates'

    candidate_id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4())
    )
    workbench_item_id: Mapped[str] = mapped_column(
        String,
        ForeignKey('main_3_4_items.id', ondelete='CASCADE'),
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
    slot_index: Mapped[int | None] = mapped_column(
        Integer, nullable=True, index=True
    )
    task_id: Mapped[str | None] = mapped_column(String, nullable=True)
    image_path: Mapped[str] = mapped_column(SafeText, nullable=False)
    prompt_version: Mapped[str] = mapped_column(
        String, nullable=False, default='v1'
    )
    model: Mapped[str] = mapped_column(String, nullable=False, default='')
    generation_method: Mapped[str | None] = mapped_column(String, nullable=True)
    generation_note: Mapped[str | None] = mapped_column(SafeText, nullable=True)
    risk: Mapped[str | None] = mapped_column(String, nullable=True)
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    target_aspect: Mapped[str] = mapped_column(
        String, nullable=False, default='3:4'
    )
    # JSON list of reference image URLs or workspace paths.
    reference_images: Mapped[str] = mapped_column(
        SafeText, nullable=False, default='[]'
    )
    # JSON payload containing deterministic + vision review verdict/reasons.
    ai_review: Mapped[str | None] = mapped_column(SafeText, nullable=True)
    # JSON payload recording explicit human decision and note.
    human_review: Mapped[str | None] = mapped_column(SafeText, nullable=True)
    created_at: Mapped[str] = mapped_column(
        String, nullable=False, default=_now_iso
    )

    @property
    def id(self) -> str:
        return self.candidate_id


class Main34Writeback(Base):
    """Writeback and readback verification ledger for one candidate."""

    __tablename__ = 'main_3_4_writebacks'

    writeback_id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4())
    )
    workbench_item_id: Mapped[str] = mapped_column(
        String,
        ForeignKey('main_3_4_items.id', ondelete='CASCADE'),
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
    candidate_id: Mapped[str] = mapped_column(
        String,
        ForeignKey('main_3_4_candidates.candidate_id', ondelete='CASCADE'),
        nullable=False,
        index=True,
    )
    before_snapshot: Mapped[str] = mapped_column(
        SafeText, nullable=False, default='{}'
    )
    after_snapshot: Mapped[str] = mapped_column(
        SafeText, nullable=False, default='{}'
    )
    status: Mapped[str] = mapped_column(
        String, nullable=False, default='pending_writeback', index=True
    )
    gate_resolution: Mapped[str | None] = mapped_column(String, nullable=True)
    gate_code: Mapped[str | None] = mapped_column(String, nullable=True)
    manual_upload_url: Mapped[str | None] = mapped_column(
        SafeText, nullable=True
    )
    expected_url: Mapped[str | None] = mapped_column(SafeText, nullable=True)
    expected_image_id: Mapped[str | None] = mapped_column(String, nullable=True)
    auto_reupload_allowed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True
    )
    error: Mapped[str | None] = mapped_column(SafeText, nullable=True)
    created_at: Mapped[str] = mapped_column(
        String, nullable=False, default=_now_iso
    )
    updated_at: Mapped[str] = mapped_column(
        String, nullable=False, default=_now_iso
    )

    @property
    def id(self) -> str:
        return self.writeback_id
