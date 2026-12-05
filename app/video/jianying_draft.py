"""JianYing / CapCut draft generation (ported from TikTok Workbench).

Builds an editable draft (video + voiceover + de-overlapped SRT subtitles)
and a .zip package. Editor directories are detected only where known; extra
directories can be supplied via ``JIANYING_DRAFT_DIRS`` (os.pathsep separated).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import threading
import zipfile

try:
    import pyJianYingDraft
except ImportError:
    _JY_DRAFT = None
else:
    _JY_DRAFT = pyJianYingDraft

_DRAFT_LOCK = threading.Lock()


def parse_srt_time(ts: str) -> int:
    h, m, s = ts.strip().split(':')
    s, ms = s.split(',')
    return (int(h) * 3600 + int(m) * 60 + int(s)) * 1000000 + int(ms) * 1000


def format_srt_time(us: int) -> str:
    total_ms = us // 1000
    ms = total_ms % 1000
    total_s = total_ms // 1000
    s = total_s % 60
    total_m = total_s // 60
    m = total_m % 60
    h = total_m // 60
    return f'{h:02d}:{m:02d}:{s:02d},{ms:03d}'


def sanitize_srt_text(content: str) -> str:
    """Remove small overlaps between adjacent cues that break track layout."""
    pattern = re.compile(
        r'(\d+)\s*\n(\d{2}:\d{2}:\d{2},\d{3})\s*-->\s*'
        r'(\d{2}:\d{2}:\d{2},\d{3})\s*\n(.*?)(?=\n\s*\d+\s*\n|\Z)',
        re.DOTALL,
    )
    matches = pattern.findall(content)
    if not matches:
        return content

    cues = []
    for idx, start_str, end_str, text in matches:
        cues.append({
            'index': int(idx),
            'start': parse_srt_time(start_str),
            'end': parse_srt_time(end_str),
            'text': text.strip(),
        })

    for i in range(len(cues) - 1):
        curr = cues[i]
        next_cue = cues[i + 1]
        if curr['end'] >= next_cue['start']:
            curr['end'] = max(curr['start'] + 100000, next_cue['start'] - 20000)

    lines = []
    for i, c in enumerate(cues, 1):
        lines.append(
            f'{i}\n{format_srt_time(c["start"])} --> {format_srt_time(c["end"])}\n{c["text"]}\n'
        )
    return '\n'.join(lines)


def sanitize_srt_file(
    raw_srt_path: str | Path, clean_srt_path: str | Path
) -> str:
    raw = Path(raw_srt_path)
    if not raw.exists():
        return ''
    content = raw.read_text(encoding='utf-8')
    cleaned = sanitize_srt_text(content)
    out = Path(clean_srt_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(cleaned, encoding='utf-8')
    return str(out)


def get_installed_draft_dirs() -> list[tuple[str, str]]:
    """Detect JianYing/CapCut draft folders on this machine (no fabrication)."""
    targets: list[tuple[str, str]] = []
    local_app_data = os.environ.get('LOCALAPPDATA', '')
    if local_app_data:
        for app_name, folder in (
            ('JianYingPro', 'JianyingPro'),
            ('CapCut', 'CapCut'),
        ):
            path = os.path.join(
                local_app_data,
                folder,
                'User Data',
                'Projects',
                'com.lveditor.draft',
            )
            if os.path.isdir(path):
                targets.append((app_name, path))
    movies = Path.home() / 'Movies'
    for app_name, folder in (
        ('JianYingPro', 'JianyingPro'),
        ('CapCut', 'CapCut'),
    ):
        mac_path = (
            movies / folder / 'User Data' / 'Projects' / 'com.lveditor.draft'
        )
        if mac_path.is_dir():
            targets.append((app_name, str(mac_path)))
    if movies.is_dir():
        for path in movies.glob('*Drafts'):
            lowered = path.name.lower()
            if path.is_dir() and ('jianying' in lowered or 'capcut' in lowered):
                targets.append((
                    'JianYingPro' if 'jianying' in lowered else 'CapCut',
                    str(path),
                ))
    extra = os.environ.get('JIANYING_DRAFT_DIRS', '')
    for item in extra.split(os.pathsep):
        item = item.strip()
        if item and os.path.isdir(item):
            targets.append(('Custom', item))
    return targets


def ensure_mac_draft_info(draft_dir: str | Path) -> None:
    """Mirror ``draft_content.json`` to ``draft_info.json`` for macOS editors.

    The macOS editor reads ``draft_info.json``; the library only writes
    ``draft_content.json``. Never overwrites an existing ``draft_info.json``.
    """
    root = Path(draft_dir)
    content = root / 'draft_content.json'
    info = root / 'draft_info.json'
    if not content.is_file() or info.exists():
        return
    shutil.copyfile(content, info)


def zip_directory(folder_path: str | Path, output_zip: str | Path) -> str:
    folder_path = Path(folder_path)
    output_zip = Path(output_zip)
    output_zip.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output_zip, 'w', zipfile.ZIP_DEFLATED) as zipf:
        for root, _, files in os.walk(folder_path):
            for file in files:
                file_path = Path(root) / file
                zipf.write(file_path, file_path.relative_to(folder_path))
    return str(output_zip)


def grouped_muse_asset(
    project_dir: str | Path, filename: str, state_key: str
) -> str | None:
    """Return a completed Muse group's asset, or '' when the gate is not met."""
    project_dir = Path(project_dir)
    try:
        state = (
            json.loads(
                (project_dir / 'project.json').read_text(encoding='utf-8')
            ).get('muse')
            or {}
        )
    except (OSError, ValueError):
        return None
    group = state.get('group')
    if not group:
        return None
    group_id = group.get('id', '')
    merge = state.get('merge') or {}
    if (
        group.get('status') != 'completed'
        or merge.get('status') != 'done'
        or not re.fullmatch(r'vgrp_[a-fA-F0-9]{32}', group_id)
    ):
        return ''
    expected = f'stage7/muse-groups/{group_id}/{filename}'
    if merge.get(state_key) != expected:
        return ''
    path = project_dir / expected
    return str(path.resolve()) if path.is_file() else ''


