"""Resolution-aware gateway HTTP dispatch for Detail Studio."""

from __future__ import annotations

import asyncio
import base64
from pathlib import Path
from typing import Any

import httpx

from app import (
    vision,
    vision_birdsun,
    vision_gateways,
    vision_magpie,
    vision_nano_banana,
)
from app.main_3_4 import gateway_health

_MIME_BY_EXT = {
    'png': 'image/png',
    'jpg': 'image/jpeg',
    'jpeg': 'image/jpeg',
    'webp': 'image/webp',
    'gif': 'image/gif',
}
_KEY_FAILOVER_STATUS = (401, 402, 429)


def _read_local_ref_sync(
    ref: str, task_dir: Path
) -> tuple[str, bytes, str, str]:
    local = (task_dir / ref).resolve()
    if not local.is_file() or not local.is_relative_to(task_dir.resolve()):
        raise vision.VisionConfigError(f'reference image not found: {ref}')
    ext = local.suffix.lstrip('.').lower() or 'png'
    mime = _MIME_BY_EXT.get(ext, 'image/png')
    raw = local.read_bytes()
    b64 = base64.b64encode(raw).decode('ascii')
    return local.name, raw, mime, f'data:{mime};base64,{b64}'


async def _load_refs(
    reference_images: list[str] | None, task_dir: Path | None
) -> list[tuple[str, bytes, str, str]]:
    refs = [r for r in (reference_images or []) if r]
    if not refs:
        return []
    if task_dir is None:
        raise vision.VisionConfigError('reference images require a task directory')
    return [
        await asyncio.to_thread(_read_local_ref_sync, r, task_dir) for r in refs
    ]


def _extract_gemini_last_image(payload: Any) -> bytes | None:
    if not isinstance(payload, dict):
        return None
    for cand in reversed(payload.get('candidates') or []):
        parts = (cand.get('content') or {}).get('parts') or []
        for part in reversed(parts):
            inline = part.get('inlineData') or part.get('inline_data')
            if inline and inline.get('data'):
                return base64.b64decode(inline['data'])
    return None


def _is_v1beta_unsupported(exc: Exception) -> bool:
    text = str(exc).lower()
    return any(
        m in text for m in ('http 404', 'http 405', 'http 501', 'not found')
    )


def _is_failover_error(exc: Exception) -> bool:
    resp = getattr(exc, 'response', None)
    status = getattr(resp, 'status_code', None)
    if isinstance(status, int) and status in _KEY_FAILOVER_STATUS:
        return True
    text = str(exc)
    return any(
        m in text for m in ('HTTP 401', 'HTTP 402', 'HTTP 429', 'status 429')
    )


async def _post_gemini_generate(
    *,
    client: httpx.AsyncClient,
    base_url: str,
    api_key: str | None,
    model: str,
    prompt: str,
    aspect_ratio: str,
    resolution: str,
    refs: list[tuple[str, bytes, str, str]],
) -> bytes:
    parts: list[dict[str, Any]] = [{'text': prompt}]
    for _name, raw, mime, _data_url in refs:
        parts.append({
            'inlineData': {
                'mimeType': mime,
                'data': base64.b64encode(raw).decode('ascii'),
            }
        })
    image_config: dict[str, str] = {'aspectRatio': aspect_ratio}
    if 'gemini-2.5' not in model.lower():
        tier = resolution if resolution in ('1K', '2K', '4K') else '2K'
        image_config['imageSize'] = tier
    body = {
        'contents': [{'role': 'user', 'parts': parts}],
        'generationConfig': {
            'responseModalities': ['IMAGE', 'TEXT'],
            'imageConfig': image_config,
        },
    }
    headers = {
        'Content-Type': 'application/json',
        'User-Agent': vision_magpie.MAGPIE_USER_AGENT,
    }
    if api_key:
        headers['x-goog-api-key'] = api_key
        headers['Authorization'] = f'Bearer {api_key}'
    resp = await client.post(
        f'{base_url.rstrip("/")}/v1beta/models/{model}:generateContent',
        headers=headers,
        json=body,
    )
    try:
        payload = resp.json()
    except ValueError as exc:
        raise RuntimeError(
            f'nano-banana generation failed: HTTP {resp.status_code}'
        ) from exc
    content = _extract_gemini_last_image(payload)
    if content is not None:
        return content
    err = (payload.get('error') or {}) if isinstance(payload, dict) else payload
    raise RuntimeError(
        f'nano-banana generation failed (HTTP {resp.status_code}): '
        f'{err or payload}'
    )


