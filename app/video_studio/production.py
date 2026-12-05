"""Production steps: TTS/SRT, FFmpeg video synthesis, JianYing draft."""

from __future__ import annotations

import asyncio
from importlib import import_module
import json
import math
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from app.video import jianying_draft, tts
from app.video_studio import VideoStudioError
from app.video_studio.media import (
    compose_video_sync,
    probe_audio_duration_sync,
    probe_media_sync,
    resolve_canvas_dimensions,
    resolve_ffmpeg_bin,
    resolve_ffprobe_bin,
)
from app.video_studio.qianniu_video_writeback import TAOBAO_VIDEO_MIN_DURATION_S
from app.video_studio.recovery import (
    claim_existing_step_output_sync,
    compute_input_hash,
)
from app.video_studio.safe_paths import sanitize_draft_name
from app.video_studio.schemas import (
    ComposeVideoRequest,
    ConfirmOutputRequest,
    CreateDraftRequest,
    DraftState,
    GenerateTtsRequest,
    MediaMetadataOut,
    ProjectStatus,
    TtsState,
    VideoProjectOut,
    VideoState,
)
from app.video_studio.state_helpers import (
    claim_active,
    mark_project_failed,
    mark_project_running,
    release_active,
)
from app.video_studio.storage import (
    get_project_sync,
    now_iso,
    project_dir,
    resolve_project_file_sync,
    select_video_output,
    update_project_sync,
)


def _parse_srt_blocks_sync(srt_path: Path) -> tuple[int, list[str]]:
    if not srt_path.is_file():
        return 0, []
    text = srt_path.read_text(encoding='utf-8', errors='replace')
    blocks = [b.strip() for b in text.split('\n\n') if b.strip()]
    preview: list[str] = []
    for block in blocks[:20]:
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        if len(lines) >= 3:
            preview.append(' '.join(lines[2:]))
    return len(blocks), preview


_MUSE_GROUP_ID_RE = re.compile(r'^vgrp_[a-fA-F0-9]{32}$')


def validate_muse_group_gate(pdir: Path) -> None:
    """Enforce Muse grouped-merge gate before invoking mode='muse'."""
    proj_file = pdir / 'project.json'
    if not proj_file.is_file():
        raise VideoStudioError(
            'MUSE_GROUP_GATE_FAILED',
            '未找到项目状态文件，无法进入 Muse 模式',
            status_code=409,
        )
    raw = json.loads(proj_file.read_text(encoding='utf-8'))
    muse = raw.get('muse') if isinstance(raw, dict) else None
    group = muse.get('group') if isinstance(muse, dict) else None
    if not isinstance(group, dict):
        if jianying_draft.find_video_asset(pdir, mode='muse'):
            return
        raise VideoStudioError(
            'MUSE_GROUP_GATE_FAILED',
            '缺少已完成的 Muse 分组记录，禁止以 muse 模式绕过分组门禁',
            status_code=409,
        )
    merge = muse.get('merge') or {}
    group_id = str(group.get('id') or '')
    if (
        group.get('status') != 'completed'
        or merge.get('status') != 'done'
        or not _MUSE_GROUP_ID_RE.fullmatch(group_id)
    ):
        raise VideoStudioError(
            'MUSE_GROUP_GATE_FAILED',
            'Muse 分组合并尚未完成或分组 ID 非法，已阻断草稿导出',
            status_code=409,
        )
    expected_video = f'stage7/muse-groups/{group_id}/merged-video.mp4'
    if (
        merge.get('videoFile') != expected_video
        or not (pdir / expected_video).is_file()
    ):
        raise VideoStudioError(
            'MUSE_GROUP_GATE_FAILED',
            'Muse 分组合成视频文件缺失或路径未通过门禁核验',
            status_code=409,
        )


def _probe_optional_duration_sync(path: Path) -> float | None:
    try:
        return probe_audio_duration_sync(path)
    except VideoStudioError:
        return None


