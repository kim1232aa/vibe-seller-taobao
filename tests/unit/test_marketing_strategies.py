"""Tests for the 30-combo marketing strategy library."""

from __future__ import annotations

import pytest

from app.main_3_4 import marketing_strategies as ms

pytestmark = pytest.mark.unit


def test_thirty_unique_combinations_and_lookup():
    assert len(ms.COMBINATIONS) == 30
    assert len({c.id for c in ms.COMBINATIONS}) == 30
    assert ms.lookup_combination('combo_07').num == 7
    assert ms.lookup_combination('20').num == 20
    assert ms.lookup_combination(1).hook == '阻止钩子'
    assert ms.lookup_combination('missing') is None


def test_category_recommendations_match_source_rules():
    assert ms.recommend_strategies('连衣裙 穿搭')[0].num == 1
    assert ms.recommend_strategies('护肤面霜')[0].num == 3
    assert ms.recommend_strategies('before after 对比')[0].num == 20
    assert ms.recommend_strategies('绿植装饰摆件')[0].num == 6
    assert ms.recommend_strategies('使用教程演示')[0].num == 2
    assert ms.recommend_strategies('普通商品')[0].num == 6


def test_instruction_includes_formula_and_guardrails():
    combo = ms.lookup_combination(9)
    text = ms.build_strategy_prompt_instruction(combo, has_spoken_line=True)
    assert '#9' in text
    assert combo.formula in text
    assert '90%' in text
    assert '原片在超市就在超市' in text
    assert '严禁生搬硬套固化模板句' in text
    silent = ms.build_strategy_prompt_instruction(combo, has_spoken_line=False)
    assert '原片人物关系必须保持一致' in silent
    assert '原片在超市就在超市' not in silent
    assert ms.build_strategy_prompt_instruction(None, True) == ''
