"""Bounded, accurate FFmpeg frame/audio extraction using studio resolvers."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
import math
from pathlib import Path
import shutil
import subprocess
import tempfile
import uuid

from app.video_studio import VideoStudioError, media

MAX_REFERENCE_DURATION = 180.0
MAX_AUDIO_BYTES = 24 * 1024 * 1024


@dataclass(frozen=True)
class ExtractedFrame:
    timestamp_sec: float
    path: Path


@asynccontextmanager
async def temporary_media_dir():
    directory = await asyncio.to_thread(tempfile.mkdtemp, prefix='vs_reverse_')
    try:
        yield Path(directory)
    finally:
        await asyncio.to_thread(shutil.rmtree, directory, ignore_errors=True)


def _run_ffmpeg_sync(args: list[str], output: Path, *, code: str) -> None:
    try:
        result = subprocess.run(
            [media.resolve_ffmpeg_bin(), '-nostdin', '-v', 'error', *args],
            capture_output=True,
            timeout=90,
            check=False,
            **media.subprocess_no_window_kwargs(),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise VideoStudioError(
            code,
            f'FFmpeg 媒体提取失败：{type(exc).__name__}',
            status_code=502,
        ) from exc
    if result.returncode or not output.is_file() or output.stat().st_size == 0:
        raise VideoStudioError(
            code,
            'FFmpeg 未能提取有效媒体，请检查参考文件',
            status_code=422,
        )


def extract_frames_sync(
    source: Path,
    output_dir: Path,
    timestamps: list[float],
    *,
    duration: float,
) -> list[ExtractedFrame]:
    if not timestamps or len(timestamps) > 24:
        raise VideoStudioError(
            'INVALID_REFERENCE_TIMESTAMP',
            '每次抽帧须为1~24个时间点',
            status_code=400,
        )
    for timestamp in timestamps:
        if not math.isfinite(timestamp) or not 0 <= timestamp < duration:
            raise VideoStudioError(
                'INVALID_REFERENCE_TIMESTAMP',
                '参考帧时间必须非负且小于视频时长',
                status_code=400,
            )
    output_dir.mkdir(parents=True, exist_ok=True)
    frames = []
    for idx, timestamp in enumerate(timestamps):
        output = output_dir / f'frame_{idx + 1}_{uuid.uuid4().hex[:8]}.jpg'
        _run_ffmpeg_sync(
            [
                '-i',
                str(source),
                '-ss',
                f'{timestamp:.3f}',
                '-map',
                '0:v:0',
                '-frames:v',
                '1',
                '-vf',
                'scale=960:960:force_original_aspect_ratio=decrease',
                '-q:v',
                '3',
                str(output),
            ],
            output,
            code='REFERENCE_FRAME_FAILED',
        )
        frames.append(ExtractedFrame(timestamp, output))
    return frames


def sample_timestamps(duration: float) -> list[float]:
    if (
        not math.isfinite(duration)
        or not 0 < duration <= MAX_REFERENCE_DURATION
    ):
        raise VideoStudioError(
            'REFERENCE_DURATION_UNSUPPORTED',
            f'参考视频须大于0秒且不超过{MAX_REFERENCE_DURATION:g}秒',
            status_code=400,
        )
    count = min(24, max(2, math.ceil(duration / 0.5)))
    return [round((idx + 0.5) * duration / count, 3) for idx in range(count)]


def extract_audio_sync(source: Path, output: Path) -> Path:
    output.parent.mkdir(parents=True, exist_ok=True)
    _run_ffmpeg_sync(
        [
            '-i',
            str(source),
            '-map',
            '0:a:0',
            '-vn',
            '-ac',
            '1',
            '-ar',
            '16000',
            '-c:a',
            'pcm_s16le',
            str(output),
        ],
        output,
        code='AUDIO_EXTRACT_FAILED',
    )
    if output.stat().st_size > MAX_AUDIO_BYTES:
        raise VideoStudioError(
            'AUDIO_TOO_LARGE',
            '提取的音轨超过24MB上限',
            status_code=413,
        )
    return output