async def _post_magpie_images(
    *,
    client: httpx.AsyncClient,
    base_url: str,
    api_key: str | None,
    model: str,
    prompt: str,
    aspect_ratio: str,
    resolution: str,
    resolved_size: str,
    refs: list[tuple[str, bytes, str, str]],
    edit_references: bool,
) -> bytes:
    data_urls = [r[3] for r in refs]
    edit = edit_references and bool(data_urls)
    res_token = '2K' if resolution == 'rec' else (resolution or '2K')
    body: dict[str, Any] = {'model': model, 'prompt': prompt}
    if edit:
        body['images'] = [{'image_url': u} for u in data_urls]
        body['response_format'] = 'b64_json'
        body['size'] = aspect_ratio
        body['resolution'] = res_token
        body['prompt'] = (
            f'Generate at {resolved_size} resolution. '
            f'Use a {aspect_ratio} canvas. {prompt}'
        )
    else:
        if len(data_urls) == 1:
            body['image'] = data_urls[0]
        elif len(data_urls) > 1:
            body['images'] = data_urls
        body['size'] = resolved_size
        body['aspect_ratio'] = aspect_ratio

    endpoint = 'edits' if edit else 'generations'
    resp = await client.post(
        f'{base_url}/v1/images/{endpoint}',
        headers=vision_magpie.magpie_headers(api_key),
        json=body,
    )
    if edit and resp.status_code in (400, 415, 422) and len(refs) == 1:
        name, raw, mime, _url = refs[0]
        headers = {'User-Agent': vision_birdsun.BIRDSUN_USER_AGENT}
        if api_key:
            headers['Authorization'] = f'Bearer {api_key}'
        resp = await client.post(
            f'{base_url}/v1/images/edits',
            headers=headers,
            data={
                'model': model,
                'prompt': prompt,
                'n': '1',
                'size': resolved_size,
            },
            files={'image': (name, raw, mime)},
        )
    try:
        payload = resp.json()
    except ValueError as exc:
        snippet = (resp.text or '').strip()[:300]
        detail = f': {snippet}' if snippet else ''
        raise RuntimeError(
            f'magpie generation failed: HTTP {resp.status_code}{detail}'
        ) from exc
    data = payload.get('data') if isinstance(payload, dict) else None
    if not data:
        err = (
            (payload.get('error') or {})
            if isinstance(payload, dict)
            else payload
        )
        raise RuntimeError(
            f'magpie generation failed (HTTP {resp.status_code}): '
            f'{err or payload}'
        )
    item = data[0]
    raw_b64 = item.get('b64_json')
    if raw_b64:
        return base64.b64decode(raw_b64)
    url = item.get('url')
    if url:
        img = await client.get(url, headers=vision_magpie.magpie_headers())
        return img.content
    raise RuntimeError(f'magpie generation failed: {payload}')


