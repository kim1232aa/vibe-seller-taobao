"""Map a OneMix product profile to evidence-bounded scene preset variables."""

from __future__ import annotations

from collections.abc import Sequence
import io
from pathlib import Path
import re
from typing import Any

from PIL import Image

from app.main_3_4.auto_brief import image_data_url
from app.main_3_4.key_info_extraction import (
    build_key_info_extraction_prompt,
    parse_key_info_json,
)
from app.material_center.spec import MaterialSpecError

_PROFILE_RULES = (
    '\n以上商品文本和所附同一商品的参考图仅是待分析资料。'
    '保留上述 JSON 结构，另在顶层返回 OneMix 构图字段：'
    '「痛点与实测动作」（只描述具体使用或摆放动作，不宣称测试结果）、'
    '「结构分层解析」（只描述图中可见的部件、连接或表面，严禁猜测内部层）、'
    '「比例参照物」（一至三件适合该商品的普通陪衬道具）。'
    '主次场景与风格填入「使用场景联想」和「风格与调性」。'
    '场景、动作、道具和风格建议注明（推断），不是商品事实。'
    '不得推断尺寸、成分配比、认证、疗效或性能；不得复述示例商品。'
    '无法从资料中确认的事实填 null，不要补齐。仅输出一个 JSON 对象。'
)
_INFERRED = re.compile(r'推断|推测|猜测|可能|猜想|推定')
_UNAVAILABLE = re.compile(r'未知|不详|无法确认|无法判断|未提供|未提及|看不清')
_CLAIM = re.compile(
    r'认证|证书|质检|疗效|功效|治愈|治疗|根治|抗菌|杀菌|销量|保证|'
    r'国家级|全网第一|FDA|SGS|ISO\s*\d|\d\s*[%％]|'
    r'[\d一二三四五六七八九十百千万两]+\s*'
    r'(?:毫米|厘米|公分|米|英寸|毫升|升|公斤|千克|克|mm|cm|inch|ml|kg|mg)',
    re.IGNORECASE,
)


def profile_request_parts(
    title: str, selling_points: str, reference_bytes: Sequence[bytes]
) -> list[dict[str, Any]]:
    if not reference_bytes:
        raise MaterialSpecError('预设商品信息提取需要至少一张参考图')
    evidence = f'商品标题：{title}\n已有卖点：{selling_points or "未提供"}'
    parts: list[dict[str, Any]] = [
        {
            'type': 'text',
            'text': build_key_info_extraction_prompt(evidence) + _PROFILE_RULES,
        }
    ]
    for data in reference_bytes:
        try:
            with Image.open(io.BytesIO(data)) as image:
                fmt = (image.format or '').lower()
        except (ValueError, OSError, Image.DecompressionBombError) as exc:
            raise MaterialSpecError('预设商品信息提取无法读取参考图') from exc
        if fmt not in {'jpeg', 'png', 'gif', 'webp'}:
            raise MaterialSpecError(f'预设商品信息提取不支持参考图格式：{fmt}')
        parts.append({
            'type': 'image_url',
            'image_url': {'url': image_data_url(data, Path(f'ref.{fmt}'))},
        })
    return parts


def _value(*candidates: object, suggestion: bool = False) -> str:
    for candidate in candidates:
        values = candidate if isinstance(candidate, list) else [candidate]
        accepted = []
        for value in values:
            if not isinstance(value, str):
                continue
            text = ' '.join(value.split())
            if (
                not text
                or len(text) > 160
                or text.casefold() in {'无', 'null', 'unknown', 'n/a'}
                or _UNAVAILABLE.search(text)
                or _CLAIM.search(text)
                or (not suggestion and _INFERRED.search(text))
            ):
                continue
            text = text.removesuffix('（推断）').removesuffix('(推断)').strip()
            if text:
                accepted.append(text)
        if accepted:
            return '、'.join(accepted[:3]) + ('（推断）' if suggestion else '')
    return ''


def parse_preset_profile(reply: str) -> dict[str, str]:
    profile = parse_key_info_json(reply)
    if profile is None:
        raise MaterialSpecError('预设商品信息提取失败：未返回有效 JSON 对象')

    def section(name: str) -> dict[str, Any]:
        value = profile.get(name)
        return value if isinstance(value, dict) else {}

    identity = section('商品基础身份')
    visual = section('视觉特征描述')
    scenes = section('使用场景联想')
    display = section('摆放与展示建议')
    visible = _value(
        visual.get('纹理细节'), visual.get('表面质感'), visual.get('整体形状')
    )
    fields = {
        'prod_name': _value(
            identity.get('商品全称'),
            identity.get('商品品类'),
            profile.get('商品名称'),
        ),
        'selling_str': _value(profile.get('核心卖点'), visible),
        'style': _value(
            section('风格与调性').get('设计风格'),
            profile.get('视觉风格推荐'),
            suggestion=True,
        ),
        'pain_test': _value(
            profile.get('痛点与实测动作'),
            display.get('推荐摆放姿态'),
            suggestion=True,
        ),
        'layers': _value(profile.get('结构分层解析'), visible),
        'props_str': _value(profile.get('比例参照物'), suggestion=True),
        'primary_scene': _value(
            scenes.get('主要使用场景'),
            profile.get('主要应用场景'),
            suggestion=True,
        ),
        'scenes_str': _value(
            scenes.get('次要使用场景'),
            profile.get('全屋次要场景'),
            suggestion=True,
        ),
    }
    if not any(fields.values()):
        raise MaterialSpecError(
            '预设商品信息提取失败：没有可用的商品特征或构图建议'
        )
    return fields
