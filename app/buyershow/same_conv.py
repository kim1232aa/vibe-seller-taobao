"""Injectable adapter for ChatGPT same-conversation reverse & picture_v2 generation.

Preserves the exact OneMix same-conversation contract:
- Step 1 returns ``conversation_id`` and ``message_id`` alongside parsed reverse fields.
- Step 2 sends ``system_hints=['picture_v2']``, ``image_quality='medium'``,
  product base64 references, ``conversation_id``, and ``parent_message_id``.
- Resolves ``file_ids`` / ``sediment_ids``, rejects text-only responses
  (``tool_invoked is False`` or ``turn_use_case == 'text'``) and explicit failure
  deltas, decodes & verifies downloaded image bytes via Pillow, and hooks
  ``stop_checker`` / ``session_tracker`` for immediate session close & cleanup.
- Never silently downgrades to stateless ``vision.generate_image`` when
  ``chatgpt_core`` is not available.
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Callable, Iterable
import importlib
import importlib.util
import io
import json
import os
from pathlib import Path
import threading
from typing import Any, Protocol

from PIL import Image, ImageOps, UnidentifiedImageError

from app.buyershow.gateway import BuyerShowError
from app.buyershow.prompts import (
    REVERSE_SYSTEM_PROMPT,
    parse_reverse_result,
)

PRODUCT_REF_MAX_SIZE = 512
SAME_CONV_JPEG_QUALITY = 75
SAME_CONV_DEFAULT_MODEL = 'gpt-image-2'
SAME_CONV_DEFAULT_QUALITY = 'medium'
SAME_CONV_SYSTEM_HINTS = ('picture_v2',)


class SameConvCancelledError(BuyerShowError):
    """Raised when an active same-conversation task is cancelled."""

    def __init__(self, message: str = '任务已被用户手动停止') -> None:
        super().__init__('cancelled', message, status_code=499)


class SameConvBackendProtocol(Protocol):
    """Minimal protocol implemented by ``app.chatgpt_core`` OpenAI backend."""

    session: Any

    def stream_conversation(self, **kwargs: Any) -> Iterable[Any]: ...

    def resolve_conversation_image_urls(
        self,
        conversation_id: str,
        file_ids: list[str],
        sediment_ids: list[str],
        *,
        stop_checker: Callable[[], bool] | None = None,
    ) -> list[str]: ...

    def download_image_bytes(self, urls: list[str]) -> list[bytes]: ...

    def get_current_node(self, conversation_id: str) -> str: ...

    def close(self) -> None: ...


BackendFactory = Callable[[str], SameConvBackendProtocol]
PayloadIterator = Callable[[Iterable[Any]], Iterable[dict[str, Any]]]
FailureDetector = Callable[[str], bool]
TokenProvider = Callable[[], str | None]


class CancellationRegistry:
    """Thread-safe active session tracker and epoch-based stop controller."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._epoch = 0
        self._sessions: dict[int, Any] = {}
        self._async_tasks: dict[int, tuple[asyncio.Task[Any], Any]] = {}

    def current_epoch(self) -> int:
        with self._lock:
            return self._epoch

    def reset(self) -> int:
        with self._lock:
            self._stop_event.clear()
            return self._epoch

    def stop_all(self) -> int:
        with self._lock:
            self._epoch += 1
            self._stop_event.set()
            sessions = list(self._sessions.values())
            self._sessions.clear()
            async_tasks = list(self._async_tasks.values())
            self._async_tasks.clear()
        for session in sessions:
            try:
                session.close()
            except Exception:
                pass
        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None
        for task, loop in async_tasks:
            if task.done():
                continue
            if loop is not None and running_loop is loop:
                task.cancel()
            elif loop is not None and not loop.is_closed():
                try:
                    loop.call_soon_threadsafe(task.cancel)
                except RuntimeError:
                    pass
        return self._epoch

    def is_stopped(self, bound_epoch: int | None = None) -> bool:
        if self._stop_event.is_set():
            return True
        if bound_epoch is not None:
            with self._lock:
                return self._epoch != bound_epoch
        return False

    def track_session(self, session: Any, unregister: bool = False) -> None:
        if session is None:
            return
        key = id(session)
        with self._lock:
            if unregister:
                self._sessions.pop(key, None)
            else:
                self._sessions[key] = session

    def track_async_task(
        self, task: asyncio.Task[Any] | None, *, unregister: bool = False
    ) -> None:
        """Track an in-flight asyncio task so ``stop_all`` cancels it."""
        if task is None:
            return
        try:
            loop = task.get_loop()
        except Exception:
            loop = None
        key = id(task)
        with self._lock:
            if unregister:
                self._async_tasks.pop(key, None)
            else:
                self._async_tasks[key] = (task, loop)