async def _run_with_keys(
    *,
    keys: list[str],
    base_url: str,
    run_once,
) -> bytes:
    if not keys:
        return await run_once(None)
    coord = gateway_health.get_default_coordinator()
    health_map = vision_gateways.resolve_gateway_key_health(
        vision.load_vision_config(),
        base_url=base_url,
        keys=keys,
        mask=vision.mask_key,
    )
    tried: set[str] = set()
    last_exc: Exception | None = None
    while True:
        picked = coord.acquire_key(
            keys, health_by_key=health_map, excluded_identities=tried
        )
        if picked is None:
            break
        active_key, identity = picked
        try:
            try:
                return await run_once(active_key)
            finally:
                coord.release_key(identity)
        except Exception as exc:
            last_exc = exc
            is_quota, persist_path = coord.note_error(identity, exc)
            if is_quota and persist_path is not None:
                await asyncio.to_thread(coord.persist_cooldowns, persist_path)
            tried.add(identity)
            if is_quota or _is_failover_error(exc):
                continue
            raise
    if last_exc is not None:
        raise last_exc
    raise RuntimeError(
        'magpie generation failed: all configured gateway keys are in '
        '24h upload-quota cooldown'
    )


async def dispatch_magpie_detail(
    *,
    prompt: str,
    model: str,
    aspect_ratio: str,
    resolution: str,
    resolved_size: str,
    reference_images: list[str],
    task_dir: Path,
    edit_references: bool,
    client: httpx.AsyncClient | None = None,
) -> bytes:
    """Dispatch Magpie / custom OpenAI-compatible request with resolution."""
    pid, bare = vision_gateways.split_gateway_model(model)
    if pid:
        provider = next(
            (p for p in vision.get_image_providers() if p.get('id') == pid),
            None,
        )
        if provider is None or not bare:
            raise vision.VisionConfigError(f'Image provider unavailable: {pid}')
        base_url = provider.get('base_url')
        raw_key = provider.get('api_key')
        inner_model = bare
    else:
        base_url = vision.get_magpie_base_url()
        raw_key = vision.get_magpie_api_key()
        inner_model = model
    if not base_url:
        raise vision.VisionConfigError('magpie base URL not configured')
    base = vision_magpie.validate_magpie_base_url(base_url, allow_empty=False)
    keys = vision_gateways.split_gateway_keys(raw_key)
    if not keys and not vision_magpie.magpie_is_loopback(base):
        raise vision.VisionConfigError('magpie API key not configured')
    refs = await _load_refs(reference_images, task_dir)
    use_gemini = vision_gateways.is_gemini_native_image_model(inner_model)

    async def _invoke(c: httpx.AsyncClient, active_key: str | None) -> bytes:
        if use_gemini:
            try:
                return await _post_gemini_generate(
                    client=c,
                    base_url=base,
                    api_key=active_key,
                    model=inner_model,
                    prompt=prompt,
                    aspect_ratio=aspect_ratio,
                    resolution=resolution,
                    refs=refs,
                )
            except RuntimeError as exc:
                if not _is_v1beta_unsupported(exc):
                    raise
        return await _post_magpie_images(
            client=c,
            base_url=base,
            api_key=active_key,
            model=inner_model,
            prompt=prompt,
            aspect_ratio=aspect_ratio,
            resolution=resolution,
            resolved_size=resolved_size,
            refs=refs,
            edit_references=edit_references,
        )

    if client is not None:
        return await _run_with_keys(
            keys=keys,
            base_url=base,
            run_once=lambda k: _invoke(client, k),
        )
    async with httpx.AsyncClient(
        timeout=vision_magpie.MAGPIE_GENERATION_TIMEOUT_S,
        trust_env=not vision_magpie.magpie_is_loopback(base),
    ) as own:
        return await _run_with_keys(
            keys=keys,
            base_url=base,
            run_once=lambda k: _invoke(own, k),
        )


