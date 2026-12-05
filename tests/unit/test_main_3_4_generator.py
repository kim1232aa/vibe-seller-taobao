"""Offline unit tests for main-image filenames, writes, and AI scaling."""

from __future__ import annotations

import io
from pathlib import Path

from PIL import Image, ImageDraw, ImageOps
import pytest

from app.main_3_4 import ai_image_ops, generator, qianniu_spec, review
from app.main_3_4.ai_generator_prompts import (
    AIGenerationError,
    AIGenerationFailureReason,
)
from app.main_3_4.generator import (
    DEFAULT_JPEG_QUALITY,
    FALLBACK_JPEG_QUALITY,
    MAX_OUTPUT_BYTES,
    MIN_SOURCE_SIDE_PX,
    MIN_TARGET_1_1_SIZE,
    MIN_TARGET_HEIGHT,
    MIN_TARGET_WIDTH,
    TARGET_1_1_SIZE,
    TARGET_HEIGHT,
    TARGET_WIDTH,
    GenerationError,
    GenerationFailureReason,
    candidate_filename,
    resolve_store_download_dir,
)
from app.main_3_4.qianniu_spec import (
    ALL_SUCAI_ROUTE_SPEC,
    MIN_ACCEPTABLE_1_1_SIZE,
    MIN_ACCEPTABLE_3_4_HEIGHT,
    MIN_ACCEPTABLE_3_4_WIDTH,
    MODAL_MIN_SIDE_PX,
    VERIFIED_RECOMMENDED_1_1_SIZE,
    VERIFIED_RECOMMENDED_3_4_HEIGHT,
    VERIFIED_RECOMMENDED_3_4_WIDTH,
    candidate_filename as qianniu_candidate_filename,
)
from app.main_3_4.slot_utils import probe_existing_candidate
from app.taobao_publish.models import DEFAULT_ASPECT_TOLERANCE

pytestmark = pytest.mark.unit
_REPO_ROOT = Path(__file__).resolve().parents[2]


