"""Magpie gateway helpers, URL/provider validation, and capability metadata.

Split out of ``app/vision.py`` so that module stays well under the
800-line limit while re-exporting these public helpers for callers and
sibling modules (e.g. ``app/main_3_4/vision_reviewer.py``).
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Awaitable, Callable
import logging
from pathlib import Path
import re
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import httpx

from app import request_log, vision_models

if TYPE_CHECKING:
    from app.main_3_4 import gateway_health

logger = logging.getLogger(__name__)

# Maximum reference images accepted on a single confirm card (shared by
# capability metadata and the confirm-route cap).
MAX_CARD_REFERENCES = 14
MAGPIE_GENERATION_TIMEOUT_S = 240.0

VALID_PROVIDERS = ('kie', 'magpie')


def magpie_is_loopback(base_url: str) -> bool:
    """True for a gateway on this machine (loopback skips the HTTP proxy)."""
    host = (urlsplit(base_url).hostname or '').lower()
    return host in ('localhost', '::1') or host.startswith('127.')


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

# Magpie live call (2026-11-24): size=1024x1365 for 3:4 returned 1086x1448
# (upstream actual returned dimensions may differ from requested size, so
# callers enforce downstream never-upscale checks). Short side raised to 1440
# so generic 3:4 requests 1440x1920 and 1:1 requests 1440x1440.
_MAGPIE_SIZE_SHORT = 1440

# Official legal sizes per model (mirrors frontend/src/constants/modelImageSizes.ts).
_SEEDREAM_5_LITE_2K = {
    '1:1': (2048, 2048), '4:3': (2304, 1728), '3:4': (1728, 2304),
    '16:9': (2848, 1600), '9:16': (1600, 2848), '3:2': (2496, 1664),
    '2:3': (1664, 2496), '21:9': (3136, 1344),
}
_SEEDREAM_5_LITE_3K = {
    '1:1': (3072, 3072), '4:3': (3456, 2592), '3:4': (2592, 3456),
    '16:9': (4096, 2304), '9:16': (2304, 4096), '3:2': (3744, 2496),
    '2:3': (2496, 3744), '21:9': (4704, 2016),
}
_SEEDREAM_4_5_2K = {
    '1:1': (2048, 2048), '4:3': (2304, 1728), '3:4': (1728, 2304),
    '16:9': (2560, 1440), '9:16': (1440, 2560), '3:2': (2496, 1664),
    '2:3': (1664, 2496), '21:9': (3024, 1296),
}
_SEEDREAM_4_4K = {
    '1:1': (4096, 4096), '4:3': (4694, 3520), '3:2': (4992, 3328),
    '16:9': (5404, 3040), '21:9': (6198, 2656),
}
_SEEDREAM_4_1K = {'1:1': (1024, 1024)}
_SEEDREAM_4_2K = {
    '1:1': (2048, 2048), '4:3': (2304, 1728), '3:2': (2496, 1664),
    '16:9': (2560, 1440), '21:9': (3024, 1296),
}
_QWEN_IMAGE_2_REC = {
    '1:1': (2048, 2048), '16:9': (2688, 1536), '9:16': (1536, 2688),
    '4:3': (2368, 1728), '3:4': (1728, 2368),
}
_MODEL_SIZE_PROFILES: dict[str, tuple[str, dict[str, dict[str, tuple[int, int]]]]] = {
    'doubao_seedream_5': ('2K', {'2K': _SEEDREAM_5_LITE_2K, '3K': _SEEDREAM_5_LITE_3K}),
    'doubao_seedream_5_lite': ('2K', {'2K': _SEEDREAM_5_LITE_2K, '3K': _SEEDREAM_5_LITE_3K}),
    'doubao_seedream_5_pro': ('2K', {'1K': _SEEDREAM_4_1K, '2K': _SEEDREAM_4_2K}),
    'doubao_seedream_4_5': ('2K', {'2K': _SEEDREAM_4_5_2K, '4K': _SEEDREAM_4_4K}),
    'doubao_seedream_4_0': ('2K', {'1K': _SEEDREAM_4_1K, '2K': _SEEDREAM_4_2K, '4K': _SEEDREAM_4_4K}),
    'qwen_image_2_0': ('2K', {'2K': _QWEN_IMAGE_2_REC}),
    'qwen_image_2_0_pro': ('2K', {'2K': _QWEN_IMAGE_2_REC}),
    'qwen_image_2_0_pro_2026_06_22': ('2K', {'2K': _QWEN_IMAGE_2_REC}),
}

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

    Any ``http(s)://host`` origin is accepted: a gateway on this machine
    speaks plain http. A trailing ``/v1`` is dropped because callers append
    ``/v1/images/...`` themselves, so pasting either form works.
    """
    if url is None:
        cleaned = ''
    elif isinstance(url, str):
        cleaned = url.strip()
    else:
        raise VisionConfigError(
            'magpie_base_url must be a string; use http:// or https://'
        )

    if not cleaned:
        if allow_empty:
            return ''
        raise VisionConfigError('magpie base URL not configured')

    parsed = urlsplit(cleaned)
    scheme = (parsed.scheme or '').lower()
    if scheme not in ('http', 'https'):
        scheme_label = parsed.scheme or '(none)'
        raise VisionConfigError(
            f'magpie_base_url scheme {scheme_label!r} is not supported; '
            'use http:// or https://'
        )
    if not parsed.netloc or parsed.query or parsed.fragment:
        raise VisionConfigError(
            'magpie_base_url must be a valid http(s):// URL with a host'
        )
    path = parsed.path.rstrip('/')
    if path.lower() == '/v1':
        path = ''
    return f'{scheme}://{parsed.netloc}{path}'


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


