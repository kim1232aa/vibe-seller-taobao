"""Four audio modes; installed/cached Whisper only, no package/model downloads."""

from __future__ import annotations

import asyncio
import base64
import importlib
import importlib.util
import os
from pathlib import Path
import re
from typing import Any
import wave

from app.main_3_4.llm_repair import (
    CustomRule,
    FieldSpec,
    SchemaSpec,
    validate_parsed_payload,
)
from app.video_studio import VideoStudioError
from app.video_studio.reverse_contracts import issue
from app.video_studio.reverse_gateway import post_gateway, structured_call
from app.video_studio.reverse_models import (
    TranscribeAttempt,
    TranscribeMode,
    TranscriptionResult,
)


def _whisper_installed() -> bool:
    try:
        return importlib.util.find_spec('whisper') is not None
    except (ImportError, ValueError):
        return False


def local_whisper_capability(
    model: str = 'base',
    *,
    cache_dir: Path | None = None,
) -> dict[str, Any]:
    if not _whisper_installed():
        return {
            'available': False,
            'message': '未安装本地 Whisper，此功能不可用',
        }
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,79}', model):
        return {'available': False, 'message': '本地 Whisper 模型名称无效'}
    cache_base = Path(
        os.environ.get('XDG_CACHE_HOME') or (Path.home() / '.cache')
    )
    root = cache_dir or cache_base / 'whisper'
    weights = root / f'{model}.pt'
    if not weights.is_file():
        return {
            'available': False,
            'message': f'Whisper 已安装，但缺少已缓存的 {model} 权重，不会自动下载',
        }
    return {
        'available': True,
        'message': '本地 Whisper 与模型权重已就绪',
        'weights': str(weights),
    }


def _transcript_schema(duration: float) -> SchemaSpec:
    def _times(payload):
        errors = []
        previous = -1.0
        segments = payload.get('segments')
        if not isinstance(segments, list):
            return errors
        for idx, segment in enumerate(segments):
            if not isinstance(segment, dict):
                continue
            start, end = segment.get('start'), segment.get('end')
            if not isinstance(start, int | float) or not isinstance(
                end, int | float
            ):
                continue
            if not 0 <= start < end <= duration + 0.05 or start < previous:
                errors.append(
                    issue(
                        f'$.segments[{idx}]',
                        '分句时间须递增并位于音轨内',
                        'transcript_time',
                    )
                )
            previous = start
        return errors

    return SchemaSpec(
        fields=(
            FieldSpec('text', 'str'),
            FieldSpec('language', 'str', required=False),
            FieldSpec(
                'segments',
                'list',
                required=False,
                max_length=500,
                item_schema=SchemaSpec(
                    fields=(
                        FieldSpec('start', 'number', min_value=0),
                        FieldSpec('end', 'number', min_value=0),
                        FieldSpec('text', 'str', non_empty=True),
                    )
                ),
            ),
        ),
        rules=(CustomRule('transcript_time', '分句时间有效', _times),),
    )


def _normalize_transcript(
    payload: Any,
    *,
    method: str,
    duration: float,
) -> TranscriptionResult:
    validation = validate_parsed_payload(payload, _transcript_schema(duration))
    if not validation.ok:
        raise VideoStudioError(
            'INVALID_TRANSCRIPTION',
            '转写响应或分句时间无效',
            status_code=502,
        )
    text = str(payload['text']).strip()
    segments = payload.get('segments') or []
    if segments and not text:
        raise VideoStudioError(
            'INVALID_TRANSCRIPTION',
            '转写全文为空但返回了对白分句',
            status_code=502,
        )
    return TranscriptionResult(
        status='ok',
        method=method,
        text=text,
        language=str(payload.get('language') or ''),
        segments=segments,
        message='转写完成' if text else '未识别出人声，请人工核对原音轨',
    )


def _local_transcribe_sync(
    audio: Path,
    *,
    model: str,
    language: str | None,
    duration: float,
) -> TranscriptionResult:
    capability = local_whisper_capability(model)
    if not capability['available']:
        raise VideoStudioError(
            'WHISPER_UNAVAILABLE',
            capability['message'],
            status_code=503,
        )
    try:
        whisper = importlib.import_module('whisper')
    except (ImportError, OSError) as exc:
        raise VideoStudioError(
            'WHISPER_UNAVAILABLE',
            f'本地 Whisper 无法加载：{type(exc).__name__}',
            status_code=503,
        ) from exc
    if not hasattr(whisper, 'load_model'):
        raise VideoStudioError(
            'WHISPER_UNAVAILABLE',
            '已安装的 whisper 包不提供语音模型',
            status_code=503,
        )
    try:
        numpy = importlib.import_module('numpy')
        with wave.open(str(audio), 'rb') as handle:
            if (
                handle.getnchannels(),
                handle.getsampwidth(),
                handle.getframerate(),
            ) != (1, 2, 16000):
                raise ValueError('expected 16kHz mono PCM16 WAV')
            samples = numpy.frombuffer(
                handle.readframes(handle.getnframes()), dtype=numpy.int16
            )
        waveform = samples.astype(numpy.float32) / 32768.0
        instance = whisper.load_model(capability['weights'])
        payload = instance.transcribe(
            waveform,
            language=language or None,
            fp16=False,
        )
    except Exception as exc:
        raise VideoStudioError(
            'WHISPER_FAILED',
            f'本地 Whisper 执行失败：{type(exc).__name__}',
            status_code=502,
        ) from exc
    return _normalize_transcript(payload, method='local', duration=duration)


