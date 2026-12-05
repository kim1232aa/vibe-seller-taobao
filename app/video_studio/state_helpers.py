"""Shared active-project lock and state-transition helpers."""

from __future__ import annotations

import asyncio

from app.video_studio import VideoStudioError
from app.video_studio.schemas import ProjectStatus, VideoProjectOut
from app.video_studio.storage import update_project_sync

active_project_ids: set[str] = set()


def claim_active(project_id: str) -> None:
    if project_id in active_project_ids:
        raise VideoStudioError(
            'PROJECT_BUSY',
            '该项目当前有步骤正在执行中，请勿重复触发',
            status_code=409,
        )
    active_project_ids.add(project_id)


def release_active(project_id: str) -> None:
    active_project_ids.discard(project_id)


async def mark_project_running(project_id: str, step: str) -> VideoProjectOut:
    return await asyncio.to_thread(
        update_project_sync,
        project_id,
        lambda p, s=step: p.model_copy(
            update={
                'status': ProjectStatus.RUNNING,
                'current_step': s,
                'last_error': None,
            }
        ),
    )


async def mark_project_failed(project_id: str, error_text: str) -> VideoProjectOut:
    return await asyncio.to_thread(
        update_project_sync,
        project_id,
        lambda p, msg=error_text: p.model_copy(
            update={
                'current_step': '',
                'status': ProjectStatus.FAILED,
                'last_error': msg,
            }
        ),
    )
