from __future__ import annotations

from collections.abc import Iterable, Iterator
import time
from typing import Any
import uuid

from fastapi import HTTPException

from ..content_filter import ContentFilter, request_text
from ..relay_routing import (
    relay_chat_completion,
    relay_ready,
    should_use_api_backend,
)
from ..runtime import BridgeRuntime, resolve_runtime
from ..utils.helper import (
    build_chat_image_markdown_content,
    extract_chat_image,
    extract_chat_prompt,
    is_image_chat_request,
    parse_image_count,
)
from ..utils.tokens import count_message_tokens, count_text_tokens
from .chat_tool_stream import (
    completion_chunk,
    stream_text_chat_completion_with_tools,
)
from .conversation import (
    ConversationRequest,
    ImageOutput,
    collect_image_outputs,
    collect_text,
    encode_images,
    normalize_messages,
    stream_image_outputs_with_pool,
    stream_text_deltas,
    text_backend,
)
from .tool_calls import (
    _apply_choice_filter,
    _convert_history_for_tools,
    _required_retry_messages,
    _required_violation,
    _resolve_tool_choice,
    _strip_tool_markup,
    _tool_calls_from_text,
    build_tool_system_prompt,
)


def completion_response(
    model: str,
    content: str,
    created: int | None = None,
    messages: list[dict[str, Any]] | None = None,
    tool_calls: list[dict[str, Any]] | None = None,
    conversation_id: str | None = None,
    parent_message_id: str | None = None,
    account_email: str | None = None,
) -> dict[str, Any]:
    prompt_tokens = count_message_tokens(messages, model) if messages else 0
    completion_tokens = count_text_tokens(content, model) if messages else 0
    message: dict[str, Any] = {
        'role': 'assistant',
        'content': content or None,
    }
    finish_reason = 'stop'
    if tool_calls:
        message['tool_calls'] = tool_calls
        finish_reason = 'tool_calls'
    response: dict[str, Any] = {
        'id': f'chatcmpl-{uuid.uuid4().hex}',
        'object': 'chat.completion',
        'created': created or int(time.time()),
        'model': model,
        'choices': [{
            'index': 0,
            'message': message,
            'finish_reason': finish_reason,
        }],
        'usage': {
            'prompt_tokens': prompt_tokens,
            'completion_tokens': completion_tokens,
            'total_tokens': prompt_tokens + completion_tokens,
        },
    }
    if conversation_id:
        response['_conversation_id'] = conversation_id
        response['conversation_id'] = conversation_id
    if parent_message_id:
        response['_parent_message_id'] = parent_message_id
        response['parent_message_id'] = parent_message_id
    if account_email:
        response['_account_email'] = account_email
        response['account_email'] = account_email
    return response


def stream_text_chat_completion(
    backend: Any,
    messages: list[dict[str, Any]],
    model: str,
    account_email: str | None = None,
    conversation_id: str | None = None,
    parent_message_id: str | None = None,
    **pool_kwargs: Any,
) -> Iterator[dict[str, Any]]:
    completion_id = f'chatcmpl-{uuid.uuid4().hex}'
    created = int(time.time())
    sent_role = False
    request = ConversationRequest(
        model=model,
        messages=messages,
        conversation_id=conversation_id,
        parent_message_id=parent_message_id,
        account_email=account_email,
    )
    for delta_text in stream_text_deltas(
        backend,
        request,
        **pool_kwargs,
    ):
        delta = (
            {'role': 'assistant', 'content': delta_text}
            if not sent_role
            else {'content': delta_text}
        )
        sent_role = True
        yield completion_chunk(
            model,
            delta,
            None,
            completion_id,
            created,
        )
    if not sent_role:
        yield completion_chunk(
            model,
            {'role': 'assistant', 'content': ''},
            None,
            completion_id,
            created,
        )
    yield completion_chunk(model, {}, 'stop', completion_id, created)


def collect_chat_content(chunks: Iterable[dict[str, Any]]) -> str:
    parts = []
    for chunk in chunks:
        choices = chunk.get('choices')
        first = (
            choices[0]
            if isinstance(choices, list)
            and choices
            and isinstance(choices[0], dict)
            else {}
        )
        delta = first.get('delta') if isinstance(first.get('delta'), dict) else {}
        content = str(delta.get('content') or '')
        if content:
            parts.append(content)
    return ''.join(parts)


