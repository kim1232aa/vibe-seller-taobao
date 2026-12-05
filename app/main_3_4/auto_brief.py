"""Let a vision model write the image-edit brief, instead of a fixed template."""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Sequence
import logging
from pathlib import Path
import time
from typing import Any

import httpx

from app import vision, vision_gateways, vision_magpie
from app.main_3_4 import gateway_health
from app.main_3_4.ai_generator_prompts import (
    AUTO_BRIEF_INSTRUCTION,
    COMPLEMENTARY_BRIEF_INSTRUCTION,
    AIGenerationError,
    AIGenerationFailureReason,
)
from app.main_3_4.sight_check import blind_model_message, check_model_sees
from app.vision_magpie import MAGPIE_GENERATION_TIMEOUT_S

logger = logging.getLogger(__name__)

# A brief is 2-4 sentences. Past this the model explained itself instead of
# writing one, and sending that to the image model would waste a generation.
AUTO_BRIEF_MAX_CHARS = 1200

# Hard ceiling for truncation. A rambling model can still produce a usable
# brief: cut it at the last sentence boundary instead of failing the slot.
AUTO_BRIEF_TRUNCATE_CHARS = 2200


def _truncate_brief(brief: str) -> str:
    """Return *brief* cut at the last sentence end under the hard ceiling."""
    if len(brief) <= AUTO_BRIEF_MAX_CHARS:
        return brief
    limit = min(len(brief), AUTO_BRIEF_TRUNCATE_CHARS)
    cut = max(
        brief.rfind('. ', 0, limit),
        brief.rfind('.\n', 0, limit),
        brief.rfind('! ', 0, limit),
        brief.rfind('? ', 0, limit),
    )
    if cut > AUTO_BRIEF_MAX_CHARS // 2:
        return brief[: cut + 1].strip()
    return brief[:limit].rsplit(' ', 1)[0].rstrip(' ,;:') + '.'


def image_data_url(data: bytes, path: Path) -> str:
    """Inline already-read image bytes for a chat-completions request."""
    suffix = path.suffix.lstrip('.').lower() or 'jpeg'
    mime = 'image/jpeg' if suffix in ('jpg', 'jpeg') else f'image/{suffix}'
    b64 = base64.b64encode(data).decode('ascii')
    return f'data:{mime};base64,{b64}'


def _resolve_brief_gateway_keys(
    chosen_model: str,
) -> tuple[str | None, list[str], str]:
    provider_id, inner_model = vision_gateways.split_gateway_model(chosen_model)
    if provider_id:
        providers = vision.get_image_providers()
        provider = next((p for p in providers if p['id'] == provider_id), None)
        if provider is None or not inner_model:
            return None, [], inner_model
        return (
            vision.validate_magpie_base_url(
                provider.get('base_url') or None, allow_empty=True
            )
            or None,
            vision_gateways.split_gateway_keys(provider.get('api_key')),
            inner_model,
        )
    return (
        vision.validate_magpie_base_url(
            vision.get_magpie_base_url(), allow_empty=True
        )
        or None,
        vision_gateways.split_gateway_keys(vision.get_magpie_api_key()),
        inner_model,
    )


def _resolve_brief_gateway(
    chosen_model: str,
) -> tuple[str | None, str | None, str]:
    base, keys, inner_model = _resolve_brief_gateway_keys(chosen_model)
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


_DEFAULT_RESOLVE_BRIEF_GATEWAY = _resolve_brief_gateway