def _run_generate_draft_sync(
    pdir: Path,
    draft_name: str,
    mode: str,
    ratio: str,
    install_into_editor: bool,
    export_zip: bool = True,
    allow_replace: bool = False,
) -> dict:
    if mode == 'muse':
        validate_muse_group_gate(pdir)
    try:
        res = jianying_draft.generate_draft(
            pdir,
            draft_name,
            mode=mode,
            ratio=ratio,
            install_into_editor=install_into_editor,
            allow_replace=allow_replace,
        )
    except ValueError as exc:
        raise VideoStudioError(
            'INVALID_DRAFT_NAME', str(exc), status_code=400
        ) from exc
    except FileExistsError as exc:
        raise VideoStudioError(
            'DRAFT_ALREADY_EXISTS',
            str(exc),
            status_code=409,
        ) from exc
    zip_path = Path(res['zip_path'])
    if not export_zip and zip_path.is_file():
        zip_path.unlink(missing_ok=True)
        return {**res, 'zip_name': '', 'zip_size': 0}
    zip_size = zip_path.stat().st_size if zip_path.is_file() else 0
    return {**res, 'zip_name': zip_path.name, 'zip_size': zip_size}


def _file_size_sync(path: Path) -> int:
    return path.stat().st_size if path.is_file() else 0


async def generate_tts_for_project(
    project_id: str, req: GenerateTtsRequest
) -> VideoProjectOut:
    project = await asyncio.to_thread(get_project_sync, project_id)
    if not project.confirmations.script.confirmed:
        raise VideoStudioError(
            'SCRIPT_CONFIRM_REQUIRED',
            '请先人工确认分镜与口播文案，再生成 TTS 配音',
            status_code=409,
        )
    spoken = tts.clean_spoken_text(project.script.voiceover_script)
    if not spoken:
        spoken = tts.clean_spoken_text(
            ' '.join(s.spoken_line for s in project.script.shots)
        )
    if not spoken:
        raise VideoStudioError(
            'EMPTY_SPOKEN_TEXT', '口播文案为空，无法生成 TTS 语音', status_code=400
        )

    resolved_voice = tts.resolve_voice(req.voice)
    input_hash = compute_input_hash({
        'text': spoken,
        'voice': resolved_voice,
        'rate': req.rate,
    })

    pdir = project_dir(project_id)
    mp3_path = pdir / 'audio' / 'voiceover.mp3'
    srt_path = pdir / 'audio' / 'voiceover.srt'
    has_existing_tts = (
        await asyncio.to_thread(mp3_path.is_file)
        and await asyncio.to_thread(srt_path.is_file)
    )
    interrupted_tts = (
        project.status == ProjectStatus.PAUSED_INTERRUPTED
        or project.current_step == 'tts'
    )
    if (
        not req.force_recreate
        and has_existing_tts
        and (project.tts.input_hash == input_hash or interrupted_tts)
    ):
        claimed_proj, claimed = await asyncio.to_thread(
            claim_existing_step_output_sync, project, 'tts'
        )
        if claimed:
            return await asyncio.to_thread(
                update_project_sync, project_id, lambda _p, cp=claimed_proj: cp
            )

    claim_active(project_id)
    try:
        await mark_project_running(project_id, 'tts')
        res = await tts.generate_voiceover(
            spoken, mp3_path, srt_path, voice=resolved_voice, rate=req.rate
        )
        await asyncio.to_thread(
            jianying_draft.sanitize_srt_file, srt_path, srt_path
        )
        cues_count, preview = await asyncio.to_thread(
            _parse_srt_blocks_sync, srt_path
        )
        dur = await asyncio.to_thread(_probe_optional_duration_sync, mp3_path)
        size_bytes = int(
            res.get('size_bytes')
            or await asyncio.to_thread(_file_size_sync, mp3_path)
        )
        now = now_iso()

        def _save_tts(p: VideoProjectOut) -> VideoProjectOut:
            next_tts = TtsState(
                voice=str(res.get('voice') or resolved_voice),
                rate=req.rate,
                mp3_rel_path='audio/voiceover.mp3',
                srt_rel_path='audio/voiceover.srt',
                size_bytes=size_bytes,
                duration_sec=dur,
                srt_cues_count=cues_count,
                srt_preview=preview,
                input_hash=input_hash,
                generated_at=now,
            )
            completed = list(dict.fromkeys([*p.completed_steps, 'tts']))
            return p.model_copy(
                update={
                    'tts': next_tts,
                    'completed_steps': completed,
                    'current_step': '',
                    'status': ProjectStatus.TTS_READY,
                    'last_error': None,
                }
            )

        return await asyncio.to_thread(update_project_sync, project_id, _save_tts)
    except Exception as exc:
        await mark_project_failed(project_id, str(exc))
        raise
    finally:
        release_active(project_id)


_CAROUSEL_SPEC = ('3:4', '1080p', 30)


