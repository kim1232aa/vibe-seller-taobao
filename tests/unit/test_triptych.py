"""Tests for 27:16 triptych slicing and white-border trimming."""

from __future__ import annotations

import io

import numpy as np
from PIL import Image
import pytest

from app.main_3_4 import triptych as tp

pytestmark = pytest.mark.unit


def _triptych(width=2700, height=1600, border=10, seam=8) -> Image.Image:
    arr = np.zeros((height, width, 3), dtype=np.uint8)
    arr[:, :] = 255  # white background/border
    third = width // 3
    colors = [(200, 30, 30), (30, 180, 60), (30, 60, 200)]
    for i, color in enumerate(colors):
        x0 = i * third + border + seam
        x1 = (i + 1) * third - border - seam
        arr[border : height - border, x0:x1] = color
    return Image.fromarray(arr, 'RGB')


def test_trim_white_borders_exact():
    img = _triptych(width=300, height=200, border=10, seam=0)
    trimmed, (left, right, top, bottom) = tp.trim_white_borders(
        img, max_trim_pct=0.1, max_trim_px=20
    )
    assert (left, right, top, bottom) == (10, 10, 10, 10)
    assert trimmed.size == (280, 180)


def test_split_returns_three_panels_with_original_colors():
    crops = tp.split_triptych_image(_triptych())
    assert len(crops) == 3
    expected = [(200, 30, 30), (30, 180, 60), (30, 60, 200)]
    for crop, color in zip(crops, expected):
        assert crop.width > 500
        assert crop.height > 1000
        arr = np.array(crop.convert('RGB'))
        center = arr[arr.shape[0] // 2, arr.shape[1] // 2]
        assert np.allclose(center, color, atol=5)


def test_split_triptych_writes_files_and_panorama(tmp_path):
    buf = io.BytesIO()
    _triptych().save(buf, format='PNG')
    result = tp.split_triptych(
        buf.getvalue(), 'demo', tmp_path / 'out', panorama_dir=tmp_path / 'pano'
    )
    assert len(result['split_paths']) == 3
    for path in result['split_paths']:
        assert (tmp_path / 'out').joinpath(path.split('/')[-1]).is_file()
    assert result['panorama_path'] is not None
    assert (tmp_path / 'pano').is_dir()


def test_find_seam_range_without_seam_returns_center():
    means = np.full(300, 100.0)
    assert tp.find_seam_range(means, 150) == (150, 150)


def test_split_rejects_unsafe_stem_and_never_overwrites(tmp_path):
    buf = io.BytesIO()
    _triptych().save(buf, format='PNG')
    with pytest.raises(ValueError):
        tp.split_triptych(buf.getvalue(), '../escape', tmp_path / 'out')

    tp.split_triptych(buf.getvalue(), 'demo', tmp_path / 'out')
    with pytest.raises(FileExistsError):
        tp.split_triptych(buf.getvalue(), 'demo', tmp_path / 'out')
