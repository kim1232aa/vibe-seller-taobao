"""Unified AI gateway wrappers for Buyer Show vision reverse & image generation."""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Callable
import io
import logging
from pathlib import Path
import shutil
import tempfile
from typing import Any

import httpx
from PIL import Image, ImageOps, UnidentifiedImageError

from app import vision, vision_gateways, vision_magpie
from app.buyershow.prompts import (
    IDENTIFY_PRODUCT_SYSTEM_PROMPT,
    REVERSE_SYSTEM_PROMPT,
    parse_product_identification_json,
    parse_reverse_result,
)
from app.main_3_4 import gateway_health
from app.main_3_4.ai_generator_prompts import (
    RATIO_NONCOMPLIANT_GENERATION_MODELS,
)
from app.main_3_4.model_registry import default_generation, default_review
from app.main_3_4.vision_reviewer import KNOWN_NON_VISION_MODELS

logger = logging.getLogger(__name__)

_VISION_TIMEOUT_S = 120.0
_GEN_TIMEOUT_S = 240.0

IDENTIFY_MAX_SIZE = 768
REVERSE_MAX_SIZE = 1024
JPEG_QUALITY = 75
RETRY_DELAY_S = 1.5
RETRYABLE_HTTP_STATUSES = (502, 503, 504)


class BuyerShowError(RuntimeError):
    """Structured error raised by the Buyer Show service/gateway."""

    def __init__(
        self, code: str, message: str, *, status_code: int = 400
    ) -> None:
        self.code = code
        self.message = message
        self.status_code = status_code
        super().__init__(f'{code}: {message}')


def resolve_brief_gateway_keys(
    chosen_model: str,
) -> tuple[str | None, list[str], str]:
    """Resolve ``(base_url, all_keys, bare_model)`` using public vision helpers."""
    provider_id, inner_model = vision_gateways.split_gateway_model(chosen_model)
    if provider_id:
        providers = vision.get_image_providers()
        provider = next(
            (p for p in providers if p.get('id') == provider_id), None
        )
        if provider is None or not inner_model:
            return None, [], inner_model
        base = (
            vision.validate_magpie_base_url(
                provider.get('base_url') or None, allow_empty=True
            )
            or None
        )
        keys = vision_gateways.split_gateway_keys(provider.get('api_key'))
        return base, keys, inner_model

    base = (
        vision.validate_magpie_base_url(
            vision.get_magpie_base_url(), allow_empty=True
        )
        or None
    )
    keys = vision_gateways.split_gateway_keys(vision.get_magpie_api_key())
    return base, keys, inner_model


def resolve_brief_gateway(
    chosen_model: str,
) -> tuple[str | None, str | None, str]:
    """Resolve ``(base_url, best_healthy_key, bare_model)`` via health coordinator."""
    base, keys, inner_model = resolve_brief_gateway_keys(chosen_model)
    if not base or not keys:
        return base, None, inner_model
    health_map = vision_gateways.resolve_gateway_key_health(
        vision.load_vision_config(),
        base_url=base,
        keys=keys,
        mask=vision.mask_key,
    )
    ordered = gateway_health.get_default_coordinator().order_keys(
        keys, health_by_key=health_map
    )
    return base, (ordered[0] if ordered else None), inner_model


def _validate_vision_gateway(
    review_model: str | None = None,
) -> tuple[str, list[str], str, str]:
    chosen = (review_model or '').strip() or default_review()
    if not chosen:
        raise BuyerShowError(
            'gateway_not_configured',
            '未配置可用的视觉反推模型，请先在设置中配置 AI 网关',
            status_code=400,
        )
    _, bare = vision_gateways.split_gateway_model(chosen)
    if chosen in KNOWN_NON_VISION_MODELS or bare in KNOWN_NON_VISION_MODELS:
        raise BuyerShowError(
            'invalid_request',
            f'模型 {chosen} 为纯文本模型，不支持图片视觉反推',
            status_code=400,
        )
    base, keys, gateway_model = resolve_brief_gateway_keys(chosen)
    if not base:
        raise BuyerShowError(
            'gateway_not_configured',
            '未配置 AI 视觉网关地址，请先在设置中配置网关后再试',
            status_code=400,
        )
    if not keys and not vision.magpie_is_loopback(base):
        raise BuyerShowError(
            'gateway_not_configured',
            '未配置 AI 视觉网关 API Key，请先在设置中配置凭据后再试',
            status_code=400,
        )
    return base, keys, gateway_model, chosen


