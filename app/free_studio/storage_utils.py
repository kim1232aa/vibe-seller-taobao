"""Atomic file/JSON helpers and path containment guards for Free Studio."""

from __future__ import annotations

from datetime import UTC, datetime
import io
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any

from PIL import Image, ImageOps, UnidentifiedImageError

from app import config as app_config
from app.free_studio import FreeStudioError

SUPPORTED_IMAGE_EXTS = frozenset({'.png', '.jpg', '.jpeg', '.webp', '.bmp'})
MAX_IMAGE_BYTES = 20 * 1024 * 1024
_ID_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$')
_SAFE_NAME_RE = re.compile(r'[^A-Za-z0-9._\-\u4e00-\u9fa5]')
_REPO_ROOT = Path(__file__).resolve().parents[2]


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


def ensure_outside_repo(target: Path) -> Path:
    """Reject any persistence root inside the source repository."""
    resolved = target.resolve()
    repo_resolved = _REPO_ROOT.resolve()
    if resolved == repo_resolved or resolved.is_relative_to(repo_resolved):
        raise FreeStudioError(
            'invalid_storage_root',
            f'数据目录必须位于仓库外（当前：{resolved}）',
            status_code=500,
        )
    return target


def get_free_studio_root() -> Path:
    """Return ``<VIBE_SELLER_DIR>/free_studio`` outside the repository."""
    override = os.environ.get('FREE_STUDIO_DIR', '').strip()
    if override:
        return ensure_outside_repo(Path(override))
    env_home = os.environ.get('VIBE_HOME', '').strip()
    base = Path(env_home) if env_home else Path(app_config.VIBE_SELLER_DIR)
    return ensure_outside_repo(base / 'free_studio')


def sanitize_id(value: str, label: str = 'ID') -> str:
    cleaned = (value or '').strip()
    if not _ID_RE.fullmatch(cleaned) or '..' in cleaned:
        raise FreeStudioError('invalid_id', f'无效的 {label}', status_code=400)
    return cleaned


def safe_filename(raw: str, default_ext: str = '.png') -> str:
    base = Path(raw or '').name or f'image{default_ext}'
    stem = _SAFE_NAME_RE.sub('_', Path(base).stem).strip('._') or 'image'
    suffix = Path(base).suffix.lower()
    if suffix not in SUPPORTED_IMAGE_EXTS:
        suffix = default_ext
    return f'{stem[:64]}{suffix}'


def decode_and_measure_sync(raw_bytes: bytes) -> tuple[int, int, str]:
    if not raw_bytes:
        raise FreeStudioError('empty_image', '图片内容为空', status_code=400)
    if len(raw_bytes) > MAX_IMAGE_BYTES:
        raise FreeStudioError(
            'file_too_large', '图片体积超过 20MB 上限', status_code=413
        )
    try:
        with Image.open(io.BytesIO(raw_bytes)) as opened:
            transposed = ImageOps.exif_transpose(opened)
            transposed.load()
            fmt = (opened.format or 'PNG').upper()
            return transposed.width, transposed.height, fmt
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise FreeStudioError(
            'invalid_image',
            f'无法识别图片内容，请确认文件为有效图片: {exc}',
            status_code=400,
        ) from exc


def atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        'wb', dir=str(path.parent), delete=False, suffix='.tmp'
    ) as tf:
        tf.write(data)
        tmp_name = tf.name
    os.replace(tmp_name, str(path))


def atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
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


def contained_file(base: Path, candidate: Path) -> Path:
    base_resolved = base.resolve()
    resolved = candidate.resolve()
    if (
        resolved == base_resolved
        or not resolved.is_relative_to(base_resolved)
        or not resolved.is_file()
    ):
        raise FreeStudioError(
            'not_found', '文件不存在或路径越界', status_code=404
        )
    return resolved
