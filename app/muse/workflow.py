"""Generate, resume and merge Muse clips using a project's existing Stage 6."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
import re
import subprocess
from typing import TypeVar
from uuid import uuid4
from weakref import WeakValueDictionary

import httpx

from app.muse import MuseError
from app.muse.client import MuseClient, MuseGroupPoll, MuseGroupRejected
from app.muse.media import prepare_segment_subtitles, synthesize_media
from app.muse.models import (
    SEGMENT_INDICES,
    SHOTS_PER_SEGMENT,
    MuseGroupRun,
    MuseMergeState,
    MuseRatio,
    MuseSegmentRequest,
    MuseSegmentState,
    MuseWorkflowState,
    new_segment,
    validate_segment_index,
)
from app.muse.reference_store import configured_uploader
from app.muse.store import MuseStore, new_run_id
from app.muse.storyboard import legacy_frames, storyboard_paths
from app.video_studio import VideoStudioError, storage, video_api_settings
from app.video_studio.safe_paths import (
    sanitize_project_id,
    validate_and_decode_image_bytes,
)
from app.video_studio.schemas import VideoProjectOut, VideoState

_MODEL = 'muse-video'
_PROJECT_LOCKS: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
_T = TypeVar('_T')


def _project_lock(project_id: str) -> asyncio.Lock:
    key = sanitize_project_id(project_id)
    lock = _PROJECT_LOCKS.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _PROJECT_LOCKS[key] = lock
    return lock


async def _finish_thread_write(operation: Callable[..., _T], *args) -> _T:
    task = asyncio.create_task(asyncio.to_thread(operation, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await task
        raise


@dataclass
class _Run:
    project: VideoProjectOut
    store: MuseStore
    state: MuseWorkflowState

    async def save(self) -> None:
        await _finish_thread_write(self.store.save, self.state)

    @property
    def ratio(self) -> MuseRatio:
        return self.state.run_ratio or self.state.ratio

    def reset(self) -> None:
        previous = self.state
        self.state = MuseWorkflowState(
            project_id=self.project.id,
            ratio=previous.ratio,
            resolution=self.project.resolution,
            manual_segments=previous.manual_segments,
        )
        for i, old_segment in previous.segments.items():
            new = self.state.segments[i]
            if old_segment.references_configured:
                new.references_configured = True
                new.storyboard_files = old_segment.storyboard_files
                new.character_image_ids = old_segment.character_image_ids
                new.product_image_ids = old_segment.product_image_ids
                new.custom_image_files = old_segment.custom_image_files

    def segment_path(self, index: int, *, manual: bool = False) -> Path:
        if self.state.run_id is None:
            raise _missing_media('Muse 片段尚未生成')
        return self.store.segment_path(
            self.state.run_id, index, manual=manual or self.state.group is None
        )

    def ready_clip(
        self, index: int, *, manual: bool = False
    ) -> tuple[MuseSegmentState, Path] | None:
        segments = self.state.manual_segments if manual else self.state.segments
        segment = segments.get(index)
        if (
            segment is None
            or segment.status != 'done'
            or not segment.video_file
        ):
            return None
        path = self.segment_path(index, manual=manual)
        if segment.video_file != path.relative_to(self.store.root).as_posix():
            parts = ['stage7', 'muse-groups', self.state.run_id]
            if manual:
                parts.append('manual')
            legacy = self.store.path(*parts, f'muse-seg{index}.mp4')
            if (
                segment.video_file
                != legacy.relative_to(self.store.root).as_posix()
            ):
                return None
            path = legacy
        if not path.is_file() or path.stat().st_size == 0:
            return None
        return segment, path

    def base_clips_ready(self) -> bool:
        return all(self.ready_clip(index) for index in SEGMENT_INDICES)


def _load_run(project_id: str) -> _Run:
    project_id = sanitize_project_id(project_id)
    project = storage.get_project_sync(project_id)
    if project.id != project_id:
        raise MuseError(
            'PROJECT_CORRUPT',
            '视频项目状态的 ID 与项目目录不一致',
            status_code=500,
        )
    store = MuseStore(project_id)
    return _Run(project, store, store.load(project))


def _register_merged_output(run: _Run) -> VideoProjectOut:
    state = run.state
    merge = state.merge
    group = state.group
    if merge.status != 'done' or not merge.video_file:
        raise _missing_media('Muse 成片尚未生成')
    video_path = storage.resolve_project_file_sync(
        run.project.id, merge.video_file
    )
    stat = video_path.stat()
    muse = {
        'source': 'muse',
        'ratio': run.ratio,
        'group': group.model_dump(by_alias=True) if group else None,
        'merge': merge.model_dump(by_alias=True),
    }
    video = VideoState(
        rel_path=merge.video_file,
        aspect_ratio=run.ratio,
        resolution=run.project.resolution,
        include_audio=True,
        input_hash=f'muse:{state.run_id}:{stat.st_size}:{stat.st_mtime_ns}',
        composed_at=state.updated_at,
    )
    return storage.update_project_sync(
        run.project.id,
        lambda p: storage.select_video_output(p, video, muse=muse),
    )


def _missing_media(message: str) -> MuseError:
    return MuseError('MUSE_MEDIA_NOT_FOUND', message, status_code=404)


def _segment_prompt(project: VideoProjectOut, index: int) -> tuple[str, str]:
    muse = project.script.muse_result
    if muse is not None and len(muse.segments) == len(SEGMENT_INDICES):
        for segment in muse.segments:
            if segment.get(
                'segmentIndex', segment.get('segment_index')
            ) not in (index, str(index)):
                continue
            prompt = str(segment.get('videoPrompt') or '').strip()
            shots = segment.get('shots')
            if (
                not prompt
                and isinstance(shots, list)
                and len(shots) == SHOTS_PER_SEGMENT
            ):
                moves = [
                    str(shot.get('visual_prompt') or '').strip()
                    for shot in shots
                    if isinstance(shot, dict)
                ]
                if len(moves) == SHOTS_PER_SEGMENT and all(moves):
                    prompt = '\n'.join(
                        f'镜头 {i}：{move}' for i, move in enumerate(moves, 1)
                    )
            if prompt:
                dialogue = str(segment.get('spokenTextEn') or '').strip()
                if muse.voice_lock or dialogue and dialogue not in prompt:
                    prompt = '\n\n'.join(
                        filter(
                            None,
                            (
                                muse.voice_lock.strip(),
                                prompt,
                                dialogue if dialogue not in prompt else '',
                            ),
                        )
                    )
                return prompt, dialogue
    raise MuseError(
        'MUSE_STAGE6_REQUIRED', f'Muse 第 {index} 段需要阶段六的有效视频提示词'
    )


def _reference_order(path: Path) -> tuple[int | str, ...]:
    return tuple(
        int(part) if part.isdigit() else part
        for part in re.split(r'([0-9]+)', path.name.casefold())
    )


def _reference_files(
    run: _Run, index: int
) -> tuple[list[str], str | None, list[str]]:
    refs = run.store.path('stage7', 'refs')
    files = sorted(refs.glob('ref-*.png'), key=_reference_order)
    board = storyboard_paths(run.store.root)
    start = (index - 1) * SHOTS_PER_SEGMENT + 1
    shots = {
        n: path.relative_to(run.store.root).as_posix()
        for n, path in board.items()
    }
    story = {*board.values(), *legacy_frames(run.store.root)}
    return (
        [
            shots[n]
            for n in range(start, start + SHOTS_PER_SEGMENT)
            if n in shots
        ],
        shots.get(start - 1),
        [
            path.relative_to(run.store.root).as_posix()
            for path in files
            if path not in story
        ],
    )


def _reference_assets(run: _Run) -> tuple[dict[str, str], dict[str, str]]:
    chars = {
        char.char_id: char.sheet_rel_path
        for char in run.project.characters.characters
        if char.enabled and char.sheet_rel_path
    }
    return chars, {
        asset.asset_id: asset.rel_path for asset in run.project.assets
    }


def _populate_references(run: _Run, segment: MuseSegmentState) -> None:
    storyboard, tail, custom = _reference_files(run, segment.segment_index)
    if not segment.references_configured:
        chars, products = _reference_assets(run)
        segment.storyboard_files = storyboard
        segment.character_image_ids = list(chars)
        segment.product_image_ids = list(products)
        segment.custom_image_files = custom
    segment.style_tail_file = tail


def _set_references(
    run: _Run,
    index: int,
    storyboard: list[str],
    characters: list[str],
    products: list[str],
    custom: list[str],
) -> None:
    segment = run.state.segments[validate_segment_index(index)]
    chars, prods = _reference_assets(run)
    if not set(characters) <= chars.keys() or not set(products) <= prods.keys():
        raise MuseError('MUSE_REFERENCE_INVALID', 'Muse 角色或商品参考图不存在')
    for file in storyboard + custom:
        relative = Path(file)
        folder = Path('stage7/refs')
        if file in storyboard and relative.parent != Path('stage4/muse'):
            allowed = {
                p.relative_to(run.store.root).as_posix()
                for p in storyboard_paths(run.store.root).values()
            }
            if file not in allowed:
                raise MuseError('MUSE_REFERENCE_INVALID', '故事帧不属于本项目')
        elif file in storyboard:
            folder = Path('stage4/muse')
        if relative.parent != folder or relative.suffix.lower() not in (
            '.png',
            '.jpg',
            '.jpeg',
            '.webp',
        ):
            raise MuseError('MUSE_REFERENCE_INVALID', 'Muse 参考图路径无效')
        storage.resolve_project_file_sync(run.project.id, file)
    _, tail, _ = _reference_files(run, index)
    count = len(storyboard) + len(characters) + len(products) + len(custom)
    if not count >= 1 or count + bool(tail) > 20:
        raise MuseError(
            'MUSE_REFERENCE_LIMIT',
            'Muse 每段需要至少一张参考图，总数最多 20 张',
        )
    segment.storyboard_files = storyboard
    segment.character_image_ids = characters
    segment.product_image_ids = products
    segment.custom_image_files = custom
    segment.style_tail_file = tail
    segment.references_configured = True


def _upload_reference(run: _Run, index: int, raw: bytes, name: str) -> None:
    segment = run.state.segments[validate_segment_index(index)]
    _populate_references(run, segment)
    count = sum(
        map(
            len,
            (
                segment.storyboard_files,
                segment.character_image_ids,
                segment.product_image_ids,
                segment.custom_image_files,
            ),
        )
    )
    if count + bool(segment.style_tail_file) >= 20:
        raise MuseError('MUSE_REFERENCE_LIMIT', 'Muse 每段最多 20 张参考图')
    _, _, extension = validate_and_decode_image_bytes(raw, filename=name)
    filename = f'muse-{uuid4().hex}{extension}'
    target = run.store.path('stage7', 'refs', filename)
    storage.write_bytes_atomic_sync(target, raw)
    segment.custom_image_files.append(
        target.relative_to(run.store.root).as_posix()
    )
    segment.references_configured = True


def _keep_sent_references(
    run: _Run, segment: MuseSegmentState, sources: list[Path]
) -> list[Path]:
    """Copy this batch's references so later edits cannot rewrite them."""
    run.state.run_id = run.state.run_id or new_run_id()
    manual = run.state.manual_segments.get(segment.segment_index) is segment
    slot = f'{"m" if manual else "s"}{segment.segment_index}'
    kept = []
    for position, source in enumerate(sources, 1):
        raw = source.read_bytes()
        target = run.store.path(
            'stage7',
            'muse-groups',
            run.state.run_id,
            'sent',
            slot,
            f'{position:02d}-{sha256(raw).hexdigest()[:8]}',
            source.name,
        )
        storage.write_bytes_atomic_sync(target, raw)
        kept.append(target)
    segment.sent_reference_files = [
        path.relative_to(run.store.root).as_posix() for path in kept
    ]
    return kept