async def write_auto_brief(
    reference_image_path: str | Path,
    *,
    extra_reference_paths: Sequence[str | Path] = (),
    target_aspect: str = '3:4',
    complementary_shot: bool = False,
    feedback: str | None = None,
    previous_prompt: str | None = None,
    model: str | None = None,
    timeout_s: float = MAGPIE_GENERATION_TIMEOUT_S,
    client: Any = None,
) -> str:
    """Ask a vision model to write the image-edit brief for this photo.

    Returns the brief. An empty, over-long, or clearly non-brief reply is an
    error rather than a silent fallback: sending a broken prompt to the
    image model wastes a paid generation and hides the failure.
    """
    paths = [
        Path(reference_image_path),
        *(Path(p) for p in extra_reference_paths),
    ]
    encoded_refs: list[dict] = []
    for path in paths:
        try:
            data = await asyncio.to_thread(path.read_bytes)
        except OSError as exc:
            raise AIGenerationError(
                AIGenerationFailureReason.INVALID_REQUEST,
                f'auto brief reference image not readable: {path}',
            ) from exc
        encoded_refs.append({
            'type': 'image_url',
            'image_url': {'url': image_data_url(data, path)},
        })

    from app.main_3_4.model_registry import default_review  # noqa: PLC0415

    chosen = (model or '').strip() or default_review()
    if _resolve_brief_gateway is _DEFAULT_RESOLVE_BRIEF_GATEWAY:
        base, keys, gateway_model = _resolve_brief_gateway_keys(chosen)
    else:
        base, raw_key, gateway_model = _resolve_brief_gateway(chosen)
        keys = vision_gateways.split_gateway_keys(raw_key)
    if not base:
        raise AIGenerationError(
            AIGenerationFailureReason.MAGPIE_NOT_CONFIGURED,
            'auto prompt style needs a configured gateway base url',
        )
    if not keys and not vision.magpie_is_loopback(base):
        raise AIGenerationError(
            AIGenerationFailureReason.MAGPIE_NOT_CONFIGURED,
            'auto prompt style needs a gateway API key',
        )
    sight = (
        await check_model_sees(
            chosen, base=base, keys=keys, gateway_model=gateway_model
        )
        if client is None
        else None
    )
    if sight is not None and sight.sees is False:
        raise AIGenerationError(
            AIGenerationFailureReason.INVALID_REQUEST,
            blind_model_message(chosen, sight.answer),
        )

    if (
        complementary_shot
        or target_aspect == '1:1'
        or len(encoded_refs) > 1
    ):
        aspect_desc = (
            '1:1 square' if target_aspect == '1:1' else '3:4 portrait'
        )
        instruction = COMPLEMENTARY_BRIEF_INSTRUCTION.format(
            aspect_desc=aspect_desc
        )
    else:
        instruction = AUTO_BRIEF_INSTRUCTION
    clean_prev = (previous_prompt or '').strip()
    clean_feedback = (feedback or '').strip()
    if clean_prev:
        instruction += f' Previous brief used: {clean_prev}'
    if clean_feedback:
        instruction += (
            ' Previous generation was rejected or needs revision for the '
            f'following reason(s): {clean_feedback}. Revise and optimize the '
            'brief and visual keywords specifically to fix every issue listed '
            'above while keeping the physical product accurate.'
        )
    body = {
        'model': gateway_model,
        'messages': [
            {
                'role': 'user',
                'content': [
                    {'type': 'text', 'text': instruction},
                    *encoded_refs,
                ],
            }
        ],
    }
    url = f'{base.rstrip("/")}/v1/chat/completions'
    started = time.monotonic()
    logger.info(
        'auto_brief start model=%s aspect=%s refs=%d has_feedback=%s',
        gateway_model,
        target_aspect,
        len(encoded_refs),
        bool(clean_feedback),
    )

    async def _dispatch(active_client: Any) -> Any:
        async def _send_once(active_key: str | None) -> Any:
            headers = {'User-Agent': vision.MAGPIE_USER_AGENT}
            if active_key:
                headers['Authorization'] = f'Bearer {active_key}'
            return await asyncio.wait_for(
                active_client.post(url, headers=headers, json=body),
                timeout=timeout_s,
            )

        return await vision_magpie.run_http_with_gateway_keys(
            keys=keys, base_url=base, send_once=_send_once
        )

    try:
        if client is not None:
            resp = await _dispatch(client)
        else:
            async with httpx.AsyncClient(
                timeout=timeout_s,
                trust_env=not vision.magpie_is_loopback(base),
            ) as own_client:
                resp = await _dispatch(own_client)
    except vision_magpie.AllGatewayKeysInCooldown as exc:
        raise AIGenerationError(
            AIGenerationFailureReason.AI_HTTP_ERROR,
            'auto brief failed: all configured gateway keys are in 24h '
            'upload-quota cooldown',
        ) from exc
    except (httpx.HTTPError, TimeoutError) as exc:
        logger.warning(
            'auto_brief failed model=%s elapsed=%.2fs err=%s',
            gateway_model,
            time.monotonic() - started,
            type(exc).__name__,
        )
        raise AIGenerationError(
            AIGenerationFailureReason.AI_TIMEOUT,
            f'auto brief request failed: {type(exc).__name__}',
        ) from exc
    logger.info(
        'auto_brief done model=%s status=%s elapsed=%.2fs',
        gateway_model,
        resp.status_code,
        time.monotonic() - started,
    )
    if resp.status_code != 200:
        raise AIGenerationError(
            AIGenerationFailureReason.AI_HTTP_ERROR,
            f'auto brief HTTP {resp.status_code}: {resp.text[:200]}',
        )
    try:
        payload = resp.json()
        content = payload['choices'][0]['message']['content']
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise AIGenerationError(
            AIGenerationFailureReason.AI_OUTPUT_CORRUPT,
            'auto brief reply unparseable',
        ) from exc
    if isinstance(content, list):
        content = ''.join(
            part.get('text', '') for part in content if isinstance(part, dict)
        )
    brief = (content or '').strip().strip('"').strip()
    if not brief:
        raise AIGenerationError(
            AIGenerationFailureReason.AI_OUTPUT_CORRUPT,
            'auto brief reply was empty',
        )
    if len(brief) > AUTO_BRIEF_TRUNCATE_CHARS:
        raise AIGenerationError(
            AIGenerationFailureReason.GENERATION_FAILED,
            f'auto brief too long ({len(brief)} chars); the model rambled '
            'instead of writing a brief',
        )
    return _truncate_brief(brief)