def find_video_asset(project_dir: str | Path, mode: str = 'auto') -> str:
    project_dir = Path(project_dir)
    stage7_dir = project_dir / 'stage7'
    if mode == 'muse':
        grouped = grouped_muse_asset(
            project_dir, 'merged-video.mp4', 'videoFile'
        )
        if grouped is not None:
            return grouped
        for folder in (stage7_dir, project_dir):
            video = folder / 'merged-video.mp4'
            if (
                video.is_file()
                and video.resolve().is_relative_to(project_dir.resolve())
                and (folder / 'merged-subtitles.srt').is_file()
            ):
                return str(video.resolve())
        return ''
    manifest = project_dir / 'project.json'
    if manifest.is_file():
        state = json.loads(manifest.read_text(encoding='utf-8'))
        selected = (state.get('video') or {}).get('rel_path')
        if not selected:
            remote = (state.get('remote_tasks') or {}).get('stage7') or {}
            if (
                remote.get('provider') == 'stage7_remote'
                and remote.get('status') == 'completed'
            ):
                selected = remote.get('output_path')
        if selected:
            target = (project_dir / selected).resolve()
            if target.is_relative_to(stage7_dir.resolve()) and target.is_file():
                return str(target)
            return ''
    if stage7_dir.is_dir():
        merged = stage7_dir / 'merged-video.mp4'
        if merged.exists():
            return str(merged.resolve())
        mp4_files = [
            p
            for p in stage7_dir.glob('*.mp4')
            if p.is_file() and not p.name.startswith('muse-seg')
        ]
        if len(mp4_files) == 1 and mp4_files[0].resolve().is_relative_to(
            project_dir.resolve()
        ):
            return str(mp4_files[0].resolve())
        if mp4_files:
            return ''
    source_mp4 = project_dir / 'source.mp4'
    if source_mp4.exists():
        return str(source_mp4.resolve())
    return ''


def find_audio_asset(project_dir: str | Path, mode: str = 'auto') -> str:
    if mode == 'muse':
        return ''
    project_dir = Path(project_dir)
    for candidate in (
        project_dir / 'audio' / 'voiceover.mp3',
        project_dir / 'voiceover.mp3',
        project_dir / 'audio.wav',
    ):
        if candidate.exists():
            return str(candidate.resolve())
    return ''


def find_srt_asset(project_dir: str | Path, mode: str = 'auto') -> str:
    project_dir = Path(project_dir)
    if mode == 'muse':
        grouped = grouped_muse_asset(
            project_dir, 'merged-subtitles.srt', 'srtFile'
        )
        if grouped is not None:
            return grouped
    candidates = [
        project_dir / 'stage7' / 'merged-subtitles.srt',
        project_dir / 'merged-subtitles.srt',
        project_dir / 'audio' / 'voiceover.srt',
        project_dir / 'voiceover.srt',
    ]
    for candidate in candidates:
        if candidate.exists():
            return str(candidate.resolve())
    return ''


def get_canvas_size(ratio: str) -> tuple[int, int]:
    r = (ratio or '').strip().lower()
    if r in ('16:9', '16/9', 'landscape'):
        return 1920, 1080
    if r in ('1:1', '1/1', 'square'):
        return 1080, 1080
    if r in ('3:4', '3/4', 'portrait'):
        return 1080, 1440
    return 1080, 1920