def _compute_magpie_size(ratio: str, *, short: int = _MAGPIE_SIZE_SHORT) -> str:
    rw, rh = parse_ratio(ratio)
    if rw <= rh:
        width = short
        height = max(1, round(short * rh / rw))
    else:
        height = short
        width = max(1, round(short * rw / rh))
    return f'{width}x{height}'


def _resolve_magpie_profile_size(
    ratio: str, model: str | None = None
) -> tuple[str, str]:
    parse_ratio(ratio)
    bare = (model or '').strip().lower().rsplit(':', 1)[-1].rsplit('/', 1)[-1]
    norm = re.sub(r'[.-]', '_', bare)
    tier_m = re.search(r'_(\d+k)$', norm)
    explicit_tier = tier_m.group(1).upper() if tier_m else None
    strategy = re.sub(r'_\d+k$', '', norm)
    if strategy not in _MODEL_SIZE_PROFILES:
        strategy = re.sub(r'_(?:\d{6}|\d{8}|\d{4}_\d{2}_\d{2})$', '', strategy)
        strategy = re.sub(r'^(seedream|seedance)_', r'doubao_\1_', strategy)
        strategy = re.sub(
            r'^doubao_seedream_5_0(?=_|$)', 'doubao_seedream_5', strategy
        )
    if strategy not in _MODEL_SIZE_PROFILES:
        return _compute_magpie_size(ratio), explicit_tier or '2K'

    default_tier, tiers = _MODEL_SIZE_PROFILES[strategy]
    if explicit_tier and explicit_tier in tiers and ratio in tiers[explicit_tier]:
        w, h = tiers[explicit_tier][ratio]
        return f'{w}x{h}', explicit_tier
    choices = [(t, map_[ratio]) for t, map_ in tiers.items() if ratio in map_]
    if not choices:
        raise RatioUnsupported(
            f'model {model!r} does not support aspect ratio {ratio!r} '
            '(unsupported-for-ratio)'
        )
    req_w, req_h = (1440, 1920) if ratio == '3:4' else (_MAGPIE_SIZE_SHORT, _MAGPIE_SIZE_SHORT)
    qualifying = [(t, wh) for t, wh in choices if wh[0] >= req_w and wh[1] >= req_h]
    if qualifying:
        picked = next((c for c in qualifying if c[0] == default_tier), None)
        chosen_t, (w, h) = picked or min(qualifying, key=lambda c: c[1][0] * c[1][1])
    else:
        chosen_t, (w, h) = max(choices, key=lambda c: c[1][0] * c[1][1])
    return f'{w}x{h}', chosen_t


