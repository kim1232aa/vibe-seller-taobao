"""Atomic disk & JSON persistence for Free Studio under <VIBE_HOME>/free_studio/."""

from __future__ import annotations

import io
import json
from pathlib import Path
import shutil
import threading
from typing import Any
import uuid
import zipfile

from app.free_studio import FreeStudioError
from app.free_studio.reference_control import (
    normalize_reference_strengths,
    normalize_reference_usage,
)
from app.free_studio.storage_utils import (  # noqa: F401
    MAX_IMAGE_BYTES,
    SUPPORTED_IMAGE_EXTS,
    atomic_write_bytes,
    atomic_write_json,
    contained_file,
    decode_and_measure_sync,
    ensure_outside_repo,
    get_free_studio_root,
    now_iso as _now_iso,
    safe_filename,
    sanitize_id,
)


def _default_state() -> dict[str, Any]:
    return {'version': 1, 'sessions': {}, 'references': {}}


def _derive_turn_status(turn: dict[str, Any]) -> tuple[str, str | None]:
    images = turn.get('images') or []
    loading = sum(1 for img in images if img.get('status') == 'loading')
    failed = sum(1 for img in images if img.get('status') == 'error')
    canceled = sum(1 for img in images if img.get('status') == 'canceled')
    succeeded = sum(1 for img in images if img.get('status') == 'success')
    if loading > 0:
        cur = turn.get('status')
        return ('queued' if cur == 'queued' else 'generating'), None
    if canceled > 0 and succeeded == 0 and failed == 0:
        return 'canceled', turn.get('error') or '已取消生成'
    if failed > 0:
        return 'error', f'其中 {failed} 张未成功生成'
    if succeeded > 0:
        return 'success', None
    if canceled > 0:
        return 'canceled', turn.get('error') or '已取消生成'
    return 'queued', None


def _title_from_prompt(prompt: str) -> str:
    cleaned = ' '.join((prompt or '').split())
    if len(cleaned) <= 18:
        return cleaned or '新会话'
    return f'{cleaned[:18]}...'


