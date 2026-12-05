from __future__ import annotations

from hashlib import sha256
import io
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
from typing import Any
import zipfile

from app.buyershow.burst import validate_burst
from app.buyershow.gateway import BuyerShowError
from app.buyershow.schemas import FolderExportRequest, FolderImportOut
from app.buyershow.serializers import serialize_task
from app.buyershow.storage import BuyerShowStorage, _decode_and_measure_sync

MAX_FOLDER_BYTES = 256 * 1024 * 1024
_INVALID_COMPONENT = re.compile(r'[<>:"\\|?*\x00-\x1f\x7f]')


def safe_parts(value: str) -> list[str]:
    parts = value.split('/')
    if len(value) > 512 or any(
        not part
        or part in ('.', '..')
        or len(part) > 120
        or part != part.strip()
        or part.endswith('.')
        or _INVALID_COMPONENT.search(part)
        or PureWindowsPath(part).is_reserved()
        for part in parts
    ):
        raise BuyerShowError(
            'invalid_request', '不安全的相对目录或文件名', status_code=400
        )
    return parts


def _frames(storage: BuyerShowStorage, task: dict[str, Any]) -> list[Path]:
    task_id = task['task_id']
    splits = task.get('splits') or []
    expected = (
        5
        if task.get('enable_fission')
        else 1
        if task.get('mode') == 'single'
        else 3
    )
    if len(splits) != expected or not task.get('panorama_filename'):
        return []
    names = list(
        dict.fromkeys(
            [frame['filename'] for frame in task.get('splits', [])]
            + (
                [task['panorama_filename']]
                if task.get('panorama_filename')
                else []
            )
        )
    )
    paths = []
    for name in names:
        path = storage.resolve_task_asset_sync(task_id, name)
        if path is None:
            return []
        paths.append(path)
    return paths


def import_folder_sync(
    storage: BuyerShowStorage,
    entries: list[tuple[str, bytes]],
    options: dict[str, Any],
) -> list[FolderImportOut]:
    validate_burst(
        options['enable_fission'],
        options['mode'],
        options['engine_mode'],
        options['aspect_ratio'],
    )
    try:
        validated = [
            (safe_parts(path), data, sha256(data).hexdigest())
            for path, data in entries
        ]
        for _, data, _ in validated:
            _decode_and_measure_sync(data)
    except ValueError as exc:
        raise BuyerShowError(
            'invalid_request', str(exc), status_code=400
        ) from exc

    recipe = {
        **options,
        'product_profile': storage.get_profile_sync(),
        'color_id': '',
    }
    wanted = {digest for _, _, digest in validated}
    matches = {}
    for task in storage.list_tasks_sync():
        if task['status'] != 'succeeded':
            continue
        previous = task.get('folder_recipe') or {
            **{
                key: task.get(key, '')
                for key in (
                    'mode',
                    'engine_mode',
                    'aspect_ratio',
                    'draw_count',
                    'custom_prompt',
                    'review_model',
                    'product_profile',
                )
            },
            'ai_model': task.get('generation_model') or '',
            'enable_fission': False,
            'color_id': '',
        }
        if previous != recipe:
            continue
        digest = task.get('source_sha256')
        if not digest:
            source = storage.get_source_path_sync(task['source_image_id'])
            if source is None:
                continue
            digest = sha256(source.read_bytes()).hexdigest()
        if (
            digest in wanted
            and digest not in matches
            and _frames(storage, task)
        ):
            matches[digest] = task

    return [
        FolderImportOut(
            relative_path='/'.join(parts),
            reused=digest in matches,
            task=serialize_task(
                matches.get(digest)
                or storage.save_source_and_create_task_sync(
                    filename=parts[-1],
                    raw_bytes=data,
                    source_relative_path='/'.join(parts),
                    **options,
                )
            ),
        )
        for parts, data, digest in validated
    ]


def pack_folder_sync(
    storage: BuyerShowStorage, request: FolderExportRequest
) -> bytes:
    root = safe_parts(request.directory)
    if len(root) != 1:
        raise BuyerShowError(
            'invalid_request', '导出根目录只允许一个名称', status_code=400
        )
    sources = [
        (entry.task_id, safe_parts(entry.relative_path))
        for entry in request.entries
    ]
    tasks = {task['task_id']: task for task in storage.list_tasks_sync()}
    buf = io.BytesIO()
    used = set()
    total = 0
    with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        for task_id, parts in sources:
            task = tasks.get(task_id)
            if not task or not serialize_task(task).export_allowed:
                continue
            frames = _frames(storage, task)
            group = PurePosixPath(parts[-1]).stem.strip(' .') or 'scene'
            parent = parts[:-1] if request.keep_structure else []
            for index, frame in enumerate(frames, 1):
                name = '/'.join([
                    *root,
                    *parent,
                    f'{group[:65]}_{task_id}_{index:02d}{frame.suffix}',
                ])
                if name.casefold() in used:
                    continue
                data = frame.read_bytes()
                total += len(data)
                if total > MAX_FOLDER_BYTES:
                    raise BuyerShowError(
                        'export_too_large',
                        '请缩小本次导出范围',
                        status_code=413,
                    )
                used.add(name.casefold())
                archive.writestr(name, data)
    if not used:
        raise BuyerShowError(
            'invalid_request',
            '没有人工审核通过且文件完整的素材',
            status_code=400,
        )
    return buf.getvalue()
