"""Adaptive 7-slot detail-page planner (ported from OneMix build_adaptive_ecommerce_slots)."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
import re
from typing import Any

from app.detail_studio.gateway_utils import (
    extract_choice_text,
    post_chat_completion,
)
from app.detail_studio.ocr_fallback import (
    extract_product_info_with_ocr_fallback,
)
from app.detail_studio.schemas import DetailProductProfileOut, DetailSlotOut
from app.detail_studio.spec import (
    DETAIL_STAGE_DEFS,
    DETAIL_STUDIO_DEFAULT_ASPECT,
    DetailStudioError,
    load_detail_preset_templates,
)
from app.main_3_4.auto_brief import image_data_url
from app.main_3_4.ecommerce_presets import (
    STYLE_PRESETS_MAP,
    STYLE_SCENE_MAP,
    apply_style_to_prompt,
    clean_and_render_placeholders,
)


def _split_list_text(raw: str | Sequence[str] | None) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        parts = re.split(r'[、,，/\n]+', raw)
        return [p.strip() for p in parts if p.strip()]
    return [str(item).strip() for item in raw if str(item).strip()]


def build_adaptive_detail_slots(
    *,
    product_name: str,
    selling_points: Sequence[str] = (),
    preset_style: str = '',
    user_hints: str = '',
    pain_point_test: str = '',
    layer_structure: str = '',
    scale_props: Sequence[str] = (),
    primary_scene: str = '',
    sub_scenes: Sequence[str] = (),
    default_aspect: str = DETAIL_STUDIO_DEFAULT_ASPECT,
    default_resolution: str = '',
    existing_slots: Sequence[DetailSlotOut] = (),
    preserve_edited_prompts: bool = False,
) -> list[DetailSlotOut]:
    """Render the fixed 7 detail slots (``detail_01`` .. ``detail_07``).

    Follows OneMix ``build_adaptive_ecommerce_slots`` variable interpolation and
    highest-priority style directive injection while keeping the 7-stage funnel
    strictly fixed and preserving per-slot aspect/reference selection.
    """
    clean_prod = (product_name or '').strip() or '商品'
    points = [str(s).strip() for s in selling_points if str(s).strip()]
    selling_str = (
        '、'.join(points[:4]) if points else '精工品质、实用百搭、持久耐用'
    )
    style = (preset_style or '').strip()
    if style and style in STYLE_PRESETS_MAP:
        style_val = f'{style}（{STYLE_PRESETS_MAP[style]}）'
        resolved_primary_scene = (
            primary_scene.strip()
            or STYLE_SCENE_MAP.get(style, '纯净商业静物台面')
        )
    elif style:
        style_val = style
        resolved_primary_scene = primary_scene.strip() or '商业静物台面'
    else:
        style_val = ''
        resolved_primary_scene = primary_scene.strip() or '商业静物台面'

    props_list = [str(p).strip() for p in scale_props if str(p).strip()]
    sub_list = [str(s).strip() for s in sub_scenes if str(s).strip()]

    ctx = {
        'prod_name': clean_prod,
        'style': style_val,
        'selling_str': selling_str,
        'pain_test': (
            pain_point_test.strip()
            or '真实使用场景功能实测抓拍，展现优越性能与对比细节'
        ),
        'layers': (
            layer_structure.strip() or '多层复合材质结构与精细表面工艺细节'
        ),
        'props_str': (
            '、'.join(props_list) if props_list else '日常比例参照物'
        ),
        'primary_scene': resolved_primary_scene,
        'scenes_str': (
            '、'.join(sub_list) if sub_list else '居家桌面、生活操作区'
        ),
    }

    presets = load_detail_preset_templates()
    preset_by_id = {p['slot_id']: p for p in presets}
    existing_by_id = {s.slot_id: s for s in existing_slots}
    clean_hints = re.sub(r'^特别定制需求[：:]\s*', '', user_hints or '').strip()

    rendered_slots: list[DetailSlotOut] = []
    for stage in DETAIL_STAGE_DEFS:
        preset = preset_by_id.get(stage.slot_id) or {}
        prev = existing_by_id.get(stage.slot_id)
        raw_tmpl = str(preset.get('template') or '')
        rendered_prompt = clean_and_render_placeholders(raw_tmpl, ctx)
        if clean_hints and clean_hints not in rendered_prompt:
            rendered_prompt += f'，特别定制需求：{clean_hints}。'
        if style:
            rendered_prompt = apply_style_to_prompt(
                rendered_prompt, style, 'detail'
            )

        keep_prev_prompt = (
            preserve_edited_prompts
            and prev is not None
            and bool(prev.prompt.strip())
        )
        final_prompt = prev.prompt if keep_prev_prompt else rendered_prompt
        rendered_slots.append(
            DetailSlotOut(
                slot_id=stage.slot_id,
                index=stage.index,
                stage_name=stage.stage_name,
                title=str(preset.get('title') or stage.default_title),
                desc=str(preset.get('desc') or stage.default_desc),
                template=raw_tmpl,
                default_template=str(
                    preset.get('default_template') or raw_tmpl
                ),
                is_custom=bool(preset.get('is_custom', False)),
                prompt=final_prompt,
                aspect_ratio=prev.aspect_ratio if prev else default_aspect,
                resolution=(
                    prev.resolution
                    if prev and prev.resolution
                    else default_resolution
                ),
                ref_image_index=prev.ref_image_index if prev else 0,
                status=prev.status if prev else 'idle',
                error_code=prev.error_code if prev else None,
                error_message=prev.error_message if prev else None,
                image_rel_path=prev.image_rel_path if prev else None,
                width=prev.width if prev else None,
                height=prev.height if prev else None,
                raw_width=prev.raw_width if prev else None,
                raw_height=prev.raw_height if prev else None,
                size_bytes=prev.size_bytes if prev else None,
                model_used=prev.model_used if prev else None,
                ai_review=prev.ai_review if prev else None,
                human_review=prev.human_review if prev else None,
                updated_at=prev.updated_at if prev else '',
            )
        )
    return rendered_slots


async def extract_detail_product_info(
    *,
    title: str,
    selling_points: Sequence[str],
    reference_bytes: Sequence[bytes],
    review_model: str | None = None,
    client: Any = None,
    base_url: str | None = None,
    api_key: str | None = None,
) -> tuple[dict[str, Any], DetailProductProfileOut]:
    """先单次多模态结构化识图；异常或不可用时降级 OCR 文本再抽取。

    返回 ``(extracted, profile)``；``profile.source`` 标记来源
    （``vision`` / ``ocr_fallback``）。两段都失败时抛出
    ``DetailStudioError(AI_VISION_EXTRACT_FAILED)``，不静默返回空结果。
    """
    extracted, profile = await extract_product_info_with_ocr_fallback(
        title=title,
        selling_points=[s for s in selling_points if str(s).strip()],
        reference_bytes=list(reference_bytes),
        review_model=review_model,
        client=client,
        base_url=base_url,
        api_key=api_key,
    )
    return extracted, profile


async def refine_slot_prompt_with_ai(
    *,
    slot: DetailSlotOut,
    product_name: str,
    feedback: str,
    reference_bytes: Sequence[bytes],
    review_model: str | None = None,
    client: Any = None,
    base_url: str | None = None,
    api_key: str | None = None,
) -> str:
    """Refine one detail slot prompt based on seller feedback and reference image."""
    clean_feedback = (feedback or '').strip()
    instruction = (
        '你是淘宝详情页视觉提示词专家。请结合参考商品图与商家修改意见，'
        '优化下面这一张详情页切片的生图提示词。\n'
        '要求：\n'
        '1）保持商品主体外观与参考图完全一致；\n'
        '2）严格遵守《广告法》与淘宝规范，不虚构认证印章、医疗功效或极限词；\n'
        '3）直接输出优化后的单段提示词文本（中英双语均可），不要输出 JSON、引号或额外解释。\n'
        f'卡位：{slot.index:02d} {slot.stage_name}（{slot.title}）\n'
        f'商品名称：{product_name or "商品"}\n'
        f'当前提示词：{slot.prompt}\n'
        f'商家修改意见：{clean_feedback or "保持商品真实质感，进一步突出构图层次与留白安全区"}'
    )
    parts: list[dict[str, Any]] = [{'type': 'text', 'text': instruction}]
    for idx, data in enumerate(list(reference_bytes)[:2], start=1):
        parts.append({
            'type': 'image_url',
            'image_url': {'url': image_data_url(data, Path(f'ref_{idx}.jpg'))},
        })
    _, payload = await post_chat_completion(
        model=review_model,
        content_parts=parts,
        client=client,
        base_url=base_url,
        api_key=api_key,
    )
    reply = (extract_choice_text(payload) or '').strip().strip('"').strip()
    if not reply:
        raise DetailStudioError(
            'EMPTY_REFINE_REPLY', 'AI 未返回有效的优化提示词', status_code=502
        )
    return reply[:2000]
