"""Gemini-native image generation (Nano Banana) via ``generateContent``.

Contract per the official Gemini image-generation guide:
- ``POST {base}/v1beta/models/{model}:generateContent`` with
  ``generationConfig.imageConfig.aspectRatio`` (3:4 at 1K yields 896x1200,
  verified live 2026-12-01), up to 14 reference images as inline data;
- images come back as base64 ``inlineData`` parts inside
  ``candidates[].content.parts[]`` — the LAST image part is the final
  render for thinking models;
- this gateway sits behind Cloudflare, so requests need a browser
  User-Agent (plain x-goog-api-key alone is rejected with error 1010).
"""

from __future__ import annotations

import asyncio
import base64
import logging
from pathlib import Path

import httpx

from app.vision_magpie import MAGPIE_USER_AGENT, VisionConfigError

logger = logging.getLogger(__name__)

NANO_BANANA_MODEL_IDS = ['gemini-nano-banana-2.1']
NANO_BANANA_TIMEOUT_S = 240.0

_MIME_BY_EXT = {
    'png': 'image/png',
    'jpg': 'image/jpeg',
    'jpeg': 'image/jpeg',
    'webp': 'image/webp',
}


def _read_reference_sync(ref: str, task_dir: Path) -> dict:
    if ref.startswith(('http://', 'https://', 'data:')):
        raise VisionConfigError(
            'nano-banana references must be local workspace files'
        )
    local = (task_dir / ref).resolve()
    if not local.is_file() or not local.is_relative_to(task_dir.resolve()):
        raise VisionConfigError(f'reference image not found: {ref}')
    ext = local.suffix.lstrip('.').lower() or 'png'
    mime = _MIME_BY_EXT.get(ext, 'image/png')
    return {
        'inlineData': {
            'mimeType': mime,
            'data': base64.b64encode(local.read_bytes()).decode('ascii'),
        }
    }


def _extract_last_image(payload: dict) -> bytes | None:
    for cand in reversed(payload.get('candidates') or []):
        for part in reversed((cand.get('content') or {}).get('parts', [])):
            inline = part.get('inlineData') or part.get('inline_data')
            if inline and inline.get('data'):
                return base64.b64decode(inline['data'])
    return None


async def generate_nano_banana(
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
) -> bytes:
    """Generate one image through a Gemini-native generateContent gateway."""
    if not api_key:
        raise VisionConfigError('nano-banana API key not configured')
    if not base_url:
        raise VisionConfigError('nano-banana base URL not configured')
    refs = [r for r in (reference_images or []) if r]
    if refs and task_dir is None:
        raise VisionConfigError('reference images require a task directory')
    base = base_url.rstrip('/')
    parts: list[dict] = [{'text': prompt}]
    for ref in refs:
        parts.append(await asyncio.to_thread(_read_reference_sync, ref, task_dir))
    image_config: dict = {}
    if aspect_ratio:
        image_config['aspectRatio'] = aspect_ratio
    body: dict = {
        'contents': [{'role': 'user', 'parts': parts}],
        'generationConfig': {
            'responseModalities': ['IMAGE', 'TEXT'],
            **({'imageConfig': image_config} if image_config else {}),
        },
    }
    headers = {
        'Content-Type': 'application/json',
        'x-goog-api-key': api_key,
        'Authorization': f'Bearer {api_key}',
        'User-Agent': MAGPIE_USER_AGENT,
    }
    logger.info('nano-banana generate model=%s key=%s', model, masked_key)

    async def _send(c: httpx.AsyncClient) -> bytes:
        resp = await c.post(
            f'{base}/v1beta/models/{model}:generateContent',
            headers=headers,
            json=body,
        )
        try:
            payload = resp.json()
        except ValueError as exc:
            raise RuntimeError(
                f'nano-banana generation failed: HTTP {resp.status_code}'
            ) from exc
        content = _extract_last_image(payload)
        if content is not None:
            return content
        err = (
            (payload.get('error') or {})
            if isinstance(payload, dict)
            else payload
        )
        raise RuntimeError(f'nano-banana generation failed: {err or payload}')

    if client is not None:
        return await _send(client)
    async with httpx.AsyncClient(timeout=NANO_BANANA_TIMEOUT_S) as own:
        return await _send(own)
