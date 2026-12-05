from __future__ import annotations

import base64
from collections.abc import Callable, Iterator
import re
from typing import Any
from urllib.parse import urljoin

from .errors import ImageGenerationError

IMAGE_B64_KEYS = ('b64_json', 'base64', 'b64', 'image_base64', 'imageBase64')
IMAGE_URL_KEYS = (
    'url',
    'image_url',
    'imageUrl',
    'src',
    'download_url',
    'downloadUrl',
    'file_url',
    'fileUrl',
)
IMAGE_CONTAINER_KEYS = (
    'data',
    'images',
    'image',
    'output_images',
    'outputImages',
    'result',
    'results',
    'content',
    'output',
    'message',
)
DATA_IMAGE_RE = re.compile(
    r'^data:image/[^;]+;base64,(.+)$',
    re.IGNORECASE | re.DOTALL,
)
QUALITY_UNSUPPORTED_MARKERS = (
    'unsupported',
    'unrecognized',
    'unknown',
    'invalid',
    'extra_forbidden',
    'not permitted',
    'not support',
)


def quality_unsupported_response(status_code: int, text: str) -> bool:
    """Detect relays that reject the ``quality`` field outright.

    The original retries once without ``quality`` for exactly this shape.
    """
    lowered = str(text or '').lower()
    return status_code in {400, 422} and 'quality' in lowered and any(
        marker in lowered for marker in QUALITY_UNSUPPORTED_MARKERS
    )


def decode_data_image_url(value: str) -> bytes | None:
    match = DATA_IMAGE_RE.match(str(value or '').strip())
    if not match:
        return None
    try:
        return base64.b64decode(match.group(1).strip())
    except (ValueError, TypeError):
        return None


def looks_like_base64_image(value: object) -> bool:
    text = str(value or '').strip()
    if len(text) < 32 or text.startswith(('http://', 'https://', 'data:')):
        return False
    try:
        base64.b64decode(text, validate=True)
        return True
    except (ValueError, TypeError):
        return False


def looks_like_image_url(value: object) -> bool:
    text = str(value or '').strip()
    if not text:
        return False
    if text.startswith(('data:image/', '/images/')):
        return True
    if re.match(r'^https?://', text, re.IGNORECASE):
        return True
    return (
        re.search(
            r'\.(png|jpe?g|webp|gif|avif|bmp)(?:[?#].*)?$',
            text,
            re.IGNORECASE,
        )
        is not None
    )


def _append_item(
    items: list[dict[str, Any]],
    item: dict[str, Any],
    seen: set[str],
) -> None:
    key = str(item.get('b64_json') or item.get('url') or '').strip()
    if not key or key in seen:
        return
    seen.add(key)
    items.append(item)


def coerce_image_item(value: object) -> dict[str, Any] | None:
    """Accept the many shapes relays use to return an image."""
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if text.startswith('data:image/'):
            return {'url': text}
        if looks_like_base64_image(text):
            return {'b64_json': text}
        if looks_like_image_url(text):
            return {'url': text}
        return None
    if not isinstance(value, dict):
        return None
    revised = value.get('revised_prompt') or value.get('prompt')
    for key in IMAGE_B64_KEYS:
        candidate = value.get(key)
        if isinstance(candidate, str) and candidate.strip():
            text = candidate.strip()
            field = 'url' if text.startswith('data:image/') else 'b64_json'
            return {field: text, 'revised_prompt': revised}
    for key in IMAGE_URL_KEYS:
        candidate = value.get(key)
        if isinstance(candidate, dict):
            nested = candidate.get('url')
            if isinstance(nested, str) and nested.strip():
                return {'url': nested.strip(), 'revised_prompt': revised}
        if (
            isinstance(candidate, str)
            and candidate.strip()
            and looks_like_image_url(candidate)
        ):
            return {'url': candidate.strip(), 'revised_prompt': revised}
    result = value.get('result')
    if isinstance(result, str) and result.strip():
        return coerce_image_item({
            'url' if result.strip().startswith(
                ('data:', 'http://', 'https://', '/images/')
            ) else 'b64_json': result.strip(),
            'revised_prompt': revised,
        })
    return None