def magpie_size(
    ratio: str, *, short: int = _MAGPIE_SIZE_SHORT, model: str | None = None
) -> str:
    """``{width}x{height}`` for magpie's ``size`` field (model-aware)."""
    if model is not None:
        return _resolve_magpie_profile_size(ratio, model)[0]
    return _compute_magpie_size(ratio, short=short)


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
    if not base_url:
        raise VisionConfigError('magpie base URL not configured')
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
            resolved_size, resolved_res = _resolve_magpie_profile_size(
                aspect_ratio, model
            )
            body['size'] = aspect_ratio
            body['resolution'] = resolved_res
            body['prompt'] = (
                f'Generate at {resolved_size} resolution. '
                f'Use a {aspect_ratio} canvas. {prompt}'
            )
        else:
            resolved_size, _ = _resolve_magpie_profile_size(
                aspect_ratio, model
            )
            body['size'] = resolved_size
            body['aspect_ratio'] = aspect_ratio
    logger.info('magpie generate model=%s key=%s', model, masked_key)

    endpoint = 'edits' if edit else 'generations'

    async def _send(c: httpx.AsyncClient) -> bytes:
        with request_log.track_call(
            base_url=base, model=model, credential=api_key, prompt=prompt,
            operation='image_edit' if edit else 'image_generate',
            reference_count=len(payloads), size=body.get('size'),
        ) as call:
            resp = await c.post(
                f'{base}/v1/images/{endpoint}',
                headers=magpie_headers(api_key),
                json=body,
            )
            call.observe(resp)
            if not (
                edit
                and resp.status_code in (400, 415, 422)
                and len(refs) == 1
                and task_dir is not None
                and not refs[0].startswith(('http://', 'https://', 'data:'))
            ):
                return await _decode(c, resp)

        from app import vision_birdsun  # noqa: PLC0415

        return await vision_birdsun.generate_birdsun(
            api_keys=[api_key] if api_key else [''],
            base_url=f'{base}/v1',
            masked_key=masked_key,
            prompt=prompt,
            model=model,
            aspect_ratio=aspect_ratio,
            reference_images=refs,
            task_dir=task_dir,
            client=c,
            use_health=False,
        )

    async def _decode(c: httpx.AsyncClient, resp: httpx.Response) -> bytes:
        try:
            payload = resp.json()
        except ValueError as e:
            snippet = (resp.text or '').strip()[:300]
            detail = f': {snippet}' if snippet else ''
            raise RuntimeError(
                f'magpie generation failed: HTTP {resp.status_code}{detail}'
            ) from e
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
        timeout=MAGPIE_GENERATION_TIMEOUT_S,
        trust_env=not magpie_is_loopback(base),
    ) as own:
        return await _send(own)


def _is_key_failover_error(exc: Exception) -> bool:
    resp = getattr(exc, 'response', None)
    status = getattr(resp, 'status_code', None)
    if isinstance(status, int) and status in (401, 402, 429):
        return True
    text = str(exc)
    return any(
        marker in text
        for marker in ('HTTP 401', 'HTTP 402', 'HTTP 429', 'status 429')
    )


class AllGatewayKeysInCooldown(RuntimeError):
    """Raised when every configured key for a gateway is in 24h cooldown."""