def check_vision_credentials(
    review_model: str | None = None,
) -> tuple[str, str | None, str, str]:
    """Verify vision gateway URL, key, and 24h cooldown before any network call."""
    base, keys, gateway_model, chosen = _validate_vision_gateway(review_model)
    if not keys:
        return base, None, gateway_model, chosen
    health_map = vision_gateways.resolve_gateway_key_health(
        vision.load_vision_config(),
        base_url=base,
        keys=keys,
        mask=vision.mask_key,
    )
    ordered = gateway_health.get_default_coordinator().order_keys(
        keys, health_by_key=health_map
    )
    if not ordered:
        raise BuyerShowError(
            'all_keys_in_cooldown',
            '视觉网关所有已配置密钥均处于 24h 冷却中，请在设置中解除冷却或等待恢复',
            status_code=503,
        )
    return base, ordered[0], gateway_model, chosen


def check_generation_credentials(
    ai_model: str | None = None,
) -> tuple[str, str, str]:
    """Verify image-generation gateway credentials before any network call."""
    chosen = (ai_model or '').strip() or default_generation()
    if not chosen:
        raise BuyerShowError(
            'gateway_not_configured',
            '未发现可用的生图模型，请先在设置中配置网关',
            status_code=400,
        )
    _, bare = vision_gateways.split_gateway_model(chosen)
    if (
        chosen in RATIO_NONCOMPLIANT_GENERATION_MODELS
        or bare in RATIO_NONCOMPLIANT_GENERATION_MODELS
    ):
        raise BuyerShowError(
            'invalid_request',
            f'模型 {chosen} 不遵守尺寸比例参数，无法生成 27:16 三联图',
            status_code=400,
        )

    try:
        resolved_model, provider = (
            vision_gateways.resolve_workbench_generation_route(chosen)
        )
    except vision.VisionConfigError as exc:
        raise BuyerShowError(
            'invalid_request', str(exc), status_code=400
        ) from exc

    if vision.is_fake():
        return chosen, resolved_model, provider

    coord = gateway_health.get_default_coordinator()
    cfg = vision.load_vision_config()
    if provider == 'magpie':
        prefix, inner = vision_gateways.split_gateway_model(resolved_model)
        if prefix:
            providers = vision.get_image_providers()
            row = next((p for p in providers if p.get('id') == prefix), None)
            if row is None or not inner:
                raise BuyerShowError(
                    'gateway_not_configured',
                    f'生图网关 {prefix} 未配置或不可用',
                    status_code=400,
                )
            base = str(row.get('base_url') or '').strip()
            keys = vision_gateways.split_gateway_keys(row.get('api_key'))
        else:
            base = vision.get_magpie_base_url() or ''
            keys = vision_gateways.split_gateway_keys(vision.get_magpie_api_key())
        if not base:
            raise BuyerShowError(
                'gateway_not_configured',
                '未配置生图网关地址，请先在设置中配置网关后再试',
                status_code=400,
            )
        if not keys and not vision.magpie_is_loopback(base):
            raise BuyerShowError(
                'gateway_not_configured',
                '未配置生图网关 API Key，请先在设置中配置凭据后再试',
                status_code=400,
            )
        if keys:
            health_map = vision_gateways.resolve_gateway_key_health(
                cfg, base_url=base, keys=keys, mask=vision.mask_key
            )
            if not coord.order_keys(keys, health_by_key=health_map):
                raise BuyerShowError(
                    'all_keys_in_cooldown',
                    '生图网关所有已配置密钥均处于 24h 冷却中，请在设置中解除冷却或等待恢复',
                    status_code=503,
                )
    elif not vision.backend_configured(provider):
        raise BuyerShowError(
            'gateway_not_configured',
            f'未配置 {provider} 生图网关凭据，请先在设置中配置后再试',
            status_code=400,
        )
    elif provider in ('birdsun', 'nano'):
        keys = (
            vision.get_birdsun_api_keys()
            if provider == 'birdsun'
            else vision_gateways.split_gateway_keys(
                vision.get_nano_banana_api_key()
            )
        )
        base = (
            vision.get_birdsun_base() or 'https://birdsun.click/v1'
            if provider == 'birdsun'
            else vision.get_nano_banana_base()
        )
        if keys:
            health_map = vision_gateways.resolve_gateway_key_health(
                cfg, base_url=base, keys=keys, mask=vision.mask_key
            )
            if not coord.order_keys(keys, health_by_key=health_map):
                raise BuyerShowError(
                    'all_keys_in_cooldown',
                    f'{provider} 生图网关所有已配置密钥均处于 24h 冷却中，请在设置中解除冷却或等待恢复',
                    status_code=503,
                )

    return chosen, resolved_model, provider


