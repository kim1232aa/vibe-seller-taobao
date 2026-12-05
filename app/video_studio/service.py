"""Core service facade for assets, confirmations, storyboard script & claim."""

from __future__ import annotations

import asyncio
from typing import Any

from app.main_3_4.llm_repair import RepairAttempt
from app.muse.storyboard import script_frames
from app.video_studio import VideoStudioError
from app.video_studio.catalog import (
    get_catalog as get_catalog,
    recommend_strategy_list as recommend_strategy_list,
)
from app.video_studio.production import (
    compose_video_for_project as compose_video_for_project,
    confirm_output_for_project as confirm_output_for_project,
    create_draft_for_project as create_draft_for_project,
    generate_tts_for_project as generate_tts_for_project,
    probe_project_video as probe_project_video,
)
from app.video_studio.recovery import (
    RemoteCheckerFn,
    claim_existing_step_output_sync,
    claim_unfinished_remote_tasks,
    compute_input_hash,
)
from app.video_studio.safe_paths import (
    sanitize_asset_id,
    validate_and_decode_image_bytes,
    validate_safe_local_image_path,
)
from app.video_studio.schemas import (
    ClaimRemoteTaskRequest,
    ConfirmImagesRequest,
    ConfirmScriptRequest,
    GenerateScriptRequest,
    ProjectStatus,
    RecoveryInfo,
    UpdateScriptRequest,
    VideoProjectOut,
)
from app.video_studio.script_gateway import (
    generate_storyboard_via_gateway,
    resolve_prompt_mode,
)
from app.video_studio.script_schemas import (
    repair_attempt_to_out,
    resolve_repair_max_rounds,
)
from app.video_studio.state_helpers import (
    active_project_ids as active_project_ids,
    claim_active,
    release_active,
)
from app.video_studio.storage import (
    get_project_sync,
    now_iso,
    resolve_project_file_sync,
    store_project_asset_sync,
    update_project_sync,
)


async def import_local_asset(
    project_id: str, raw_path: str
) -> VideoProjectOut:
    await asyncio.to_thread(get_project_sync, project_id)

    def _work() -> VideoProjectOut:
        safe_path = validate_safe_local_image_path(raw_path)
        raw = safe_path.read_bytes()
        width, height, ext = validate_and_decode_image_bytes(
            raw, filename=safe_path.name
        )
        proj, _asset = store_project_asset_sync(
            project_id,
            raw_bytes=raw,
            width=width,
            height=height,
            ext=ext,
            source_type='local_path',
            source_name=safe_path.name,
        )
        return proj

    return await asyncio.to_thread(_work)


async def import_uploaded_asset(
    project_id: str, filename: str | None, raw_bytes: bytes
) -> VideoProjectOut:
    await asyncio.to_thread(get_project_sync, project_id)

    def _work() -> VideoProjectOut:
        width, height, ext = validate_and_decode_image_bytes(
            raw_bytes, filename=filename
        )
        proj, _asset = store_project_asset_sync(
            project_id,
            raw_bytes=raw_bytes,
            width=width,
            height=height,
            ext=ext,
            source_type='upload',
            source_name=filename or f'upload.{ext}',
        )
        return proj

    return await asyncio.to_thread(_work)


async def confirm_images(
    project_id: str, req: ConfirmImagesRequest
) -> VideoProjectOut:
    def _mutate(p: VideoProjectOut) -> VideoProjectOut:
        if not p.assets:
            raise VideoStudioError(
                'ASSETS_REQUIRED',
                '请先添加至少 1 张商品图片后再确认',
                status_code=400,
            )
        by_id = {a.asset_id: a for a in p.assets}
        chosen_ids = req.asset_ids or [a.asset_id for a in p.assets]
        for aid in chosen_ids:
            clean_aid = sanitize_asset_id(aid)
            if clean_aid not in by_id:
                raise VideoStudioError(
                    'ASSET_NOT_FOUND',
                    f'指定的图片素材不存在：{aid}',
                    status_code=404,
                )
        next_conf = p.confirmations.model_copy(
            update={
                'images': p.confirmations.images.model_copy(
                    update={
                        'confirmed': True,
                        'confirmed_at': now_iso(),
                        'note': req.note or None,
                        'asset_ids': chosen_ids,
                    }
                )
            }
        )
        next_status = (
            ProjectStatus.IMAGES_CONFIRMED
            if p.status == ProjectStatus.DRAFT
            else p.status
        )
        return p.model_copy(
            update={
                'confirmations': next_conf,
                'status': next_status,
                'last_error': None,
            }
        )

    return await asyncio.to_thread(update_project_sync, project_id, _mutate)


