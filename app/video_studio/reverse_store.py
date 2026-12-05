"""Atomic sidecar persistence with recoverable versions for reverse assets."""

from __future__ import annotations

from collections.abc import Callable
import json
from pathlib import Path
import uuid

from app.video_studio import VideoStudioError, storage
from app.video_studio.recovery import compute_input_hash
from app.video_studio.reverse_models import ReverseState


def get_state_sync(project_id: str) -> ReverseState:
    storage.get_project_sync(project_id)
    path = storage.project_dir(project_id) / 'reverse.json'
    with storage._lock_for(project_id):
        if not path.is_file():
            return ReverseState()
        path = storage.resolve_project_file_sync(project_id, 'reverse.json')
        try:
            return ReverseState.model_validate_json(path.read_bytes())
        except (ValueError, OSError) as exc:
            raise VideoStudioError(
                'REVERSE_STATE_CORRUPT',
                '视频逆向结果文件无效',
                status_code=500,
            ) from exc


def update_state_sync(
    project_id: str,
    mutate: Callable[[ReverseState], ReverseState],
) -> ReverseState:
    with storage._lock_for(project_id):
        current = get_state_sync(project_id)
        updated = mutate(current).model_copy(
            update={'updated_at': storage.now_iso()}
        )
        root = storage.project_dir(project_id)
        path = root / 'reverse.json'
        if path.is_file():
            stamp = storage.now_iso().replace(':', '-').replace('+', '_')
            backup = (
                root
                / 'reverse'
                / 'history'
                / (f'{stamp}_{uuid.uuid4().hex[:8]}.json')
            )
            storage.write_bytes_atomic_sync(backup, path.read_bytes())
        storage.write_json_atomic_sync(path, updated.model_dump(mode='json'))
    return hydrate_state(project_id, updated)


def hydrate_state(project_id: str, state: ReverseState) -> ReverseState:
    if state.stage1 is None:
        return state
    return state.model_copy(
        update={
            'stage1': state.stage1.model_copy(
                update={
                    'frames': [
                        frame.model_copy(
                            update={
                                'preview_url': f'/api/video-studio/projects/{project_id}/reverse/'
                                f'frames/{idx}',
                            }
                        )
                        for idx, frame in enumerate(state.stage1.frames)
                    ],
                }
            )
        }
    )


def backup_project_before_apply_sync(project_id: str) -> Path:
    with storage._lock_for(project_id):
        source = storage.resolve_project_file_sync(project_id, 'project.json')
        stamp = storage.now_iso().replace(':', '-').replace('+', '_')
        output = (
            storage.project_dir(project_id)
            / 'reverse'
            / 'history'
            / (f'project_before_apply_{stamp}_{uuid.uuid4().hex[:8]}.json')
        )
        return storage.write_bytes_atomic_sync(output, source.read_bytes())


def frame_path_sync(project_id: str, frame_index: int) -> Path:
    state = get_state_sync(project_id)
    if state.stage1 is None or not 0 <= frame_index < len(state.stage1.frames):
        raise VideoStudioError(
            'REFERENCE_FRAME_NOT_FOUND',
            '未找到该镜头参考帧',
            status_code=404,
        )
    return storage.resolve_project_file_sync(
        project_id,
        state.stage1.frames[frame_index].rel_path,
    )


def table_payload_hash(payload: dict) -> str:
    return compute_input_hash(
        json.loads(json.dumps(payload, ensure_ascii=False))
    )
