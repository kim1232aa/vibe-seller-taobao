"""Offline tests for the birdsun image provider (multipart edits + failover)."""

from __future__ import annotations

import base64
import io

from PIL import Image
import pytest

from app import vision_birdsun
from app.vision_magpie import VisionConfigError

pytestmark = pytest.mark.unit


def _png_b64() -> str:
    buf = io.BytesIO()
    Image.new('RGB', (1086, 1448), (200, 200, 200)).save(buf, format='PNG')
    return base64.b64encode(buf.getvalue()).decode('ascii')


class _Resp:
    def __init__(self, payload, status_code=200):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


class _Client:
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls: list[dict] = []

    async def post(self, url, headers=None, data=None, files=None, json=None):
        self.calls.append({
            'url': url,
            'headers': headers,
            'data': data,
            'files': files,
            'json': json,
        })
        return self._responses.pop(0)


async def test_multipart_edit_sends_verified_size_and_reference(tmp_path):
    ref = tmp_path / 'ref.jpg'
    ref.write_bytes(b'jpeg-bytes')
    client = _Client([_Resp({'data': [{'b64_json': _png_b64()}]})])

    out = await vision_birdsun.generate_birdsun(
        api_keys=['k1'],
        base_url='https://birdsun.example/v1',
        masked_key='••••k1',
        prompt='extend the background',
        model='gpt-image-2.5-sunburst',
        aspect_ratio='3:4',
        reference_images=['ref.jpg'],
        task_dir=tmp_path,
        client=client,
    )

    assert out  # decoded image bytes
    call = client.calls[0]
    assert call['url'] == 'https://birdsun.example/v1/images/edits'
    assert call['data']['model'] == 'gpt-image-2.5-sunburst'
    assert call['data']['size'] == '1440x1920'
    assert call['data']['n'] == '1'
    assert call['files']['image'][0] == 'ref.jpg'
    assert call['files']['image'][1] == b'jpeg-bytes'
    assert call['headers']['Authorization'] == 'Bearer k1'


async def test_generations_without_reference_uses_json_and_1_1_size():
    client = _Client([_Resp({'data': [{'b64_json': _png_b64()}]})])
    out = await vision_birdsun.generate_birdsun(
        api_keys=['k1'],
        base_url=None,
        masked_key='',
        prompt='plain backdrop',
        model='gpt-image-2.5-sunburst',
        aspect_ratio='1:1',
        client=client,
    )
    assert out
    call = client.calls[0]
    assert call['url'].endswith('/images/generations')
    assert call['json']['size'] == '1440x1440'
    assert call['json']['response_format'] == 'b64_json'


def test_birdsun_size_respects_gpt_image_1_fallback():
    assert vision_birdsun.birdsun_size('3:4') == '1440x1920'
    assert vision_birdsun.birdsun_size('1:1') == '1440x1440'
    assert (
        vision_birdsun.birdsun_size('1:1', model='gpt-image-1') == '1024x1024'
    )
    assert vision_birdsun.birdsun_size('3:4', model='gpt-image-1') == 'auto'


async def test_rejected_key_fails_over_to_the_next_key(tmp_path):
    client = _Client([
        _Resp({'error': {'message': 'unauthorized'}}, status_code=401),
        _Resp({'data': [{'b64_json': _png_b64()}]}),
    ])
    out = await vision_birdsun.generate_birdsun(
        api_keys=['bad', 'good'],
        base_url='https://birdsun.example/v1',
        masked_key='',
        prompt='p',
        model='gpt-image-2.5-sunburst',
        aspect_ratio='3:4',
        client=client,
    )
    assert out
    assert [c['headers']['Authorization'] for c in client.calls] == [
        'Bearer bad',
        'Bearer good',
    ]


async def test_multiple_references_are_refused_honestly(tmp_path):
    with pytest.raises(VisionConfigError):
        await vision_birdsun.generate_birdsun(
            api_keys=['k1'],
            base_url=None,
            masked_key='',
            prompt='p',
            model='gpt-image-2.5-sunburst',
            aspect_ratio='3:4',
            reference_images=['a.jpg', 'b.jpg'],
            task_dir=tmp_path,
        )


async def test_missing_key_is_a_config_error():
    with pytest.raises(VisionConfigError):
        await vision_birdsun.generate_birdsun(
            api_keys=[],
            base_url=None,
            masked_key='',
            prompt='p',
            model='gpt-image-2.5-sunburst',
            aspect_ratio='3:4',
        )
