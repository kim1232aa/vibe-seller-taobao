"""Acoustic analysis wiring (via app.main_3_4.acoustic) & Muse group import."""

from __future__ import annotations

import asyncio
from pathlib import Path
import re
import tempfile
from typing import Any
import uuid

from app.main_3_4 import acoustic
from app.video_studio import VideoStudioError
from app.video_studio.media import (
    probe_audio_duration_sync,
    probe_media_sync,
    resolve_ffmpeg_bin,
)
from app.video_studio.safe_paths import (
    ALLOWED_MEDIA_EXTS,
    contain_safe_local_file,
    sanitize_project_id,
    validate_safe_local_media_path,
)
from app.video_studio.schemas import (
    AcousticAnalysisResponse,
    AcousticSegmentIn,
    AcousticSentenceOut,
    AnalyzeAcousticRequest,
    AnalyzeProjectAcousticRequest,
    ImportMuseLocalRequest,
    VideoProjectOut,
)
from app.video_studio.storage import (
    get_project_sync,
    now_iso,
    project_dir,
    resolve_project_file_sync,
    update_project_sync,
    write_bytes_atomic_sync,
)

MAX_MEDIA_UPLOAD_BYTES = 80 * 1024 * 1024
_SRT_BLOCK_RE = re.compile(
    r'(\d+)\s*\n(\d{2}:\d{2}:\d{2}[,.]\d{3})\s*-->\s*'
    r'(\d{2}:\d{2}:\d{2}[,.]\d{3})\s*\n(.*?)(?=\n\s*\d+\s*\n|\Z)',
    re.DOTALL,
)
_MUSE_GROUP_ID_RE = re.compile(r'^vgrp_[a-fA-F0-9]{32}$')
_ALLOWED_SRT_EXTS = frozenset({'.srt'})


def _srt_ts_to_seconds(ts: str) -> float:
    norm = ts.strip().replace(',', '.')
    h, m, s = norm.split(':')
    return int(h) * 3600 + int(m) * 60 + float(s)


def parse_srt_segments_sync(srt_text: str) -> list[dict[str, Any]]:
    """Parse SRT subtitle blocks into acoustic segment dicts."""
    segments: list[dict[str, Any]] = []
    for _idx, start_str, end_str, text in _SRT_BLOCK_RE.findall(srt_text or ''):
        start = _srt_ts_to_seconds(start_str)
        end = _srt_ts_to_seconds(end_str)
        if end <= start:
            end = start + 0.5
        clean_line = ' '.join(ln.strip() for ln in text.splitlines() if ln.strip())
        segments.append({'start': start, 'end': end, 'text': clean_line})
    return segments


def build_uniform_segments(
    duration_sec: float, slice_seconds: float = 3.0
) -> list[dict[str, Any]]:
    """Split media duration into fixed windows when no SRT is provided."""
    total = max(0.5, float(duration_sec))
    step = max(0.5, float(slice_seconds))
    segments: list[dict[str, Any]] = []
    cur = 0.0
    while cur < total - 0.05:
        nxt = min(total, round(cur + step, 3))
        if nxt <= cur:
            break
        segments.append({'start': round(cur, 3), 'end': nxt, 'text': ''})
        cur = nxt
    if not segments:
        segments.append({'start': 0.0, 'end': total, 'text': ''})
    return segments


def _probe_duration_any_sync(media_path: Path) -> float:
    try:
        return probe_media_sync(media_path).duration
    except VideoStudioError as vid_err:
        if vid_err.code == 'VIDEO_STREAM_MISSING':
            return probe_audio_duration_sync(media_path)
        raise