def _prepare_segment(
    run: _Run, segment: MuseSegmentState, client: MuseClient, *, group: bool
) -> MuseSegmentRequest:
    prompt, spoken = _segment_prompt(run.project, segment.segment_index)
    _populate_references(run, segment)
    chars, products = _reference_assets(run)
    files = [
        *segment.storyboard_files,
        *(chars[key] for key in segment.character_image_ids if key in chars),
        *(
            products[key]
            for key in segment.product_image_ids
            if key in products
        ),
        *segment.custom_image_files,
    ]
    if segment.style_tail_file:
        files.append(segment.style_tail_file)
    paths = [
        storage.resolve_project_file_sync(run.project.id, file)
        for file in files
    ]
    paths = _keep_sent_references(run, segment, paths)
    images = client.encode_references(paths, group=group)
    kinds = [
        *('故事帧' for _ in segment.storyboard_files),
        *('角色' for _ in segment.character_image_ids),
        *('商品' for _ in segment.product_image_ids),
        *('补充图' for _ in segment.custom_image_files),
    ]
    if segment.style_tail_file:
        kinds.append('上一段结束帧，只用于风格衔接')
    if len(kinds) != len(paths):
        raise MuseError(
            'MUSE_REFERENCE_INVALID',
            '已选参考素材发生变更，请重新选择本段参考图',
        )
    order = '、'.join(f'第{i}张{kind}' for i, kind in enumerate(kinds, 1))
    prompt = f'本段实传参考图：{order}。\n{prompt}'
    segment.prompt = prompt
    segment.spoken_text = spoken
    return MuseSegmentRequest(
        prompt=prompt,
        images=images,
        ratio=run.ratio,
        resolution=run.state.resolution,
    )


