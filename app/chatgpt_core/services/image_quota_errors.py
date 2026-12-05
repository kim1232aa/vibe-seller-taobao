from __future__ import annotations

from typing import Any

IMAGE_QUOTA_ERROR_MARKERS = (
    'no available image quota',
    'insufficient_quota',
    'insufficient quota',
)


def is_image_quota_unavailable(exc: Any) -> bool:
    current = exc
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        message = str(current or '').lower()
        if any(marker in message for marker in IMAGE_QUOTA_ERROR_MARKERS):
            return True
        current = getattr(current, '__cause__', None) or getattr(
            current,
            '__context__',
            None,
        )
    return False