async def dispatch_nano_detail(
    *,
    prompt: str,
    model: str,
    aspect_ratio: str,
    resolution: str,
    reference_images: list[str],
    task_dir: Path,
    client: httpx.AsyncClient | None = None,
) -> bytes:
    """Dispatch Gemini-native nano-banana request with selected imageSize."""
    base_raw = vision.get_nano_banana_base()
    if not base_raw:
        raise vision.VisionConfigError('nano-banana base URL not configured')
    base = base_raw.rstrip('/')
    is_loopback = vision_magpie.magpie_is_loopback(base)
    keys = vision_gateways.split_gateway_keys(vision.get_nano_banana_api_key())
    if not keys and not is_loopback:
        raise vision.VisionConfigError('nano-banana API key not configured')
    refs = await _load_refs(reference_images, task_dir)

    if client is not None:
        return await _run_with_keys(
            keys=keys,
            base_url=base,
            run_once=lambda k: _post_gemini_generate(
                client=client,
                base_url=base,
                api_key=k,
                model=model,
                prompt=prompt,
                aspect_ratio=aspect_ratio,
                resolution=resolution,
                refs=refs,
            ),
        )
    async with httpx.AsyncClient(
        timeout=vision_nano_banana.NANO_BANANA_TIMEOUT_S,
        trust_env=not is_loopback,
    ) as own:
        return await _run_with_keys(
            keys=keys,
            base_url=base,
            run_once=lambda k: _post_gemini_generate(
                client=own,
                base_url=base,
                api_key=k,
                model=model,
                prompt=prompt,
                aspect_ratio=aspect_ratio,
                resolution=resolution,
                refs=refs,
            ),
        )


async def dispatch_birdsun_detail(
    *,
    prompt: str,
    model: str,
    resolved_size: str,
    reference_images: list[str],
    task_dir: Path,
    client: httpx.AsyncClient | None = None,
) -> bytes:
    """Dispatch Birdsun multipart/json request with resolution-scaled size."""
    keys = vision_gateways.split_gateway_keys(vision.get_birdsun_api_keys())
    if not keys:
        raise vision.VisionConfigError('birdsun API key not configured')
    base = (
        vision.get_birdsun_base() or vision_birdsun.BIRDSUN_DEFAULT_BASE
    ).rstrip('/')
    refs = await _load_refs(reference_images, task_dir)
    if len(refs) > 1:
        raise vision.VisionConfigError(
            'birdsun multipart edits accept a single reference image'
        )

    async def _send(c: httpx.AsyncClient, active_key: str | None) -> bytes:
        headers = {'User-Agent': vision_birdsun.BIRDSUN_USER_AGENT}
        if active_key:
            headers['Authorization'] = f'Bearer {active_key}'
        if refs:
            name, raw, mime, _url = refs[0]
            resp = await c.post(
                f'{base}/images/edits',
                headers=headers,
                data={
                    'model': model,
                    'prompt': prompt,
                    'n': '1',
                    'size': resolved_size,
                },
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
                    'size': resolved_size,
                    'response_format': 'b64_json',
                },
            )
        try:
            payload = resp.json()
        except ValueError as exc:
            raise RuntimeError(
                f'birdsun generation failed: HTTP {resp.status_code}'
            ) from exc
        data = payload.get('data') if isinstance(payload, dict) else None
        if data:
            item = data[0]
            if item.get('b64_json'):
                return base64.b64decode(item['b64_json'])
            if item.get('url'):
                img = await c.get(
                    item['url'],
                    headers={'User-Agent': vision_birdsun.BIRDSUN_USER_AGENT},
                )
                return img.content
        err = (
            (payload.get('error') or {})
            if isinstance(payload, dict)
            else payload
        )
        raise RuntimeError(
            f'birdsun generation failed (HTTP {resp.status_code}): '
            f'{err or payload}'
        )

    if client is not None:
        return await _run_with_keys(
            keys=keys,
            base_url=base,
            run_once=lambda k: _send(client, k),
        )
    async with httpx.AsyncClient(
        timeout=vision_birdsun.BIRDSUN_TIMEOUT_S
    ) as own:
        return await _run_with_keys(
            keys=keys,
            base_url=base,
            run_once=lambda k: _send(own, k),
        )
