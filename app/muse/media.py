"""Normalize and concatenate the three local Muse clips."""

from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess
import tempfile

from app.muse import MuseError
from app.muse.models import SEGMENT_DURATION, MuseMergeState, MuseSegmentState
from app.muse.store import MuseStore
from app.video_studio import VideoStudioError
from app.video_studio.media import (
    probe_media_sync,
    resolve_ffmpeg_bin,
    resolve_ffprobe_bin,
    subprocess_no_window_kwargs,
)
from app.video_studio.schemas import MediaMetadataOut
from app.video_studio.storage import (
    write_bytes_atomic_sync,
    write_json_atomic_sync,
)
from app.video_studio.transcribe import _local_transcribe_sync


def _canvas(first: MediaMetadataOut, ratio: str) -> tuple[int, int]:
    rw, rh = (int(part) for part in ratio.split(':'))
    units = max(1, min(first.width // (2 * rw), first.height // (2 * rh)))
    return 2 * rw * units, 2 * rh * units


def _concat_filters(
    inputs: list[MediaMetadataOut],
    width: int,
    height: int,
) -> str:
    filters = []
    streams = []
    for index, meta in enumerate(inputs):
        filters.append(
            f'[{index}:v:0]setpts=PTS-STARTPTS,'
            f'scale={width}:{height}:force_original_aspect_ratio=decrease,'
            f'pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,'
            f'setsar=1,fps=30,format=yuv420p[v{index}]'
        )
        filters.append(
            f'[{index}:a:0]aresample=44100,aformat=channel_layouts=stereo,'
            f'asetpts=PTS-STARTPTS,apad,atrim=duration={meta.duration}[a{index}]'
        )
        streams.append(f'[v{index}][a{index}]')
    filters.append(f'{"".join(streams)}concat=n={len(inputs)}:v=1:a=1[v][a]')
    return ';'.join(filters)


_ENCODING = [
    '-c:v',
    'libx264',
    '-preset',
    'veryfast',
    '-crf',
    '20',
    '-pix_fmt',
    'yuv420p',
    '-r',
    '30',
    '-c:a',
    'aac',
    '-ar',
    '44100',
    '-ac',
    '2',
]


def _ffmpeg(
    command: list[str], *, check: bool = True
) -> subprocess.CompletedProcess:
    return subprocess.run(
        command,
        check=check,
        capture_output=True,
        timeout=180,
        **subprocess_no_window_kwargs(),
    )


def convert_group_video(source: Path, target: Path) -> None:
    with tempfile.TemporaryDirectory(
        prefix='.muse-transcode-', dir=target.parent
    ) as temp:
        converted = Path(temp) / 'segment.mp4'
        try:
            _ffmpeg([
                resolve_ffmpeg_bin(),
                '-nostdin',
                '-hide_banner',
                '-loglevel',
                'error',
                '-y',
                '-i',
                str(source),
                '-c:v',
                'libx264',
                '-pix_fmt',
                'yuv420p',
                '-c:a',
                'aac',
                '-movflags',
                '+faststart',
                str(converted),
            ])
            with converted.open('rb') as video:
                if video.read(8)[4:8] != b'ftyp':
                    raise MuseError(
                        'MUSE_CONTENT_INVALID',
                        'Muse 片段未能转换成 MP4',
                        status_code=502,
                    )
            os.replace(converted, target)
        except (OSError, subprocess.SubprocessError, VideoStudioError) as exc:
            raise MuseError(
                'MUSE_CONTENT_INVALID',
                'Muse 片段未能转换成 MP4',
                status_code=502,
            ) from exc


def _normalize_and_concat(
    ffmpeg: str,
    merged: Path,
    clips: list[tuple[MuseSegmentState, Path]],
    inputs: list[MediaMetadataOut],
    width: int,
    height: int,
) -> None:
    command = [ffmpeg, '-nostdin', '-hide_banner', '-loglevel', 'error', '-y']
    normalized = []
    for index, ((_, path), meta) in enumerate(
        zip(clips, inputs, strict=True), 1
    ):
        target = merged.with_name(f'normalized-{index}.mp4')
        silence = (
            []
            if meta.has_audio
            else [
                '-f',
                'lavfi',
                '-i',
                'anullsrc=channel_layout=stereo:sample_rate=44100',
            ]
        )
        _ffmpeg([
            *command,
            '-i',
            str(path),
            *silence,
            *_ENCODING,
            *([] if meta.has_audio else ['-shortest']),
            str(target),
        ])
        normalized.append(target)
    listing = merged.with_name('concat.txt')
    listing.write_text(
        ''.join(f"file '{path.name}'\n" for path in normalized),
        encoding='utf-8',
    )
    matching = all(
        (meta.width, meta.height) == (width, height) for meta in inputs
    )
    if matching:
        copied = _ffmpeg(
            [
                *command,
                '-f',
                'concat',
                '-safe',
                '1',
                '-i',
                str(listing),
                '-c',
                'copy',
                '-movflags',
                '+faststart',
                str(merged),
            ],
            check=False,
        )
        if copied.returncode == 0:
            return
    fallback = command.copy()
    for path in normalized:
        fallback.extend(['-i', str(path)])
    fallback.extend([
        '-filter_complex_threads',
        '1',
        '-filter_complex',
        _concat_filters(inputs, width, height),
        '-map',
        '[v]',
        '-map',
        '[a]',
        *_ENCODING,
        '-movflags',
        '+faststart',
        str(merged),
    ])
    _ffmpeg(fallback)


def _srt_timestamp(milliseconds: int) -> str:
    seconds, ms = divmod(milliseconds, 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f'{hours:02}:{minutes:02}:{seconds:02},{ms:03}'


_SRT_TIME = r'\d{2}:\d{2}:\d{2},\d{3}'
_SRT = re.compile(
    rf'\d+\s*\n({_SRT_TIME}) --> ({_SRT_TIME})\s*\n(.*?)(?=\n\s*\n|\Z)', re.S
)


def _srt_milliseconds(value: str) -> int:
    hours, minutes, seconds, ms = map(int, re.split('[:,]', value))
    return ((hours * 60 + minutes) * 60 + seconds) * 1000 + ms


def _format_srt(cues: list[tuple[float, float, str]]) -> bytes:
    return '\n'.join(
        f'{index}\n{_srt_timestamp(round(start * 1000))} --> '
        f'{_srt_timestamp(round(end * 1000))}\n{text.strip()}\n'
        for index, (start, end, text) in enumerate(cues, 1)
        if text.strip()
    ).encode('utf-8')


def _whisper_cues(path: Path, duration: float):
    with tempfile.TemporaryDirectory(
        prefix='.muse-whisper-', dir=path.parent
    ) as temp:
        wav = Path(temp) / 'audio.wav'
        subprocess.run(
            [
                resolve_ffmpeg_bin(),
                '-nostdin',
                '-loglevel',
                'error',
                '-i',
                str(path),
                '-vn',
                '-ac',
                '1',
                '-ar',
                '16000',
                '-c:a',
                'pcm_s16le',
                str(wav),
            ],
            check=True,
            capture_output=True,
            timeout=90,
            **subprocess_no_window_kwargs(),
        )
        result = _local_transcribe_sync(
            wav, model='base', language=None, duration=duration
        )
    return result.text, [
        (cue.start, cue.end, cue.text) for cue in result.segments
    ]


def prepare_segment_subtitles(
    store: MuseStore, segment: MuseSegmentState, path: Path
) -> None:
    try:
        info = probe_media_sync(path)
    except (VideoStudioError, OSError, subprocess.SubprocessError):
        return
    segment.actual_duration_sec = info.duration
    segment.has_audio = info.has_audio
    segment.whisper_status = 'skipped'
    transcript = ''
    cues = []
    if info.has_audio:
        try:
            transcript, cues = _whisper_cues(path, info.duration)
        except VideoStudioError as exc:
            if exc.code != 'WHISPER_UNAVAILABLE':
                segment.whisper_status = 'failed'
        except (OSError, subprocess.SubprocessError):
            segment.whisper_status = 'failed'
        else:
            segment.whisper_status = 'ok' if cues else 'failed'
    segment.transcript = transcript or None
    if not cues:
        cues = [(0, info.duration, segment.spoken_text)]
    srt = path.with_suffix('.srt')
    write_bytes_atomic_sync(srt, _format_srt(cues))
    segment.srt_file = srt.relative_to(store.root).as_posix()


def _subtitles(
    store: MuseStore,
    clips: list[tuple[MuseSegmentState, Path]],
    inputs: list[MediaMetadataOut],
) -> bytes:
    blocks = []
    offset = 0
    for (segment, _), meta in zip(clips, inputs, strict=True):
        if segment.srt_file:
            srt = store.path(*Path(segment.srt_file).parts)
            try:
                content = srt.read_text(encoding='utf-8-sig')
            except FileNotFoundError:
                content = ''
        else:
            content = _format_srt([
                (0, meta.duration, segment.spoken_text)
            ]).decode('utf-8')
        for start, end, text in _SRT.findall(content):
            blocks.append(
                f'{len(blocks) + 1}\n'
                f'{_srt_timestamp(offset + _srt_milliseconds(start))} --> '
                f'{_srt_timestamp(offset + _srt_milliseconds(end))}\n{text.strip()}\n'
            )
        offset += round(meta.duration * 1000)
    return '\n'.join(blocks).encode('utf-8')


def _quality_report(
    inputs: list[MediaMetadataOut], output: MediaMetadataOut, resolution: str
) -> dict:
    warnings = []
    segments = []
    for index, meta in enumerate(inputs, 1):
        segments.append({'index': index, **meta.model_dump(mode='json')})
        if abs(meta.duration - SEGMENT_DURATION) > 0.25:
            warnings.append(
                f'第 {index} 段实际时长 {meta.duration:g} 秒，目标 {SEGMENT_DURATION} 秒'
            )
        if (meta.width, meta.height) != (output.width, output.height):
            warnings.append(
                f'第 {index} 段尺寸 {meta.width}x{meta.height} 已统一到成片尺寸'
            )
    if resolution.endswith('p') and resolution[:-1].isdigit():
        expected = int(resolution[:-1])
        if min(output.width, output.height) < expected:
            warnings.append(
                f'成片短边 {min(output.width, output.height)} 像素，低于请求规格 {resolution}'
            )
    return {
        **output.model_dump(mode='json'),
        'requested_resolution': resolution,
        'expected_duration': len(inputs) * SEGMENT_DURATION,
        'segments': segments,
        'warnings': warnings,
    }


def synthesize_media(
    store: MuseStore,
    group_id: str | None,
    ratio: str,
    resolution: str,
    clips: list[tuple[MuseSegmentState, Path]],
) -> tuple[MuseMergeState, list[MediaMetadataOut]]:
    ffmpeg = resolve_ffmpeg_bin()
    ffprobe = resolve_ffprobe_bin()
    video = store.artifact_path(group_id, 'merged-video.mp4')
    srt = store.artifact_path(group_id, 'merged-subtitles.srt')
    quality = store.artifact_path(group_id, 'quality-report.json')
    inputs = [probe_media_sync(path, ffprobe_bin=ffprobe) for _, path in clips]
    if any(meta.duration <= 0 for meta in inputs):
        raise MuseError('MUSE_SYNTHESIS_FAILED', 'Muse 片段的时长必须大于零')
    width, height = _canvas(inputs[0], ratio)
    with tempfile.TemporaryDirectory(
        prefix='.muse-merge-', dir=video.parent
    ) as staging:
        merged = Path(staging) / video.name
        _normalize_and_concat(ffmpeg, merged, clips, inputs, width, height)
        output = probe_media_sync(merged, ffprobe_bin=ffprobe)
        if (output.fps, output.vcodec, output.acodec) != (30.0, 'h264', 'aac'):
            raise MuseError(
                'MUSE_SYNTHESIS_FAILED', '成片未达到 30fps / H.264 / AAC 格式'
            )
        write_bytes_atomic_sync(srt, _subtitles(store, clips, inputs))
        write_json_atomic_sync(
            quality, _quality_report(inputs, output, resolution)
        )
        os.replace(merged, video)
    return MuseMergeState(
        status='done',
        video_file=video.relative_to(store.root).as_posix(),
        srt_file=srt.relative_to(store.root).as_posix(),
        quality_report_file=quality.relative_to(store.root).as_posix(),
        total_duration=output.duration,
        width=output.width,
        height=output.height,
    ), inputs
