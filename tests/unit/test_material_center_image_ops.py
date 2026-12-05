"""Offline unit tests for Material Center specs, white purify, and alpha cutout."""

from __future__ import annotations

import io

from PIL import Image, ImageDraw
import pytest

from app.material_center.image_ops import (
    cutout_white_bg_to_transparent_png,
    purify_white_background,
    rank_reference_slots,
    validate_material_image_bytes,
)
from app.material_center.spec import (
    MATERIAL_MAX_BYTES,
    MaterialSpecError,
    MaterialType,
    material_filename,
)

pytestmark = pytest.mark.unit


def _encode(img: Image.Image, fmt: str = 'PNG') -> bytes:
    buf = io.BytesIO()
    img.save(buf, format=fmt)
    return buf.getvalue()


def _make_bottle_with_inner_white(
    *, bg: tuple[int, int, int] = (255, 255, 255), size: int = 800
) -> Image.Image:
    img = Image.new('RGB', (size, size), bg)
    draw = ImageDraw.Draw(img)
    # Dark outer product body + bright white inner label that must stay intact.
    m = size // 4
    draw.rectangle((m, m, size - m, size - m), fill=(180, 60, 90))
    inner = size // 3
    draw.rectangle(
        (inner, inner, size - inner, size - inner), fill=(255, 255, 255)
    )
    return img


def test_material_filename_uses_qianniu_prefixes() -> None:
    assert material_filename(
        '100000000001', MaterialType.WHITE_BG, ext='jpg'
    ) == ('2_100000000001_white.jpg')
    assert (
        material_filename('100000000001', MaterialType.TRANSPARENT, ext='png')
        == '3_100000000001_transparent.png'
    )
    assert material_filename('100000000001', MaterialType.SCENE, ext='jpg') == (
        '4_100000000001_scene.jpg'
    )
    with pytest.raises(MaterialSpecError):
        material_filename('../bad', MaterialType.WHITE_BG)


def test_purify_white_background_normalizes_off_white_edges_keeps_interior() -> (
    None
):
    src = _make_bottle_with_inner_white(bg=(243, 244, 245), size=800)
    out_bytes, w, h = purify_white_background(
        _encode(src, 'PNG'), output_format='PNG'
    )
    assert (w, h) == (800, 800)
    with Image.open(io.BytesIO(out_bytes)) as out_img:
        out_img.load()
        assert out_img.getpixel((5, 5)) == (255, 255, 255)
        assert out_img.getpixel((790, 790)) == (255, 255, 255)
        # Product rim remains colored, inner label stays white.
        assert out_img.getpixel((210, 400)) == (180, 60, 90)
        assert out_img.getpixel((400, 400)) == (255, 255, 255)


def test_cutout_white_bg_creates_true_rgba_alpha_and_preserves_inner_white() -> (
    None
):
    src = _make_bottle_with_inner_white(bg=(248, 248, 248), size=800)
    out_bytes, w, h = cutout_white_bg_to_transparent_png(_encode(src, 'PNG'))
    assert (w, h) == (800, 800)
    assert len(out_bytes) < MATERIAL_MAX_BYTES
    with Image.open(io.BytesIO(out_bytes)) as out_img:
        out_img.load()
        assert out_img.format == 'PNG'
        assert out_img.mode == 'RGBA'
        assert out_img.getpixel((10, 10))[3] == 0
        assert out_img.getpixel((780, 780))[3] == 0
        # Product rim & inner white label enclosed inside product must stay opaque.
        assert out_img.getpixel((220, 400))[3] == 255
        assert out_img.getpixel((400, 400)) == (255, 255, 255, 255)


def test_validate_material_image_bytes_enforces_type_rules() -> None:
    white_ok = _encode(
        _make_bottle_with_inner_white(bg=(255, 255, 255), size=800), 'JPEG'
    )
    res_w = validate_material_image_bytes(white_ok, MaterialType.WHITE_BG)
    assert res_w.ok is True
    assert res_w.width == 800 and res_w.height == 800

    # Colored background fails white_bg check.
    colored = _encode(Image.new('RGB', (800, 800), (120, 180, 220)), 'JPEG')
    res_bad_w = validate_material_image_bytes(colored, MaterialType.WHITE_BG)
    assert res_bad_w.ok is False
    assert 'background_not_white' in res_bad_w.reasons

    # Opaque image disguised as PNG fails transparent check!
    res_fake_t = validate_material_image_bytes(
        white_ok, MaterialType.TRANSPARENT
    )
    assert res_fake_t.ok is False
    assert 'missing_alpha_channel' in res_fake_t.reasons

    # Real cutout RGBA PNG passes transparent check.
    rgba_bytes, _, _ = cutout_white_bg_to_transparent_png(white_ok)
    res_t = validate_material_image_bytes(rgba_bytes, MaterialType.TRANSPARENT)
    assert res_t.ok is True
    assert res_t.has_alpha is True

    # Scene image accepts 800x800 (1:1) and 750x1000 (3:4), rejects 600x600.
    assert (
        validate_material_image_bytes(
            colored, MaterialType.SCENE, target_aspect='1:1'
        ).ok
        is True
    )
    small = _encode(Image.new('RGB', (600, 600), (200, 200, 200)), 'JPEG')
    res_small = validate_material_image_bytes(
        small, MaterialType.SCENE, target_aspect='1:1'
    )
    assert res_small.ok is False
    assert 'resolution_too_small' in res_small.reasons


def test_rank_reference_slots_prefers_clean_shot_over_dense_text_sheet() -> (
    None
):
    clean = Image.new('RGB', (400, 400), (255, 255, 255))
    ImageDraw.Draw(clean).rectangle((140, 80, 260, 320), fill=(190, 120, 140))

    text_sheet = Image.new('RGB', (400, 400), (255, 255, 255))
    draw = ImageDraw.Draw(text_sheet)
    for y in range(20, 380, 14):
        for x in range(20, 380, 24):
            draw.rectangle((x, y, x + 16, y + 6), fill=(20, 20, 20))

    ranked = rank_reference_slots([
        (1, _encode(text_sheet, 'JPEG')),
        (2, _encode(clean, 'JPEG')),
    ])
    assert ranked[0].slot_index == 2
    assert ranked[0].recommended is True
    assert ranked[1].slot_index == 1
    assert ranked[1].is_text_heavy is True
