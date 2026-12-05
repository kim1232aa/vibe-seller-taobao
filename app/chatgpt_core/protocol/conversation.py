from __future__ import annotations

import base64
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
import re
import time
from typing import Any

from ..accounts import AccountService
from ..config import CoreConfig
from ..errors import (
    CredentialRequiredError,
    ImageGenerationError,
    InvalidAccessTokenError,
)
from ..openai_backend_api import (
    RISK_CONTROL_MESSAGE,
    RiskControlError,
    is_risk_control_error,
)
from ..runtime import BridgeRuntime, resolve_runtime
from ..services.image_store import ImageStore
from ..utils.helper import IMAGE_MODELS, parse_image_count
from ..utils.tokens import count_message_tokens, count_text_tokens
from .conversation_state import (
    ConversationState,
    add_unique,
    apply_patch_op,
    apply_text_patch,
    assistant_history_messages,
    assistant_history_text,
    assistant_message_text,
    assistant_text,
    conversation_base_event,
    event_assistant_text,
    extract_conversation_ids,
    is_image_tool_event,
    iter_conversation_payloads,
    message_text,
    normalize_messages,
    strip_history,
    update_conversation_state,
)
from .images import (
    build_image_prompt,
    encode_images,
    format_image_result,
    normalize_image_quality,
    prepare_image_bytes,
    save_image_bytes,
)

GPT_SESSION_MODEL_ALIASES = {
    'gpt-5-1': 'gpt-5.1',
    'gpt-5-2': 'gpt-5.2',
    'gpt-5-3': 'gpt-5.3',
    'gpt-5-3-mini': 'gpt-5.3-mini',
    'gpt-5-4': 'gpt-5.4',
    'gpt-5-5': 'gpt-5.5',
}
IMAGE_NO_RESULT_CODE = 'image_generation_no_result'


def normalize_session_model(model: str) -> str:
    value = str(model or '').strip()
    return GPT_SESSION_MODEL_ALIASES.get(value, value)


def is_token_invalid_error(message: str) -> bool:
    text = str(message or '').lower()
    if (
        'token_invalidated' in text
        or 'token_revoked' in text
        or 'token_expired' in text
        or 'token is expired' in text
        or 'authentication token has been invalidated' in text
        or 'invalidated oauth token' in text
    ):
        return True
    return bool(re.search(r'\b(?:status\s*=\s*401|http\s*401)\b', text))


RATE_LIMIT_MARKERS = (
    'rate limit',
    'rate_limit',
    'rate-limit',
    'too many requests',
    'usage_limit',
    'usage limit',
    'limit_reached',
    'too_many_requests',
)


def is_rate_limit_error(error: object) -> bool:
    if getattr(error, 'status_code', None) == 429:
        return True
    text = str(error or '').lower()
    if re.search(r'\b(?:status\s*=\s*429|http\s*429)\b', text):
        return True
    return any(marker in text for marker in RATE_LIMIT_MARKERS)


def extract_retry_after_seconds(error: object) -> float | None:
    pattern = (
        r"""['"]?(?:retry_after|resets_in_seconds)['"]?"""
        r'\s*[:=]\s*(\d+(?:\.\d+)?)'
    )
    match = re.search(pattern, str(error or ''), re.IGNORECASE)
    if not match:
        return None
    try:
        return max(0.0, float(match.group(1)))
    except ValueError:
        return None


def image_stream_error_message(message: str) -> str:
    text = str(message or '')
    lowered = text.lower()
    if is_risk_control_error(text):
        return RISK_CONTROL_MESSAGE
    if is_token_invalid_error(text):
        return (
            'upstream image account token is invalid, removed from pool; '
            'please retry or refresh the account pool'
        )
    if (
        'curl: (35)' in lowered
        or 'tls connect error' in lowered
        or 'openssl_internal' in lowered
    ):
        return 'upstream image connection failed, please retry later'
    return text or 'image generation failed'


def is_explicit_image_generation_failure(value: object) -> bool:
    text = re.sub(r'\s+', ' ', str(value or '')).strip()
    if not text:
        return False
    return bool(
        re.fullmatch(
            r'(?:图片|图像)生成失败(?:[，,:： ]*请(?:稍后)?重试)?[。.!！]?',
            text,
            re.IGNORECASE,
        )
        or re.fullmatch(
            r'image generation failed(?:[,: ]*please try again)?[.!]?',
            text,
            re.IGNORECASE,
        )
    )