def _check_existing_remote_before_submit(
    project: VideoProjectOut, step: str, *, force_recreate: bool
) -> None:
    rec = project.remote_tasks.get(step)
    if rec is None:
        return
    if (
        rec.status in ('submitted', 'running', 'pending_claim')
        and not force_recreate
    ):
        raise VideoStudioError(
            'REMOTE_TASK_UNCLAIMED',
            f'检测到 {step} 存在未认领的远端任务 ({rec.task_id})，请先执行认领检查（/claim）以免重复扣费',
            status_code=409,
        )


async def generate_script_for_project(
    project_id: str,
    req: GenerateScriptRequest,
    *,
    gateway_client: Any = None,
    remote_checker: RemoteCheckerFn | None = None,
) -> VideoProjectOut:
    project = await asyncio.to_thread(get_project_sync, project_id)
    if not project.assets:
        raise VideoStudioError(
            'ASSETS_REQUIRED',
            '请先上传或选择本地商品图片后再生成分镜脚本',
            status_code=400,
        )

    if (
        'script' in project.remote_tasks
        and project.remote_tasks['script'].status
        in ('submitted', 'running', 'pending_claim')
    ):
        project, _ = await claim_unfinished_remote_tasks(
            project, remote_checker=remote_checker
        )
        _check_existing_remote_before_submit(
            project, 'script', force_recreate=req.force_recreate
        )

    strategy_id = req.strategy_id or project.strategy_id
    preset_slot_id = req.preset_slot_id or project.preset_slot_id
    style = req.style if req.style is not None else project.style
    chosen_mode = req.prompt_mode or project.prompt_mode
    default_key = (
        chosen_mode
        if chosen_mode != 'taobao_storyboard'
        else 'taobao_storyboard_adapter'
    )
    prompt_mode, cp_key = resolve_prompt_mode(
        chosen_mode,
        req.creative_prompt_key
        if req.creative_prompt_key is not None
        else default_key,
    )
    has_spoken_line = (
        req.has_spoken_line
        if req.has_spoken_line is not None
        else project.has_spoken_line
    )
    repair_rounds = resolve_repair_max_rounds(req.repair_max_rounds)
    aspect_ratio = req.aspect_ratio or project.aspect_ratio
    selling_points = (
        req.selling_points
        if req.selling_points is not None
        else project.selling_points
    )
    pain_points = (
        req.pain_points if req.pain_points is not None else project.pain_points
    )
    muse_frames = []
    frame_digests = []
    if prompt_mode in ('muse_9image_reverse', 'muse_shot_locked_dialogue'):
        muse_frames, frame_digests = await asyncio.to_thread(script_frames, project_id)
    input_hash = compute_input_hash({
        **({'muse_frames': frame_digests} if frame_digests else {}),
        'asset_sha': [a.sha256 for a in project.assets],
        'product_name': project.product_name,
        'selling_points': selling_points,
        'pain_points': pain_points,
        'aspect_ratio': aspect_ratio,
        'strategy_id': strategy_id,
        'preset_slot_id': preset_slot_id,
        'style': style,
        'prompt_mode': prompt_mode,
        'creative_prompt_key': cp_key,
        'has_spoken_line': has_spoken_line,
        'model': req.model or '',
        'extra_instructions': req.extra_instructions,
    })

    if (
        not req.force_recreate
        and project.script.shots
        and project.script.input_hash == input_hash
    ):
        return project

    claim_active(project_id)
    try:
        asset_paths = [
            await asyncio.to_thread(
                resolve_project_file_sync, project_id, a.rel_path
            )
            for a in project.assets
        ]

        def _prep_script_running(p: VideoProjectOut) -> VideoProjectOut:
            reset_script = p.script.model_copy(
                update={
                    'repair_max_rounds': repair_rounds,
                    'repair_rounds_used': 0,
                    'repair_error_summary': '',
                    'repair_attempts': [],
                }
            )
            return p.model_copy(
                update={
                    'status': ProjectStatus.RUNNING,
                    'current_step': 'script',
                    'last_error': None,
                    'script': reset_script,
                }
            )

        await asyncio.to_thread(
            update_project_sync, project_id, _prep_script_running
        )

        async def _persist_attempt(attempt: RepairAttempt) -> None:
            out = repair_attempt_to_out(attempt)

            def _append_attempt(p: VideoProjectOut) -> VideoProjectOut:
                existing = [
                    item
                    for item in p.script.repair_attempts
                    if item.attempt != out.attempt
                ]
                existing.append(out)
                used = sum(1 for item in existing if item.kind == 'repair')
                return p.model_copy(
                    update={
                        'script': p.script.model_copy(
                            update={
                                'repair_attempts': existing,
                                'repair_rounds_used': used,
                            }
                        )
                    }
                )

            await asyncio.to_thread(
                update_project_sync, project_id, _append_attempt
            )

        draft_state = await generate_storyboard_via_gateway(
            product_name=project.product_name,
            selling_points=selling_points,
            pain_points=pain_points,
            aspect_ratio=aspect_ratio,
            strategy_id=strategy_id,
            preset_slot_id=preset_slot_id,
            style=style,
            prompt_mode=prompt_mode,
            creative_prompt_key=cp_key,
            has_spoken_line=has_spoken_line,
            assets=project.assets,
            asset_paths=muse_frames or asset_paths,
            existing_shots=project.script.shots,
            existing_voiceover=project.script.voiceover_script,
            requested_model=req.model,
            extra_instructions=req.extra_instructions,
            repair_max_rounds=repair_rounds,
            on_attempt=_persist_attempt,
            input_hash=input_hash,
            client=gateway_client,
        )
        now = now_iso()
        stamped_script = draft_state.model_copy(
            update={'generated_at': now, 'updated_at': now}
        )

        def _save_script(p: VideoProjectOut) -> VideoProjectOut:
            next_conf = p.confirmations.model_copy(
                update={
                    'script': p.confirmations.script.model_copy(
                        update={'confirmed': False, 'confirmed_at': None}
                    ),
                    'output': p.confirmations.output.model_copy(
                        update={'confirmed': False, 'confirmed_at': None}
                    ),
                }
            )
            completed = list(dict.fromkeys([*p.completed_steps, 'script']))
            return p.model_copy(
                update={
                    'strategy_id': strategy_id,
                    'preset_slot_id': preset_slot_id,
                    'style': style,
                    'prompt_mode': prompt_mode,
                    'creative_prompt_key': cp_key,
                    'has_spoken_line': has_spoken_line,
                    'aspect_ratio': aspect_ratio,
                    'selling_points': selling_points,
                    'pain_points': pain_points,
                    'script': stamped_script,
                    'confirmations': next_conf,
                    'completed_steps': completed,
                    'current_step': '',
                    'status': ProjectStatus.SCRIPT_READY,
                    'last_error': None,
                }
            )

        return await asyncio.to_thread(
            update_project_sync, project_id, _save_script
        )
    except Exception as exc:
        err_msg = str(exc)

        def _mark_script_failed(p: VideoProjectOut) -> VideoProjectOut:
            return p.model_copy(
                update={
                    'current_step': '',
                    'status': ProjectStatus.FAILED,
                    'last_error': err_msg,
                    'script': p.script.model_copy(
                        update={'repair_error_summary': err_msg}
                    ),
                }
            )

        await asyncio.to_thread(
            update_project_sync, project_id, _mark_script_failed
        )
        raise
    finally:
        release_active(project_id)