def chat_messages_from_body(body: dict[str, Any]) -> list[dict[str, Any]]:
    messages = body.get('messages')
    if isinstance(messages, list) and messages:
        return [message for message in messages if isinstance(message, dict)]
    prompt = str(body.get('prompt') or '').strip()
    if prompt:
        return [{'role': 'user', 'content': prompt}]
    raise HTTPException(
        status_code=400,
        detail={'error': 'messages or prompt is required'},
    )


def chat_image_args(
    body: dict[str, Any],
) -> tuple[str, str, int, list[tuple[bytes, str, str]]]:
    model = str(body.get('model') or 'gpt-image-2').strip() or 'gpt-image-2'
    prompt = extract_chat_prompt(body)
    if not prompt:
        raise HTTPException(
            status_code=400,
            detail={'error': 'prompt is required'},
        )
    images = [
        (data, f'image_{index}.png', mime)
        for index, (data, mime) in enumerate(
            extract_chat_image(body),
            start=1,
        )
    ]
    return model, prompt, parse_image_count(body.get('n')), images


def text_chat_parts(
    body: dict[str, Any],
    *,
    runtime: BridgeRuntime | None = None,
) -> tuple[
    str,
    list[dict[str, Any]],
    list[dict[str, Any]] | None,
    dict[str, Any],
]:
    model = str(body.get('model') or 'auto').strip() or 'auto'
    raw_messages = _convert_history_for_tools(chat_messages_from_body(body))
    tools = body.get('tools') if isinstance(body.get('tools'), list) else None
    choice = _resolve_tool_choice(body)
    if tools and choice.get('mode') == 'none':
        tools = None
    tool_system = build_tool_system_prompt(tools, choice) if tools else ''
    if tool_system:
        merged = []
        injected = False
        for message in raw_messages:
            if (
                not injected
                and isinstance(message, dict)
                and message.get('role') == 'system'
            ):
                content = message.get('content')
                if isinstance(content, str):
                    merged.append({
                        'role': 'system',
                        'content': f'{content.strip()}\n\n{tool_system}',
                    })
                else:
                    merged.extend([
                        message,
                        {'role': 'system', 'content': tool_system},
                    ])
                injected = True
            else:
                merged.append(message)
        if not injected:
            merged.insert(0, {'role': 'system', 'content': tool_system})
        raw_messages = merged
    global_prompt = runtime.config.global_system_prompt if runtime else ''
    messages = normalize_messages(
        raw_messages,
        global_system_prompt=global_prompt,
    )
    return model, messages, tools, choice


def image_result_content(result: dict[str, Any]) -> str:
    data = result.get('data')
    if isinstance(data, list) and data:
        return build_chat_image_markdown_content(result)
    return str(result.get('message') or 'Image generation completed.')


def _image_request(
    body: dict[str, Any],
) -> tuple[str, ConversationRequest]:
    model, prompt, count, images = chat_image_args(body)
    request = ConversationRequest(
        prompt=prompt,
        model=model,
        n=count,
        output_size=body.get('output_size') or body.get('resolution'),
        quality=body.get('quality'),
        response_format='b64_json',
        images=encode_images(images) or None,
        account_email=str(body.get('account_email') or '') or None,
    )
    return model, request


def image_chat_response(
    body: dict[str, Any],
    *,
    runtime: BridgeRuntime,
) -> dict[str, Any]:
    model, request = _image_request(body)
    result = collect_image_outputs(stream_image_outputs_with_pool(
        request,
        runtime=runtime,
    ))
    return completion_response(
        model,
        image_result_content(result),
        int(result.get('created') or 0) or None,
    )


def stream_image_chat_completion(
    image_outputs: Iterable[ImageOutput],
    model: str,
) -> Iterator[dict[str, Any]]:
    completion_id = f'chatcmpl-{uuid.uuid4().hex}'
    created = int(time.time())
    sent_role = False
    sent_text = ''
    for output in image_outputs:
        content = ''
        if output.kind == 'progress':
            content = output.text
            sent_text += content
        elif output.kind == 'result':
            content = build_chat_image_markdown_content({'data': output.data})
        elif output.kind == 'message':
            content = (
                output.text[len(sent_text):]
                if output.text.startswith(sent_text)
                else output.text
            )
        if not content:
            continue
        delta = (
            {'role': 'assistant', 'content': content}
            if not sent_role
            else {'content': content}
        )
        sent_role = True
        yield completion_chunk(
            model,
            delta,
            None,
            completion_id,
            created,
        )
    if not sent_role:
        yield completion_chunk(
            model,
            {'role': 'assistant', 'content': ''},
            None,
            completion_id,
            created,
        )
    yield completion_chunk(model, {}, 'stop', completion_id, created)


