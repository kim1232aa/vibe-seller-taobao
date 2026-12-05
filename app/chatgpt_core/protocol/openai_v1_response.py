from __future__ import annotations

import base64
from collections.abc import Iterable, Iterator
import json
import time
from typing import Any
import uuid

from fastapi import HTTPException

from ..content_filter import ContentFilter, request_text
from ..relay_routing import (
    relay_ready,
    relay_response,
    should_use_api_backend,
)
from ..runtime import BridgeRuntime, resolve_runtime
from ..utils.helper import (
    extract_image_from_message_content,
    extract_response_prompt,
    has_response_image_generation_tool,
)
from .conversation import (
    ConversationRequest,
    ImageOutput,
    encode_images,
    stream_image_outputs_with_pool,
    text_backend,
)
from .response_stream import (
    response_completed,
    response_created,
    stream_text_response,
    text_output_item,
)
from .tool_calls import build_tool_system_prompt


def is_text_response_request(body: dict[str, Any]) -> bool:
    return not has_response_image_generation_tool(body)


def _function_tools(body: dict[str, Any]) -> list[dict[str, Any]]:
    tools = body.get('tools')
    if not isinstance(tools, list):
        return []
    return [
        tool for tool in tools
        if isinstance(tool, dict)
        and str(tool.get('type') or '') == 'function'
        and str(tool.get('name') or '').strip()
    ]


def _resolve_response_tool_choice(body: dict[str, Any]) -> dict[str, Any]:
    raw = body.get('tool_choice')
    parallel = body.get('parallel_tool_calls')
    parallel_bool = True if parallel is None else bool(parallel)
    if raw == 'required':
        return {'mode': 'required', 'forced_name': '', 'parallel': parallel_bool}
    if raw == 'none':
        return {'mode': 'none', 'forced_name': '', 'parallel': parallel_bool}
    if isinstance(raw, dict) and raw.get('type') == 'function':
        name = str(raw.get('name') or '').strip()
        if name:
            return {
                'mode': 'forced',
                'forced_name': name,
                'parallel': parallel_bool,
            }
    return {'mode': 'auto', 'forced_name': '', 'parallel': parallel_bool}


def _build_response_tool_system(
    tools: list[dict[str, Any]],
    choice: dict[str, Any] | None = None,
) -> str:
    chat_tools = [
        {
            'type': 'function',
            'function': {
                'name': str(tool.get('name') or '').strip(),
                'description': str(tool.get('description') or '').strip(),
                'parameters': tool.get('parameters') or {},
            },
        }
        for tool in tools
    ]
    return build_tool_system_prompt(chat_tools, choice)


def extract_response_image(
    input_value: object,
) -> tuple[bytes, str] | None:
    if isinstance(input_value, dict):
        images = extract_image_from_message_content(input_value.get('content'))
        return images[0] if images else None
    if not isinstance(input_value, list):
        return None
    for item in reversed(input_value):
        if not isinstance(item, dict):
            continue
        if str(item.get('type') or '') == 'input_image':
            image_url = str(item.get('image_url') or '')
            if image_url.startswith('data:'):
                header, _, data = image_url.partition(',')
                mime = header.split(';')[0].removeprefix('data:')
                return base64.b64decode(data), mime or 'image/png'
        images = extract_image_from_message_content(item.get('content'))
        if images:
            return images[0]
    return None


def _is_response_tool_item(item: object) -> bool:
    return (
        isinstance(item, dict)
        and str(item.get('type') or '')
        in {'function_call', 'function_call_output'}
    )


def _response_tool_messages(items: list[Any]) -> list[dict[str, Any]]:
    messages = []
    for item in items:
        if not isinstance(item, dict):
            continue
        item_type = str(item.get('type') or '')
        if item_type == 'function_call':
            name = str(item.get('name') or '').strip()
            arguments = item.get('arguments')
            if not isinstance(arguments, str):
                arguments = json.dumps(arguments or {}, ensure_ascii=False)
            messages.append({
                'role': 'assistant',
                'content': (
                    '<tool_calls><tool_call><tool_name>'
                    f'{name}</tool_name><parameters>{arguments}'
                    '</parameters></tool_call></tool_calls>'
                ),
            })
        elif item_type == 'function_call_output':
            call_id = str(item.get('call_id') or item.get('id') or '')
            output = item.get('output')
            if not isinstance(output, str):
                output = (
                    json.dumps(output, ensure_ascii=False)
                    if output is not None
                    else ''
                )
            messages.append({
                'role': 'user',
                'content': f'Tool result {call_id}: {output}'.strip(),
            })
    return messages


