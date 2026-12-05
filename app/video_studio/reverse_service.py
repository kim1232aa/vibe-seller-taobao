"""Reference import, optional batch analysis, migration preview, script apply."""

from __future__ import annotations

import asyncio
import hashlib
import os
from pathlib import Path
from typing import Any
import uuid

from app.video_studio import VideoStudioError, media, service, storage
from app.video_studio.acoustic_muse import MAX_MEDIA_UPLOAD_BYTES
from app.video_studio.migrate_stage2 import (
    migrate_product,
    native_script_request,
)
from app.video_studio.reverse_media import (
    extract_audio_sync,
    sample_timestamps,
    temporary_media_dir,
)
from app.video_studio.reverse_models import (
    MigrateRequest,
    ReferenceSource,
    ReverseOptions,
    ReverseState,
    TranscriptionResult,
)
from app.video_studio.reverse_stage1 import analyze_reference
from app.video_studio.reverse_store import (
    backup_project_before_apply_sync,
    get_state_sync,
    hydrate_state,
    table_payload_hash,
    update_state_sync,
)
from app.video_studio.safe_paths import validate_safe_local_media_path
from app.video_studio.state_helpers import claim_active, release_active
from app.video_studio.transcribe import transcribe_audio

_VIDEO_EXTENSIONS = frozenset({'.mp4', '.mov', '.webm', '.mkv'})


def batch_enabled(project_id: str) -> bool:
    return get_state_sync(project_id).options.batch_enabled or os.environ.get(
        'VIDEO_STUDIO_REVERSE_STAGE1',
        '0',
    ).strip().lower() in ('1', 'true', 'yes', 'on')


def _import_bytes_sync(
    project_id: str,
    filename: str,
    data: bytes,
) -> ReverseState:
    storage.get_project_sync(project_id)
    suffix = Path(filename).suffix.lower()
    if suffix not in _VIDEO_EXTENSIONS:
        raise VideoStudioError(
            'UNSUPPORTED_FILE_TYPE',
            '参考视频仅支持MP4/MOV/WebM/MKV',
            status_code=400,
        )
    if not data or len(data) > MAX_MEDIA_UPLOAD_BYTES:
        raise VideoStudioError(
            'MEDIA_TOO_LARGE',
            '参考视频须非空且不超过80MB',
            status_code=413,
        )
    relative = f'reverse/source_{uuid.uuid4().hex}{suffix}'
    output = storage.project_dir(project_id) / relative
    storage.write_bytes_atomic_sync(output, data)
    metadata = media.probe_media_sync(output)
    sample_timestamps(metadata.duration)
    reference = ReferenceSource(
        filename=Path(filename).name,
        rel_path=relative,
        sha256=hashlib.sha256(data).hexdigest(),
    )
    return update_state_sync(
        project_id,
        lambda state: state.model_copy(
            update={
                'reference': reference,
                'stage1': None,
                'stage2': None,
                'transcription': None,
                'last_error': '',
            }
        ),
    )


async def import_reference_upload(
    project_id: str,
    filename: str,
    data: bytes,
) -> ReverseState:
    claim_active(project_id)
    try:
        return await asyncio.to_thread(
            _import_bytes_sync, project_id, filename, data
        )
    finally:
        release_active(project_id)


def _import_local_sync(project_id: str, raw_path: str) -> ReverseState:
    path = validate_safe_local_media_path(raw_path)
    if path.stat().st_size > MAX_MEDIA_UPLOAD_BYTES:
        raise VideoStudioError(
            'MEDIA_TOO_LARGE', '参考视频超过80MB', status_code=413
        )
    return _import_bytes_sync(project_id, path.name, path.read_bytes())


async def run_stage1(
    project_id: str,
    *,
    path: str | None = None,
    options: ReverseOptions | None = None,
    client: Any = None,
) -> ReverseState:
    claim_active(project_id)
    try:
        if path:
            await asyncio.to_thread(_import_local_sync, project_id, path)
        state = await asyncio.to_thread(get_state_sync, project_id)
        if options is not None:
            state = await asyncio.to_thread(
                update_state_sync,
                project_id,
                lambda current: current.model_copy(update={'options': options}),
            )
        if state.reference is None:
            raise VideoStudioError(
                'REFERENCE_REQUIRED',
                '请先上传参考视频或选择授权路径',
                status_code=400,
            )
        config = state.options
        source = await asyncio.to_thread(
            storage.resolve_project_file_sync,
            project_id,
            state.reference.rel_path,
        )
        run_rel = f'reverse/run_{uuid.uuid4().hex}'
        output_dir = await asyncio.to_thread(storage.project_dir, project_id)
        result = await analyze_reference(
            source,
            output_dir / run_rel,
            requested_model=config.model,
            transcribe_mode=config.transcribe_mode,
            cloud_model=config.cloud_model,
            local_model=config.local_model,
            language=config.language,
            repair_max_rounds=config.repair_max_rounds,
            client=client,
        )
        result = result.model_copy(
            update={
                'frames': [
                    frame.model_copy(
                        update={
                            'rel_path': f'{run_rel}/{frame.rel_path}',
                        }
                    )
                    for frame in result.frames
                ]
            }
        )
        return await asyncio.to_thread(
            update_state_sync,
            project_id,
            lambda current: current.model_copy(
                update={
                    'stage1': result,
                    'stage2': None,
                    'transcription': result.transcription,
                    'last_error': '',
                    'last_issues': [],
                }
            ),
        )
    except VideoStudioError as exc:
        update: dict[str, Any] = {
            'last_error': exc.message,
            'last_issues': exc.detail_extra.get('issues', []),
            'stage1': None,
            'stage2': None,
        }
        if 'transcription' in exc.detail_extra:
            update['transcription'] = TranscriptionResult.model_validate(
                exc.detail_extra['transcription'],
            )
        await asyncio.to_thread(
            update_state_sync,
            project_id,
            lambda current: current.model_copy(update=update),
        )
        raise
    finally:
        release_active(project_id)


