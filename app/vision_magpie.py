"""Magpie gateway helpers, URL/provider validation, and capability metadata.

Split out of ``app/vision.py`` so that module stays well under the
800-line limit while re-exporting these public helpers for callers and
sibling modules (e.g. ``app/main_3_4/vision_reviewer.py``).
"""

from __future__ import annotations

import asyncio
import base64
import logging
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from app import vision_models

logger = logging.getLogger(__name__)

# Maximum reference images accepted on a single confirm card (shared by
# capability metadata and the confirm-route cap).
MAX_CARD_REFERENCES = 14
MAGPIE_GENERATION_TIMEOUT_S = 240.0

VALID_PROVIDERS = ('kie', 'magpie')

# Browser-like User-Agent sent on every outgoing magpie request so edge
# protections do not reject requests with HTTP 403 (error code 1010).
MAGPIE_USER_AGENT = (
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
    'AppleWebKit/537.36 (KHTML, like Gecko) '
    'Chrome/131.0.0.0 Safari/537.36'
)

# 1:1 与 3:4 实测（2026-11-24: size=1024x1365 -> 1086x1448），
# 其余按同机制（magpie_size）推断，未逐一实测。
MAGPIE_STANDARD_ASPECT_RATIOS: tuple[str, ...] = (
    '1:1',
    '3:4',
    '4:3',
    '2:3',
    '3:2',
    '9:16',
    '16:9',
)

# Magpie live call (2026-11-24): size=1024x1365 for 3:4 returned 1086x1448.
# Short side is computed, not a per-ratio constant.
_MAGPIE_SIZE_SHORT = 1024

_MAGPIE_MIME = {
    'png': 'image/png',
    'jpg': 'image/jpeg',
    'jpeg': 'image/jpeg',
    'webp': 'image/webp',
    'gif': 'image/gif',
}


class VisionConfigError(RuntimeError):
    """Missing/invalid vision config. ``status_code`` is 400-style."""

    def __init__(self, message: str, status_code: int = 400):
        self.status_code = status_code
        super().__init__(message)


class RatioUnsupported(RuntimeError):
    """This family does not accept the requested ratio as a parameter."""


def magpie_headers(api_key: str | None = None) -> dict[str, str]:
    """Outgoing headers for magpie requests (browser UA + optional Bearer)."""
    headers = {'User-Agent': MAGPIE_USER_AGENT}
    if api_key:
        headers['Authorization'] = f'Bearer {api_key}'
    return headers


def validate_default_provider(provider: object) -> str:
    """Validate persisted ``default_provider`` ('kie' or 'magpie')."""
    if isinstance(provider, str):
        normalized = provider.strip().lower()
        if normalized in VALID_PROVIDERS:
            return normalized
    raise VisionConfigError(
        f"default_provider must be 'kie' or 'magpie' (got {provider!r})"
    )


def validate_magpie_base_url(url: object, *, allow_empty: bool = False) -> str:
    """Validate and normalize ``magpie_base_url``.

    Only ``https://`` URLs with a host are accepted. An empty/whitespace
    value is allowed only when ``allow_empty=True`` (clearing the field).
    """
    if url is None:
        cleaned = ''
    elif isinstance(url, str):
        cleaned = url.strip()
    else:
        raise VisionConfigError(
            'magpie_base_url must be a string; use https://'
        )

    if not cleaned:
        if allow_empty:
            return ''
        raise VisionConfigError('magpie base URL not configured')

    parsed = urlsplit(cleaned)
    scheme = (parsed.scheme or '').lower()
    if scheme != 'https':
        scheme_label = parsed.scheme or '(none)'
        raise VisionConfigError(
            f'magpie_base_url scheme {scheme_label!r} is not supported; '
            'use https://'
        )
    if not parsed.netloc:
        raise VisionConfigError(
            'magpie_base_url must be a valid https:// URL with a host'
        )
    return cleaned.rstrip('/')


def parse_ratio(ratio: str) -> tuple[int, int]:
    """Parse ``W:H`` into positive integers or raise ``RatioUnsupported``."""
    parts = (ratio or '').strip().split(':')
    msg = f'invalid aspect ratio {ratio!r} (unsupported-for-ratio)'
    if len(parts) != 2:
        raise RatioUnsupported(msg)
    try:
        w, h = int(parts[0]), int(parts[1])
    except ValueError:
        raise RatioUnsupported(msg)
    if w <= 0 or h <= 0:
        raise RatioUnsupported(msg)
    return w, h


def _is_wh_ratio(value: object) -> bool:
    if not isinstance(value, str):
        return False
    parts = value.strip().split(':')
    return (
        len(parts) == 2
        and all(p.isdigit() for p in parts)
        and int(parts[0]) > 0
        and int(parts[1]) > 0
    )


def magpie_size(ratio: str, *, short: int = _MAGPIE_SIZE_SHORT) -> str:
    """``{width}x{height}`` for magpie's live-verified ``size`` field."""
    rw, rh = parse_ratio(ratio)
    if rw <= rh:
        width = short
        height = max(1, round(short * rh / rw))
    else:
        height = short
        width = max(1, round(short * rw / rh))
    return f'{width}x{height}'


