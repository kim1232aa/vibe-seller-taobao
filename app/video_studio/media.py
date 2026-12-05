"""Cross-platform FFmpeg / ffprobe media probing and short-video synthesis."""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import uuid

from app.video_studio import VideoStudioError
from app.video_studio.schemas import MediaMetadataOut

_COMMON_UNIX_BIN_DIRS = (
    Path('/opt/homebrew/bin'),
    Path('/usr/local/bin'),
    Path('/usr/bin'),
)


def subprocess_no_window_kwargs() -> dict[str, int]:
    """Hide console windows on Windows without affecting macOS/Linux."""
    if os.name == 'nt':
        flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        if flags:
            return {'creationflags': flags}
    return {}


def _exe_names(base: str) -> tuple[str, ...]:
    if os.name == 'nt':
        return (f'{base}.exe', base)
    return (base, f'{base}.exe')


def _resolve_binary_from_env(
    env_names: tuple[str, ...], binary_name: str
) -> str | None:
    for env_name in env_names:
        raw = os.environ.get(env_name, '').strip()
        if not raw:
            continue
        cand = Path(raw)
        if cand.is_dir():
            for exe in _exe_names(binary_name):
                inner = cand / exe
                if inner.is_file():
                    return str(inner)
        if cand.is_file():
            return str(cand)
        found = shutil.which(raw)
        if found:
            return found
        raise VideoStudioError(
            f'{binary_name.upper()}_UNAVAILABLE',
            f'环境变量 {env_name} 指向的 {binary_name} 不可用：{raw}',
            status_code=503,
        )
    return None


def resolve_ffmpeg_bin() -> str:
    """Resolve ffmpeg binary from env vars, PATH, or standard install dirs."""
    from_env = _resolve_binary_from_env(
        ('VIDEO_STUDIO_FFMPEG_BIN', 'FFMPEG_BIN', 'FFMPEG_PATH'), 'ffmpeg'
    )
    if from_env:
        return from_env
    found = shutil.which('ffmpeg')
    if found:
        return found
    for bin_dir in _COMMON_UNIX_BIN_DIRS:
        for exe in _exe_names('ffmpeg'):
            cand = bin_dir / exe
            if cand.is_file():
                return str(cand)
    raise VideoStudioError(
        'FFMPEG_UNAVAILABLE',
        '未找到 ffmpeg 可执行文件，请安装 ffmpeg 或设置 FFMPEG_BIN 环境变量',
        status_code=503,
    )


def resolve_ffprobe_bin() -> str:
    """Resolve ffprobe from env vars, ffmpeg sibling dir, PATH, or std dirs."""
    from_env = _resolve_binary_from_env(
        ('VIDEO_STUDIO_FFPROBE_BIN', 'FFPROBE_BIN', 'FFPROBE_PATH'), 'ffprobe'
    )
    if from_env:
        return from_env

    # Check sibling of configured ffmpeg env path before PATH
    for env_name in ('VIDEO_STUDIO_FFMPEG_BIN', 'FFMPEG_BIN', 'FFMPEG_PATH'):
        raw_ffmpeg = os.environ.get(env_name, '').strip()
        if raw_ffmpeg:
            ffmpeg_path = Path(raw_ffmpeg)
            parent = ffmpeg_path if ffmpeg_path.is_dir() else ffmpeg_path.parent
            for exe in _exe_names('ffprobe'):
                sibling = parent / exe
                if sibling.is_file():
                    return str(sibling)

    found = shutil.which('ffprobe')
    if found:
        return found
    for bin_dir in _COMMON_UNIX_BIN_DIRS:
        for exe in _exe_names('ffprobe'):
            cand = bin_dir / exe
            if cand.is_file():
                return str(cand)
    raise VideoStudioError(
        'FFPROBE_UNAVAILABLE',
        '未找到 ffprobe 可执行文件，请安装 ffprobe 或设置 FFPROBE_BIN 环境变量',
        status_code=503,
    )