class FreeStudioStorage:
    """Thread-safe JSON + disk asset storage for Free Studio."""

    def __init__(self, root: str | Path) -> None:
        self.root = ensure_outside_repo(Path(root)).resolve()
        self.refs_dir = self.root / 'refs'
        self.outputs_dir = self.root / 'outputs'
        self.staging_dir = self.root / '_staging'
        self.state_file = self.root / 'state.json'
        self._lock = threading.RLock()

    def ensure_dirs_sync(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self.refs_dir.mkdir(parents=True, exist_ok=True)
        self.outputs_dir.mkdir(parents=True, exist_ok=True)
        self.staging_dir.mkdir(parents=True, exist_ok=True)

    def _load_state_locked(self) -> dict[str, Any]:
        self.ensure_dirs_sync()
        if not self.state_file.exists():
            state = _default_state()
            atomic_write_json(self.state_file, state)
            return state
        try:
            loaded = json.loads(self.state_file.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            loaded = {}
        state = _default_state()
        if isinstance(loaded, dict):
            if isinstance(loaded.get('sessions'), dict):
                state['sessions'] = loaded['sessions']
            if isinstance(loaded.get('references'), dict):
                state['references'] = loaded['references']
        return state

    def _save_state_locked(self, state: dict[str, Any]) -> None:
        atomic_write_json(self.state_file, state)

    def _contained_file(self, base: Path, candidate: Path) -> Path:
        return contained_file(base, candidate)

    def save_reference_sync(
        self, *, filename: str, raw_bytes: bytes, usage: str = 'general'
    ) -> dict[str, Any]:
        width, height, _ = decode_and_measure_sync(raw_bytes)
        clean_name = safe_filename(filename, default_ext='.png')
        ext = Path(clean_name).suffix.lower() or '.png'
        ref_id = f'ref_{uuid.uuid4().hex[:12]}'
        disk_name = f'{ref_id}{ext}'
        with self._lock:
            self.ensure_dirs_sync()
            atomic_write_bytes(self.refs_dir / disk_name, raw_bytes)
            state = self._load_state_locked()
            record = {
                'ref_id': ref_id,
                'name': clean_name,
                'disk_name': disk_name,
                'usage': normalize_reference_usage(usage),
                'width': width,
                'height': height,
                'size_bytes': len(raw_bytes),
                'created_at': _now_iso(),
            }
            state['references'][ref_id] = record
            self._save_state_locked(state)
            return dict(record)

    def copy_output_as_reference_sync(
        self,
        *,
        session_id: str,
        turn_id: str,
        image_id: str,
        usage: str = 'general',
    ) -> dict[str, Any]:
        path = self.resolve_output_path_sync(session_id, turn_id, image_id)
        raw_bytes = path.read_bytes()
        return self.save_reference_sync(
            filename=f'{image_id}.png', raw_bytes=raw_bytes, usage=usage
        )

    def resolve_reference_path_sync(self, ref_id: str) -> Path:
        clean_id = sanitize_id(ref_id, '参考图 ID')
        with self._lock:
            state = self._load_state_locked()
            rec = state['references'].get(clean_id)
            if not isinstance(rec, dict) or not rec.get('disk_name'):
                raise FreeStudioError(
                    'reference_not_found', '参考图不存在', status_code=404
                )
            disk_name = Path(str(rec['disk_name'])).name
        return self._contained_file(self.refs_dir, self.refs_dir / disk_name)

    def list_references_sync(self) -> list[dict[str, Any]]:
        with self._lock:
            state = self._load_state_locked()
            items = [
                dict(rec)
                for rec in state['references'].values()
                if isinstance(rec, dict) and rec.get('disk_name')
            ]
        visible: list[dict[str, Any]] = []
        for rec in items:
            disk_name = Path(str(rec['disk_name'])).name
            if (self.refs_dir / disk_name).is_file():
                visible.append(rec)
        visible.sort(key=lambda r: str(r.get('created_at') or ''), reverse=True)
        return visible

    def read_source_bytes_sync(
        self,
        *,
        ref_id: str | None = None,
        session_id: str | None = None,
        turn_id: str | None = None,
        image_id: str | None = None,
    ) -> tuple[bytes, str]:
        if ref_id:
            path = self.resolve_reference_path_sync(ref_id)
            with self._lock:
                rec = self._load_state_locked()['references'].get(
                    sanitize_id(ref_id, '参考图 ID')
                )
            name = str((rec or {}).get('name') or path.name)
            return path.read_bytes(), name
        if session_id and turn_id and image_id:
            path = self.resolve_output_path_sync(session_id, turn_id, image_id)
            return path.read_bytes(), path.name
        raise FreeStudioError(
            'invalid_source', '请提供 ref_id 或结果图坐标', status_code=400
        )

    def resolve_references_for_turn_sync(
        self, items: list[dict[str, Any]]
    ) -> tuple[list[dict[str, Any]], list[Path]]:
        with self._lock:
            state = self._load_state_locked()
            refs_map = state['references']
            resolved_meta: list[dict[str, Any]] = []
            resolved_paths: list[Path] = []
            for item in items:
                ref_id = sanitize_id(str(item.get('ref_id') or ''), '参考图 ID')
                rec = refs_map.get(ref_id)
                if not isinstance(rec, dict) or not rec.get('disk_name'):
                    raise FreeStudioError(
                        'reference_not_found',
                        f'参考图 {ref_id} 不存在或已被清理',
                        status_code=404,
                    )
                disk_name = Path(str(rec['disk_name'])).name
                disk_path = self._contained_file(
                    self.refs_dir, self.refs_dir / disk_name
                )
                usage = normalize_reference_usage(
                    item.get('usage') or rec.get('usage')
                )
                name = str(item.get('name') or rec.get('name') or disk_name)
                resolved_meta.append({
                    'ref_id': ref_id,
                    'name': name,
                    'usage': usage,
                    'width': int(rec.get('width') or 0),
                    'height': int(rec.get('height') or 0),
                    'size_bytes': int(rec.get('size_bytes') or 0),
                })
                resolved_paths.append(disk_path)
            return resolved_meta, resolved_paths

    def resolve_output_path_sync(
        self, session_id: str, turn_id: str, image_id: str
    ) -> Path:
        sid = sanitize_id(session_id, '会话 ID')
        tid = sanitize_id(turn_id, '轮次 ID')
        iid = sanitize_id(image_id, '图片 ID')
        turn_dir = self.outputs_dir / sid / tid
        with self._lock:
            state = self._load_state_locked()
            session = state['sessions'].get(sid)
            if not isinstance(session, dict):
                raise FreeStudioError(
                    'not_found', '会话不存在', status_code=404
                )
            turn = next(
                (t for t in session.get('turns') or [] if t.get('id') == tid),
                None,
            )
            if not isinstance(turn, dict) or turn.get('results_deleted'):
                raise FreeStudioError(
                    'not_found', '轮次不存在', status_code=404
                )
            img = next(
                (im for im in turn.get('images') or [] if im.get('id') == iid),
                None,
            )
            if not isinstance(img, dict) or not img.get('filename'):
                raise FreeStudioError(
                    'not_found', '图片不存在', status_code=404
                )
            fname = Path(str(img['filename'])).name
        return self._contained_file(turn_dir, turn_dir / fname)

    def list_sessions_sync(
        self, active_turn_keys: set[str] | None = None
    ) -> list[dict[str, Any]]:
        with self._lock:
            state = self._load_state_locked()
            self._recover_stale_turns_locked(state, active_turn_keys or set())
            sessions = [
                dict(s)
                for s in state['sessions'].values()
                if isinstance(s, dict)
            ]
        sessions.sort(
            key=lambda s: str(s.get('updated_at') or ''), reverse=True
        )
        return sessions

    def get_session_sync(
        self, session_id: str, active_turn_keys: set[str] | None = None
    ) -> dict[str, Any]:
        sid = sanitize_id(session_id, '会话 ID')
        with self._lock:
            state = self._load_state_locked()
            self._recover_stale_turns_locked(state, active_turn_keys or set())
            session = state['sessions'].get(sid)
            if not isinstance(session, dict):
                raise FreeStudioError(
                    'not_found', '会话不存在', status_code=404
                )
            return json.loads(json.dumps(session))

    def _recover_stale_turns_locked(
        self, state: dict[str, Any], active_turn_keys: set[str]
    ) -> None:
        changed = False
        for sid, session in state['sessions'].items():
            if not isinstance(session, dict):
                continue
            for turn in session.get('turns') or []:
                tid = str(turn.get('id') or '')
                if f'{sid}:{tid}' in active_turn_keys:
                    continue
                if turn.get('status') not in ('queued', 'generating'):
                    continue
                turn_changed = False
                for img in turn.get('images') or []:
                    if img.get('status') == 'loading':
                        img['status'] = 'error'
                        img['error'] = '服务重启或任务中断，请点击单张重新生成'
                        turn_changed = True
                if turn_changed:
                    status, err = _derive_turn_status(turn)
                    turn['status'] = status
                    turn['error'] = err
                    turn['updated_at'] = _now_iso()
                    changed = True
        if changed:
            self._save_state_locked(state)

    def create_or_append_turn_sync(
        self,
        *,
        session_id: str | None,
        title: str | None,
        prompt: str,
        effective_prompt: str,
        model: str,
        provider: str,
        mode: str,
        output_size: str,
        aspect_ratio: str,
        resolved_aspect_ratio: str,
        target_pixels: tuple[int, int] | None,
        count: int,
        references: list[dict[str, Any]],
        reference_strengths: dict[str, int],
        reply_context: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        now = _now_iso()
        turn_id = f'trn_{uuid.uuid4().hex[:12]}'
        images = [
            {
                'id': f'img_{uuid.uuid4().hex[:10]}',
                'index': idx,
                'status': 'loading',
                'filename': None,
                'width': 0,
                'height': 0,
                'size_bytes': 0,
                'error': None,
            }
            for idx in range(count)
        ]
        turn = {
            'id': turn_id,
            'prompt': prompt,
            'effective_prompt': effective_prompt,
            'model': model,
            'provider': provider,
            'mode': mode,
            'output_size': output_size,
            'aspect_ratio': aspect_ratio,
            'resolved_aspect_ratio': resolved_aspect_ratio,
            'target_pixels': list(target_pixels) if target_pixels else None,
            'count': count,
            'references': references,
            'reference_strengths': normalize_reference_strengths(
                reference_strengths
            ),
            'images': images,
            'status': 'queued',
            'error': None,
            'prompt_deleted': False,
            'results_deleted': False,
            'reply_context': reply_context,
            'created_at': now,
            'updated_at': now,
        }
        with self._lock:
            state = self._load_state_locked()
            if session_id:
                sid = sanitize_id(session_id, '会话 ID')
                session = state['sessions'].get(sid)
                if not isinstance(session, dict):
                    raise FreeStudioError(
                        'not_found', '指定会话不存在', status_code=404
                    )
                session.setdefault('turns', []).append(turn)
                session['updated_at'] = now
            else:
                sid = f'fs_{uuid.uuid4().hex[:12]}'
                clean_title = (title or '').strip()[:100] or _title_from_prompt(
                    prompt
                )
                session = {
                    'id': sid,
                    'title': clean_title,
                    'created_at': now,
                    'updated_at': now,
                    'turns': [turn],
                }
                state['sessions'][sid] = session
            self._save_state_locked(state)
            return json.loads(json.dumps(session)), json.loads(json.dumps(turn))

    def mark_turn_generating_sync(self, session_id: str, turn_id: str) -> bool:
        with self._lock:
            state = self._load_state_locked()
            session = state['sessions'].get(session_id)
            if not isinstance(session, dict):
                return False
            turn = next(
                (
                    t
                    for t in session.get('turns') or []
                    if t.get('id') == turn_id
                ),
                None,
            )
            if not isinstance(turn, dict) or turn.get('results_deleted'):
                return False
            if any(im.get('status') == 'loading' for im in turn['images']):
                turn['status'] = 'generating'
                turn['error'] = None
                turn['updated_at'] = _now_iso()
                session['updated_at'] = turn['updated_at']
                self._save_state_locked(state)
            return True

    def record_image_success_sync(
        self,
        session_id: str,
        turn_id: str,
        image_id: str,
        raw_bytes: bytes,
    ) -> None:
        width, height, _ = decode_and_measure_sync(raw_bytes)
        filename = f'{image_id}.png'
        dest = self.outputs_dir / session_id / turn_id / filename
        with self._lock:
            state = self._load_state_locked()
            session = state['sessions'].get(session_id)
            if not isinstance(session, dict):
                return
            turn = next(
                (
                    t
                    for t in session.get('turns') or []
                    if t.get('id') == turn_id
                ),
                None,
            )
            if not isinstance(turn, dict) or turn.get('results_deleted'):
                return
            img = next(
                (
                    im
                    for im in turn.get('images') or []
                    if im.get('id') == image_id
                ),
                None,
            )
            if not isinstance(img, dict):
                return
            atomic_write_bytes(dest, raw_bytes)
            img['status'] = 'success'
            img['filename'] = filename
            img['width'] = width
            img['height'] = height
            img['size_bytes'] = len(raw_bytes)
            img['error'] = None
            status, err = _derive_turn_status(turn)
            turn['status'] = status
            turn['error'] = err
            now = _now_iso()
            turn['updated_at'] = now
            session['updated_at'] = now
            self._save_state_locked(state)

    def record_image_failure_sync(
        self,
        session_id: str,
        turn_id: str,
        image_id: str,
        error_message: str,
        *,
        canceled: bool = False,
    ) -> None:
        with self._lock:
            state = self._load_state_locked()
            session = state['sessions'].get(session_id)
            if not isinstance(session, dict):
                return
            turn = next(
                (
                    t
                    for t in session.get('turns') or []
                    if t.get('id') == turn_id
                ),
                None,
            )
            if not isinstance(turn, dict) or turn.get('results_deleted'):
                return
            img = next(
                (
                    im
                    for im in turn.get('images') or []
                    if im.get('id') == image_id
                ),
                None,
            )
            if not isinstance(img, dict):
                return
            img['status'] = 'canceled' if canceled else 'error'
            img['error'] = error_message or (
                '已取消' if canceled else '生成失败'
            )
            status, err = _derive_turn_status(turn)
            turn['status'] = status
            turn['error'] = err
            now = _now_iso()
            turn['updated_at'] = now
            session['updated_at'] = now
            self._save_state_locked(state)

    def prepare_retry_image_sync(
        self, session_id: str, turn_id: str, image_id: str
    ) -> tuple[dict[str, Any], dict[str, Any], str]:
        sid = sanitize_id(session_id, '会话 ID')
        tid = sanitize_id(turn_id, '轮次 ID')
        iid = sanitize_id(image_id, '图片 ID')
        new_id = f'img_{uuid.uuid4().hex[:10]}'
        with self._lock:
            state = self._load_state_locked()
            session = state['sessions'].get(sid)
            if not isinstance(session, dict):
                raise FreeStudioError(
                    'not_found', '会话不存在', status_code=404
                )
            turn = next(
                (t for t in session.get('turns') or [] if t.get('id') == tid),
                None,
            )
            if not isinstance(turn, dict):
                raise FreeStudioError(
                    'not_found', '轮次不存在', status_code=404
                )
            if turn.get('results_deleted'):
                raise FreeStudioError(
                    'results_deleted',
                    '该轮生成结果已删除，请重新生成整轮',
                    status_code=400,
                )
            old_img = next(
                (im for im in turn.get('images') or [] if im.get('id') == iid),
                None,
            )
            if not isinstance(old_img, dict):
                raise FreeStudioError(
                    'not_found', '图片不存在', status_code=404
                )
            old_filename = old_img.get('filename')
            if old_filename:
                old_file = (
                    self.outputs_dir / sid / tid / Path(str(old_filename)).name
                )
                if old_file.is_file():
                    old_file.unlink()
            old_img['id'] = new_id
            old_img['status'] = 'loading'
            old_img['filename'] = None
            old_img['width'] = 0
            old_img['height'] = 0
            old_img['size_bytes'] = 0
            old_img['error'] = None
            turn['status'] = 'queued'
            turn['error'] = None
            now = _now_iso()
            turn['updated_at'] = now
            session['updated_at'] = now
            self._save_state_locked(state)
            return (
                json.loads(json.dumps(session)),
                json.loads(json.dumps(turn)),
                new_id,
            )

    def rename_session_sync(
        self, session_id: str, title: str
    ) -> dict[str, Any]:
        sid = sanitize_id(session_id, '会话 ID')
        cleaned = (title or '').strip()[:100]
        if not cleaned:
            raise FreeStudioError(
                'invalid_title', '会话名称不能为空', status_code=400
            )
        with self._lock:
            state = self._load_state_locked()
            session = state['sessions'].get(sid)
            if not isinstance(session, dict):
                raise FreeStudioError(
                    'not_found', '会话不存在', status_code=404
                )
            session['title'] = cleaned
            session['updated_at'] = _now_iso()
            self._save_state_locked(state)
            return json.loads(json.dumps(session))

    def delete_session_sync(self, session_id: str) -> bool:
        sid = sanitize_id(session_id, '会话 ID')
        with self._lock:
            state = self._load_state_locked()
            removed = state['sessions'].pop(sid, None)
            if removed is None:
                raise FreeStudioError(
                    'not_found', '会话不存在', status_code=404
                )
            self._save_state_locked(state)
        out_dir = self.outputs_dir / sid
        if out_dir.exists():
            shutil.rmtree(out_dir, ignore_errors=True)
        return True

    def clear_sessions_sync(self) -> int:
        with self._lock:
            state = self._load_state_locked()
            count = len(state['sessions'])
            state['sessions'] = {}
            self._save_state_locked(state)
        if self.outputs_dir.exists():
            shutil.rmtree(self.outputs_dir, ignore_errors=True)
        self.outputs_dir.mkdir(parents=True, exist_ok=True)
        return count

    def delete_turn_part_sync(
        self, session_id: str, turn_id: str, part: str = 'all'
    ) -> dict[str, Any] | None:
        sid = sanitize_id(session_id, '会话 ID')
        tid = sanitize_id(turn_id, '轮次 ID')
        if part not in ('all', 'prompt', 'results'):
            raise FreeStudioError(
                'invalid_part',
                '删除目标必须是 all / prompt / results',
                status_code=400,
            )
        remove_files = False
        with self._lock:
            state = self._load_state_locked()
            session = state['sessions'].get(sid)
            if not isinstance(session, dict):
                raise FreeStudioError(
                    'not_found', '会话不存在', status_code=404
                )
            turns = list(session.get('turns') or [])
            target = next((t for t in turns if t.get('id') == tid), None)
            if not isinstance(target, dict):
                raise FreeStudioError(
                    'not_found', '轮次不存在', status_code=404
                )
            if part == 'all':
                turns = [t for t in turns if t.get('id') != tid]
                remove_files = True
            else:
                if part == 'prompt':
                    target['prompt'] = ''
                    target['prompt_deleted'] = True
                if part == 'results':
                    target['results_deleted'] = True
                    target['status'] = 'canceled'
                    target['error'] = '生成结果已删除'
                    for img in target.get('images') or []:
                        img['status'] = 'canceled'
                        img['filename'] = None
                        img['error'] = '生成结果已删除'
                    remove_files = True
                if target.get('prompt_deleted') and target.get(
                    'results_deleted'
                ):
                    turns = [t for t in turns if t.get('id') != tid]
            now = _now_iso()
            session['turns'] = turns
            session['updated_at'] = now
            self._save_state_locked(state)
            result = json.loads(json.dumps(session))
        if remove_files:
            turn_dir = self.outputs_dir / sid / tid
            if turn_dir.exists():
                shutil.rmtree(turn_dir, ignore_errors=True)
        return result

    def build_turn_zip_sync(
        self, session_id: str, turn_id: str
    ) -> tuple[str, bytes]:
        sid = sanitize_id(session_id, '会话 ID')
        tid = sanitize_id(turn_id, '轮次 ID')
        session = self.get_session_sync(sid)
        turn = next(
            (t for t in session.get('turns') or [] if t.get('id') == tid), None
        )
        if not isinstance(turn, dict):
            raise FreeStudioError('not_found', '轮次不存在', status_code=404)
        turn_dir = self.outputs_dir / sid / tid
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
            prompt_lines = [
                f'model: {turn.get("model") or ""}',
                f'mode: {turn.get("mode") or "generate"}',
                f'output_size: {turn.get("output_size") or ""}',
                f'aspect_ratio: {turn.get("resolved_aspect_ratio") or turn.get("aspect_ratio") or ""}',
                f'created_at: {turn.get("created_at") or ""}',
                '',
                '[prompt]',
                str(turn.get('prompt') or ''),
            ]
            eff = str(turn.get('effective_prompt') or '').strip()
            if eff and eff != str(turn.get('prompt') or '').strip():
                prompt_lines.extend(['', '[effective_prompt]', eff])
            zf.writestr('prompt.txt', '\n'.join(prompt_lines))
            for img in turn.get('images') or []:
                if img.get('status') != 'success' or not img.get('filename'):
                    continue
                fname = Path(str(img['filename'])).name
                disk_file = self._contained_file(turn_dir, turn_dir / fname)
                idx = int(img.get('index') or 0) + 1
                zf.write(disk_file, arcname=f'image_{idx:02d}_{fname}')
        zip_name = f'{sid}_{tid}.zip'
        return zip_name, buf.getvalue()

    def list_library_assets_sync(self) -> list[dict[str, Any]]:
        """Read-only snapshot of succeeded Free Studio outputs for Image Library."""
        with self._lock:
            state = self._load_state_locked()
            sessions = list(state['sessions'].values())
        records: list[dict[str, Any]] = []
        for session in sessions:
            if not isinstance(session, dict):
                continue
            sid = str(session.get('id') or '')
            title = str(session.get('title') or '')
            for turn in session.get('turns') or []:
                if not isinstance(turn, dict) or turn.get('results_deleted'):
                    continue
                tid = str(turn.get('id') or '')
                for img in turn.get('images') or []:
                    if (
                        not isinstance(img, dict)
                        or img.get('status') != 'success'
                        or not img.get('filename')
                    ):
                        continue
                    fname = Path(str(img['filename'])).name
                    path = self.outputs_dir / sid / tid / fname
                    if not path.is_file():
                        continue
                    records.append({
                        'id': f'free_studio:{img["id"]}',
                        'source': 'free_studio',
                        'candidate_id': str(img['id']),
                        'image_path': str(path),
                        'session_id': sid,
                        'turn_id': tid,
                        'title': title,
                        'model': str(turn.get('model') or ''),
                        'prompt': str(turn.get('prompt') or ''),
                        'effective_prompt': str(
                            turn.get('effective_prompt') or ''
                        ),
                        'mode': str(turn.get('mode') or 'generate'),
                        'output_size': str(turn.get('output_size') or ''),
                        'target_aspect': str(
                            turn.get('resolved_aspect_ratio')
                            or turn.get('aspect_ratio')
                            or ''
                        ),
                        'reference_images': [
                            str(r.get('name') or r.get('ref_id') or '')
                            for r in (turn.get('references') or [])
                            if isinstance(r, dict)
                        ],
                        'width': int(img.get('width') or 0),
                        'height': int(img.get('height') or 0),
                        'size_bytes': int(img.get('size_bytes') or 0),
                        'created_at': str(
                            turn.get('created_at')
                            or session.get('created_at')
                            or ''
                        ),
                    })
        return records
