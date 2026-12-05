"""Atomic JSON persistence for video studio projects in user data dir."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import threading
import uuid

from app.video_studio import VideoStudioError
from app.video_studio.safe_paths import (
    ensure_outside_repo,
    get_video_studio_root,
    sanitize_asset_id,
    sanitize_project_id,
)
from app.video_studio.schemas import (
    CreateProjectRequest,
    DraftState,
    OutputConfirmationState,
    ProductAssetOut,
    ProjectStatus,
    VideoProjectOut,
    VideoState,
    VideoWritebackState,
)

_PROJECT_LOCKS: dict[str, threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _lock_for(project_id: str) -> threading.RLock:
    with _LOCKS_GUARD:
        lock = _PROJECT_LOCKS.get(project_id)
        if lock is None:
            lock = threading.RLock()
            _PROJECT_LOCKS[project_id] = lock
        return lock


def projects_root() -> Path:
    root = get_video_studio_root() / 'projects'
    ensure_outside_repo(root)
    root.mkdir(parents=True, exist_ok=True)
    return root


def project_dir(project_id: str) -> Path:
    clean_id = sanitize_project_id(project_id)
    target = projects_root() / clean_id
    ensure_outside_repo(target)
    return target


def project_manifest_path(project_id: str) -> Path:
    return project_dir(project_id) / 'project.json'


def write_bytes_atomic_sync(target: Path, data: bytes) -> Path:
    ensure_outside_repo(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f'.{target.stem}.', suffix='.tmp', dir=target.parent
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, 'wb') as handle:
            handle.write(data)
        os.replace(tmp_path, target)
        return target
    finally:
        tmp_path.unlink(missing_ok=True)


def write_json_atomic_sync(target: Path, payload: dict) -> Path:
    encoded = json.dumps(payload, ensure_ascii=False, indent=2).encode('utf-8')
    return write_bytes_atomic_sync(target, encoded)


def select_video_output(
    project: VideoProjectOut,
    video: VideoState,
    *,
    muse: dict | None = None,
) -> VideoProjectOut:
    """Select the output consumed by preview, draft export and writeback."""
    if (
        project.video.rel_path == video.rel_path
        and project.video.input_hash == video.input_hash
        and (muse is None or project.muse == muse)
    ):
        return project
    group_id = ((muse or {}).get('group') or {}).get('id')
    return project.model_copy(
        update={
            'video': video,
            'muse': muse if muse is not None else project.muse,
            'draft': DraftState(),
            'writeback': VideoWritebackState(
                store_id=project.store_id,
                item_id=project.item_id,
                muse_group_id=group_id,
                video_rel_path=video.rel_path,
            ),
            'confirmations': project.confirmations.model_copy(
                update={'output': OutputConfirmationState()}
            ),
            'completed_steps': list(
                dict.fromkeys([
                    *(
                        step
                        for step in project.completed_steps
                        if step not in ('draft', 'confirm_output', 'writeback')
                    ),
                    'compose',
                ])
            ),
            'current_step': '',
            'status': ProjectStatus.VIDEO_READY,
            'last_error': None,
        }
    )


def _legacy_remote_output(project: VideoProjectOut) -> VideoProjectOut:
    record = project.remote_tasks.get('stage7')
    if (
        project.video.rel_path
        or not record
        or record.provider != 'stage7_remote'
        or record.status != 'completed'
        or not record.output_path
    ):
        return project
    root = project_dir(project.id).resolve()
    target = (root / record.output_path).resolve()
    if (
        target.parent != root / 'stage7'
        or target.suffix.lower() != '.mp4'
        or not target.is_file()
        or not target.stat().st_size
    ):
        return project
    return select_video_output(
        project,
        VideoState(
            rel_path=target.relative_to(root).as_posix(),
            aspect_ratio=project.aspect_ratio,
            input_hash=f'{record.provider}:{record.task_id}',
            composed_at=record.updated_at or None,
        ),
    )


def hydrate_urls(project: VideoProjectOut) -> VideoProjectOut:
    """Attach computed preview/download URLs without mutating stored paths."""
    base = f'/api/video-studio/projects/{project.id}'
    assets = [
        a.model_copy(
            update={'preview_url': f'{base}/assets/{a.asset_id}/file'}
        )
        for a in project.assets
    ]
    tts = project.tts
    if tts.mp3_rel_path or tts.srt_rel_path:
        tts = tts.model_copy(
            update={
                'mp3_download_url': (
                    f'{base}/tts/download?kind=mp3' if tts.mp3_rel_path else None
                ),
                'srt_download_url': (
                    f'{base}/tts/download?kind=srt' if tts.srt_rel_path else None
                ),
            }
        )
    video = project.video
    if video.rel_path:
        video = video.model_copy(
            update={
                'video_url': f'{base}/video/download?attachment=0',
                'download_url': f'{base}/video/download?attachment=1',
            }
        )
    draft = project.draft
    if draft.zip_rel_path:
        draft = draft.model_copy(
            update={'zip_download_url': f'{base}/draft/download'}
        )
    grid = project.grid
    if grid.image_rel_path:
        grid = grid.model_copy(
            update={
                'image_url': f'{base}/stage4/grid/image',
                'download_url': f'{base}/stage4/grid/image?attachment=1',
            }
        )
    chars_board = project.characters
    if chars_board.characters:
        hydrated_chars = [
            c.model_copy(
                update={
                    'sheet_url': (
                        f'{base}/characters/{c.char_id}/image'
                        if c.sheet_rel_path
                        else None
                    ),
                    'sheet_download_url': (
                        f'{base}/characters/{c.char_id}/image?attachment=1'
                        if c.sheet_rel_path
                        else None
                    ),
                }
            )
            for c in chars_board.characters
        ]
        chars_board = chars_board.model_copy(
            update={'characters': hydrated_chars}
        )
    stage6 = project.stage6_template
    if stage6.markdown_rel_path or stage6.pack_zip_rel_path:
        stage6 = stage6.model_copy(
            update={
                'markdown_download_url': (
                    f'{base}/stage6/export?format=markdown'
                    if stage6.markdown_rel_path
                    else None
                ),
                'pack_zip_download_url': (
                    f'{base}/stage6/pack'
                    if stage6.pack_zip_rel_path
                    else None
                ),
            }
        )
    return project.model_copy(
        update={
            'assets': assets,
            'tts': tts,
            'video': video,
            'draft': draft,
            'grid': grid,
            'characters': chars_board,
            'stage6_template': stage6,
        }
    )


def create_project_sync(req: CreateProjectRequest) -> VideoProjectOut:
    project_id = f'vs_{uuid.uuid4().hex[:12]}'
    pdir = project_dir(project_id)
    now = now_iso()
    prod_name = (req.product_name or req.title).strip()
    project = VideoProjectOut(
        id=project_id,
        store_id=req.store_id or None,
        item_id=req.item_id or None,
        title=req.title,
        product_name=prod_name,
        selling_points=[s.strip() for s in req.selling_points if s.strip()],
        pain_points=[s.strip() for s in req.pain_points if s.strip()],
        aspect_ratio=req.aspect_ratio,
        resolution=req.resolution,
        style=req.style or '现代极简商业风',
        strategy_id=req.strategy_id or 'auto',
        preset_slot_id=req.preset_slot_id or 'main_01',
        prompt_mode=req.prompt_mode,
        creative_prompt_key=(
            req.prompt_mode
            if req.prompt_mode != 'taobao_storyboard'
            else 'taobao_storyboard_adapter'
        ),
        has_spoken_line=req.has_spoken_line,
        status=ProjectStatus.DRAFT,
        created_at=now,
        updated_at=now,
    )
    with _lock_for(project_id):
        pdir.mkdir(parents=True, exist_ok=True)
        (pdir / 'assets').mkdir(exist_ok=True)
        write_json_atomic_sync(
            project_manifest_path(project_id), project.model_dump(mode='json')
        )
    return hydrate_urls(project)


def get_project_sync(project_id: str) -> VideoProjectOut:
    clean_id = sanitize_project_id(project_id)
    manifest = project_manifest_path(clean_id)
    with _lock_for(clean_id):
        if not manifest.is_file():
            raise VideoStudioError(
                'PROJECT_NOT_FOUND',
                f'未找到视频项目：{clean_id}',
                status_code=404,
            )
        try:
            data = json.loads(manifest.read_text(encoding='utf-8'))
            project = _legacy_remote_output(VideoProjectOut.model_validate(data))
        except Exception as exc:
            raise VideoStudioError(
                'PROJECT_CORRUPT',
                f'项目状态文件损坏：{clean_id}',
                status_code=500,
            ) from exc
    return hydrate_urls(project)


def update_project_sync(
    project_id: str, mutate: Callable[[VideoProjectOut], VideoProjectOut]
) -> VideoProjectOut:
    clean_id = sanitize_project_id(project_id)
    manifest = project_manifest_path(clean_id)
    with _lock_for(clean_id):
        if not manifest.is_file():
            raise VideoStudioError(
                'PROJECT_NOT_FOUND',
                f'未找到视频项目：{clean_id}',
                status_code=404,
            )
        raw = json.loads(manifest.read_text(encoding='utf-8'))
        current = _legacy_remote_output(VideoProjectOut.model_validate(raw))
        updated = mutate(current)
        if not updated.updated_at or updated.updated_at == current.updated_at:
            updated = updated.model_copy(update={'updated_at': now_iso()})
        write_json_atomic_sync(manifest, updated.model_dump(mode='json'))
    return hydrate_urls(updated)


def list_projects_sync(
    *,
    store_id: str | None = None,
    item_id: str | None = None,
    unfinished_only: bool = False,
) -> list[VideoProjectOut]:
    root = projects_root()
    out: list[VideoProjectOut] = []
    for entry in sorted(root.iterdir()):
        if not entry.is_dir() or entry.is_symlink():
            continue
        manifest = entry / 'project.json'
        if not manifest.is_file():
            continue
        try:
            proj = get_project_sync(entry.name)
        except VideoStudioError:
            continue
        if store_id and proj.store_id != store_id:
            continue
        if item_id and proj.item_id != item_id:
            continue
        if unfinished_only and proj.status == ProjectStatus.COMPLETED:
            continue
        out.append(proj)
    out.sort(key=lambda p: (p.updated_at, p.created_at), reverse=True)
    return out


def delete_project_sync(project_id: str) -> None:
    clean_id = sanitize_project_id(project_id)
    pdir = project_dir(clean_id)
    with _lock_for(clean_id):
        if not pdir.is_dir():
            raise VideoStudioError(
                'PROJECT_NOT_FOUND',
                f'未找到视频项目：{clean_id}',
                status_code=404,
            )
        ensure_outside_repo(pdir)
        shutil.rmtree(pdir)


def store_project_asset_sync(
    project_id: str,
    *,
    raw_bytes: bytes,
    width: int,
    height: int,
    ext: str,
    source_type: str,
    source_name: str,
) -> tuple[VideoProjectOut, ProductAssetOut]:
    clean_id = sanitize_project_id(project_id)
    asset_id = f'asset_{uuid.uuid4().hex[:10]}'
    filename = f'{asset_id}.{ext}'
    rel_path = f'assets/{filename}'
    dest = project_dir(clean_id) / rel_path
    write_bytes_atomic_sync(dest, raw_bytes)
    digest = hashlib.sha256(raw_bytes).hexdigest()
    asset = ProductAssetOut(
        asset_id=asset_id,
        filename=filename,
        rel_path=rel_path,
        source_type='upload' if source_type == 'upload' else 'local_path',
        source_name=Path(source_name).name[:120],
        width=width,
        height=height,
        format=ext,
        size_bytes=len(raw_bytes),
        sha256=digest,
        created_at=now_iso(),
    )

    def _mutate(p: VideoProjectOut) -> VideoProjectOut:
        next_assets = [*p.assets, asset]
        next_conf = p.confirmations.model_copy(
            update={
                'images': p.confirmations.images.model_copy(
                    update={'confirmed': False, 'confirmed_at': None}
                ),
                'output': p.confirmations.output.model_copy(
                    update={'confirmed': False, 'confirmed_at': None}
                ),
            }
        )
        next_status = (
            ProjectStatus.DRAFT
            if p.status
            in (ProjectStatus.IMAGES_CONFIRMED, ProjectStatus.COMPLETED)
            else p.status
        )
        return p.model_copy(
            update={
                'assets': next_assets,
                'confirmations': next_conf,
                'status': next_status,
                'last_error': None,
            }
        )

    updated = update_project_sync(clean_id, _mutate)
    hydrated_asset = next(
        a for a in updated.assets if a.asset_id == asset.asset_id
    )
    return updated, hydrated_asset


def remove_project_asset_sync(
    project_id: str, asset_id: str
) -> VideoProjectOut:
    clean_id = sanitize_project_id(project_id)
    clean_asset = sanitize_asset_id(asset_id)

    def _mutate(p: VideoProjectOut) -> VideoProjectOut:
        target = next((a for a in p.assets if a.asset_id == clean_asset), None)
        if target is None:
            raise VideoStudioError(
                'ASSET_NOT_FOUND', '商品图片素材不存在', status_code=404
            )
        file_path = (project_dir(clean_id) / target.rel_path).resolve()
        proj_root = project_dir(clean_id).resolve()
        if file_path.is_relative_to(proj_root) and file_path.is_file():
            file_path.unlink(missing_ok=True)
        remaining = [a for a in p.assets if a.asset_id != clean_asset]
        next_conf = p.confirmations.model_copy(
            update={
                'images': p.confirmations.images.model_copy(
                    update={
                        'confirmed': False,
                        'confirmed_at': None,
                        'asset_ids': [
                            aid
                            for aid in p.confirmations.images.asset_ids
                            if aid != clean_asset
                        ],
                    }
                ),
                'output': p.confirmations.output.model_copy(
                    update={'confirmed': False, 'confirmed_at': None}
                ),
            }
        )
        return p.model_copy(
            update={
                'assets': remaining,
                'confirmations': next_conf,
                'status': ProjectStatus.DRAFT
                if p.status == ProjectStatus.IMAGES_CONFIRMED
                else p.status,
            }
        )

    return update_project_sync(clean_id, _mutate)


def resolve_project_file_sync(project_id: str, rel_path: str) -> Path:
    pdir = project_dir(project_id).resolve()
    candidate = (pdir / rel_path).resolve()
    if not candidate.is_relative_to(pdir) or candidate == pdir:
        raise VideoStudioError(
            'PATH_TRAVERSAL', '非法的项目内部路径', status_code=400
        )
    if not candidate.is_file():
        raise VideoStudioError(
            'FILE_NOT_FOUND', '请求的产物文件不存在', status_code=404
        )
    return candidate