def compose_carousel_sync(
    image_paths: list[Path],
    output_path: Path,
) -> tuple[Path, MediaMetadataOut]:
    if not image_paths:
        raise VideoStudioError(
            'NO_CONFIRMED_IMAGES',
            '至少需要 1 张已确认的商品图片才能合成视频',
            status_code=400,
        )
    ffmpeg = resolve_ffmpeg_bin()
    ffprobe = resolve_ffprobe_bin()
    aspect, resolution, fps = _CAROUSEL_SPEC
    width, height = resolve_canvas_dimensions(aspect, resolution)
    carousel = import_module(
        'app.skills_v2.qianniu-growth.scripts.video_carousel'
    )
    transition_frames = (
        round(carousel.DEFAULT_TRANSITION_SEC * fps)
        if len(image_paths) > 1
        else 0
    )
    hold_frames = max(
        round(carousel.DEFAULT_HOLD_SEC * fps),
        math.ceil(TAOBAO_VIDEO_MIN_DURATION_S * fps / len(image_paths))
        - transition_frames,
    )
    try:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=output_path.parent) as temp_dir:
            temp_path = Path(temp_dir) / output_path.name
            carousel.render_carousel_video(
                image_paths,
                temp_path,
                width=width,
                height=height,
                fps=fps,
                hold_sec=hold_frames / fps,
                ffmpeg_override=ffmpeg,
            )
            meta = probe_media_sync(temp_path, ffprobe_bin=ffprobe)
            temp_path.replace(output_path)
    except VideoStudioError:
        raise
    except (OSError, RuntimeError, ValueError) as exc:
        raise VideoStudioError(
            'VIDEO_COMPOSE_FAILED',
            '轮播视频合成失败',
            status_code=500,
            upstream_message=str(exc)[-320:],
        ) from exc
    return output_path, meta


async def compose_video_for_project(
    project_id: str, req: ComposeVideoRequest
) -> VideoProjectOut:
    project = await asyncio.to_thread(get_project_sync, project_id)
    if not project.confirmations.images.confirmed:
        raise VideoStudioError(
            'IMAGES_CONFIRM_REQUIRED',
            '请先人工确认商品图片后再合成视频',
            status_code=409,
        )
    if not project.confirmations.script.confirmed:
        raise VideoStudioError(
            'SCRIPT_CONFIRM_REQUIRED',
            '请先人工确认分镜与口播文案后再合成视频',
            status_code=409,
        )

    aspect_ratio = req.aspect_ratio or project.aspect_ratio
    resolution = req.resolution or project.resolution
    pdir = project_dir(project_id)
    audio_path = (
        pdir / project.tts.mp3_rel_path
        if req.include_audio and project.tts.mp3_rel_path
        else None
    )
    standard_spec = (aspect_ratio, resolution, req.fps) == _CAROUSEL_SPEC
    if req.mode == 'carousel' and not standard_spec:
        raise VideoStudioError(
            'UNSUPPORTED_ASPECT_RATIO',
            '无声轮播仅支持 3:4、1080p、30 fps',
            status_code=400,
        )
    carousel = req.mode == 'carousel' or (
        req.mode == 'auto'
        and bool(project.store_id and project.item_id)
        and standard_spec
        and (
            audio_path is None
            or not await asyncio.to_thread(audio_path.is_file)
        )
    )
    confirmed_ids = project.confirmations.images.asset_ids or [
        a.asset_id for a in project.assets
    ]
    by_id = {a.asset_id: a for a in project.assets}
    segments: list[tuple[Path, float]] = []
    carousel_images: list[Path] = []
    if carousel:
        for aid in confirmed_ids:
            if aid in by_id:
                asset_path = await asyncio.to_thread(
                    resolve_project_file_sync, project_id, by_id[aid].rel_path
                )
                carousel_images.append(asset_path)
        input_hash = 'carousel:' + compute_input_hash({
            'images': [path.name for path in carousel_images],
            'spec': _CAROUSEL_SPEC,
        })
    else:
        if project.script.shots:
            for shot in project.script.shots:
                aid = (
                    shot.image_asset_id
                    if shot.image_asset_id in by_id
                    else confirmed_ids[0]
                )
                asset_path = await asyncio.to_thread(
                    resolve_project_file_sync, project_id, by_id[aid].rel_path
                )
                segments.append((asset_path, float(shot.duration_sec)))
        else:
            for aid in confirmed_ids:
                if aid in by_id:
                    asset_path = await asyncio.to_thread(
                        resolve_project_file_sync,
                        project_id,
                        by_id[aid].rel_path,
                    )
                    segments.append((asset_path, req.default_shot_duration))
        input_hash = compute_input_hash({
            'segments': [(p.name, d) for p, d in segments],
            'aspect_ratio': aspect_ratio,
            'resolution': resolution,
            'fps': req.fps,
            'audio_hash': project.tts.input_hash if audio_path else '',
        })

    out_mp4 = pdir / 'stage7' / 'merged-video.mp4'
    prior_hash = project.video.input_hash
    recover_legacy_static = (
        not carousel
        and not prior_hash.startswith('carousel:')
        and (
            project.status == ProjectStatus.PAUSED_INTERRUPTED
            or project.current_step == 'compose'
        )
    )
    if (
        not req.force_recreate
        and (prior_hash == input_hash or recover_legacy_static)
        and await asyncio.to_thread(out_mp4.is_file)
    ):
        claimed_proj, claimed = await asyncio.to_thread(
            claim_existing_step_output_sync, project, 'compose'
        )
        if claimed:
            return await asyncio.to_thread(
                update_project_sync, project_id, lambda _p, cp=claimed_proj: cp
            )

    claim_active(project_id)
    try:
        await mark_project_running(project_id, 'compose')
        if carousel:
            _path, meta = await asyncio.to_thread(
                compose_carousel_sync, carousel_images, out_mp4
            )
        else:
            _path, meta = await asyncio.to_thread(
                compose_video_sync,
                segments,
                out_mp4,
                aspect_ratio=aspect_ratio,
                resolution=resolution,
                fps=req.fps,
                audio_path=audio_path,
                include_audio=req.include_audio,
            )
        now = now_iso()

        def _save_video(p: VideoProjectOut) -> VideoProjectOut:
            next_video = VideoState(
                rel_path='stage7/merged-video.mp4',
                aspect_ratio=aspect_ratio,
                resolution=resolution,
                include_audio=req.include_audio and not carousel,
                meta=meta,
                input_hash=input_hash,
                composed_at=now,
            )
            return select_video_output(p, next_video).model_copy(
                update={'aspect_ratio': aspect_ratio, 'resolution': resolution,
                        'status': ProjectStatus.VIDEO_READY, 'current_step': '', 'last_error': None}
            )

        return await asyncio.to_thread(
            update_project_sync, project_id, _save_video
        )
    except Exception as exc:
        await mark_project_failed(project_id, str(exc))
        raise
    finally:
        release_active(project_id)


