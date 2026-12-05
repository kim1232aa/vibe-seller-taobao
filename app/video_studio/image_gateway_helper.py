"""Shared image-generation dispatch and staging for grid & character boards."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
import shutil
import tempfile
from typing import Any

import httpx

from app import vision, vision_gateways
from app.main_3_4 import gateway_health
from app.main_3_4.model_registry import default_generation
from app.video_studio import VideoStudioError
from app.video_studio.safe_paths import validate_and_decode_image_bytes

GenerateImageFn = Callable[..., Awaitable[bytes]]


def resolve_image_route(
    requested_model: str | None = None,
) -> tuple[str, str, str]:
    """Resolve ``(chosen_model, resolved_model, provider)`` fail-closed."""
    chosen = (requested_model or '').strip() or default_generation()
    if not chosen and vision.get_kie_api_key():
        chosen = f'kie:{vision.default_model()}'
    if not chosen:
        raise VideoStudioError(
            'GATEWAY_NOT_CONFIGURED',
            '未配置可用的生图模型，请先在设置中配置 AI 网关',
            status_code=400,
        )
    if chosen.startswith('kie:'):
        inner = chosen.split(':', 1)[1].strip()
        return chosen, vision.resolve_model_id(inner), 'kie'
    if vision.is_known_model(
        chosen
    ) and not vision_gateways.is_unified_gateway_model(chosen):
        return chosen, vision.resolve_model_id(chosen), 'kie'
    try:
        resolved_model, provider = (
            vision_gateways.resolve_workbench_generation_route(chosen)
        )
    except vision.VisionConfigError as exc:
        raise VideoStudioError(
            'INVALID_MODEL', str(exc), status_code=400
        ) from exc
    return chosen, resolved_model, provider


def verify_image_credentials(
    requested_model: str | None = None,
) -> tuple[str, str, str]:
    """Validate credentials & 24h cooldowns before dispatching image gen."""
    chosen, resolved_model, provider = resolve_image_route(requested_model)
    if vision.is_fake():
        return chosen, resolved_model, provider

    cfg = vision.load_vision_config()
    coord = gateway_health.get_default_coordinator()
    if provider == 'kie':
        if not vision.get_kie_api_key():
            raise VideoStudioError(
                'MISSING_CREDENTIALS',
                '未配置 kie.ai API Key，无法生成参考图（已阻断）',
                status_code=400,
            )
        return chosen, resolved_model, provider

    if provider == 'magpie':
        prefix, inner = vision_gateways.split_gateway_model(resolved_model)
        if prefix:
            providers = vision.get_image_providers()
            row = next((p for p in providers if p.get('id') == prefix), None)
            if row is None or not inner:
                raise VideoStudioError(
                    'GATEWAY_NOT_CONFIGURED',
                    f'生图网关 {prefix} 未配置或不可用',
                    status_code=400,
                )
            base = str(row.get('base_url') or '').strip()
            keys = vision_gateways.split_gateway_keys(row.get('api_key'))
        else:
            base = vision.get_magpie_base_url() or ''
            keys = vision_gateways.split_gateway_keys(
                vision.get_magpie_api_key()
            )
        if not base:
            raise VideoStudioError(
                'GATEWAY_NOT_CONFIGURED',
                '未配置生图网关地址，无法调用生图（已阻断）',
                status_code=400,
            )
        if not keys and not vision.magpie_is_loopback(base):
            raise VideoStudioError(
                'MISSING_CREDENTIALS',
                '未配置生图网关 API Key 凭据，无法调用生图（已阻断）',
                status_code=400,
            )
        if keys:
            health_map = vision_gateways.resolve_gateway_key_health(
                cfg, base_url=base, keys=keys, mask=vision.mask_key
            )
            if not coord.order_keys(keys, health_by_key=health_map):
                raise VideoStudioError(
                    'ALL_KEYS_IN_COOLDOWN',
                    '当前网关所有 API Key 均处于 24 小时冷却中',
                    status_code=429,
                )
        return chosen, resolved_model, provider

    if not vision.backend_configured(provider):
        raise VideoStudioError(
            'MISSING_CREDENTIALS',
            f'未配置 {provider} 生图网关凭据（已阻断）',
            status_code=400,
        )
    return chosen, resolved_model, provider


def _stage_ref_files_sync(
    reference_paths: list[Path], staging_parent: Path
) -> tuple[Path, list[str]]:
    staging_parent.mkdir(parents=True, exist_ok=True)
    tmp_dir = Path(tempfile.mkdtemp(prefix='vs_img_refs_', dir=staging_parent))
    names: list[str] = []
    try:
        for idx, src in enumerate(reference_paths[:14], start=1):
            suffix = src.suffix.lower() or '.png'
            name = f'ref_{idx:02d}{suffix}'
            shutil.copy2(src, tmp_dir / name)
            names.append(name)
    except Exception:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise
    return tmp_dir, names


def _cleanup_staging_sync(path: Path) -> None:
    shutil.rmtree(path, ignore_errors=True)


async def generate_studio_image(
    *,
    prompt: str,
    aspect_ratio: str,
    reference_paths: list[Path],
    staging_parent: Path,
    requested_model: str | None = None,
    client: httpx.AsyncClient | None = None,
    generate_fn: GenerateImageFn | None = None,
) -> tuple[bytes, int, int, str, str]:
    """Generate and validate image bytes; returns ``(raw, w, h, ext, model)``."""
    if generate_fn is not None:
        chosen = (requested_model or '').strip() or 'mock/image'
        resolved_model = chosen
        provider = 'magpie'
    else:
        chosen, resolved_model, provider = await asyncio.to_thread(
            verify_image_credentials, requested_model
        )

    tmp_dir, ref_names = await asyncio.to_thread(
        _stage_ref_files_sync, reference_paths, staging_parent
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
        fn = generate_fn or vision.generate_image
        try:
            raw_bytes = await asyncio.wait_for(fn(**call_kwargs), timeout=240.0)
        except VideoStudioError:
            raise
        except vision.VisionConfigError as exc:
            raise VideoStudioError(
                'GATEWAY_NOT_CONFIGURED', str(exc), status_code=400
            ) from exc
        except vision.RatioUnsupported as exc:
            raise VideoStudioError(
                'UNSUPPORTED_ASPECT_RATIO', str(exc), status_code=400
            ) from exc
        except vision.AspectRatioMismatch as exc:
            raise VideoStudioError(
                'IMAGE_ASPECT_MISMATCH', str(exc), status_code=422
            ) from exc
        except (httpx.HTTPError, TimeoutError) as exc:
            raise VideoStudioError(
                'IMAGE_GENERATION_FAILED',
                f'调用生图网关失败：{type(exc).__name__}',
                status_code=502,
            ) from exc
        except Exception as exc:
            raise VideoStudioError(
                'IMAGE_GENERATION_FAILED',
                f'生图失败：{exc}',
                status_code=502,
            ) from exc
        w, h, ext = await asyncio.to_thread(
            validate_and_decode_image_bytes, raw_bytes, filename='generated.png'
        )
        return raw_bytes, w, h, ext, chosen
    finally:
        await asyncio.to_thread(_cleanup_staging_sync, tmp_dir)
