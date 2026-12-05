"""两段式 OCR 兜底链路测试（不连真实 API，全部走 MockTransport 桩）。"""

from __future__ import annotations

import io
import json

import httpx
from PIL import Image
import pytest

from app.detail_studio import planner
from app.detail_studio.spec import DetailStudioError

pytestmark = pytest.mark.unit


def _png_bytes(size: tuple[int, int] = (400, 400)) -> bytes:
    img = Image.new('RGB', size, (80, 140, 200))
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    return buf.getvalue()


def _vision_reply() -> str:
    return json.dumps(
        {
            '商品基础身份': {'商品全称': '釉面陶瓷杯', '商品品类': '陶瓷杯'},
            '核心规格参数': {'材质成分': '高温白瓷'},
            '视觉特征描述': {'纹理细节': '磨砂竖纹'},
            '使用场景联想': {
                '主要使用场景': '书桌茶台',
                '次要使用场景': ['餐桌', '茶水间'],
            },
            '痛点与实测动作': '倒置盛水不烫手对比',
            '结构分层解析': '双层杯壁与防滑底座',
            '比例参照物': ['木质杯垫'],
            '风格与调性': {'设计风格': '现代极简'},
        },
        ensure_ascii=False,
    )


def _ocr_reply() -> str:
    return (
        '品牌名：青瓷坊\n产品名：釉面陶瓷杯\n'
        '功能标签：隔热防烫\n规格：直径 8cm\n'
        '外观：白瓷釉面，磨砂竖纹，双层杯壁'
    )


def _ocr_extract_reply() -> str:
    return json.dumps(
        {
            '商品名称': '青瓷坊釉面陶瓷杯',
            '商品类目': '陶瓷杯',
            '核心卖点': ['隔热防烫', '磨砂竖纹'],
            '材质面料': '高温白瓷',
            '痛点与实测动作': '倒置盛水不烫手对比',
            '结构分层解析': '双层杯壁与防滑底座',
            '比例参照物': ['木质杯垫'],
            '主要应用场景': '书桌茶台',
            '全屋次要场景': ['餐桌'],
            '颜色款式': ['月白釉'],
            '视觉风格推荐': '现代极简自然光',
        },
        ensure_ascii=False,
    )


def _request_kind(request: httpx.Request) -> str:
    body = json.loads(request.content)
    text = body['messages'][0]['content'][0]['text']
    if '商品基础身份' in text:
        return 'vision'
    if 'OCR 识别' in text:
        return 'ocr'
    if '输入内容' in text:
        return 'extract'
    return 'unknown'


def _json_response(request: httpx.Request, reply: str) -> httpx.Response:
    return httpx.Response(
        200,
        request=request,
        json={'choices': [{'message': {'content': reply}}]},
    )


async def test_first_stage_success_skips_ocr() -> None:
    calls: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        kind = _request_kind(request)
        calls.append(kind)
        return _json_response(request, _vision_reply())

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        info, profile = await planner.extract_detail_product_info(
            title='陶瓷杯',
            selling_points=['隔热'],
            reference_bytes=[_png_bytes()],
            review_model='auto/gemini-4-hydrogen',
            client=client,
            base_url='https://example.com',
            api_key='sk-test',
        )

    assert calls == ['vision']
    assert info['product_name'] == '釉面陶瓷杯'
    assert profile.source == 'vision'
    assert profile.category == '陶瓷杯'
    assert profile.primary_scene == '书桌茶台（推断）'


async def test_first_stage_error_falls_back_to_ocr() -> None:
    calls: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        kind = _request_kind(request)
        calls.append(kind)
        if kind == 'vision':
            return httpx.Response(500, request=request, json={'error': 'boom'})
        if kind == 'ocr':
            return _json_response(request, _ocr_reply())
        return _json_response(request, _ocr_extract_reply())

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        info, profile = await planner.extract_detail_product_info(
            title='陶瓷杯',
            selling_points=['隔热'],
            reference_bytes=[_png_bytes()],
            review_model='auto/gemini-4-hydrogen',
            client=client,
            base_url='https://example.com',
            api_key='sk-test',
        )

    assert calls == ['vision', 'ocr', 'extract']
    assert profile.source == 'ocr_fallback'
    assert info['product_name'] == '青瓷坊釉面陶瓷杯'
    assert '隔热防烫' in info['selling_points']
    assert profile.category == '陶瓷杯'
    assert profile.primary_scene == '书桌茶台'
    assert profile.style_recommend == '现代极简自然光'


async def test_both_stages_fail_raises_clear_error() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, request=request, json={'error': 'boom'})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        with pytest.raises(DetailStudioError) as exc_info:
            await planner.extract_detail_product_info(
                title='陶瓷杯',
                selling_points=['隔热'],
                reference_bytes=[_png_bytes()],
                review_model='auto/gemini-4-hydrogen',
                client=client,
                base_url='https://example.com',
                api_key='sk-test',
            )

    assert exc_info.value.code == 'AI_VISION_EXTRACT_FAILED'
    assert 'AI 识图识别失败' in exc_info.value.message
    assert exc_info.value.status_code == 502


async def test_first_stage_empty_structure_falls_back() -> None:
    calls: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        kind = _request_kind(request)
        calls.append(kind)
        if kind == 'vision':
            # 空 JSON 结构：is_valid_info 为假 / parse_preset_profile 无可用字段
            return _json_response(request, '{}')
        if kind == 'ocr':
            return _json_response(request, _ocr_reply())
        return _json_response(request, _ocr_extract_reply())

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        info, profile = await planner.extract_detail_product_info(
            title='陶瓷杯',
            selling_points=['隔热'],
            reference_bytes=[_png_bytes()],
            review_model='auto/gemini-4-hydrogen',
            client=client,
            base_url='https://example.com',
            api_key='sk-test',
        )

    assert calls == ['vision', 'ocr', 'extract']
    assert profile.source == 'ocr_fallback'
    assert info['product_name'] == '青瓷坊釉面陶瓷杯'


async def test_first_stage_empty_reply_falls_back() -> None:
    calls: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        kind = _request_kind(request)
        calls.append(kind)
        if kind == 'vision':
            return _json_response(request, '')
        if kind == 'ocr':
            return _json_response(request, _ocr_reply())
        return _json_response(request, _ocr_extract_reply())

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        info, profile = await planner.extract_detail_product_info(
            title='陶瓷杯',
            selling_points=['隔热'],
            reference_bytes=[_png_bytes()],
            review_model='auto/gemini-4-hydrogen',
            client=client,
            base_url='https://example.com',
            api_key='sk-test',
        )

    assert calls == ['vision', 'ocr', 'extract']
    assert profile.source == 'ocr_fallback'


async def test_ocr_extract_returns_empty_json_raises() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        kind = _request_kind(request)
        if kind == 'vision':
            return httpx.Response(500, request=request, json={'error': 'boom'})
        if kind == 'ocr':
            return _json_response(request, _ocr_reply())
        return _json_response(request, '无法提取')

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        with pytest.raises(DetailStudioError) as exc_info:
            await planner.extract_detail_product_info(
                title='陶瓷杯',
                selling_points=['隔热'],
                reference_bytes=[_png_bytes()],
                review_model='auto/gemini-4-hydrogen',
                client=client,
                base_url='https://example.com',
                api_key='sk-test',
            )

    assert exc_info.value.code == 'AI_VISION_EXTRACT_FAILED'
