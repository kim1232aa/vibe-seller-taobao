"""Per-project Muse story frames and reference picker."""

from __future__ import annotations

import asyncio
import hashlib
import io
from pathlib import Path
import re
from urllib.parse import urlencode

from PIL import Image

from app.muse import MuseError
from app.muse.store import MuseStore
from app.video_studio import grid_service, reverse_store, storage
from app.video_studio.image_gateway_helper import generate_studio_image
from app.video_studio.state_helpers import claim_active, release_active

_FRAME_NAME = re.compile(r'(?:muse-)?(?:slot-)?0?([1-9])\.png', re.I)


def legacy_frames(root: Path) -> list[Path]:
    """The nine story frames older projects kept among their references."""
    refs = root / 'stage7' / 'refs'
    frames = [refs / f'ref-{i}.png' for i in range(1, 10)]
    if all(p.is_file() and p.resolve() == p for p in frames):
        return frames
    return []


def storyboard_paths(root: Path) -> dict[int, Path]:
    folder = root / 'stage4' / 'muse'
    paths = {}
    for path in sorted(folder.glob('*.png')):
        match = _FRAME_NAME.fullmatch(path.name)
        if (
            match
            and path.resolve() == path
            and path.is_file()
        ):
            paths.setdefault(int(match[1]), path)
    for i, path in enumerate(legacy_frames(root), 1):
        paths.setdefault(i, path)
    return paths


def script_frames(project_id: str) -> tuple[list[Path], list[str]]:
    frames = storyboard_paths(storage.project_dir(project_id))
    if not frames:
        return [], []
    if len(frames) != 9:
        raise MuseError(
            'MUSE_STORYBOARD_INCOMPLETE',
            '请先补齐九张故事帧，再生成三段脚本',
            status_code=409,
        )
    ordered = [frames[i] for i in range(1, 10)]
    return ordered, [
        hashlib.sha256(p.read_bytes()).hexdigest() for p in ordered
    ]


def reference_choices(project_id: str) -> list[dict[str, str | int]]:
    project = storage.get_project_sync(project_id)
    store = MuseStore(project_id)
    base = f'/api/projects/{project.id}/stage7/muse/references/file?'
    rows = []
    frames = storyboard_paths(store.root)
    for index, path in sorted(frames.items()):
        value = path.relative_to(store.root).as_posix()
        rows.append(
            dict(
                kind='storyboardFiles',
                slot=index,
                value=value,
                label=f'分镜 {index}',
                url=base + urlencode({'file': value}),
            )
        )
    for char in project.characters.characters:
        if char.enabled and char.sheet_rel_path and char.sheet_url:
            rows.append(
                dict(
                    kind='characterImageIds',
                    value=char.char_id,
                    label=char.name,
                    url=char.sheet_url,
                )
            )
    for asset in project.assets:
        rows.append(
            dict(
                kind='productImageIds',
                value=asset.asset_id,
                label=asset.source_name or asset.filename,
                url=asset.preview_url or '',
            )
        )
    for path in sorted(store.path('stage7', 'refs').glob('*')):
        if (
            path in frames.values()
            or not path.is_file()
            or path.resolve() != path
            or path.suffix.lower() not in {'.jpg', '.jpeg', '.webp', '.png'}
        ):
            continue
        value = path.relative_to(store.root).as_posix()
        rows.append(
            dict(
                kind='customImageFiles',
                value=value,
                label=path.name,
                url=base + urlencode({'file': value}),
            )
        )
    return rows


def reference_image(project_id: str, file: str) -> Path:
    if not any(
        row['value'] == file
        and row['kind'] in {'storyboardFiles', 'customImageFiles'}
        for row in reference_choices(project_id)
    ):
        raise MuseError(
            'MUSE_REFERENCE_INVALID', '参考图不存在', status_code=404
        )
    return storage.resolve_project_file_sync(project_id, file)


def _asset_paths(project_id: str, names: list[str]) -> list[Path]:
    return [
        storage.resolve_project_file_sync(project_id, name) for name in names
    ]


def _save_frame(target: Path, raw: bytes) -> None:
    with Image.open(io.BytesIO(raw)) as source:
        out = io.BytesIO()
        source.convert('RGB').save(out, format='PNG')
    storage.write_bytes_atomic_sync(target, out.getvalue())


async def generate_frames(
    project_id: str,
    *,
    index: int | None = None,
    replace: bool = False,
    model: str | None = None,
    client=None,
    generate_fn=None,
    ratio=None,
):
    claim_active(project_id)
    try:
        project = await asyncio.to_thread(storage.get_project_sync, project_id)
        if not project.assets:
            raise MuseError('ASSETS_REQUIRED', '请先添加商品参考图')
        store = MuseStore(project_id)
        reverse = await asyncio.to_thread(
            reverse_store.get_state_sync, project_id
        )
        cells = grid_service.storyboard_cells(project, reverse)
        assets = {a.asset_id: a.rel_path for a in project.assets}
        references = [
            *assets.values(),
            *(
                c.sheet_rel_path
                for c in project.characters.characters
                if c.enabled and c.sheet_rel_path
            ),
        ]
        available = await asyncio.to_thread(storyboard_paths, store.root)
        for i in [index] if index is not None else range(1, 10):
            if not 1 <= i <= 9:
                raise MuseError(
                    'MUSE_REFERENCE_INVALID', '分镜编号应在 1 至 9 之间'
                )
            if i in available and not (replace and index is not None):
                continue
            cell = cells[i - 1]
            target = available.get(i)
            if target is None or target.parent != store.path('stage4', 'muse'):
                target = store.path('stage4', 'muse', f'{i:02d}.png')
            first = assets.get(cell['asset_id'])
            ordered = list(
                dict.fromkeys(([first] if first else []) + references)
            )
            paths = await asyncio.to_thread(_asset_paths, project.id, ordered)
            raw, *_ = await generate_studio_image(
                prompt=f'{project.product_name}，分镜 {i}：{cell["desc"]}。{cell["camera"]}，单幅故事帧，保持商品和角色一致。',
                aspect_ratio=ratio or project.aspect_ratio,
                reference_paths=paths,
                staging_parent=target.parent,
                requested_model=model,
                client=client,
                generate_fn=generate_fn,
            )
            await asyncio.to_thread(_save_frame, target, raw)
        return await asyncio.to_thread(reference_choices, project.id)
    finally:
        release_active(project_id)