def build_acoustic_summary(report: dict[str, Any], duration_sec: float) -> str:
    """Format concise acoustic pacing summary suitable for script reference."""
    sentences = report.get('sentences') or []
    dialogue_type = str(report.get('dialogue_type') or '未知')
    if not sentences:
        return f'对白模式：{dialogue_type}，总时长 {duration_sec:.1f}s'
    f0s = [float(s.get('f0_hz') or 0) for s in sentences if (s.get('f0_hz') or 0) > 0]
    avg_f0 = round(sum(f0s) / len(f0s), 1) if f0s else 0.0
    paces = [str(s.get('speech_pace') or '') for s in sentences if s.get('speech_pace')]
    pace_desc = '/'.join(dict.fromkeys(paces)) or '未知'
    genders = '/'.join(
        dict.fromkeys(str(s.get('gender') or '') for s in sentences if s.get('gender'))
    )
    parts = [
        f'模式：{dialogue_type}',
        f'分句：{len(sentences)} 句（时长 {duration_sec:.1f}s）',
        f'声线：{genders or "未识别"}' + (f'（均值 {avg_f0} Hz）' if avg_f0 > 0 else ''),
        f'语速节奏：{pace_desc}',
    ]
    return '；'.join(parts)


def _resolve_segments_sync(
    media_path: Path,
    duration_sec: float,
    *,
    raw_segments: list[AcousticSegmentIn] | None = None,
    srt_text: str = '',
    slice_seconds: float = 3.0,
) -> list[dict[str, Any]]:
    if raw_segments:
        return [
            {'start': s.start, 'end': s.end, 'text': s.text}
            for s in raw_segments
        ]
    if srt_text.strip():
        parsed = parse_srt_segments_sync(srt_text)
        if parsed:
            return parsed
    sidecar_srt = media_path.with_suffix('.srt')
    if sidecar_srt.is_file():
        parsed = parse_srt_segments_sync(
            sidecar_srt.read_text(encoding='utf-8', errors='replace')
        )
        if parsed:
            return parsed
    return build_uniform_segments(duration_sec, slice_seconds=slice_seconds)


def _analyze_media_path_sync(
    media_path: Path,
    *,
    source_name: str,
    raw_segments: list[AcousticSegmentIn] | None = None,
    srt_text: str = '',
    slice_seconds: float = 3.0,
    project_id: str | None = None,
) -> AcousticAnalysisResponse:
    duration = _probe_duration_any_sync(media_path)
    segments = _resolve_segments_sync(
        media_path,
        duration,
        raw_segments=raw_segments,
        srt_text=srt_text,
        slice_seconds=slice_seconds,
    )
    ff_bin = resolve_ffmpeg_bin()
    report = acoustic.analyze_audio_acoustics(
        str(media_path), segments, ffmpeg_bin=ff_bin
    )
    if report is None:
        raise VideoStudioError(
            'ACOUSTIC_ANALYSIS_FAILED',
            '未能从该音视频文件提取有效 16kHz PCM 音频流（请确认文件包含音轨且 ffmpeg 可用）',
            status_code=422,
        )
    summary = build_acoustic_summary(report, duration)
    out = AcousticAnalysisResponse(
        source_name=source_name,
        duration_sec=duration,
        has_dialogue=bool(report.get('has_dialogue')),
        dialogue_type=str(report.get('dialogue_type') or '未知'),
        sentences=[
            AcousticSentenceOut.model_validate(s)
            for s in (report.get('sentences') or [])
        ],
        summary=summary,
        project_id=project_id,
    )
    if project_id:
        clean_pid = sanitize_project_id(project_id)
        payload = out.model_dump(mode='json')
        update_project_sync(
            clean_pid,
            lambda p: p.model_copy(update={'acoustic_analysis': payload}),
        )
    return out


async def analyze_local_media_acoustics(
    req: AnalyzeAcousticRequest,
) -> AcousticAnalysisResponse:
    """Analyze a safe local audio/video file via app.main_3_4.acoustic."""
    safe_path = await asyncio.to_thread(validate_safe_local_media_path, req.path)
    if req.project_id:
        await asyncio.to_thread(get_project_sync, req.project_id)
    return await asyncio.to_thread(
        _analyze_media_path_sync,
        safe_path,
        source_name=safe_path.name,
        raw_segments=req.segments,
        srt_text=req.srt_text,
        slice_seconds=req.slice_seconds,
        project_id=req.project_id,
    )