def upstream_error_from_response(
    resp: object,
) -> gateway_health.UpstreamError:
    """Build a secret-free :class:`UpstreamError` from an HTTP response."""
    from app.main_3_4 import gateway_health  # noqa: PLC0415

    raw_status = getattr(resp, 'status_code', 0)
    status_code = raw_status if isinstance(raw_status, int) else 0
    code = ''
    err_type = ''
    parts: list[str] = []
    json_fn = getattr(resp, 'json', None)
    payload = None
    if callable(json_fn):
        try:
            payload = json_fn()
        except Exception:  # noqa: BLE001
            payload = None
    if isinstance(payload, dict):
        err = payload.get('error')
        if isinstance(err, dict):
            code = str(err.get('code') or '')
            err_type = str(err.get('type') or '')
            msg = err.get('message')
            if isinstance(msg, str) and msg.strip():
                parts.append(msg.strip()[:500])
        elif isinstance(err, str) and err.strip():
            parts.append(err.strip()[:500])
    raw_text = getattr(resp, 'text', '')
    if isinstance(raw_text, str) and raw_text.strip():
        snippet = raw_text.strip()[:500]
        if snippet not in parts:
            parts.append(snippet)
    return gateway_health.UpstreamError(
        status_code=status_code,
        code=code,
        type=err_type,
        message=' '.join(parts)[:500],
    )


async def run_http_with_gateway_keys(
    *,
    keys: Any,
    base_url: str | None,
    send_once: Callable[[str | None], Awaitable[Any]],
    is_success: Callable[[Any], bool] | None = None,
    key_health: Any = None,
    coordinator: gateway_health.GatewayKeyCoordinator | None = None,
) -> Any:
    """Dispatch an HTTP call across gateway keys with health scoring & cooldown."""
    from app import vision, vision_gateways  # noqa: PLC0415
    from app.main_3_4 import gateway_health  # noqa: PLC0415

    clean_keys = vision_gateways.split_gateway_keys(keys)
    if not clean_keys:
        return await send_once(None)

    active_coordinator = coordinator or gateway_health.get_default_coordinator()
    if key_health is None:
        cfg = vision.load_vision_config()
        resolved_health = vision_gateways.resolve_gateway_key_health(
            cfg, base_url=base_url, keys=clean_keys, mask=vision.mask_key
        )
    else:
        resolved_health = vision_gateways.resolve_gateway_key_health(
            None,
            base_url=base_url,
            keys=clean_keys,
            mask=vision.mask_key,
            explicit=key_health,
        )

    check_ok = is_success or (
        lambda r: getattr(r, 'status_code', 200) == 200
    )
    tried: set[str] = set()
    last_resp: Any = None
    last_exc: Exception | None = None

    while True:
        picked = active_coordinator.acquire_key(
            clean_keys,
            health_by_key=resolved_health,
            excluded_identities=tried,
        )
        if picked is None:
            break
        active_key, identity = picked
        try:
            try:
                resp = await send_once(active_key)
            finally:
                active_coordinator.release_key(identity)
        except Exception as exc:
            last_exc = exc
            is_quota, persist_path = active_coordinator.note_error(
                identity, exc
            )
            if is_quota:
                logger.warning(
                    'gateway key %s entered 24h upload-quota cooldown',
                    identity,
                )
                if persist_path is not None:
                    await asyncio.to_thread(
                        active_coordinator.persist_cooldowns, persist_path
                    )
            tried.add(identity)
            if is_quota or _is_key_failover_error(exc):
                continue
            raise

        if check_ok(resp):
            return resp

        last_resp = resp
        upstream = upstream_error_from_response(resp)
        is_quota, persist_path = active_coordinator.note_error(
            identity, upstream
        )
        if is_quota:
            logger.warning(
                'gateway key %s entered 24h upload-quota cooldown',
                identity,
            )
            if persist_path is not None:
                await asyncio.to_thread(
                    active_coordinator.persist_cooldowns, persist_path
                )
        tried.add(identity)
        if is_quota or upstream.status_code in (401, 402, 429):
            continue
        return resp

    if last_resp is not None:
        return last_resp
    if last_exc is not None:
        raise last_exc
    raise AllGatewayKeysInCooldown(
        'all configured gateway keys are in 24h upload-quota cooldown'
    )


def _is_v1beta_unsupported_error(exc: Exception) -> bool:
    text = str(exc).lower()
    return any(
        marker in text
        for marker in ('http 404', 'http 405', 'http 501', 'not found')
    )