def gateway_readiness(
    *,
    same_conv_available: bool = False,
    same_conv_reason: str = '',
) -> dict[str, Any]:
    """Return non-sensitive readiness flags for the UI status banner."""
    vision_ready = True
    vision_reason = ''
    try:
        check_vision_credentials(None)
    except BuyerShowError as exc:
        vision_ready = False
        vision_reason = exc.message

    generation_ready = True
    generation_reason = ''
    try:
        check_generation_credentials(None)
    except BuyerShowError as exc:
        generation_ready = False
        generation_reason = exc.message

    return {
        'vision_ready': vision_ready,
        'generation_ready': generation_ready,
        'vision_reason': vision_reason,
        'generation_reason': generation_reason,
        'same_conv_available': same_conv_available,
        'same_conv_reason': same_conv_reason,
    }


def _encode_image_data_url_sync(
    path: Path,
    *,
    max_side: int = REVERSE_MAX_SIZE,
    quality: int = JPEG_QUALITY,
) -> str:
    with Image.open(path) as opened:
        rgb = ImageOps.exif_transpose(opened).convert('RGB')
    rgb.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    rgb.save(buf, format='JPEG', quality=quality)
    b64 = base64.b64encode(buf.getvalue()).decode('ascii')
    return f'data:image/jpeg;base64,{b64}'


def _verify_generated_image_sync(raw_bytes: bytes) -> None:
    if not raw_bytes:
        raise BuyerShowError(
            'generation_failed', '生图接口返回图片内容为空', status_code=502
        )
    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            img.verify()
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise BuyerShowError(
            'generation_failed',
            f'生图接口返回图片损坏或无法识别: {exc}',
            status_code=502,
        ) from exc


def _stage_reference_files_sync(
    paths: list[Path], staging_parent: Path | None
) -> tuple[Path, list[str]]:
    if staging_parent is not None:
        staging_parent.mkdir(parents=True, exist_ok=True)
    tmp_dir = Path(
        tempfile.mkdtemp(
            prefix='bs_refs_',
            dir=str(staging_parent) if staging_parent else None,
        )
    )
    names: list[str] = []
    try:
        for idx, src in enumerate(paths, start=1):
            suffix = src.suffix.lower() or '.jpg'
            name = f'ref_{idx}{suffix}'
            shutil.copy2(src, tmp_dir / name)
            names.append(name)
    except Exception:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise
    return tmp_dir, names


def _is_transient_message(text: str) -> bool:
    lowered = text.lower()
    return any(
        marker in lowered
        for marker in (
            'http 502',
            'http 503',
            'http 504',
            '502 bad gateway',
            '503 service',
            '504 gateway',
            'timeout',
            'timed out',
            'connect',
            'connection',
        )
    )


