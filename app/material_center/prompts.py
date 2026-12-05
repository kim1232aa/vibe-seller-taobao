"""Material-specific AI image brief prompts and selling-point copy writer."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict

from app import vision
from app.main_3_4.auto_brief import (
    _resolve_brief_gateway,
    _resolve_brief_gateway_keys,
    image_data_url,
)
from app.main_3_4.model_registry import default_review
from app.main_3_4.vision_reviewer import _loads_json_object, _message_content
from app.material_center.preset_profile import (
    parse_preset_profile,
    profile_request_parts,
)
from app.material_center.spec import (
    COPY_FIELD_LIMITS,
    MaterialSpecError,
    MaterialType,
    clamp_copy_fields,
    material_aspect,
    minimum_dimensions,
    parse_material_type,
    target_dimensions,
)
from app.vision_magpie import (
    MAGPIE_GENERATION_TIMEOUT_S,
    AllGatewayKeysInCooldown,
    run_http_with_gateway_keys,
)

_WHITE_BG_INSTRUCTION = (
    'Return only a short English brief for a 1:1 Taobao white-background photo. '
    'Center the complete, front-facing product at about 75% of the frame on '
    'pure solid white (#FFFFFF). Match its shape, material, color, count, '
    'and original packaging print. Show only the product, with no human parts, '
    'added text, graphics, or borders.\n{size_hint}'
)

_SCENE_INSTRUCTION = (
    'You are writing an image-editing brief to produce a Taobao scene material '
    'image ({aspect}).\n{size_hint}\n'
    'Step 1: identify ONLY the physical product (shape, color, texture, and '
    'its own packaging label) from the reference image(s).\n'
    'Step 2: place the intact product naturally inside one cohesive, realistic '
    'studio/lifestyle setting suited to the product category with balanced lighting.\n'
    'Step 3: explicitly FORBID split-screen collages, pasted borders, white '
    'margins, floating promotional copy, price tags, stickers, and distorted '
    'human body parts. Keep the composition clean and full-bleed.\n'
    'Rules: English, 2 to 4 plain sentences, no markdown, no quotes.'
)

_COPY_SYSTEM_PROMPT = (
    '你是淘宝商品素材中心的资深电商文案策划。请根据商品标题与参考图，'
    '提炼真实、克制、合规（严禁“第一/顶级/全网最”等极限违规词）的中文卖点字段。'
    '严格只输出 1 个 JSON 对象，包含 5 个键，且每个字段绝对不要超过字数上限：\n'
    '- sell_point_1: 核心卖点1（≤ 12 个汉字/字符）\n'
    '- sell_point_2: 补充卖点2（≤ 12 个汉字/字符）\n'
    '- short_title: 商品短标题（≤ 10 个汉字/字符）\n'
    '- item_title_8: 精简宝贝名称（≤ 8 个汉字/字符）\n'
    '- recommend_reason: 逛逛/搜推推荐理由（≤ 10 个汉字/字符）\n'
    '不要输出 markdown 代码块或额外解释。'
)


class CopyDraft(BaseModel):
    """Structured selling-point copy matching Qianniu character limits."""

    model_config = ConfigDict(frozen=True)

    sell_point_1: str = ''
    sell_point_2: str = ''
    short_title: str = ''
    item_title_8: str = ''
    recommend_reason: str = ''


def generation_size_hint(aspect: str) -> str:
    tw, th = target_dimensions(aspect)
    mw, mh = minimum_dimensions(aspect)
    return f'Recommended {tw}×{th}; minimum {mw}×{mh}; ≤3MB.'


def instruction_for_material(
    material_type: MaterialType | str,
    *,
    target_aspect: str = '1:1',
    custom_prompt: str | None = None,
    revision_feedback: str | None = None,
) -> str:
    """Return dedicated brief prompt for white_bg, transparent, or scene."""
    mt = parse_material_type(material_type)
    aspect = material_aspect(mt, target_aspect)
    size_hint = generation_size_hint(aspect)
    if mt is MaterialType.SCENE:
        base = _SCENE_INSTRUCTION.format(aspect=aspect, size_hint=size_hint)
    else:
        base = _WHITE_BG_INSTRUCTION.format(size_hint=size_hint)
    extra = (custom_prompt or '').strip()
    if extra:
        base += f'\nAdditional seller instruction to incorporate: {extra}'
    feedback = (revision_feedback or '').strip()
    if feedback:
        base += (
            '\nPrevious generation was rejected for the following reason(s): '
            f'{feedback}. Adjust your brief and visual keywords specifically '
            'to fix every issue listed above while keeping the physical '
            'product accurate.'
        )
    return base


def _gateway_keys_for(chosen: str, resolved_key: str | None) -> list[str]:
    """The gateway's whole key pool, honouring an injected single key."""
    _, configured, _ = _resolve_brief_gateway_keys(chosen)
    if resolved_key and resolved_key not in configured:
        return [resolved_key]
    return configured or ([resolved_key] if resolved_key else [])