async def update_script_for_project(
    project_id: str, req: UpdateScriptRequest
) -> VideoProjectOut:
    def _mutate(p: VideoProjectOut) -> VideoProjectOut:
        valid_ids = {a.asset_id for a in p.assets}
        cleaned_shots = []
        for idx, shot in enumerate(req.shots, start=1):
            aid = shot.image_asset_id
            if aid and aid not in valid_ids:
                raise VideoStudioError(
                    'ASSET_NOT_FOUND',
                    f'分镜 #{idx} 引用的图片素材不存在：{aid}',
                    status_code=400,
                )
            shot_id = shot.shot_id.strip() or f'S{idx}'
            cleaned_shots.append(
                shot.model_copy(update={'shot_id': shot_id, 'shot_index': idx})
            )
        voiceover = req.voiceover_script.strip()
        if not voiceover and cleaned_shots:
            voiceover = ' '.join(
                s.spoken_line.strip()
                for s in cleaned_shots
                if s.spoken_line.strip()
            )
        next_script = p.script.model_copy(
            update={
                'summary': req.summary.strip(),
                'voiceover_script': voiceover,
                'shots': cleaned_shots,
                'updated_at': now_iso(),
            }
        )
        next_conf = p.confirmations.model_copy(
            update={
                'script': p.confirmations.script.model_copy(
                    update={'confirmed': False, 'confirmed_at': None}
                ),
                'output': p.confirmations.output.model_copy(
                    update={'confirmed': False, 'confirmed_at': None}
                ),
            }
        )
        return p.model_copy(
            update={
                'script': next_script,
                'confirmations': next_conf,
                'status': ProjectStatus.SCRIPT_READY,
                'last_error': None,
            }
        )

    return await asyncio.to_thread(update_project_sync, project_id, _mutate)


