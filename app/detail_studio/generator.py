"""Image generation gateway dispatch and Taobao detail-width normalization."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
import inspect
import io
from pathlib import Path
import shutil
import tempfile
from typing import Any

import httpx
from PIL import Image, ImageOps

from app import vision
from app.detail_studio.gateway_dispatch import (
    dispatch_birdsun_detail,
    dispatch_magpie_detail,
    dispatch_nano_detail,
)
from app.detail_studio.spec import (
    DETAIL_STUDIO_DEFAULT_MAX_BYTES,
    MIN_ACCEPTABLE_DETAIL_WIDTH_PX,
    DetailStudioError,
    aspect_matches,
    resolve_detail_request_size,
    validate_aspect_ratio,
    validate_model_slot_size,
    validate_target_width,
)
from app.free_studio.chatgpt_pool import (
    POOL_PROVIDER,
    generate_chatgpt_pool_image,
    is_pool_model,
)
from app.main_3_4.ai_generator_prompts import (
    RATIO_NONCOMPLIANT_GENERATION_MODELS,
)
from app.main_3_4.concurrency import make_loop_semaphore, slot_dispatch_guard
from app.main_3_4.model_registry import default_generation
from app.vision_gateways import (
    resolve_workbench_generation_route,
    split_gateway_model,
)
from app.vision_magpie import MAGPIE_GENERATION_TIMEOUT_S

DEFAULT_DETAIL_GEN_CONCURRENCY = 4
get_detail_gen_semaphore = make_loop_semaphore(
    'VIBE_DETAIL_STUDIO_GEN_CONCURRENCY', DEFAULT_DETAIL_GEN_CONCURRENCY
)
_DEFAULT_VISION_GENERATE = vision.generate_image


def _supports_kwarg(fn: Callable[..., Any], name: str) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    return name in sig.parameters or any(
        p.kind == inspect.Parameter.VAR_KEYWORD
        for p in sig.parameters.values()
    )


def _stage_references_sync(
    reference_bytes: Sequence[bytes],
    *,
    primary_index: int,
    single_ref_only: bool,
) -> tuple[Path, list[str]]:
    if not reference_bytes:
        raise DetailStudioError(
            'MISSING_REFERENCE', '生成详情图前请至少上传 1 张商品参考图'
        )
    idx = (
        primary_index
        if 0 <= primary_index < len(reference_bytes)
        else 0
    )
    ordered_bytes = [reference_bytes[idx]]
    if not single_ref_only:
        for pos, data in enumerate(reference_bytes):
            if pos != idx and len(ordered_bytes) < 6:
                ordered_bytes.append(data)

    tmp_dir = Path(tempfile.mkdtemp(prefix='detail_studio_ref_'))
    names: list[str] = []
    try:
        for slot_pos, raw in enumerate(ordered_bytes, start=1):
            with Image.open(io.BytesIO(raw)) as opened:
                opened.load()
                rgb = ImageOps.exif_transpose(opened).convert('RGB')
            name = f'ref_{slot_pos}.jpg'
            buf = io.BytesIO()
            rgb.save(buf, format='JPEG', quality=92)
            (tmp_dir / name).write_bytes(buf.getvalue())
            names.append(name)
    except Exception as exc:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise DetailStudioError(
            'INVALID_REFERENCE', f'参考图解码失败：{exc}', status_code=422
        ) from exc
    return tmp_dir, names


def finalize_detail_image_sync(
    raw_bytes: bytes,
    *,
    target_width_px: int,
    expected_aspect: str,
    max_bytes: int = DETAIL_STUDIO_DEFAULT_MAX_BYTES,
) -> tuple[bytes, int, int, int, int]:
    """Decode gateway bytes, check aspect, downscale to target width, encode JPEG.

    Never upscales: if ``raw_w > target_width_px``, downscales proportionally
    with ``LANCZOS``; if ``raw_w <= target_width_px``, keeps original pixels.
    """
    target_w = validate_target_width(target_width_px)
    aspect = validate_aspect_ratio(expected_aspect)
    if not raw_bytes:
        raise DetailStudioError(
            'EMPTY_GENERATED_IMAGE', '生图网关返回空字节', status_code=502
        )
    try:
        with Image.open(io.BytesIO(raw_bytes)) as opened:
            opened.load()
            transposed = ImageOps.exif_transpose(opened)
            if 'A' in transposed.getbands() or (
                transposed.mode == 'P' and 'transparency' in transposed.info
            ):
                rgba = transposed.convert('RGBA')
                backdrop = Image.new('RGBA', rgba.size, (255, 255, 255, 255))
                rgb = Image.alpha_composite(backdrop, rgba).convert('RGB')
            else:
                rgb = transposed.convert('RGB')
    except Exception as exc:
        raise DetailStudioError(
            'CORRUPT_GENERATED_IMAGE',
            f'生成结果无法解码为有效图片：{exc}',
            status_code=502,
        ) from exc

    raw_w, raw_h = rgb.size
    if not aspect_matches(raw_w, raw_h, aspect):
        raise DetailStudioError(
            'ASPECT_MISMATCH',
            f'生成图实际尺寸 {raw_w}×{raw_h} 不符合预期比例 {aspect}',
            status_code=502,
        )

    min_w = min(target_w, MIN_ACCEPTABLE_DETAIL_WIDTH_PX)
    if raw_w < min_w:
        raise DetailStudioError(
            'GENERATED_TOO_SMALL',
            f'生成图宽度 {raw_w}px 低于最低可用宽度 {min_w}px（禁止插值放大）',
            status_code=502,
        )

    if raw_w > target_w:
        scaled_h = max(1, round(raw_h * target_w / raw_w))
        canvas = rgb.resize((target_w, scaled_h), Image.Resampling.LANCZOS)
    else:
        canvas = rgb
    out_w, out_h = canvas.size

    encoded: bytes | None = None
    for quality in (92, 85, 75):
        buf = io.BytesIO()
        canvas.save(buf, format='JPEG', quality=quality, optimize=True)
        candidate = buf.getvalue()
        if len(candidate) <= max_bytes:
            encoded = candidate
            break
    if encoded is None:
        raise DetailStudioError(
            'GENERATED_TOO_LARGE',
            f'详情图压缩后仍超过上限（{max_bytes // 1024} KB）',
            status_code=502,
        )
    return encoded, out_w, out_h, raw_w, raw_h


def _map_generation_error(exc: Exception) -> DetailStudioError:
    if isinstance(exc, DetailStudioError):
        return exc
    if isinstance(exc, vision.VisionConfigError):
        return DetailStudioError(
            'GATEWAY_NOT_CONFIGURED', str(exc), status_code=400
        )
    if isinstance(exc, vision.RatioUnsupported):
        return DetailStudioError(
            'RATIO_UNSUPPORTED', str(exc), status_code=400
        )
    if isinstance(exc, vision.AspectRatioMismatch):
        return DetailStudioError('ASPECT_MISMATCH', str(exc), status_code=502)
    if isinstance(exc, httpx.TimeoutException | TimeoutError):
        return DetailStudioError(
            'GENERATION_TIMEOUT',
            str(exc).strip() or '详情图生成超时，请稍后重试',
            status_code=504,
        )
    if isinstance(exc, httpx.HTTPStatusError):
        return DetailStudioError(
            'GATEWAY_HTTP_ERROR',
            f'生图网关返回 HTTP {exc.response.status_code}',
            status_code=502,
        )
    return DetailStudioError(
        'GENERATION_FAILED',
        str(exc).strip() or type(exc).__name__,
        status_code=502,
    )


def build_detail_generation_prompt(
    *,
    slot_prompt: str,
    stage_name: str,
    product_name: str,
    revision_feedback: str | None = None,
) -> str:
    parts = [
        slot_prompt.strip(),
        (
            f'淘宝详情页「{stage_name}」卡位。'
            f'商品「{product_name or "参考商品"}」的外观、材质、配色和包装保持与参考图一致。'
            '画面文字须清晰准确，禁止伪文字、违规极限词和未经授权的检测印章。'
        ),
    ]
    clean_feedback = (revision_feedback or '').strip()
    if clean_feedback:
        parts.append(f'按商家意见修改：{clean_feedback}')
    return '\n'.join(parts)


async def generate_detail_slot_image(
    *,
    prompt: str,
    stage_name: str,
    product_name: str,
    reference_bytes: Sequence[bytes],
    primary_ref_index: int = 0,
    aspect_ratio: str = '3:4',
    resolution: str | None = None,
    target_width_px: int = 750,
    model: str | None = None,
    revision_feedback: str | None = None,
    max_bytes: int = DETAIL_STUDIO_DEFAULT_MAX_BYTES,
    generate_image_fn: Callable[..., Awaitable[bytes]] | None = None,
    client: Any = None,
    pool_runtime: Any = None,
) -> dict[str, Any]:
    """Generate and normalize one Taobao detail-page image via shared gateways."""
    clean_width = validate_target_width(target_width_px)
    requested_model = (model or '').strip() or default_generation()
    if not requested_model:
        raise DetailStudioError(
            'GATEWAY_NOT_CONFIGURED',
            '未发现可用的生图模型，请在设置中配置 Magpie / Birdsun / Nano Banana',
            status_code=400,
        )
    _, bare_model = split_gateway_model(requested_model)
    if (
        requested_model in RATIO_NONCOMPLIANT_GENERATION_MODELS
        or bare_model in RATIO_NONCOMPLIANT_GENERATION_MODELS
    ):
        raise DetailStudioError(
            'RATIO_NONCOMPLIANT_MODEL',
            f'模型 {requested_model} 不遵守画幅比例参数，请换用支持的模型',
            status_code=400,
        )
    clean_resolution, clean_aspect, target_pixels = validate_model_slot_size(
        requested_model, resolution, aspect_ratio
    )
    resolved_size = resolve_detail_request_size(
        requested_model,
        clean_resolution,
        clean_aspect,
        target_pixels=target_pixels,
    )
    pool_mode = is_pool_model(requested_model)
    if pool_mode:
        resolved_model = requested_model
        resolved_provider = POOL_PROVIDER
    else:
        try:
            resolved_model, resolved_provider = (
                resolve_workbench_generation_route(requested_model)
            )
        except vision.VisionConfigError as exc:
            raise DetailStudioError(
                'GATEWAY_NOT_CONFIGURED', str(exc), status_code=400
            ) from exc

    # Birdsun multipart /images/edits only accepts a single reference image.
    single_ref_only = resolved_provider == 'birdsun'
    tmp_dir, ref_names = await asyncio.to_thread(
        _stage_references_sync,
        reference_bytes,
        primary_index=primary_ref_index,
        single_ref_only=single_ref_only,
    )
    full_prompt = build_detail_generation_prompt(
        slot_prompt=prompt,
        stage_name=stage_name,
        product_name=product_name,
        revision_feedback=revision_feedback,
    )
    vision_patched = vision.generate_image is not _DEFAULT_VISION_GENERATE
    use_fn = (
        generate_image_fn is not None or vision.is_fake() or vision_patched
    )

    async def _dispatch_real() -> bytes:
        if pool_mode:
            return await generate_chatgpt_pool_image(
                prompt=full_prompt,
                model=requested_model,
                aspect_ratio=clean_aspect,
                reference_paths=[tmp_dir / n for n in ref_names],
                output_size=clean_resolution.lower(),
                pool_runtime=pool_runtime,
            )
        if resolved_provider == 'magpie':
            return await dispatch_magpie_detail(
                prompt=full_prompt,
                model=resolved_model,
                aspect_ratio=clean_aspect,
                resolution=clean_resolution,
                resolved_size=resolved_size,
                reference_images=ref_names,
                task_dir=tmp_dir,
                edit_references=len(ref_names) > 1,
                client=client,
            )
        if resolved_provider == 'nano':
            return await dispatch_nano_detail(
                prompt=full_prompt,
                model=resolved_model,
                aspect_ratio=clean_aspect,
                resolution=clean_resolution,
                reference_images=ref_names,
                task_dir=tmp_dir,
                client=client,
            )
        if resolved_provider == 'birdsun':
            return await dispatch_birdsun_detail(
                prompt=full_prompt,
                model=resolved_model,
                resolved_size=resolved_size,
                reference_images=ref_names,
                task_dir=tmp_dir,
                client=client,
            )
        return await vision.generate_image(
            prompt=full_prompt,
            model=resolved_model,
            reference_images=ref_names,
            task_dir=tmp_dir,
            aspect_ratio=clean_aspect,
            provider=resolved_provider,
            client=client,
        )

    try:
        try:
            async with slot_dispatch_guard(get_detail_gen_semaphore()):
                if use_fn:
                    gen_fn = generate_image_fn or vision.generate_image
                    call_kwargs: dict[str, Any] = {
                        'prompt': full_prompt,
                        'model': resolved_model,
                        'reference_images': ref_names,
                        'task_dir': tmp_dir,
                        'aspect_ratio': clean_aspect,
                        'provider': resolved_provider,
                    }
                    optional_kwargs = {
                        'resolution': clean_resolution,
                        'output_size': clean_resolution.lower(),
                        'size': resolved_size,
                    }
                    for opt_k, opt_v in optional_kwargs.items():
                        if _supports_kwarg(gen_fn, opt_k):
                            call_kwargs[opt_k] = opt_v
                    if len(ref_names) > 1 and generate_image_fn is None:
                        if _supports_kwarg(gen_fn, 'magpie_edit_references'):
                            call_kwargs['magpie_edit_references'] = True
                    if client is not None and _supports_kwarg(gen_fn, 'client'):
                        call_kwargs['client'] = client
                    raw_bytes = await asyncio.wait_for(
                        gen_fn(**call_kwargs),
                        timeout=MAGPIE_GENERATION_TIMEOUT_S,
                    )
                else:
                    raw_bytes = await asyncio.wait_for(
                        _dispatch_real(), timeout=MAGPIE_GENERATION_TIMEOUT_S
                    )
        except Exception as exc:
            raise _map_generation_error(exc) from exc

        (
            encoded,
            out_w,
            out_h,
            raw_w,
            raw_h,
        ) = await asyncio.to_thread(
            finalize_detail_image_sync,
            raw_bytes,
            target_width_px=clean_width,
            expected_aspect=clean_aspect,
            max_bytes=max_bytes,
        )
    finally:
        await asyncio.to_thread(shutil.rmtree, tmp_dir, True)

    return {
        'image_bytes': encoded,
        'width': out_w,
        'height': out_h,
        'raw_width': raw_w,
        'raw_height': raw_h,
        'size_bytes': len(encoded),
        'model_used': requested_model,
        'resolution_used': clean_resolution,
        'aspect_ratio_used': clean_aspect,
        'requested_size': resolved_size,
        'prompt_used': full_prompt,
    }