async def _post_chat_completion(
    *,
    model: str | None,
    content_parts: list[dict[str, Any]],
    timeout_s: float = MAGPIE_GENERATION_TIMEOUT_S,
    client: Any = None,
    base_url: str | None = None,
    api_key: str | None = None,
) -> str:
    chosen = (model or '').strip() or default_review()
    if base_url is not None:
        base = base_url.rstrip('/')
        keys = [api_key] if api_key else []
        gw_model = chosen.split(':', 1)[-1] if ':' in chosen else chosen
    else:
        resolved_base, resolved_key, gw_model = _resolve_brief_gateway(chosen)
        base = (resolved_base or '').rstrip('/')
        keys = _gateway_keys_for(chosen, resolved_key)
    if not base:
        raise MaterialSpecError(
            '需要配置 AI 网关地址后才能生成素材提示词或文案'
        )
    if not keys and not vision.magpie_is_loopback(base):
        raise MaterialSpecError(
            '需要配置 AI 网关 API Key 后才能生成素材提示词或文案'
        )

    body = {
        'model': gw_model,
        'messages': [{'role': 'user', 'content': content_parts}],
    }
    url = f'{base}/v1/chat/completions'

    async def _send(active_key: str | None) -> Any:
        headers = {'User-Agent': vision.MAGPIE_USER_AGENT}
        if active_key:
            headers['Authorization'] = f'Bearer {active_key}'
        if client is not None:
            return await asyncio.wait_for(
                client.post(url, headers=headers, json=body),
                timeout=timeout_s,
            )
        async with httpx.AsyncClient(
            timeout=timeout_s,
            trust_env=not vision.magpie_is_loopback(base),
        ) as own:
            return await asyncio.wait_for(
                own.post(url, headers=headers, json=body),
                timeout=timeout_s,
            )

    try:
        resp = await run_http_with_gateway_keys(
            keys=keys, base_url=base, send_once=_send
        )
    except AllGatewayKeysInCooldown as exc:
        raise MaterialSpecError(
            'AI 网关全部 API Key 都在 24 小时限流冷却中，请稍后重试或更换 Key'
        ) from exc
    if resp.status_code != 200:
        raise MaterialSpecError(f'AI 接口返回 HTTP {resp.status_code}')
    payload = resp.json()
    content = _message_content(payload) if isinstance(payload, dict) else None
    if not content or not content.strip():
        raise MaterialSpecError('AI 返回空响应')
    return content.strip()


async def extract_preset_profile(
    title: str,
    selling_points: str,
    reference_bytes: Sequence[bytes],
    *,
    model: str | None,
) -> dict[str, str]:
    parts = await asyncio.to_thread(
        profile_request_parts, title, selling_points, reference_bytes
    )
    try:
        reply = await _post_chat_completion(model=model, content_parts=parts)
    except MaterialSpecError as exc:
        raise MaterialSpecError(f'预设商品信息提取失败：{exc}') from exc
    except vision.VisionConfigError as exc:
        raise MaterialSpecError(
            '预设商品信息提取失败：请检查视觉网关配置'
        ) from exc
    except (TimeoutError, httpx.RequestError) as exc:
        raise MaterialSpecError(
            '预设商品信息提取失败：网关超时或无法连接'
        ) from exc
    except ValueError as exc:
        raise MaterialSpecError('预设商品信息提取失败：网关响应无效') from exc
    return parse_preset_profile(reply)


async def write_material_brief(
    reference_paths: Sequence[Path],
    *,
    material_type: MaterialType | str,
    target_aspect: str = '1:1',
    custom_prompt: str | None = None,
    revision_feedback: str | None = None,
    model: str | None = None,
    client: Any = None,
) -> str:
    """Have a vision model write a material-type-specific generation brief."""
    if not reference_paths:
        raise MaterialSpecError('请至少选择 1 张参考图')
    instr = instruction_for_material(
        material_type,
        target_aspect=target_aspect,
        custom_prompt=custom_prompt,
        revision_feedback=revision_feedback,
    )
    if len(reference_paths) > 1:
        instr += (
            f' All {len(reference_paths)} images show the same product;'
            ' fuse their accurate product details into one shot.'
        )
    parts: list[dict[str, Any]] = [{'type': 'text', 'text': instr}]
    for path in reference_paths:
        raw = await asyncio.to_thread(path.read_bytes)
        parts.append({
            'type': 'image_url',
            'image_url': {'url': image_data_url(raw, path)},
        })
    reply = await _post_chat_completion(
        model=model, content_parts=parts, client=client
    )
    return reply.strip().strip('"').strip()[:1400]


async def generate_copy_draft(
    *,
    title: str,
    reference_image_bytes: Sequence[bytes] = (),
    model: str | None = None,
    client: Any = None,
    base_url: str | None = None,
    api_key: str | None = None,
) -> CopyDraft:
    """Generate Qianniu selling-point copy fields clamped to official limits."""
    limits_hint = ', '.join(f'{k}<={v}' for k, v in COPY_FIELD_LIMITS.items())
    parts: list[dict[str, Any]] = [
        {
            'type': 'text',
            'text': (
                f'{_COPY_SYSTEM_PROMPT}\n'
                f'商品标题：{title.strip()}\n'
                f'字段上限：{limits_hint}'
            ),
        }
    ]
    for idx, raw in enumerate(reference_image_bytes[:3], start=1):
        parts.append({
            'type': 'image_url',
            'image_url': {'url': image_data_url(raw, Path(f'ref_{idx}.jpg'))},
        })
    raw_reply = await _post_chat_completion(
        model=model,
        content_parts=parts,
        client=client,
        base_url=base_url,
        api_key=api_key,
    )
    parsed = _loads_json_object(raw_reply)
    if parsed is None:
        raise MaterialSpecError('卖点文案生成结果无法解析为 JSON')
    cleaned = clamp_copy_fields(dict(parsed))
    return CopyDraft(**cleaned)
