from __future__ import annotations

import io
import json
import struct
from types import SimpleNamespace
import zipfile

from PIL import Image
import pytest

from app.auth import get_current_user
from app.models.main_3_4 import Main34Candidate
from app.models.material_center import (
    MaterialCenterCandidate,
    MaterialCenterItem,
)
from tests.unit import test_image_library
from tests.unit.test_image_library import ROOT, image_bytes

pytestmark = pytest.mark.unit
library = test_image_library.library


def test_psd_download_and_import_preserve_layer_alpha(library):
    source = Image.new('RGBA', (3, 2), (10, 20, 30, 100))
    source.putpixel((1, 1), (90, 60, 50, 255))
    source.save(library.main_path)
    client = library.client
    exported = client.get(f'{ROOT}/images/main34:cm/export.psd')
    assert exported.status_code == 200
    assert exported.content.startswith(b'8BPS\x00\x01')
    assert '.psd' in exported.headers['content-disposition']
    assert struct.unpack_from('>h', exported.content, 42) == (1,)
    with Image.open(io.BytesIO(exported.content)) as preview:
        assert preview.format == 'PSD'
        assert preview.getpixel((1, 1)) == (90, 60, 50)
    imported = client.post(
        f'{ROOT}/import.psd',
        files={'file': ('layer.psd', exported.content)},
    )
    assert imported.status_code == 201
    result = imported.json()
    assert result['source'] == 'imported'
    png = client.get(result['image_url'])
    with Image.open(io.BytesIO(png.content)) as preview:
        assert preview.format == 'PNG'
        assert preview.tobytes() == source.tobytes()
    assert client.get(f'{ROOT}/images?source=imported').json()['total'] == 1
    assert (
        client.get(f'{ROOT}/images/{result["id"]}/redraw').json()[
            'reference_image_url'
        ]
        == result['image_url']
    )


@pytest.mark.parametrize('content', [b'8BPS\x00\x01', image_bytes()])
def test_psd_import_rejects_bad_format_without_creating_an_asset(
    library, content
):
    client = library.client
    assert (
        client.post(
            f'{ROOT}/import.psd', files={'file': ('bad.psd', content)}
        ).status_code
        == 422
    )
    assert client.get(f'{ROOT}/images?source=imported').json()['total'] == 0


def test_prompt_search_and_favorites_are_persistent_per_user(library):
    client = library.client
    search = f'{ROOT}/images?prompt_only=true&q=完整主图'
    assert [item['id'] for item in client.get(search).json()['items']] == [
        'main34:cm'
    ]
    assert (
        client.put(
            f'{ROOT}/images/main34:cm/favorite', json={'favorite': True}
        ).status_code
        == 200
    )
    assert (
        client.put(
            f'{ROOT}/images/main34:cm/favorite', json={'favorite': True}
        ).status_code
        == 200
    )
    starred = f'{search}&favorites_only=true'
    assert client.get(starred).json()['items'][0]['favorite'] is True
    library.app.dependency_overrides[get_current_user] = lambda: (
        SimpleNamespace(id='u2')
    )
    assert client.get(starred).json()['total'] == 0
    library.app.dependency_overrides[get_current_user] = lambda: (
        SimpleNamespace(id='u1')
    )
    assert (
        client.put(
            f'{ROOT}/images/main34:cm/favorite', json={'favorite': False}
        ).status_code
        == 200
    )
    assert client.get(starred).json()['total'] == 0


