"""Typed domain errors for store-growth workflows."""

from __future__ import annotations

from typing import Any


class StoreGrowthError(RuntimeError):
    """Structured error safe to serialize in API responses."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status_code: int = 409,
        details: dict[str, Any] | None = None,
    ) -> None:
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = details or {}
        super().__init__(f'{code}: {message}')
