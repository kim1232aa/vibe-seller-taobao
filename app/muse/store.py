"""Atomic sidecar state and file paths for Muse runs."""

from __future__ import annotations

import json
from pathlib import Path
import uuid

from app.muse import MuseError
from app.muse.models import (
    SEGMENT_INDICES,
    MuseWorkflowState,
    validate_group_id,
    validate_segment_index,
)
from app.video_studio import storage
from app.video_studio.schemas import VideoProjectOut


def new_run_id() -> str:
    return f'vgrp_{uuid.uuid4().hex}'


class MuseStore:
    def __init__(self, project_id: str) -> None:
        self.project_id = project_id
        self.root = storage.project_dir(project_id).resolve()

    def path(self, *parts: str) -> Path:
        path = self.root.joinpath(*parts)
        if not path.is_relative_to(self.root) or path.resolve() != path:
            raise MuseError('MUSE_PATH_INVALID', 'Muse 项目路径包含非法链接')
        return path

    def group_dir(self, group_id: str) -> Path:
        return self.path('stage7', 'muse-groups', validate_group_id(group_id))

    def segment_path(
        self, group_id: str, index: int, *, manual: bool = False
    ) -> Path:
        validate_segment_index(index)
        group_id = validate_group_id(group_id)
        if manual:
            return self.path('stage7', f'muse-seg{index}.mp4')
        return self.path('stage7', 'muse-groups', group_id, f'seg{index}.mp4')

    def artifact_path(self, group_id: str | None, filename: str) -> Path:
        if group_id is None:
            return self.path('stage7', filename)
        return self.path(
            'stage7', 'muse-groups', validate_group_id(group_id), filename
        )

    def _active_file(self) -> Path:
        return self.path('stage7', 'muse-groups', 'active.json')

    def _state_file(self, run_id: str) -> Path:
        return self.path(
            'stage7', 'muse-groups', validate_group_id(run_id), 'state.json'
        )

    def load(self, project: VideoProjectOut) -> MuseWorkflowState:
        try:
            active = self._active_file().read_text(encoding='utf-8')
        except FileNotFoundError:
            ratio = project.aspect_ratio
            return MuseWorkflowState(
                project_id=project.id,
                ratio=ratio if ratio in ('9:16', '16:9', '1:1') else '9:16',
                resolution=project.resolution,
            )
        except (OSError, UnicodeError) as exc:
            raise self._read_error() from exc
        try:
            run_id = json.loads(active)['runId']
            filename = self._state_file(run_id)
            state = MuseWorkflowState.model_validate_json(filename.read_bytes())
            if (
                state.project_id != self.project_id
                or state.run_id != run_id
                or (state.group and state.group.id not in (None, run_id))
                or set(state.segments) != set(SEGMENT_INDICES)
                or not state.manual_segments.keys() <= state.segments.keys()
                or any(
                    index != segment.segment_index
                    for segments in (state.segments, state.manual_segments)
                    for index, segment in segments.items()
                )
            ):
                raise ValueError(
                    'Muse state does not match its project or group'
                )
            return state
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise self._read_error() from exc

    def save(self, state: MuseWorkflowState) -> None:
        state.run_id = state.run_id or new_run_id()
        state.updated_at = storage.now_iso()
        try:
            payload = state.model_dump(mode='json', by_alias=True)
            for key, segments in (
                ('segments', state.segments),
                ('manualSegments', state.manual_segments),
            ):
                for index, segment in segments.items():
                    payload[key][str(index)]['referencesConfigured'] = (
                        segment.references_configured
                    )
            if state.group:
                payload['group'].update(
                    idempotencyKey=state.group.idempotency_key,
                    gatewayIdentity=state.group.gateway_identity,
                )
            storage.write_json_atomic_sync(
                self._state_file(state.run_id), payload
            )
            active = self._active_file()
            try:
                current_id = json.loads(active.read_text(encoding='utf-8'))[
                    'runId'
                ]
            except FileNotFoundError:
                current_id = None
            except (ValueError, KeyError, TypeError) as exc:
                raise self._read_error() from exc
            if current_id != state.run_id:
                storage.write_json_atomic_sync(active, {'runId': state.run_id})
        except OSError as exc:
            raise MuseError(
                'MUSE_STATE_WRITE_FAILED',
                'Muse 运行状态写入失败',
                status_code=500,
            ) from exc

    def _read_error(self) -> MuseError:
        return MuseError(
            'MUSE_STATE_CORRUPT',
            'Muse 当前运行的状态文件无法读取',
            status_code=500,
        )
