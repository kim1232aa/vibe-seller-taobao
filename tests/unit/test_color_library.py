"""Tests for the multi-color reference-image queue manager."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.main_3_4.color_library import ColorManager, ColorQueue

pytestmark = pytest.mark.unit


def _make_images(folder: Path, prefix: str, count: int = 2) -> list[str]:
    folder.mkdir(parents=True, exist_ok=True)
    paths = []
    for i in range(count):
        p = folder / f'{prefix}_{i}.jpg'
        p.write_bytes(b'fake')
        paths.append(str(p))
    return paths


def test_round_robin_draw_cycles(tmp_path):
    images = _make_images(tmp_path, 'black', 3)
    queue = ColorQueue('color_black', '黑色', images=images)
    normalized = [p.replace('\\', '/') for p in images]
    first = queue.draw(2)
    second = queue.draw(2)
    assert first == normalized[:2]
    assert second[0] == normalized[2]
    assert second[1] == normalized[0]


def test_match_by_synonym_and_negation(tmp_path):
    manager = ColorManager(tmp_path / 'colors.json')
    manager.add_color_queue('color_pink', '粉色', images=_make_images(tmp_path / 'p', 'pink'))
    manager.add_color_queue('color_white', '白色', images=_make_images(tmp_path / 'w', 'white'))
    manager.add_color_queue('color_green', '绿色', images=_make_images(tmp_path / 'g', 'green'))

    queue, fallback, _ = manager.match_color_queue('这是一款粉色系的商品')
    assert queue.name == '粉色'
    assert fallback is False

    queue, _, _ = manager.match_color_queue('非绿色，整体偏白色')
    assert queue.name == '白色'

    queue, _, _ = manager.match_color_queue('red dress on a table')
    assert queue is not None


def test_fallback_when_color_unknown(tmp_path):
    manager = ColorManager(tmp_path / 'colors.json')
    manager.add_color_queue('color_black', '黑色', images=_make_images(tmp_path / 'b', 'black'))
    queue, fallback, reason = manager.match_color_queue('亮银色金属')
    assert queue is not None
    assert fallback is True
    assert '随机' in reason


def test_draw_reference_images_and_persistence(tmp_path):
    cfg = tmp_path / 'colors.json'
    manager = ColorManager(cfg)
    manager.add_color_queue('color_blue', '蓝色', images=_make_images(tmp_path / 'b', 'blue', 2))
    result = manager.draw_reference_images('蓝色牛仔', count=1)
    assert result['ok'] is True
    assert len(result['images']) == 1
    assert result['color_name'] == '蓝色'
    assert cfg.is_file()

    reloaded = ColorManager(cfg)
    assert reloaded.get_color_queue('color_blue') is not None


def test_empty_library_reports_not_ok(tmp_path):
    manager = ColorManager(tmp_path / 'colors.json')
    result = manager.draw_reference_images('任意')
    assert result['ok'] is False
    assert result['images'] == []


def test_corrupted_config_is_never_overwritten(tmp_path):
    cfg = tmp_path / 'colors.json'
    cfg.write_text('{broken json', encoding='utf-8')
    with pytest.raises(ValueError, match='未覆盖原文件'):
        ColorManager(cfg)
    assert cfg.read_text(encoding='utf-8') == '{broken json'


def test_temporarily_missing_images_stay_in_saved_config(tmp_path):
    cfg = tmp_path / 'colors.json'
    manager = ColorManager(cfg)
    missing = tmp_path / 'nas' / 'offline.jpg'
    manager.add_color_queue('color_blue', '蓝色', images=[str(missing)])
    queue = manager.get_color_queue('color_blue')
    assert queue.to_dict()['images'] == [str(missing).replace('\\', '/')]
    assert queue.to_dict()['count'] == 0
    assert queue.draw() == []
