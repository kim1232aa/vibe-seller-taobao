"""Independent session-based Free Studio (文生图/图生图) workbench."""

from __future__ import annotations


class FreeStudioError(RuntimeError):
    """Structured error raised by Free Studio operations."""

    def __init__(
        self, code: str, message: str, *, status_code: int = 400
    ) -> None:
        self.code = code
        self.message = message
        self.status_code = status_code
        super().__init__(f'{code}: {message}')
