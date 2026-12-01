"""Birdsun image gateway provider (OpenAI-compatible, multipart edits).

Live probes (2026-12-01) against the configured account:
- multipart ``/images/edits`` with a 3:4 reference and ``size=768x1024``
  returned 1086x1448 (exact 3:4) — usable for the 3:4 workbench;
- ``gpt-image-2.5-flare`` answers 403 on this key, so only
  ``gpt-image-2.5-sunburst`` is offered;
- the nr (9router) route's cx/gpt models ignore size entirely and its
  ag/gemini model answers 503, so they are NOT offered here.
"""

from __future__ import annotations

import asyncio
import base64
import logging
from pathlib import Path

import httpx

from app.vision_magpie import VisionConfigError

logger = logging.getLogger(__name__)

BIRDSUN_DEFAULT_BASE = 'https://birdsun.click/v1'
BIRDSUN_TIMEOUT_S = 280.0
BIRDSUN_USER_AGENT = 'curl/8.4.0'
BIRDSUN_MODEL_IDS = ['gpt-image-2.5-sunburst']
_KEY_FAILOVER_STATUS = (401, 402, 429)

_MIME_BY_EXT = {
    'png': 'image/png',
    'jpg': 'image/jpeg',
    'jpeg': 'image/jpeg',
    'webp': 'image/webp',
}


def birdsun_size(aspect_ratio: str | None) -> str:
    """The verified size string for a requested ratio (3:4 → 1086x1448)."""
    if not aspect_ratio:
        return 'auto'
    return {'3:4': '768x1024', '1:1': '1024x1024'}.get(aspect_ratio, 'auto')


def _read_reference_sync(ref: str, task_dir: Path) -> tuple[str, bytes, str]:
    if ref.startswith(('http://', 'https://', 'data:')):
        raise VisionConfigError(
            'birdsun multipart edits require local reference files'
        )
    local = (task_dir / ref).resolve()
    if not local.is_file() or not local.is_relative_to(task_dir.resolve()):
        raise VisionConfigError(f'reference image not found: {ref}')
    ext = local.suffix.lstrip('.').lower() or 'png'
    mime = _MIME_BY_EXT.get(ext, 'image/png')
    return local.name, local.read_bytes(), mime


def _extract_image_bytes(payload: dict) -> bytes | None:
    data = payload.get('data') if isinstance(payload, dict) else None
    if not data:
        return None
    item = data[0]
    raw = item.get('b64_json')
    if raw:
        return base64.b64decode(raw)
    return None


async def generate_birdsun(
    *,
    api_keys: list[str],
    base_url: str | None,
    masked_key: str,
    prompt: str,
    model: str,
    aspect_ratio: str | None,
    reference_images: list[str] | None = None,
    task_dir: Path | None = None,
    client: httpx.AsyncClient | None = None,
) -> bytes:
    """Generate an image through the birdsun gateway's images API."""
    if not api_keys:
        raise VisionConfigError('birdsun API key not configured')
    refs = [r for r in (reference_images or []) if r]
    if len(refs) > 1:
        raise VisionConfigError(
            'birdsun multipart edits accept a single reference image; '
            'reduce the reference set or pick a magpie model'
        )
    if refs and task_dir is None:
        raise VisionConfigError('reference images require a task directory')
    base = (base_url or BIRDSUN_DEFAULT_BASE).rstrip('/')
    size = birdsun_size(aspect_ratio)
    logger.info('birdsun generate model=%s key=%s', model, masked_key)

    async def _send(c: httpx.AsyncClient, key: str) -> bytes | None:
        headers = {
            'Authorization': f'Bearer {key}',
            'User-Agent': BIRDSUN_USER_AGENT,
        }
        if refs:
            name, raw, mime = await asyncio.to_thread(
                _read_reference_sync, refs[0], task_dir
            )
            resp = await c.post(
                f'{base}/images/edits',
                headers=headers,
                data={'model': model, 'prompt': prompt, 'n': '1', 'size': size},
                files={'image': (name, raw, mime)},
            )
        else:
            resp = await c.post(
                f'{base}/images/generations',
                headers=headers,
                json={
                    'model': model,
                    'prompt': prompt,
                    'n': 1,
                    'size': size,
                    'response_format': 'b64_json',
                },
            )
        try:
            payload = resp.json()
        except ValueError as exc:
            raise RuntimeError(
                f'birdsun generation failed: HTTP {resp.status_code}'
            ) from exc
        content = _extract_image_bytes(payload)
        if content is not None:
            return content
        item = (payload.get('data') or [{}])[0]
        url = item.get('url')
        if url:
            img = await c.get(url, headers={'User-Agent': BIRDSUN_USER_AGENT})
            return img.content
        if resp.status_code in _KEY_FAILOVER_STATUS:
            return None
        err = (
            (payload.get('error') or {})
            if isinstance(payload, dict)
            else payload
        )
        raise RuntimeError(f'birdsun generation failed: {err or payload}')

    for key in api_keys:
        if client is not None:
            result = await _send(client, key)
        else:
            async with httpx.AsyncClient(
                timeout=BIRDSUN_TIMEOUT_S
            ) as own:
                result = await _send(own, key)
        if result is not None:
            return result
    raise RuntimeError(
        'birdsun generation failed: every configured key was rejected'
    )
