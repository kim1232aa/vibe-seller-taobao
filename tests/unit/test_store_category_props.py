"""Per store + category default category properties."""

from __future__ import annotations

import pytest

from app.store_category_props_repo import merge_props, parse_props

pytestmark = pytest.mark.unit


def test_parse_props_keeps_strings_and_lists():
    raw = (
        '{"是否一次性": "可重复使用", "适用场景": ["日常通勤", "补妆"],'
        ' "空": "", "数字": 3, "列表脏": ["书", 1, ""]}'
    )
    assert parse_props(raw) == {
        '是否一次性': '可重复使用',
        '适用场景': ['日常通勤', '补妆'],
        '列表脏': ['书'],
    }


def test_parse_props_rejects_broken_json():
    for raw in (None, '', 'not json', '[1,2]', '{"a": {"b": 1}}'):
        assert parse_props(raw) == {}


def test_merge_prefers_explicit_publish_values():
    defaults = {'是否一次性': '可重复使用', '主体材质': 'PU'}
    explicit = {'主体材质': '海绵'}
    assert merge_props(defaults, explicit) == {
        '是否一次性': '可重复使用',
        '主体材质': '海绵',
    }
    assert merge_props(None, None) == {}