def _validated_draft_name(value: str) -> str:
    name = (value or '').strip()
    if (
        not name
        or name in {'.', '..'}
        or '/' in name
        or '\\' in name
        or '\x00' in name
        or Path(name).is_absolute()
    ):
        raise ValueError('draft_name must be a single safe path component')
    return name


def generate_draft(
    project_dir: str | Path,
    draft_name: str,
    *,
    mode: str = 'auto',
    ratio: str = '9:16',
    install_into_editor: bool = False,
    allow_replace: bool = False,
) -> dict:
    """Create a draft + zip without overwriting unless explicitly allowed."""
    draft_name = _validated_draft_name(draft_name)
    if _JY_DRAFT is None:
        raise RuntimeError(
            'pyJianYingDraft is not installed; install the "video" extra to '
            'enable JianYing/CapCut draft export'
        )
    draft = _JY_DRAFT

    project_dir = Path(project_dir).resolve()
    video_path = find_video_asset(project_dir, mode=mode)
    audio_path = find_audio_asset(project_dir, mode=mode)
    raw_srt_path = find_srt_asset(project_dir, mode=mode)
    if not video_path:
        raise FileNotFoundError(
            f'项目 {project_dir} 中未找到可用于排轨的视频文件 (模式={mode})'
        )

    drafts_root = project_dir / 'drafts'
    drafts_root.mkdir(parents=True, exist_ok=True)
    draft_path = drafts_root / draft_name
    zip_path = drafts_root / f'{draft_name}.zip'
    if not allow_replace and (draft_path.exists() or zip_path.exists()):
        raise FileExistsError(f'草稿已存在，未覆盖: {draft_name}')
    folder = draft.DraftFolder(str(drafts_root))
    width, height = get_canvas_size(ratio)
    clean_srt = ''
    if raw_srt_path and os.path.exists(raw_srt_path):
        clean_srt = str(drafts_root / f'{draft_name}_clean.srt')
        sanitize_srt_file(raw_srt_path, clean_srt)

    # pyJianYingDraft invokes pymediainfo (libmediainfo C DLL), which is not
    # thread-safe across concurrent batch workers.
    with _DRAFT_LOCK:
        script = folder.create_draft(
            draft_name,
            width=width,
            height=height,
            fps=30,
            allow_replace=allow_replace,
        )
        script.append_track(draft.TrackSpec(draft.TrackType.video, 'MainVideo'))
        video_mat = draft.VideoMaterial(video_path)
        video_seg = draft.VideoSegment(
            video_mat, draft.Timerange(0, video_mat.duration)
        )
        script.add_segment(video_seg, 'MainVideo')

        if audio_path and os.path.exists(audio_path):
            script.append_track(
                draft.TrackSpec(draft.TrackType.audio, 'Voiceover')
            )
            audio_mat = draft.AudioMaterial(audio_path)
            audio_seg = draft.AudioSegment(
                audio_mat, draft.Timerange(0, audio_mat.duration)
            )
            script.add_segment(audio_seg, 'Voiceover')

        if clean_srt:
            style = draft.TextStyle(
                color=(1.0, 0.95, 0.0),
                size=6.0,
                bold=True,
                align=1,
                auto_wrapping=True,
            )
            clip = draft.ClipSettings(transform_y=-0.7)
            script.import_srt(
                clean_srt,
                track_name='Subtitles',
                text_style=style,
                clip_settings=clip,
            )

        script.save()
    ensure_mac_draft_info(draft_path)
    zip_directory(draft_path, zip_path)

    copied_targets: list[str] = []
    skipped_targets: list[str] = []
    if install_into_editor:
        for app_name, app_draft_root in get_installed_draft_dirs():
            target_draft_path = Path(app_draft_root) / draft_name
            if target_draft_path.exists():
                skipped_targets.append(app_name)
                continue
            try:
                shutil.copytree(draft_path, target_draft_path)
                copied_targets.append(app_name)
            except OSError:
                skipped_targets.append(app_name)

    return {
        'ok': True,
        'draft_name': draft_name,
        'draft_path': str(draft_path),
        'zip_path': str(zip_path),
        'video': video_path,
        'audio': audio_path,
        'subtitles': clean_srt or raw_srt_path,
        'copied_targets': copied_targets,
        'skipped_targets': skipped_targets,
        'summary_json': draft_summary_json({
            'draft_name': draft_name,
            'has_video': bool(video_path),
            'has_audio': bool(audio_path),
            'has_subtitles': bool(clean_srt or raw_srt_path),
            'copied_targets': copied_targets,
            'skipped_targets': skipped_targets,
        }),
    }


def draft_summary_json(result: dict) -> str:
    return json.dumps(result, ensure_ascii=False)