_SHARED_CANCELLATIONS_LOCK = threading.Lock()
_SHARED_CANCELLATIONS: dict[Path, CancellationRegistry] = {}


def get_shared_cancellation(root: Path | str) -> CancellationRegistry:
    """Return the process-wide ``CancellationRegistry`` bound to ``root``."""
    resolved = Path(root).resolve()
    with _SHARED_CANCELLATIONS_LOCK:
        reg = _SHARED_CANCELLATIONS.get(resolved)
        if reg is None:
            reg = CancellationRegistry()
            _SHARED_CANCELLATIONS[resolved] = reg
        return reg


def compress_product_image_b64_sync(
    image_path: Path,
    *,
    max_size: int = PRODUCT_REF_MAX_SIZE,
    quality: int = SAME_CONV_JPEG_QUALITY,
) -> str:
    """Compress a product reference image to base64 JPEG (512px, quality=75)."""
    with Image.open(image_path) as opened:
        rgb = ImageOps.exif_transpose(opened).convert('RGB')
    rgb.thumbnail((max_size, max_size), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    rgb.save(buf, format='JPEG', quality=quality)
    return base64.b64encode(buf.getvalue()).decode('ascii')


def _current_core_runtime() -> Any:
    runtime_mod = importlib.import_module('app.chatgpt_core.runtime')
    runtime = runtime_mod.default_runtime()
    if runtime.config.enabled:
        return runtime
    # The settings UI is authoritative once it has saved a switch. Only an
    # installation with no saved switch may bootstrap from an explicit env
    # override, and both availability() and _resolve_runtime() use this same
    # object rather than independently consulting CoreConfig.from_env().
    settings_mod = importlib.import_module('app.chatgpt_core_settings')
    settings = settings_mod.stored_settings()
    if 'enabled' in settings or not os.environ.get('CHATGPT_CORE_ENABLED'):
        return runtime
    config = settings_mod.build_core_config(settings)
    if not config.enabled:
        return runtime
    runtime = settings_mod.create_runtime(config)
    runtime_mod.set_default_runtime(runtime)
    return runtime


def _account_id(token: str) -> str:
    accounts_mod = importlib.import_module('app.chatgpt_core.accounts')
    return accounts_mod.anonymize_token(token)


def _token_for_account_id(accounts: Any, token_id: str) -> str | None:
    for account in accounts.list_accounts():
        token = str(account.get('access_token') or '')
        if token and _account_id(token) == token_id:
            return token
    return None


def _default_token_provider() -> str | None:
    env_tok = os.environ.get('CHATGPT_ACCESS_TOKEN', '').strip()
    if env_tok:
        return env_tok
    try:
        runtime = _current_core_runtime()
        if not runtime.config.enabled or not runtime.accounts.has_plus_account():
            return None
        candidates = [
            account
            for account in runtime.accounts.list_accounts()
            if str(account.get('type') or '').lower()
            in {'plus', 'pro', 'prolite', 'team', 'business', 'enterprise'}
            and account.get('status') not in {'禁用', '异常'}
        ]
        for account in candidates:
            token = str(account.get('access_token') or '')
            if not token:
                continue
            # An account with zero remaining image quota is not a valid
            # picture_v2 candidate, even when the text pool could select it.
            image_state = runtime.accounts.get_account(token) or account
            if image_state.get('image_quota_unknown'):
                return token
            try:
                if int(image_state.get('quota') or 0) > 0:
                    return token
            except (TypeError, ValueError):
                continue
        return None
    except Exception:
        return None


def _load_chatgpt_core_symbols() -> tuple[
    BackendFactory | None,
    PayloadIterator | None,
    FailureDetector | None,
    Any,
    str,
]:
    """Probe ``app.chatgpt_core`` dynamically without failing module import."""
    try:
        cfg_mod = importlib.import_module('app.chatgpt_core.config')
        backend_mod = importlib.import_module(
            'app.chatgpt_core.openai_backend_api'
        )
        conv_mod = importlib.import_module(
            'app.chatgpt_core.protocol.conversation'
        )
    except ImportError as exc:
        return (
            None,
            None,
            None,
            None,
            f'本地 chatgpt_core 模块未就绪（{exc}），同会话模式不可用',
        )

    core_cfg_cls = getattr(cfg_mod, 'CoreConfig', None)
    backend_cls = getattr(backend_mod, 'OpenAIBackendAPI', None)
    iter_fn = getattr(conv_mod, 'iter_conversation_payloads', None)
    fail_fn = getattr(conv_mod, 'is_explicit_image_generation_failure', None)
    if backend_cls is None or core_cfg_cls is None:
        return (
            None,
            None,
            None,
            None,
            'chatgpt_core 缺少 OpenAIBackendAPI/CoreConfig，同会话不可用',
        )
    core_cfg = _current_core_runtime().config
    return backend_cls, iter_fn, fail_fn, core_cfg, ''


def _default_iter_payloads(raw_stream: Iterable[Any]) -> Iterable[dict[str, Any]]:
    for payload in raw_stream:
        if isinstance(payload, dict):
            yield payload
            continue
        if payload == '[DONE]':
            break
        try:
            data = json.loads(payload)
        except (TypeError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        if any(
            k in data
            for k in (
                'type',
                'file_ids',
                'sediment_ids',
                'tool_invoked',
                'turn_use_case',
                'blocked',
                'text',
                'message_id',
            )
        ):
            yield data
            continue
        v_obj = data.get('v') if isinstance(data.get('v'), dict) else {}
        msg = v_obj.get('message') or data.get('message') or {}
        content = msg.get('content') or {}
        parts = content.get('parts') or []
        text = parts[0] if parts and isinstance(parts[0], str) else ''
        yield {
            'conversation_id': str(data.get('conversation_id') or ''),
            'message_id': str(msg.get('id') or ''),
            'text': text,
        }


def _close_client_session(client: Any) -> None:
    try:
        sess = getattr(client, 'session', None)
        if sess is not None:
            sess.close()
    except Exception:
        pass


def _verify_image_bytes_sync(raw_bytes: bytes) -> bytes:
    if not raw_bytes:
        raise BuyerShowError(
            'generation_failed',
            'ChatGPT 同会话生图下载图片内容为空',
            status_code=502,
        )
    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            img.verify()
        with Image.open(io.BytesIO(raw_bytes)) as img:
            img.load()
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise BuyerShowError(
            'generation_failed',
            f'ChatGPT 返回图片数据损坏或无法识别: {exc}',
            status_code=502,
        ) from exc
    return raw_bytes


class ChatGPTSameConvAdapter:
    """Adapter preserving the OneMix ChatGPT same-conversation contract."""

    def __init__(
        self,
        *,
        backend_factory: BackendFactory | None = None,
        payload_iterator: PayloadIterator | None = None,
        failure_detector: FailureDetector | None = None,
        token_provider: TokenProvider | None = None,
        cancellation: CancellationRegistry | None = None,
    ) -> None:
        self._injected_backend = backend_factory
        self._injected_iter = payload_iterator
        self._injected_failure = failure_detector
        self._token_provider = token_provider or _default_token_provider
        self.cancellation = cancellation or CancellationRegistry()

    def availability(self) -> tuple[bool, str]:
        if self._injected_backend is not None:
            return True, ''
        if importlib.util.find_spec('curl_cffi') is None:
            return (
                False,
                'chatgpt_core 缺少 curl_cffi，ChatGPT Web 同会话不可用',
            )
        backend_cls, _, _, core_cfg, reason = _load_chatgpt_core_symbols()
        if backend_cls is None:
            return False, reason
        if not getattr(core_cfg, 'enabled', False):
            return (
                False,
                'chatgpt_core 外联通道未开启（CHATGPT_CORE_ENABLED 未启用），同会话不可用',
            )
        if not self._token_provider():
            return False, 'chatgpt_core 已就绪，但未配置 Plus Access Token'
        return True, ''

    def _resolve_runtime(
        self,
        preferred_token_id: str = '',
    ) -> tuple[BackendFactory, PayloadIterator, FailureDetector | None, str]:
        if self._injected_backend is not None:
            token = self._token_provider() or 'injected-token'
            if preferred_token_id:
                try:
                    runtime = _current_core_runtime()
                    token = _token_for_account_id(
                        runtime.accounts,
                        preferred_token_id,
                    ) or token
                except Exception:
                    pass
            return (
                self._injected_backend,
                self._injected_iter or _default_iter_payloads,
                self._injected_failure,
                token,
            )
        backend_cls, iter_fn, fail_fn, core_cfg, reason = (
            _load_chatgpt_core_symbols()
        )
        if backend_cls is None:
            raise BuyerShowError(
                'same_conv_unavailable',
                f'{reason}（已禁止静默降级到无会话生图）',
                status_code=503,
            )
        if not getattr(core_cfg, 'enabled', False):
            raise BuyerShowError(
                'same_conv_unavailable',
                'chatgpt_core 外联通道未开启（CHATGPT_CORE_ENABLED 未启用），已禁止静默降级到无会话生图',
                status_code=503,
            )
        token = self._token_provider()
        runtime = None
        try:
            runtime = _current_core_runtime()
            if preferred_token_id:
                token = _token_for_account_id(
                    runtime.accounts,
                    preferred_token_id,
                ) or token
        except Exception:
            pass
        if not token:
            raise BuyerShowError(
                'same_conv_unavailable',
                '未配置 ChatGPT Plus Access Token，同会话模式不可用',
                status_code=400,
            )
        if runtime is not None:
            return (
                runtime.backend,
                iter_fn or _default_iter_payloads,
                fail_fn,
                token,
            )
        return (
            lambda tok: backend_cls(tok, config=core_cfg),
            iter_fn or _default_iter_payloads,
            fail_fn,
            token,
        )

    def _reverse_sync(
        self,
        image_path: Path,
        *,
        stop_checker: Callable[[], bool],
    ) -> dict[str, Any]:
        if stop_checker():
            raise SameConvCancelledError()
        backend_factory, iter_payloads, _, token = self._resolve_runtime()
        img_bytes = image_path.read_bytes()
        suffix = image_path.suffix.lower().lstrip('.')
        mime = (
            f'image/{suffix}'
            if suffix in ('png', 'webp', 'gif')
            else 'image/jpeg'
        )
        messages = [
            {
                'role': 'user',
                'content': [
                    {'type': 'text', 'text': REVERSE_SYSTEM_PROMPT},
                    {'type': 'image', 'data': img_bytes, 'mime': mime},
                ],
            }
        ]
        client = backend_factory(token)
        session = getattr(client, 'session', None)
        self.cancellation.track_session(session)
        full_text = ''
        conversation_id = ''
        message_id = ''
        try:
            raw_stream = client.stream_conversation(
                messages=messages, model='auto'
            )
            for ev in iter_payloads(raw_stream):
                if stop_checker():
                    _close_client_session(client)
                    raise SameConvCancelledError()
                if ev.get('conversation_id'):
                    conversation_id = str(ev['conversation_id'])
                if ev.get('message_id'):
                    message_id = str(ev['message_id'])
                if ev.get('text'):
                    full_text = str(ev['text'])
            if (
                conversation_id
                and not message_id
                and hasattr(client, 'get_current_node')
            ):
                message_id = client.get_current_node(conversation_id) or ''
        finally:
            self.cancellation.track_session(session, unregister=True)
            try:
                client.close()
            except Exception:
                pass

        if not full_text:
            raise BuyerShowError(
                'reverse_failed',
                'ChatGPT 同会话反推未返回有效内容',
                status_code=502,
            )
        if not conversation_id:
            raise BuyerShowError(
                'reverse_failed',
                'ChatGPT 同会话反推未返回 conversation_id，无法续接同会话生图',
                status_code=502,
            )
        parsed = parse_reverse_result(
            full_text,
            conversation_id=conversation_id,
            message_id=message_id,
            reverse_token_id=_account_id(token),
        )
        try:
            runtime = _current_core_runtime()
            runtime.accounts.mark_text_used(token)
        except Exception:
            pass
        return parsed

    def _generate_sync(
        self,
        *,
        product_paths: list[Path],
        prompt: str,
        conversation_id: str,
        parent_message_id: str,
        account_token_id: str = '',
        model: str = SAME_CONV_DEFAULT_MODEL,
        quality: str = SAME_CONV_DEFAULT_QUALITY,
        stop_checker: Callable[[], bool],
    ) -> dict[str, Any]:
        if stop_checker():
            raise SameConvCancelledError()
        if not conversation_id:
            raise BuyerShowError(
                'reverse_failed',
                '视觉反推未返回 ChatGPT conversation_id，无法在同会话框内续接生图',
                status_code=400,
            )
        backend_factory, iter_payloads, fail_detector, token = (
            self._resolve_runtime(preferred_token_id=account_token_id)
        )
        product_b64_list = [
            compress_product_image_b64_sync(p) for p in product_paths
        ]
        client = backend_factory(token)
        session = getattr(client, 'session', None)
        self.cancellation.track_session(session)
        last_ev: dict[str, Any] = {}
        try:
            raw_stream = client.stream_conversation(
                prompt=prompt,
                model=model or SAME_CONV_DEFAULT_MODEL,
                images=product_b64_list,
                system_hints=list(SAME_CONV_SYSTEM_HINTS),
                image_quality=quality or SAME_CONV_DEFAULT_QUALITY,
                conversation_id=conversation_id or None,
                parent_message_id=parent_message_id or None,
            )
            for ev in iter_payloads(raw_stream):
                if stop_checker():
                    _close_client_session(client)
                    raise SameConvCancelledError()
                last_ev = ev
                if ev.get('type') == 'conversation.delta':
                    cur_text = str(
                        ev.get('text') or ev.get('delta') or ''
                    ).strip()
                    if fail_detector and fail_detector(cur_text):
                        raise BuyerShowError(
                            'generation_failed',
                            'ChatGPT 同会话生图返回失败：图片生成失败',
                            status_code=502,
                        )

            out_conv_id = str(
                last_ev.get('conversation_id') or conversation_id or ''
            )
            out_msg_id = str(last_ev.get('message_id') or '')
            if (
                out_conv_id
                and not out_msg_id
                and hasattr(client, 'get_current_node')
            ):
                out_msg_id = client.get_current_node(out_conv_id) or ''

            file_ids = [str(item) for item in (last_ev.get('file_ids') or [])]
            sediment_ids = [
                str(item) for item in (last_ev.get('sediment_ids') or [])
            ]
            message = str(last_ev.get('text') or '').strip()
            is_text_response = (
                last_ev.get('tool_invoked') is False
                or last_ev.get('turn_use_case') == 'text'
            )
            if (
                message
                and not file_ids
                and not sediment_ids
                and (last_ev.get('blocked') or is_text_response)
            ):
                raise BuyerShowError(
                    'generation_failed',
                    f'ChatGPT 同会话未生成图片（返回文本）: {message[:200]}',
                    status_code=502,
                )

            image_urls = client.resolve_conversation_image_urls(
                out_conv_id,
                file_ids,
                sediment_ids,
                stop_checker=stop_checker,
            )
            if not image_urls:
                hint = f' ({message[:160]})' if message else ''
                raise BuyerShowError(
                    'generation_failed',
                    f'ChatGPT 同会话生图未获取到图片下载地址{hint}',
                    status_code=502,
                )
            if stop_checker():
                raise SameConvCancelledError()

            img_list = client.download_image_bytes(image_urls)
            verified_bytes = _verify_image_bytes_sync(
                img_list[0] if img_list else b''
            )
            return {
                'image_bytes': verified_bytes,
                'conversation_id': out_conv_id,
                'message_id': out_msg_id,
            }
        finally:
            self.cancellation.track_session(session, unregister=True)
            try:
                client.close()
            except Exception:
                pass

    async def reverse_in_conversation(
        self, image_path: Path
    ) -> dict[str, Any]:
        """Run Step 1 reverse inference inside a ChatGPT conversation."""
        bound_epoch = self.cancellation.current_epoch()
        return await asyncio.to_thread(
            self._reverse_sync,
            image_path,
            stop_checker=lambda: self.cancellation.is_stopped(bound_epoch),
        )

    async def generate_in_conversation(
        self,
        *,
        product_paths: list[Path],
        prompt: str,
        conversation_id: str,
        parent_message_id: str,
        account_token_id: str = '',
        model: str = SAME_CONV_DEFAULT_MODEL,
        quality: str = SAME_CONV_DEFAULT_QUALITY,
    ) -> dict[str, Any]:
        """Run Step 2 picture_v2 image generation inside the same conversation."""
        bound_epoch = self.cancellation.current_epoch()
        return await asyncio.to_thread(
            self._generate_sync,
            product_paths=product_paths,
            prompt=prompt,
            conversation_id=conversation_id,
            parent_message_id=parent_message_id,
            account_token_id=account_token_id,
            model=model,
            quality=quality,
            stop_checker=lambda: self.cancellation.is_stopped(bound_epoch),
        )
