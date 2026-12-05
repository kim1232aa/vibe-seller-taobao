"""Bounded diagnostics and explicit receipts for private endpoint attempts."""

from collections.abc import Mapping
import json
import logging
from typing import Any

from app.taobao_publish.submit_endpoints import diagnostic_body

logger = logging.getLogger(__name__)


def response_excerpt(
    data: Any,
    redactions: Mapping[str, str] | None = None,
) -> str:
    try:
        text = (
            data
            if isinstance(data, str)
            else json.dumps(
                data,
                ensure_ascii=False,
                default=lambda _value: '[unsupported]',
            )
        )
    except (ValueError, RecursionError):
        return '[unreadable_response]'
    return diagnostic_body(text, redactions or {})[:1000]


def endpoint_status(
    endpoint: str,
    status: str,
    *,
    called: bool = False,
    fallback_reason: str | None = None,
    **detail: Any,
) -> dict[str, Any]:
    unverified = status not in ('parsed', 'empty', 'accepted')
    logger.info(
        'private_endpoint endpoint=%s status=%s called=%s '
        'unverified=%s fallback_reason=%s',
        endpoint,
        status,
        called,
        unverified,
        fallback_reason,
    )
    return {
        **detail,
        'endpoint': endpoint,
        'status': status,
        'called': called,
        'unverified': unverified,
        'platform_verified': False,
        'fallback_reason': fallback_reason,
    }