def image_chat_events(
    body: dict[str, Any],
    *,
    runtime: BridgeRuntime,
) -> Iterator[dict[str, Any]]:
    model, request = _image_request(body)
    outputs = stream_image_outputs_with_pool(request, runtime=runtime)
    yield from stream_image_chat_completion(outputs, model)


def _handle_active(
    body: dict[str, Any],
    runtime: BridgeRuntime,
    *,
    account_id: str | None = None,
) -> dict[str, Any] | Iterator[dict[str, Any]]:
    account_email = str(body.get('account_email') or '').strip() or None
    conv_id = (
        str(
            body.get('conversation_id')
            or body.get('_conversation_id')
            or ''
        ).strip()
        or None
    )
    parent_id = (
        str(
            body.get('parent_message_id')
            or body.get('_parent_message_id')
            or ''
        ).strip()
        or None
    )
    if body.get('stream'):
        if is_image_chat_request(body):
            return image_chat_events(body, runtime=runtime)
        model, messages, tools, choice = text_chat_parts(body, runtime=runtime)
        backend = text_backend(account_email, runtime=runtime)
        if tools:
            return stream_text_chat_completion_with_tools(
                backend,
                messages,
                model,
                tools,
                choice,
                runtime=runtime,
            )
        return stream_text_chat_completion(
            backend,
            messages,
            model,
            account_email=account_email,
            conversation_id=conv_id,
            parent_message_id=parent_id,
            runtime=runtime,
        )
    if is_image_chat_request(body):
        return image_chat_response(body, runtime=runtime)
    model, messages, tools, choice = text_chat_parts(body, runtime=runtime)
    request = ConversationRequest(
        model=model,
        messages=messages,
        conversation_id=conv_id,
        parent_message_id=parent_id,
        account_email=account_email,
        account_id=account_id,
    )
    backend = text_backend(
        account_email,
        account_id=request.account_id,
        runtime=runtime,
    )
    text = collect_text(backend, request, runtime=runtime)
    cid = backend.last_conversation_id or conv_id
    pid = backend.last_parent_message_id or parent_id
    if not tools:
        return completion_response(
            model,
            text,
            messages=messages,
            conversation_id=cid,
            parent_message_id=pid,
            account_email=account_email,
        )
    tool_calls = _apply_choice_filter(_tool_calls_from_text(text), choice)
    if _required_violation(choice, tool_calls):
        retry_messages = normalize_messages(
            _required_retry_messages(messages, text, choice),
            global_system_prompt=runtime.config.global_system_prompt,
        )
        retry_request = ConversationRequest(
            model=model,
            messages=retry_messages,
            conversation_id=cid,
            parent_message_id=pid,
            account_email=account_email,
            account_id=request.account_id,
        )
        retry_text = collect_text(
            backend,
            retry_request,
            runtime=runtime,
        )
        cid = backend.last_conversation_id or cid
        pid = backend.last_parent_message_id or pid
        retry_calls = _apply_choice_filter(
            _tool_calls_from_text(retry_text),
            choice,
        )
        if retry_calls:
            tool_calls = retry_calls
            text = retry_text
    if tool_calls:
        return completion_response(
            model,
            _strip_tool_markup(text),
            messages=messages,
            tool_calls=tool_calls,
            conversation_id=cid,
            parent_message_id=pid,
            account_email=account_email,
        )
    return completion_response(
        model,
        text,
        messages=messages,
        conversation_id=cid,
        parent_message_id=pid,
        account_email=account_email,
    )


def handle(
    body: dict[str, Any],
    *,
    runtime: BridgeRuntime | None = None,
    identity: dict[str, object] | None = None,
    filter_requests: bool = True,
    account_id: str | None = None,
) -> dict[str, Any] | Iterator[dict[str, Any]]:
    active = resolve_runtime(runtime)
    active.config.require_external()
    if filter_requests:
        ContentFilter(active.config).check_request(
            request_text(body.get('prompt'), body.get('messages'))
        )
    model = str(body.get('model') or 'auto')
    if account_id is not None:
        if body.get('stream') or is_image_chat_request(body):
            raise ValueError('A selected pool account requires a text completion.')
        return _handle_active(body, active, account_id=account_id)
    if should_use_api_backend(
        identity or {},
        model,
        relay_ready(active),
    ):
        return relay_chat_completion(body, active)
    return _handle_active(body, active)