@dataclass
class ConversationRequest:
    model: str = 'auto'
    prompt: str = ''
    messages: list[dict[str, Any]] | None = None
    images: list[str] | None = None
    n: int = 1
    size: str | None = None
    output_size: str | None = None
    quality: str | None = None
    response_format: str = 'b64_json'
    base_url: str | None = None
    message_as_error: bool = False
    persist_result: bool = True
    conversation_id: str | None = None
    parent_message_id: str | None = None
    raw_prompt: bool = False
    account_email: str | None = None
    account_id: str | None = None


@dataclass
class ImageOutput:
    kind: str
    model: str
    index: int
    total: int
    created: int = field(default_factory=lambda: int(time.time()))
    text: str = ''
    upstream_event_type: str = ''
    data: list[dict[str, Any]] = field(default_factory=list)
    conversation_id: str = ''
    message_id: str = ''

    def to_chunk(self) -> dict[str, Any]:
        chunk: dict[str, Any] = {
            'object': 'image.generation.chunk',
            'created': self.created,
            'model': self.model,
            'index': self.index,
            'total': self.total,
            'progress_text': self.text,
            'upstream_event_type': self.upstream_event_type,
            'data': [],
        }
        if self.conversation_id:
            chunk['conversation_id'] = self.conversation_id
        if self.message_id:
            chunk['message_id'] = self.message_id
        if self.kind == 'message':
            chunk.update({
                'object': 'image.generation.message',
                'message': self.text,
            })
            chunk.pop('progress_text', None)
            chunk.pop('upstream_event_type', None)
        elif self.kind == 'result':
            chunk.update({
                'object': 'image.generation.result',
                'data': self.data,
            })
            chunk.pop('progress_text', None)
            chunk.pop('upstream_event_type', None)
        return chunk


def conversation_events(
    backend: Any,
    messages: list[dict[str, Any]] | None = None,
    model: str = 'auto',
    prompt: str = '',
    images: list[str] | None = None,
    size: str | None = None,
    quality: str | None = None,
    conversation_id: str | None = None,
    parent_message_id: str | None = None,
    raw_prompt: bool = False,
    config: CoreConfig | None = None,
) -> Iterator[dict[str, Any]]:
    normalized = normalize_messages(
        messages or ([{'role': 'user', 'content': prompt}] if prompt else []),
        global_system_prompt=(config.global_system_prompt if config else ''),
    )
    model = normalize_session_model(model)
    image_model = str(model or '').strip() in IMAGE_MODELS
    history_text = '' if image_model else assistant_history_text(normalized)
    history_messages = [] if image_model else assistant_history_messages(normalized)
    if raw_prompt:
        final_prompt = prompt
    elif image_model:
        final_prompt = build_image_prompt(
            prompt,
            size,
            bool(images),
            quality,
            model,
        )
        if config and config.global_system_prompt:
            final_prompt = f'{config.global_system_prompt}\n\n{final_prompt}'
    else:
        final_prompt = prompt
    payloads = backend.stream_conversation(
        messages=normalized,
        model=model,
        prompt=final_prompt,
        images=images if image_model else None,
        system_hints=['picture_v2'] if image_model else None,
        image_quality=normalize_image_quality(quality) if image_model else None,
        conversation_id=conversation_id,
        parent_message_id=parent_message_id,
    )
    yield from iter_conversation_payloads(
        payloads,
        history_text,
        history_messages,
    )


def text_backend(
    account_email: str | None = None,
    *,
    account_id: str | None = None,
    runtime: BridgeRuntime | None = None,
) -> Any:
    active = resolve_runtime(runtime)
    active.config.require_external()
    token = active.accounts.get_text_access_token(
        account_email=account_email,
        account_id=account_id,
    )
    if account_id is not None and not token:
        raise CredentialRequiredError('选定的 ChatGPT 号池账号当前不可用')
    return active.backend(token)


def _pool_dependencies(
    accounts: AccountService | None,
    backend_factory: Callable[[str], Any] | None,
    runtime: BridgeRuntime | None,
) -> tuple[AccountService, Callable[[str], Any], CoreConfig, ImageStore | None]:
    if accounts is None:
        active = resolve_runtime(runtime)
        active.config.require_external()
        return (
            active.accounts,
            backend_factory or active.backend,
            active.config,
            None,
        )
    config = accounts.config
    if backend_factory is None:
        from ..openai_backend_api import (  # noqa: PLC0415 — import cycle
            OpenAIBackendAPI,
        )

        def backend_factory(token: str) -> Any:
            return OpenAIBackendAPI(
                token,
                config=config,
                accounts=accounts,
            )
    return accounts, backend_factory, config, None


