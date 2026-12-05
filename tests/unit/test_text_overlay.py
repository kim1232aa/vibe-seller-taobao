"""Tests for the CJK text-overlay post processor (ported from OneMix)."""

from __future__ import annotations

import io

from PIL import Image
import pytest

from app.main_3_4 import text_overlay as to

pytestmark = pytest.mark.unit


def _png(width=800, height=1000, color=(240, 240, 240)) -> bytes:
    buf = io.BytesIO()
    Image.new('RGB', (width, height), color).save(buf, format='PNG')
    return buf.getvalue()


def test_plan_parses_explicit_blocks_and_visual_prompt():
    plan = to.build_text_overlay_plan(
        '电商海报\n标题: 超强吸水\n副标题: 一擦即净\n卖点: 防滑/速干',
        text_mode='overlay',
    )
    assert plan['enabled'] is True
    types = [b['type'] for b in plan['text_blocks']]
    assert types == ['title', 'subtitle', 'tags']
    assert plan['text_blocks'][0]['text'] == '超强吸水'
    assert plan['text_blocks'][2]['text'] == '防滑 / 速干'
    assert '标题:' not in plan['visual_prompt']
    assert '不要生成任何文字' in plan['visual_prompt']


def test_plan_respects_no_text_and_non_poster_prompts():
    assert to.build_text_overlay_plan('不要文字的海报')['enabled'] is False
    assert to.build_text_overlay_plan('一张普通产品图')['enabled'] is False
    forced = to.build_text_overlay_plan('一张普通产品图', text_mode='overlay')
    assert forced['enabled'] is True


def test_auto_copy_never_emits_dangerous_words():
    plan = to.build_text_overlay_plan('海报', text_mode='overlay')
    joined = ' '.join(b['text'] for b in plan['text_blocks'])
    for banned in ('第一', '官方', '100%', '保证', '治愈'):
        assert banned not in joined


@pytest.mark.skipif(to.find_cjk_font() is None, reason='no CJK font installed')
def test_apply_overlay_changes_pixels_and_keeps_dimensions():
    raw = _png()
    out = to.apply_text_overlay(
        raw,
        {'text_blocks': [{'type': 'title', 'text': '超强吸水'}]},
    )
    assert out != raw
    with Image.open(io.BytesIO(out)) as img:
        assert img.size == (800, 1000)
        assert img.format == 'PNG'
        # Bottom panel must be darker than the plain background.
        assert img.convert('RGB').getpixel((400, 990)) != (240, 240, 240)


def test_apply_overlay_noop_for_tiny_or_empty():
    raw = _png(100, 100)
    assert to.apply_text_overlay(raw, {'text_blocks': [{'type': 'title', 'text': 'x'}]}) == raw
    assert to.apply_text_overlay(raw, {'text_blocks': []}) == raw


@pytest.mark.skipif(to.find_cjk_font() is None, reason='no CJK font installed')
def test_overlay_text_on_image_convenience():
    out = to.overlay_text_on_image(
        _png(), title='吸水垫', subtitle='厨房速干', tags=['防滑', '速干']
    )
    with Image.open(io.BytesIO(out)) as img:
        assert img.size == (800, 1000)


@pytest.mark.skipif(to.find_cjk_font() is None, reason='no CJK font installed')
def test_overlay_result_contract_keeps_failed_item_and_metadata():
    raw = _png()
    plan = {'enabled': True, 'text_blocks': [{'type': 'title', 'text': '吸水'}]}
    result = {'data': [{'url': 'https://example.com/a.png'}, {'url': 'bad'}]}

    def loader(url):
        if url == 'bad':
            raise OSError('unreadable')
        return raw

    saved = []

    def saver(data, base_url):
        saved.append((data, base_url))
        return 'https://example.com/overlaid.png'

    out = to.apply_text_overlay_to_result(
        result,
        plan,
        response_format='b64_json',
        base_url='https://example.com',
        image_loader=loader,
        image_saver=saver,
    )
    first, second = out['data']
    assert first['url'] == 'https://example.com/overlaid.png'
    assert first['b64_json']
    assert first['text_overlay']['enabled'] is True
    assert second == {'url': 'bad'}
    assert len(saved) == 1


def test_find_cjk_font_falls_back_to_user_font_dir(tmp_path, monkeypatch):
    """A CJK face installed only under the user's home must still be found."""
    monkeypatch.setattr(to, '_POSIX_FONT_CANDIDATES', ())
    monkeypatch.delenv('WINDIR', raising=False)
    monkeypatch.delenv('SYSTEMROOT', raising=False)
    monkeypatch.delenv('LOCALAPPDATA', raising=False)
    monkeypatch.setattr(to.Path, 'home', classmethod(lambda cls: tmp_path))
    assert to.find_cjk_font() is None

    fonts = tmp_path / 'Library' / 'Fonts'
    fonts.mkdir(parents=True)
    installed = fonts / 'PingFang.ttc'
    installed.write_bytes(b'font')
    assert to.find_cjk_font() == str(installed)


def test_find_cjk_font_scans_linux_user_font_dirs(tmp_path, monkeypatch):
    monkeypatch.setattr(to, '_POSIX_FONT_CANDIDATES', ())
    monkeypatch.delenv('WINDIR', raising=False)
    monkeypatch.delenv('SYSTEMROOT', raising=False)
    monkeypatch.delenv('LOCALAPPDATA', raising=False)
    monkeypatch.setattr(to.Path, 'home', classmethod(lambda cls: tmp_path))
    fonts = tmp_path / '.local' / 'share' / 'fonts'
    fonts.mkdir(parents=True)
    installed = fonts / 'NotoSansCJK-Regular.ttc'
    installed.write_bytes(b'font')
    assert to.find_cjk_font() == str(installed)
