"""Gateway routing, health checking, and vision.generate_image dispatch."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import io
from pathlib import Path
import shutil
import tempfile
from typing import Any

import httpx
from PIL import Image, ImageOps, UnidentifiedImageError

from app import vision, vision_gateways
from app.free_studio import FreeStudioError
from app.free_studio.sizes import (
    get_model_capabilities,
    validate_model_size_selection,
)
from app.main_3_4 import gateway_health, gateway_models
from app.main_3_4.vision_models_export import all_model_options

_GEN_TIMEOUT_S = 240.0
_RETRYABLE_STATUS_MARKERS = ('http 502', 'http 503', 'http 504', 'timeout')


def _verify_image_bytes_sync(raw_bytes: bytes) -> None:
    if not raw_bytes:
        raise FreeStudioError(
            'generation_failed', '生图接口返回图片内容为空', status_code=502
        )
    try:
        with Image.open(io.BytesIO(raw_bytes)) as opened:
            opened.verify()
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise FreeStudioError(
            'generation_failed',
            f'生图接口返回图片损坏或无法识别: {exc}',
            status_code=502,
        ) from exc


def _stage_references_sync(
    paths: list[Path], staging_parent: Path | None
) -> tuple[Path, list[str]]:
    if staging_parent is not None:
        staging_parent.mkdir(parents=True, exist_ok=True)
    tmp_dir = Path(
        tempfile.mkdtemp(
            prefix='fs_refs_',
            dir=str(staging_parent) if staging_parent else None,
        )
    )
    names: list[str] = []
    try:
        for idx, src in enumerate(paths, start=1):
            suffix = src.suffix.lower() or '.png'
            name = f'ref_{idx}{suffix}'
            shutil.copy2(src, tmp_dir / name)
            names.append(name)
    except Exception:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise
    return tmp_dir, names


def _cleanup_dir_sync(target: Path) -> None:
    shutil.rmtree(target, ignore_errors=True)


def _measure_file_sync(path: Path) -> tuple[int, int]:
    with Image.open(path) as opened:
        transposed = ImageOps.exif_transpose(opened)
        return transposed.width, transposed.height


def _snap_aspect_ratio(width: int, height: int, candidates: list[str]) -> str:
    if width <= 0 or height <= 0 or not candidates:
        return candidates[0] if candidates else '1:1'
    target = width / height
    best = candidates[0]
    best_diff = float('inf')
    for ratio in candidates:
        parts = ratio.split(':')
        if len(parts) != 2:
            continue
        try:
            rw, rh = int(parts[0]), int(parts[1])
        except ValueError:
            continue
        if rw <= 0 or rh <= 0:
            continue
        diff = abs((rw / rh) - target)
        if diff < best_diff:
            best_diff = diff
            best = ratio
    return best


async def resolve_effective_aspect_ratio(
    *,
    model_id: str,
    output_size: str,
    aspect_ratio: str,
    reference_paths: list[Path],
) -> str:
    """Resolve empty/auto aspect ratio for text-to-image and image-to-image."""
    if aspect_ratio:
        return aspect_ratio
    caps = get_model_capabilities(model_id)
    res_row = next(
        (r for r in caps['resolutions'] if r['value'] == output_size), None
    )
    legal_aspects = list(res_row['aspects']) if res_row else ['1:1']
    if reference_paths:
        w, h = await asyncio.to_thread(_measure_file_sync, reference_paths[0])
        return _snap_aspect_ratio(w, h, legal_aspects)
    if caps['allows_auto_aspect']:
        return ''
    return caps['default_aspect'] or legal_aspects[0]


def resolve_free_studio_route(model_id: str | None) -> tuple[str, str, str]:
    """Return ``(chosen_model, resolved_model, provider)`` across 4 gateways."""
    opts = all_model_options()
    default_id = str(opts.get('default_generation_model') or '')
    chosen = (model_id or '').strip() or default_id
    from app.free_studio.chatgpt_pool import (  # noqa: PLC0415
        POOL_PREFIX,
        POOL_PROVIDER,
        is_pool_model,
    )

    if is_pool_model(chosen):
        return chosen, chosen.removeprefix(POOL_PREFIX), POOL_PROVIDER
    if not chosen and vision.get_kie_api_key():
        chosen = f'kie:{vision.default_model()}'
    if not chosen:
        raise FreeStudioError(
            'gateway_not_configured',
            '未发现可用的生图模型，请先在设置中配置 AI 网关',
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
        raise FreeStudioError(
            'invalid_request', str(exc), status_code=400
        ) from exc
    return chosen, resolved_model, provider


def check_generation_credentials(
    model_id: str | None = None,
) -> tuple[str, str, str]:
    """Verify gateway credentials & 24h cooldowns across kie/magpie/birdsun/nano."""
    chosen, resolved_model, provider = resolve_free_studio_route(model_id)
    caps = get_model_capabilities(chosen)
    if caps['is_video']:
        raise FreeStudioError(
            'video_model_unsupported',
            f'「{chosen}」是视频模型，不能用于自由生图',
            status_code=400,
        )
    if vision.is_fake():
        return chosen, resolved_model, provider

    from app.free_studio.chatgpt_pool import (  # noqa: PLC0415
        POOL_PROVIDER,
        chatgpt_pool_catalog,
    )

    if provider == POOL_PROVIDER:
        pool = chatgpt_pool_catalog()
        if not pool['available']:
            raise FreeStudioError(
                'gateway_not_configured',
                pool['reason'] or 'ChatGPT 号池当前不可用',
                status_code=400,
            )
        return chosen, resolved_model, provider

    coord = gateway_health.get_default_coordinator()
    cfg = vision.load_vision_config()

    if provider == 'kie':
        if not vision.get_kie_api_key():
            raise FreeStudioError(
                'gateway_not_configured',
                '未配置 kie.ai API Key，请先在设置中配置后再试',
                status_code=400,
            )
        return chosen, resolved_model, provider

    if provider == 'magpie':
        prefix, inner = vision_gateways.split_gateway_model(resolved_model)
        if prefix:
            providers = vision.get_image_providers()
            row = next((p for p in providers if p.get('id') == prefix), None)
            if row is None or not inner:
                raise FreeStudioError(
                    'gateway_not_configured',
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
            raise FreeStudioError(
                'gateway_not_configured',
                '未配置生图网关地址，请先在设置中配置后再试',
                status_code=400,
            )
        if not keys and not vision.magpie_is_loopback(base):
            raise FreeStudioError(
                'gateway_not_configured',
                '未配置生图网关 API Key，请先在设置中配置凭据后再试',
                status_code=400,
            )
        if keys:
            health_map = vision_gateways.resolve_gateway_key_health(
                cfg, base_url=base, keys=keys, mask=vision.mask_key
            )
            if not coord.order_keys(keys, health_by_key=health_map):
                raise FreeStudioError(
                    'all_keys_in_cooldown',
                    '生图网关所有密钥均处于 24h 冷却中，请在设置中解除或等待恢复',
                    status_code=503,
                )
        return chosen, resolved_model, provider

    if not vision.backend_configured(provider):
        raise FreeStudioError(
            'gateway_not_configured',
            f'未配置 {provider} 生图网关凭据，请先在设置中配置后再试',
            status_code=400,
        )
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
            raise FreeStudioError(
                'all_keys_in_cooldown',
                f'{provider} 生图网关所有密钥均处于 24h 冷却中',
                status_code=503,
            )
    return chosen, resolved_model, provider


def gateway_readiness(model_id: str | None = None) -> tuple[bool, str]:
    try:
        check_generation_credentials(model_id)
        return True, ''
    except FreeStudioError as exc:
        return False, exc.message


async def models_overview(*, refresh: bool = False) -> dict[str, Any]:
    """Return workbench models, model size capabilities, and gateway health."""
    await gateway_models.refresh_gateway_catalog(force=refresh)
    opts = all_model_options()
    gen_models: list[str] = list(
        opts.get('available_generation_models')
        or opts.get('generation_models')
        or []
    )
    default_model = str(opts.get('default_generation_model') or '')
    model_labels: dict[str, str] = dict(opts.get('model_labels') or {})
    pool = opts.get('chatgpt_pool') or {}
    model_labels.update({
        item['id']: (
            item['display_name']
            if pool.get('available')
            else f'{item["display_name"]}（未就绪）'
        )
        for item in pool.get('models', [])
    })
    provider_names: dict[str, str] = dict(opts.get('provider_names') or {})

    if vision.get_kie_api_key():
        provider_names.setdefault('kie', 'kie.ai')
        for row in vision.catalog_public():
            kid = f'kie:{row["id"]}'
            if kid not in gen_models:
                gen_models.append(kid)
                model_labels[kid] = f'kie.ai / {row.get("label") or row["id"]}'
        if not default_model and gen_models:
            default_model = gen_models[0]

    capabilities: dict[str, Any] = {}
    for mid in gen_models:
        caps = get_model_capabilities(mid)
        capabilities[mid] = {
            'known_profile': caps['known_profile'],
            'is_video': caps['is_video'],
            'unsupported_model_tier': caps['unsupported_model_tier'],
            'resolutions': caps['resolutions'],
            'default_resolution': caps['default_resolution'],
            'default_aspect': caps['default_aspect'],
            'allows_auto_aspect': caps['allows_auto_aspect'],
        }

    health_rows = gateway_models.gateway_health_overview(
        vision.load_vision_config(),
        magpie_base=vision.get_magpie_base_url(),
        magpie_key=vision.get_magpie_api_key(),
        birdsun_base=vision.get_birdsun_base(),
        birdsun_keys=vision.get_birdsun_api_keys(),
        nano_base=vision.get_nano_banana_base(),
        nano_key=vision.get_nano_banana_api_key(),
        mask=vision.mask_key,
    )
    ready, reason = gateway_readiness(default_model or None)
    return {
        'generation_models': gen_models,
        'default_generation_model': default_model,
        'model_labels': model_labels,
        'provider_names': provider_names,
        'model_capabilities': capabilities,
        'gateway_statuses': list(opts.get('gateway_statuses') or []),
        'gateway_health': health_rows,
        'gateway_ready': ready,
        'gateway_reason': reason,
        'chatgpt_pool': opts.get('chatgpt_pool'),
        'fake': vision.is_fake(),
    }


def _is_transient_error(text: str) -> bool:
    lowered = (text or '').lower()
    return any(marker in lowered for marker in _RETRYABLE_STATUS_MARKERS)


async def generate_free_studio_image(
    *,
    prompt: str,
    model: str,
    provider: str,
    aspect_ratio: str,
    reference_paths: list[Path],
    staging_parent: Path | None = None,
    output_size: str = '2k',
    client: httpx.AsyncClient | None = None,
    stop_checker: Callable[[], bool] | None = None,
    retry_delay_s: float = 1.0,
    pool_runtime: Any = None,
) -> bytes:
    """Call ``vision.generate_image`` with staging, validation, and retry."""
    from app.free_studio.chatgpt_pool import (  # noqa: PLC0415
        POOL_PROVIDER,
        generate_chatgpt_pool_image,
    )

    if provider == POOL_PROVIDER:
        return await generate_chatgpt_pool_image(
            prompt=prompt,
            model=model,
            aspect_ratio=aspect_ratio,
            reference_paths=reference_paths,
            output_size=output_size,
            pool_runtime=pool_runtime,
        )
    validate_model_size_selection(model, output_size, aspect_ratio)
    _, resolved_model, resolved_provider = resolve_free_studio_route(model)
    active_provider = provider or resolved_provider

    tmp_dir: Path | None = None
    ref_names: list[str] = []
    if reference_paths:
        tmp_dir, ref_names = await asyncio.to_thread(
            _stage_references_sync, reference_paths, staging_parent
        )
    else:
        tmp_dir = staging_parent or Path(tempfile.gettempdir())

    try:
        call_kwargs: dict[str, Any] = {
            'prompt': prompt,
            'model': resolved_model,
            'reference_images': ref_names,
            'task_dir': tmp_dir,
            'aspect_ratio': aspect_ratio or None,
            'provider': active_provider,
            'magpie_edit_references': len(ref_names) > 1,
        }
        if client is not None:
            call_kwargs['client'] = client

        raw_bytes = b''
        for attempt in range(1, 3):
            if stop_checker and stop_checker():
                raise FreeStudioError(
                    'cancelled', '任务已取消', status_code=499
                )
            try:
                raw_bytes = await asyncio.wait_for(
                    vision.generate_image(**call_kwargs),
                    timeout=_GEN_TIMEOUT_S,
                )
                break
            except vision.VisionConfigError as exc:
                raise FreeStudioError(
                    'gateway_not_configured', str(exc), status_code=400
                ) from exc
            except vision.AspectRatioMismatch as exc:
                raise FreeStudioError(
                    'aspect_mismatch', str(exc), status_code=422
                ) from exc
            except vision.RatioUnsupported as exc:
                raise FreeStudioError(
                    'invalid_size_combination', str(exc), status_code=400
                ) from exc
            except vision.GenerationTimeout as exc:
                raise FreeStudioError(
                    'timeout', str(exc), status_code=504
                ) from exc
            except (httpx.TimeoutException, TimeoutError) as exc:
                if attempt < 2 and not (stop_checker and stop_checker()):
                    await asyncio.sleep(retry_delay_s)
                    continue
                raise FreeStudioError(
                    'timeout',
                    f'生图请求超时: {type(exc).__name__}',
                    status_code=504,
                ) from exc
            except (httpx.ConnectError, httpx.RemoteProtocolError) as exc:
                if attempt < 2 and not (stop_checker and stop_checker()):
                    await asyncio.sleep(retry_delay_s)
                    continue
                raise FreeStudioError(
                    'generation_failed', f'生图连接异常: {exc}', status_code=502
                ) from exc
            except Exception as exc:
                msg = str(exc).strip() or type(exc).__name__
                if (
                    attempt < 2
                    and _is_transient_error(msg)
                    and not (stop_checker and stop_checker())
                ):
                    await asyncio.sleep(retry_delay_s)
                    continue
                raise FreeStudioError(
                    'generation_failed', msg, status_code=502
                ) from exc

        await asyncio.to_thread(_verify_image_bytes_sync, raw_bytes)
        return raw_bytes
    finally:
        if reference_paths and tmp_dir is not None:
            await asyncio.to_thread(_cleanup_dir_sync, tmp_dir)
