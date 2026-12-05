"""Offline audio capability selection and honest failure reporting."""

from __future__ import annotations

import importlib
import json
from pathlib import Path
from types import SimpleNamespace
import wave

import httpx
import numpy as np
import pytest

from app.video_studio import VideoStudioError

pytestmark = pytest.mark.unit


def _transcribe():
    assert importlib.util.find_spec('app.video_studio.transcribe') is not None
    return importlib.import_module('app.video_studio.transcribe')


def test_local_whisper_requires_installed_package_and_cached_weights(
    tmp_path,
    monkeypatch,
):
    module = _transcribe()
    monkeypatch.setattr(module, '_whisper_installed', lambda: False)
    caps = module.local_whisper_capability('base', cache_dir=tmp_path)
    assert not caps['available']
    assert '未安装' in caps['message']
    monkeypatch.setattr(module, '_whisper_installed', lambda: True)
    caps = module.local_whisper_capability('base', cache_dir=tmp_path)
    assert not caps['available']
    assert '权重' in caps['message']
    (tmp_path / 'base.pt').write_bytes(b'existing weights')
    assert module.local_whisper_capability(
        'base',
        cache_dir=tmp_path,
    )['available']


@pytest.mark.asyncio
async def test_forced_local_missing_does_not_call_gateway(
    tmp_path, monkeypatch
):
    module = _transcribe()
    monkeypatch.setattr(module, '_whisper_installed', lambda: False)
    result = await module.transcribe_audio(
        tmp_path / 'speech.wav',
        duration=6,
        mode='local',
    )
    assert result.status == 'failed'
    assert result.method == 'local'
    assert '未安装' in result.message
    assert len(result.attempts) == 1


@pytest.mark.asyncio
async def test_cloud_posts_multipart_to_existing_gateway(tmp_path, monkeypatch):
    module = _transcribe()
    audio = tmp_path / 'speech.wav'
    audio.write_bytes(b'RIFF' + b'\0' * 64)
    monkeypatch.setattr(
        'app.video_studio.script_gateway.resolve_script_gateway_bundle',
        lambda _: ('acme/vision', 'http://127.0.0.1:9999', [], 'vision'),
    )

    def handler(request):
        assert request.url.path == '/v1/audio/transcriptions'
        assert 'multipart/form-data' in request.headers['content-type']
        assert b'whisper-1' in request.content
        assert b'name="file"' in request.content
        return httpx.Response(
            200,
            json={
                'text': 'Mira esto.',
                'language': 'es',
                'segments': [{'start': 0.0, 'end': 2.0, 'text': 'Mira esto.'}],
            },
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
    ) as client:
        result = await module.transcribe_audio(
            audio,
            duration=6,
            mode='cloud',
            client=client,
        )
    assert result.status == 'ok'
    assert result.text == 'Mira esto.'
    assert result.segments[0].end == 2.0


@pytest.mark.asyncio
async def test_cloud_unsupported_reports_failed_instead_of_empty_success(
    tmp_path,
    monkeypatch,
):
    module = _transcribe()
    audio = tmp_path / 'speech.wav'
    audio.write_bytes(b'RIFF')
    monkeypatch.setattr(
        'app.video_studio.script_gateway.resolve_script_gateway_bundle',
        lambda _: ('acme/vision', 'http://127.0.0.1:9999', [], 'vision'),
    )
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(404, json={'error': 'unsupported'}),
        )
    ) as client:
        result = await module.transcribe_audio(
            audio,
            duration=6,
            mode='cloud',
            client=client,
        )
    assert result.status == 'failed'
    assert '404' in result.message
    assert '/v1/audio/transcriptions' in result.message
    assert not result.text


@pytest.mark.asyncio
async def test_model_priority_falls_back_with_visible_attempts(
    tmp_path, monkeypatch
):
    module = _transcribe()
    models = importlib.import_module('app.video_studio.reverse_models')
    monkeypatch.setattr(module, '_whisper_installed', lambda: False)

    async def model_fail(*_args, **_kwargs):
        raise VideoStudioError('GATEWAY_HTTP_ERROR', '不支持音频输入')

    async def cloud_ok(*_args, **_kwargs):
        return models.TranscriptionResult(
            status='ok', method='cloud', text='真实口播'
        )

    monkeypatch.setattr(module, '_model_transcribe', model_fail)
    monkeypatch.setattr(module, '_cloud_transcribe', cloud_ok)
    result = await module.transcribe_audio(
        Path('unused.wav'),
        duration=6,
        mode='model',
    )
    assert result.status == 'ok'
    assert result.text == '真实口播'
    assert [item.status for item in result.attempts] == [
        'failed',
        'skipped',
        'ok',
    ]


@pytest.mark.asyncio
async def test_model_audio_part_is_wav_and_time_validation_is_strict(
    tmp_path,
    monkeypatch,
):
    module = _transcribe()
    audio = tmp_path / 'speech.wav'
    audio.write_bytes(b'RIFF')
    monkeypatch.setattr(
        'app.video_studio.script_gateway.resolve_script_gateway_bundle',
        lambda _: ('acme/vision', 'http://127.0.0.1:9999', [], 'vision'),
    )

    def handler(request):
        payload = json.loads(request.content)
        parts = payload['messages'][0]['content']
        assert any(
            part.get('input_audio', {}).get('format') == 'wav' for part in parts
        )
        return httpx.Response(
            200,
            json={
                'choices': [
                    {
                        'message': {
                            'content': json.dumps({
                                'text': 'Mira esto.',
                                'language': 'Spanish',
                                'segments': [
                                    {'start': 5, 'end': 2, 'text': 'Mira esto.'}
                                ],
                            }),
                        }
                    }
                ]
            },
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
    ) as client:
        with pytest.raises(VideoStudioError) as err:
            await module._model_transcribe(
                audio,
                duration=6,
                requested_model=None,
                client=client,
            )
    assert err.value.code == 'INVALID_MODEL_OUTPUT'


def test_local_whisper_uses_decoded_pcm_without_launching_its_own_ffmpeg(
    tmp_path,
    monkeypatch,
):
    module = _transcribe()
    audio = tmp_path / 'speech.wav'
    with wave.open(str(audio), 'wb') as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(16000)
        handle.writeframes(b'\x00\x00' * 16000)
    monkeypatch.setattr(
        module,
        'local_whisper_capability',
        lambda _: {
            'available': True,
            'weights': str(tmp_path / 'base.pt'),
            'message': '',
        },
    )
    received = []

    def recognize(data, **_kwargs):
        assert isinstance(data, np.ndarray)
        received.append(data.shape)
        return {
            'text': 'Mira esto.',
            'language': 'es',
            'segments': [
                {'start': 0, 'end': 1, 'text': 'Mira esto.'},
            ],
        }

    actual_import = module.importlib.import_module
    monkeypatch.setattr(
        module.importlib,
        'import_module',
        lambda name: (
            SimpleNamespace(
                load_model=lambda _: SimpleNamespace(transcribe=recognize)
            )
            if name == 'whisper'
            else actual_import(name)
        ),
    )
    result = module._local_transcribe_sync(
        audio,
        model='base',
        language=None,
        duration=1,
    )
    assert result.text == 'Mira esto.'
    assert received == [(16000,)]