async def _post_vision_chat(
    *,
    prompt_text: str,
    image_path: Path,
    max_side: int = REVERSE_MAX_SIZE,
    quality: int = JPEG_QUALITY,
    review_model: str | None = None,
    client: httpx.AsyncClient | None = None,
    stop_checker: Callable[[], bool] | None = None,
    retry_delay_s: float = RETRY_DELAY_S,
) -> tuple[str, str]:
    base, keys, gw_model, full_model = _validate_vision_gateway(review_model)
    data_url = await asyncio.to_thread(
        _encode_image_data_url_sync,
        image_path,
        max_side=max_side,
        quality=quality,
    )
    body = {
        'model': gw_model,
        'messages': [
            {
                'role': 'user',
                'content': [
                    {'type': 'text', 'text': prompt_text},
                    {'type': 'image_url', 'image_url': {'url': data_url}},
                ],
            }
        ],
    }
    url = f'{base.rstrip("/")}/v1/chat/completions'

    async def _send_with_retry(
        active_client: httpx.AsyncClient, active_key: str | None
    ) -> httpx.Response:
        headers = {'User-Agent': vision.MAGPIE_USER_AGENT}
        if active_key:
            headers['Authorization'] = f'Bearer {active_key}'
        resp: httpx.Response | None = None
        for attempt in range(1, 3):
            if stop_checker and stop_checker():
                raise BuyerShowError(
                    'cancelled', '任务已被用户手动停止', status_code=499
                )
            try:
                resp = await asyncio.wait_for(
                    active_client.post(url, headers=headers, json=body),
                    timeout=_VISION_TIMEOUT_S,
                )
            except (httpx.TimeoutException, TimeoutError) as exc:
                if attempt < 2 and not (stop_checker and stop_checker()):
                    await asyncio.sleep(retry_delay_s)
                    continue
                raise BuyerShowError(
                    'timeout',
                    f'视觉网关请求超时: {type(exc).__name__}',
                    status_code=504,
                ) from exc
            except (httpx.ConnectError, httpx.RemoteProtocolError) as exc:
                if attempt < 2 and not (stop_checker and stop_checker()):
                    await asyncio.sleep(retry_delay_s)
                    continue
                raise BuyerShowError(
                    'reverse_failed',
                    f'视觉网关连接异常: {exc}',
                    status_code=502,
                ) from exc
            except httpx.HTTPError as exc:
                raise BuyerShowError(
                    'reverse_failed',
                    f'视觉网关网络异常: {exc}',
                    status_code=502,
                ) from exc

            if resp.status_code in RETRYABLE_HTTP_STATUSES and attempt < 2:
                if stop_checker and stop_checker():
                    raise BuyerShowError(
                        'cancelled', '任务已被用户手动停止', status_code=499
                    )
                await asyncio.sleep(retry_delay_s)
                continue
            break
        assert resp is not None
        return resp

    try:
        if client is not None:
            resp = await vision_magpie.run_http_with_gateway_keys(
                keys=keys,
                base_url=base,
                send_once=lambda k: _send_with_retry(client, k),
            )
        else:
            async with httpx.AsyncClient(
                timeout=_VISION_TIMEOUT_S,
                trust_env=not vision.magpie_is_loopback(base),
            ) as own:
                resp = await vision_magpie.run_http_with_gateway_keys(
                    keys=keys,
                    base_url=base,
                    send_once=lambda k: _send_with_retry(own, k),
                )
    except vision_magpie.AllGatewayKeysInCooldown as exc:
        raise BuyerShowError(
            'all_keys_in_cooldown',
            '视觉网关所有已配置密钥均处于 24h 冷却中，请在设置中解除冷却或等待恢复',
            status_code=503,
        ) from exc

    if resp.status_code != 200:
        raise BuyerShowError(
            'reverse_failed',
            f'视觉网关返回 HTTP {resp.status_code}: {resp.text[:200]}',
            status_code=502,
        )
    try:
        payload = resp.json()
        content = payload['choices'][0]['message']['content']
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise BuyerShowError(
            'reverse_failed',
            '视觉网关返回内容无法解析',
            status_code=502,
        ) from exc

    if isinstance(content, list):
        content = ''.join(
            part.get('text', '') for part in content if isinstance(part, dict)
        )
    text = str(content or '').strip()
    if not text:
        raise BuyerShowError(
            'reverse_failed',
            '视觉网关返回内容为空',
            status_code=502,
        )
    return text, full_model


async def reverse_analyze_image(
    image_path: Path,
    *,
    review_model: str | None = None,
    client: httpx.AsyncClient | None = None,
    stop_checker: Callable[[], bool] | None = None,
    retry_delay_s: float = RETRY_DELAY_S,
) -> dict[str, Any]:
    """Run buyer-show visual reverse engineering (max_size=1024, quality=75)."""
    raw_text, used_model = await _post_vision_chat(
        prompt_text=REVERSE_SYSTEM_PROMPT,
        image_path=image_path,
        max_side=REVERSE_MAX_SIZE,
        quality=JPEG_QUALITY,
        review_model=review_model,
        client=client,
        stop_checker=stop_checker,
        retry_delay_s=retry_delay_s,
    )
    parsed = parse_reverse_result(raw_text)
    parsed['model_used'] = used_model
    return parsed


