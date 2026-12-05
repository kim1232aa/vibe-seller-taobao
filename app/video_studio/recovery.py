"""Crash recovery, restart scanning, and anti-duplicate-billing claims."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import hashlib
import json
from pathlib import Path
from typing import Any
import zipfile

import httpx

from app import vision
from app.video_studio import VideoStudioError
from app.video_studio.media import (
    probe_audio_duration_sync,
    probe_media_sync,
)
from app.video_studio.schemas import (
    ProjectStatus,
    RecoveryInfo,
    RecoveryScanResponse,
    RemoteTaskRecord,
    VideoProjectOut,
)
from app.video_studio.storage import (
    list_projects_sync,
    now_iso,
    project_dir,
    update_project_sync,
)

RemoteCheckerFn = Callable[[RemoteTaskRecord], Awaitable[dict[str, Any]]]


def compute_input_hash(payload: dict[str, Any]) -> str:
    """Stable SHA-256 fingerprint of step parameters for idempotent claims."""
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode(
        'utf-8'
    )
    return hashlib.sha256(encoded).hexdigest()[:24]


def check_valid_zip_sync(zip_path: Path) -> int | None:
    if not zip_path.is_file() or zip_path.stat().st_size <= 0:
        return None
    try:
        with zipfile.ZipFile(zip_path, 'r') as zf:
            if not zf.namelist():
                return None
    except zipfile.BadZipFile:
        return None
    return zip_path.stat().st_size


def _count_srt_cues(srt_path: Path) -> tuple[int, list[str]]:
    if not srt_path.is_file():
        return 0, []
    text = srt_path.read_text(encoding='utf-8', errors='replace')
    blocks = [b.strip() for b in text.split('\n\n') if b.strip()]
    lines: list[str] = []
    for block in blocks[:20]:
        parts = [ln.strip() for ln in block.splitlines() if ln.strip()]
        if len(parts) >= 3:
            lines.append(' '.join(parts[2:]))
    return len(blocks), lines


def _probe_tts_duration_best_effort(mp3_path: Path) -> float | None:
    try:
        return probe_audio_duration_sync(mp3_path)
    except VideoStudioError:
        return None


def claim_existing_step_output_sync(
    project: VideoProjectOut, step: str
) -> tuple[VideoProjectOut, bool]:
    """Claim valid local output on disk if present; never overwrites artifacts."""
    pdir = project_dir(project.id)
    now = now_iso()

    if step == 'tts':
        mp3_path = pdir / 'audio' / 'voiceover.mp3'
        srt_path = pdir / 'audio' / 'voiceover.srt'
        if (
            mp3_path.is_file()
            and mp3_path.stat().st_size > 0
            and srt_path.is_file()
            and srt_path.stat().st_size > 0
        ):
            cues_count, preview = _count_srt_cues(srt_path)
            duration = _probe_tts_duration_best_effort(mp3_path)
            completed = list(dict.fromkeys([*project.completed_steps, 'tts']))
            next_tts = project.tts.model_copy(
                update={
                    'mp3_rel_path': 'audio/voiceover.mp3',
                    'srt_rel_path': 'audio/voiceover.srt',
                    'size_bytes': mp3_path.stat().st_size,
                    'duration_sec': duration,
                    'srt_cues_count': cues_count,
                    'srt_preview': preview,
                    'generated_at': project.tts.generated_at or now,
                }
            )
            return (
                project.model_copy(
                    update={
                        'tts': next_tts,
                        'completed_steps': completed,
                        'current_step': '',
                        'status': ProjectStatus.TTS_READY,
                        'last_error': None,
                        'recovery_info': RecoveryInfo(
                            needs_recovery=False,
                            recovered_at=now,
                            claim_action='claimed_existing_tts',
                            detail='发现并认领本地已有 TTS MP3+SRT 产物，未重复扣费/调用',
                        ),
                    }
                ),
                True,
            )

    if step == 'compose':
        remote = project.remote_tasks.get('stage7')
        rel = project.video.rel_path
        if (
            not rel
            and remote
            and remote.provider == 'stage7_remote'
            and remote.status == 'completed'
        ):
            rel = remote.output_path
        rel = rel or 'stage7/merged-video.mp4'
        mp4_path = (pdir / rel).resolve()
        if (
            mp4_path.is_relative_to((pdir / 'stage7').resolve())
            and mp4_path.is_file()
            and mp4_path.stat().st_size > 0
        ):
            try:
                meta = probe_media_sync(mp4_path)
            except VideoStudioError:
                return project, False
            completed = list(
                dict.fromkeys([*project.completed_steps, 'compose'])
            )
            next_video = project.video.model_copy(
                update={
                    'rel_path': rel,
                    'meta': meta,
                    'composed_at': project.video.composed_at or now,
                }
            )
            return (
                project.model_copy(
                    update={
                        'video': next_video,
                        'completed_steps': completed,
                        'current_step': '',
                        'status': ProjectStatus.VIDEO_READY,
                        'last_error': None,
                        'recovery_info': RecoveryInfo(
                            needs_recovery=False,
                            recovered_at=now,
                            claim_action='claimed_existing_video',
                            detail='发现并认领已有 MP4 成片，已完成 ffprobe 校验，未重复合成',
                        ),
                    }
                ),
                True,
            )

    if step == 'draft':
        drafts_dir = pdir / 'drafts'
        draft_name = project.draft.draft_name
        zip_path: Path | None = None
        if draft_name:
            cand = drafts_dir / f'{draft_name}.zip'
            if check_valid_zip_sync(cand):
                zip_path = cand
        if zip_path is None and drafts_dir.is_dir():
            zips = sorted(drafts_dir.glob('*.zip'))
            for cand in zips:
                if check_valid_zip_sync(cand):
                    zip_path = cand
                    draft_name = cand.stem
                    break
        if zip_path is not None and draft_name:
            size = zip_path.stat().st_size
            completed = list(dict.fromkeys([*project.completed_steps, 'draft']))
            next_draft = project.draft.model_copy(
                update={
                    'draft_name': draft_name,
                    'draft_rel_dir': f'drafts/{draft_name}',
                    'zip_rel_path': f'drafts/{zip_path.name}',
                    'zip_size_bytes': size,
                    'created_at': project.draft.created_at or now,
                }
            )
            return (
                project.model_copy(
                    update={
                        'draft': next_draft,
                        'completed_steps': completed,
                        'current_step': '',
                        'status': ProjectStatus.DRAFT_READY,
                        'last_error': None,
                        'recovery_info': RecoveryInfo(
                            needs_recovery=False,
                            recovered_at=now,
                            claim_action='claimed_existing_draft',
                            detail=f'发现并认领已有剪映草稿包：{zip_path.name}',
                        ),
                    }
                ),
                True,
            )

    return project, False


async def default_remote_task_checker(
    record: RemoteTaskRecord,
) -> dict[str, Any]:
    """Query status for a tracked remote task ID when supported."""
    if record.provider == 'kie' and record.task_id:
        api_key = vision.get_kie_api_key()
        if not api_key:
            return {
                'status': 'unverified',
                'detail': '缺少 kie.ai API Key，无法核查远端任务状态',
            }
        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                resp = await client.get(
                    'https://api.kie.ai/api/v1/jobs/recordInfo',
                    params={'taskId': record.task_id},
                    headers={'Authorization': f'Bearer {api_key}'},
                )
            data = (resp.json().get('data') or {}) if resp.status_code == 200 else {}
            state = str(data.get('state') or '').lower()
            if state == 'success':
                return {'status': 'done', 'data': data}
            if state == 'fail':
                return {
                    'status': 'failed',
                    'detail': str(data.get('failMsg') or '远端任务失败'),
                }
            if state:
                return {'status': 'running', 'detail': f'远端状态：{state}'}
        except (httpx.HTTPError, ValueError):
            return {
                'status': 'unverified',
                'detail': '查询远端任务失败，需人工确认后再决定是否重提',
            }
    return {
        'status': 'unverified',
        'detail': f'已存在远端任务 ID ({record.task_id})，需先确认或显式重置，禁止盲目重复扣费',
    }


async def claim_unfinished_remote_tasks(
    project: VideoProjectOut,
    *,
    remote_checker: RemoteCheckerFn | None = None,
) -> tuple[VideoProjectOut, bool]:
    """Check and claim tracked unfinished remote tasks on *project*."""
    checker = remote_checker or default_remote_task_checker
    changed = False
    now = now_iso()
    next_tasks = dict(project.remote_tasks)
    next_status = project.status
    next_recovery = project.recovery_info
    next_current = project.current_step

    for step, rec in list(next_tasks.items()):
        if rec.status in ('done', 'completed', 'claimed', 'failed'):
            continue
        res = await checker(rec)
        remote_state = str(res.get('status') or 'unverified').lower()
        detail = str(res.get('detail') or '')
        if remote_state == 'done':
            output_path = res.get('output_path') or rec.output_path
            next_tasks[step] = rec.model_copy(
                update={
                    'status': 'claimed',
                    'output_path': output_path,
                    'message': detail or '远端任务已完成并认领',
                    'checked_at': now,
                    'updated_at': now,
                }
            )
            next_recovery = RecoveryInfo(
                needs_recovery=False,
                recovered_at=now,
                claim_action='claimed_remote_done',
                detail=f'已认领远端已完成任务 {rec.task_id}（{step}），避免重复扣费',
            )
            if next_status == ProjectStatus.RUNNING:
                next_status = ProjectStatus.PAUSED_INTERRUPTED
                next_current = ''
            changed = True
        elif remote_state == 'running':
            next_tasks[step] = rec.model_copy(
                update={
                    'status': 'running',
                    'message': detail or '远端仍在执行中',
                    'checked_at': now,
                    'updated_at': now,
                }
            )
            next_status = ProjectStatus.PAUSED_INTERRUPTED
            next_current = ''
            next_recovery = RecoveryInfo(
                needs_recovery=True,
                recovered_at=now,
                claim_action='claimed_remote_running',
                detail=f'远端任务 {rec.task_id} 仍在运行中，已锁定防重提',
            )
            changed = True
        elif remote_state == 'failed':
            next_tasks[step] = rec.model_copy(
                update={
                    'status': 'failed',
                    'message': detail or '远端任务已失败',
                    'checked_at': now,
                    'updated_at': now,
                }
            )
            next_status = ProjectStatus.FAILED
            next_current = ''
            next_recovery = RecoveryInfo(
                needs_recovery=True,
                recovered_at=now,
                claim_action='remote_failed',
                detail=detail or f'远端任务 {rec.task_id} 失败',
            )
            changed = True
        else:
            next_tasks[step] = rec.model_copy(
                update={
                    'status': 'pending_claim',
                    'message': detail,
                    'checked_at': now,
                    'updated_at': now,
                }
            )
            next_status = ProjectStatus.PAUSED_INTERRUPTED
            next_current = ''
            next_recovery = RecoveryInfo(
                needs_recovery=True,
                recovered_at=now,
                claim_action='remote_check_required',
                detail=detail or f'存在待核查远端任务 {rec.task_id}',
            )
            changed = True

    if not changed:
        return project, False

    def _apply(curr: VideoProjectOut) -> VideoProjectOut:
        return curr.model_copy(
            update={
                'remote_tasks': next_tasks,
                'status': next_status,
                'current_step': next_current,
                'recovery_info': next_recovery,
            }
        )

    updated = await asyncio.to_thread(update_project_sync, project.id, _apply)
    return updated, True


async def scan_and_recover_projects(
    *,
    store_id: str | None = None,
    active_ids: set[str] | None = None,
    remote_checker: RemoteCheckerFn | None = None,
) -> RecoveryScanResponse:
    """Scan user data dir for unfinished projects and claim outputs/tasks."""
    projects = await asyncio.to_thread(
        list_projects_sync, store_id=store_id, unfinished_only=True
    )
    active = active_ids or set()
    actions: list[dict[str, Any]] = []
    recovered_count = 0
    final_unfinished: list[VideoProjectOut] = []

    for proj in projects:
        if proj.id in active:
            final_unfinished.append(proj)
            continue

        updated = proj
        did_recover = False

        # 1. Check and claim remote task IDs first
        if any(
            r.status not in ('done', 'completed', 'claimed', 'failed')
            for r in proj.remote_tasks.values()
        ):
            updated, remote_changed = await claim_unfinished_remote_tasks(
                proj, remote_checker=remote_checker
            )
            if remote_changed:
                did_recover = True

        # 2. If interrupted while running or having a current_step, inspect local outputs
        if updated.status == ProjectStatus.RUNNING or updated.current_step:
            target_step = updated.current_step or 'compose'
            claimed_proj, claimed = await asyncio.to_thread(
                claim_existing_step_output_sync, updated, target_step
            )
            if claimed:
                updated = await asyncio.to_thread(
                    update_project_sync,
                    updated.id,
                    lambda _curr, cp=claimed_proj: cp,
                )
                did_recover = True
            else:
                ts = now_iso()

                def _park_interrupted(
                    curr: VideoProjectOut, recovered_at: str = ts
                ) -> VideoProjectOut:
                    return curr.model_copy(
                        update={
                            'status': ProjectStatus.PAUSED_INTERRUPTED,
                            'current_step': '',
                            'recovery_info': RecoveryInfo(
                                needs_recovery=True,
                                recovered_at=recovered_at,
                                claim_action='reset_interrupted_step',
                                detail='检测到服务重启前的未完成任务，已保留所有已有产物并暂停等待恢复',
                            ),
                        }
                    )

                updated = await asyncio.to_thread(
                    update_project_sync, updated.id, _park_interrupted
                )
                did_recover = True

        if did_recover:
            recovered_count += 1
            actions.append({
                'project_id': updated.id,
                'status': updated.status.value,
                'claim_action': updated.recovery_info.claim_action,
                'detail': updated.recovery_info.detail,
            })
        final_unfinished.append(updated)

    return RecoveryScanResponse(
        scanned_count=len(projects),
        recovered_count=recovered_count,
        unfinished_projects=final_unfinished,
        actions=actions,
    )
