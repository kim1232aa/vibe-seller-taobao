"""Multimodal calls through the existing gateway/key-health and repair loop."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import httpx

from app import vision, vision_magpie
from app.main_3_4.auto_brief import image_data_url
from app.main_3_4.llm_repair import (
    AttemptHook,
    RepairOutcome,
    SchemaSpec,
    run_with_repair,
)
from app.video_studio import VideoStudioError, script_gateway

_TIMEOUT = 120.0


async def image_parts(paths: Sequence[Path]) -> list[dict[str, Any]]:
    parts = []
    for path in paths:
        data = await asyncio.to_thread(path.read_bytes)
        parts.append({
            'type': 'image_url',
            'image_url': {'url': image_data_url(data, path)},
        })
    return parts


async def post_gateway(
    *,
    requested_model: str | None,
    send,
    client: Any = None,
) -> tuple[str, Any]:
    chosen, base, keys, model = await asyncio.to_thread(
        script_gateway.resolve_script_gateway_bundle,
        requested_model,
    )

    async def _run(active_client):
        async def _send(key):
            headers = {'User-Agent': vision.MAGPIE_USER_AGENT}
            if key:
                headers['Authorization'] = f'Bearer {key}'
            return await asyncio.wait_for(
                send(active_client, base, model, headers),
                timeout=_TIMEOUT,
            )

        try:
            response = await vision_magpie.run_http_with_gateway_keys(
                keys=keys,
                base_url=base,
                send_once=_send,
                is_success=lambda resp: resp.status_code == 200,
            )
        except vision_magpie.AllGatewayKeysInCooldown as exc:
            raise VideoStudioError(
                'ALL_KEYS_IN_COOLDOWN',
                '当前网关凭据均在冷却中',
                status_code=429,
            ) from exc
        except (httpx.HTTPError, TimeoutError) as exc:
            raise VideoStudioError(
                'GATEWAY_REQUEST_FAILED',
                f'网关调用失败：{type(exc).__name__}',
                status_code=502,
            ) from exc
        if response.status_code != 200:
            raise VideoStudioError(
                'GATEWAY_HTTP_ERROR',
                f'网关返回 HTTP {response.status_code}，请核对模型与媒体支持能力',
                status_code=502,
                detail={'upstream_status': response.status_code},
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise VideoStudioError(
                'INVALID_MODEL_OUTPUT',
                '网关返回了非JSON响应',
                status_code=502,
            ) from exc
        return chosen, payload

    if client is not None:
        return await _run(client)
    async with httpx.AsyncClient(
        timeout=_TIMEOUT,
        trust_env=not vision.magpie_is_loopback(base),
    ) as own_client:
        return await _run(own_client)


async def structured_call(
    prompt: str,
    schema: SchemaSpec,
    *,
    parts: Sequence[dict[str, Any]] = (),
    requested_model: str | None = None,
    repair_max_rounds: int = 2,
    language_instruction: str = '',
    client: Any = None,
    on_attempt: AttemptHook | None = None,
) -> tuple[str, RepairOutcome]:
    if not 0 <= repair_max_rounds <= 4:
        raise VideoStudioError(
            'INVALID_REPAIR_ROUNDS',
            '修复轮数须为0~4',
            status_code=400,
        )
    initial = (
        prompt + '\n\n【工作台结构化传输合同】\n'
        '以下传输格式优先于上文的Markdown输出要求。完整保留所有原规则与列，'
        '只输出一个JSON对象，表格以中文列名的行对象数组表示；不输出示例。'
        '\n' + schema.render_constraints()
    )
    last_error: VideoStudioError | None = None
    chosen_model = ''

    async def _model(next_prompt: str) -> str:
        nonlocal chosen_model, last_error
        messages: list[dict[str, Any]] = [
            {
                'role': 'user',
                'content': [{'type': 'text', 'text': initial}, *parts],
            }
        ]
        if next_prompt != initial:
            messages.append({
                'role': 'user',
                'content': [{'type': 'text', 'text': next_prompt}],
            })
        if language_instruction:
            messages.append({'role': 'system', 'content': language_instruction})

        async def _send(active, base, model, headers):
            return await active.post(
                f'{base.rstrip("/")}/v1/chat/completions',
                headers=headers,
                json={'model': model, 'messages': messages},
            )

        try:
            chosen_model, payload = await post_gateway(
                requested_model=requested_model,
                send=_send,
                client=client,
            )
            if not isinstance(payload, dict):
                raise VideoStudioError(
                    'INVALID_MODEL_OUTPUT',
                    '多模态网关响应结构无效',
                    status_code=502,
                )
            last_error = None
            return script_gateway._extract_message_text(payload)
        except VideoStudioError as exc:
            last_error = exc
            raise

    outcome = await run_with_repair(
        initial,
        schema,
        _model,
        max_rounds=1 + repair_max_rounds,
        retry_on_model_error=False,
        on_attempt=on_attempt,
        extra_instruction=language_instruction,
    )
    if not outcome.ok:
        if last_error is not None:
            raise last_error
        raise VideoStudioError(
            'INVALID_MODEL_OUTPUT',
            f'表格校验失败（已修复{outcome.repair_rounds_used}轮）',
            status_code=502,
            detail={
                'issues': [item.to_dict() for item in outcome.issues],
                'repair_rounds_used': outcome.repair_rounds_used,
            },
        )
    return chosen_model, outcome


def attempt_summaries(outcome: RepairOutcome) -> list[dict[str, Any]]:
    return [
        {
            'attempt': item.attempt,
            'kind': item.kind,
            'ok': bool(item.validation and item.validation.ok),
            'issues': [issue.to_dict() for issue in item.validation.issues]
            if item.validation
            else [],
        }
        for item in outcome.attempts
    ]