def stream_text_deltas(
    backend: Any,
    request: ConversationRequest,
    *,
    accounts: AccountService | None = None,
    backend_factory: Callable[[str], Any] | None = None,
    runtime: BridgeRuntime | None = None,
) -> Iterator[str]:
    accounts, backend_factory, config, _ = _pool_dependencies(
        accounts,
        backend_factory,
        runtime,
    )
    attempted_tokens: set[str] = set()
    token = getattr(backend, 'access_token', '')
    backend.close()
    emitted = False
    while True:
        if token and token in attempted_tokens:
            raise RuntimeError('no available text account')
        if token:
            attempted_tokens.add(token)
        try:
            with backend_factory(token) as active_backend:
                events = conversation_events(
                    active_backend,
                    messages=request.messages,
                    model=request.model,
                    prompt=request.prompt,
                    conversation_id=request.conversation_id,
                    parent_message_id=request.parent_message_id,
                    config=config,
                )
                for event in events:
                    conversation_id = event.get('conversation_id')
                    if conversation_id:
                        backend.last_conversation_id = conversation_id
                        request.conversation_id = conversation_id
                    raw = event.get('raw')
                    raw_msg = (
                        raw.get('message') or {}
                        if isinstance(raw, dict)
                        else {}
                    )
                    message_id = (
                        event.get('message_id')
                        or (
                            raw_msg.get('id')
                            if isinstance(raw_msg, dict)
                            else None
                        )
                        or (
                            raw.get('message_id')
                            if isinstance(raw, dict)
                            else None
                        )
                    )
                    if message_id:
                        backend.last_parent_message_id = message_id
                        request.parent_message_id = message_id
                    if event.get('type') != 'conversation.delta':
                        continue
                    delta = str(event.get('delta') or '')
                    if delta:
                        emitted = True
                        yield delta
            accounts.mark_text_used(token)
            return
        except Exception as exc:
            if (
                token
                and not emitted
                and (
                    isinstance(exc, InvalidAccessTokenError)
                    or is_token_invalid_error(str(exc))
                )
            ):
                accounts.remove_invalid_token(token, 'text_stream')
                if request.account_id:
                    raise CredentialRequiredError(
                        '选定的 ChatGPT 号池账号已失效，请更新账号或切换后重试'
                    ) from exc
                token = accounts.get_text_access_token(
                    attempted_tokens,
                    account_email=request.account_email,
                )
                if token:
                    continue
            if is_risk_control_error(exc):
                if isinstance(exc, RiskControlError):
                    raise
                raise RiskControlError(str(exc)[:160]) from exc
            raise


def collect_text(
    backend: Any,
    request: ConversationRequest,
    **kwargs: Any,
) -> str:
    return ''.join(stream_text_deltas(backend, request, **kwargs))


