"""Optional direct video transfer with the existing Qianniu binding flow.

Private init/query/finalize URLs, wire codecs, status codes and the mapping
from upload file_id to Qianniu videoId are UNVERIFIED in the reference
report. A store-scoped adapter factory must supply them explicitly; no
endpoint, code or identity mapping is guessed here.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from contextlib import (
    AbstractAsyncContextManager,
    AsyncExitStack,
    asynccontextmanager,
)
from dataclasses import dataclass, field, replace
from functools import lru_cache
from importlib import import_module
import logging
import os
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory
from threading import RLock
import time
from typing import Any

from app.merchant_media.video_reuse import (
    VideoReuseConfirmation,
    copy_and_hash,
    get_video_reuse_index,
    valid_video_id,
)
from app.models.store import Store
from app.taobao_publish.video_upload import (
    Finalize,
    SlicePut,
    VideoEndpointConfig,
    VideoInit,
    VideoSource,
    VideoState,
    VideoStatusMapping,
    VideoUploadResult,
    VideoWire,
    upload_video,
)
from app.video_studio import VideoStudioError
from app.video_studio.qianniu_video_spec import (
    READ_VIDEO_CARDS_JS,
    VIDEO_SEARCH_INPUT_SELECTOR,
    QianniuVideoItemSnapshot,
    VideoBindReceipt,
)
from app.video_studio.qianniu_video_transport import (
    POLL_INTERVAL_S,
    UPLOAD_TIMEOUT_S,
    BrowserQianniuVideoTransport,
)

logger = logging.getLogger(__name__)
ConfirmVideoReuse = Callable[[str], Awaitable[VideoReuseConfirmation | None]]


@dataclass(frozen=True)
class DirectVideoAdapter:
    """Per-store dependencies; its factory owns session creation and cleanup.

    ``put`` must use a stateless session (AiohttpSlicePut enforces this).
    ``video_id_for_result`` must resolve the real Qianniu identity, not
    assume the private upload file_id is the item's videoId. The optional
    ``confirm_reuse`` callback must query the authorized store read-only and
    verify identity, ownership and readiness; it must not solve challenges.
    """

    endpoints: VideoEndpointConfig = field(repr=False)
    wire: VideoWire = field(repr=False)
    put: SlicePut = field(repr=False)
    status_mapping: VideoStatusMapping
    video_id_for_result: Callable[[VideoUploadResult], str] = field(repr=False)
    finalize: Finalize | None = field(default=None, repr=False)
    max_polls: int = 20
    interval: float = 1
    confirm_reuse: ConfirmVideoReuse | None = field(default=None, repr=False)


@dataclass(frozen=True)
class DirectVideoReceipt:
    video_id: str
    upload: VideoUploadResult | None = field(default=None, repr=False)

    @property
    def reused(self) -> bool:
        return self.upload is None


AdapterFactory = Callable[
    [Store, Any], AbstractAsyncContextManager[DirectVideoAdapter]
]
DIRECT_VIDEO_FACTORY_ENV = 'TAOBAO_DIRECT_VIDEO_ADAPTER_FACTORY'
_adapter_factory: AdapterFactory | None = None
_config_lock = RLock()


@dataclass
class _VideoAdapterConfig:
    factory: AdapterFactory | None
    fallback_reason: str | None = None
    calls: OrderedDict[str, str | None] = field(default_factory=OrderedDict)

    def record_call(self, store_id: str, reason: str | None) -> None:
        with _config_lock:
            self.calls[store_id] = reason
            self.calls.move_to_end(store_id)
            if len(self.calls) > 256:
                self.calls.popitem(last=False)
        logger.info('Direct video called=True fallback_reason=%s', reason)

    def capability(self, store_id: str | None) -> dict[str, Any]:
        available = self.factory is not None
        with _config_lock:
            if store_id is None:
                called = bool(self.calls)
                reason = next(reversed(self.calls.values()), None)
            else:
                called = store_id in self.calls
                reason = self.calls.get(store_id)
        return {
            'available': available,
            'adapter_configured': available,
            'status': 'configured' if available else 'unconfigured',
            'called': called,
            'unverified': True,
            'platform_verified': False,
            'fallback_reason': self.fallback_reason or reason,
            'reason': '' if available else (
                '直连上传适配器未配置或无法加载。私有端点、编解码、审核状态'
                '与视频 ID 映射仍需实店验证。'
            ),
        }


_manual_config = _VideoAdapterConfig(None)
_FACTORY_REFERENCE = re.compile(
    r'(?P<module>[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*):(?P<name>[A-Za-z_]\w*)',
    re.ASCII,
)


def configure_direct_video_adapter(factory: AdapterFactory | None) -> None:
    """Set or clear an explicit in-process override of the environment."""
    global _adapter_factory, _manual_config
    with _config_lock:
        _adapter_factory = factory
        _manual_config = _VideoAdapterConfig(factory)


@lru_cache(maxsize=1)
def _load_adapter_config(reference: str) -> _VideoAdapterConfig:
    if not reference:
        return _VideoAdapterConfig(None, 'adapter_unconfigured')
    match = _FACTORY_REFERENCE.fullmatch(reference)
    if match is None:
        return _VideoAdapterConfig(None, 'adapter_invalid_reference')
    try:
        factory = getattr(import_module(match['module']), match['name'])
    except Exception as exc:
        logger.warning('Direct video factory load failed: %s', type(exc).__name__)
        return _VideoAdapterConfig(None, 'adapter_load_failed')
    if not callable(factory):
        return _VideoAdapterConfig(None, 'adapter_factory_not_callable')
    return _VideoAdapterConfig(factory)


def _resolve_adapter_config() -> _VideoAdapterConfig:
    global _manual_config
    with _config_lock:
        if _adapter_factory is not None:
            if _manual_config.factory is not _adapter_factory:
                _manual_config = _VideoAdapterConfig(_adapter_factory)
            return _manual_config
        reference = os.environ.get(DIRECT_VIDEO_FACTORY_ENV, '').strip()
        return _load_adapter_config(reference)


def direct_video_capability(store_id: str | None = None) -> dict[str, Any]:
    """Report factory assembly and direct upload attempts for the store."""
    return _resolve_adapter_config().capability(store_id)


def _unconfigured_adapter(status: dict[str, Any]) -> VideoStudioError:
    return VideoStudioError(
        'DIRECT_VIDEO_UNCONFIGURED', status['reason'], status_code=503,
        detail=status,
    )


@asynccontextmanager
async def _open_adapter(
    factory: AdapterFactory, store: Store, manager: Any,
) -> AsyncGenerator[DirectVideoAdapter, None]:
    async with AsyncExitStack() as stack:
        try:
            adapter = await stack.enter_async_context(factory(store, manager))
            if not isinstance(adapter, DirectVideoAdapter):
                raise TypeError('Expected a DirectVideoAdapter')
        except VideoStudioError:
            raise
        except Exception as exc:
            logger.warning('Direct video adapter setup failed: %s', type(exc).__name__)
            raise VideoStudioError(
                'DIRECT_VIDEO_ADAPTER_FAILED', '直连上传适配器初始化失败。',
                status_code=503,
                detail={'called': False, 'unverified': True,
                        'fallback_reason': 'adapter_setup_failed'},
            ) from None
        yield adapter


async def _confirm_same_store_video(
    store_id: str,
    video_id: str,
    adapter: DirectVideoAdapter,
) -> bool:
    if adapter.confirm_reuse is None:
        return False
    try:
        confirmation = await asyncio.wait_for(
            adapter.confirm_reuse(video_id),
            timeout=15,
        )
    except VideoStudioError:
        raise
    except Exception as exc:
        logger.warning('Direct video reuse confirmation failed: %s', type(exc).__name__)
        return False
    return (
        isinstance(confirmation, VideoReuseConfirmation)
        and confirmation.store_id == store_id
        and confirmation.video_id == video_id
        and confirmation.ready is True
    )


async def check_direct_video_reuse(
    store_id: str,
    digest: str,
    adapter: DirectVideoAdapter,
) -> dict[str, str | None]:
    if adapter.confirm_reuse is None:
        return {'status': 'unconfigured', 'video_id': None}
    try:
        video_id = await asyncio.to_thread(
            get_video_reuse_index().lookup,
            store_id,
            digest,
        )
    except (OSError, sqlite3.Error):
        return {'status': 'index_unavailable', 'video_id': None}
    if video_id is None:
        return {'status': 'miss', 'video_id': None}
    if await _confirm_same_store_video(store_id, video_id, adapter):
        return {'status': 'reused', 'video_id': video_id}
    return {'status': 'unconfirmed', 'video_id': None}


async def check_configured_direct_video_reuse(
    store: Store,
    manager: Any,
    digest: str,
) -> dict[str, str | None]:
    config = _resolve_adapter_config()
    if config.factory is None:
        raise _unconfigured_adapter(config.capability(store.id))
    async with _open_adapter(config.factory, store, manager) as adapter:
        return await check_direct_video_reuse(store.id, digest, adapter)


class _TransferOnlyPolicy:
    support_second_transfer = False

    def __init__(self, policy: Any) -> None:
        self._policy = policy

    def __getattr__(self, name: str) -> Any:
        return getattr(self._policy, name)


class _TransferOnlyWire:
    def __init__(self, wire: VideoWire) -> None:
        self._wire = wire

    async def init(self, url: str, source: VideoSource) -> VideoInit:
        result = await self._wire.init(url, source)
        return replace(result, policy=_TransferOnlyPolicy(result.policy))

    async def query(self, url: str, file_id: str):
        return await self._wire.query(url, file_id)

    async def second_upload(self, url: str, init: VideoInit, digest):
        raise AssertionError(
            'Store-scoped direct transfer cannot use private dedupe'
        )


def _reuse_unconfirmed() -> VideoStudioError:
    return VideoStudioError(
        'DIRECT_VIDEO_REUSE_UNCONFIRMED',
        '未能核实同店可用的视频 ID，已停止复用和绑定；请核对视频空间。',
        status_code=409,
    )


async def upload_direct_video(
    path: Path,
    adapter: DirectVideoAdapter,
    *,
    store_id: str | None = None,
) -> DirectVideoReceipt:
    if not store_id:
        return await _upload_new_direct_video(path, adapter)
    transfer = replace(adapter, wire=_TransferOnlyWire(adapter.wire))
    if adapter.confirm_reuse is None:
        return await _upload_new_direct_video(path, transfer)
    temp = await asyncio.to_thread(TemporaryDirectory, prefix='vibe-video-')
    try:
        snapshot = Path(temp.name) / path.name
        try:
            digest = await asyncio.to_thread(copy_and_hash, path, snapshot)
        except (ValueError, OSError) as exc:
            raise VideoStudioError(
                'DIRECT_VIDEO_FILE_INVALID',
                '无法准备本地视频，须为非空文件且不超过 500 MiB。',
                status_code=422,
            ) from exc
        match = await check_direct_video_reuse(store_id, digest, adapter)
        if match['video_id'] is not None:
            return DirectVideoReceipt(match['video_id'])
        if match['status'] == 'unconfirmed':
            raise _reuse_unconfirmed()
        if match['status'] == 'index_unavailable':
            raise VideoStudioError(
                'DIRECT_VIDEO_REUSE_INDEX_UNAVAILABLE',
                '视频摘要索引暂不可用，未尝试重新上传。',
                status_code=503,
            )
        receipt = await _upload_new_direct_video(snapshot, transfer)
        if await _confirm_same_store_video(store_id, receipt.video_id, adapter):
            try:
                await asyncio.to_thread(
                    get_video_reuse_index().record,
                    store_id,
                    digest,
                    receipt.video_id,
                )
            except (OSError, sqlite3.Error):
                logger.warning(
                    'Could not record confirmed merchant video reuse'
                )
        return receipt
    finally:
        await asyncio.to_thread(temp.cleanup)


async def _upload_new_direct_video(
    path: Path,
    adapter: DirectVideoAdapter,
) -> DirectVideoReceipt:
    try:
        result = await upload_video(
            path,
            endpoints=adapter.endpoints,
            wire=adapter.wire,
            put=adapter.put,
            status_mapping=adapter.status_mapping,
            finalize=adapter.finalize,
            max_polls=adapter.max_polls,
            interval=adapter.interval,
        )
    except VideoStudioError:
        raise
    except Exception as exc:
        raise VideoStudioError(
            'DIRECT_VIDEO_REQUEST_FAILED',
            '直连视频请求失败，请检查适配器、授权与网络后重试；通道未切换。',
            status_code=502,
        ) from exc
    if result.state != VideoState.READY:
        raise VideoStudioError(
            'DIRECT_VIDEO_UPLOAD_FAILED',
            f'直连视频未就绪（{result.state.value}），分片、转码或审核未通过；'
            '通道未切换。',
            status_code=502,
            detail={
                'upload_channel': 'direct',
                'upload_state': result.state.value,
            },
        )
    try:
        video_id = adapter.video_id_for_result(result)
    except Exception as exc:
        raise VideoStudioError(
            'DIRECT_VIDEO_ID_UNVERIFIED',
            '直连上传完成，但无法核实千牛视频 ID，已停止绑定。',
            status_code=502,
        ) from exc
    if not valid_video_id(video_id):
        raise VideoStudioError(
            'DIRECT_VIDEO_ID_UNVERIFIED',
            '适配器未提供有效的千牛视频 ID，已停止绑定。',
            status_code=502,
        )
    return DirectVideoReceipt(video_id, result)


class DirectQianniuVideoTransport(BrowserQianniuVideoTransport):
    """Replace byte transfer only; retain page binding, submit and readback."""

    def __init__(
        self,
        store: Store,
        manager: Any,
        *,
        adapter_factory: AdapterFactory,
        config: _VideoAdapterConfig | None = None,
    ) -> None:
        super().__init__(store, manager)
        self._adapter_context = _open_adapter(adapter_factory, store, manager)
        self._adapter: DirectVideoAdapter | None = None
        self._config = config
        self.uploaded_video_id: str | None = None

    async def __aenter__(self) -> DirectQianniuVideoTransport:
        self._adapter = await self._adapter_context.__aenter__()
        return self

    async def __aexit__(self, *args: object) -> None:
        try:
            await super().__aexit__(*args)
        finally:
            self._adapter = None
            await self._adapter_context.__aexit__(*args)

    async def _attach_video_file(
        self,
        page: Any,
        vframe: Any,
        video_path: Path,
    ) -> None:
        if self._adapter is None:
            raise VideoStudioError(
                'DIRECT_VIDEO_UNCONFIGURED',
                '直连上传适配器尚未就绪，未启动页面上传。',
                status_code=503,
            )
        store_id = self._store.id
        if self._config is not None:
            self._config.record_call(store_id, 'upload_pending')
        try:
            receipt = await upload_direct_video(
                video_path, self._adapter, store_id=store_id,
            )
        except VideoStudioError as exc:
            if self._config is not None:
                self._config.record_call(store_id, exc.code)
            raise
        if self._config is not None:
            self._config.record_call(store_id, None)
        self.uploaded_video_id = receipt.video_id

    async def _wait_for_uploaded_card(
        self,
        page: Any,
        vframe: Any,
        *,
        stem: str,
        before_titles: set[str],
    ) -> dict[str, Any]:
        video_id = self.uploaded_video_id
        if not video_id:
            raise VideoStudioError(
                'DIRECT_VIDEO_ID_UNVERIFIED',
                '直连视频 ID 尚未核实',
                status_code=502,
            )
        search = vframe.locator(VIDEO_SEARCH_INPUT_SELECTOR).first
        if not await search.count():
            raise VideoStudioError(
                'DIRECT_VIDEO_BIND_UNVERIFIED',
                '千牛视频选择器缺少按 ID 搜索入口，已停止绑定。',
                status_code=502,
            )
        await search.fill(video_id)
        await search.press('Enter')
        identity = re.compile(
            rf'(?<![A-Za-z0-9_-]){re.escape(video_id)}(?![A-Za-z0-9_-])'
        )
        deadline = time.monotonic() + UPLOAD_TIMEOUT_S
        while time.monotonic() < deadline:
            await self._guard_frame_state(page)
            await self._guard_frame_state(page, vframe)
            cards = await vframe.evaluate(READ_VIDEO_CARDS_JS)
            for card in cards if isinstance(cards, list) else ():
                if isinstance(card, Mapping) and identity.search(
                    f'{card.get("title", "")} {card.get("text", "")}'
                ):
                    return dict(card)
            await asyncio.sleep(POLL_INTERVAL_S)
        raise VideoStudioError(
            'DIRECT_VIDEO_BIND_UNVERIFIED',
            '直连上传完成，但千牛卡片未显示匹配的视频 ID；已停止，通道未切换。',
            status_code=502,
        )

    async def upload_and_bind_video(
        self,
        item_id: str,
        video_path: Path,
        *,
        before: QianniuVideoItemSnapshot,
    ) -> VideoBindReceipt:
        self.uploaded_video_id = None
        receipt = await super().upload_and_bind_video(
            item_id, video_path, before=before
        )
        if receipt.staged_video_id != self.uploaded_video_id:
            raise VideoStudioError(
                'DIRECT_VIDEO_BIND_MISMATCH',
                '千牛表单绑定的视频 ID 与直连上传结果不一致，已停止提交。',
                status_code=502,
            )
        return receipt


def default_direct_video_transport_factory(
    store: Store,
    manager: Any,
) -> DirectQianniuVideoTransport:
    config = _resolve_adapter_config()
    if config.factory is None:
        raise _unconfigured_adapter(config.capability(store.id))
    return DirectQianniuVideoTransport(
        store, manager, adapter_factory=config.factory, config=config,
    )
