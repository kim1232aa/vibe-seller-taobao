"""Gemini-native image generation (Nano Banana) via ``generateContent``.

Contract per the official Gemini image-generation guide:
- ``POST {base}/v1beta/models/{model}:generateContent`` with
  ``generationConfig.imageConfig.aspectRatio`` + ``imageSize``
  (3:4 at default 1K yields 896x1200, verified live 2026-12-01; requesting
  ``imageSize='2K'`` yields 1792x2400 for 3:4 and 2048x2048 for 1:1 on
  Nano Banana 2.1 / Gemini 3.x image models; Gemini 2.5 omits ``imageSize``),
  up to 14 reference images as inline data;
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
import re
from typing import TYPE_CHECKING, Any

import httpx

from app import request_log, vision_magpie
from app.vision_magpie import (
    MAGPIE_USER_AGENT,
    VisionConfigError,
    magpie_is_loopback,
)

if TYPE_CHECKING:
    from app.main_3_4 import gateway_health

logger = logging.getLogger(__name__)

NANO_BANANA_MODEL_IDS = ['gemini-nano-banana-2.1']
NANO_BANANA_TIMEOUT_S = 240.0

_MIME_BY_EXT = {
    'png': 'image/png',
    'jpg': 'image/jpeg',
    'jpeg': 'image/jpeg',
    'webp': 'image/webp',
}


def nano_banana_image_size(model: str | None) -> str | None:
    """Return official ``imageConfig.imageSize`` tier (default ``'2K'``)."""
    bare = (model or '').strip().lower().rsplit(':', 1)[-1].rsplit('/', 1)[-1]
    if 'gemini-2.5' in bare:
        return None
    if re.search(r'(?:^|[-_])4k(?:$|[-_])', bare):
        return '4K'
    if re.search(r'(?:^|[-_])1k(?:$|[-_])', bare):
        return '1K'
    return '2K'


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
    key_health: Any = None,
    coordinator: gateway_health.GatewayKeyCoordinator | None = None,
    use_health: bool = True,
) -> bytes:
    """Generate one image through a Gemini-native generateContent gateway."""
    from app import vision, vision_gateways  # noqa: PLC0415
    from app.main_3_4 import gateway_health  # noqa: PLC0415

    if not base_url:
        raise VisionConfigError('nano-banana base URL not configured')
    base = base_url.rstrip('/')
    is_loopback = magpie_is_loopback(base)
    keys = vision_gateways.split_gateway_keys(api_key)
    if not keys and not is_loopback:
        raise VisionConfigError('nano-banana API key not configured')
    refs = [r for r in (reference_images or []) if r]
    if refs and task_dir is None:
        raise VisionConfigError('reference images require a task directory')
    parts: list[dict] = [{'text': prompt}]
    for ref in refs:
        parts.append(await asyncio.to_thread(_read_reference_sync, ref, task_dir))
    image_config: dict = {}
    if aspect_ratio:
        image_config['aspectRatio'] = aspect_ratio
    image_size = nano_banana_image_size(model)
    if image_size:
        image_config['imageSize'] = image_size
    body: dict = {
        'contents': [{'role': 'user', 'parts': parts}],
        'generationConfig': {
            'responseModalities': ['IMAGE', 'TEXT'],
            **({'imageConfig': image_config} if image_config else {}),
        },
    }

    async def _post_once(
        c: httpx.AsyncClient, active_key: str | None
    ) -> tuple[bytes | None, Any, RuntimeError | None]:
        headers = {
            'Content-Type': 'application/json',
            'User-Agent': MAGPIE_USER_AGENT,
        }
        if active_key:
            headers['x-goog-api-key'] = active_key
            headers['Authorization'] = f'Bearer {active_key}'
        with request_log.track_call(
            base_url=base, model=model, credential=active_key, prompt=prompt,
            operation='model_generate', reference_count=len(refs),
            size=aspect_ratio or image_size,
        ) as call:
            resp = await c.post(
                f'{base}/v1beta/models/{model}:generateContent',
                headers=headers,
                json=body,
            )
            call.observe(resp)
            content, error = _decode(resp)
            call.failed = content is None
            return content, resp, error

    def _decode(resp: httpx.Response) -> tuple[bytes | None, RuntimeError | None]:
        try:
            payload = resp.json()
        except ValueError:
            return None, RuntimeError(
                f'nano-banana generation failed: HTTP {resp.status_code}'
            )
        content = _extract_last_image(payload)
        if content is not None:
            return content, None
        err = (
            (payload.get('error') or {})
            if isinstance(payload, dict)
            else payload
        )
        return None, RuntimeError(
            f'nano-banana generation failed (HTTP {resp.status_code}): '
            f'{err or payload}'
        )

    async def _run_with_client(c: httpx.AsyncClient) -> bytes:
        if not use_health or not keys:
            logger.info('nano-banana generate model=%s key=%s', model, masked_key)
            content, _, err_exc = await _post_once(c, keys[0] if keys else None)
            if content is not None:
                return content
            raise err_exc or RuntimeError('nano-banana generation failed')

        active_coord = coordinator or gateway_health.get_default_coordinator()
        if key_health is None:
            resolved_health = vision_gateways.resolve_gateway_key_health(
                vision.load_vision_config(),
                base_url=base,
                keys=keys,
                mask=vision.mask_key,
            )
        else:
            resolved_health = vision_gateways.resolve_gateway_key_health(
                None,
                base_url=base,
                keys=keys,
                mask=vision.mask_key,
                explicit=key_health,
            )

        tried: set[str] = set()
        last_exc: RuntimeError | None = None

        while True:
            picked = active_coord.acquire_key(
                keys,
                health_by_key=resolved_health,
                excluded_identities=tried,
            )
            if picked is None:
                break
            active_key, identity = picked
            logger.info('nano-banana generate model=%s key=%s', model, identity)
            try:
                content, resp, err_exc = await _post_once(c, active_key)
            finally:
                active_coord.release_key(identity)
            if content is not None:
                return content

            upstream = vision_magpie.upstream_error_from_response(resp)
            is_quota, persist_path = active_coord.note_error(identity, upstream)
            if is_quota:
                logger.warning(
                    'gateway key %s entered 24h upload-quota cooldown',
                    identity,
                )
                if persist_path is not None:
                    await asyncio.to_thread(
                        active_coord.persist_cooldowns, persist_path
                    )
            tried.add(identity)
            if is_quota or getattr(resp, 'status_code', 0) in (401, 402, 429):
                last_exc = err_exc
                continue
            raise err_exc or RuntimeError('nano-banana generation failed')

        if last_exc is not None:
            raise last_exc
        raise RuntimeError(
            'nano-banana generation failed: all configured gateway keys are in '
            '24h upload-quota cooldown'
        )

    if client is not None:
        return await _run_with_client(client)
    async with httpx.AsyncClient(
        timeout=NANO_BANANA_TIMEOUT_S,
        trust_env=not is_loopback,
    ) as own:
        return await _run_with_client(own)