def stream_image_outputs(
    backend: Any,
    request: ConversationRequest,
    index: int = 1,
    total: int = 1,
    *,
    config: CoreConfig | None = None,
    image_store: ImageStore | None = None,
) -> Iterator[ImageOutput]:
    last: dict[str, Any] = {}
    events = conversation_events(
        backend,
        prompt=request.prompt,
        model=request.model,
        images=request.images or [],
        size=request.size,
        quality=request.quality,
        conversation_id=request.conversation_id,
        parent_message_id=request.parent_message_id,
        raw_prompt=request.raw_prompt,
        config=config,
    )
    for event in events:
        last = event
        if event.get('type') == 'conversation.delta':
            current_text = str(event.get('text') or event.get('delta') or '')
            if is_explicit_image_generation_failure(current_text.strip()):
                yield ImageOutput(
                    kind='message',
                    model=request.model,
                    index=index,
                    total=total,
                    text='图片生成失败',
                    conversation_id=str(event.get('conversation_id') or ''),
                    message_id=str(event.get('message_id') or ''),
                )
                return
            yield ImageOutput(
                kind='progress',
                model=request.model,
                index=index,
                total=total,
                text=str(event.get('delta') or ''),
                upstream_event_type='conversation.delta',
                conversation_id=str(event.get('conversation_id') or ''),
                message_id=str(event.get('message_id') or ''),
            )
            continue
        if event.get('type') == 'conversation.event':
            raw = event.get('raw')
            raw_type = (
                str(raw.get('type') or '') if isinstance(raw, dict) else ''
            )
            yield ImageOutput(
                kind='progress',
                model=request.model,
                index=index,
                total=total,
                upstream_event_type=raw_type,
                conversation_id=str(event.get('conversation_id') or ''),
                message_id=str(event.get('message_id') or ''),
            )
    conversation_id = str(
        last.get('conversation_id') or request.conversation_id or ''
    )
    message_id = str(last.get('message_id') or '')
    if conversation_id and not message_id:
        try:
            message_id = backend.get_current_node(conversation_id) or ''
        except Exception:
            pass
    file_ids = [str(item) for item in last.get('file_ids') or []]
    sediment_ids = [str(item) for item in last.get('sediment_ids') or []]
    message = str(last.get('text') or '').strip()
    is_text_response = (
        last.get('tool_invoked') is False
        or last.get('turn_use_case') == 'text'
    )
    if (
        message
        and not file_ids
        and not sediment_ids
        and (last.get('blocked') or is_text_response)
    ):
        yield ImageOutput(
            kind='message',
            model=request.model,
            index=index,
            total=total,
            text=message,
            conversation_id=conversation_id,
            message_id=message_id,
        )
        return
    image_urls = backend.resolve_conversation_image_urls(
        conversation_id,
        file_ids,
        sediment_ids,
    )
    if image_urls:
        image_items = [
            {'b64_json': base64.b64encode(data).decode('ascii')}
            for data in backend.download_image_bytes(image_urls)
        ]
        data = format_image_result(
            image_items,
            request.prompt,
            request.response_format,
            request.base_url,
            int(time.time()),
            output_size=request.output_size,
            size=request.size,
            persist_result=request.persist_result,
            image_store=image_store,
        )['data']
        if data:
            yield ImageOutput(
                kind='result',
                model=request.model,
                index=index,
                total=total,
                data=data,
                conversation_id=conversation_id,
                message_id=message_id,
            )
        return
    if message:
        yield ImageOutput(
            kind='message',
            model=request.model,
            index=index,
            total=total,
            text=message,
            conversation_id=conversation_id,
            message_id=message_id,
        )