def kie_aspect_ratios(family_id: str) -> list[str]:
    """Derive accepted ``W:H`` aspect ratios from ``RATIO_CAPABILITIES``."""
    cap = vision_models.RATIO_CAPABILITIES.get(family_id)
    if not cap:
        return []
    values = cap.get('values') or []
    value_set = set(values)
    ratios: list[str] = []
    seen: set[str] = set()
    for val in values:
        if _is_wh_ratio(val) and val not in seen:
            ratios.append(val)
            seen.add(val)
    for key, target in (cap.get('map') or {}).items():
        if _is_wh_ratio(key) and target in value_set and key not in seen:
            ratios.append(key)
            seen.add(key)
    return ratios


def kie_reference_capability(model) -> tuple[bool, int]:
    """Derive ``(supports_references, max_references)`` for a kie model."""
    if not getattr(model, 'ref_field', ''):
        return False, 0
    max_refs = MAX_CARD_REFERENCES if getattr(model, 'ref_array', False) else 1
    return True, max_refs


def magpie_capabilities() -> dict:
    """Capabilities derived from what ``generate_magpie`` actually sends."""
    return {
        'aspect_ratios': [
            r for r in MAGPIE_STANDARD_ASPECT_RATIOS if magpie_size(r)
        ],
        'supports_references': True,
        'max_references': MAX_CARD_REFERENCES,
    }


def magpie_catalog_public() -> list[dict]:
    """Gateway model ids as confirm-card rows (offline, no kie.ai prices)."""
    ids = vision_models.MAGPIE_MODEL_IDS
    caps = magpie_capabilities()
    return [
        {
            'id': mid,
            'provider': 'Magpie',
            'label': mid,
            'usd': 0.0,
            'cny': 0.0,
            'default': i == 0,
            **caps,
        }
        for i, mid in enumerate(ids)
    ]


def _resolve_magpie_reference_sync(ref: str, task_dir: Path) -> str:
    if ref.startswith(('http://', 'https://', 'data:')):
        return ref
    local = (task_dir / ref).resolve()
    if not local.is_file() or not local.is_relative_to(task_dir.resolve()):
        raise VisionConfigError(f'reference image not found: {ref}')
    ext = local.suffix.lstrip('.').lower() or 'png'
    mime = _MAGPIE_MIME.get(ext, 'image/png')
    b64 = base64.b64encode(local.read_bytes()).decode('ascii')
    return f'data:{mime};base64,{b64}'


async def generate_magpie(
    *,
    api_key: str | None,
    base_url: str | None,
    masked_key: str,
    prompt: str,
    model: str,
    aspect_ratio: str | None,
    reference_images: list[str] | None = None,
    task_dir: Path | None = None,
    client: httpx.AsyncClient | None = None,
    edit_references: bool = False,
) -> bytes:
    """Generate an image through the gateway's images API."""
    if not api_key:
        raise VisionConfigError('magpie API key not configured')
    base = validate_magpie_base_url(base_url, allow_empty=False)
    refs = [r for r in (reference_images or []) if r]
    payloads: list[str] = []
    if refs:
        if task_dir is None:
            raise VisionConfigError('reference images require a task directory')
        payloads = [
            await asyncio.to_thread(_resolve_magpie_reference_sync, r, task_dir)
            for r in refs
        ]
    body: dict = {'model': model, 'prompt': prompt}
    edit = edit_references and bool(payloads)
    if edit:
        body['images'] = [{'image_url': ref} for ref in payloads]
        body['response_format'] = 'b64_json'
    elif len(payloads) == 1:
        body['image'] = payloads[0]
    elif len(payloads) > 1:
        body['images'] = payloads
    if aspect_ratio:
        if aspect_ratio.lower() == 'auto':
            raise RatioUnsupported(
                'magpie does not accept aspect ratio '
                f'{aspect_ratio!r} (unsupported-for-ratio)'
            )
        if edit:
            body['size'] = aspect_ratio
            body['resolution'] = '1K'
            body['prompt'] = (
                f'Generate at {magpie_size(aspect_ratio)} resolution. '
                f'Use a {aspect_ratio} canvas. {prompt}'
            )
        else:
            body['size'] = magpie_size(aspect_ratio)
            body['aspect_ratio'] = aspect_ratio
    logger.info('magpie generate model=%s key=%s', model, masked_key)

    endpoint = 'edits' if edit else 'generations'

    async def _send(c: httpx.AsyncClient) -> bytes:
        resp = await c.post(
            f'{base}/v1/images/{endpoint}',
            headers=magpie_headers(api_key),
            json=body,
        )
        try:
            payload = resp.json()
        except ValueError as e:
            raise RuntimeError(
                f'magpie generation failed: HTTP {resp.status_code}'
            ) from e
        data = payload.get('data') if isinstance(payload, dict) else None
        if not data:
            err = (
                (payload.get('error') or {})
                if isinstance(payload, dict)
                else payload
            )
            raise RuntimeError(f'magpie generation failed: {err or payload}')
        item = data[0]
        raw = item.get('b64_json')
        if raw:
            return base64.b64decode(raw)
        url = item.get('url')
        if url:
            img = await c.get(url, headers=magpie_headers())
            return img.content
        raise RuntimeError(f'magpie generation failed: {payload}')

    if client is not None:
        return await _send(client)
    async with httpx.AsyncClient(
        timeout=MAGPIE_GENERATION_TIMEOUT_S
    ) as own:
        return await _send(own)
