"""Shared chat-completions gateway helpers for Detail Studio."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx

from app import vision, vision_gateways, vision_magpie
from app.detail_studio.spec import DetailStudioError
from app.main_3_4.model_registry import default_review
from app.main_3_4.vision_reviewer import (
    MAGPIE_USER_AGENT,
    REVIEW_DEADLINE_S,
    get_review_semaphore,
    require_https_base_url,
)


def resolve_chat_gateway(
    model: str | None,
    *,
    base_override: str | None = None,
    key_override: str | None = None,
) -> tuple[str, str | None, list[str], str]:
    """Resolve ``(full_model, base_url, keys, gateway_model)``."""
    chosen = (model or '').strip() or default_review()
    if not chosen:
        return '', None, [], ''
    provider_id, inner_model = vision_gateways.split_gateway_model(chosen)
    if base_override is not None:
        base = require_https_base_url(base_override)
        return (
            chosen,
            base,
            vision_gateways.split_gateway_keys(key_override),
            inner_model,
        )
    if provider_id:
        providers = vision.get_image_providers()
        provider = next(
            (p for p in providers if p.get('id') == provider_id), None
        )
        if provider is None or not inner_model:
            return chosen, None, [], inner_model
        raw_base = provider.get('base_url') or None
        base = vision.validate_magpie_base_url(raw_base, allow_empty=True)
        raw_key = (
            key_override
            if key_override is not None
            else provider.get('api_key')
        )
        return (
            chosen,
            base or None,
            vision_gateways.split_gateway_keys(raw_key),
            inner_model,
        )
    base = vision.validate_magpie_base_url(
        vision.get_magpie_base_url(), allow_empty=True
    )
    raw_key = (
        key_override
        if key_override is not None
        else vision.get_magpie_api_key()
    )
    return (
        chosen,
        base or None,
        vision_gateways.split_gateway_keys(raw_key),
        inner_model,
    )


def extract_choice_text(payload: Any) -> str | None:
    if not isinstance(payload, dict):
        return None
    choices = payload.get('choices')
    if not isinstance(choices, list) or not choices:
        return None
    first = choices[0]
    if not isinstance(first, dict):
        return None
    message = first.get('message')
    if not isinstance(message, dict):
        return None
    content = message.get('content')
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [
            str(item.get('text') or '')
            for item in content
            if isinstance(item, dict) and isinstance(item.get('text'), str)
        ]
        return '\n'.join(parts) if parts else None
    return None


def extract_prompt_tokens(payload: Any) -> int | None:
    if not isinstance(payload, dict):
        return None
    usage = payload.get('usage')
    if not isinstance(usage, dict):
        return None
    raw = usage.get('prompt_tokens')
    if isinstance(raw, bool) or not isinstance(raw, int | float):
        return None
    return int(raw)


def load_json_reply(raw: str) -> dict[str, Any] | None:
    text = (raw or '').strip()
    if not text:
        return None
    if text.startswith('```') and text.endswith('```'):
        lines = text.splitlines()
        if len(lines) >= 2:
            text = '\n'.join(lines[1:-1]).strip()
    try:
        parsed = json.loads(text)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


async def post_chat_completion(
    *,
    model: str | None,
    content_parts: list[dict[str, Any]],
    timeout_s: float = REVIEW_DEADLINE_S,
    client: Any = None,
    base_url: str | None = None,
    api_key: str | None = None,
) -> tuple[str, dict[str, Any]]:
    """Send a chat completion through the configured vision gateway."""
    chosen, resolved_base, keys, gw_model = resolve_chat_gateway(
        model, base_override=base_url, key_override=api_key
    )
    if not chosen:
        raise DetailStudioError(
            'MISSING_REVIEW_MODEL',
            '未配置可用的视觉解析/审核模型，请在设置中检查网关',
        )
    if not resolved_base:
        raise DetailStudioError(
            'MISSING_GATEWAY_URL',
            '需要配置 AI 网关地址后才能执行识图规划',
        )
    is_loopback = vision.magpie_is_loopback(resolved_base)
    if not keys and not is_loopback:
        raise DetailStudioError(
            'MISSING_API_KEY',
            '需要配置 AI 网关 API Key 后才能执行识图规划',
        )

    body = {
        'model': gw_model,
        'messages': [{'role': 'user', 'content': content_parts}],
    }
    url = f'{resolved_base.rstrip("/")}/v1/chat/completions'

    async def _dispatch(active_client: Any) -> Any:
        async def _send_once(active_key: str | None) -> Any:
            headers = {'User-Agent': MAGPIE_USER_AGENT}
            if active_key:
                headers['Authorization'] = f'Bearer {active_key}'
            async with get_review_semaphore():
                return await asyncio.wait_for(
                    active_client.post(url, headers=headers, json=body),
                    timeout=timeout_s,
                )

        return await vision_magpie.run_http_with_gateway_keys(
            keys=keys, base_url=resolved_base, send_once=_send_once
        )

    try:
        if client is not None:
            resp = await _dispatch(client)
        else:
            async with httpx.AsyncClient(
                timeout=timeout_s, trust_env=not is_loopback
            ) as own:
                resp = await _dispatch(own)
    except vision_magpie.AllGatewayKeysInCooldown as exc:
        raise DetailStudioError(
            'KEYS_IN_COOLDOWN',
            'AI 网关 API Key 均处于 24 小时限流冷却中，请稍后重试',
            status_code=429,
        ) from exc
    except (TimeoutError, httpx.TimeoutException) as exc:
        raise DetailStudioError(
            'GATEWAY_TIMEOUT', '视觉网关请求超时，请稍后重试', status_code=504
        ) from exc
    except httpx.RequestError as exc:
        raise DetailStudioError(
            'GATEWAY_NETWORK_ERROR',
            f'视觉网关连接失败：{type(exc).__name__}',
            status_code=502,
        ) from exc

    status = getattr(resp, 'status_code', 0)
    if status != 200:
        raise DetailStudioError(
            'GATEWAY_HTTP_ERROR',
            f'视觉网关返回 HTTP {status}',
            status_code=502,
        )
    try:
        payload = resp.json()
    except ValueError as exc:
        raise DetailStudioError(
            'GATEWAY_INVALID_JSON',
            '视觉网关返回了无法解析的响应',
            status_code=502,
        ) from exc
    return chosen, payload