async def confirm_script_for_project(
    project_id: str, req: ConfirmScriptRequest
) -> VideoProjectOut:
    def _mutate(p: VideoProjectOut) -> VideoProjectOut:
        if not p.script.voiceover_script.strip() and not p.script.shots:
            raise VideoStudioError(
                'SCRIPT_REQUIRED',
                '请先生成或填写口播文案与分镜后再确认',
                status_code=400,
            )
        next_conf = p.confirmations.model_copy(
            update={
                'script': p.confirmations.script.model_copy(
                    update={
                        'confirmed': True,
                        'confirmed_at': now_iso(),
                        'note': req.note or None,
                    }
                )
            }
        )
        return p.model_copy(
            update={
                'confirmations': next_conf,
                'status': ProjectStatus.SCRIPT_CONFIRMED,
                'last_error': None,
            }
        )

    return await asyncio.to_thread(update_project_sync, project_id, _mutate)


async def claim_project_recovery(
    project_id: str,
    req: ClaimRemoteTaskRequest,
    *,
    remote_checker: RemoteCheckerFn | None = None,
) -> VideoProjectOut:
    project = await asyncio.to_thread(get_project_sync, project_id)
    updated, changed = await claim_unfinished_remote_tasks(
        project, remote_checker=remote_checker
    )
    steps_to_check = (
        [req.step.strip()]
        if req.step.strip()
        else ['draft', 'compose', 'tts']
    )
    for step in steps_to_check:
        claimed_proj, did_claim = await asyncio.to_thread(
            claim_existing_step_output_sync, updated, step
        )
        if did_claim:
            updated = await asyncio.to_thread(
                update_project_sync,
                project_id,
                lambda _curr, cp=claimed_proj: cp,
            )
            changed = True
            break
    if not changed and updated.status == ProjectStatus.RUNNING:
        updated = await asyncio.to_thread(
            update_project_sync,
            project_id,
            lambda curr: curr.model_copy(
                update={
                    'status': ProjectStatus.PAUSED_INTERRUPTED,
                    'current_step': '',
                    'recovery_info': RecoveryInfo(
                        needs_recovery=False,
                        recovered_at=now_iso(),
                        claim_action='manual_claim_checked',
                        detail=(
                            '已核查本地产物目录（TTS / 成片 / 剪映草稿），'
                            '未发现待认领的未入库产物；当前流程无活跃远端异步生视频作业。'
                        ),
                    ),
                }
            ),
        )
    return updated