def _include_stage6_status(run: _Run) -> MuseWorkflowState:
    if run.state.status in ('idle', 'stage6_required'):
        try:
            for index in SEGMENT_INDICES:
                _segment_prompt(run.project, index)
        except MuseError:
            run.state.status = 'stage6_required'
        else:
            run.state.status = 'idle'
    return run.state


class MuseWorkflow:
    def __init__(self, client: MuseClient | None = None) -> None:
        self._client = client
        self._jobs: dict[str, asyncio.Task] = {}

    @asynccontextmanager
    async def _gateway(self, project_id: str):
        if self._client is not None:
            yield self._client
            return
        try:
            config = await asyncio.to_thread(video_api_settings.resolve_config)
        except ValueError as exc:
            raise MuseError(
                'MUSE_GATEWAY_NOT_CONFIGURED',
                '共享视频网关配置无法读取',
                status_code=409,
            ) from exc
        uploader = await asyncio.to_thread(configured_uploader, project_id)
        async with httpx.AsyncClient() as http:
            yield MuseClient(
                config.base_url,
                config.api_key,
                client=http,
                reference_uploader=uploader,
            )

    async def get_state(self, project_id: str) -> MuseWorkflowState:
        project_id = sanitize_project_id(project_id)
        state = await asyncio.to_thread(self._get_state_sync, project_id)
        if project_id in self._jobs and state.status not in ('done', 'error'):
            state.status = 'generating'
        elif (
            not _project_lock(project_id).locked()
            and state.status == 'generating'
        ):
            state.status = 'error'
            state.error = '上一次 Muse 出片尚未完成，可以继续查询原任务'
            for segment in (
                *state.segments.values(),
                *state.manual_segments.values(),
            ):
                if segment.status == 'running':
                    segment.status = 'idle'
        return state

    def _get_state_sync(self, project_id: str) -> MuseWorkflowState:
        run = _load_run(project_id)
        if (
            not run.project.muse
            and not run.project.video.rel_path
            and run.state.merge.status == 'done'
            and run.state.merge.video_file
        ):
            _register_merged_output(run)
        if run.state.status in ('idle', 'stage6_required'):
            _include_stage6_status(run)
            if run.state.status == 'idle':
                for index, segment in run.state.segments.items():
                    if segment.video_file or segment.task_id:
                        continue
                    segment.prompt, segment.spoken_text = _segment_prompt(
                        run.project, index
                    )
                    _populate_references(run, segment)
        return run.state

    async def update_references(
        self,
        project_id: str,
        index: int,
        storyboard: list[str],
        characters: list[str],
        products: list[str],
        custom: list[str],
    ) -> MuseWorkflowState:
        async with _project_lock(project_id):
            run = await asyncio.to_thread(_load_run, project_id)
            await asyncio.to_thread(
                _set_references,
                run,
                index,
                storyboard,
                characters,
                products,
                custom,
            )
            await run.save()
            return run.state

    async def upload_reference(
        self, project_id: str, index: int, raw: bytes, name: str
    ) -> MuseWorkflowState:
        async with _project_lock(project_id):
            run = await asyncio.to_thread(_load_run, project_id)
            await asyncio.to_thread(_upload_reference, run, index, raw, name)
            await run.save()
            return run.state

    async def set_ratio(
        self, project_id: str, ratio: MuseRatio
    ) -> MuseWorkflowState:
        if ratio not in ('9:16', '16:9', '1:1'):
            raise MuseError(
                'MUSE_RATIO_INVALID', 'Muse 比例必须为 9:16、16:9 或 1:1'
            )
        async with _project_lock(project_id):
            run = await asyncio.to_thread(_load_run, project_id)
            run.state.ratio = ratio
            _include_stage6_status(run)
            await run.save()
            return run.state

    async def start_generation(
        self,
        project_id: str,
        *,
        index: int | None = None,
        fresh: bool = False,
    ) -> MuseWorkflowState:
        project_id = sanitize_project_id(project_id)
        run = await asyncio.to_thread(_load_run, project_id)
        for i in SEGMENT_INDICES if index is None else (index,):
            _segment_prompt(run.project, i)
        if project_id in self._jobs:
            return await self.get_state(project_id)
        operation = (
            self.generate_all(project_id, fresh)
            if index is None
            else self.generate_segment(project_id, index)
        )
        task = asyncio.create_task(operation)
        self._jobs[project_id] = task

        def finished(result):
            self._jobs.pop(project_id, None)
            if not result.cancelled():
                result.exception()

        task.add_done_callback(finished)
        run.state.status = 'generating'
        return run.state

    async def wait_for_generation(self, project_id: str) -> None:
        task = self._jobs.get(project_id)
        if task:
            await asyncio.shield(task)

    async def generate_segment(
        self, project_id: str, index: int
    ) -> MuseWorkflowState:
        validate_segment_index(index)
        async with _project_lock(project_id):
            run = await asyncio.to_thread(_load_run, project_id)
            if run.state.group is None and run.ratio != run.state.ratio:
                run.reset()
            try:
                async with self._gateway(project_id) as client:
                    await self._run_single(
                        run,
                        client,
                        index,
                        manual=run.state.group is not None,
                        regenerate=True,
                    )
                await self._finish_generation(run)
            except VideoStudioError as exc:
                await self._record_failure(run, exc)
                raise
            return run.state

    async def generate_all(
        self, project_id: str, fresh: bool = False
    ) -> MuseWorkflowState:
        async with _project_lock(project_id):
            run = await asyncio.to_thread(_load_run, project_id)
            if (
                not fresh
                and run.state.status == 'done'
                and await asyncio.to_thread(run.base_clips_ready)
            ):
                return run.state
            try:
                async with self._gateway(project_id) as client:
                    group = run.state.group
                    if (
                        fresh
                        and group
                        and group.id is None
                        and group.status == 'submitting'
                    ):
                        self._check_group_identity(client, group)
                        if not group.idempotency_key:
                            raise MuseError(
                                'MUSE_GROUP_SUBMISSION_UNCERTAIN',
                                '旧组提交缺少幂等键',
                                status_code=409,
                            )
                        await client.abandon_group(group.idempotency_key)
                        run.reset()
                    elif fresh and (
                        group is None
                        or group.status in ('completed', 'paused', 'preparing')
                    ):
                        run.reset()
                    if run.state.group is not None or client.uses_groups:
                        await self._follow_group(run, client)
                    else:
                        for index in SEGMENT_INDICES:
                            if fresh or not await asyncio.to_thread(
                                run.ready_clip, index
                            ):
                                await self._run_single(
                                    run, client, index, regenerate=fresh
                                )
                await self._finish_generation(run)
            except VideoStudioError as exc:
                await self._record_failure(run, exc)
                raise
            return run.state

    def _check_group_identity(
        self, client: MuseClient, group: MuseGroupRun
    ) -> None:
        if group.gateway_identity and group.gateway_identity != client.identity:
            raise MuseError(
                'MUSE_GROUP_GATEWAY_CHANGED',
                'Muse 视频组与当前网关配置不一致',
                status_code=409,
            )

    async def _start_group(
        self, run: _Run, client: MuseClient
    ) -> MuseGroupPoll:
        group = run.state.group
        if group is None:
            group = MuseGroupRun(
                idempotency_key=uuid4().hex,
                gateway_identity=client.identity,
                created_at=storage.now_iso(),
            )
            run.state.group = group
            await run.save()
        key = group.idempotency_key
        if not key:
            raise MuseError(
                'MUSE_GROUP_SUBMISSION_UNCERTAIN',
                '旧组提交缺少幂等键',
                status_code=409,
            )
        if group.status != 'preparing':
            return await client.recover_group(key)
        requests = [
            await asyncio.to_thread(
                _prepare_segment, run, run.state.segments[i], client, group=True
            )
            for i in SEGMENT_INDICES
        ]
        group.status = 'submitting'
        await run.save()
        try:
            return await client.submit_group(_MODEL, requests, key)
        except MuseGroupRejected:
            group.status = 'paused'
            raise
        except MuseError:
            return await client.recover_group(key)

    def _mark_generating(self, run: _Run) -> None:
        state = run.state
        state.run_ratio = run.ratio
        state.status = 'generating'
        state.error = None
        state.error_code = None

    async def _follow_group(self, run: _Run, client: MuseClient) -> None:
        self._mark_generating(run)
        await run.save()
        group = run.state.group
        if group:
            self._check_group_identity(client, group)
        try:
            async with asyncio.timeout(client.poll_timeout):
                if group and group.id:
                    snapshot = await client.poll_group(group.id)
                else:
                    snapshot = await self._start_group(run, client)
                    group = run.state.group
                    assert group is not None
                    gid = snapshot.id
                    group_dir = await asyncio.to_thread(
                        run.store.group_dir, gid
                    )
                    if gid != run.state.run_id and await asyncio.to_thread(
                        group_dir.exists
                    ):
                        raise MuseError(
                            'MUSE_GROUP_ID_COLLISION',
                            'Muse 组 ID 已存在于项目中',
                            status_code=409,
                        )
                    run.state.run_id = group.id = gid
                    await run.save()
                assert group is not None
                while True:
                    await self._apply_group_snapshot(
                        run, client, group, snapshot
                    )
                    if snapshot.status == 'completed':
                        return
                    if snapshot.status == 'paused':
                        raise MuseError(
                            'MUSE_GROUP_PAUSED',
                            'Muse 视频组已暂停',
                            status_code=409,
                        )
                    await asyncio.sleep(client.poll_interval)
                    snapshot = await client.poll_group(snapshot.id)
        except TimeoutError as exc:
            raise MuseError(
                'MUSE_GROUP_POLL_TIMEOUT',
                'Muse 视频组等待超时，可继续查询当前组',
                status_code=504,
                retryable=True,
            ) from exc

    async def _apply_group_snapshot(
        self,
        run: _Run,
        client: MuseClient,
        group: MuseGroupRun,
        snapshot: MuseGroupPoll,
    ) -> None:
        for index, remote in snapshot.segments.items():
            if await asyncio.to_thread(run.ready_clip, index):
                continue
            segment = run.state.segments[index]
            if remote.status == 'done':
                await self._download_group_clip(
                    run, client, snapshot.id, segment
                )
            elif remote.status == 'error':
                self._set_clip_error(
                    segment,
                    MuseError(
                        'MUSE_GROUP_SEGMENT_FAILED',
                        f'Muse 第 {index} 段生成失败',
                    ),
                )
            else:
                segment.status = remote.status
                segment.error = segment.error_code = None
            await run.save()
        group.status = snapshot.status
        group.updated_at = storage.now_iso()
        await run.save()

    async def _download_group_clip(
        self, run: _Run, client: MuseClient, gid: str, segment: MuseSegmentState
    ) -> None:
        target = await asyncio.to_thread(
            run.segment_path, segment.segment_index
        )
        try:
            await client.download_segment(gid, segment.segment_index, target)
        except MuseError as exc:
            self._set_clip_error(segment, exc)
            raise
        await self._set_clip_done(run, segment, target)
        await run.save()

    async def _run_single(
        self,
        run: _Run,
        client: MuseClient,
        index: int,
        *,
        manual: bool = False,
        regenerate: bool = False,
    ) -> None:
        segments = run.state.manual_segments if manual else run.state.segments
        segment = segments.setdefault(index, new_segment(index))
        if manual and not segment.references_configured:
            base = run.state.segments[index]
            if base.references_configured:
                segment.storyboard_files = base.storyboard_files[:]
                segment.character_image_ids = base.character_image_ids[:]
                segment.product_image_ids = base.product_image_ids[:]
                segment.custom_image_files = base.custom_image_files[:]
                segment.references_configured = True
        task_id = segment.task_id
        if (regenerate and segment.status == 'done') or segment.error_code in (
            'MUSE_SINGLE_TASK_FAILED',
            'MUSE_SINGLE_TASK_ID_INVALID',
        ):
            task_id = None
        try:
            payload = {}
            if task_id is None:
                request = await asyncio.to_thread(
                    _prepare_segment, run, segment, client, group=False
                )
                payload = client.single_payload(_MODEL, request)
            self._mark_generating(run)
            segment.task_id = task_id
            segment.status = 'running'
            segment.error = None
            segment.error_code = None
            segment.updated_at = storage.now_iso()
            await run.save()
            target = await asyncio.to_thread(
                lambda: run.segment_path(index, manual=manual)
            )

            async def submitted(value: str) -> None:
                segment.task_id = value
                await run.save()

            segment.task_id = await client.submit_single_and_poll(
                payload,
                target,
                task_id=task_id,
                on_submitted=submitted,
            )
        except VideoStudioError as exc:
            self._set_clip_error(segment, exc)
            raise
        await self._set_clip_done(run, segment, target)
        await run.save()

    async def _set_clip_done(
        self, run: _Run, segment: MuseSegmentState, path: Path
    ) -> None:
        await asyncio.to_thread(
            prepare_segment_subtitles, run.store, segment, path
        )
        segment.status = 'done'
        segment.error = None
        segment.error_code = None
        segment.video_file = path.relative_to(run.store.root).as_posix()
        segment.updated_at = storage.now_iso()
        if run.state.manual_segments.get(segment.segment_index) is not segment:
            run.state.merge = MuseMergeState()

    def _set_clip_error(
        self, segment: MuseSegmentState, exc: VideoStudioError
    ) -> None:
        segment.status = 'error'
        segment.error = exc.message
        segment.error_code = exc.code
        segment.updated_at = storage.now_iso()

    async def _record_failure(self, run: _Run, exc: VideoStudioError) -> None:
        state = run.state
        state.status = (
            'stage6_required' if exc.code == 'MUSE_STAGE6_REQUIRED' else 'error'
        )
        state.error = exc.message
        state.error_code = exc.code
        for segment in state.segments.values():
            if segment.status == 'running':
                segment.status = 'idle'
        await run.save()

    async def _finish_generation(self, run: _Run) -> None:
        run.state.status = (
            'done' if await asyncio.to_thread(run.base_clips_ready) else 'idle'
        )
        await run.save()

    async def synthesize(self, project_id: str) -> MuseWorkflowState:
        async with _project_lock(project_id):
            run = await asyncio.to_thread(_load_run, project_id)
            if run.state.group and run.state.group.status != 'completed':
                raise MuseError(
                    'MUSE_GROUP_NOT_READY',
                    'Muse 视频组尚未完成',
                    status_code=409,
                )
            clips = []
            for index in SEGMENT_INDICES:
                clip = await asyncio.to_thread(run.ready_clip, index)
                if clip is None:
                    raise MuseError(
                        'MUSE_SEGMENT_NOT_READY',
                        f'Muse 第 {index} 段尚未生成',
                        status_code=409,
                    )
                clips.append(clip)
            state = run.state
            run_id = state.run_id
            assert run_id is not None
            state.merge.status = 'running'
            state.merge.error = None
            state.merge.error_code = None
            await run.save()
            try:
                merge, inputs = await _finish_thread_write(
                    synthesize_media,
                    run.store,
                    state.group.id if state.group else None,
                    run.ratio,
                    state.resolution,
                    clips,
                )
            except (
                VideoStudioError,
                OSError,
                subprocess.SubprocessError,
            ) as exc:
                detail = (
                    exc.message if isinstance(exc, VideoStudioError) else ''
                )
                message = 'Muse 视频合成失败，请检查片段和 ffmpeg / ffprobe'
                if detail:
                    message = f'{message}。{detail}'
                state.merge.status = 'error'
                state.merge.error_code = 'MUSE_SYNTHESIS_FAILED'
                state.merge.error = message
                await run.save()
                raise MuseError(
                    'MUSE_SYNTHESIS_FAILED', message, status_code=500
                ) from exc
            for (segment, _), meta in zip(clips, inputs, strict=True):
                segment.actual_duration_sec = meta.duration
                segment.has_audio = meta.has_audio
            state.merge = merge
            await run.save()
            await _finish_thread_write(_register_merged_output, run)
            return state

    async def video_path(
        self,
        project_id: str,
        index: int | None = None,
        *,
        manual: bool = False,
    ) -> Path:
        if index is None:
            return await self.merged_artifact(
                project_id, 'video_file', 'merged-video.mp4'
            )
        run = await asyncio.to_thread(_load_run, project_id)
        clip = await asyncio.to_thread(
            lambda: run.ready_clip(validate_segment_index(index), manual=manual)
        )
        if clip is None:
            raise _missing_media('Muse 片段尚未生成')
        return clip[1]

    async def merged_artifact(
        self, project_id: str, field: str, filename: str
    ) -> Path:
        return await asyncio.to_thread(
            self._merged_artifact, project_id, field, filename
        )

    def _merged_artifact(
        self, project_id: str, field: str, filename: str
    ) -> Path:
        run = _load_run(project_id)
        state = run.state
        if state.merge.status == 'done' and (
            state.group is None or state.group.status == 'completed'
        ):
            expected = run.store.artifact_path(
                state.group.id if state.group else None, filename
            )
            if (
                getattr(state.merge, field)
                == expected.relative_to(run.store.root).as_posix()
                and expected.is_file()
            ):
                return expected
            if state.run_id is not None:
                suffix = '.srt' if field == 'srt_file' else '.mp4'
                legacy = run.store.artifact_path(
                    state.run_id,
                    filename
                    if field == 'quality_report_file'
                    else f'{project_id}_muse_merged{suffix}',
                )
                if (
                    getattr(state.merge, field)
                    == legacy.relative_to(run.store.root).as_posix()
                    and legacy.is_file()
                ):
                    return legacy
        raise _missing_media('Muse 合并产物尚未生成')
