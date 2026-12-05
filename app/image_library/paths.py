from __future__ import annotations

from dataclasses import dataclass
import hashlib
from pathlib import Path
import re
from typing import Any

from fastapi import HTTPException

from app import config
from app.free_studio.storage_utils import get_free_studio_root
from app.material_center.service_helpers import resolve_material_asset_path

IMAGE_SUFFIXES = frozenset({'.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp'})


@dataclass(frozen=True)
class LibraryPaths:
    home: Path
    data: Path
    downloads: Path
    materials: Path
    buyershow: Path
    free_studio: Path | None = None


def get_library_paths() -> LibraryPaths:
    return LibraryPaths(
        home=config.VIBE_SELLER_DIR,
        data=config.DATA_DIR,
        downloads=config.DOWNLOADS_DIR,
        materials=config.MATERIAL_CENTER_DIR,
        buyershow=config.VIBE_SELLER_DIR / 'buyershow',
        free_studio=get_free_studio_root(),
    )


def safe_segment(value: str) -> bool:
    return bool(value) and not (
        value.startswith('.')
        or any(c in value for c in '/\\:*?"<>|\x00\r\n')
        or value in {'CLAUDE.md', 'AGENTS.md'}
    )


def contained_path(
    raw: str, roots: tuple[Path, ...], *, require_exists: bool = True
) -> Path:
    if not isinstance(raw, str) or not raw or len(raw) > 2048:
        raise HTTPException(404, '图片路径不在允许范围内')
    normalized = raw.replace('\\', '/')
    if any(ord(c) < 32 for c in normalized) or '://' in normalized:
        raise HTTPException(404, '图片路径不在允许范围内')
    path = Path(normalized)
    if not path.parts or '..' in path.parts:
        raise HTTPException(404, '图片路径不在允许范围内')
    if not path.is_absolute() and not all(safe_segment(p) for p in path.parts):
        raise HTTPException(404, '图片路径不在允许范围内')
    try:
        for root in roots:
            if root.is_symlink():
                continue
            absolute_root = root.absolute()
            resolved_root = root.resolve()
            candidate = path if path.is_absolute() else absolute_root / path
            if not candidate.is_relative_to(absolute_root):
                continue
            relative = candidate.relative_to(absolute_root)
            if not all(safe_segment(part) for part in relative.parts):
                continue
            if any(
                (absolute_root / Path(*relative.parts[:idx])).is_symlink()
                for idx in range(1, len(relative.parts) + 1)
            ):
                continue
            resolved = candidate.resolve()
            if resolved == resolved_root or not resolved.is_relative_to(
                resolved_root
            ):
                continue
            if require_exists and not resolved.is_file():
                continue
            return resolved
    except (OSError, RuntimeError, ValueError) as exc:
        raise HTTPException(404, '图片路径无效或文件不存在') from exc
    raise HTTPException(404, '图片路径无效或文件不存在')


def resolve_image_path(record: Any, paths: LibraryPaths) -> Path:
    if record.source == 'main34':
        if record.task_id:
            if not safe_segment(record.task_id):
                raise HTTPException(404, '任务路径无效')
            roots = (paths.home / 'tasks' / record.task_id,)
        else:
            roots = (
                paths.home / 'tasks',
                paths.home / 'stores',
                paths.home / 'main_3_4',
                paths.downloads,
            )
    elif record.source == 'material':
        roots = (paths.materials, paths.downloads)
    elif record.source == 'free_studio':
        if (
            not record.session_id
            or not record.turn_id
            or not all(
                safe_segment(value)
                for value in (record.session_id, record.turn_id)
            )
        ):
            raise HTTPException(404, '自由生图会话路径无效')
        root = paths.free_studio or paths.home / 'free_studio'
        roots = (root / 'outputs' / record.session_id / record.turn_id,)
    elif record.source == 'imported':
        roots = (paths.data / 'image_library' / 'imports',)
    elif record.source == 'buyershow':
        if not record.task_id or not safe_segment(record.task_id):
            raise HTTPException(404, '任务路径无效')
        roots = (paths.buyershow / 'outputs' / record.task_id,)
    else:
        raise HTTPException(404, '图片来源无效')
    if Path(record.image_path).suffix.lower() not in IMAGE_SUFFIXES:
        raise HTTPException(404, '不支持的图片类型')
    candidate = contained_path(record.image_path, roots, require_exists=False)
    if record.source == 'material':
        candidate = resolve_material_asset_path(candidate)
    return contained_path(str(candidate), roots)


def buyer_image_id(task_id: str, filename: str) -> str:
    digest = hashlib.sha256(filename.encode('utf-8')).hexdigest()[:24]
    return f'buyershow:{task_id}:{digest}'


def safe_archive_name(value: str) -> str:
    return re.sub(r'[^\w.\-]', '_', value).strip('._')[:100] or 'image'
