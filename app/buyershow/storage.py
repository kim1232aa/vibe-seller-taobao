"""Isolated file persistence, image validation, triptych slicing, and ZIP export."""

from __future__ import annotations

from datetime import UTC, datetime
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import threading
from typing import Any
import uuid
import zipfile

from PIL import Image, ImageOps, UnidentifiedImageError

from app.main_3_4.ai_generator_prompts import ensure_outside_repo
from app.main_3_4.color_library import ColorManager
from app.main_3_4.triptych import split_triptych, trim_white_borders

SUPPORTED_IMAGE_EXTS = {'.jpg', '.jpeg', '.png', '.webp', '.bmp'}
MAX_IMAGE_BYTES = 20 * 1024 * 1024

_SAFE_NAME_RE = re.compile(r'[^A-Za-z0-9._\-\u4e00-\u9fa5]')


class ColorConfigCorruptedError(ValueError):
    """Raised when ``color_library.json`` cannot be parsed (kept intact)."""


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _safe_filename(raw: str, default_ext: str = '.png') -> str:
    base = Path(raw or '').name or f'image{default_ext}'
    stem = _SAFE_NAME_RE.sub('_', Path(base).stem).strip('._') or 'image'
    suffix = Path(base).suffix.lower()
    if suffix not in SUPPORTED_IMAGE_EXTS:
        suffix = default_ext
    return f'{stem[:64]}{suffix}'


def _validated_triptych_stem(raw_stem: str, fallback: str) -> str:
    cleaned = _SAFE_NAME_RE.sub('_', (raw_stem or '').strip()).strip('._')
    if (
        not cleaned
        or cleaned in {'.', '..'}
        or '/' in cleaned
        or '\\' in cleaned
        or '\x00' in cleaned
        or Path(cleaned).is_absolute()
    ):
        cleaned = _SAFE_NAME_RE.sub('_', fallback).strip('._') or 'triptych'
    return cleaned[:64]


def _default_state() -> dict[str, Any]:
    return {
        'sources': {},
        'tasks': {},
        'product_profile': {
            'enabled': False,
            'category': '',
            'name': '',
            'usage': '',
            'image_id': None,
            'image_url': None,
        },
    }


def _decode_and_measure_sync(raw_bytes: bytes) -> tuple[int, int, str]:
    if not raw_bytes:
        raise ValueError('上传图片内容为空')
    if len(raw_bytes) > MAX_IMAGE_BYTES:
        raise ValueError('上传图片体积超过 20MB 上限')
    try:
        with Image.open(io.BytesIO(raw_bytes)) as opened:
            rgb = ImageOps.exif_transpose(opened)
            rgb.load()
            fmt = (opened.format or 'PNG').upper()
            return rgb.width, rgb.height, fmt
    except (UnidentifiedImageError, OSError) as exc:
        raise ValueError('无法识别图片内容，请确认文件为有效图片') from exc


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        'wb', dir=str(path.parent), delete=False, suffix='.tmp'
    ) as tf:
        tf.write(data)
        tmp_name = tf.name
    os.replace(tmp_name, str(path))


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        'w',
        dir=str(path.parent),
        delete=False,
        encoding='utf-8',
        suffix='.tmp',
    ) as tf:
        tf.write(text)
        tmp_name = tf.name
    os.replace(tmp_name, str(path))


