import uuid

from sqlalchemy import JSON, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class RequestLog(Base):
    __tablename__ = 'request_logs'
    __table_args__ = (
        Index('ix_request_logs_started_at', 'started_at_ms', 'id'),
        Index('ix_request_logs_status_started_at', 'status', 'started_at_ms'),
    )

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4())
    )
    kind: Mapped[str] = mapped_column(String, default='call')
    started_at_ms: Mapped[int] = mapped_column(Integer)
    duration_ms: Mapped[int] = mapped_column(Integer)
    gateway: Mapped[str] = mapped_column(String)
    model: Mapped[str] = mapped_column(String)
    operation: Mapped[str] = mapped_column(String)
    status: Mapped[str] = mapped_column(String)
    http_status: Mapped[int | None] = mapped_column(Integer)
    error_summary: Mapped[str | None] = mapped_column(String)
    request_summary: Mapped[dict] = mapped_column(JSON)
