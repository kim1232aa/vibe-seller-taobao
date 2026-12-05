"""Real 10-step batch pipeline wiring to single-project video studio services."""

from __future__ import annotations

import asyncio
import hashlib
import os
from pathlib import Path
import re
import shutil
import tempfile
from typing import Any
from urllib.parse import parse_qs, urlparse
import uuid

import httpx

from app.muse import storyboard as muse_storyboard
from app.muse.workflow import MuseWorkflow
from app.video import jianying_draft, tts
from app.video_studio import (
    VideoStudioError,
    acoustic_muse,
    character_service,
    grid_service,
    media,
    production,
    recovery,
    reverse_service,
    script_gateway,
    service,
    stage6_template,
    stage7_remote,
    storage,
    video_api_settings,
)
from app.video_studio.batch_models import (
    BatchItem,
    BatchItemStatus,
    BatchJob,
    BatchStep,
    is_root_dir,
    valid_batch_project_id,
    validate_batch_url,
)
from app.video_studio.batch_service import (
    BatchProductionRunner,
    StepRunnerFn,
    checkpoint_item,
)
from app.video_studio.batch_store import BatchStore
from app.video_studio.reverse_models import MigrateRequest
from app.video_studio.safe_paths import (
    ensure_outside_repo,
    validate_safe_local_media_path,
)
from app.video_studio.schemas import (
    AnalyzeAcousticRequest,
    AspectRatioLiteral,
    ComposeVideoRequest,
    ConfirmImagesRequest,
    ConfirmOutputRequest,
    ConfirmScriptRequest,
    CreateDraftRequest,
    CreateProjectRequest,
    GenerateScriptRequest,
    GenerateTtsRequest,
    PromptModeLiteral,
    ResolutionLiteral,
    VideoProjectOut,
)
from app.video_studio.workflow_schemas import GenerateGridImageRequest

_ITEM_ID_RE = re.compile(r'^[A-Za-z0-9_-]{1,64}$')
_VALID_ASPECTS: tuple[AspectRatioLiteral, ...] = ('3:4', '1:1', '9:16')
_VALID_RESOLUTIONS: tuple[ResolutionLiteral, ...] = ('480p', '720p', '1080p')


def parse_batch_link_info(raw_url: str) -> dict[str, str]:
    """Extract platform, optional Taobao item_id, and short ID from a URL."""
    cleaned = validate_batch_url(raw_url)
    parsed = urlparse(cleaned)
    host = (parsed.hostname or '').strip('.').lower()
    if host == 'tmall.com' or host.endswith('.tmall.com'):
        platform = 'tmall'
    elif host == 'taobao.com' or host.endswith('.taobao.com'):
        platform = 'taobao'
    elif host == '1688.com' or host.endswith('.1688.com'):
        platform = '1688'
    elif (
        host == 'douyin.com'
        or host.endswith('.douyin.com')
        or host.endswith('.iesdouyin.com')
        or host == 'iesdouyin.com'
    ):
        platform = 'douyin'
    elif host == 'tiktok.com' or host.endswith('.tiktok.com'):
        platform = 'tiktok'
    else:
        platform = 'web'

    qs = parse_qs(parsed.query)
    item_id = ''
    if platform in ('taobao', 'tmall', '1688'):
        for key in ('id', 'item_num_id', 'itemId'):
            vals = qs.get(key) or []
            if vals and _ITEM_ID_RE.fullmatch(vals[0].strip()):
                item_id = vals[0].strip()
                break

    segs = [s for s in (parsed.path or '').split('/') if s]
    ext_id = item_id or (segs[-1][:32] if segs else host)
    return {'platform': platform, 'item_id': item_id, 'external_id': ext_id}


def reconcile_interrupted_batch_sync(store: BatchStore) -> BatchJob | None:
    """On server boot, convert stale running batch state to resumable stopped."""
    job = store.load()
    if job is None:
        return None
    has_running_item = any(
        it.status == BatchItemStatus.RUNNING.value for it in job.items
    )
    if job.status != 'running' and not has_running_item:
        return job

    def _park(j: BatchJob) -> None:
        j.stop_requested = True
        j.status = 'stopped'
        for it in j.items:
            if it.status in (
                BatchItemStatus.RUNNING.value,
                BatchItemStatus.WAITING.value,
            ):
                it.status = BatchItemStatus.STOPPED.value
                it.note = '服务重启中断，可点击恢复断点续跑'

    return store.update(_park)


