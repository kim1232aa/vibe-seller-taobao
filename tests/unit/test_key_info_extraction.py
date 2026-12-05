"""Tests for the structured product-profile prompt and parser."""

from __future__ import annotations

import pytest

from app.main_3_4.key_info_extraction import (
    build_key_info_extraction_prompt,
    parse_key_info_json,
)

pytestmark = pytest.mark.unit


def test_prompt_embeds_product_text():
    prompt = build_key_info_extraction_prompt('商品：硅藻吸水垫 40x60cm')
    assert '硅藻吸水垫' in prompt
    assert '仅输出 JSON 对象' in prompt
    assert '商品基础身份' in prompt


def test_parse_plain_and_fenced_json():
    assert parse_key_info_json('{"商品品类": "吸水垫"}') == {'商品品类': '吸水垫'}
    fenced = '说明\n```json\n{"商品品类": "杯垫"}\n```'
    assert parse_key_info_json(fenced) == {'商品品类': '杯垫'}


def test_parse_rejects_non_json():
    assert parse_key_info_json('无法识别') is None
    assert parse_key_info_json('') is None
    assert parse_key_info_json('[1,2]') is None