def messages_from_input(
    input_value: object,
    instructions: object = None,
    tool_system: str = '',
) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = []
    system_text = str(instructions or '').strip()
    if system_text and tool_system:
        system_text = f'{system_text}\n\n{tool_system}'
    elif tool_system:
        system_text = tool_system
    if system_text:
        messages.append({'role': 'system', 'content': system_text})
    if isinstance(input_value, str):
        if input_value.strip():
            messages.append({'role': 'user', 'content': input_value.strip()})
        return messages
    if isinstance(input_value, dict):
        messages.append({
            'role': str(input_value.get('role') or 'user'),
            'content': (
                extract_response_prompt([input_value])
                or input_value.get('content')
                or ''
            ),
        })
        return messages
    if not isinstance(input_value, list):
        return messages
    if input_value and all(
        isinstance(item, dict)
        and item.get('type') in {'input_text', 'input_image'}
        for item in input_value
    ):
        text = extract_response_prompt(input_value)
        if text:
            messages.append({'role': 'user', 'content': text})
        return messages
    for item in input_value:
        if not isinstance(item, dict):
            continue
        if _is_response_tool_item(item):
            messages.extend(_response_tool_messages([item]))
            continue
        messages.append({
            'role': str(item.get('role') or 'user'),
            'content': (
                extract_response_prompt([item])
                or item.get('content')
                or ''
            ),
        })
    return messages


def image_output_items(
    prompt: str,
    data: list[dict[str, Any]],
    item_id: str | None = None,
) -> list[dict[str, Any]]:
    output = []
    for item in data:
        encoded = str(item.get('b64_json') or '').strip()
        if encoded:
            output.append({
                'id': item_id or f'ig_{len(output) + 1}',
                'type': 'image_generation_call',
                'status': 'completed',
                'result': encoded,
                'revised_prompt': str(
                    item.get('revised_prompt') or prompt
                ).strip() or prompt,
            })
    return output


def stream_image_response(
    image_outputs: Iterable[ImageOutput],
    prompt: str,
    model: str,
) -> Iterator[dict[str, Any]]:
    response_id = f'resp_{uuid.uuid4().hex}'
    created = int(time.time())
    yield response_created(response_id, model, created)
    for output in image_outputs:
        if output.kind == 'message':
            item = text_output_item(output.text)
            yield {
                'type': 'response.output_text.delta',
                'item_id': item['id'],
                'output_index': 0,
                'content_index': 0,
                'delta': output.text,
            }
            yield {
                'type': 'response.output_text.done',
                'item_id': item['id'],
                'output_index': 0,
                'content_index': 0,
                'text': output.text,
            }
            yield {
                'type': 'response.output_item.done',
                'output_index': 0,
                'item': item,
            }
            yield response_completed(response_id, model, created, [item])
            return
        if output.kind != 'result':
            continue
        items = image_output_items(prompt, output.data)
        if items:
            item = items[0]
            yield {
                'type': 'response.output_item.done',
                'output_index': 0,
                'item': item,
            }
            yield response_completed(response_id, model, created, [item])
            return
    raise RuntimeError('image generation failed')


def collect_response(events: Iterable[dict[str, Any]]) -> dict[str, Any]:
    completed = {}
    for event in events:
        if event.get('type') == 'response.completed':
            response = event.get('response')
            completed = response if isinstance(response, dict) else {}
    if not completed:
        raise RuntimeError('response generation failed')
    return completed