async def test_trace_handoff_and_zip_strip_sensitive_snapshot_fields(library):
    async with library.sessions() as db:
        candidate = await db.get(Main34Candidate, 'cm')
        candidate.generation_note = json.dumps({
            'prompt': '柔光 https://example.com/ref.png?token=sample-secret',
            'headers': {'X-Api-Key': 'sample-header'},
            'reference_slots': [2, 3],
            'borrow_source_slot': 4,
        })
        candidate.reference_images = json.dumps([
            'https://sample-user:sample-password@example.com/a.png?sig=sample-sig#sample-fragment',
            'C:/private/sample-file.png',
        ])
        candidate.ai_review = json.dumps({
            'verdict': 'pass',
            'api_key': 'sample-review',
        })
        await db.commit()
    client = library.client
    trace = client.get(f'{ROOT}/traces/main34:cm')
    redraw = client.get(f'{ROOT}/images/main34:cm/redraw')
    zipped = client.get(f'{ROOT}/traces/main34:cm/archive.zip')
    with zipfile.ZipFile(io.BytesIO(zipped.content)) as archive:
        document = archive.read('prompt.txt').decode()
    for text in (trace.text, redraw.text, document):
        assert 'sample-' not in text
        assert '柔光' in text
    assert redraw.json()['reference_images'] == ['https://example.com/a.png']
    assert redraw.json()['source_options'] == {
        'reference_slots': [2, 3],
        'borrow_source_slot': 4,
    }
    assert trace.json()['ai_review'] == {'verdict': 'pass'}


def _packbits_psd() -> bytes:
    def sized(raw: bytes) -> bytes:
        return struct.pack('>I', len(raw)) + raw

    def layer(left, rgb, alpha):
        channels = [
            (i, struct.pack('>HHBB', 1, 2, 255, color))
            for i, color in enumerate(rgb)
        ]
        channels.append((-1, struct.pack('>HHBB', 1, 2, 255, alpha)))
        extras = b'\0' * 8 + b'\x01L\x00\x00'
        record = struct.pack('>iiiiH', 0, left, 1, left + 2, 4)
        record += b''.join(
            struct.pack('>hI', i, len(data)) for i, data in channels
        )
        record += b'8BIMnorm\xff\0\0\0' + sized(extras)
        return record, b''.join(data for _, data in channels)

    front, a = layer(1, (0, 0, 255), 128)
    back, b = layer(0, (255, 0, 0), 255)
    layers = b'\x00\x02' + front + back + a + b
    header = struct.pack('>4sH6xHIIHH', b'8BPS', 1, 3, 1, 3, 8, 3)
    return header + sized(b'') + sized(b'') + sized(sized(layers) + sized(b''))


def test_psd_import_reads_offset_packbits_layers_in_the_correct_order(library):
    client = library.client
    response = client.post(
        f'{ROOT}/import.psd', files={'file': ('layers.psd', _packbits_psd())}
    )
    assert response.status_code == 201
    asset = client.get(response.json()['image_url'])
    with Image.open(io.BytesIO(asset.content)) as png:
        assert png.getpixel((0, 0)) == (255, 0, 0, 255)
        assert png.getpixel((1, 0)) == (127, 0, 128, 255)
        assert png.getpixel((2, 0)) == (0, 0, 255, 128)


async def test_material_handoff_preserves_matched_references_and_overlay(
    library,
):
    async with library.sessions() as db:
        item = await db.get(MaterialCenterItem, 'mc')
        item.reference_images = [
            {'slot': 4, 'url': 'https://example.com/ref.png'}
        ]
        candidate = await db.get(MaterialCenterCandidate, 'cc')
        candidate.reference_images = ['https://example.com/ref.png']
        candidate.generation_note = json.dumps({
            'brief': '背景柔光',
            'preset_slot_id': 'detail_01',
            'text_blocks': [
                {'type': 'title', 'text': '春季新品', 'token': 'sample-secret'}
            ],
        })
        await db.commit()
    response = library.client.get(f'{ROOT}/images/material:cc/redraw')
    assert response.json()['source_options'] == {
        'reference_slots': [4],
        'preset_slot_id': 'detail_01',
        'text_mode': 'overlay',
        'text_blocks': [{'type': 'title', 'text': '春季新品'}],
    }


def test_psd_import_uses_a_readable_grayscale_composite(library):
    psd = struct.pack('>4sH6xHIIHH', b'8BPS', 1, 1, 1, 2, 8, 1)
    psd += b'\0' * 14 + bytes([30, 200])
    client = library.client
    response = client.post(
        f'{ROOT}/import.psd', files={'file': ('gray.psd', psd)}
    )
    assert response.status_code == 201
    asset = client.get(response.json()['image_url'])
    with Image.open(io.BytesIO(asset.content)) as png:
        assert png.getpixel((0, 0)) == (30, 30, 30, 255)
        assert png.getpixel((1, 0)) == (200, 200, 200, 255)
