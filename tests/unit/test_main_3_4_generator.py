"""Offline unit tests for deterministic 3:4 main-image generation."""

from __future__ import annotations

from pathlib import Path
import sys

from PIL import Image, ImageChops, ImageDraw, ImageStat
import pytest

from app.main_3_4 import generator
from app.main_3_4.generator import (
    DEFAULT_BLUR_RADIUS,
    DEFAULT_JPEG_QUALITY,
    FALLBACK_JPEG_QUALITY,
    MAX_MAIN_3_4_SLOTS,
    MAX_OUTPUT_BYTES,
    MIN_SOURCE_SIDE_PX,
    TARGET_ASPECT_RATIO,
    TARGET_HEIGHT,
    TARGET_WIDTH,
    ExtensionMethod,
    GenerationError,
    GenerationFailureReason,
    compose_3_4_canvas,
    generate_item_main_images,
    generate_main_3_4_image,
)

pytestmark = pytest.mark.unit


def _make_flat_product_image(
    path: Path,
    *,
    size: int = 1440,
    top_bg: tuple[int, int, int] = (255, 255, 255),
    bottom_bg: tuple[int, int, int] | None = None,
    center_color: tuple[int, int, int] = (30, 110, 200),
    label: str = '3x PACK AAA',
) -> Path:
    img = Image.new('RGB', (size, size), top_bg)
    draw = ImageDraw.Draw(img)
    if bottom_bg is not None and bottom_bg != top_bg:
        half = size // 2
        draw.rectangle([0, half, size, size], fill=bottom_bg)
    margin = max(24, size // 6)
    draw.rectangle(
        [margin, margin, size - margin, size - margin],
        fill=center_color,
    )
    badge_top = margin + max(8, size // 18)
    badge_bot = badge_top + max(16, size // 12)
    draw.rectangle(
        [margin + 12, badge_top, size - margin - 12, badge_bot],
        fill=(220, 40, 40),
    )
    draw.text(
        (margin + 20, badge_top + 4),
        label,
        fill=(255, 255, 255),
    )
    img.save(path, format='PNG')
    return path


def _make_busy_scene_image(
    path: Path,
    *,
    size: int = 1440,
    center_color: tuple[int, int, int] = (185, 55, 70),
) -> Path:
    img = Image.new('RGB', (size, size), (45, 55, 70))
    draw = ImageDraw.Draw(img)
    stripe_w = max(8, size // 45)
    for x in range(0, size, stripe_w * 2):
        draw.rectangle([x, 0, x + stripe_w - 1, size], fill=(225, 195, 130))
    margin = max(24, size // 5)
    draw.rectangle(
        [margin, margin, size - margin, size - margin],
        fill=center_color,
    )
    draw.text((margin + 24, margin + 24), 'SCENE 3x', fill=(255, 255, 255))
    img.save(path, format='PNG')
    return path


def _make_noisy_image(path: Path, *, size: int = 1440) -> Path:
    # Deterministic high-entropy pattern so JPEG compression is heavy.
    img = Image.effect_noise((size, size), 120.0).convert('RGB')
    draw = ImageDraw.Draw(img)
    for idx in range(0, size, 17):
        color = ((idx * 37) % 255, (idx * 73) % 255, (idx * 109) % 255)
        draw.line([(0, idx), (size, size - idx - 1)], fill=color, width=3)
    img.save(path, format='PNG')
    return path


def test_flat_background_selects_gradient_and_extends_seamlessly(
    tmp_path: Path,
):
    src = _make_flat_product_image(
        tmp_path / 'flat.png',
        size=1440,
        top_bg=(250, 250, 250),
        bottom_bg=(232, 232, 232),
    )
    dl_root = tmp_path / 'downloads'

    res = generate_main_3_4_image(
        src,
        '100000000001',
        1,
        store_slug='acme-shop',
        downloads_root=dl_root,
    )

    assert res.method is ExtensionMethod.FLAT_GRADIENT
    assert res.edge_analysis.method is ExtensionMethod.FLAT_GRADIENT
    assert (
        res.edge_analysis.edge_variance <= res.edge_analysis.variance_threshold
    )
    assert 'flat_gradient' in res.choice_reason
    assert res.model_used is None
    assert res.output_path == dl_root / 'acme-shop' / '1_100000000001_1.jpg'
    assert res.output_path.is_file()

    with Image.open(res.output_path) as out_img:
        out_rgb = out_img.convert('RGB')
        # Seam rows adjacent to placed rectangle closely match edge means.
        top_seam = out_rgb.getpixel((720, 239))
        bot_seam = out_rgb.getpixel((720, 1680))
        assert all(abs(top_seam[c] - 250) <= 2 for c in range(3))
        assert all(abs(bot_seam[c] - 232) <= 2 for c in range(3))


def test_busy_edge_selects_blurred_cover_with_gaussian_blur(tmp_path: Path):
    src = _make_busy_scene_image(tmp_path / 'busy.png', size=1440)
    dl_root = tmp_path / 'downloads'

    res = generate_main_3_4_image(
        src,
        '100000000001',
        1,
        store_slug='acme-shop',
        downloads_root=dl_root,
    )

    assert res.method is ExtensionMethod.BLURRED_COVER
    assert res.edge_analysis.method is ExtensionMethod.BLURRED_COVER
    assert (
        res.edge_analysis.edge_variance > res.edge_analysis.variance_threshold
    )
    assert 'blurred_cover' in res.choice_reason
    assert f'{DEFAULT_BLUR_RADIUS:g}' in res.choice_reason

    with Image.open(src) as raw_im:
        raw_top_var = (
            sum(ImageStat.Stat(raw_im.crop((0, 0, 1440, 16))).var) / 3.0
        )
    with Image.open(res.output_path) as out_im:
        blurred_band_var = (
            sum(ImageStat.Stat(out_im.crop((0, 0, 1440, 200))).var) / 3.0
        )
    assert blurred_band_var < raw_top_var * 0.25


@pytest.mark.parametrize('src_size', [200, 800, 1440])
def test_output_decodes_to_exact_1440x1920_and_ratio_0_75(
    tmp_path: Path, src_size: int
):
    src = _make_flat_product_image(
        tmp_path / f'src_{src_size}.png',
        size=src_size,
    )
    res = generate_main_3_4_image(
        src,
        'widget-006',
        1,
        store_slug='acme-shop',
        downloads_root=tmp_path / 'downloads',
    )

    assert (res.width, res.height) == (TARGET_WIDTH, TARGET_HEIGHT)
    assert res.aspect_ratio == pytest.approx(TARGET_ASPECT_RATIO)
    with Image.open(res.output_path) as decoded:
        decoded.load()
        assert decoded.format == 'JPEG'
        assert decoded.size == (1440, 1920)
        assert decoded.width / decoded.height == pytest.approx(0.75)


@pytest.mark.parametrize(
    ('kind', 'expected_method', 'src_size'),
    [
        ('flat', ExtensionMethod.FLAT_GRADIENT, 1440),
        ('flat', ExtensionMethod.FLAT_GRADIENT, 800),
        ('busy', ExtensionMethod.BLURRED_COVER, 1440),
    ],
)
def test_no_redraw_placed_rectangle_matches_scaled_source(
    tmp_path: Path,
    kind: str,
    expected_method: ExtensionMethod,
    src_size: int,
):
    src_path = tmp_path / f'{kind}_{src_size}.png'
    if kind == 'flat':
        _make_flat_product_image(src_path, size=src_size)
    else:
        _make_busy_scene_image(src_path, size=src_size)

    with Image.open(src_path) as im:
        src_rgb = im.convert('RGB')
        canvas, analysis, placed_box, scaled = compose_3_4_canvas(src_rgb)
        assert analysis.method is expected_method
        assert placed_box == (0, 240, 1440, 1680)
        # Pre-encode canvas crop is bit-identical to the scaled source.
        assert canvas.crop(placed_box).tobytes() == scaled.tobytes()

        res = generate_main_3_4_image(
            src_path,
            'widget-006',
            1,
            store_slug='acme-shop',
            downloads_root=tmp_path / 'downloads',
        )
        assert res.placed_box == placed_box

        # Saved JPEG crop matches JPEG-encoded scaled source byte-for-byte
        # because placed_box lies on exact 16x16 JPEG MCU boundaries.
        ref_path = tmp_path / 'ref_scaled.jpg'
        scaled.save(
            ref_path,
            format='JPEG',
            quality=res.jpeg_quality,
            subsampling=0,
            optimize=True,
        )
        with (
            Image.open(res.output_path) as out_im,
            Image.open(ref_path) as ref_im,
        ):
            out_crop = out_im.convert('RGB').crop(placed_box)
            ref_rgb = ref_im.convert('RGB')
            assert out_crop.tobytes() == ref_rgb.tobytes()

            diff = ImageChops.difference(out_crop, scaled)
            mean_abs = sum(ImageStat.Stat(diff).mean) / 3.0
            assert mean_abs < 1.0


def test_per_item_ordering_and_max_5_from_6_sources(tmp_path: Path):
    colors = [
        (220, 40, 40),
        (40, 190, 40),
        (40, 70, 220),
        (220, 180, 30),
        (170, 50, 200),
        (30, 190, 190),
    ]
    sources = [
        _make_flat_product_image(
            tmp_path / f'src_{idx}.png',
            size=800,
            center_color=color,
            label=f'ITEM-{idx}',
        )
        for idx, color in enumerate(colors, start=1)
    ]
    dl_root = tmp_path / 'downloads'

    batch = generate_item_main_images(
        'acme-shop',
        '100000000001',
        sources,
        downloads_root=dl_root,
    )

    assert batch.generated_count == MAX_MAIN_3_4_SLOTS == 5
    assert batch.source_count == 6
    assert len(batch.outputs) == 5
    assert not (dl_root / 'acme-shop' / '1_100000000001_6.jpg').exists()

    for idx, out in enumerate(batch.outputs, start=1):
        assert out.slot_index == idx
        assert out.filename == f'1_100000000001_{idx}.jpg'
        assert out.source_path == sources[idx - 1]
        assert out.output_path == dl_root / 'acme-shop' / out.filename
        with Image.open(out.output_path) as decoded:
            assert decoded.size == (1440, 1920)
            center_rgb = decoded.convert('RGB').getpixel((720, 960))
            expected = colors[idx - 1]
            assert all(abs(center_rgb[c] - expected[c]) <= 6 for c in range(3))

    # Fewer than 5 available -> generates exact count, never pads to 5.
    sub_batch = generate_item_main_images(
        'acme-shop',
        'widget-007',
        sources[:3],
        downloads_root=dl_root,
    )
    assert sub_batch.generated_count == 3
    assert [o.filename for o in sub_batch.outputs] == [
        '1_widget-007_1.jpg',
        '1_widget-007_2.jpg',
        '1_widget-007_3.jpg',
    ]


def test_refuses_rather_than_duplicate_when_sources_insufficient(
    tmp_path: Path,
):
    one_src = [_make_flat_product_image(tmp_path / 'only_one.png', size=800)]
    dl_root = tmp_path / 'downloads'

    with pytest.raises(GenerationError) as exc_info:
        generate_item_main_images(
            'acme-shop',
            '100000000001',
            one_src,
            requested_count=5,
            downloads_root=dl_root,
        )
    assert (
        exc_info.value.reason
        is GenerationFailureReason.INSUFFICIENT_SOURCE_IMAGES
    )
    assert not (dl_root / 'acme-shop').exists()

    with pytest.raises(GenerationError) as empty_exc:
        generate_item_main_images(
            'acme-shop',
            '100000000001',
            [],
            downloads_root=dl_root,
        )
    assert (
        empty_exc.value.reason
        is GenerationFailureReason.INSUFFICIENT_SOURCE_IMAGES
    )

    six_srcs = [
        _make_flat_product_image(tmp_path / f's_{idx}.png', size=400)
        for idx in range(6)
    ]
    with pytest.raises(GenerationError) as cap_exc:
        generate_item_main_images(
            'acme-shop',
            '100000000001',
            six_srcs,
            requested_count=6,
            downloads_root=dl_root,
        )
    assert (
        cap_exc.value.reason
        is GenerationFailureReason.REQUESTED_COUNT_EXCEEDS_MAX
    )


def test_tiny_and_invalid_sources_rejected_with_typed_reason(tmp_path: Path):
    dl_root = tmp_path / 'downloads'
    tiny = _make_flat_product_image(
        tmp_path / 'tiny.png', size=MIN_SOURCE_SIDE_PX - 1
    )

    with pytest.raises(GenerationError) as tiny_exc:
        generate_main_3_4_image(
            tiny,
            '100000000001',
            1,
            store_slug='acme-shop',
            downloads_root=dl_root,
        )
    assert tiny_exc.value.reason is GenerationFailureReason.SOURCE_TOO_SMALL
    assert tiny_exc.value.width == 199
    assert tiny_exc.value.height == 199
    assert not (dl_root / 'acme-shop').exists()

    wide_path = tmp_path / 'wide.png'
    Image.new('RGB', (1200, 800), (255, 255, 255)).save(wide_path, format='PNG')
    with pytest.raises(GenerationError) as ratio_exc:
        generate_main_3_4_image(
            wide_path,
            '100000000001',
            1,
            store_slug='acme-shop',
            downloads_root=dl_root,
        )
    assert ratio_exc.value.reason is GenerationFailureReason.SOURCE_NOT_SQUARE

    bad_path = tmp_path / 'corrupt.png'
    bad_path.write_bytes(b'not-an-image')
    with pytest.raises(GenerationError) as bad_exc:
        generate_main_3_4_image(
            bad_path,
            '100000000001',
            1,
            store_slug='acme-shop',
            downloads_root=dl_root,
        )
    assert bad_exc.value.reason is GenerationFailureReason.SOURCE_UNDECODABLE

    with pytest.raises(GenerationError) as miss_exc:
        generate_main_3_4_image(
            tmp_path / 'missing.png',
            '100000000001',
            1,
            store_slug='acme-shop',
            downloads_root=dl_root,
        )
    assert miss_exc.value.reason is GenerationFailureReason.SOURCE_NOT_FOUND

    # Atomic batch: if slot 2 is tiny, slot 1 is not left behind on disk.
    good = _make_flat_product_image(tmp_path / 'good.png', size=800)
    with pytest.raises(GenerationError) as batch_exc:
        generate_item_main_images(
            'acme-shop',
            '100000000001',
            [good, tiny],
            downloads_root=dl_root,
        )
    assert batch_exc.value.reason is GenerationFailureReason.SOURCE_TOO_SMALL
    assert not (dl_root / 'acme-shop' / '1_100000000001_1.jpg').exists()


def test_file_size_limit_downshifts_once_then_fails_without_looping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    assert MAX_OUTPUT_BYTES == 20 * 1024 * 1024

    noisy = _make_noisy_image(tmp_path / 'noisy.png', size=1440)
    dl_root = tmp_path / 'downloads'

    # Baseline encode sizes at initial and fallback quality.
    with Image.open(noisy) as im:
        canvas, _, _, _ = compose_3_4_canvas(im.convert('RGB'))
    q_high_bytes = generator._encode_jpeg_bytes(
        canvas, quality=DEFAULT_JPEG_QUALITY, subsampling=0
    )
    q_low_bytes = generator._encode_jpeg_bytes(
        canvas, quality=FALLBACK_JPEG_QUALITY, subsampling=2
    )
    assert len(q_low_bytes) < len(q_high_bytes)

    encode_calls: list[int] = []
    real_encode = generator._encode_jpeg_bytes

    def _spy_encode(img, *, quality: int, subsampling: int) -> bytes:
        encode_calls.append(quality)
        return real_encode(img, quality=quality, subsampling=subsampling)

    monkeypatch.setattr(generator, '_encode_jpeg_bytes', _spy_encode)

    # Ceiling between q75 and q95 triggers exactly one downshift and succeeds.
    mid_limit = (len(q_low_bytes) + len(q_high_bytes)) // 2
    res = generate_main_3_4_image(
        noisy,
        '100000000001',
        1,
        store_slug='acme-shop',
        downloads_root=dl_root,
        max_bytes=mid_limit,
    )
    assert res.quality_downshifted is True
    assert res.encode_attempts == 2
    assert res.jpeg_quality == FALLBACK_JPEG_QUALITY
    assert res.size_bytes <= mid_limit
    assert encode_calls == [DEFAULT_JPEG_QUALITY, FALLBACK_JPEG_QUALITY]

    # Ceiling below q75 fails explicitly after one downshift (never loops).
    encode_calls.clear()
    too_small_limit = len(q_low_bytes) - 1
    with pytest.raises(GenerationError) as size_exc:
        generate_main_3_4_image(
            noisy,
            '100000000001',
            2,
            store_slug='acme-shop',
            downloads_root=dl_root,
            max_bytes=too_small_limit,
        )
    assert size_exc.value.reason is GenerationFailureReason.OUTPUT_TOO_LARGE
    assert encode_calls == [DEFAULT_JPEG_QUALITY, FALLBACK_JPEG_QUALITY]
    assert not (dl_root / 'acme-shop' / '1_100000000001_2.jpg').exists()


def test_store_download_dir_and_repo_guard_and_pillow_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    src = _make_flat_product_image(tmp_path / 'src.png', size=400)
    monkeypatch.setattr(generator, 'DOWNLOADS_DIR', tmp_path / 'vibe_downloads')

    res = generate_main_3_4_image(
        src,
        'widget-006',
        1,
        store_slug='acme-shop',
    )
    assert (
        res.output_path
        == tmp_path / 'vibe_downloads' / 'acme-shop' / '1_widget-006_1.jpg'
    )
    assert res.output_path.is_file()

    repo_target = Path(__file__).resolve().parents[2] / 'app' / 'main_3_4'
    with pytest.raises(GenerationError) as repo_exc:
        generate_main_3_4_image(
            src,
            'widget-006',
            1,
            output_dir=repo_target,
        )
    assert (
        repo_exc.value.reason is GenerationFailureReason.OUTPUT_DIR_INSIDE_REPO
    )

    with pytest.raises(GenerationError) as slug_exc:
        generate_main_3_4_image(src, 'widget-006', 1, store_slug='../escape')
    assert slug_exc.value.reason is GenerationFailureReason.INVALID_REQUEST

    with pytest.raises(GenerationError) as item_exc:
        generate_main_3_4_image(src, '../evil', 1, store_slug='acme-shop')
    assert item_exc.value.reason is GenerationFailureReason.INVALID_REQUEST

    monkeypatch.setitem(sys.modules, 'PIL', None)
    monkeypatch.setitem(sys.modules, 'PIL.Image', None)
    with pytest.raises(GenerationError) as pil_exc:
        generate_main_3_4_image(src, 'widget-006', 1, store_slug='acme-shop')
    assert pil_exc.value.reason is GenerationFailureReason.PILLOW_UNAVAILABLE
