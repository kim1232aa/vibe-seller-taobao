"""Optional authorized chat-completions helper for canvas Ask/Draft mode."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx

from app import vision, vision_magpie
from app.free_studio import FreeStudioError
from app.main_3_4.auto_brief import _resolve_brief_gateway_keys
from app.main_3_4.vision_reviewer import _loads_json_object, _message_content

_ASK_SYSTEM = (
    '你是电商视觉素材画布的资深提示词与构图助手。请用简洁中文给出可执行建议，'
    '避免使用违规极限词。如用户提问节点排布、参考图用法、光线或提示词优化，'
    '直接提供条理清晰的修改建议与示例提示词。'
)
_IMAGE_SYSTEM = (
    '你是电商视觉素材画布的提示词起草助手。请根据用户需求输出 1 个 JSON 对象，'
    '不要附加 markdown 代码块：\n'
    '{"reply": "简短中文说明", "prompt": "可直接用于生图的完整中文提示词", '
    '"aspect_ratio": "1:1|3:4|4:3|16:9|9:16", "output_size": "1k|2k|4k"}\n'
    '注意：你只产出草案，绝不自行发起付费生图。'
)


async def run_authorized_assistant_chat(
    *,
    model_id: str,
    mode: str,
    message: str,
    node_context: str = '',
    client: httpx.AsyncClient | None = None,
) -> tuple[str, dict[str, Any] | None]:
    """Call configured Magpie-compatible ``/v1/chat/completions`` gateway."""
    base, keys, gw_model = _resolve_brief_gateway_keys(model_id)
    if not base:
        raise FreeStudioError(
            'assistant_unavailable',
            '对话助手网关地址未配置，请先在设置中配置兼容网关',
            status_code=400,
        )
    if not keys and not vision.magpie_is_loopback(base):
        raise FreeStudioError(
            'assistant_unavailable',
            '对话助手网关未配置 API Key',
            status_code=400,
        )

    system_msg = _IMAGE_SYSTEM if mode == 'image' else _ASK_SYSTEM
    user_text = message.strip()
    if node_context.strip():
        user_text = f'[当前画布上下文]\n{node_context.strip()}\n\n[用户提问]\n{user_text}'

    body = {
        'model': gw_model,
        'messages': [
            {'role': 'system', 'content': system_msg},
            {'role': 'user', 'content': user_text},
        ],
    }
    url = f'{base.rstrip("/")}/v1/chat/completions'

    async def _dispatch(c: httpx.AsyncClient) -> Any:
        async def _send_once(active_key: str | None) -> Any:
            headers = {'User-Agent': vision.MAGPIE_USER_AGENT}
            if active_key:
                headers['Authorization'] = f'Bearer {active_key}'
            return await asyncio.wait_for(
                c.post(url, headers=headers, json=body),
                timeout=60.0,
            )

        return await vision_magpie.run_http_with_gateway_keys(
            keys=keys, base_url=base, send_once=_send_once
        )

    try:
        if client is not None:
            resp = await _dispatch(client)
        else:
            async with httpx.AsyncClient(
                timeout=60.0,
                trust_env=not vision.magpie_is_loopback(base),
            ) as own:
                resp = await _dispatch(own)
    except vision_magpie.AllGatewayKeysInCooldown as exc:
        raise FreeStudioError(
            'all_keys_in_cooldown',
            '对话助手网关密钥均处于 24h 冷却中',
            status_code=503,
        ) from exc
    except (httpx.HTTPError, TimeoutError) as exc:
        raise FreeStudioError(
            'assistant_failed', f'对话助手请求失败: {exc}', status_code=502
        ) from exc

    if getattr(resp, 'status_code', 200) != 200:
        raise FreeStudioError(
            'assistant_failed',
            f'对话助手返回 HTTP {resp.status_code}',
            status_code=502,
        )
    try:
        payload = resp.json()
    except ValueError as exc:
        raise FreeStudioError(
            'assistant_failed', '对话助手返回非 JSON 响应', status_code=502
        ) from exc

    text = _message_content(payload).strip()
    if not text:
        raise FreeStudioError(
            'assistant_failed', '对话助手返回内容为空', status_code=502
        )

    if mode != 'image':
        return text, None

    try:
        parsed = _loads_json_object(text)
    except Exception:
        parsed = None
    if isinstance(parsed, dict):
        draft = {
            'prompt': str(parsed.get('prompt') or text).strip(),
            'aspect_ratio': str(parsed.get('aspect_ratio') or '').strip(),
            'output_size': str(parsed.get('output_size') or '2k')
            .strip()
            .lower(),
        }
        reply = str(
            parsed.get('reply') or '已生成画布节点生图草案，请确认参数后出图。'
        ).strip()
        return reply, draft
    return '已提取提示词草案，请确认参数后出图。', {
        'prompt': text,
        'aspect_ratio': '',
        'output_size': '2k',
    }
