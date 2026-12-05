"""Tests for the 22-slot e-commerce preset library (ported from OneMix)."""

from __future__ import annotations

import pytest

from app.main_3_4 import ecommerce_presets as ep

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def isolate_preset_overrides(tmp_path, monkeypatch):
    monkeypatch.setattr(ep, 'PRESET_PROMPTS_FILE', tmp_path / 'presets.json')


def test_preset_catalog_counts_and_lookup():
    assert len(ep.DEFAULT_PRESET_TEMPLATES) == 23
    assert len(ep.list_presets('main')) == 15
    assert len(ep.list_presets('detail')) == 7
    assert len(ep.list_presets('sku')) == 1
    assert ep.get_preset('main_01')['kind'] == 'main'
    assert ep.get_preset('detail_03')['kind'] == 'detail'
    assert ep.get_preset('nope') is None


def test_render_preset_substitutes_variables_and_strips_leftovers():
    out = ep.render_preset(
        'main_04',
        {'prod_name': '硅藻吸水垫', 'primary_scene': '厨房水槽', 'props_str': '水杯'},
    )
    assert '硅藻吸水垫' in out
    assert '厨房水槽' in out
    assert '水杯' in out
    assert '{' not in out
    assert '}' not in out


def test_render_preset_unknown_slot_raises():
    with pytest.raises(KeyError):
        ep.render_preset('main_99', {})


def test_style_directive_injection_idempotent_and_sku_exempt():
    base = '商业静物摄影，突出主体'
    once = ep.apply_style_to_prompt(base, '现代极简商业风')
    assert '现代极简商业风' in once
    assert '拍摄风格最高优先约束' in once
    twice = ep.apply_style_to_prompt(once, '现代极简商业风')
    assert twice.count('拍摄风格最高优先约束') == 1
    sku = ep.apply_style_to_prompt(base, '现代极简商业风', kind='sku')
    assert '拍摄风格最高优先约束' not in sku


def test_strip_style_directive_removes_block():
    text = f'画面干净 {ep.build_style_directive("生活场景实拍风")}'
    cleaned = ep.strip_style_directive(text)
    assert '拍摄风格最高优先约束' not in cleaned
    assert cleaned.startswith('画面干净')


def test_clean_render_supports_aliases_and_style_scene():
    out = ep.clean_and_render_placeholders(
        '在{primary_scene}拍摄{prod_name}，卖点{selling_str}，风格{style}',
        {'product_name': '吸水垫', 'selling_points': ['速干', '防滑'], 'style': '现代极简商业风'},
    )
    assert '吸水垫' in out
    assert '速干、防滑' in out
    assert '现代极简商业风' in out
    assert '{' not in out


def test_custom_preset_persistence_metadata_and_reset():
    saved = ep.save_preset_prompt(
        'main_01', '自定义模板 {prod_name}', title='新标题', desc='新说明', index=3
    )
    assert saved['is_custom'] is True
    assert saved['title'] == '新标题'
    loaded = ep.get_preset('main_01')
    assert loaded['template'] == '自定义模板 {prod_name}'
    assert loaded['default_template'] != loaded['template']
    assert loaded['desc'] == '新说明'
    # Built-in slots keep their canonical index; custom slots may override it.
    assert loaded['index'] == 1

    ep.save_preset_prompt('main_01', '第二版 {prod_name}')
    reloaded = ep.get_preset('main_01')
    assert reloaded['title'] == '新标题'
    assert reloaded['desc'] == '新说明'

    assert ep.reset_preset_prompt('main_01') == ep.DEFAULT_PRESET_TEMPLATES[0]['template']
    assert ep.get_preset('main_01')['is_custom'] is False


def test_custom_slot_and_batch_metadata():
    ep.save_preset_prompt('custom_01', '自定义卡位 {prod_name}', kind='detail', index=9, title='详情补充')
    assert ep.get_preset('custom_01')['kind'] == 'detail'
    updated = ep.save_preset_prompts_batch([
        {'slot_id': 'custom_01', 'template': '批量修改 {prod_name}', 'title': '批量标题'},
        {'slot_id': '', 'template': 'ignored'},
    ])
    row = next(item for item in updated if item['slot_id'] == 'custom_01')
    assert row['title'] == '批量标题'
    assert row['index'] == 9
    ep.reset_preset_prompt()
    assert ep.get_preset('custom_01') is None
