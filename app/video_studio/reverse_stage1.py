"""Stage 1: original prompt, reference frames, audio, four validated tables."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from app.main_3_4.llm_repair import AttemptHook, parse_timestamp_seconds
from app.video_studio import VideoStudioError, media
from app.video_studio.reverse_contracts import stage1_schema, tables_markdown
from app.video_studio.reverse_gateway import (
    attempt_summaries,
    image_parts,
    structured_call,
)
from app.video_studio.reverse_media import (
    extract_audio_sync,
    extract_frames_sync,
    sample_timestamps,
    temporary_media_dir,
)
from app.video_studio.reverse_models import (
    ReferenceFrame,
    ReverseResult,
    TranscribeMode,
    TranscriptionResult,
)
from app.video_studio.storage import now_iso
from app.video_studio.transcribe import audio_part, transcribe_audio

_PROMPT = (
    Path(__file__).resolve().parents[1]
    / 'prompts'
    / ('ecommerce_stage1_reverse.md')
)


async def analyze_reference(
    source: Path,
    output_dir: Path,
    *,
    requested_model: str | None = None,
    transcribe_mode: TranscribeMode = 'auto',
    cloud_model: str = 'whisper-1',
    local_model: str = 'base',
    language: str | None = None,
    repair_max_rounds: int = 2,
    client: Any = None,
    on_attempt: AttemptHook | None = None,
) -> ReverseResult:
    metadata = await asyncio.to_thread(media.probe_media_sync, source)
    timestamps = sample_timestamps(metadata.duration)
    async with temporary_media_dir() as scratch:
        samples = await asyncio.to_thread(
            extract_frames_sync,
            source,
            scratch / 'samples',
            timestamps,
            duration=metadata.duration,
        )
        parts = await image_parts([frame.path for frame in samples])
        if metadata.has_audio:
            audio = await asyncio.to_thread(
                extract_audio_sync,
                source,
                scratch / 'audio.wav',
            )
            transcript = await transcribe_audio(
                audio,
                duration=metadata.duration,
                mode=transcribe_mode,
                requested_model=requested_model,
                cloud_model=cloud_model,
                local_model=local_model,
                language=language,
                client=client,
            )
            if transcript.status == 'failed':
                raise VideoStudioError(
                    'TRANSCRIPTION_FAILED',
                    transcript.message,
                    status_code=502,
                    detail={
                        'transcription': transcript.model_dump(mode='json')
                    },
                )
            if transcript.method == 'model':
                parts.append(await audio_part(audio))
        else:
            transcript = TranscriptionResult(
                status='skipped',
                message='参考视频没有音轨，转写已跳过',
            )
        prompt = await asyncio.to_thread(_PROMPT.read_text, encoding='utf-8')
        prompt += (
            '\n\n【参考媒体实测信息】\n'
            f'总时长：{metadata.duration}秒；画幅：{metadata.aspect}；'
            f'有音轨：{metadata.has_audio}。\n'
            '附图按顺序对应原视频绝对秒数：' + json.dumps(timestamps) + '\n'
            '这些是采样帧，不能用采样间隔冒充真实切镜时间；'
            '无法从证据确认的内容须如实填无。'
            '镜头整理表在原27列表头的参考帧时间戳后，补入正文已定义的'
            '「产品画面位置」，共28列。\n'
            '转写仅提供音频证据，画外音不能因未露脸或外语被丢弃：\n'
            + transcript.model_dump_json()
        )
        model, outcome = await structured_call(
            prompt,
            stage1_schema(
                metadata.duration,
                has_speech=bool(
                    transcript.text.strip(),
                ),
            ),
            parts=parts,
            requested_model=requested_model,
            repair_max_rounds=repair_max_rounds,
            client=client,
            on_attempt=on_attempt,
        )
    tables = outcome.data
    reference_times = [
        parse_timestamp_seconds(row['参考帧时间戳秒数'])
        for row in tables['镜头整理']
    ]
    frames = await asyncio.to_thread(
        extract_frames_sync,
        source,
        output_dir,
        reference_times,
        duration=metadata.duration,
    )
    return ReverseResult(
        tables=tables,
        markdown=tables_markdown(tables, stage=1),
        model_used=model,
        duration_sec=metadata.duration,
        transcription=transcript,
        frames=[
            ReferenceFrame(
                shot_id=row['镜头编号'],
                timestamp_sec=frame.timestamp_sec,
                rel_path=frame.path.relative_to(output_dir).as_posix(),
            )
            for row, frame in zip(tables['镜头整理'], frames, strict=True)
        ],
        repair_rounds_used=outcome.repair_rounds_used,
        attempts=attempt_summaries(outcome),
        created_at=now_iso(),
    )
