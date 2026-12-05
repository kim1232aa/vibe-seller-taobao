from __future__ import annotations

import uuid

from sqlalchemy import ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class ImageLibraryTag(Base):
    __tablename__ = 'image_library_tags'

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4())
    )
    name: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)


class ImageLibraryTagLink(Base):
    __tablename__ = 'image_library_tag_links'
    __table_args__ = (UniqueConstraint('image_id', 'tag_id'),)

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4())
    )
    image_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    tag_id: Mapped[str] = mapped_column(
        String,
        ForeignKey('image_library_tags.id', ondelete='CASCADE'),
        nullable=False,
        index=True,
    )


class ImageLibraryFavorite(Base):
    __tablename__ = 'image_library_favorites'

    user_id: Mapped[str] = mapped_column(String, primary_key=True)
    image_id: Mapped[str] = mapped_column(String, primary_key=True)


class ImageLibraryImport(Base):
    __tablename__ = 'image_library_imports'

    id: Mapped[str] = mapped_column(String, primary_key=True)
    store_id: Mapped[str | None] = mapped_column(String, index=True)
    created_at: Mapped[str] = mapped_column(String, nullable=False)
    width: Mapped[int] = mapped_column(Integer, nullable=False)
    height: Mapped[int] = mapped_column(Integer, nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
