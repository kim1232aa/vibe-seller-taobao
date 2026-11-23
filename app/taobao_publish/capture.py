"""Passive, opt-in observations of adapter payload shapes (never values)."""

from collections.abc import Callable, Iterable
from enum import StrEnum
from itertools import islice
import logging
import re
from typing import Literal
from urllib.parse import urlsplit

from pydantic import JsonValue

from app.taobao_publish.models import DomainModel

logger = logging.getLogger(__name__)


class ProbeKind(StrEnum):
    ITEM_CREATE = 'item_create'
    ITEM_EDIT = 'item_edit'
    PICTURE_UPLOAD = 'picture_upload'
    VIDEO_INIT = 'video_init'
    VIDEO_QUERY = 'video_query'
    SKU_PATH_MAP = 'sku_path_map'


class EndpointShape(DomainModel):
    scheme: Literal['http', 'https']
    path_depth: int
    has_query: bool


class ProbeCapture(DomainModel):
    kind: ProbeKind
    endpoint: EndpointShape | None
    request_shape: JsonValue
    response_shape: JsonValue


_FIELD_NAME = re.compile(r'[a-zA-Z_][a-zA-Z0-9_-]{0,63}')
_SENSITIVE_FIELD = re.compile(
    r'cookie|auth|password|passwd|token|secret|signature|credential|apikey|'
    r'session|nickname|storeid|shopid|sellerid|xsign|bearer',
    re.IGNORECASE,
)


class ProbeRegistry:
    """One optional sink per operation. Registration never starts a capture.

    Only trusted adapter code may name structural fields. Never derive the
    allowlist from a payload. Unlisted keys and every raw value are discarded
    before a sink is called. Host, path contents, and query are not forwarded.
    """

    def __init__(self, *, structural_fields: Iterable[str] = ()) -> None:
        self._fields = frozenset(
            field
            for field in structural_fields
            if _FIELD_NAME.fullmatch(field)
            and not _SENSITIVE_FIELD.search(re.sub(r'[_-]', '', field))
        )
        self._sinks: dict[ProbeKind, Callable[[ProbeCapture], None]] = {}

    def register(
        self, kind: ProbeKind, sink: Callable[[ProbeCapture], None]
    ) -> None:
        self._sinks[kind] = sink

    def record(
        self,
        kind: ProbeKind,
        *,
        url: str | None = None,
        request: object = None,
        response: object = None,
    ) -> ProbeCapture:
        capture = ProbeCapture(
            kind=kind,
            endpoint=_endpoint_shape(url),
            request_shape=_payload_shape(request, self._fields),
            response_shape=_payload_shape(response, self._fields),
        )
        sink = self._sinks.get(capture.kind)
        if sink is not None:
            try:
                sink(capture)
            except Exception:
                logger.warning('Taobao probe sink failed: %s', capture.kind)
        return capture


def _endpoint_shape(url: str | None) -> EndpointShape | None:
    if not url:
        return None
    try:
        parsed = urlsplit(url)
        if parsed.scheme not in ('http', 'https') or not parsed.hostname:
            return None
    except ValueError:
        return None
    return EndpointShape(
        scheme=parsed.scheme,
        path_depth=sum(bool(part) for part in parsed.path.split('/')),
        has_query=bool(parsed.query),
    )


def _payload_shape(value: object, fields: frozenset[str]) -> JsonValue:
    remaining = 128

    def shape(node: object, depth: int) -> JsonValue:
        nonlocal remaining
        if not remaining or depth > 6:
            return 'truncated'
        remaining -= 1
        if node is None:
            return 'null'
        if isinstance(node, bool):
            return 'boolean'
        if isinstance(node, int | float):
            return 'number'
        if isinstance(node, str):
            return 'string'
        if isinstance(node, list | tuple):
            return {
                'type': 'array',
                'length': len(node),
                'items': [shape(item, depth + 1) for item in islice(node, 16)],
            }
        if isinstance(node, dict):
            named: dict[str, JsonValue] = {}
            unnamed: list[JsonValue] = []
            for key, item in islice(node.items(), 16):
                child = shape(item, depth + 1)
                if isinstance(key, str) and key in fields:
                    named[key] = child
                else:
                    unnamed.append(child)
            return {
                'type': 'object',
                'field_count': len(node),
                'fields': named,
                'unnamed': unnamed,
            }
        return 'opaque'

    return shape(value, 0)