async def audio_part(audio: Path) -> dict[str, Any]:
    data = await asyncio.to_thread(audio.read_bytes)
    return {
        'type': 'input_audio',
        'input_audio': {
            'data': base64.b64encode(data).decode('ascii'),
            'format': 'wav',
        },
    }


async def _model_transcribe(
    audio: Path,
    *,
    duration: float,
    requested_model: str | None,
    client: Any = None,
) -> TranscriptionResult:
    prompt = (
        '请听附带的完整原音轨，逐字保留所有语言的真人对白、画外音与AI/TTS口播，'
        '包括西班牙语。不要根据图片猜台词，不翻译、不润色。'
        '返回text原语言全文、language和segments[{start,end,text}]实际秒数。'
        '只有确实无语言时text为空、segments为空；无法听音频应明确报错。'
    )
    _, outcome = await structured_call(
        prompt,
        _transcript_schema(duration),
        parts=[await audio_part(audio)],
        requested_model=requested_model,
        repair_max_rounds=0,
        client=client,
    )
    return _normalize_transcript(
        outcome.data, method='model', duration=duration
    )


async def _cloud_transcribe(
    audio: Path,
    *,
    duration: float,
    requested_model: str | None,
    cloud_model: str,
    language: str | None,
    client: Any = None,
) -> TranscriptionResult:
    data = await asyncio.to_thread(audio.read_bytes)

    async def _send(active, base, _model, headers):
        fields = {'model': cloud_model, 'response_format': 'verbose_json'}
        if language:
            fields['language'] = language
        return await active.post(
            f'{base.rstrip("/")}/v1/audio/transcriptions',
            headers=headers,
            data=fields,
            files={'file': ('audio.wav', data, 'audio/wav')},
        )

    try:
        _, payload = await post_gateway(
            requested_model=requested_model,
            send=_send,
            client=client,
        )
    except VideoStudioError as exc:
        raise VideoStudioError(
            exc.code,
            '/v1/audio/transcriptions 调用失败：' + exc.message,
            status_code=exc.status_code,
        ) from exc
    return _normalize_transcript(payload, method='cloud', duration=duration)


async def transcribe_audio(
    audio: Path,
    *,
    duration: float,
    mode: TranscribeMode = 'auto',
    requested_model: str | None = None,
    cloud_model: str = 'whisper-1',
    local_model: str = 'base',
    language: str | None = None,
    client: Any = None,
) -> TranscriptionResult:
    if mode not in ('auto', 'model', 'local', 'cloud'):
        raise VideoStudioError(
            'INVALID_TRANSCRIBE_MODE',
            '不支持的音频转写模式',
            status_code=400,
        )
    capability = await asyncio.to_thread(local_whisper_capability, local_model)
    if mode == 'auto':
        methods = (
            ('local', 'model', 'cloud')
            if capability['available']
            else (
                'model',
                'local',
                'cloud',
            )
        )
    else:
        methods = ('model', 'local', 'cloud') if mode == 'model' else (mode,)
    attempts: list[TranscribeAttempt] = []
    for method in methods:
        if method == 'local' and not capability['available']:
            attempts.append(
                TranscribeAttempt(
                    method=method,
                    status='failed' if mode == 'local' else 'skipped',
                    message=capability['message'],
                )
            )
            continue
        try:
            if method == 'local':
                result = await asyncio.to_thread(
                    _local_transcribe_sync,
                    audio,
                    model=local_model,
                    language=language,
                    duration=duration,
                )
            elif method == 'model':
                result = await _model_transcribe(
                    audio,
                    duration=duration,
                    requested_model=requested_model,
                    client=client,
                )
            else:
                result = await _cloud_transcribe(
                    audio,
                    duration=duration,
                    requested_model=requested_model,
                    cloud_model=cloud_model,
                    language=language,
                    client=client,
                )
            attempts.append(TranscribeAttempt(method=method, status='ok'))
            return result.model_copy(update={'attempts': attempts})
        except VideoStudioError as exc:
            attempts.append(
                TranscribeAttempt(
                    method=method,
                    status='failed',
                    message=exc.message,
                )
            )
    return TranscriptionResult(
        status='failed',
        method=methods[-1],
        attempts=attempts,
        message='；'.join(attempt.message for attempt in attempts),
    )
