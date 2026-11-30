"""Per store, per category default values for required category props.

Mirrors the reference app's ``默认属性`` settings: when a collected item
does not carry one of the publish page's required category attributes,
these user-configured values are applied instead. The system never
invents a value on its own.
"""

from datetime import UTC, datetime
import uuid

from sqlalchemy import String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class StoreCategoryProps(Base):
    __tablename__ = 'store_category_props'
    __table_args__ = (
        UniqueConstraint(
            'store_id', 'category_id', name='uq_store_category_props'
        ),
    )

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4())
    )
    store_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    category_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    props_json: Mapped[str] = mapped_column(Text, nullable=False, default='{}')
    updated_at: Mapped[str] = mapped_column(
        String, nullable=False, default=lambda: datetime.now(UTC).isoformat()
    )
