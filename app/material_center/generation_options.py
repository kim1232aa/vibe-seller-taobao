"""Opt-in preset context and text plans for scene material generation."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from app.main_3_4.ecommerce_presets import (
    TEMPLATE_VARIABLES,
    clean_and_render_placeholders,
    get_preset,
)
from app.main_3_4.text_overlay import (
    build_text_overlay_plan,
    strip_overlay_copy_lines,
)
from app.material_center.spec import MaterialSpecError, MaterialType


async def resolve_generation_preset(
    material_type: MaterialType,
    preset_slot_id: str | None,
    preset_context: dict[str, str] | None,
    text_mode: str,
    text_blocks: list[dict[str, str]] | None,
) -> str | None:
    if text_mode not in ('none', 'overlay'):
        raise MaterialSpecError(f'Unsupported text_mode: {text_mode}')
    sku_white = (
        material_type is MaterialType.WHITE_BG and preset_slot_id == 'sku_01'
    )
    if (
        material_type is not MaterialType.SCENE
        and not sku_white
        and (
            preset_slot_id is not None
            or preset_context
            or text_mode == 'overlay'
            or text_blocks
        )
    ):
        raise MaterialSpecError('预设与文字叠加仅支持场景图/营销图（scene）')
    if sku_white and (text_mode == 'overlay' or text_blocks):
        raise MaterialSpecError('SKU 白底卡位不叠加文字')
    if preset_slot_id is None:
        if preset_context:
            raise MaterialSpecError(
                'preset_context 需要同时指定 preset_slot_id'
            )
        return None
    preset = await asyncio.to_thread(get_preset, preset_slot_id)
    if preset is None:
        raise MaterialSpecError(f'Unknown preset_slot_id: {preset_slot_id}')
    template = preset.get('template')
    if not isinstance(template, str) or not template.strip():
        raise MaterialSpecError(f'预设模板为空或无效：{preset_slot_id}')
    return template


def render_preset_context(
    template: str,
    slot_id: str,
    profile: dict[str, str],
    *,
    title: str,
    selling_points: str,
    overrides: dict[str, str] | None,
) -> str:
    context = {
        **profile,
        'prod_name': title or profile['prod_name'],
        'selling_str': selling_points or profile['selling_str'],
        **(overrides or {}),
    }
    missing = [
        var['name'][1:-1]
        for var in TEMPLATE_VARIABLES
        if var['name'] in template and not context[var['name'][1:-1]].strip()
    ]
    if missing:
        raise MaterialSpecError(
            f'预设 {slot_id} 缺少可用依据：{", ".join(missing)}。'
            '请更换参考图或用 preset_context 明确补充后重试。'
        )
    rendered = clean_and_render_placeholders(template, context)
    return (
        f'预设构图参考（{slot_id}）：{rendered}\n'
        '（推断）只代表拍摄建议，不是商品属性或测试结论。'
        '以参考图和已有商品信息为准；模板中的示例、夸张或无依据的'
        '规格、功效、认证、内部结构、对比和售后承诺一律不呈现。'
    )


def prepare_overlay_plan(
    *,
    title: str,
    copy_draft: dict[str, str],
    custom_prompt: str | None,
    text_mode: str,
    text_blocks: list[dict[str, str]] | None,
) -> dict[str, Any] | None:
    if text_mode != 'overlay' and not text_blocks:
        return None
    if text_blocks:
        order = {'title': 0, 'subtitle': 1, 'tags': 2}
        if len({block['type'] for block in text_blocks}) != len(text_blocks):
            raise MaterialSpecError('每种文字块类型最多提供一项')
        plan: dict[str, Any] = {
            'enabled': True,
            'mode': 'overlay',
            'text_blocks': sorted(
                text_blocks, key=lambda block: order[block['type']]
            ),
        }
    else:
        fields = {
            '标题': copy_draft.get('short_title') or title,
            '副标题': copy_draft.get('recommend_reason'),
            '卖点': '、'.join(
                copy_draft[key]
                for key in ('sell_point_1', 'sell_point_2')
                if copy_draft.get(key)
            ),
        }
        copy_lines = [
            f'{key}：{value}' for key, value in fields.items() if value
        ]
        copy_prompt = '\n'.join([custom_prompt or '', *copy_lines])
        plan = build_text_overlay_plan(
            copy_prompt,
            text_mode='overlay',
            has_reference_images=True,
        )
        if not plan.get('enabled'):
            raise MaterialSpecError(
                '文字叠加与无字指令冲突，请调整 text_mode 或提示词'
            )
    return plan


def scene_base_prompt(prompt: str) -> str:
    visual = strip_overlay_copy_lines(prompt)
    instruction = '商品完整无遮挡，画面只保留包装原有印字及标志，底部留约三分之一干净背景供后期文案。'
    return f'{visual}\n\n{instruction}' if visual else instruction


def overlay_copy_from_note(note: str | None) -> list[str]:
    """Recover the copy actually drawn, never the current editable draft."""
    try:
        snapshot = json.loads(note or '')
    except ValueError:
        return []
    blocks = snapshot.get('text_blocks') if isinstance(snapshot, dict) else None
    if not isinstance(blocks, list) or not all(
        isinstance(block, dict)
        and isinstance(block.get('text'), str)
        and block['text'].strip()
        for block in blocks
    ):
        return []
    return [block['text'] for block in blocks]