def _as_aspect(ratio: str) -> AspectRatioLiteral:
    if ratio in _VALID_ASPECTS:
        return ratio  # type: ignore[return-value]
    return '9:16'


def _as_resolution(res: str) -> ResolutionLiteral:
    if res in _VALID_RESOLUTIONS:
        return res  # type: ignore[return-value]
    return '1080p'


def _as_prompt_mode(mode: str) -> PromptModeLiteral:
    if mode in (
        'stage4_unified',
        'muse_9image_reverse',
        'muse_shot_locked_dialogue',
    ):
        return mode  # type: ignore[return-value]
    return 'taobao_storyboard'


def _copy_file_atomic_sync(src: Path, dest_dir: Path, filename: str) -> Path:
    ensure_outside_repo(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    target = dest_dir / filename
    fd, tmp_name = tempfile.mkstemp(
        prefix=f'.{target.stem}.', suffix='.tmp', dir=dest_dir
    )
    tmp_path = Path(tmp_name)
    try:
        with src.open('rb') as in_f, os.fdopen(fd, 'wb') as out_f:
            shutil.copyfileobj(in_f, out_f, length=1024 * 1024)
        os.replace(tmp_path, target)
        return target
    finally:
        tmp_path.unlink(missing_ok=True)


def _read_and_hash_sync(path: Path) -> tuple[bytes, str]:
    raw = path.read_bytes()
    return raw, hashlib.sha256(raw).hexdigest()


class BatchPipelineAdapter:
    """Connects all 10 BatchProductionRunner steps to single-project services."""

    def __init__(
        self,
        *,
        upload_dir: Path,
        store: BatchStore,
        gateway_client: Any = None,
    ) -> None:
        self.upload_dir = Path(upload_dir).resolve()
        self.store = store
        self.gateway_client = gateway_client
        self.muse_workflow = MuseWorkflow()
        self._stage7_tasks: dict[str, asyncio.Task[dict[str, Any]]] = {}
        self._lock = asyncio.Lock()

    def step_handlers(self) -> dict[BatchStep, StepRunnerFn]:
        return {
            BatchStep.CREATE: self.step_create,
            BatchStep.RESOLVE: self.step_resolve,
            BatchStep.STAGE1: self.step_stage1,
            BatchStep.PRODUCTS: self.step_products,
            BatchStep.STAGE2: self.step_stage2,
            BatchStep.STAGE3: self.step_stage3,
            BatchStep.STAGE4: self.step_stage4,
            BatchStep.STAGE6: self.step_stage6,
            BatchStep.STAGE7: self.step_muse_video,
        }

    async def shutdown(self) -> None:
        async with self._lock:
            tasks = list(self._stage7_tasks.values())
            self._stage7_tasks.clear()
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _append_step_sync(self, project_id: str, step_name: str) -> None:
        def _mark(p: VideoProjectOut) -> VideoProjectOut:
            steps = list(dict.fromkeys([*p.completed_steps, step_name]))
            return p.model_copy(update={'completed_steps': steps})

        await asyncio.to_thread(storage.update_project_sync, project_id, _mark)

    async def step_create(
        self, _step: BatchStep, item: BatchItem, job: BatchJob
    ) -> None:
        if item.project_id.strip():
            await asyncio.to_thread(
                storage.get_project_sync, item.project_id.strip()
            )
            return
        info = parse_batch_link_info(item.url)
        title_base = (job.product_name or '').strip()
        title = (
            title_base
            or f'批量主图视频 · {info["platform"]} · {info["external_id"]}'
        )[:120]
        pm = _as_prompt_mode(job.prompt_mode)
        created = await asyncio.to_thread(
            storage.create_project_sync,
            CreateProjectRequest(
                title=title,
                product_name=title,
                store_id=job.store_id or None,
                item_id=info['item_id'] or None,
                selling_points=list(job.selling_points),
                pain_points=list(job.pain_points),
                aspect_ratio=_as_aspect(job.ratio),
                resolution=_as_resolution(job.resolution),
                style=job.style or '现代极简商业风',
                strategy_id=job.strategy_id or 'auto',
                preset_slot_id=job.preset_slot_id or 'main_01',
                prompt_mode=pm,
                creative_prompt_key=(
                    pm
                    if pm != 'taobao_storyboard'
                    else 'taobao_storyboard_adapter'
                ),
                has_spoken_line=job.has_spoken_line,
            ),
        )
        item.project_id = created.id
        item.note = f'已创建项目 {created.id}'
        try:
            await checkpoint_item(
                lambda it, pid=created.id: setattr(it, 'project_id', pid)
            )
        except RuntimeError:
            pass

    async def step_resolve(
        self, _step: BatchStep, item: BatchItem, job: BatchJob
    ) -> None:
        if not valid_batch_project_id(item.project_id):
            raise VideoStudioError(
                'PROJECT_ID_INVALID', '项目 ID 格式无效', status_code=400
            )
        info = parse_batch_link_info(item.url)
        ref_meta_note = ''
        if job.reference_video_path.strip():
            ref_path = await asyncio.to_thread(
                validate_safe_local_media_path, job.reference_video_path.strip()
            )
            meta = await asyncio.to_thread(media.probe_media_sync, ref_path)
            ref_meta_note = f' · 参考视频 {meta.duration}s'

        def _update_src(p: VideoProjectOut) -> VideoProjectOut:
            steps = list(dict.fromkeys([*p.completed_steps, 'resolve']))
            return p.model_copy(
                update={
                    'source_url': item.url,
                    'item_id': p.item_id or info['item_id'] or None,
                    'completed_steps': steps,
                }
            )

        await asyncio.to_thread(
            storage.update_project_sync, item.project_id, _update_src
        )
        id_hint = f' ({info["item_id"]})' if info['item_id'] else ''
        item.note = f'已解析 {info["platform"]} 链接{id_hint}{ref_meta_note}'

    async def _uses_reference_rewrite(
        self, project_id: str, job: BatchJob
    ) -> bool:
        if not job.reference_video_path.strip():
            return False
        if job.reverse_reference is not None:
            return job.reverse_reference
        return await asyncio.to_thread(
            reverse_service.batch_enabled, project_id
        )

    async def step_stage1(
        self, _step: BatchStep, item: BatchItem, job: BatchJob
    ) -> None:
        if not valid_batch_project_id(item.project_id):
            raise VideoStudioError(
                'PROJECT_ID_INVALID', '项目 ID 格式无效', status_code=400
            )
        proj = await asyncio.to_thread(
            storage.get_project_sync, item.project_id
        )
        combo, _preset = script_gateway.resolve_strategy_and_preset(
            product_name=proj.product_name,
            selling_points=proj.selling_points,
            pain_points=proj.pain_points,
            strategy_id=proj.strategy_id,
            preset_slot_id=proj.preset_slot_id,
            style=proj.style,
        )
        has_audio = bool(job.reference_video_path.strip())
        if await self._uses_reference_rewrite(item.project_id, job):
            state = await reverse_service.get_state(item.project_id)
            result = await reverse_service.run_stage1(
                item.project_id,
                path=job.reference_video_path.strip(),
                options=state.options.model_copy(
                    update={'model': job.script_model or state.options.model}
                ),
                client=self.gateway_client,
            )
            if not result.stage1:
                raise VideoStudioError(
                    'REVERSE_REQUIRED',
                    '参考视频拆解未产生四表',
                    status_code=409,
                )
            count = len(result.stage1.tables['真实镜头'])
            item.note = f'逆向四表 {count} 镜'
            if result.reference:
                source = await asyncio.to_thread(
                    storage.resolve_project_file_sync,
                    item.project_id,
                    result.reference.rel_path,
                )
                has_audio = (
                    await asyncio.to_thread(media.probe_media_sync, source)
                ).has_audio
        elif not has_audio:
            item.note = f'策略拆解就绪 (#{combo.num} {combo.hook})'
        else:
            item.note = ''
        if has_audio:
            ac_res = await acoustic_muse.analyze_local_media_acoustics(
                AnalyzeAcousticRequest(
                    path=job.reference_video_path.strip(),
                    project_id=item.project_id,
                )
            )
            summary = (
                f'声学拆解：{ac_res.dialogue_type}（{len(ac_res.sentences)}句）'
            )
            item.note = ' · '.join(filter(None, [item.note, summary]))
        await self._append_step_sync(item.project_id, 'stage1')

    async def step_products(
        self, _step: BatchStep, item: BatchItem, job: BatchJob
    ) -> None:
        proj = await asyncio.to_thread(
            storage.get_project_sync, item.project_id
        )
        existing_shas = {a.sha256 for a in proj.assets}
        for img in job.images:
            raw_file = img.file.strip()
            target = (
                Path(raw_file)
                if os.path.isabs(raw_file)
                else self.upload_dir / raw_file
            )
            raw_bytes, digest = await asyncio.to_thread(
                _read_and_hash_sync, target
            )
            if digest in existing_shas:
                continue
            proj = await service.import_uploaded_asset(
                item.project_id,
                img.original_name or target.name,
                raw_bytes,
            )
            existing_shas.add(digest)
        if proj.assets and not proj.confirmations.images.confirmed:
            await service.confirm_images(
                item.project_id,
                ConfirmImagesRequest(note='批处理自动确认已上传产品图'),
            )
        female_pairs = [
            (
                Path(img.file.strip())
                if os.path.isabs(img.file.strip())
                else self.upload_dir / img.file.strip(),
                img.original_name or img.file.strip(),
            )
            for img in job.female_characters[:2]
            if img.file.strip()
        ]
        male_pairs = [
            (
                Path(img.file.strip())
                if os.path.isabs(img.file.strip())
                else self.upload_dir / img.file.strip(),
                img.original_name or img.file.strip(),
            )
            for img in job.male_characters[:2]
            if img.file.strip()
        ]
        char_count = 0
        if female_pairs or male_pairs:
            char_count = await asyncio.to_thread(
                character_service.import_batch_character_slots_sync,
                item.project_id,
                female_files=female_pairs,
                male_files=male_pairs,
            )
        await self._append_step_sync(item.project_id, 'products')
        char_hint = f' + {char_count} 个角色参考' if char_count else ''
        item.note = f'已导入 {len(proj.assets)} 张产品图{char_hint}'

    async def step_stage2(
        self, _step: BatchStep, item: BatchItem, job: BatchJob
    ) -> None:
        if not valid_batch_project_id(item.project_id):
            raise VideoStudioError(
                'PROJECT_ID_INVALID', '项目 ID 格式无效', status_code=400
            )
        proj = await asyncio.to_thread(
            storage.get_project_sync, item.project_id
        )
        if not proj.assets and job.local_asset_paths:
            for local_p in job.local_asset_paths[:9]:
                proj = await service.import_local_asset(
                    item.project_id, local_p
                )
        if not proj.assets:
            raise VideoStudioError(
                'ASSETS_REQUIRED',
                '批处理缺少商品图片：请先上传至少 1 张产品图或配置安全路径素材',
                status_code=400,
            )
        if not proj.confirmations.images.confirmed:
            await service.confirm_images(
                item.project_id,
                ConfirmImagesRequest(note='批处理阶段 2 自动确认产品图'),
            )
        await self._append_step_sync(item.project_id, 'stage2')
        item.note = f'阶段 2 产品配置与 {len(proj.assets)} 张图已确认'

    async def step_stage3(
        self, _step: BatchStep, item: BatchItem, job: BatchJob
    ) -> None:
        proj = await asyncio.to_thread(
            storage.get_project_sync, item.project_id
        )
        if await self._uses_reference_rewrite(item.project_id, job):
            asset_ids = proj.confirmations.images.asset_ids
            if not proj.confirmations.images.confirmed or not asset_ids:
                raise VideoStudioError(
                    'IMAGES_CONFIRM_REQUIRED',
                    '改写前须先确认商品图片',
                    status_code=409,
                )
            state = await reverse_service.get_state(item.project_id)
            await reverse_service.run_migration(
                item.project_id,
                MigrateRequest(
                    model=job.script_model or state.options.model,
                    asset_ids=asset_ids,
                    repair_max_rounds=state.options.repair_max_rounds,
                ),
                client=self.gateway_client,
                reuse_batch_result=True,
            )
            updated = await reverse_service.apply_migration(
                item.project_id, asset_ids
            )
        else:
            updated = await self._generate_product_script(proj, job)
        if not updated.confirmations.script.confirmed:
            await service.confirm_script_for_project(
                item.project_id,
                ConfirmScriptRequest(note='批处理阶段 3 自动确认分镜口播'),
            )
        await self._append_step_sync(item.project_id, 'stage3')
        item.note = f'已生成并确认 {len(updated.script.shots)} 个分镜脚本'

    async def _generate_product_script(
        self, proj: VideoProjectOut, job: BatchJob
    ) -> VideoProjectOut:
        extra_parts: list[str] = []
        if job.duration:
            extra_parts.append(
                f'目标参考时长约 {job.duration} 秒（需 ≥ 5 秒以符合淘宝主图视频要求）'
            )
        if isinstance(proj.acoustic_analysis, dict):
            summary = str(proj.acoustic_analysis.get('summary') or '').strip()
            if summary:
                extra_parts.append(f'参考视频声学节奏：{summary}')

        return await service.generate_script_for_project(
            proj.id,
            GenerateScriptRequest(
                model=job.script_model or None,
                strategy_id=proj.strategy_id,
                preset_slot_id=proj.preset_slot_id,
                style=proj.style,
                prompt_mode=proj.prompt_mode,
                creative_prompt_key=proj.creative_prompt_key,
                has_spoken_line=job.has_spoken_line,
                aspect_ratio=proj.aspect_ratio,
                selling_points=proj.selling_points,
                pain_points=proj.pain_points,
                extra_instructions='；'.join(extra_parts),
            ),
            gateway_client=self.gateway_client,
        )

    async def step_stage4(
        self, _step: BatchStep, item: BatchItem, job: BatchJob
    ) -> None:
        proj = await asyncio.to_thread(
            storage.get_project_sync, item.project_id
        )
        if job.model == 'muse-video':
            await muse_storyboard.generate_frames(proj.id, client=self.gateway_client, ratio=job.ratio)
            await self._append_step_sync(proj.id, 'stage4')
            item.note = '九张 Muse 故事帧就绪'
            return
        spoken = tts.clean_spoken_text(proj.script.voiceover_script)
        if not spoken:
            spoken = tts.clean_spoken_text(
                ' '.join(s.spoken_line for s in proj.script.shots)
            )
        if spoken:
            tts_proj = await production.generate_tts_for_project(
                item.project_id,
                GenerateTtsRequest(
                    voice=job.voice or tts.DEFAULT_VOICE,
                    rate=job.rate or '+0%',
                ),
            )
            item.note = f'已生成配音 ({tts_proj.tts.srt_cues_count} 条字幕)'
        else:
            item.note = '无口播台词，参考帧已就绪'
        if proj.assets:
            rewrite = await self._uses_reference_rewrite(item.project_id, job)
            reusable = (
                rewrite
                and proj.grid.generation_mode == 'ai_gateway'
                and bool(proj.grid.image_rel_path)
            )
            if reusable:
                try:
                    await asyncio.to_thread(
                        storage.resolve_project_file_sync,
                        item.project_id,
                        proj.grid.image_rel_path or '',
                    )
                except VideoStudioError:
                    reusable = False
            if not reusable and (rewrite or not proj.grid.image_rel_path):
                confirmed = proj.confirmations.images.asset_ids
                await grid_service.generate_grid_frame(
                    item.project_id,
                    GenerateGridImageRequest(
                        mode='ai' if rewrite else 'local_collage',
                        model=job.script_model or None,
                        aspect_ratio=_as_aspect(job.ratio or proj.aspect_ratio),
                        asset_ids=confirmed if rewrite else [],
                        include_characters=True,
                    ),
                    client=self.gateway_client,
                )
                item.note += (
                    ' · 已按商品图生成 3×3 参考帧'
                    if rewrite
                    else ' · 已生成本地 3×3 九宫格'
                )
        await self._append_step_sync(item.project_id, 'stage4')

    async def step_stage6(
        self, _step: BatchStep, item: BatchItem, job: BatchJob
    ) -> None:
        proj = await asyncio.to_thread(
            storage.get_project_sync, item.project_id
        )
        if not proj.confirmations.images.confirmed:
            raise VideoStudioError(
                'IMAGES_CONFIRM_REQUIRED',
                '商品图片尚未确认，无法进入阶段 7 出片',
                status_code=409,
            )
        if not proj.confirmations.script.confirmed:
            raise VideoStudioError(
                'SCRIPT_CONFIRM_REQUIRED',
                '分镜脚本尚未确认，无法进入阶段 7 出片',
                status_code=409,
            )
        if job.model == 'muse-video':
            mode = job.prompt_mode if job.prompt_mode in ('muse_shot_locked_dialogue', 'muse_9image_reverse') else 'muse_9image_reverse'
            proj = await service.generate_script_for_project(
                item.project_id, GenerateScriptRequest(prompt_mode=mode, creative_prompt_key=mode, model=job.script_model or None, has_spoken_line=job.has_spoken_line), gateway_client=self.gateway_client,
            )
            if not proj.script.muse_result or len(proj.script.muse_result.segments) != 3:
                raise VideoStudioError('MUSE_STAGE6_REQUIRED', '未生成完整的三段脚本', status_code=409)
            proj = await service.confirm_script_for_project(proj.id, ConfirmScriptRequest(note='批处理确认 Muse 三段分镜'))
        updated = await asyncio.to_thread(
            stage6_template.build_and_save_stage6_template_sync,
            proj,
            target_model=job.model or 'seedance-2.5',
        )
        if (
            job.stop_after_stage6
            and job.output_dir.strip()
            and not is_root_dir(job.output_dir)
        ):
            pack_rel = updated.stage6_template.pack_zip_rel_path
            if pack_rel:
                src_zip = await asyncio.to_thread(
                    storage.resolve_project_file_sync,
                    item.project_id,
                    pack_rel,
                )
                saved_zip = await asyncio.to_thread(
                    _copy_file_atomic_sync,
                    src_zip,
                    Path(job.output_dir.strip()),
                    f'{item.project_id}_stage6_pack.zip',
                )
                item.file = str(saved_zip)
        await self._append_step_sync(item.project_id, 'stage6')
        shot_cnt = len(updated.stage6_template.shot_prompts)
        if job.stop_after_stage6:
            item.note = f'已止步阶段 6 · 出片模板与参考图包 ({shot_cnt} 镜)'
        else:
            item.note = f'阶段 6 出片模板与参考图包已生成 ({shot_cnt} 镜)'

    async def step_muse_video(
        self, _step: BatchStep, item: BatchItem, job: BatchJob
    ) -> None:
        workflow = self.muse_workflow
        state = await workflow.get_state(item.project_id)
        if state.ratio != job.ratio:
            await workflow.set_ratio(item.project_id, job.ratio)
        state = await workflow.generate_all(item.project_id, fresh=False)
        if state.merge.status != 'done' or not state.merge.video_file:
            state = await workflow.synthesize(item.project_id)
        if not state.merge.video_file:
            raise VideoStudioError(
                'MUSE_MEDIA_NOT_FOUND', '未取得本组 Muse 成片'
            )
        item.task_id = state.run_id or item.project_id
        item.note = 'Muse 三段、字幕与合成已完成'

    async def stage7_find_unfinished(self, project_id: str) -> str | None:
        prefix = f'{project_id}:'
        async with self._lock:
            for key, task in self._stage7_tasks.items():
                if key.startswith(prefix) and not task.done():
                    return key.split(':', 1)[1]
        proj = await asyncio.to_thread(storage.get_project_sync, project_id)
        rec = proj.remote_tasks.get('stage7')
        if (
            rec
            and rec.provider == stage7_remote.PROVIDER
            and rec.status in ('submitted', 'running', 'pending_claim')
        ):
            return rec.task_id
        job = await asyncio.to_thread(self.store.load)
        if job and job.model != stage7_remote.LOCAL_VIDEO_MODEL:
            return None
        claimed, did_claim = await asyncio.to_thread(
            recovery.claim_existing_step_output_sync, proj, 'compose'
        )
        if did_claim:
            await asyncio.to_thread(
                storage.update_project_sync,
                project_id,
                lambda _curr, cp=claimed: cp,
            )
            return f'local_s7_{project_id}'
        return None

    async def stage7_submit(self, project_id: str, req: dict[str, Any]) -> str:
        model = str(req.get('model') or '').strip()
        if model and model != stage7_remote.LOCAL_VIDEO_MODEL:
            return await self._stage7_submit_remote(project_id, req, model)
        proj = await asyncio.to_thread(storage.get_project_sync, project_id)
        job = await asyncio.to_thread(self.store.load)
        aspect_ratio = _as_aspect(
            str(req.get('ratio') or proj.aspect_ratio or '9:16')
        )
        resolution = _as_resolution(job.resolution if job else proj.resolution)
        fps = int(job.fps) if job and 15 <= job.fps <= 60 else 30
        include_audio = bool(
            (job.include_audio if job else True) and proj.tts.mp3_rel_path
        )
        export_draft = bool(job.export_draft if job else True)
        task_id = f's7_{uuid.uuid4().hex[:10]}'

        async def _worker() -> dict[str, Any]:
            composed = await production.compose_video_for_project(
                project_id,
                ComposeVideoRequest(
                    mode='static',
                    aspect_ratio=aspect_ratio,
                    resolution=resolution,
                    fps=fps,
                    include_audio=include_audio,
                ),
            )
            draft_ok = False
            if export_draft and jianying_draft._JY_DRAFT is not None:
                await production.create_draft_for_project(
                    project_id,
                    CreateDraftRequest(
                        draft_name=f'Taobao_{project_id}',
                        mode='auto',
                        export_zip=True,
                        install_into_editor=False,
                        allow_replace=True,
                    ),
                )
                draft_ok = True
            elif composed.draft.zip_rel_path:
                draft_ok = True
            await production.confirm_output_for_project(
                project_id,
                ConfirmOutputRequest(
                    confirm_video=True,
                    confirm_draft=draft_ok,
                    note='批处理自动确认成片与草稿',
                ),
            )
            return {'status': 'done', 'task_id': task_id}

        task = asyncio.create_task(_worker())
        async with self._lock:
            self._stage7_tasks[f'{project_id}:{task_id}'] = task
        return task_id

    async def _stage7_submit_remote(
        self,
        project_id: str,
        req: dict[str, Any],
        model: str,
        *,
        local_task_id: str | None = None,
        expected_upstream: str = '',
    ) -> str:
        def _load_cfg_and_cap():
            cfg = video_api_settings.resolve_config()
            orig = cfg.validate()
            return cfg, video_api_settings.get_cached_model_capability(
                model, orig
            )

        config, cap = await asyncio.to_thread(_load_cfg_and_cap)
        proj = await asyncio.to_thread(storage.get_project_sync, project_id)
        if not proj.stage6_template.shot_prompts:
            raise VideoStudioError(
                'STAGE6_REQUIRED',
                '请先完成阶段 6 出片模板，再提交视频模型出片',
                status_code=409,
            )
        ratio = str(req.get('ratio') or proj.aspect_ratio or '9:16')
        duration = str(req.get('duration') or '10')
        model, ratio, duration, _proto = stage7_remote.validate_video_params(
            model=model,
            ratio=ratio,
            duration=duration,
            protocol=config.protocol,
            capabilities=cap,
        )
        prompt = stage7_remote.compose_stage7_prompt(proj)
        paths = await asyncio.to_thread(
            stage7_remote.stage7_reference_paths, proj
        )
        task_id = local_task_id or f's7_{uuid.uuid4().hex[:10]}'

        async def _worker() -> dict[str, Any]:
            client = self.gateway_client or httpx.AsyncClient()
            owns_client = self.gateway_client is None
            try:
                result = await stage7_remote.run_remote_video(
                    project_id,
                    config=config,
                    model=model,
                    prompt=prompt,
                    ratio=ratio,
                    duration=duration,
                    reference_paths=paths,
                    model_capabilities=cap,
                    client=client,
                    **(
                        {'expected_upstream': expected_upstream}
                        if expected_upstream
                        else {}
                    ),
                )
            finally:
                if owns_client:
                    await client.aclose()
            return {
                'status': 'done',
                'task_id': result.task_id,
                'rel_path': result.rel_path,
            }

        async with self._lock:
            key = f'{project_id}:{task_id}'
            if key not in self._stage7_tasks:
                self._stage7_tasks[key] = asyncio.create_task(_worker())
        return task_id

    async def stage7_get_job(
        self, project_id: str, task_id: str
    ) -> dict[str, Any]:
        if task_id.startswith('local_s7_'):
            proj = await asyncio.to_thread(storage.get_project_sync, project_id)
            claimed, did_claim = await asyncio.to_thread(
                recovery.claim_existing_step_output_sync, proj, 'compose'
            )
            if did_claim or proj.video.rel_path:
                target = claimed if did_claim else proj
                if not target.confirmations.output.confirmed:
                    await production.confirm_output_for_project(
                        project_id,
                        ConfirmOutputRequest(
                            confirm_video=True,
                            confirm_draft=bool(target.draft.zip_rel_path),
                            note='断点恢复认领已有成片',
                        ),
                    )
                return {'status': 'done'}
            return {'status': 'failed', 'message': '未找到已有合成视频文件'}

        key = f'{project_id}:{task_id}'
        async with self._lock:
            task = self._stage7_tasks.get(key)
        if task is not None:
            if not task.done():
                return {'status': 'run'}
            if task.cancelled():
                return {'status': 'failed', 'message': '阶段七合成任务已取消'}
            exc = task.exception()
            if exc is not None:
                return {'status': 'failed', 'message': str(exc)}
            return {'status': 'done'}

        proj = await asyncio.to_thread(storage.get_project_sync, project_id)
        remote = proj.remote_tasks.get(stage7_remote.STEP)
        if remote is not None and remote.provider == stage7_remote.PROVIDER:
            if remote.status == 'completed' and remote.output_path:
                return {'status': 'done'}
            if remote.status == 'failed':
                return {
                    'status': 'failed',
                    'message': remote.message or '视频生成失败',
                }
            job = await asyncio.to_thread(self.store.load)
            if not job or job.model in (
                'muse-video',
                stage7_remote.LOCAL_VIDEO_MODEL,
            ):
                return {
                    'status': 'failed',
                    'message': '缺少原批次远程模型配置，无法恢复轮询',
                }
            await self._stage7_submit_remote(
                project_id,
                {'ratio': job.ratio, 'duration': job.duration},
                job.model,
                local_task_id=task_id,
                expected_upstream=remote.task_id,
            )
            return {'status': 'run'}
        claimed, did_claim = await asyncio.to_thread(
            recovery.claim_existing_step_output_sync, proj, 'compose'
        )
        if did_claim:
            await asyncio.to_thread(
                storage.update_project_sync,
                project_id,
                lambda _curr, cp=claimed: cp,
            )
            await production.confirm_output_for_project(
                project_id,
                ConfirmOutputRequest(
                    confirm_video=True,
                    confirm_draft=bool(claimed.draft.zip_rel_path),
                    note='恢复已落地成片',
                ),
            )
            return {'status': 'done'}
        return {
            'status': 'failed',
            'message': '服务重启前阶段七任务未完成，请点击恢复后重试',
        }

    async def stage7_save(
        self, project_id: str, _task_id: str, output_dir: str
    ) -> str:
        clean_dir = output_dir.strip()
        if not clean_dir or is_root_dir(clean_dir):
            raise VideoStudioError(
                'BATCH_DIR_REQUIRED',
                '成片保存文件夹必须为非根绝对路径',
                status_code=400,
            )
        dest_dir = Path(clean_dir)
        ensure_outside_repo(dest_dir)
        proj = await asyncio.to_thread(storage.get_project_sync, project_id)
        remote = proj.remote_tasks.get(stage7_remote.STEP)
        video_rel = proj.video.rel_path
        if _task_id.startswith('vgrp_') and (proj.muse or {}).get('group'):
            if ((proj.muse or {}).get('group') or {}).get('id') != _task_id:
                raise VideoStudioError(
                    'MUSE_GROUP_NOT_READY', '所选项目的 Muse 分组已经更改'
                )
            video_rel = (proj.muse.get('merge') or {}).get('videoFile')
        if (
            not video_rel
            and remote
            and remote.provider == stage7_remote.PROVIDER
            and remote.status == 'completed'
        ):
            video_rel = remote.output_path
        if not video_rel:
            raise VideoStudioError(
                'STAGE7_VIDEO_MISSING',
                '该项目尚未生成成片视频，无法保存到目标文件夹',
                status_code=404,
            )
        src_path = await asyncio.to_thread(
            storage.resolve_project_file_sync, project_id, video_rel
        )
        saved_path = await asyncio.to_thread(
            _copy_file_atomic_sync, src_path, dest_dir, f'{project_id}.mp4'
        )
        return str(saved_path)


def build_default_batch_runner(
    upload_dir: Path,
    store: BatchStore,
    *,
    gateway_client: Any = None,
    poll_interval_s: float = 0.5,
) -> tuple[BatchProductionRunner, BatchPipelineAdapter]:
    """Build production 10-step BatchProductionRunner wired to real services."""
    adapter = BatchPipelineAdapter(
        upload_dir=upload_dir,
        store=store,
        gateway_client=gateway_client,
    )
    runner = BatchProductionRunner(
        upload_dir=upload_dir,
        stage7_submit=adapter.stage7_submit,
        stage7_get_job=adapter.stage7_get_job,
        stage7_find_unfinished=adapter.stage7_find_unfinished,
        stage7_save=adapter.stage7_save,
        step_handlers=adapter.step_handlers(),
        poll_interval_s=poll_interval_s,
    )
    return runner, adapter
