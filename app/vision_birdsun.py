"""Birdsun image gateway provider (OpenAI-compatible, multipart edits).

Live probes (2026-12-01) against the configured account:
- multipart ``/images/edits`` with a 3:4 reference and ``size=768x1024``
  returned 1086x1448 (upstream output size may differ from requested ``size``);
- OpenAI ``gpt-image-2`` / ``gpt-image-2.5-sunburst`` / ``gpt-image-2.5-flare``
  support ``WIDTHxHEIGHT`` multiples of 16 up to ``2560x1440`` (max ``3840x2160``),
  so 3:4 requests ``1440x1920`` and 1:1 requests ``1440x1440`` (both exact
  multiples of 16);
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
from typing import TYPE_CHECKING, Any

import httpx

from app import request_log, vision_magpie
from app.vision_magpie import VisionConfigError

if TYPE_CHECKING:
    from app.main_3_4 import gateway_health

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


_BIRDSUN_HD_SIZES = {
    '1:1': '1440x1440',
    '3:4': '1440x1920',
    '4:3': '1920x1440',
    '2:3': '1440x2160',
    '3:2': '2160x1440',
    '9:16': '1440x2560',
    '16:9': '2560x1440',
}


def birdsun_size(
    aspect_ratio: str | None, *, model: str | None = None
) -> str:
    """Return legal HD size string (multiple of 16) for Birdsun models."""
    if not aspect_ratio:
        return 'auto'
    bare = (model or '').strip().lower().rsplit(':', 1)[-1].rsplit('/', 1)[-1]
    if bare.startswith('gpt-image-1') or bare.startswith('dall-e-'):
        return '1024x1024' if aspect_ratio == '1:1' else 'auto'
    return _BIRDSUN_HD_SIZES.get(aspect_ratio, 'auto')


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
    key_health: Any = None,
    coordinator: gateway_health.GatewayKeyCoordinator | None = None,
    use_health: bool = True,
) -> bytes:
    """Generate an image through the birdsun gateway with health scheduling."""
    from app import vision, vision_gateways  # noqa: PLC0415
    from app.main_3_4 import gateway_health  # noqa: PLC0415

    clean_keys = vision_gateways.split_gateway_keys(api_keys)
    if use_health and not clean_keys:
        raise VisionConfigError('birdsun API key not configured')
    if not use_health and not api_keys:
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
    size = birdsun_size(aspect_ratio, model=model)
    ref_payload = (
        await asyncio.to_thread(_read_reference_sync, refs[0], task_dir)
        if refs
        else None
    )

    async def _post_once(c: httpx.AsyncClient, key: str) -> Any:
        headers = {'User-Agent': BIRDSUN_USER_AGENT}
        if key:
            headers['Authorization'] = f'Bearer {key}'
        if ref_payload is not None:
            name, raw, mime = ref_payload
            return await c.post(
                f'{base}/images/edits',
                headers=headers,
                data={'model': model, 'prompt': prompt, 'n': '1', 'size': size},
                files={'image': (name, raw, mime)},
            )
        return await c.post(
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

    async def _decode_or_error(
        c: httpx.AsyncClient, resp: Any
    ) -> tuple[bytes | None, RuntimeError | None]:
        try:
            payload = resp.json()
        except ValueError:
            return None, RuntimeError(
                f'birdsun generation failed: HTTP {resp.status_code}'
            )
        content = _extract_image_bytes(payload)
        if content is not None:
            return content, None
        item = (payload.get('data') or [{}])[0]
        url = item.get('url')
        if url:
            img = await c.get(url, headers={'User-Agent': BIRDSUN_USER_AGENT})
            return img.content, None
        err = (
            (payload.get('error') or {})
            if isinstance(payload, dict)
            else payload
        )
        return None, RuntimeError(
            f'birdsun generation failed (HTTP {resp.status_code}): '
            f'{err or payload}'
        )

    async def _attempt(
        c: httpx.AsyncClient, key: str
    ) -> tuple[Any, bytes | None, RuntimeError | None]:
        with request_log.track_call(
            base_url=base, model=model, credential=key, prompt=prompt,
            operation='image_edit' if ref_payload else 'image_generate',
            reference_count=len(refs), size=size,
        ) as call:
            resp = await _post_once(c, key)
            call.observe(resp)
            content, err_exc = await _decode_or_error(c, resp)
            call.failed = content is None
            return resp, content, err_exc

    async def _run_with_client(c: httpx.AsyncClient) -> bytes:
        if not use_health:
            logger.info('birdsun generate model=%s key=%s', model, masked_key)
            _, content, err_exc = await _attempt(c, api_keys[0])
            if content is not None:
                return content
            raise err_exc or RuntimeError('birdsun generation failed')

        active_coord = coordinator or gateway_health.get_default_coordinator()
        if key_health is None:
            resolved_health = vision_gateways.resolve_gateway_key_health(
                vision.load_vision_config(),
                base_url=base,
                keys=clean_keys,
                mask=vision.mask_key,
            )
        else:
            resolved_health = vision_gateways.resolve_gateway_key_health(
                None,
                base_url=base,
                keys=clean_keys,
                mask=vision.mask_key,
                explicit=key_health,
            )

        tried: set[str] = set()
        last_exc: RuntimeError | None = None
        saw_quota = False

        while True:
            picked = active_coord.acquire_key(
                clean_keys,
                health_by_key=resolved_health,
                excluded_identities=tried,
            )
            if picked is None:
                break
            active_key, identity = picked
            logger.info('birdsun generate model=%s key=%s', model, identity)
            try:
                resp, content, err_exc = await _attempt(c, active_key)
            finally:
                active_coord.release_key(identity)
            if content is not None:
                return content

            upstream = vision_magpie.upstream_error_from_response(resp)
            is_quota, persist_path = active_coord.note_error(identity, upstream)
            if is_quota:
                saw_quota = True
                logger.warning(
                    'gateway key %s entered 24h upload-quota cooldown',
                    identity,
                )
                if persist_path is not None:
                    await asyncio.to_thread(
                        active_coord.persist_cooldowns, persist_path
                    )
            tried.add(identity)
            if is_quota or getattr(resp, 'status_code', 0) in _KEY_FAILOVER_STATUS:
                last_exc = err_exc
                continue
            raise err_exc or RuntimeError('birdsun generation failed')

        if not tried:
            raise RuntimeError(
                'birdsun generation failed: all configured gateway keys are in '
                '24h upload-quota cooldown'
            )
        if saw_quota and last_exc is not None:
            raise last_exc
        raise RuntimeError(
            'birdsun generation failed: every configured key was rejected'
        )

    if client is not None:
        return await _run_with_client(client)
    async with httpx.AsyncClient(timeout=BIRDSUN_TIMEOUT_S) as own:
        return await _run_with_client(own)
