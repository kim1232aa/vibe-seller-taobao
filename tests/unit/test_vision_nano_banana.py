"""Offline tests for the Gemini-native nano-banana provider."""

from __future__ import annotations

import base64
import io

from PIL import Image
import pytest

from app import vision_nano_banana
from app.vision_magpie import MAGPIE_USER_AGENT, VisionConfigError

pytestmark = pytest.mark.unit


def _png_b64() -> str:
    buf = io.BytesIO()
    Image.new('RGB', (896, 1200), (200, 200, 200)).save(buf, format='PNG')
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

    async def post(self, url, headers=None, json=None):
        self.calls.append({'url': url, 'headers': headers, 'json': json})
        return self._responses.pop(0)


def _payload_with_image() -> dict:
    return {
        'candidates': [{
            'content': {
                'parts': [
                    {'text': 'thinking'},
                    {'inlineData': {'mimeType': 'image/png', 'data': _png_b64()}},
                ]
            }
        }]
    }


async def test_generate_content_request_shape_and_last_image(tmp_path):
    ref = tmp_path / 'ref.jpg'
    ref.write_bytes(b'jpeg-bytes')
    client = _Client([_Resp(_payload_with_image())])

    out = await vision_nano_banana.generate_nano_banana(
        api_key='k1',
        base_url='https://nano.example',
        masked_key='',
        prompt='extend the background',
        model='gemini-nano-banana-2.1',
        aspect_ratio='3:4',
        reference_images=['ref.jpg'],
        task_dir=tmp_path,
        client=client,
    )

    assert out
    call = client.calls[0]
    assert call['url'] == (
        'https://nano.example/v1beta/models/'
        'gemini-nano-banana-2.1:generateContent'
    )
    assert call['headers']['x-goog-api-key'] == 'k1'
    assert call['headers']['Authorization'] == 'Bearer k1'
    assert call['headers']['User-Agent'] == MAGPIE_USER_AGENT
    body = call['json']
    assert body['generationConfig']['responseModalities'] == ['IMAGE', 'TEXT']
    assert body['generationConfig']['imageConfig']['aspectRatio'] == '3:4'
    assert body['generationConfig']['imageConfig']['imageSize'] == '2K'
    parts = body['contents'][0]['parts']
    assert parts[0]['text'] == 'extend the background'
    assert parts[1]['inlineData']['mimeType'] == 'image/jpeg'
    assert base64.b64decode(parts[1]['inlineData']['data']) == b'jpeg-bytes'


async def test_gemini_2_5_flash_image_omits_image_size(tmp_path):
    client = _Client([_Resp(_payload_with_image())])
    out = await vision_nano_banana.generate_nano_banana(
        api_key='k1',
        base_url='https://nano.example',
        masked_key='',
        prompt='p',
        model='gemini-2.5-flash-image',
        aspect_ratio='3:4',
        client=client,
    )
    assert out
    img_cfg = client.calls[0]['json']['generationConfig']['imageConfig']
    assert img_cfg == {'aspectRatio': '3:4'}


async def test_last_image_part_wins_over_earlier_parts():
    payload = {
        'candidates': [{
            'content': {
                'parts': [
                    {'inlineData': {'mimeType': 'image/png', 'data': _png_b64()}},
                    {'inlineData': {'mimeType': 'image/png', 'data': _png_b64()}},
                ]
            }
        }]
    }
    assert vision_nano_banana._extract_last_image(payload) is not None


async def test_error_payload_raises_runtime_error():
    client = _Client([_Resp({'error': {'message': 'quota exceeded'}})])
    with pytest.raises(RuntimeError, match='quota exceeded'):
        await vision_nano_banana.generate_nano_banana(
            api_key='k1',
            base_url='https://nano.example',
            masked_key='',
            prompt='p',
            model='gemini-nano-banana-2.1',
            aspect_ratio='3:4',
            client=client,
        )


async def test_missing_key_or_base_is_config_error():
    with pytest.raises(VisionConfigError):
        await vision_nano_banana.generate_nano_banana(
            api_key=None,
            base_url='https://nano.example',
            masked_key='',
            prompt='p',
            model='gemini-nano-banana-2.1',
            aspect_ratio='3:4',
        )
    with pytest.raises(VisionConfigError):
        await vision_nano_banana.generate_nano_banana(
            api_key='k1',
            base_url=None,
            masked_key='',
            prompt='p',
            model='gemini-nano-banana-2.1',
            aspect_ratio='3:4',
        )
