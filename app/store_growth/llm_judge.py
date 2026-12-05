"""Structured AI decision caller using configured AI profiles & llm_repair."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.main_3_4.llm_repair import SchemaSpec, run_with_repair
from app.store_growth.errors import StoreGrowthError

JudgeCaller = Callable[[str], Awaitable[str]]
_REQUEST_TIMEOUT_S = 60.0

# ``app.ai.direct_tools`` → ``app.ai.profiles`` → ``app.sync.state`` →
# ``app.database``. Imported inside the functions below so importing this
# module (and thus ``app.routers.item_manage``) never re-enters
# ``app.database`` while it is still initialising.


def _is_loopback(url: str) -> bool:
    host = (urlsplit(url).hostname or '').strip().lower()
    return host in ('127.0.0.1', 'localhost', '::1')


def _has_auth_header(headers: dict[str, str]) -> bool:
    return any(
        k.lower() in ('authorization', 'x-api-key') and bool(str(v).strip())
        for k, v in headers.items()
    )


def list_safe_profiles() -> list[dict[str, Any]]:
    """Return configured AI profile metadata without exposing secrets."""
    from app.ai import direct_tools  # noqa: PLC0415
    from app.ai.profiles import ProfileManager, profile_host  # noqa: PLC0415

    rows: list[dict[str, Any]] = []
    for prof in ProfileManager.list_profiles():
        pid = str(prof.get('id') or '')
        usable = True
        reason = ''
        try:
            _proto, endpoint, _alt, _timeout = direct_tools.api_settings(pid)
            if not _is_loopback(endpoint.url) and not _has_auth_header(
                endpoint.headers
            ):
                usable = False
                reason = '缺少 API Key 凭据'
        except (OSError, ValueError, TypeError) as exc:
            usable = False
            reason = str(exc)
        rows.append({
            'id': pid,
            'name': str(prof.get('name') or pid),
            'host': profile_host(prof),
            'api_format': str(prof.get('api_format') or 'auto'),
            'usable': usable,
            'reason': reason,
        })
    return rows


def resolve_text_endpoint(
    profile_id: str | None = None,
    model_override: str | None = None,
) -> tuple[str, Any, Any, float]:
    """Resolve and validate a configured text LLM endpoint (fail-closed)."""
    from app.ai import direct_tools  # noqa: PLC0415
    from app.ai.profiles import DEFAULT_PROFILE_ID  # noqa: PLC0415

    chosen_id = (profile_id or '').strip() or DEFAULT_PROFILE_ID
    try:
        protocol, endpoint, alternate, timeout_s = direct_tools.api_settings(
            chosen_id,
            model_override.strip() if model_override else None,
        )
    except (OSError, ValueError, TypeError) as exc:
        raise StoreGrowthError(
            'ai_unconfigured',
            '未配置可用的 AI 决策模型，请在设置 → AI 配置有效的模型网关后再执行判定。',
            status_code=400,
        ) from exc

    if not _is_loopback(endpoint.url) and not _has_auth_header(endpoint.headers):
        raise StoreGrowthError(
            'ai_unconfigured',
            f'AI 配置 {chosen_id!r} 缺少 API Key 凭据，无法发起结构化决策请求。',
            status_code=400,
        )
    bound_timeout = min(max(float(timeout_s), 5.0), _REQUEST_TIMEOUT_S)
    return protocol, endpoint, alternate, bound_timeout


def _extract_response_text(protocol: str, data: dict[str, Any]) -> str:
    if protocol == 'anthropic':
        blocks = data.get('content')
        if isinstance(blocks, list):
            parts = [
                str(b.get('text') or '')
                for b in blocks
                if isinstance(b, dict) and b.get('type') == 'text'
            ]
            joined = '\n'.join(p for p in parts if p).strip()
            if joined:
                return joined
    choices = data.get('choices')
    if isinstance(choices, list) and choices:
        first = choices[0]
        if isinstance(first, dict):
            msg = first.get('message')
            if isinstance(msg, dict):
                content = msg.get('content')
                if isinstance(content, str):
                    return content.strip()
                if isinstance(content, list):
                    return '\n'.join(
                        str(part.get('text') or '')
                        for part in content
                        if isinstance(part, dict)
                    ).strip()
    raise StoreGrowthError(
        'invalid_ai_output',
        'AI 网关返回内容缺少有效文本字段',
        status_code=502,
    )


def build_profile_caller(
    *,
    profile_id: str | None = None,
    model_override: str | None = None,
    system_prompt: str = '',
    client: httpx.AsyncClient | None = None,
) -> tuple[JudgeCaller, str]:
    """Build an async prompt->text caller bound to a configured AI profile."""
    from app.ai.profiles import DEFAULT_PROFILE_ID  # noqa: PLC0415

    protocol, endpoint, alternate, timeout_s = resolve_text_endpoint(
        profile_id, model_override
    )
    model_label = f'{profile_id or DEFAULT_PROFILE_ID}:{endpoint.model}'

    async def _call(prompt: str) -> str:
        active_proto = protocol
        active_ep = endpoint
        alt_ep = alternate

        async def _send_once(http: httpx.AsyncClient) -> str:
            nonlocal active_proto, active_ep, alt_ep
            if active_proto == 'anthropic':
                body: dict[str, Any] = {
                    'model': active_ep.model,
                    'max_tokens': 1024,
                    'messages': [{'role': 'user', 'content': prompt}],
                }
                if system_prompt:
                    body['system'] = system_prompt
            else:
                msgs: list[dict[str, str]] = []
                if system_prompt:
                    msgs.append({'role': 'system', 'content': system_prompt})
                msgs.append({'role': 'user', 'content': prompt})
                body = {
                    'model': active_ep.model,
                    'messages': msgs,
                    'temperature': 0.2,
                }
            try:
                resp = await asyncio.wait_for(
                    http.post(
                        active_ep.url,
                        headers=active_ep.headers,
                        json=body,
                        timeout=timeout_s,
                    ),
                    timeout=timeout_s,
                )
            except (httpx.HTTPError, TimeoutError) as exc:
                raise StoreGrowthError(
                    'ai_request_failed',
                    f'调用 AI 决策网关失败：{type(exc).__name__}',
                    status_code=502,
                ) from exc

            if (
                alt_ep is not None
                and active_proto == 'anthropic'
                and resp.status_code == 404
            ):
                active_proto = 'openai'
                active_ep = alt_ep
                alt_ep = None
                return await _send_once(http)

            if resp.status_code != 200:
                raise StoreGrowthError(
                    'ai_http_error',
                    f'AI 决策网关返回 HTTP {resp.status_code}',
                    status_code=502,
                )
            try:
                payload = resp.json()
            except ValueError as exc:
                raise StoreGrowthError(
                    'invalid_ai_output',
                    'AI 决策网关返回非 JSON 响应',
                    status_code=502,
                ) from exc
            if isinstance(payload, dict) and isinstance(
                payload.get('choices'), list
            ):
                return _extract_response_text('openai', payload)
            if isinstance(payload, dict):
                return _extract_response_text(active_proto, payload)
            raise StoreGrowthError(
                'invalid_ai_output',
                'AI 决策网关返回结构无效',
                status_code=502,
            )

        if client is not None:
            return await _send_once(client)
        async with httpx.AsyncClient(
            timeout=timeout_s,
            trust_env=not _is_loopback(active_ep.url),
        ) as own_client:
            return await _send_once(own_client)

    return _call, model_label


async def run_structured_judge(
    prompt: str,
    schema: SchemaSpec,
    *,
    caller: JudgeCaller | None = None,
    profile_id: str | None = None,
    model_override: str | None = None,
    system_prompt: str = '',
    extra_instruction: str = '',
    max_rounds: int = 2,
) -> tuple[dict[str, Any], str, int]:
    """Run an LLM call validated against *schema* with automatic repair."""
    if caller is None:
        caller, model_label = await asyncio.to_thread(
            build_profile_caller,
            profile_id=profile_id,
            model_override=model_override,
            system_prompt=system_prompt,
        )
    else:
        model_label = 'injected-judge'

    outcome = await run_with_repair(
        prompt,
        schema,
        caller,
        max_rounds=max(1, max_rounds),
        extra_instruction=extra_instruction,
        retry_on_model_error=False,
    )
    if not outcome.ok or not isinstance(outcome.data, dict):
        raise StoreGrowthError(
            'ai_validation_failed',
            f'结构化判定结果未通过校验：{outcome.error_summary}',
            status_code=502,
            details={
                'repair_rounds_used': outcome.repair_rounds_used,
                'issues': [i.to_dict() for i in outcome.issues],
            },
        )
    return outcome.data, model_label, outcome.repair_rounds_used