async def identify_product_image(
    image_path: Path,
    *,
    color_hint: str = '',
    review_model: str | None = None,
    client: httpx.AsyncClient | None = None,
    stop_checker: Callable[[], bool] | None = None,
    retry_delay_s: float = RETRY_DELAY_S,
) -> dict[str, str]:
    """Identify product category, form, and usage (max_size=768, quality=75)."""
    hint = f'\n【商家规格/色系提示】：{color_hint}' if color_hint else ''
    prompt_text = (
        f'{IDENTIFY_PRODUCT_SYSTEM_PROMPT}\n\n'
        '请仔细观察此商品参考图并严格输出 JSON。'
        f'{hint}'
    )
    raw_text, _ = await _post_vision_chat(
        prompt_text=prompt_text,
        image_path=image_path,
        max_side=IDENTIFY_MAX_SIZE,
        quality=JPEG_QUALITY,
        review_model=review_model,
        client=client,
        stop_checker=stop_checker,
        retry_delay_s=retry_delay_s,
    )
    parsed = parse_product_identification_json(raw_text)
    if not any(parsed.values()):
        raise BuyerShowError(
            'reverse_failed',
            '商品特征识别未返回有效结构化字段',
            status_code=502,
        )
    return parsed


async def generate_buyershow_image(
    *,
    prompt: str,
    reference_paths: list[Path],
    aspect_ratio: str,
    ai_model: str | None = None,
    staging_parent: Path | None = None,
    client: httpx.AsyncClient | None = None,
    stop_checker: Callable[[], bool] | None = None,
    retry_delay_s: float = RETRY_DELAY_S,
) -> tuple[bytes, str]:
    """Generate a 27:16 triptych or 9:16 buyer-show image via ``app.vision``."""
    requested_model, resolved_model, provider = check_generation_credentials(
        ai_model
    )
    tmp_dir, ref_names = await asyncio.to_thread(
        _stage_reference_files_sync, reference_paths, staging_parent
    )
    try:
        call_kwargs: dict[str, Any] = {
            'prompt': prompt,
            'model': resolved_model,
            'reference_images': ref_names,
            'task_dir': tmp_dir,
            'aspect_ratio': aspect_ratio,
            'provider': provider,
            'magpie_edit_references': len(ref_names) > 1,
        }
        if client is not None:
            call_kwargs['client'] = client

        raw_bytes = b''
        for attempt in range(1, 3):
            if stop_checker and stop_checker():
                raise BuyerShowError(
                    'cancelled', '任务已被用户手动停止', status_code=499
                )
            try:
                raw_bytes = await asyncio.wait_for(
                    vision.generate_image(**call_kwargs),
                    timeout=_GEN_TIMEOUT_S,
                )
                break
            except vision.VisionConfigError as exc:
                raise BuyerShowError(
                    'gateway_not_configured', str(exc), status_code=400
                ) from exc
            except vision.AspectRatioMismatch as exc:
                raise BuyerShowError(
                    'aspect_mismatch', str(exc), status_code=422
                ) from exc
            except vision.RatioUnsupported as exc:
                raise BuyerShowError(
                    'invalid_request', str(exc), status_code=400
                ) from exc
            except (httpx.TimeoutException, TimeoutError) as exc:
                if attempt < 2 and not (stop_checker and stop_checker()):
                    await asyncio.sleep(retry_delay_s)
                    continue
                raise BuyerShowError(
                    'timeout',
                    f'生图请求超时: {type(exc).__name__}',
                    status_code=504,
                ) from exc
            except (httpx.ConnectError, httpx.RemoteProtocolError) as exc:
                if attempt < 2 and not (stop_checker and stop_checker()):
                    await asyncio.sleep(retry_delay_s)
                    continue
                raise BuyerShowError(
                    'generation_failed',
                    f'生图连接异常: {exc}',
                    status_code=502,
                ) from exc
            except Exception as exc:
                msg = str(exc).strip() or type(exc).__name__
                if '24h upload-quota cooldown' in msg:
                    raise BuyerShowError(
                        'all_keys_in_cooldown',
                        '生图网关所有已配置密钥均处于 24h 冷却中，请在设置中解除冷却或等待恢复',
                        status_code=503,
                    ) from exc
                if (
                    attempt < 2
                    and _is_transient_message(msg)
                    and not (stop_checker and stop_checker())
                ):
                    await asyncio.sleep(retry_delay_s)
                    continue
                raise BuyerShowError(
                    'generation_failed',
                    msg,
                    status_code=502,
                ) from exc

        await asyncio.to_thread(_verify_generated_image_sync, raw_bytes)
    finally:
        await asyncio.shield(asyncio.to_thread(shutil.rmtree, tmp_dir, True))

    return raw_bytes, requested_model
