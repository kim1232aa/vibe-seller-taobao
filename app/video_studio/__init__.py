"""Taobao main-image video studio workbench package."""

from __future__ import annotations

__all__ = ['VideoStudioError']


class VideoStudioError(RuntimeError):
    """Structured domain error for the video studio module."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status_code: int = 400,
        retryable: bool = False,
        upstream_message: str = '',
        detail: dict | None = None,
    ) -> None:
        self.code = code
        self.message = message
        self.status_code = status_code
        self.retryable = retryable
        self.upstream_message = upstream_message
        self.detail_extra = detail or {}
        super().__init__(message)
