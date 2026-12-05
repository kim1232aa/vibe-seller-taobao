"""Atomic JSON batch store mirroring internal/batch/store.go."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import tempfile
import threading

from app.video_studio import VideoStudioError
from app.video_studio.batch_models import BatchJob, validate_batch_job


def _normalize_images(raw_list: object) -> list[dict]:
    out: list[dict] = []
    for img in (raw_list if isinstance(raw_list, list) else []):
        if not isinstance(img, dict):
            continue
        out.append({
            'file': img.get('file', ''),
            'original_name': img.get(
                'original_name', img.get('originalName', '')
            ),
            'mime_type': img.get('mime_type', img.get('mimeType', '')),
            'size_bytes': img.get('size_bytes', img.get('sizeBytes', 0)),
        })
    return out


class BatchStore:
    """Thread-safe atomic JSON persistence returning deep copies."""

    def __init__(
        self,
        path: str | Path,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self.path = Path(path)
        self._now = now_fn or (lambda: datetime.now(UTC))
        self._lock = threading.Lock()

    def _load_unlocked(self) -> BatchJob | None:
        if not self.path.exists():
            return None
        try:
            raw = self.path.read_text(encoding='utf-8')
            data = json.loads(raw)
        except Exception as exc:
            raise VideoStudioError(
                'BATCH_READ_FAILED', '读取批量任务失败', status_code=500
            ) from exc
        if not isinstance(data, dict):
            raise VideoStudioError(
                'BATCH_READ_FAILED', '读取批量任务失败', status_code=500
            )
        # Normalize legacy defaults + camelCase/snake_case fields
        normalized = {
            'id': data.get('id', ''),
            'status': data.get('status', 'waiting'),
            'output_dir': data.get('output_dir', data.get('outputDir', '')),
            'model': data.get('model', 'seedance-2.5'),
            'stop_requested': bool(
                data.get('stop_requested', data.get('stopRequested', False))
            ),
            'created_at': data.get(
                'created_at', data.get('createdAt', self._now().isoformat())
            ),
            'updated_at': data.get(
                'updated_at', data.get('updatedAt', self._now().isoformat())
            ),
            'images': _normalize_images(data.get('images')),
            'female_characters': _normalize_images(
                data.get('female_characters', data.get('femaleCharacters'))
            ),
            'male_characters': _normalize_images(
                data.get('male_characters', data.get('maleCharacters'))
            ),
            'items': [
                {
                    'url': it.get('url', ''),
                    'project_id': it.get(
                        'project_id', it.get('projectId', '')
                    ),
                    'status': it.get('status', 'waiting'),
                    'step': it.get('step', ''),
                    'note': it.get('note', ''),
                    'file': it.get('file', ''),
                    'done': list(it.get('done') or []),
                    'task_id': it.get('task_id', it.get('taskId', '')),
                }
                for it in (data.get('items') or [])
                if isinstance(it, dict)
            ],
            'ratio': data.get('ratio') or '9:16',
            'duration': data.get('duration') or '30',
            'concurrency': (
                int(data['concurrency'])
                if isinstance(data.get('concurrency'), int)
                and data['concurrency'] > 0
                else 1
            ),
            'store_id': data.get('store_id'),
            'product_name': data.get('product_name', ''),
            'selling_points': list(data.get('selling_points') or []),
            'pain_points': list(data.get('pain_points') or []),
            'style': data.get('style') or '现代极简商业风',
            'strategy_id': data.get('strategy_id') or 'auto',
            'preset_slot_id': data.get('preset_slot_id') or 'main_01',
            'prompt_mode': data.get('prompt_mode') or 'taobao_storyboard',
            'has_spoken_line': bool(data.get('has_spoken_line', True)),
            'script_model': data.get('script_model'),
            'voice': data.get('voice') or 'zh-CN-XiaoxiaoNeural',
            'rate': data.get('rate') or '+0%',
            'resolution': data.get('resolution') or '1080p',
            'fps': int(data['fps']) if isinstance(data.get('fps'), int) else 30,
            'include_audio': bool(data.get('include_audio', True)),
            'export_draft': bool(data.get('export_draft', True)),
            'stop_after_stage6': bool(
                data.get('stop_after_stage6', data.get('stopAfterStage6', False))
            ),
            'reference_video_path': data.get('reference_video_path', ''),
            'local_asset_paths': list(data.get('local_asset_paths') or []),
        }
        try:
            job = BatchJob.model_validate(normalized)
        except Exception as exc:
            raise VideoStudioError(
                'BATCH_READ_FAILED', '读取批量任务失败', status_code=500
            ) from exc
        return job.clone()

    def _write_atomic_unlocked(self, job: BatchJob) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(
            job.model_dump(mode='json'), ensure_ascii=False, indent=2
        ).encode('utf-8')
        try:
            fd, tmp_name = tempfile.mkstemp(
                prefix=f'.{self.path.stem}.',
                suffix='.tmp',
                dir=self.path.parent,
            )
            tmp_path = Path(tmp_name)
            try:
                with os.fdopen(fd, 'wb') as handle:
                    handle.write(payload)
                os.replace(tmp_path, self.path)
            finally:
                tmp_path.unlink(missing_ok=True)
        except OSError as exc:
            raise VideoStudioError(
                'BATCH_WRITE_FAILED', '保存批量任务失败', status_code=500
            ) from exc

    def load(self) -> BatchJob | None:
        with self._lock:
            return self._load_unlocked()

    def save(self, job: BatchJob | None) -> None:
        if job is None:
            raise VideoStudioError(
                'BATCH_JOB_INVALID', '批量任务不能为空', status_code=400
            )
        with self._lock:
            to_save = job.clone()
            now_str = self._now().astimezone(UTC).isoformat()
            if not to_save.created_at:
                to_save.created_at = now_str
            to_save.updated_at = now_str
            validate_batch_job(to_save)
            self._write_atomic_unlocked(to_save)

    def update(
        self, mutate: Callable[[BatchJob], BatchJob | None]
    ) -> BatchJob:
        if mutate is None:
            raise ValueError('mutate function is None')
        with self._lock:
            current = self._load_unlocked()
            if current is None:
                raise VideoStudioError(
                    'BATCH_NOT_FOUND', '批量任务不存在', status_code=404
                )
            res = mutate(current)
            updated = res if res is not None else current
            updated.updated_at = self._now().astimezone(UTC).isoformat()
            validate_batch_job(updated)
            self._write_atomic_unlocked(updated)
            return updated.clone()