def _write_temp_and_analyze_sync(
    filename: str,
    raw_bytes: bytes,
    *,
    srt_text: str = '',
    raw_segments: list[AcousticSegmentIn] | None = None,
    slice_seconds: float = 3.0,
    project_id: str | None = None,
) -> AcousticAnalysisResponse:
    suffix = Path(filename or 'media.mp4').suffix.lower()
    if suffix not in ALLOWED_MEDIA_EXTS:
        raise VideoStudioError(
            'UNSUPPORTED_FILE_TYPE',
            f'不支持的音视频格式 {suffix or "(无)"}',
            status_code=400,
        )
    with tempfile.TemporaryDirectory(prefix='vs_acoustic_') as tmp_dir:
        tmp_file = Path(tmp_dir) / f'input{suffix}'
        tmp_file.write_bytes(raw_bytes)
        return _analyze_media_path_sync(
            tmp_file,
            source_name=Path(filename or f'upload{suffix}').name,
            raw_segments=raw_segments,
            srt_text=srt_text,
            slice_seconds=slice_seconds,
            project_id=project_id,
        )


async def analyze_uploaded_media_acoustics(
    filename: str | None,
    raw_bytes: bytes,
    *,
    srt_text: str = '',
    raw_segments: list[AcousticSegmentIn] | None = None,
    slice_seconds: float = 3.0,
    project_id: str | None = None,
) -> AcousticAnalysisResponse:
    """Analyze an uploaded audio/video file using acoustic.py in a worker thread."""
    if not raw_bytes:
        raise VideoStudioError('EMPTY_MEDIA', '上传的音视频文件为空', status_code=400)
    if len(raw_bytes) > MAX_MEDIA_UPLOAD_BYTES:
        raise VideoStudioError(
            'MEDIA_TOO_LARGE', '音视频文件超过 80MB 上限', status_code=413
        )
    if project_id:
        await asyncio.to_thread(get_project_sync, project_id)
    return await asyncio.to_thread(
        _write_temp_and_analyze_sync,
        filename or 'upload.mp4',
        raw_bytes,
        srt_text=srt_text,
        raw_segments=raw_segments,
        slice_seconds=slice_seconds,
        project_id=project_id,
    )


async def analyze_project_acoustics(
    project_id: str, req: AnalyzeProjectAcousticRequest
) -> AcousticAnalysisResponse:
    """Analyze existing project TTS MP3/SRT or composed video."""
    proj = await asyncio.to_thread(get_project_sync, project_id)
    rel_media: str | None = None
    srt_text = ''
    if req.source == 'tts':
        rel_media = proj.tts.mp3_rel_path
    elif req.source == 'video':
        rel_media = proj.video.rel_path
    else:
        rel_media = proj.tts.mp3_rel_path or proj.video.rel_path

    if not rel_media:
        raise VideoStudioError(
            'MEDIA_NOT_FOUND',
            '该项目尚未生成 TTS 配音或合成视频，请先生成或上传参考音视频分析',
            status_code=404,
        )
    media_path = await asyncio.to_thread(
        resolve_project_file_sync, project_id, rel_media
    )
    if proj.tts.srt_rel_path:
        try:
            srt_path = await asyncio.to_thread(
                resolve_project_file_sync, project_id, proj.tts.srt_rel_path
            )
            srt_text = await asyncio.to_thread(
                srt_path.read_text, encoding='utf-8', errors='replace'
            )
        except VideoStudioError:
            srt_text = ''
    return await asyncio.to_thread(
        _analyze_media_path_sync,
        media_path,
        source_name=media_path.name,
        srt_text=srt_text,
        slice_seconds=req.slice_seconds,
        project_id=project_id,
    )


def _resolve_muse_group_id(raw_group_id: str | None) -> str:
    cleaned = (raw_group_id or '').strip()
    if not cleaned:
        return f'vgrp_{uuid.uuid4().hex}'
    if not _MUSE_GROUP_ID_RE.fullmatch(cleaned):
        raise VideoStudioError(
            'INVALID_MUSE_GROUP_ID',
            f'Muse 分组 ID 格式必须为 vgrp_ + 32 位十六进制字符：{cleaned}',
            status_code=400,
        )
    return cleaned