class BuyerShowStorage:
    """Thread-safe JSON + asset storage rooted outside the repository."""

    def __init__(self, root: str | Path) -> None:
        self.root = ensure_outside_repo(Path(root)).resolve()
        self.sources_dir = self.root / 'sources'
        self.color_dir = self.root / 'color_library'
        self.outputs_dir = self.root / 'outputs'
        self.state_file = self.root / 'state.json'
        self.color_config_file = self.root / 'color_library.json'
        self._lock = threading.RLock()
        self._color_manager: ColorManager | None = None

    def ensure_dirs_sync(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self.sources_dir.mkdir(parents=True, exist_ok=True)
        self.color_dir.mkdir(parents=True, exist_ok=True)
        self.outputs_dir.mkdir(parents=True, exist_ok=True)

    def get_color_manager_sync(self) -> ColorManager:
        """Load ``ColorManager`` without ever overwriting a corrupted config."""
        with self._lock:
            self.ensure_dirs_sync()
            if self._color_manager is None:
                try:
                    self._color_manager = ColorManager(self.color_config_file)
                except ValueError as exc:
                    raise ColorConfigCorruptedError(str(exc)) from exc
            return self._color_manager

    def load_state_sync(self) -> dict[str, Any]:
        with self._lock:
            self.ensure_dirs_sync()
            if not self.state_file.exists():
                state = _default_state()
                _atomic_write_json(self.state_file, state)
                return state
            try:
                loaded = json.loads(self.state_file.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                loaded = {}
            base = _default_state()
            if isinstance(loaded, dict):
                if isinstance(loaded.get('sources'), dict):
                    base['sources'] = loaded['sources']
                if isinstance(loaded.get('tasks'), dict):
                    base['tasks'] = loaded['tasks']
                if isinstance(loaded.get('product_profile'), dict):
                    base['product_profile'].update(loaded['product_profile'])
            return base

    def _save_state_locked(self, state: dict[str, Any]) -> None:
        _atomic_write_json(self.state_file, state)

    def save_source_and_create_task_sync(
        self,
        *,
        filename: str,
        raw_bytes: bytes,
        mode: str = 'triptych',
        engine_mode: str = 'gateway',
        aspect_ratio: str = '9:16',
        draw_count: str = '1',
        custom_prompt: str = '',
        ai_model: str = '',
        review_model: str = '',
        source_relative_path: str | None = None,
        enable_fission: bool = False,
    ) -> dict[str, Any]:
        width, height, _ = _decode_and_measure_sync(raw_bytes)
        safe_name = _safe_filename(filename, default_ext='.png')
        image_id = f'src_{uuid.uuid4().hex[:12]}'
        task_id = f'bs_{uuid.uuid4().hex[:12]}'
        ext = Path(safe_name).suffix.lower() or '.png'
        disk_name = f'{image_id}{ext}'
        with self._lock:
            self.ensure_dirs_sync()
            dest = self.sources_dir / disk_name
            _atomic_write_bytes(dest, raw_bytes)
            now = _now_iso()
            state = self.load_state_sync()
            state['sources'][image_id] = {
                'image_id': image_id,
                'filename': safe_name,
                'disk_name': disk_name,
                'width': width,
                'height': height,
                'size_bytes': len(raw_bytes),
                'created_at': now,
            }
            task = {
                'task_id': task_id,
                'title': Path(safe_name).stem,
                'source_image_id': image_id,
                'source_filename': safe_name,
                'source_relative_path': source_relative_path,
                'source_sha256': sha256(raw_bytes).hexdigest(),
                'enable_fission': enable_fission,
                'mode': mode,
                'engine_mode': engine_mode,
                'aspect_ratio': aspect_ratio,
                'status': 'pending',
                'error_code': None,
                'error_message': None,
                'reverse_info': None,
                'conversation_id': '',
                'message_id': '',
                'detected_color': '',
                'matched_color_id': '',
                'matched_color_name': '',
                'is_fallback_color': False,
                'decision_reason': '',
                'drawn_images': [],
                'panorama_filename': None,
                'panorama_width': None,
                'panorama_height': None,
                'splits': [],
                'generation_model': ai_model,
                'review_model': review_model,
                'custom_prompt': custom_prompt,
                'draw_count': draw_count,
                'product_profile': None,
                'human_review': None,
                'elapsed_s': None,
                'created_at': now,
                'updated_at': now,
            }
            state['tasks'][task_id] = task
            self._save_state_locked(state)
            return dict(task)

    def get_task_sync(self, task_id: str) -> dict[str, Any] | None:
        with self._lock:
            state = self.load_state_sync()
            raw = state['tasks'].get(task_id)
            return dict(raw) if isinstance(raw, dict) else None

    def list_tasks_sync(self) -> list[dict[str, Any]]:
        with self._lock:
            state = self.load_state_sync()
            items = [
                dict(t) for t in state['tasks'].values() if isinstance(t, dict)
            ]
            items.sort(key=lambda t: t.get('created_at', ''), reverse=True)
            return items

    def update_task_sync(
        self, task_id: str, updates: dict[str, Any]
    ) -> dict[str, Any] | None:
        with self._lock:
            state = self.load_state_sync()
            task = state['tasks'].get(task_id)
            if not isinstance(task, dict):
                return None
            task.update(updates)
            task['updated_at'] = _now_iso()
            self._save_state_locked(state)
            return dict(task)

    def delete_tasks_sync(self, task_ids: list[str]) -> list[str]:
        deleted: list[str] = []
        with self._lock:
            state = self.load_state_sync()
            for tid in task_ids:
                task = state['tasks'].pop(tid, None)
                if task is None:
                    continue
                deleted.append(tid)
                out_dir = self.outputs_dir / tid
                if out_dir.exists():
                    shutil.rmtree(out_dir, ignore_errors=True)
            still_used_sources = {
                t.get('source_image_id')
                for t in state['tasks'].values()
                if isinstance(t, dict)
            }
            for src_id in list(state['sources'].keys()):
                if src_id not in still_used_sources:
                    src = state['sources'].pop(src_id, None)
                    if isinstance(src, dict) and src.get('disk_name'):
                        p = self.sources_dir / str(src['disk_name'])
                        p.unlink(missing_ok=True)
            if deleted:
                self._save_state_locked(state)
        return deleted

    def get_source_path_sync(self, image_id: str) -> Path | None:
        with self._lock:
            state = self.load_state_sync()
            src = state['sources'].get(image_id)
            if not isinstance(src, dict) or not src.get('disk_name'):
                return None
            candidate = (self.sources_dir / str(src['disk_name'])).resolve()
            if not candidate.is_relative_to(self.sources_dir.resolve()):
                return None
            return candidate if candidate.is_file() else None

    def get_first_source_path_sync(self) -> tuple[str, Path] | None:
        with self._lock:
            state = self.load_state_sync()
            for task in sorted(
                state['tasks'].values(),
                key=lambda t: t.get('created_at', ''),
                reverse=True,
            ):
                if not isinstance(task, dict):
                    continue
                sid = str(task.get('source_image_id') or '')
                if sid:
                    p = self.get_source_path_sync(sid)
                    if p is not None:
                        return sid, p
            for sid in state['sources']:
                p = self.get_source_path_sync(sid)
                if p is not None:
                    return sid, p
            return None

    def get_profile_sync(self) -> dict[str, Any]:
        with self._lock:
            state = self.load_state_sync()
            return dict(state.get('product_profile') or {})

    def save_profile_sync(self, profile: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            state = self.load_state_sync()
            cleaned = {
                'enabled': bool(profile.get('enabled', False)),
                'category': str(profile.get('category') or '').strip(),
                'name': str(profile.get('name') or '').strip(),
                'usage': str(profile.get('usage') or '').strip(),
                'image_id': profile.get('image_id'),
                'image_url': profile.get('image_url'),
            }
            state['product_profile'] = cleaned
            self._save_state_locked(state)
            return dict(cleaned)

    def save_color_image_sync(
        self, color_id: str, filename: str, raw_bytes: bytes
    ) -> Path:
        _decode_and_measure_sync(raw_bytes)
        safe_cid = re.sub(r'[^A-Za-z0-9_-]', '_', color_id) or 'color'
        safe_name = _safe_filename(filename, default_ext='.jpg')
        unique_name = f'{uuid.uuid4().hex[:8]}_{safe_name}'
        with self._lock:
            self.ensure_dirs_sync()
            dest = (self.color_dir / safe_cid / unique_name).resolve()
            if not dest.is_relative_to(self.color_dir.resolve()):
                raise ValueError('非法色系目录路径')
            _atomic_write_bytes(dest, raw_bytes)
            return dest

    def unlink_managed_color_image_sync(self, image_path: str) -> None:
        if not image_path:
            return
        target = Path(image_path).resolve()
        if target.is_file() and target.is_relative_to(self.color_dir.resolve()):
            target.unlink(missing_ok=True)

    def write_triptych_outputs_sync(
        self, task_id: str, triptych_bytes: bytes, stem: str
    ) -> dict[str, Any]:
        """Slice into a fresh staging dir with ``overwrite=False``, then promote."""
        clean_stem = _validated_triptych_stem(stem, task_id)
        with self._lock:
            self.ensure_dirs_sync()
            task_dir = (self.outputs_dir / task_id).resolve()
            if not task_dir.is_relative_to(self.outputs_dir.resolve()):
                raise ValueError('非法任务输出路径')
            stage_dir = Path(
                tempfile.mkdtemp(prefix='_stage_', dir=str(self.outputs_dir))
            )
            try:
                result = split_triptych(
                    triptych_bytes=triptych_bytes,
                    original_stem=clean_stem,
                    output_dir=stage_dir,
                    panorama_dir=stage_dir,
                    overwrite=False,
                )
                if task_dir.exists():
                    shutil.rmtree(task_dir, ignore_errors=True)
                task_dir.mkdir(parents=True, exist_ok=True)
                for src_file in stage_dir.iterdir():
                    if src_file.is_file():
                        os.replace(str(src_file), str(task_dir / src_file.name))
            finally:
                shutil.rmtree(stage_dir, ignore_errors=True)

        pano_path_str = result.get('panorama_path')
        pano_name: str | None = None
        pano_w: int | None = None
        pano_h: int | None = None
        if pano_path_str:
            p_path = task_dir / Path(pano_path_str).name
            if p_path.is_file():
                pano_name = p_path.name
                with Image.open(p_path) as pim:
                    pano_w, pano_h = pim.size

        splits_out: list[dict[str, Any]] = []
        for idx, raw_sp in enumerate(result.get('split_paths') or [], start=1):
            sp = task_dir / Path(raw_sp).name
            w, h = 0, 0
            if sp.is_file():
                with Image.open(sp) as sim:
                    w, h = sim.size
            splits_out.append({
                'index': idx,
                'label': f'连拍镜头 {idx} (9:16)',
                'filename': sp.name,
                'width': w,
                'height': h,
            })

        return {
            'panorama_filename': pano_name,
            'panorama_width': pano_w,
            'panorama_height': pano_h,
            'splits': splits_out,
        }

    def write_single_output_sync(
        self,
        task_id: str,
        img_bytes: bytes,
        stem: str,
        *,
        extra_frames: list[bytes] | None = None,
    ) -> dict[str, Any]:
        clean_stem = _validated_triptych_stem(stem, task_id)
        outputs = []
        for index, data in enumerate([img_bytes, *(extra_frames or [])], 1):
            _decode_and_measure_sync(data)
            with Image.open(io.BytesIO(data)) as opened:
                rgb = ImageOps.exif_transpose(opened).convert('RGB')
            trimmed, _ = trim_white_borders(rgb, max_trim_px=20)
            buf = io.BytesIO()
            trimmed.save(buf, format='PNG')
            label = '单图买家秀' if index == 1 else f'同场景镜头 {index - 1}'
            filename = (
                f'{clean_stem}_新买家秀.png'
                if index == 1
                else f'{clean_stem}_连拍_{index - 1:02d}.png'
            )
            outputs.append((
                {
                    'index': index,
                    'label': label,
                    'filename': filename,
                    'width': trimmed.width,
                    'height': trimmed.height,
                },
                buf.getvalue(),
            ))

        with self._lock:
            self.ensure_dirs_sync()
            task_dir = (self.outputs_dir / task_id).resolve()
            if not task_dir.is_relative_to(self.outputs_dir.resolve()):
                raise ValueError('非法任务输出路径')
            if task_dir.exists():
                shutil.rmtree(task_dir, ignore_errors=True)
            task_dir.mkdir(parents=True, exist_ok=True)
            for frame, data in outputs:
                _atomic_write_bytes(task_dir / frame['filename'], data)

        first = outputs[0][0]
        return {
            'panorama_filename': first['filename'],
            'panorama_width': first['width'],
            'panorama_height': first['height'],
            'splits': [frame for frame, _ in outputs],
        }

    def trim_task_borders_sync(self, task_id: str) -> dict[str, Any]:
        with self._lock:
            task = self.get_task_sync(task_id)
            if not task:
                raise FileNotFoundError(f'任务不存在: {task_id}')
            task_dir = (self.outputs_dir / task_id).resolve()
            if not task_dir.is_dir():
                raise FileNotFoundError('当前任务尚无输出图片')

            trimmed_count = 0
            updated_splits: list[dict[str, Any]] = []
            for sp in task.get('splits') or []:
                fname = str(sp.get('filename') or '')
                fpath = (task_dir / fname).resolve()
                if not fpath.is_file() or not fpath.is_relative_to(task_dir):
                    updated_splits.append(dict(sp))
                    continue
                with Image.open(fpath) as opened:
                    rgb = opened.convert('RGB')
                trimmed, borders = trim_white_borders(rgb, max_trim_px=25)
                if borders != (0, 0, 0, 0):
                    buf = io.BytesIO()
                    trimmed.save(buf, format='PNG')
                    _atomic_write_bytes(fpath, buf.getvalue())
                    trimmed_count += 1
                updated_splits.append({
                    **sp,
                    'width': trimmed.width,
                    'height': trimmed.height,
                })

            pano_name = task.get('panorama_filename')
            pano_w = task.get('panorama_width')
            pano_h = task.get('panorama_height')
            if isinstance(pano_name, str) and pano_name:
                ppath = (task_dir / pano_name).resolve()
                if (
                    ppath.is_file()
                    and ppath.is_relative_to(task_dir)
                    and pano_name
                    not in {s.get('filename') for s in updated_splits}
                ):
                    with Image.open(ppath) as opened:
                        rgb = opened.convert('RGB')
                    trimmed, borders = trim_white_borders(rgb, max_trim_px=25)
                    if borders != (0, 0, 0, 0):
                        buf = io.BytesIO()
                        trimmed.save(buf, format='PNG')
                        _atomic_write_bytes(ppath, buf.getvalue())
                        trimmed_count += 1
                    pano_w, pano_h = trimmed.width, trimmed.height

            updated = self.update_task_sync(
                task_id,
                {
                    'splits': updated_splits,
                    'panorama_width': pano_w,
                    'panorama_height': pano_h,
                },
            )
            return {
                'trimmed_count': trimmed_count,
                'task': updated,
            }

    def resolve_task_asset_sync(
        self, task_id: str, filename: str
    ) -> Path | None:
        safe = Path(filename or '').name
        if not safe:
            return None
        task_dir = (self.outputs_dir / task_id).resolve()
        candidate = (task_dir / safe).resolve()
        if (
            task_dir.parent != self.outputs_dir.resolve()
            or not candidate.is_relative_to(task_dir)
        ):
            return None
        if candidate.suffix.lower() not in SUPPORTED_IMAGE_EXTS:
            return None
        return candidate if candidate.is_file() else None

    def pack_export_zip_sync(self, task: dict[str, Any]) -> tuple[str, bytes]:
        task_id = str(task['task_id'])
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
            written_names: set[str] = set()
            for sp in task.get('splits') or []:
                fname = str(sp.get('filename') or '')
                fpath = self.resolve_task_asset_sync(task_id, fname)
                if fpath is not None and fname not in written_names:
                    zf.writestr(fname, fpath.read_bytes())
                    written_names.add(fname)
            pano_name = task.get('panorama_filename')
            if isinstance(pano_name, str) and pano_name not in written_names:
                ppath = self.resolve_task_asset_sync(task_id, pano_name)
                if ppath is not None:
                    zf.writestr(pano_name, ppath.read_bytes())

            rev = task.get('reverse_info') or {}
            summary_lines = [
                f'任务ID: {task_id}',
                f'原图文件: {task.get("source_filename", "")}',
                f'生成模式: {task.get("mode", "triptych")}',
                f'生图通道: {task.get("engine_mode", "gateway")}',
                f'会话ID: {task.get("conversation_id", "")}',
                f'反推主色调: {task.get("detected_color", "")}',
                f'匹配色系: {task.get("matched_color_name", "")}',
                f'匹配原因: {task.get("decision_reason", "")}',
                f'反推场景提示词: {rev.get("scene_prompt_cn", "")}',
            ]
            zf.writestr(
                'buyershow_summary.txt',
                '\n'.join(summary_lines).encode('utf-8'),
            )
        stem = Path(str(task.get('source_filename') or task_id)).stem
        safe_stem = _SAFE_NAME_RE.sub('_', stem).strip('._') or task_id
        return f'buyershow_{safe_stem}.zip', buf.getvalue()

    def clear_outputs_sync(self, task_id: str) -> None:
        with self._lock:
            task_dir = (self.outputs_dir / task_id).resolve()
            if (
                task_dir.is_relative_to(self.outputs_dir.resolve())
                and task_dir.exists()
            ):
                shutil.rmtree(task_dir, ignore_errors=True)