async def probe_project_video(project_id: str) -> MediaMetadataOut:
    project = await asyncio.to_thread(get_project_sync, project_id)
    if not project.video.rel_path:
        raise VideoStudioError(
            'VIDEO_NOT_FOUND', '该项目尚未生成合成视频', status_code=404
        )
    video_path = await asyncio.to_thread(
        resolve_project_file_sync, project_id, project.video.rel_path
    )
    meta = await asyncio.to_thread(probe_media_sync, video_path)

    def save_probe(current: VideoProjectOut) -> VideoProjectOut:
        if current.video.rel_path != project.video.rel_path or current.video.input_hash != project.video.input_hash:
            raise VideoStudioError('VIDEO_CHANGED', '当前成片已经更改，请重新质检', status_code=409)
        return current.model_copy(update={'video': current.video.model_copy(update={'meta': meta, 'include_audio': meta.has_audio})})

    await asyncio.to_thread(update_project_sync, project_id, save_probe)
    return meta


async def create_draft_for_project(
    project_id: str, req: CreateDraftRequest
) -> VideoProjectOut:
    project = await asyncio.to_thread(get_project_sync, project_id)
    pdir = project_dir(project_id)
    if req.mode == 'muse':
        await asyncio.to_thread(validate_muse_group_gate, pdir)
    else:
        if not project.confirmations.images.confirmed:
            raise VideoStudioError(
                'IMAGES_CONFIRM_REQUIRED',
                '请先人工确认商品图片后再导出剪映草稿',
                status_code=409,
            )
        if not project.confirmations.script.confirmed:
            raise VideoStudioError(
                'SCRIPT_CONFIRM_REQUIRED',
                '请先人工确认文案分镜后再导出剪映草稿',
                status_code=409,
            )
        if not project.video.rel_path:
            raise VideoStudioError(
                'VIDEO_REQUIRED',
                '请先合成短视频后再生成剪映草稿',
                status_code=409,
            )
        await asyncio.to_thread(
            resolve_project_file_sync, project_id, project.video.rel_path
        )
    if req.install_into_editor and not project.confirmations.output.confirmed:
        raise VideoStudioError(
            'OUTPUT_CONFIRM_REQUIRED',
            '写入本机剪映目录前必须先完成最终成片与草稿人工确认',
            status_code=409,
        )

    draft_name = sanitize_draft_name(req.draft_name, f'Taobao_{project.id}')
    effective_allow_replace = bool(req.allow_replace or req.force_recreate)
    muse_hash = (
        json.dumps(project.muse or {}, sort_keys=True)
        if req.mode == 'muse'
        else ''
    )
    input_hash = compute_input_hash({
        'draft_name': draft_name,
        'mode': req.mode,
        'video_hash': project.video.input_hash,
        'muse_hash': muse_hash,
        'tts_hash': project.tts.input_hash,
        'ratio': project.aspect_ratio,
        'export_zip': req.export_zip,
        'install': req.install_into_editor,
    })

    if (
        not req.force_recreate
        and not req.allow_replace
        and not req.install_into_editor
        and req.export_zip
        and project.draft.input_hash == input_hash
    ):
        claimed_proj, claimed = await asyncio.to_thread(
            claim_existing_step_output_sync, project, 'draft'
        )
        if claimed:
            return await asyncio.to_thread(
                update_project_sync, project_id, lambda _p, cp=claimed_proj: cp
            )

    claim_active(project_id)
    try:
        await mark_project_running(project_id, 'draft')
        res = await asyncio.to_thread(
            _run_generate_draft_sync,
            pdir,
            draft_name,
            req.mode,
            ((project.muse or {}).get('ratio') or project.aspect_ratio)
            if req.mode == 'muse' else project.video.aspect_ratio,
            bool(req.install_into_editor),
            bool(req.export_zip),
            effective_allow_replace,
        )
        now = now_iso()

        def _save_draft(p: VideoProjectOut) -> VideoProjectOut:
            zip_rel = f'drafts/{res["zip_name"]}' if res['zip_name'] else None
            next_draft = DraftState(
                draft_name=draft_name,
                draft_rel_dir=f'drafts/{draft_name}',
                zip_rel_path=zip_rel,
                zip_size_bytes=int(res['zip_size']),
                install_into_editor=bool(req.install_into_editor),
                copied_targets=list(res.get('copied_targets') or []),
                skipped_targets=list(res.get('skipped_targets') or []),
                summary_json=str(res.get('summary_json') or ''),
                input_hash=input_hash,
                created_at=now,
            )
            completed = list(dict.fromkeys([*p.completed_steps, 'draft']))
            return p.model_copy(
                update={
                    'draft': next_draft,
                    'completed_steps': completed,
                    'current_step': '',
                    'status': ProjectStatus.DRAFT_READY,
                    'last_error': None,
                }
            )

        return await asyncio.to_thread(
            update_project_sync, project_id, _save_draft
        )
    except Exception as exc:
        await mark_project_failed(project_id, str(exc))
        raise
    finally:
        release_active(project_id)


