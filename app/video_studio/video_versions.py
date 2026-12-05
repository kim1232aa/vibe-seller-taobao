"""Project-scoped receipts for single-project video submissions."""

from __future__ import annotations

import json
from pathlib import Path
import re

from app.video_studio import VideoStudioError, storage
from app.video_studio.schemas import VideoState


def _folder(project_id: str) -> Path:
    root = storage.project_dir(project_id).resolve()
    folder = root / 'stage7' / 'jobs'
    if folder.resolve() != folder:
        raise VideoStudioError(
            'PATH_TRAVERSAL', '视频版本目录无效', status_code=400
        )
    return folder


def read(project_id: str, task_id: str) -> dict | None:
    if not re.fullmatch(r'p7_[0-9a-f]{10}', task_id):
        return None
    path = _folder(project_id) / f'{task_id}.json'
    if not path.is_file() or path.is_symlink():
        return None
    row = json.loads(path.read_text(encoding='utf-8'))
    if row.get('task_id') != task_id:
        raise VideoStudioError(
            'PROJECT_CORRUPT', '出片任务编号不一致', status_code=409
        )
    return row


def save(project_id: str, row: dict) -> None:
    tid = row['task_id']
    if not re.fullmatch(r'p7_[0-9a-f]{10}', tid):
        raise VideoStudioError('INVALID_TASK_ID', '出片任务号无效')
    storage.write_json_atomic_sync(_folder(project_id) / f'{tid}.json', row)


def list_versions(project_id: str) -> list[dict]:
    project = storage.get_project_sync(project_id)
    rows = []
    for path in _folder(project_id).glob('p7_*.json'):
        row = read(project_id, path.stem)
        if row:
            if row.get('status') == 'done':
                row['file_url'] = (
                    f'/api/video-studio/projects/{project.id}/stage7/{path.stem}/file'
                )
                row['selected'] = row['rel_path'] == project.video.rel_path
            rows.append(row)
    return sorted(rows, key=lambda row: row['created_at'], reverse=True)


def output_file(project_id: str, task_id: str) -> tuple[dict, Path]:
    row = read(project_id, task_id)
    if not row or row['status'] != 'done' or not row.get('rel_path'):
        raise VideoStudioError(
            'VIDEO_NOT_FOUND', '此版本尚无成片', status_code=404
        )
    path = storage.resolve_project_file_sync(project_id, row['rel_path'])
    if (
        path.parent != _folder(project_id).parent
        or path.suffix.lower() != '.mp4'
    ):
        raise VideoStudioError(
            'VIDEO_NOT_FOUND', '此版本的成片路径无效', status_code=404
        )
    return row, path


def select(project_id: str, task_id: str):
    row, _ = output_file(project_id, task_id)
    video = VideoState(
        rel_path=row['rel_path'],
        aspect_ratio=row['ratio'],
        resolution='720p',
        input_hash=f'stage7_remote:{row["upstream_task_id"]}',
        composed_at=row['created_at'],
    )
    return storage.update_project_sync(
        project_id, lambda p: storage.select_video_output(p, video)
    )