def response_events(
    body: dict[str, Any],
    *,
    runtime: BridgeRuntime,
) -> Iterator[dict[str, Any]]:
    if is_text_response_request(body):
        function_tools = _function_tools(body)
        choice = (
            _resolve_response_tool_choice(body)
            if function_tools
            else {'mode': 'auto', 'forced_name': '', 'parallel': True}
        )
        if function_tools and choice.get('mode') == 'none':
            function_tools = []
        tool_system = (
            _build_response_tool_system(function_tools, choice)
            if function_tools
            else ''
        )
        messages = messages_from_input(
            body.get('input'),
            body.get('instructions'),
            tool_system,
        )
        account_email = str(body.get('account_email') or '') or None
        backend = text_backend(account_email, runtime=runtime)
        yield from stream_text_response(
            backend,
            body,
            messages=messages,
            function_tools=function_tools,
            choice=choice,
            runtime=runtime,
        )
        return
    prompt = extract_response_prompt(body.get('input'))
    if not prompt:
        raise HTTPException(
            status_code=400,
            detail={'error': 'input text is required'},
        )
    model = str(body.get('model') or 'gpt-image-2').strip() or 'gpt-image-2'
    image_info = extract_response_image(body.get('input'))
    images = None
    if image_info:
        image_data, mime_type = image_info
        images = encode_images([(image_data, 'image.png', mime_type)])
    outputs = stream_image_outputs_with_pool(
        ConversationRequest(
            prompt=prompt,
            model=model,
            size=None if images else '1:1',
            output_size=body.get('output_size') or body.get('resolution'),
            quality=body.get('quality'),
            response_format='b64_json',
            images=images,
            account_email=str(body.get('account_email') or '') or None,
        ),
        runtime=runtime,
    )
    yield from stream_image_response(outputs, prompt, model)


def _retry_response_if_needed(
    body: dict[str, Any],
    response: dict[str, Any],
    runtime: BridgeRuntime,
) -> dict[str, Any]:
    function_tools = _function_tools(body)
    if not function_tools:
        return response
    choice = _resolve_response_tool_choice(body)
    if choice.get('mode') not in {'required', 'forced'}:
        return response
    output = response.get('output') or []
    calls = [
        item for item in output
        if isinstance(item, dict) and item.get('type') == 'function_call'
    ]
    if choice.get('mode') == 'forced':
        forced = choice.get('forced_name')
        calls = [item for item in calls if item.get('name') == forced]
    if calls:
        response['output'] = [
            item for item in output
            if not isinstance(item, dict)
            or item.get('type') != 'function_call'
            or choice.get('mode') != 'forced'
            or item.get('name') == choice.get('forced_name')
        ]
        return response
    retry_body = dict(body)
    original_input = body.get('input')
    if isinstance(original_input, list):
        retry_input = list(original_input)
    elif original_input:
        retry_input = [original_input]
    else:
        retry_input = []
    forced = choice.get('forced_name', '')
    nudge = (
        f"You did not call any tool. You MUST call the tool '{forced}' now."
        if forced
        else 'You did not call any tool. You MUST call exactly one tool now.'
    )
    retry_input.append({'role': 'user', 'content': nudge})
    retry_body['input'] = retry_input
    retry_response = collect_response(response_events(
        retry_body,
        runtime=runtime,
    ))
    retry_output = retry_response.get('output') or []
    if any(
        isinstance(item, dict) and item.get('type') == 'function_call'
        for item in retry_output
    ):
        return retry_response
    return response


def _handle_active(
    body: dict[str, Any],
    runtime: BridgeRuntime,
) -> dict[str, Any] | Iterator[dict[str, Any]]:
    events = response_events(body, runtime=runtime)
    if body.get('stream'):
        return events
    response = collect_response(events)
    return _retry_response_if_needed(body, response, runtime)


def handle(
    body: dict[str, Any],
    *,
    runtime: BridgeRuntime | None = None,
    identity: dict[str, object] | None = None,
    filter_requests: bool = True,
) -> dict[str, Any] | Iterator[dict[str, Any]]:
    active = resolve_runtime(runtime)
    active.config.require_external()
    if filter_requests:
        ContentFilter(active.config).check_request(
            request_text(body.get('input'), body.get('instructions'))
        )
    model = str(body.get('model') or 'auto')
    if should_use_api_backend(
        identity or {},
        model,
        relay_ready(active),
    ):
        return relay_response(body, active)
    return _handle_active(body, active)
