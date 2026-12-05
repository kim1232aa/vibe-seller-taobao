"""Offline size, transparency and preflight contracts for Material Center."""

from __future__ import annotations

import io
from pathlib import Path

from PIL import Image
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.material_center import qianniu_writeback, service_helpers
from app.material_center.image_ops import (
    cutout_white_bg_to_transparent_png,
    purify_white_background,
    validate_material_image_bytes,
)
from app.material_center.spec import MATERIAL_MAX_BYTES, MaterialSpecError
from app.models.base import Base
from app.models.material_center import MaterialCenterCandidate
from app.models.store import Store

pytestmark = pytest.mark.unit


def _png(image: Image.Image) -> bytes:
    stream = io.BytesIO()
    image.save(stream, format='PNG')
    return stream.getvalue()


@pytest.mark.parametrize(('raw_side', 'expected'), [(1024, 1024), (1600, 1440)])
def test_white_background_keeps_native_pixels_up_to_target(raw_side, expected):
    source = Image.new('RGB', (raw_side, raw_side), 'navy')
    out, w, h = purify_white_background(_png(source))
    with Image.open(io.BytesIO(out)) as reopened:
        assert reopened.size == (w, h) == (expected, expected)
        assert reopened.format == 'JPEG'


@pytest.mark.parametrize('indexed', [False, True])
def test_transparent_png_keeps_every_alpha_value_at_native_size(indexed):
    size = (1080, 1080)
    source = Image.new('P', size, 0)
    source.putpalette([250, 250, 250, 120, 80, 90, 40, 60, 80])
    source.paste(1, (200, 200, 800, 800))
    source.paste(2, (400, 400, 600, 600))
    source.info['transparency'] = bytes([0, 129, 255])
    rgba = source.convert('RGBA')
    out, w, h = cutout_white_bg_to_transparent_png(
        _png(source if indexed else rgba)
    )
    with Image.open(io.BytesIO(out)) as reopened:
        assert reopened.format == 'PNG' and reopened.mode == 'RGBA'
        assert reopened.size == (w, h) == size
        assert reopened.getchannel('A').tobytes() == rgba.getchannel(
            'A'
        ).tobytes()
    assert validate_material_image_bytes(_png(source), 'transparent').ok


@pytest.mark.parametrize('operation', [
    purify_white_background, cutout_white_bg_to_transparent_png,
])
@pytest.mark.parametrize('size', [(749, 749), (960, 1280)])
def test_square_operations_refuse_to_enlarge_or_distort(operation, size):
    with pytest.raises(MaterialSpecError):
        operation(_png(Image.new('RGB', size, 'navy')))


@pytest.mark.parametrize(('size', 'aspect'), [
    ((750, 1000), '3:4'), ((800, 800), '1:1'), ((750, 750), '1:1'),
])
def test_existing_candidate_passes_upload_and_writeback_preflight(
    tmp_path, size, aspect,
):
    data = _png(Image.new('RGB', size, 'navy'))
    checked = validate_material_image_bytes(data, 'scene', target_aspect=aspect)
    assert checked.ok and (checked.width, checked.height) == size
    path = tmp_path / 'legacy.png'
    path.write_bytes(data)
    candidate = MaterialCenterCandidate(
        image_path=str(path), target_aspect=aspect,
    )
    assert qianniu_writeback._validate_candidate_files_sync({
        'scene': candidate,
    }) == {'scene': path}


@pytest.mark.parametrize(('size', 'reason'), [
    ((747, 996), 'resolution_too_small'), ((1000, 1000), 'aspect_mismatch'),
])
def test_writeback_refuses_invalid_file_even_with_approved_metadata(
    tmp_path: Path, size, reason,
):
    path = tmp_path / 'candidate.png'
    path.write_bytes(_png(Image.new('RGB', size)))
    candidate = MaterialCenterCandidate(
        image_path=str(path), target_aspect='3:4', width=1440, height=1920,
        human_review={'decision': 'approve'},
    )
    with pytest.raises(qianniu_writeback.MaterialWritebackError, match=reason):
        qianniu_writeback._validate_candidate_files_sync({'scene': candidate})


def test_jpeg_that_cannot_fit_after_quality_retries_fails_explicitly():
    source = _png(Image.new('RGB', (750, 750), 'navy'))
    with pytest.raises(MaterialSpecError, match=r'JPEG.*1024 字节'):
        purify_white_background(source, max_bytes=1024)


def test_writer_rejects_excess_bytes_before_creating_a_file(tmp_path):
    store = Store(id='acme', name='Sample Store', browser_backend='chrome')
    with pytest.raises(MaterialSpecError, match='3MB'):
        service_helpers._write_asset_sync(
            store, 'widget-006', tmp_path, 'scene.jpg',
            bytes(MATERIAL_MAX_BYTES + 1),
        )
    assert not list(tmp_path.iterdir())


def test_exactly_3mb_is_accepted_one_extra_byte_is_not():
    data = _png(Image.new('RGB', (750, 1000))).ljust(MATERIAL_MAX_BYTES, b'\0')
    assert validate_material_image_bytes(data, 'scene', target_aspect='3:4').ok
    over = validate_material_image_bytes(
        data + b'!', 'scene', target_aspect='3:4',
    )
    assert not over.ok and 'file_too_large' in over.reasons
    relaxed = validate_material_image_bytes(
        data + b'!', 'scene', target_aspect='3:4',
        max_bytes=MATERIAL_MAX_BYTES * 2,
    )
    assert not relaxed.ok and 'file_too_large' in relaxed.reasons


@pytest.mark.parametrize(('aspect', 'expected'), [
    ('1:1', (1440, 1440)), ('3:4', (1440, 1920)),
])
def test_new_candidate_orm_defaults_match_requested_aspect(aspect, expected):
    engine = create_engine('sqlite://')
    try:
        Base.metadata.create_all(engine)
        with Session(engine) as db:
            row = MaterialCenterCandidate(
                center_item_id='sample-row', store_id='sample-store',
                item_id='sample-item', material_type='scene',
                target_aspect=aspect, image_path='sample.jpg',
            )
            db.add(row)
            db.flush()
            assert (row.width, row.height) == expected
    finally:
        engine.dispose()