def _commit_muse_group_sync(
    project_id: str,
    *,
    video_bytes: bytes,
    srt_bytes: bytes | None,
    group_id: str,
) -> VideoProjectOut:
    pdir = project_dir(project_id)
    group_rel = f'stage7/muse-groups/{group_id}'
    video_rel = f'{group_rel}/merged-video.mp4'
    video_dest = pdir / video_rel
    write_bytes_atomic_sync(video_dest, video_bytes)
    try:
        meta = probe_media_sync(video_dest)
    except Exception:
        video_dest.unlink(missing_ok=True)
        raise

    merge_state: dict[str, Any] = {
        'status': 'done',
        'videoFile': video_rel,
        'duration': meta.duration,
        'width': meta.width,
        'height': meta.height,
        'importedAt': now_iso(),
    }
    if srt_bytes is not None and srt_bytes.strip():
        srt_rel = f'{group_rel}/merged-subtitles.srt'
        write_bytes_atomic_sync(pdir / srt_rel, srt_bytes)
        merge_state['srtFile'] = srt_rel

    muse_payload: dict[str, Any] = {
        'source': 'external_import',
        'group': {'id': group_id, 'status': 'completed'},
        'merge': merge_state,
    }
    return update_project_sync(
        project_id,
        lambda p: p.model_copy(
            update={
                'muse': muse_payload,
                'writeback': p.writeback.model_copy(
                    update={'muse_group_id': group_id}
                ),
            }
        ),
    )


async def import_muse_group_upload(
    project_id: str,
    *,
    video_bytes: bytes,
    video_filename: str | None,
    srt_bytes: bytes | None = None,
    group_id: str | None = None,
) -> VideoProjectOut:
    """Import an external Muse merged MP4 (+ optional SRT) into a project."""
    await asyncio.to_thread(get_project_sync, project_id)
    if not video_bytes:
        raise VideoStudioError('EMPTY_VIDEO', '上传的 Muse 成片为空', status_code=400)
    if len(video_bytes) > MAX_MEDIA_UPLOAD_BYTES:
        raise VideoStudioError(
            'MEDIA_TOO_LARGE', 'Muse 视频文件超过 80MB 上限', status_code=413
        )
    suffix = Path(video_filename or 'merged.mp4').suffix.lower()
    if suffix != '.mp4':
        raise VideoStudioError(
            'UNSUPPORTED_FILE_TYPE',
            'Muse 分组成片目前仅支持 .mp4 格式',
            status_code=400,
        )
    gid = _resolve_muse_group_id(group_id)
    return await asyncio.to_thread(
        _commit_muse_group_sync,
        project_id,
        video_bytes=video_bytes,
        srt_bytes=srt_bytes,
        group_id=gid,
    )


async def import_muse_group_local(
    project_id: str, req: ImportMuseLocalRequest
) -> VideoProjectOut:
    """Import an external Muse merged MP4 (+ optional SRT) from a safe local path."""
    await asyncio.to_thread(get_project_sync, project_id)
    gid = _resolve_muse_group_id(req.group_id)

    def _work() -> VideoProjectOut:
        v_path = validate_safe_local_media_path(req.video_path)
        if v_path.suffix.lower() != '.mp4':
            raise VideoStudioError(
                'UNSUPPORTED_FILE_TYPE',
                'Muse 分组成片目前仅支持 .mp4 格式',
                status_code=400,
            )
        video_bytes = v_path.read_bytes()
        srt_bytes: bytes | None = None
        if req.srt_path and req.srt_path.strip():
            s_path = contain_safe_local_file(
                req.srt_path, allowed_exts=_ALLOWED_SRT_EXTS
            )
            srt_bytes = s_path.read_bytes()
        return _commit_muse_group_sync(
            project_id,
            video_bytes=video_bytes,
            srt_bytes=srt_bytes,
            group_id=gid,
        )

    return await asyncio.to_thread(_work)
