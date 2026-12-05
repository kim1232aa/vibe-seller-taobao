"""Two-stage vision → OCR text extraction fallback (OneMix studio.py:1005-1018).

原版 ``OneMix_Fusion/backend/app/routers/studio.py`` 的 ``/auto-plan``：
第一段 ``analyze_product_image_to_info`` 单次多模态出结构化 JSON；
仅当第一段抛异常时进入第二段 ``ocr_from_image`` →
``extract_key_info_from_text``。第二段不是每次都跑；两段都失败时抛出
明确错误，不静默返回空结果。

本模块复用 Detail Studio 现有的 ``post_chat_completion`` 视觉网关，
未引入原版 dashscope OCR 客户端：OCR 一段由现有视觉模型以纯文本模式
完成，提示词常量见 ``app.detail_studio.ocr_prompts``。
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from app.detail_studio.gateway_utils import (
    extract_choice_text,
    post_chat_completion,
)
from app.detail_studio.ocr_prompts import (
    DASHSCOPE_OCR_PROMPT,
    ECOMMERCE_KEY_INFO_PROMPT,
)
from app.detail_studio.schemas import DetailProductProfileOut
from app.detail_studio.spec import DetailStudioError
from app.main_3_4.auto_brief import image_data_url
from app.main_3_4.key_info_extraction import parse_key_info_json
from app.material_center.preset_profile import (
    parse_preset_profile,
    profile_request_parts,
)
from app.material_center.spec import MaterialSpecError

VISION_SOURCE = 'vision'
OCR_FALLBACK_SOURCE = 'ocr_fallback'
MAX_REFERENCE_IMAGES = 8

_CORE_FIELD_KEYS = (
    '商品名称',
    '商品类目',
    '核心卖点',
    '材质面料',
    '痛点与实测动作',
    '结构分层解析',
    '主要应用场景',
    '视觉风格推荐',
)


def is_valid_info(info: Any) -> bool:
    """原版语义：非空 dict 即可用；商品名缺失由调用方兜底命名。"""
    return isinstance(info, dict) and bool(info)


def build_ocr_content_parts(
    reference_bytes: list[bytes],
    *,
    image_names: list[str] | None = None,
) -> list[dict[str, Any]]:
    if not reference_bytes:
        raise DetailStudioError(
            'MISSING_REFERENCE',
            '两段式 OCR 兜底需要至少一张商品参考图',
            status_code=400,
        )
    names = list(image_names or [])
    parts: list[dict[str, Any]] = [{'type': 'text', 'text': DASHSCOPE_OCR_PROMPT}]
    for idx, data in enumerate(reference_bytes[:MAX_REFERENCE_IMAGES]):
        name = names[idx] if idx < len(names) else f'ref_{idx + 1}.jpg'
        parts.append({
            'type': 'image_url',
            'image_url': {'url': image_data_url(data, Path(name))},
        })
    return parts


def info_has_core_fields(info: dict[str, Any]) -> bool:
    """结构合法性：至少命中一个电商规划核心字段。"""
    return any(info.get(key) for key in _CORE_FIELD_KEYS)


def _split_list_text(raw: Any) -> list[str]:
    if isinstance(raw, list):
        return [str(item).strip() for item in raw if str(item).strip()]
    if isinstance(raw, str) and raw.strip():
        return [raw.strip()]
    return []


def profile_from_ecommerce_info(info: dict[str, Any]) -> DetailProductProfileOut:
    """把原版 extract_key_info_from_text 的字段映射进 DetailProductProfileOut。"""

    def _text(*keys: str) -> str:
        for key in keys:
            value = info.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
            joined = '、'.join(_split_list_text(value))
            if joined:
                return joined
        return ''

    def _list(*keys: str) -> list[str]:
        for key in keys:
            items = _split_list_text(info.get(key))
            if items:
                return items
        return []

    identity = (
        info.get('商品基础身份')
        if isinstance(info.get('商品基础身份'), dict)
        else {}
    )
    specs = (
        info.get('核心规格参数')
        if isinstance(info.get('核心规格参数'), dict)
        else {}
    )
    return DetailProductProfileOut(
        category=_text(
            '商品类目',
            '商品品类',
            identity.get('商品品类') if isinstance(identity.get('商品品类'), str) else '',
        ),
        materials=_text('材质面料', specs.get('材质成分') if isinstance(specs.get('材质成分'), str) else ''),
        pain_point_test=_text('痛点与实测动作'),
        layer_structure=_text('结构分层解析'),
        scale_props=_list('比例参照物'),
        primary_scene=_text('主要应用场景'),
        sub_scenes=_list('全屋次要场景', '颜色款式'),
        style_recommend=_text('视觉风格推荐'),
    )


def profile_from_vision_fields(
    info: dict[str, Any], fields: dict[str, str]
) -> DetailProductProfileOut:
    """第一段成功：沿用 planner 现有 parse_preset_profile 字段映射。"""
    identity = (
        info.get('商品基础身份')
        if isinstance(info.get('商品基础身份'), dict)
        else {}
    )
    specs = (
        info.get('核心规格参数')
        if isinstance(info.get('核心规格参数'), dict)
        else {}
    )
    return DetailProductProfileOut(
        category=str(
            identity.get('商品品类') or info.get('商品类目') or ''
        ).strip(),
        materials=str(
            specs.get('材质成分') or info.get('材质面料') or ''
        ).strip(),
        pain_point_test=fields.get('pain_test', ''),
        layer_structure=fields.get('layers', ''),
        scale_props=_split_list_text(fields.get('props_str')),
        primary_scene=fields.get('primary_scene', ''),
        sub_scenes=_split_list_text(fields.get('scenes_str')),
        style_recommend=fields.get('style', ''),
    )


def extracted_from_info(
    info: dict[str, Any],
    title: str,
    selling_points: list[str],
) -> dict[str, Any]:
    identity = (
        info.get('商品基础身份')
        if isinstance(info.get('商品基础身份'), dict)
        else {}
    )
    prod_name = (
        str(info.get('商品名称') or '').strip()
        or str(identity.get('商品全称') or '').strip()
        or (title or '').strip()
        or '商品'
    )
    raw_points = info.get('核心卖点')
    if isinstance(raw_points, list):
        points = [str(p).strip() for p in raw_points if str(p).strip()]
    elif isinstance(raw_points, str) and raw_points.strip():
        points = [raw_points.strip()]
    else:
        points = []
    if not points:
        points = [s.strip() for s in selling_points if s.strip()]
    return {'product_name': prod_name, 'selling_points': points}


async def _vision_analyze_product_image(
    *,
    title: str,
    selling_points: list[str],
    reference_bytes: list[bytes],
    review_model: str | None,
    client: Any = None,
    base_url: str | None = None,
    api_key: str | None = None,
) -> tuple[dict[str, Any], dict[str, str], str]:
    """第一段：单次多模态视觉解析，等价原版 analyze_product_image_to_info。"""
    selling_str = '、'.join(s for s in selling_points if s.strip())
    parts = await asyncio.to_thread(
        profile_request_parts,
        title or '商品',
        selling_str,
        list(reference_bytes)[:4],
    )
    _, payload = await post_chat_completion(
        model=review_model,
        content_parts=parts,
        client=client,
        base_url=base_url,
        api_key=api_key,
    )
    reply = extract_choice_text(payload)
    if not reply or not reply.strip():
        raise DetailStudioError(
            'EMPTY_PLAN_REPLY',
            '视觉模型未返回有效的商品分析内容',
            status_code=502,
        )
    raw_json = parse_key_info_json(reply)
    if not is_valid_info(raw_json):
        raise DetailStudioError(
            'OCR_FALLBACK_UNUSABLE',
            '第一段视觉解析未返回有效 JSON 结构',
            status_code=502,
        )
    try:
        fields = parse_preset_profile(reply)
    except MaterialSpecError as exc:
        raise DetailStudioError(
            'OCR_FALLBACK_UNUSABLE',
            str(exc),
            status_code=502,
        ) from exc
    return raw_json or {}, fields, reply


async def _ocr_from_image(
    *,
    reference_bytes: list[bytes],
    review_model: str | None,
    client: Any = None,
    base_url: str | None = None,
    api_key: str | None = None,
) -> str:
    """第二段 OCR：现有视觉模型纯文本模式，替代原版 dashscope ocr_from_image。"""
    parts = build_ocr_content_parts(reference_bytes)
    _, payload = await post_chat_completion(
        model=review_model,
        content_parts=parts,
        client=client,
        base_url=base_url,
        api_key=api_key,
    )
    ocr_text = (extract_choice_text(payload) or '').strip()
    if not ocr_text:
        raise DetailStudioError(
            'OCR_FALLBACK_EMPTY',
            '视觉 OCR 未返回有效文字内容',
            status_code=502,
        )
    return ocr_text


async def _extract_key_info_from_text(
    *,
    ocr_text: str,
    review_model: str | None,
    client: Any = None,
    base_url: str | None = None,
    api_key: str | None = None,
) -> dict[str, Any]:
    prompt = ECOMMERCE_KEY_INFO_PROMPT.format(text=ocr_text)
    _, payload = await post_chat_completion(
        model=review_model,
        content_parts=[{'type': 'text', 'text': prompt}],
        client=client,
        base_url=base_url,
        api_key=api_key,
    )
    reply = extract_choice_text(payload)
    info = parse_key_info_json(reply or '')
    if not is_valid_info(info):
        raise DetailStudioError(
            'OCR_FALLBACK_UNUSABLE',
            'OCR 文本未提取出有效 JSON 商品信息',
            status_code=502,
        )
    return info or {}


async def extract_product_info_with_ocr_fallback(
    *,
    title: str,
    selling_points: list[str],
    reference_bytes: list[bytes],
    review_model: str | None = None,
    client: Any = None,
    base_url: str | None = None,
    api_key: str | None = None,
) -> tuple[dict[str, Any], DetailProductProfileOut]:
    """先结构化识图；抛错或返回不可用时降级 OCR 文本再抽取。

    返回 ``(extracted, profile)``，``profile.source`` 为
    ``vision`` 或 ``ocr_fallback``。
    """
    refs = list(reference_bytes)
    if not refs:
        raise DetailStudioError(
            'MISSING_REFERENCE',
            '请先上传或导入至少 1 张商品参考图',
            status_code=400,
        )

    first_stage_err: Exception | None = None
    try:
        info, fields, _reply = await _vision_analyze_product_image(
            title=title,
            selling_points=selling_points,
            reference_bytes=refs,
            review_model=review_model,
            client=client,
            base_url=base_url,
            api_key=api_key,
        )
    except Exception as vision_err:
        # 与原版一致：第一段任何异常（网关错误 / 空 / 结构不合法）都进入第二段
        first_stage_err = vision_err
    else:
        extracted = extracted_from_info(info, title, selling_points)
        profile = profile_from_vision_fields(info, fields)
        return extracted, profile.model_copy(update={'source': VISION_SOURCE})

    # ---- 第二段：仅第一段异常/不可用时执行 ----
    try:
        ocr_text = await _ocr_from_image(
            reference_bytes=refs,
            review_model=review_model,
            client=client,
            base_url=base_url,
            api_key=api_key,
        )
        info = await _extract_key_info_from_text(
            ocr_text=ocr_text,
            review_model=review_model,
            client=client,
            base_url=base_url,
            api_key=api_key,
        )
    except DetailStudioError as ocr_err:
        raise DetailStudioError(
            'AI_VISION_EXTRACT_FAILED',
            (
                'AI 识图识别失败：'
                f'{first_stage_err}；OCR 兜底亦失败：{ocr_err.message}'
                '（请检查视觉网关配置后重试）'
            ),
            status_code=502,
        ) from ocr_err
    except Exception as ocr_err:
        raise DetailStudioError(
            'AI_VISION_EXTRACT_FAILED',
            (
                'AI 识图识别失败：'
                f'{first_stage_err}；OCR 兜底亦失败：{ocr_err}'
                '（请检查视觉网关配置后重试）'
            ),
            status_code=502,
        ) from ocr_err

    if not is_valid_info(info) or not info_has_core_fields(info):
        raise DetailStudioError(
            'AI_VISION_EXTRACT_FAILED',
            'AI 识图识别失败：OCR 兜底未提取到有效商品结构化信息'
            '（请检查视觉网关配置后重试）',
            status_code=502,
        )

    extracted = extracted_from_info(info, title, selling_points)
    profile = profile_from_ecommerce_info(info)
    return extracted, profile.model_copy(update={'source': OCR_FALLBACK_SOURCE})