def extract_remote_image_items(payload: object) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen: set[str] = set()

    def visit(value: object) -> None:
        item = coerce_image_item(value)
        if item is not None:
            _append_item(items, item, seen)
            return
        if isinstance(value, list):
            for child in value:
                visit(child)
            return
        if isinstance(value, dict):
            for key in IMAGE_CONTAINER_KEYS:
                if key in value:
                    visit(value.get(key))

    visit(payload)
    return items


class RemoteImageNormalizer:
    """Resolve upstream image payloads to bytes, then resize and persist."""

    def __init__(
        self,
        *,
        base_url: str,
        prepare_bytes: Callable[..., bytes],
        save_bytes: Callable[[bytes], str],
        download: Callable[[str], bytes | None] | None = None,
    ) -> None:
        self.base_url = base_url.rstrip('/')
        self.prepare_bytes = prepare_bytes
        self.save_bytes = save_bytes
        self.download = download

    def remote_image_url(self, url: str) -> str:
        value = str(url or '').strip()
        if value.startswith(('http://', 'https://', 'data:')):
            return value
        return urljoin(f'{self.base_url}/', value)

    def image_bytes(self, item: dict[str, Any]) -> bytes | None:
        encoded = str(item.get('b64_json') or '').strip()
        if encoded:
            try:
                return base64.b64decode(encoded)
            except (ValueError, TypeError):
                return None
        url = str(item.get('url') or '').strip()
        if not url:
            return None
        if url.startswith('data:'):
            return decode_data_image_url(url)
        if self.download is None:
            return None
        return self.download(self.remote_image_url(url))

    def normalize_item(
        self,
        item: dict[str, Any],
        body: dict[str, Any],
    ) -> dict[str, Any]:
        output_size = body.get('output_size') or body.get('resolution')
        size = body.get('size')
        response_format = str(
            body.get('response_format') or 'url'
        ).strip().lower()
        raw = self.image_bytes(item)
        if not raw:
            return item
        try:
            normalized = self.prepare_bytes(raw, output_size, size)
            saved_url = self.save_bytes(normalized)
        except Exception:
            return item
        updated = dict(item)
        if response_format == 'b64_json':
            updated['b64_json'] = base64.b64encode(normalized).decode('ascii')
            updated['url'] = saved_url
        else:
            updated['url'] = saved_url
            updated.pop('b64_json', None)
        return updated

    def normalize_response(
        self,
        result: dict[str, Any],
        body: dict[str, Any],
    ) -> dict[str, Any]:
        items = extract_remote_image_items(result)
        if not items:
            return result
        needs_bytes = bool(
            body.get('output_size')
            or body.get('resolution')
            or body.get('size')
        )
        normalized = dict(result)
        normalized['data'] = [
            self.normalize_item(item, body) if needs_bytes else item
            for item in items
        ]
        return normalized


def require_image_data(result: dict[str, Any]) -> list[dict[str, Any]]:
    data = result.get('data')
    if not isinstance(data, list) or not data:
        raise ImageGenerationError('upstream returned no image data')
    return data


def iter_sse_data_lines(chunks: Iterator[bytes | str]) -> Iterator[str]:
    """Decode an SSE byte stream into ``data:`` payloads, UTF-8 safe."""
    buffer = ''
    for chunk in chunks:
        if not chunk:
            continue
        text = (
            chunk.decode('utf-8', errors='replace')
            if isinstance(chunk, bytes)
            else str(chunk)
        )
        buffer += text
        while '\n' in buffer:
            line, buffer = buffer.split('\n', 1)
            line = line.strip()
            if not line or not line.startswith('data:'):
                continue
            payload = line[5:].strip()
            if payload:
                yield payload