async def _invoke_gateway_once(
    *,
    active_key: str | None,
    base_url: str | None,
    masked: str,
    prompt: str,
    model: str,
    aspect_ratio: str | None,
    reference_images: list[str] | None,
    task_dir: Path | None,
    client: httpx.AsyncClient | None,
    edit_references: bool,
    use_gemini_native: bool,
) -> bytes:
    from app import vision_nano_banana  # noqa: PLC0415

    if use_gemini_native:
        try:
            return await vision_nano_banana.generate_nano_banana(
                api_key=active_key,
                base_url=base_url,
                masked_key=masked,
                prompt=prompt,
                model=model,
                aspect_ratio=aspect_ratio,
                reference_images=reference_images,
                task_dir=task_dir,
                client=client,
                use_health=False,
            )
        except RuntimeError as exc:
            if not _is_v1beta_unsupported_error(exc):
                raise
    return await generate_magpie(
        api_key=active_key,
        base_url=base_url,
        masked_key=masked,
        prompt=prompt,
        model=model,
        aspect_ratio=aspect_ratio,
        reference_images=reference_images,
        task_dir=task_dir,
        client=client,
        edit_references=edit_references,
    )


async def generate_unified_gateway(
    *,
    api_key: str | None,
    base_url: str | None,
    mask=None,
    prompt: str,
    model: str,
    aspect_ratio: str | None,
    reference_images: list[str] | None = None,
    task_dir: Path | None = None,
    client: httpx.AsyncClient | None = None,
    edit_references: bool = False,
    key_health: Any = None,
    coordinator: gateway_health.GatewayKeyCoordinator | None = None,
) -> bytes:
    """Dispatch an aggregated gateway call with health scheduling, cooldown, and failover."""
    from app import vision, vision_gateways  # noqa: PLC0415
    from app.main_3_4 import gateway_health  # noqa: PLC0415

    keys = vision_gateways.split_gateway_keys(api_key)
    use_gemini_native = vision_gateways.is_gemini_native_image_model(model)
    if not keys:
        masked = mask(None) if callable(mask) else ''
        return await _invoke_gateway_once(
            active_key=None,
            base_url=base_url,
            masked=masked,
            prompt=prompt,
            model=model,
            aspect_ratio=aspect_ratio,
            reference_images=reference_images,
            task_dir=task_dir,
            client=client,
            edit_references=edit_references,
            use_gemini_native=use_gemini_native,
        )

    active_coordinator = coordinator or gateway_health.get_default_coordinator()
    if key_health is None:
        cfg = vision.load_vision_config()
        resolved_health = vision_gateways.resolve_gateway_key_health(
            cfg, base_url=base_url, keys=keys, mask=mask
        )
    else:
        resolved_health = vision_gateways.resolve_gateway_key_health(
            None, base_url=base_url, keys=keys, mask=mask, explicit=key_health
        )

    tried: set[str] = set()
    last_exc: Exception | None = None

    while True:
        picked = active_coordinator.acquire_key(
            keys,
            health_by_key=resolved_health,
            excluded_identities=tried,
        )
        if picked is None:
            break
        active_key, identity = picked
        masked = mask(active_key) if callable(mask) else identity
        try:
            try:
                return await _invoke_gateway_once(
                    active_key=active_key,
                    base_url=base_url,
                    masked=masked,
                    prompt=prompt,
                    model=model,
                    aspect_ratio=aspect_ratio,
                    reference_images=reference_images,
                    task_dir=task_dir,
                    client=client,
                    edit_references=edit_references,
                    use_gemini_native=use_gemini_native,
                )
            finally:
                active_coordinator.release_key(identity)
        except Exception as exc:
            last_exc = exc
            is_quota, persist_path = active_coordinator.note_error(
                identity, exc
            )
            if is_quota:
                logger.warning(
                    'gateway key %s entered 24h upload-quota cooldown',
                    identity,
                )
                if persist_path is not None:
                    await asyncio.to_thread(
                        active_coordinator.persist_cooldowns, persist_path
                    )
            tried.add(identity)
            if is_quota or _is_key_failover_error(exc):
                continue
            raise

    if last_exc is not None:
        raise last_exc
    raise RuntimeError(
        'magpie generation failed: all configured gateway keys are in 24h upload-quota cooldown'
    )