def _parse_rate(value: object) -> float | None:
    if value is None:
        return None
    parts = str(value).strip().split('/')
    if not parts or len(parts) > 2:
        return None
    try:
        numerator = float(parts[0])
        denominator = float(parts[1]) if len(parts) == 2 else 1.0
    except ValueError:
        return None
    if denominator == 0:
        return None
    rate = numerator / denominator
    if not math.isfinite(rate) or rate <= 0:
        return None
    return round(rate, 3)


def normalize_probe_payload(
    raw_json: bytes | str,
    size_bytes: int,
) -> MediaMetadataOut:
    """Normalize ffprobe JSON output (strict video stream gate, matches probe.go)."""
    try:
        payload = json.loads(raw_json)
    except ValueError as exc:
        raise VideoStudioError(
            'MEDIA_PROBE_FAILED', '媒体探测结果无效', status_code=500
        ) from exc
    if not isinstance(payload, dict):
        raise VideoStudioError(
            'MEDIA_PROBE_FAILED', '媒体探测结果无效', status_code=500
        )

    streams = payload.get('streams') or []
    fmt = payload.get('format') or {}
    video = next(
        (
            s
            for s in streams
            if isinstance(s, dict) and s.get('codec_type') == 'video'
        ),
        None,
    )
    audio = next(
        (
            s
            for s in streams
            if isinstance(s, dict) and s.get('codec_type') == 'audio'
        ),
        None,
    )

    if video is None:
        raise VideoStudioError(
            'VIDEO_STREAM_MISSING', '文件中没有可读视频流', status_code=400
        )

    width = int(video.get('width') or 0)
    height = int(video.get('height') or 0)
    if width <= 0 or height <= 0:
        raise VideoStudioError(
            'VIDEO_STREAM_MISSING', '视频尺寸无效', status_code=400
        )

    duration_raw = fmt.get('duration') or video.get('duration') or ''
    try:
        duration = float(duration_raw)
    except (TypeError, ValueError):
        duration = -1.0
    if not math.isfinite(duration) or duration < 0:
        raise VideoStudioError(
            'MEDIA_PROBE_FAILED',
            '无法读取视频时长',
            status_code=500,
            retryable=True,
        )

    fps = _parse_rate(video.get('avg_frame_rate')) or _parse_rate(
        video.get('r_frame_rate')
    )
    g = math.gcd(width, height) or 1
    aspect = f'{width // g}:{height // g}'

    return MediaMetadataOut(
        duration=round(duration, 3),
        width=width,
        height=height,
        fps=fps,
        aspect=aspect,
        vcodec=str(video.get('codec_name') or ''),
        acodec=str(audio.get('codec_name') or '') if audio else '',
        has_audio=audio is not None,
        size_bytes=max(0, int(size_bytes)),
    )