def _has_valid_muse_merge_sync(p: VideoProjectOut) -> bool:
    try:
        validate_muse_group_gate(project_dir(p.id))
        return True
    except VideoStudioError:
        return False


async def confirm_output_for_project(
    project_id: str, req: ConfirmOutputRequest
) -> VideoProjectOut:
    def _mutate(p: VideoProjectOut) -> VideoProjectOut:
        if (
            req.confirm_video
            and not p.video.rel_path
            and not _has_valid_muse_merge_sync(p)
        ):
            raise VideoStudioError(
                'VIDEO_REQUIRED', '请先合成短视频再确认最终成片', status_code=409
            )
        if req.confirm_draft and not (
            p.draft.draft_rel_dir or p.draft.zip_rel_path
        ):
            raise VideoStudioError(
                'DRAFT_REQUIRED', '请先生成剪映草稿再确认草稿导出', status_code=409
            )
        next_conf = p.confirmations.model_copy(
            update={
                'output': p.confirmations.output.model_copy(
                    update={
                        'confirmed': True,
                        'confirmed_at': now_iso(),
                        'note': req.note or None,
                        'confirm_video': req.confirm_video,
                        'confirm_draft': req.confirm_draft,
                    }
                )
            }
        )
        return p.model_copy(
            update={
                'confirmations': next_conf,
                'status': ProjectStatus.COMPLETED,
                'last_error': None,
            }
        )

    return await asyncio.to_thread(update_project_sync, project_id, _mutate)