def stream_image_outputs_with_pool(
    request: ConversationRequest,
    *,
    accounts: AccountService | None = None,
    backend_factory: Callable[[str], Any] | None = None,
    image_store: ImageStore | None = None,
    runtime: BridgeRuntime | None = None,
) -> Iterator[ImageOutput]:
    if str(request.model or '').strip() not in IMAGE_MODELS:
        raise ImageGenerationError(
            'unsupported image model,supported models: '
            + ', '.join(sorted(IMAGE_MODELS))
        )
    request.n = parse_image_count(request.n)
    accounts, backend_factory, config, default_store = _pool_dependencies(
        accounts,
        backend_factory,
        runtime,
    )
    image_store = image_store or default_store
    if image_store is None and request.persist_result and (
        runtime is not None or accounts is None
    ):
        image_store = resolve_runtime(runtime).image_store()
    max_attempts = max(0, int(config.image_max_retries)) + 1
    emitted = False
    emitted_result = False
    last_error = ''
    for index in range(1, request.n + 1):
        attempted_tokens: set[str] = set()
        text_response_retries = 0
        for attempt in range(max_attempts):
            try:
                token = accounts.get_local_image_access_token(
                    attempted_tokens,
                    account_email=request.account_email,
                    wait=True,
                )
            except RuntimeError as exc:
                if emitted_result:
                    return
                if last_error:
                    raise ImageGenerationError(
                        image_stream_error_message(last_error)
                    ) from exc
                if emitted:
                    return
                raise ImageGenerationError(
                    str(exc) or 'image generation failed'
                ) from exc
            attempted_tokens.add(token)
            returned_message = False
            returned_result = False
            slot_released = False
            try:
                with backend_factory(token) as backend:
                    outputs = stream_image_outputs(
                        backend,
                        request,
                        index,
                        request.n,
                        config=config,
                        image_store=image_store,
                    )
                    for output in outputs:
                        if output.kind == 'message' and request.message_as_error:
                            text = output.text or (
                                'Upstream returned text instead of an image.'
                            )
                            raise ImageGenerationError(
                                f'上游返回了文字回复，未生成图片：{text}',
                                status_code=400,
                                error_type='invalid_request_error',
                                code=IMAGE_NO_RESULT_CODE,
                            )
                        emitted = True
                        emitted_result |= output.kind == 'result'
                        returned_message = output.kind == 'message'
                        returned_result |= output.kind == 'result'
                        yield output
                if returned_message:
                    slot_released = True
                    accounts.mark_image_result(token, False)
                    return
                if not returned_result:
                    slot_released = True
                    accounts.mark_image_result(token, False)
                    last_error = 'upstream returned no image result'
                    continue
                slot_released = True
                accounts.mark_image_result(token, True)
                break
            except ImageGenerationError as exc:
                slot_released = True
                if is_risk_control_error(exc):
                    accounts.mark_image_result(token, False)
                    if isinstance(exc, RiskControlError):
                        raise
                    raise RiskControlError(str(exc)[:160]) from exc
                if is_rate_limit_error(exc):
                    accounts.mark_image_failure(
                        token,
                        retry_after=extract_retry_after_seconds(exc),
                    )
                    last_error = str(exc)
                    continue
                accounts.mark_image_result(token, False)
                last_error = str(exc)
                if (
                    isinstance(exc, InvalidAccessTokenError)
                    or is_token_invalid_error(last_error)
                ):
                    accounts.remove_invalid_token(token, 'image_stream')
                    continue
                if exc.code == IMAGE_NO_RESULT_CODE:
                    text_response_retries += 1
                    if (
                        text_response_retries <= config.text_response_retries
                        and attempt + 1 < max_attempts
                    ):
                        continue
                    raise
                if exc.status_code < 500 and exc.code != 'upstream_error':
                    raise
                continue
            except Exception as exc:
                slot_released = True
                last_error = str(exc)
                if is_risk_control_error(exc):
                    accounts.mark_image_result(token, False)
                    raise RiskControlError(str(exc)[:160]) from exc
                if (
                    isinstance(exc, InvalidAccessTokenError)
                    or is_token_invalid_error(last_error)
                ):
                    accounts.mark_image_result(token, False)
                    accounts.remove_invalid_token(token, 'image_stream')
                    continue
                if is_rate_limit_error(exc):
                    accounts.mark_image_failure(
                        token,
                        retry_after=extract_retry_after_seconds(exc),
                    )
                    continue
                accounts.mark_image_result(token, False)
                continue
            finally:
                if not slot_released:
                    # The consumer closed this generator before the stream
                    # finished; without this the per-account image slot stays
                    # occupied forever and the pool drains to "no slot".
                    accounts.release_image_slot(token)
        else:
            if emitted_result:
                return
            if last_error:
                raise ImageGenerationError(
                    image_stream_error_message(last_error)
                )
            if emitted:
                return
            raise ImageGenerationError('image generation failed')
    if not emitted:
        raise ImageGenerationError(image_stream_error_message(last_error))


def stream_image_chunks(
    outputs: Iterable[ImageOutput],
) -> Iterator[dict[str, Any]]:
    for output in outputs:
        yield output.to_chunk()


def collect_image_outputs(outputs: Iterable[ImageOutput]) -> dict[str, Any]:
    created = None
    data: list[dict[str, Any]] = []
    message = ''
    progress_parts: list[str] = []
    conversation_id = ''
    message_id = ''
    for output in outputs:
        created = created or output.created
        conversation_id = output.conversation_id or conversation_id
        message_id = output.message_id or message_id
        if output.kind == 'progress' and output.text:
            progress_parts.append(output.text)
        elif output.kind == 'message':
            message = output.text
        elif output.kind == 'result':
            data.extend(output.data)
    result: dict[str, Any] = {
        'created': created or int(time.time()),
        'data': data,
        'conversation_id': conversation_id,
        'message_id': message_id,
    }
    if not data:
        text = message or ''.join(progress_parts).strip()
        if text:
            result['message'] = text
    return result


__all__ = [
    'ConversationRequest',
    'ConversationState',
    'ImageGenerationError',
    'ImageOutput',
    'add_unique',
    'apply_patch_op',
    'apply_text_patch',
    'assistant_message_text',
    'assistant_text',
    'build_image_prompt',
    'collect_image_outputs',
    'collect_text',
    'conversation_base_event',
    'conversation_events',
    'count_message_tokens',
    'count_text_tokens',
    'encode_images',
    'event_assistant_text',
    'extract_conversation_ids',
    'format_image_result',
    'is_image_tool_event',
    'iter_conversation_payloads',
    'message_text',
    'normalize_messages',
    'prepare_image_bytes',
    'save_image_bytes',
    'stream_image_chunks',
    'stream_image_outputs',
    'stream_image_outputs_with_pool',
    'stream_text_deltas',
    'strip_history',
    'text_backend',
    'update_conversation_state',
]