def _run_ffprobe_sync(
    path: Path, *, ffprobe_bin: str | None = None, timeout_s: float = 30.0
) -> bytes:
    if not path.is_file():
        raise VideoStudioError(
            'FILE_NOT_FOUND', f'媒体文件不存在：{path}', status_code=404
        )
    bin_path = ffprobe_bin or resolve_ffprobe_bin()
    cmd = [
        bin_path,
        '-v',
        'error',
        '-print_format',
        'json',
        '-show_format',
        '-show_streams',
        str(path),
    ]
    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            timeout=timeout_s,
            check=False,
            **subprocess_no_window_kwargs(),
        )
    except FileNotFoundError as exc:
        raise VideoStudioError(
            'FFPROBE_UNAVAILABLE', 'ffprobe 不可用', status_code=503
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise VideoStudioError(
            'MEDIA_PROBE_TIMEOUT',
            '媒体探测超时',
            status_code=504,
            retryable=True,
        ) from exc
    except OSError as exc:
        raise VideoStudioError(
            'MEDIA_PROBE_FAILED',
            '媒体探测失败',
            status_code=500,
            retryable=True,
            upstream_message=str(exc),
        ) from exc

    if res.returncode != 0:
        err_msg = res.stderr.decode('utf-8', 'replace').strip()
        raise VideoStudioError(
            'MEDIA_PROBE_FAILED',
            '媒体探测失败',
            status_code=500,
            retryable=True,
            upstream_message=err_msg,
        )
    return res.stdout


def probe_media_sync(
    media_path: str | Path,
    *,
    ffprobe_bin: str | None = None,
    timeout_s: float = 30.0,
) -> MediaMetadataOut:
    """Run ffprobe on a video file; enforces video stream gate unconditionally."""
    path = Path(media_path)
    stdout = _run_ffprobe_sync(path, ffprobe_bin=ffprobe_bin, timeout_s=timeout_s)
    return normalize_probe_payload(stdout, path.stat().st_size)


def probe_audio_duration_sync(
    audio_path: str | Path,
    *,
    ffprobe_bin: str | None = None,
    timeout_s: float = 30.0,
) -> float:
    """Internal audio-only duration helper for TTS MP3 timing (never probes video)."""
    path = Path(audio_path)
    stdout = _run_ffprobe_sync(path, ffprobe_bin=ffprobe_bin, timeout_s=timeout_s)
    try:
        payload = json.loads(stdout)
    except ValueError as exc:
        raise VideoStudioError(
            'MEDIA_PROBE_FAILED', '音频探测结果无效', status_code=500
        ) from exc
    streams = (payload.get('streams') or []) if isinstance(payload, dict) else []
    fmt = (payload.get('format') or {}) if isinstance(payload, dict) else {}
    audio = next(
        (
            s
            for s in streams
            if isinstance(s, dict) and s.get('codec_type') == 'audio'
        ),
        None,
    )
    if audio is None:
        raise VideoStudioError(
            'AUDIO_STREAM_MISSING', '音频文件中没有可读音频流', status_code=400
        )
    dur_raw = fmt.get('duration') or audio.get('duration') or ''
    try:
        duration = float(dur_raw)
    except (TypeError, ValueError):
        duration = -1.0
    if not math.isfinite(duration) or duration < 0:
        raise VideoStudioError(
            'MEDIA_PROBE_FAILED',
            '无法读取音频时长',
            status_code=500,
            retryable=True,
        )
    return round(duration, 3)


def resolve_canvas_dimensions(
    aspect_ratio: str, resolution: str = '1080p'
) -> tuple[int, int]:
    """Return even (width, height) matching aspect_ratio & resolution tier."""
    table: dict[tuple[str, str], tuple[int, int]] = {
        ('3:4', '1080p'): (1080, 1440),
        ('3:4', '720p'): (720, 960),
        ('3:4', '480p'): (480, 640),
        ('1:1', '1080p'): (1080, 1080),
        ('1:1', '720p'): (720, 720),
        ('1:1', '480p'): (480, 480),
        ('9:16', '1080p'): (1080, 1920),
        ('9:16', '720p'): (720, 1280),
        ('9:16', '480p'): (480, 854),
    }
    key = (aspect_ratio.strip(), resolution.strip())
    if key not in table:
        raise VideoStudioError(
            'UNSUPPORTED_ASPECT_RATIO',
            f'不支持的视频画幅或清晰度：{aspect_ratio} / {resolution}',
            status_code=400,
        )
    return table[key]


def compose_video_sync(
    image_segments: list[tuple[Path, float]],
    output_path: Path,
    *,
    aspect_ratio: str = '3:4',
    resolution: str = '1080p',
    fps: int = 30,
    audio_path: Path | None = None,
    include_audio: bool = True,
    ffmpeg_bin: str | None = None,
    ffprobe_bin: str | None = None,
    timeout_s: float = 180.0,
) -> tuple[Path, MediaMetadataOut]:
    """Synthesize confirmed images (+ optional MP3) into an MP4 via FFmpeg."""
    if not image_segments:
        raise VideoStudioError(
            'NO_CONFIRMED_IMAGES',
            '至少需要 1 张已确认的商品图片才能合成视频',
            status_code=400,
        )
    for img_path, _dur in image_segments:
        if not img_path.is_file():
            raise VideoStudioError(
                'ASSET_FILE_MISSING',
                f'图片文件不存在：{img_path.name}',
                status_code=404,
            )

    ff_bin = ffmpeg_bin or resolve_ffmpeg_bin()
    probe_bin = ffprobe_bin or resolve_ffprobe_bin()
    width, height = resolve_canvas_dimensions(aspect_ratio, resolution)

    durations = [max(0.5, float(dur)) for _p, dur in image_segments]
    has_usable_audio = (
        include_audio and audio_path is not None and audio_path.is_file()
    )
    if has_usable_audio and audio_path is not None:
        audio_duration = probe_audio_duration_sync(
            audio_path, ffprobe_bin=probe_bin
        )
        total_vid = sum(durations)
        if audio_duration > total_vid and total_vid > 0:
            extra = (audio_duration - total_vid) + 0.15
            durations[-1] += extra

    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_out = output_path.with_name(
        f'.{output_path.stem}.{uuid.uuid4().hex[:8]}.tmp.mp4'
    )

    cmd: list[str] = [ff_bin, '-y']
    for (img_path, _), dur in zip(image_segments, durations, strict=True):
        cmd.extend(['-loop', '1', '-t', f'{dur:.3f}', '-i', str(img_path)])
    if has_usable_audio and audio_path is not None:
        cmd.extend(['-i', str(audio_path)])

    filter_parts: list[str] = []
    concat_inputs: list[str] = []
    for idx in range(len(image_segments)):
        filter_parts.append(
            f'[{idx}:v]scale={width}:{height}:'
            'force_original_aspect_ratio=decrease,'
            f'pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=white,'
            f'setsar=1,fps={fps},format=yuv420p[v{idx}]'
        )
        concat_inputs.append(f'[v{idx}]')
    filter_parts.append(
        f'{"".join(concat_inputs)}concat=n={len(image_segments)}:v=1:a=0[vout]'
    )

    cmd.extend([
        '-filter_complex',
        ';'.join(filter_parts),
        '-map',
        '[vout]',
        '-c:v',
        'libx264',
        '-preset',
        'veryfast',
        '-crf',
        '17',
        '-maxrate',
        '2.5M',
        '-bufsize',
        '5M',
        '-pix_fmt',
        'yuv420p',
        '-movflags',
        '+faststart',
    ])
    if has_usable_audio:
        cmd.extend(['-map', f'{len(image_segments)}:a', '-c:a', 'aac', '-b:a', '128k'])
    cmd.append(str(tmp_out))

    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            timeout=timeout_s,
            check=False,
            **subprocess_no_window_kwargs(),
        )
    except FileNotFoundError as exc:
        tmp_out.unlink(missing_ok=True)
        raise VideoStudioError(
            'FFMPEG_UNAVAILABLE', 'ffmpeg 不可用', status_code=503
        ) from exc
    except subprocess.TimeoutExpired as exc:
        tmp_out.unlink(missing_ok=True)
        raise VideoStudioError(
            'VIDEO_COMPOSE_TIMEOUT', 'FFmpeg 视频合成超时', status_code=504
        ) from exc
    except OSError as exc:
        tmp_out.unlink(missing_ok=True)
        raise VideoStudioError(
            'VIDEO_COMPOSE_FAILED',
            f'启动 FFmpeg 失败：{exc}',
            status_code=500,
        ) from exc

    if res.returncode != 0 or not tmp_out.is_file() or tmp_out.stat().st_size <= 0:
        err_tail = res.stderr.decode('utf-8', 'replace').strip()[-320:]
        tmp_out.unlink(missing_ok=True)
        raise VideoStudioError(
            'VIDEO_COMPOSE_FAILED',
            f'FFmpeg 合成视频失败：{err_tail or f"exit {res.returncode}"}',
            status_code=500,
        )

    os.replace(tmp_out, output_path)
    meta = probe_media_sync(output_path, ffprobe_bin=probe_bin)
    return output_path, meta
