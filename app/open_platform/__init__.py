"""Optional publish channels on the vendors' own open platforms.

Each adapter talks only to the official gateway and takes an injected
:class:`~app.open_platform.base.Transport`, so tests (and the publish
UI) can run without a socket. The read-only settings router is defined
in ``app.routers.open_platform``; publishing is not exposed there.
"""

from __future__ import annotations

from app.open_platform.base import (
    CategoryNode,
    Credentials,
    GatewayError,
    PropOption,
    PropValue,
    PublishPayload,
    PublishResult,
    Sku,
    Transport,
)

__all__ = [
    'CategoryNode',
    'Credentials',
    'GatewayError',
    'PropOption',
    'PropValue',
    'PublishPayload',
    'PublishResult',
    'Sku',
    'Transport',
]