def _png_bytes(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    return buf.getvalue()


def test_candidate_filename_uses_main_prefix_and_normalizes_extension():
    assert candidate_filename('widget-006') == '1_widget-006_1.jpg'
    assert (
        candidate_filename(' widget-006 ', 5, ext='.JPG')
        == '1_widget-006_5.jpg'
    )


@pytest.mark.parametrize(
    ('aspect', 'filename'),
    [
        ('3:4', '1_widget-006_2.jpg'),
        ('1:1', '1_widget-006_2_1x1.jpg'),
    ],
)
def test_qianniu_candidate_filename_distinguishes_aspects(aspect, filename):
    assert (
        qianniu_candidate_filename('widget-006', 2, target_aspect=aspect)
        == filename
    )


@pytest.mark.parametrize(
    ('item_id', 'slot'),
    [
        ('', 1),
        ('   ', 1),
        ('../escape', 1),
        (r'..\escape', 1),
        ('nested/escape', 1),
        (r'nested\escape', 1),
        ('widget-006', 0),
        ('widget-006', 6),
    ],
)
def test_candidate_filename_rejects_invalid_item_or_slot(item_id, slot):
    with pytest.raises(GenerationError) as exc:
        candidate_filename(item_id, slot)
    assert exc.value.reason is GenerationFailureReason.INVALID_REQUEST


def test_write_bytes_atomic_publishes_only_complete_file(tmp_path, monkeypatch):
    target = tmp_path / 'out' / '1_widget-006_1.jpg'
    data = b'complete candidate bytes'
    link = generator.os.link
    staged_paths: list[Path] = []

    def _check_staged_write(staged, destination):
        staged_paths.append(staged)
        assert destination == target
        assert not target.exists()
        assert staged != target
        assert staged.parent == target.parent
        assert staged.read_bytes() == data
        return link(staged, destination)

    monkeypatch.setattr(generator.os, 'link', _check_staged_write)

    assert generator._write_bytes_atomic(target, data) == target
    assert target.read_bytes() == data
    assert len(staged_paths) == 1
    assert not staged_paths[0].exists()


def test_write_bytes_atomic_preserves_existing_candidate(tmp_path):
    target = tmp_path / '1_widget-006_1.jpg'
    target.write_bytes(b'original')

    versioned_path = generator._write_bytes_atomic(target, b'new candidate')

    assert versioned_path != target
    assert versioned_path.parent.parent == tmp_path
    assert versioned_path.name == target.name
    assert versioned_path.read_bytes() == b'new candidate'
    assert target.read_bytes() == b'original'
    assert not list(tmp_path.rglob('*.tmp'))


def test_resolve_store_download_dir_uses_default_root_and_create_flag(
    tmp_path,
    monkeypatch,
):
    downloads = tmp_path / 'downloads'
    monkeypatch.setattr(generator, 'DOWNLOADS_DIR', downloads)
    expected = downloads / 'acme-shop'

    assert resolve_store_download_dir('acme-shop', create=False) == expected
    assert not expected.exists()
    assert resolve_store_download_dir('acme-shop') == expected
    assert expected.is_dir()


def test_resolve_store_download_dir_rejects_repo_paths():
    with pytest.raises(GenerationError) as exc:
        resolve_store_download_dir(
            'acme-shop', downloads_root=_REPO_ROOT / 'app', create=False
        )
    assert exc.value.reason is GenerationFailureReason.OUTPUT_DIR_INSIDE_REPO


@pytest.mark.parametrize('slug', ['../escape', r'..\escape', 'Acme_Shop', ''])
def test_resolve_store_download_dir_rejects_invalid_slugs(tmp_path, slug):
    downloads = tmp_path / 'downloads'
    with pytest.raises(GenerationError) as exc:
        resolve_store_download_dir(slug, downloads_root=downloads)
    assert exc.value.reason is GenerationFailureReason.INVALID_REQUEST
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize('size', [(199, 200), (200, 199)])
def test_source_validation_rejects_either_side_below_minimum(size):
    assert MIN_SOURCE_SIDE_PX == MODAL_MIN_SIDE_PX == 200
    with pytest.raises(AIGenerationError) as exc:
        ai_image_ops._decode_and_validate_source(
            _png_bytes(Image.new('RGB', size)), slot_index=2
        )
    assert (
        exc.value.reason.value == GenerationFailureReason.SOURCE_TOO_SMALL.value
    )
    assert (exc.value.width, exc.value.height) == size
    assert exc.value.slot_index == 2


def test_source_validation_accepts_exact_minimum_size():
    size = (200, 200)
    source = _png_bytes(Image.new('RGB', size))

    assert (
        ai_image_ops._decode_and_validate_source(source, slot_index=1).size
        == size
    )


@pytest.mark.parametrize(
    ('aspect', 'raw_size', 'output_size', 'ratio'),
    [
        ('3:4', (1086, 1448), (1086, 1448), 0.75),
        ('3:4', (1440, 1920), (1440, 1920), 0.75),
        ('3:4', (1728, 2304), (1440, 1920), 0.75),
        ('1:1', (1000, 1000), (1000, 1000), 1.0),
        ('1:1', (1440, 1440), (1440, 1440), 1.0),
        ('1:1', (2048, 2048), (1440, 1440), 1.0),
    ],
)
def test_finalize_ai_output_scales_without_cropping(
    tmp_path,
    monkeypatch,
    aspect,
    raw_size,
    output_size,
    ratio,
):
    def _reject_fit(*_args, **_kwargs):
        pytest.fail('AI output must be resized without ImageOps.fit')

    monkeypatch.setattr(ImageOps, 'fit', _reject_fit)
    width, height = raw_size
    ai_rgb = Image.new('RGB', raw_size, (32, 64, 100))
    draw = ImageDraw.Draw(ai_rgb)
    draw.rectangle((0, 0, width // 2, height // 5), fill=(220, 50, 80))
    draw.rectangle((width // 4, height // 2, width, height), fill=(60, 50, 160))
    output_path = tmp_path / 'candidate.jpg'

    path, raw_w, raw_h, size_bytes, *_, out_w, out_h = (
        ai_image_ops._finalize_ai_output_sync(
            _png_bytes(ai_rgb),
            target_aspect=aspect,
            output_path=output_path,
            slot_index=1,
            max_bytes=MAX_OUTPUT_BYTES,
            aspect_tolerance=DEFAULT_ASPECT_TOLERANCE,
        )
    )

    assert path == output_path
    assert (raw_w, raw_h) == raw_size
    assert (out_w, out_h) == output_size
    expected_canvas = (
        ai_rgb
        if raw_size == output_size
        else ai_rgb.resize(output_size, Image.Resampling.LANCZOS)
    )
    expected = io.BytesIO()
    expected_canvas.save(
        expected,
        format='JPEG',
        quality=DEFAULT_JPEG_QUALITY,
        subsampling=0,
        optimize=True,
    )
    actual = path.read_bytes()
    assert len(actual) == size_bytes
    assert actual == expected.getvalue()
    with Image.open(path) as saved:
        assert saved.format == 'JPEG'
        assert saved.size == output_size
        assert saved.width / saved.height == ratio


def test_dimension_constants_separate_live_recommended_from_min_floor():
    assert (
        VERIFIED_RECOMMENDED_3_4_WIDTH,
        VERIFIED_RECOMMENDED_3_4_HEIGHT,
    ) == (1440, 1920)
    assert VERIFIED_RECOMMENDED_1_1_SIZE == 1440
    assert (TARGET_WIDTH, TARGET_HEIGHT, TARGET_1_1_SIZE) == (1440, 1920, 1440)
    assert (
        MIN_ACCEPTABLE_3_4_WIDTH,
        MIN_ACCEPTABLE_3_4_HEIGHT,
        MIN_ACCEPTABLE_1_1_SIZE,
    ) == (750, 1000, 750)
    assert (MIN_TARGET_WIDTH, MIN_TARGET_HEIGHT, MIN_TARGET_1_1_SIZE) == (
        750,
        1000,
        750,
    )
    assert (review.MIN_WIDTH, review.MIN_HEIGHT) == (750, 1000)
    assert (
        ALL_SUCAI_ROUTE_SPEC.recommended_width,
        ALL_SUCAI_ROUTE_SPEC.recommended_height,
        ALL_SUCAI_ROUTE_SPEC.recommended_1_1_size,
        ALL_SUCAI_ROUTE_SPEC.min_width,
        ALL_SUCAI_ROUTE_SPEC.min_height,
    ) == (1440, 1920, 1440, 750, 1000)
    assert qianniu_spec.RECOMMENDED_1_1_SIZE == 800


def test_hd_output_is_not_resampled_when_already_target_dimensions(
    tmp_path, monkeypatch
):
    def _reject_resize(*_args, **_kwargs):
        pytest.fail('1440x1920 HD output must not be downsampled or resized')

    monkeypatch.setattr(Image.Image, 'resize', _reject_resize)
    hd_img = Image.new('RGB', (1440, 1920), (45, 95, 165))
    ImageDraw.Draw(hd_img).rectangle((300, 400, 1140, 1520), fill=(210, 80, 60))
    out = tmp_path / '1_widget-006_1_ai.jpg'

    path, raw_w, raw_h, *_ = ai_image_ops._finalize_ai_output_sync(
        _png_bytes(hd_img),
        target_aspect='3:4',
        output_path=out,
        slot_index=1,
        max_bytes=MAX_OUTPUT_BYTES,
        aspect_tolerance=DEFAULT_ASPECT_TOLERANCE,
    )
    assert (raw_w, raw_h) == (1440, 1920)
    with Image.open(path) as saved:
        assert saved.size == (1440, 1920)


def test_finalize_ai_output_downshifts_quality_when_exceeding_20mb(
    tmp_path, monkeypatch
):
    hd_img = Image.new('RGB', (1440, 1920), (60, 120, 180))
    ImageDraw.Draw(hd_img).rectangle((200, 300, 1200, 1600), fill=(220, 90, 50))
    valid_jpeg_buf = io.BytesIO()
    hd_img.save(valid_jpeg_buf, format='JPEG', quality=FALLBACK_JPEG_QUALITY)
    valid_jpeg = valid_jpeg_buf.getvalue()

    calls: list[tuple[int, int]] = []

    def _fake_encode(canvas, *, quality: int, subsampling: int) -> bytes:
        calls.append((quality, subsampling))
        if quality == DEFAULT_JPEG_QUALITY:
            return b'x' * (MAX_OUTPUT_BYTES + 1024)
        return valid_jpeg

    monkeypatch.setattr(ai_image_ops, '_encode_jpeg_bytes', _fake_encode)
    out = tmp_path / '1_widget-006_1_ai.jpg'

    path, raw_w, raw_h, size_bytes, q_used, downshifted, attempts, out_w, out_h = (
        ai_image_ops._finalize_ai_output_sync(
            _png_bytes(hd_img),
            target_aspect='3:4',
            output_path=out,
            slot_index=1,
            max_bytes=MAX_OUTPUT_BYTES,
            aspect_tolerance=DEFAULT_ASPECT_TOLERANCE,
        )
    )
    assert calls == [(DEFAULT_JPEG_QUALITY, 0), (FALLBACK_JPEG_QUALITY, 2)]
    assert (raw_w, raw_h) == (1440, 1920)
    assert (out_w, out_h) == (1440, 1920)
    assert size_bytes == len(valid_jpeg) <= MAX_OUTPUT_BYTES
    assert q_used == FALLBACK_JPEG_QUALITY
    assert downshifted is True
    assert attempts == 2
    assert path.read_bytes() == valid_jpeg


def test_probe_existing_candidate_accepts_legacy_and_hd_rejects_invalid(
    tmp_path,
):
    def _write_jpg(name: str, size: tuple[int, int]) -> Path:
        p = tmp_path / name
        Image.new('RGB', size, (80, 130, 180)).save(p, format='JPEG')
        return p

    legacy_3_4 = _write_jpg('legacy_750x1000.jpg', (750, 1000))
    hd_3_4 = _write_jpg('hd_1440x1920.jpg', (1440, 1920))
    extra_hd_3_4 = _write_jpg('hd_1728x2304.jpg', (1728, 2304))
    legacy_1_1 = _write_jpg('legacy_800x800.jpg', (800, 800))
    min_1_1 = _write_jpg('min_750x750.jpg', (750, 750))
    hd_1_1 = _write_jpg('hd_1440x1440.jpg', (1440, 1440))

    assert probe_existing_candidate(
        legacy_3_4, output_root=tmp_path, target_aspect='3:4'
    ) == (750, 1000, legacy_3_4.stat().st_size)
    assert probe_existing_candidate(
        hd_3_4, output_root=tmp_path, target_aspect='3:4'
    ) == (1440, 1920, hd_3_4.stat().st_size)
    assert probe_existing_candidate(
        extra_hd_3_4, output_root=tmp_path, target_aspect='3:4'
    ) == (1728, 2304, extra_hd_3_4.stat().st_size)
    assert probe_existing_candidate(
        legacy_1_1, output_root=tmp_path, target_aspect='1:1'
    ) == (800, 800, legacy_1_1.stat().st_size)
    assert probe_existing_candidate(
        min_1_1, output_root=tmp_path, target_aspect='1:1'
    ) == (750, 750, min_1_1.stat().st_size)
    assert probe_existing_candidate(
        hd_1_1, output_root=tmp_path, target_aspect='1:1'
    ) == (1440, 1440, hd_1_1.stat().st_size)

    # Below platform minimum floor -> rejected
    assert (
        probe_existing_candidate(
            _write_jpg('too_small_34.jpg', (749, 1000)),
            output_root=tmp_path,
            target_aspect='3:4',
        )
        is None
    )
    assert (
        probe_existing_candidate(
            _write_jpg('too_small_600.jpg', (600, 800)),
            output_root=tmp_path,
            target_aspect='3:4',
        )
        is None
    )
    assert (
        probe_existing_candidate(
            _write_jpg('too_small_11.jpg', (749, 749)),
            output_root=tmp_path,
            target_aspect='1:1',
        )
        is None
    )
    # Wrong aspect -> rejected
    assert (
        probe_existing_candidate(
            legacy_1_1, output_root=tmp_path, target_aspect='3:4'
        )
        is None
    )
    assert (
        probe_existing_candidate(
            hd_3_4, output_root=tmp_path, target_aspect='1:1'
        )
        is None
    )
    # Over max_bytes -> rejected
    assert (
        probe_existing_candidate(
            hd_3_4,
            output_root=tmp_path,
            target_aspect='3:4',
            max_bytes=hd_3_4.stat().st_size - 1,
        )
        is None
    )
    # Non-JPEG -> rejected
    png_path = tmp_path / 'not_jpeg.jpg'
    Image.new('RGB', (1440, 1920), (10, 20, 30)).save(png_path, format='PNG')
    assert (
        probe_existing_candidate(
            png_path, output_root=tmp_path, target_aspect='3:4'
        )
        is None
    )


@pytest.mark.parametrize(
    ('size_or_bytes', 'reason'),
    [
        ((1024, 1024), AIGenerationFailureReason.AI_ASPECT_RATIO_MISMATCH),
        ((150, 200), AIGenerationFailureReason.AI_OUTPUT_TOO_SMALL),
        ((749, 1000), AIGenerationFailureReason.AI_OUTPUT_TOO_SMALL),
        ((600, 800), AIGenerationFailureReason.AI_OUTPUT_TOO_SMALL),
        (
            b'not-a-valid-image-payload',
            AIGenerationFailureReason.AI_OUTPUT_CORRUPT,
        ),
        (b'', AIGenerationFailureReason.AI_OUTPUT_CORRUPT),
    ],
)
def test_finalize_ai_output_does_not_save_invalid_image(
    tmp_path,
    size_or_bytes,
    reason,
):
    raw_bytes = (
        _png_bytes(Image.new('RGB', size_or_bytes))
        if isinstance(size_or_bytes, tuple)
        else size_or_bytes
    )
    output_path = tmp_path / 'candidate.jpg'

    with pytest.raises(AIGenerationError) as exc:
        ai_image_ops._finalize_ai_output_sync(
            raw_bytes,
            output_path=output_path,
            slot_index=1,
            max_bytes=MAX_OUTPUT_BYTES,
            aspect_tolerance=DEFAULT_ASPECT_TOLERANCE,
        )
    assert exc.value.reason is reason
    assert not output_path.exists()