def _migration_signature(project, state: ReverseState) -> str:
    return table_payload_hash({
        'stage1': state.stage1.tables if state.stage1 else {},
        'reference': state.reference.sha256 if state.reference else '',
        'product_name': project.product_name,
        'selling_points': project.selling_points,
        'pain_points': project.pain_points,
        'style': project.style,
        'assets': [(asset.asset_id, asset.sha256) for asset in project.assets],
    })


async def run_migration(
    project_id: str,
    request: MigrateRequest,
    *,
    client: Any = None,
    reuse_batch_result: bool = False,
) -> ReverseState:
    claim_active(project_id)
    try:
        state = await asyncio.to_thread(get_state_sync, project_id)
        if state.stage1 is None:
            raise VideoStudioError(
                'REVERSE_REQUIRED',
                '请先完成参考视频四表拆解',
                status_code=409,
            )
        project = await asyncio.to_thread(storage.get_project_sync, project_id)
        source_hash = _migration_signature(project, state)
        batch_hash = ''
        if reuse_batch_result:
            batch_hash = table_payload_hash({
                'source': source_hash,
                'model': request.model or state.options.model,
                'request': request.model_dump(),
            })
            if state.stage2 and state.stage2.batch_request_hash == batch_hash:
                return state
        result = await migrate_product(
            state.stage1.tables,
            project,
            product_facts=request.product_facts,
            asset_ids=request.asset_ids,
            requested_model=request.model or state.options.model,
            repair_max_rounds=request.repair_max_rounds,
            client=client,
        )
        result = result.model_copy(
            update={
                'input_hash': source_hash,
                'batch_request_hash': batch_hash,
            }
        )
        return await asyncio.to_thread(
            update_state_sync,
            project_id,
            lambda current: current.model_copy(
                update={
                    'stage2': result,
                    'last_error': '',
                    'last_issues': [],
                }
            ),
        )
    except VideoStudioError as exc:
        error_message = exc.message
        error_issues = exc.detail_extra.get('issues', [])
        await asyncio.to_thread(
            update_state_sync,
            project_id,
            lambda current: current.model_copy(
                update={
                    'last_error': error_message,
                    'last_issues': error_issues,
                    'stage2': None,
                }
            ),
        )
        raise
    finally:
        release_active(project_id)


async def apply_migration(project_id: str, asset_ids: list[str]):
    claim_active(project_id)
    try:
        state = await asyncio.to_thread(get_state_sync, project_id)
        project = await asyncio.to_thread(storage.get_project_sync, project_id)
        if state.stage1 is None or state.stage2 is None:
            raise VideoStudioError(
                'MIGRATION_REQUIRED',
                '请先生成并检查迁移双表',
                status_code=409,
            )
        if (
            state.stage2.input_hash
            and state.stage2.input_hash
            != _migration_signature(
                project,
                state,
            )
        ):
            raise VideoStudioError(
                'MIGRATION_STALE',
                '商品资料或参考拆解已变化，请重新迁移后再导入',
                status_code=409,
            )
        request = native_script_request(
            state.stage1.tables,
            state.stage2,
            project,
            asset_ids,
        )
        if (
            project.script.summary == request.summary
            and project.script.voiceover_script == request.voiceover_script
            and project.script.shots == request.shots
        ):
            return project
        await asyncio.to_thread(backup_project_before_apply_sync, project_id)
        return await service.update_script_for_project(project_id, request)
    finally:
        release_active(project_id)


async def transcribe_reference(project_id: str, *, client: Any = None):
    claim_active(project_id)
    try:
        state = await asyncio.to_thread(get_state_sync, project_id)
        if state.reference is None:
            raise VideoStudioError(
                'REFERENCE_REQUIRED',
                '请先上传参考视频',
                status_code=400,
            )
        source = await asyncio.to_thread(
            storage.resolve_project_file_sync,
            project_id,
            state.reference.rel_path,
        )
        meta = await asyncio.to_thread(media.probe_media_sync, source)
        if not meta.has_audio:
            result = TranscriptionResult(
                status='skipped', message='视频没有音轨'
            )
        else:
            config = state.options
            async with temporary_media_dir() as scratch:
                audio = await asyncio.to_thread(
                    extract_audio_sync,
                    source,
                    scratch / 'audio.wav',
                )
                result = await transcribe_audio(
                    audio,
                    duration=meta.duration,
                    mode=config.transcribe_mode,
                    requested_model=config.model,
                    cloud_model=config.cloud_model,
                    local_model=config.local_model,
                    language=config.language,
                    client=client,
                )
        return await asyncio.to_thread(
            update_state_sync,
            project_id,
            lambda current: current.model_copy(
                update={
                    'transcription': result,
                    'last_error': result.message
                    if result.status == 'failed'
                    else '',
                }
            ),
        )
    finally:
        release_active(project_id)


async def get_state(project_id: str):
    state = await asyncio.to_thread(get_state_sync, project_id)
    return hydrate_state(project_id, state)
