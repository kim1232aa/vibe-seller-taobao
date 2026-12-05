"""Qianniu main-image video validation and writeback orchestration."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import logging
from pathlib import Path
import re
from typing import Any

from sqlalchemy import select

from app.main_3_4.repository import is_supported_store
from app.models.main_3_4 import Main34Item
from app.models.store import Store
from app.open_platform.video_channel import (
    default_direct_video_transport_factory,
    direct_video_capability,
)
from app.video_studio import VideoStudioError
from app.video_studio.media import probe_media_sync
from app.video_studio.qianniu_video_transport import (
    BrowserQianniuVideoTransport,
    QianniuVideoWritebackTransport,
    build_edit_item_url,
)
from app.video_studio.schemas import (
    PublishVideoRequest,
    TaobaoVideoValidationOut,
    VideoProjectOut,
    VideoWritebackState,
    VideoWritebackStatusResponse,
)
from app.video_studio.state_helpers import claim_active, release_active
from app.video_studio.storage import (
    get_project_sync,
    now_iso,
    resolve_project_file_sync,
    update_project_sync,
)

logger = logging.getLogger(__name__)

# Verified live on Qianniu publish.htm (#sell-field-auctionVideos) and
# sellerMaterialDataListV2 (itemVideo.componentProps.extra) on 2026-12-03:
# "视频要求：时长5秒-5分钟以内；宽高比支持1:1、3:4、9:16, 最多可上传5个".
TAOBAO_VIDEO_MIN_DURATION_S = 5.0
TAOBAO_VIDEO_MAX_DURATION_S = 300.0
TAOBAO_VIDEO_MAX_ITEMS = 5
TAOBAO_VIDEO_ASPECTS: dict[str, float] = {
    '1:1': 1.0,
    '3:4': 0.75,
    '9:16': 9.0 / 16.0,
}
TAOBAO_VIDEO_ASPECT_TOLERANCE = 0.03
TAOBAO_VIDEO_MIN_SHORT_SIDE_PX = 480
TAOBAO_VIDEO_RECOMMENDED_SHORT_SIDE_PX = 720
# Local upload safety ceiling (platform exact byte cap was not printed in the
# #sell-field-auctionVideos widget; unverified live beyond mp4 acceptance).
TAOBAO_VIDEO_MAX_BYTES = 500 * 1024 * 1024
TAOBAO_VIDEO_ALLOWED_EXTS = frozenset({'.mp4'})

_ITEM_ID_RE = re.compile(r'^[A-Za-z0-9_-]{1,64}$')
_MUSE_GROUP_ID_RE = re.compile(r'^vgrp_[a-fA-F0-9]{32}$')

TransportFactory = Callable[[Store, Any], QianniuVideoWritebackTransport]


def default_video_transport_factory(
    store: Store, manager: Any
) -> QianniuVideoWritebackTransport:
    """Default production transport driving Qianniu over CDP."""
    return BrowserQianniuVideoTransport(store, manager)


def _match_taobao_aspect(width: int, height: int) -> str | None:
    if width <= 0 or height <= 0:
        return None
    ratio = width / height
    for label, target in TAOBAO_VIDEO_ASPECTS.items():
        if abs(ratio - target) <= TAOBAO_VIDEO_ASPECT_TOLERANCE:
            return label
    return None


def validate_item_id(raw_item_id: str | None) -> str:
    cleaned = (raw_item_id or '').strip()
    if not cleaned or not _ITEM_ID_RE.fullmatch(cleaned):
        raise VideoStudioError(
            'TARGET_ITEM_REQUIRED',
            '请先选择或填写有效的淘宝商品 ID',
            status_code=400,
        )
    return cleaned


def resolve_target_video_rel_path(
    project: VideoProjectOut, *, muse_group_id: str | None = None
) -> str:
    """Resolve either ``stage7/merged-video.mp4`` or Muse group video."""
    if muse_group_id:
        clean_group = muse_group_id.strip()
        if not _MUSE_GROUP_ID_RE.fullmatch(clean_group):
            raise VideoStudioError(
                'INVALID_MUSE_GROUP_ID',
                f'Muse 分组 ID 格式无效：{muse_group_id}',
                status_code=400,
            )
        return f'stage7/muse-groups/{clean_group}/merged-video.mp4'
    if not project.video.rel_path:
        raise VideoStudioError(
            'VIDEO_REQUIRED',
            '请先合成短视频成片后再发布到千牛',
            status_code=400,
        )
    return project.video.rel_path


def validate_video_for_taobao_sync(
    video_path: Path,
    *,
    video_rel_path: str | None = None,
) -> TaobaoVideoValidationOut:
    """Probe *video_path* with ffprobe and validate Taobao main-video specs."""
    errors: list[str] = []
    warnings: list[str] = []
    checked_at = now_iso()

    if not video_path.is_file():
        return TaobaoVideoValidationOut(
            ok=False,
            video_rel_path=video_rel_path,
            errors=['成片视频文件不存在，请重新合成后再试'],
            checked_at=checked_at,
        )

    size_bytes = video_path.stat().st_size
    if size_bytes <= 0:
        return TaobaoVideoValidationOut(
            ok=False,
            video_rel_path=video_rel_path,
            errors=['成片视频文件为空（0 字节）'],
            checked_at=checked_at,
        )
    if size_bytes > TAOBAO_VIDEO_MAX_BYTES:
        mb = round(size_bytes / (1024 * 1024), 1)
        errors.append(f'成片体积 {mb}MB 超过 500MB 安全上限')
    if video_path.suffix.lower() not in TAOBAO_VIDEO_ALLOWED_EXTS:
        errors.append(f'成片格式为 {video_path.suffix or "(无)"}，仅支持 MP4')

    try:
        meta = probe_media_sync(video_path)
    except VideoStudioError as exc:
        errors.append(f'ffprobe 媒体探测失败：{exc.message}')
        return TaobaoVideoValidationOut(
            ok=False,
            video_rel_path=video_rel_path,
            errors=errors,
            warnings=warnings,
            checked_at=checked_at,
        )

    if meta.duration < TAOBAO_VIDEO_MIN_DURATION_S:
        errors.append(f'视频时长 {meta.duration}s 低于淘宝最低要求 5 秒')
    elif meta.duration > TAOBAO_VIDEO_MAX_DURATION_S:
        errors.append(
            f'视频时长 {meta.duration}s 超过淘宝上限 300 秒（5 分钟）'
        )

    resolved_aspect = _match_taobao_aspect(meta.width, meta.height)
    if resolved_aspect is None:
        errors.append(
            f'视频分辨率 {meta.width}×{meta.height} 不符合淘宝主图视频画幅（仅支持 1:1、3:4、9:16）'
        )
    elif resolved_aspect == '9:16':
        warnings.append('9:16 视频不在商品详情页展示，仅在首页推荐/微详情展示')

    if min(meta.width, meta.height) < TAOBAO_VIDEO_MIN_SHORT_SIDE_PX:
        errors.append(
            f'视频分辨率 {meta.width}×{meta.height} 过低（短边需 ≥ 480px）'
        )
    elif min(meta.width, meta.height) < TAOBAO_VIDEO_RECOMMENDED_SHORT_SIDE_PX:
        warnings.append(
            '当前分辨率低于 720p，千牛质量检测可能提示画质偏低，建议使用 1080p'
        )

    return TaobaoVideoValidationOut(
        ok=not errors,
        video_rel_path=video_rel_path,
        resolved_aspect=resolved_aspect,
        meta=meta,
        errors=errors,
        warnings=warnings,
        checked_at=checked_at,
    )


def _validate_project_video_sync(
    project: VideoProjectOut,
    *,
    muse_group_id: str | None = None,
) -> tuple[Path | None, TaobaoVideoValidationOut]:
    try:
        rel_path = resolve_target_video_rel_path(
            project, muse_group_id=muse_group_id
        )
    except VideoStudioError as exc:
        return None, TaobaoVideoValidationOut(
            ok=False,
            errors=[exc.message],
            checked_at=now_iso(),
        )

    try:
        video_path = resolve_project_file_sync(project.id, rel_path)
    except VideoStudioError as exc:
        return None, TaobaoVideoValidationOut(
            ok=False,
            video_rel_path=rel_path,
            errors=[exc.message],
            checked_at=now_iso(),
        )
    return video_path, validate_video_for_taobao_sync(
        video_path, video_rel_path=rel_path
    )


def _build_status_response(
    project: VideoProjectOut,
    validation: TaobaoVideoValidationOut,
) -> VideoWritebackStatusResponse:
    wb = project.writeback
    block_code: str | None = None
    block_reason: str | None = None

    if not project.confirmations.output.confirmed:
        block_code = 'OUTPUT_CONFIRM_REQUIRED'
        block_reason = '必须先人工确认最终成片与草稿，才允许发布到千牛'
    elif not project.video.rel_path and not validation.video_rel_path:
        block_code = 'VIDEO_REQUIRED'
        block_reason = '尚未合成短视频成片'
    elif not validation.ok:
        block_code = 'VIDEO_SPEC_INVALID'
        block_reason = '；'.join(validation.errors) or '成片未通过淘宝规格校验'

    store_id = wb.store_id or project.store_id
    item_id = wb.item_id or project.item_id
    edit_url = build_edit_item_url(item_id) if item_id else None
    challenge_url = (
        f'/api/stores/{store_id}/captcha/solve?mode=manual'
        if store_id and wb.human_required
        else None
    )
    return VideoWritebackStatusResponse(
        project=project,
        writeback=wb,
        validation=validation,
        direct_available=direct_video_capability()['available'],
        can_publish=block_code is None,
        block_reason=block_reason,
        block_code=block_code,
        edit_url=edit_url,
        challenge_action_url=challenge_url,
    )


async def get_video_writeback_status(
    project_id: str,
    *,
    muse_group_id: str | None = None,
) -> VideoWritebackStatusResponse:
    """Return current writeback state and fresh ffprobe Taobao spec check."""
    project = await asyncio.to_thread(get_project_sync, project_id)
    _path, validation = await asyncio.to_thread(
        _validate_project_video_sync,
        project,
        muse_group_id=muse_group_id,
    )
    return _build_status_response(project, validation)


async def _persist_writeback(
    project_id: str,
    mutate_wb: Callable[[VideoWritebackState], VideoWritebackState],
    *,
    store_id: str | None = None,
    item_id: str | None = None,
) -> VideoProjectOut:
    def _mutate(p: VideoProjectOut) -> VideoProjectOut:
        next_wb = mutate_wb(p.writeback).model_copy(
            update={'updated_at': now_iso()}
        )
        updates: dict[str, Any] = {'writeback': next_wb}
        if store_id and not p.store_id:
            updates['store_id'] = store_id
        if item_id and not p.item_id:
            updates['item_id'] = item_id
        return p.model_copy(update=updates)

    return await asyncio.to_thread(update_project_sync, project_id, _mutate)


async def _run_transport_sequence(
    transport: QianniuVideoWritebackTransport,
    project_id: str,
    item_id: str,
    video_path: Path,
    validation: TaobaoVideoValidationOut,
    *,
    db: Any = None,
    store_id: str = '',
) -> VideoProjectOut:
    before = await transport.read_item_video_state(item_id)
    if before.filled_count >= before.max_items or before.empty_slots <= 0:
        raise VideoStudioError(
            'VIDEO_SLOTS_FULL',
            f'商品 {item_id} 主图视频已满 {before.max_items} 个，请先在千牛删除后再试',
            status_code=409,
        )

    await _persist_writeback(
        project_id,
        lambda wb: wb.model_copy(
            update={
                'step': 'uploading',
                'before_video_ids': list(before.video_ids),
            }
        ),
    )
    bind_receipt = await transport.upload_and_bind_video(
        item_id, video_path, before=before
    )

    await _persist_writeback(
        project_id,
        lambda wb: wb.model_copy(
            update={
                'step': 'submitting',
                'video_id': bind_receipt.staged_video_id,
            }
        ),
    )
    await transport.submit_item_edit(item_id)

    await _persist_writeback(
        project_id,
        lambda wb: wb.model_copy(update={'step': 'verifying'}),
    )
    readback = await transport.readback_verify(
        item_id, before=before, bind_receipt=bind_receipt
    )
    if not readback.matched:
        msg = (
            readback.detail
            or '已提交千牛但重载回读未检测到新绑定视频，请到千牛商品编辑页核对'
        )
        await _persist_writeback(
            project_id,
            lambda wb: wb.model_copy(
                update={
                    'status': 'failed',
                    'step': 'verifying',
                    'readback_verified': False,
                    'observed_video_ids': list(readback.observed_video_ids),
                    'error_code': 'READBACK_MISMATCH',
                    'error_message': msg,
                    'validation': validation,
                }
            ),
        )
        raise VideoStudioError(
            'READBACK_MISMATCH',
            msg,
            status_code=502,
            detail={
                'readback_verified': False,
                'observed_video_ids': list(readback.observed_video_ids),
            },
        )

    final_vid = (
        readback.new_video_ids[0]
        if readback.new_video_ids
        else bind_receipt.staged_video_id
    )
    saved = await _persist_writeback(
        project_id,
        lambda wb: wb.model_copy(
            update={
                'status': 'succeeded',
                'step': 'done',
                'video_id': final_vid,
                'audit_status': readback.audit_status,
                'observed_video_ids': list(readback.observed_video_ids),
                'readback_verified': True,
                'human_required': False,
                'punish_url': None,
                'error_code': None,
                'error_message': None,
                'validation': validation,
                'completed_at': now_iso(),
            }
        ),
    )
    if db is not None and store_id and item_id:
        try:
            await mark_workbench_video_present(db, store_id, item_id)
        except Exception:
            logger.warning(
                'video writeback verified but workbench status update failed',
                exc_info=True,
            )
    return saved


async def mark_workbench_video_present(
    db: Any, store_id: str, item_id: str
) -> None:
    row = (
        await db.execute(
            select(Main34Item).where(
                Main34Item.store_id == store_id,
                Main34Item.item_id == item_id,
            )
        )
    ).scalar_one_or_none()
    if row is None or row.video_status == 'present':
        return
    row.video_status = 'present'
    row.updated_at = now_iso()
    await db.commit()


async def writeback_project_video(
    project_id: str,
    req: PublishVideoRequest,
    *,
    db: Any = None,
    manager: Any = None,
    transport: QianniuVideoWritebackTransport | None = None,
    transport_factory: TransportFactory | None = None,
    upload_channel: str | None = None,
) -> VideoWritebackStatusResponse:
    """Validate confirmed video, upload/bind to Qianniu, submit & verify."""
    channel = (
        upload_channel
        if upload_channel is not None
        else getattr(req, 'upload_channel', 'page')
    )
    if channel not in ('page', 'direct'):
        raise VideoStudioError(
            'INVALID_UPLOAD_CHANNEL',
            '视频上传通道必须为 page 或 direct',
            status_code=400,
        )
    project = await asyncio.to_thread(get_project_sync, project_id)
    if not project.confirmations.output.confirmed:
        raise VideoStudioError(
            'OUTPUT_CONFIRM_REQUIRED',
            '必须先人工确认最终成片与草稿，才允许发布到千牛',
            status_code=400,
        )

    store_id = (req.store_id or project.store_id or '').strip()
    if not store_id:
        raise VideoStudioError(
            'TARGET_STORE_REQUIRED',
            '请先选择要发布到的淘宝店铺',
            status_code=400,
        )
    item_id = validate_item_id(req.item_id or project.item_id)

    video_path, validation = await asyncio.to_thread(
        _validate_project_video_sync,
        project,
        muse_group_id=req.muse_group_id,
    )
    if not validation.ok or video_path is None:
        msg = '；'.join(validation.errors) or '成片视频不满足淘宝主图视频要求'
        await _persist_writeback(
            project_id,
            lambda wb: wb.model_copy(
                update={
                    'status': 'failed',
                    'step': 'validate',
                    'store_id': store_id,
                    'item_id': item_id,
                    'video_rel_path': validation.video_rel_path,
                    'muse_group_id': req.muse_group_id,
                    'validation': validation,
                    'error_code': 'VIDEO_SPEC_INVALID',
                    'error_message': msg,
                    'human_required': False,
                    'readback_verified': False,
                }
            ),
        )
        raise VideoStudioError(
            'VIDEO_SPEC_INVALID',
            msg,
            status_code=400,
            detail={'validation': validation.model_dump(mode='json')},
        )

    store: Store | None = None
    if transport is None:
        if db is None:
            raise VideoStudioError(
                'STORE_DB_UNAVAILABLE',
                '数据库会话不可用，无法解析店铺信息',
                status_code=500,
            )
        store = await db.get(Store, store_id)
        if store is None:
            raise VideoStudioError(
                'STORE_NOT_FOUND',
                f'未找到店铺：{store_id}',
                status_code=404,
            )
        if not is_supported_store(store):
            raise VideoStudioError(
                'UNSUPPORTED_STORE',
                '当前仅支持淘宝或天猫店铺发布主图视频',
                status_code=400,
            )

    claim_active(project_id)
    try:
        started = now_iso()
        await _persist_writeback(
            project_id,
            lambda _wb: VideoWritebackState(
                status='running',
                step='connect',
                store_id=store_id,
                item_id=item_id,
                video_rel_path=validation.video_rel_path,
                muse_group_id=req.muse_group_id,
                validation=validation,
                started_at=started,
                updated_at=started,
            ),
            store_id=store_id,
            item_id=item_id,
        )

        if transport is not None:
            updated = await _run_transport_sequence(
                transport,
                project_id,
                item_id,
                video_path,
                validation,
                db=db,
                store_id=store_id,
            )
        else:
            assert store is not None
            factory = (
                default_direct_video_transport_factory
                if channel == 'direct'
                else transport_factory or default_video_transport_factory
            )
            live_transport = factory(store, manager)
            if hasattr(live_transport, '__aenter__'):
                async with live_transport as entered:
                    updated = await _run_transport_sequence(
                        entered,
                        project_id,
                        item_id,
                        video_path,
                        validation,
                        db=db,
                        store_id=store_id,
                    )
            else:
                updated = await _run_transport_sequence(
                    live_transport,
                    project_id,
                    item_id,
                    video_path,
                    validation,
                    db=db,
                    store_id=store_id,
                )
        return _build_status_response(updated, validation)
    except VideoStudioError as exc:
        is_human = exc.code == 'HUMAN_REQUIRED'
        err_code = exc.code
        err_msg = exc.message
        raw_punish = exc.detail_extra.get('punish_url')
        punish_url = str(raw_punish) if isinstance(raw_punish, str) else None
        await _persist_writeback(
            project_id,
            lambda wb, ih=is_human, ec=err_code, em=err_msg, pu=punish_url: (
                wb.model_copy(
                    update={
                        'status': 'human_required' if ih else 'failed',
                        'error_code': ec,
                        'error_message': em,
                        'human_required': ih,
                        'punish_url': pu,
                        'validation': validation,
                    }
                )
            ),
        )
        raise
    except Exception as exc:
        msg = f'千牛视频回写失败：{exc}'
        await _persist_writeback(
            project_id,
            lambda wb: wb.model_copy(
                update={
                    'status': 'failed',
                    'error_code': 'WRITEBACK_FAILED',
                    'error_message': msg,
                    'human_required': False,
                    'validation': validation,
                }
            ),
        )
        raise VideoStudioError(
            'WRITEBACK_FAILED', msg, status_code=500
        ) from exc
    finally:
        release_active(project_id)
