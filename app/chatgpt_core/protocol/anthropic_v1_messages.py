from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
import html
import json
import re
import time
from typing import Any
import uuid

from ..content_filter import ContentFilter, request_text
from ..relay_routing import (
    relay_message,
    relay_ready,
    should_use_api_backend,
)
from ..runtime import BridgeRuntime, resolve_runtime
from ..utils.tokens import count_message_tokens, count_text_tokens
from .conversation import normalize_messages, text_backend
from .openai_v1_chat_complete import (
    collect_chat_content,
    stream_text_chat_completion,
)

XML_TOOL_RULE = (
    'Tool output adapter: when calling tools, output ONLY this XML and no '
    'prose/markdown:\n<tool_calls><tool_call><tool_name>TOOL_NAME</tool_name>'
    '<parameters><PARAM><![CDATA[value]]></PARAM></parameters>'
    '</tool_call></tool_calls>'
)


@dataclass
class MessageRequest:
    backend: Any
    messages: list[dict[str, Any]]
    model: str
    tools: Any = None
    choice: dict[str, Any] | None = None


def _tool_meta(tool: dict[str, object]) -> tuple[str, str, object]:
    function = (
        tool.get('function') if isinstance(tool.get('function'), dict) else {}
    )
    name = str(tool.get('name') or function.get('name') or '').strip()
    description = str(
        tool.get('description') or function.get('description') or ''
    ).strip()
    schema = (
        tool.get('input_schema')
        or tool.get('parameters')
        or function.get('input_schema')
        or function.get('parameters')
        or {}
    )
    return name, description, schema


def _resolve_anthropic_tool_choice(body: dict[str, Any]) -> dict[str, Any]:
    raw = body.get('tool_choice')
    parallel = not bool(body.get('disable_parallel_tool_use') or False)
    if isinstance(raw, dict):
        choice_type = str(raw.get('type') or '').strip()
        if choice_type == 'any':
            return {'mode': 'required', 'forced_name': '', 'parallel': parallel}
        if choice_type == 'tool':
            name = str(raw.get('name') or '').strip()
            if name:
                return {
                    'mode': 'forced',
                    'forced_name': name,
                    'parallel': parallel,
                }
        if choice_type == 'none':
            return {'mode': 'none', 'forced_name': '', 'parallel': parallel}
    return {'mode': 'auto', 'forced_name': '', 'parallel': parallel}


def _apply_choice_filter_anthropic(
    calls: list[tuple[str, dict[str, Any]]],
    choice: dict[str, Any],
) -> list[tuple[str, dict[str, Any]]]:
    mode = choice.get('mode') or 'auto'
    if mode == 'none':
        return []
    if mode == 'forced' and choice.get('forced_name'):
        forced = choice['forced_name']
        calls = [call for call in calls if call[0] == forced]
    if not choice.get('parallel', True) and len(calls) > 1:
        calls = calls[:1]
    return calls


def build_tool_prompt(
    tools: object,
    choice: dict[str, Any] | None = None,
) -> str:
    if not isinstance(tools, list):
        return ''
    blocks = []
    for tool in tools:
        if not isinstance(tool, dict):
            continue
        name, description, schema = _tool_meta(tool)
        if name:
            blocks.append(
                f'Tool: {name}\nDescription: {description}\nParameters: '
                + json.dumps(schema, ensure_ascii=False)
            )
    if not blocks:
        return ''
    extras = []
    mode = (choice or {}).get('mode') or 'auto'
    if mode == 'required':
        extras.append(
            'TOOL CHOICE: ANY — you MUST call exactly one tool. '
            'Plain text answers are NOT allowed.'
        )
    elif mode == 'forced':
        forced = (choice or {}).get('forced_name', '')
        if forced:
            extras.append(
                f"TOOL CHOICE: TOOL — you MUST call the tool '{forced}' "
                'and ONLY this tool.'
            )
    if (choice or {}).get('parallel', True) is False:
        extras.append('Do NOT emit more than one <tool_call>.')
    rules = (
        'Available tools:\n'
        + '\n'.join(blocks)
        + '\n\nTool use rules:\n'
        '- To call tools, output ONLY XML and no prose/markdown:\n'
        '<tool_calls><tool_call><tool_name>TOOL_NAME</tool_name>'
        '<parameters><PARAM><![CDATA[value]]></PARAM></parameters>'
        '</tool_call></tool_calls>\n'
        '- Put parameters under <parameters> using the exact schema names.'
    )
    return rules + (('\n' + '\n'.join(extras)) if extras else '')


def compact_system(system: object) -> object:
    if isinstance(system, str):
        return system
    if isinstance(system, list):
        return [
            {**item, 'text': str(item.get('text') or '')}
            if isinstance(item, dict) and item.get('type') == 'text'
            else item
            for item in system
        ]
    return system


def _has_claude_code_system(system: object) -> bool:
    if isinstance(system, str):
        return 'You are Claude Code' in system
    if isinstance(system, list):
        return any(
            isinstance(item, dict)
            and 'You are Claude Code' in str(item.get('text') or '')
            for item in system
        )
    return False


def merge_system(system: object, extra: str) -> object:
    system = compact_system(system)
    if _has_claude_code_system(system):
        extra = XML_TOOL_RULE
    if not extra:
        return system
    if isinstance(system, str) and system.strip():
        return f'{system.strip()}\n\n{extra}'
    if isinstance(system, list):
        return [*system, {'type': 'text', 'text': extra}]
    return extra


def _preprocess_block(
    block: object,
    text_mapper: Callable[[str], str],
) -> object:
    if not isinstance(block, dict):
        return block
    block_type = str(block.get('type') or '')
    if block_type == 'text':
        return {**block, 'text': text_mapper(str(block.get('text') or ''))}
    if block_type == 'tool_use':
        return {
            'type': 'text',
            'text': (
                '<tool_calls><tool_call><tool_name>'
                f"{block.get('name') or ''}</tool_name><parameters>"
                + json.dumps(block.get('input') or {}, ensure_ascii=False)
                + '</parameters></tool_call></tool_calls>'
            ),
        }
    if block_type == 'tool_result':
        return {
            'type': 'text',
            'text': (
                f"Tool result {block.get('tool_use_id') or ''}: "
                f"{block.get('content') or ''}"
            ),
        }
    return block


def preprocess_messages(
    messages: object,
    text_mapper: Callable[[str], str] | None = None,
) -> object:
    if not isinstance(messages, list):
        return messages
    mapper = text_mapper or (lambda text: text)
    result = []
    for message in messages:
        if not isinstance(message, dict):
            continue
        item = dict(message)
        content = item.get('content')
        if isinstance(content, str):
            item['content'] = mapper(content)
        elif isinstance(content, list):
            item['content'] = [
                _preprocess_block(block, mapper) for block in content
            ]
        result.append(item)
    return result


def preprocess_payload(
    payload: dict[str, object],
    text_mapper: Callable[[str], str] | None = None,
) -> dict[str, object]:
    payload['messages'] = preprocess_messages(
        payload.get('messages'),
        text_mapper,
    )
    choice = _resolve_anthropic_tool_choice(payload)
    tools = payload.get('tools')
    if tools and choice.get('mode') == 'none':
        tools = None
        payload['tools'] = None
    payload['system'] = merge_system(
        payload.get('system'),
        build_tool_prompt(tools, choice),
    )
    payload['__tool_choice__'] = choice
    return payload


def message_request(
    body: dict[str, Any],
    *,
    runtime: BridgeRuntime,
) -> MessageRequest:
    payload = preprocess_payload(dict(body))
    account_email = str(body.get('account_email') or '') or None
    return MessageRequest(
        backend=text_backend(account_email, runtime=runtime),
        messages=normalize_messages(
            payload.get('messages'),
            payload.get('system'),
            global_system_prompt=runtime.config.global_system_prompt,
        ),
        model=str(payload.get('model') or 'auto').strip() or 'auto',
        tools=payload.get('tools'),
        choice=payload.get('__tool_choice__') or {
            'mode': 'auto',
            'forced_name': '',
            'parallel': True,
        },
    )


def message_response(
    model: str,
    text: str,
    input_tokens: int,
    output_tokens: int,
    tools: object = None,
    choice: dict[str, Any] | None = None,
) -> dict[str, object]:
    content, stop_reason = content_blocks(text, tools, choice)
    return {
        'id': f'msg_{uuid.uuid4()}',
        'type': 'message',
        'role': 'assistant',
        'model': model,
        'content': content,
        'stop_reason': stop_reason,
        'stop_sequence': None,
        'usage': {
            'input_tokens': input_tokens,
            'output_tokens': output_tokens,
        },
    }


def strip_tool_markup(text: str) -> str:
    return re.sub(
        r'(?is)<tool_calls\b[^>]*>.*?</tool_calls>|'
        r'<tool_call\b[^>]*>.*?</tool_call>|'
        r'<function_call\b[^>]*>.*?</function_call>|'
        r'<invoke\b[^>]*>.*?</invoke>',
        '',
        text or '',
    ).strip()


def xml_value(text: str, tag: str) -> str:
    match = re.search(rf'(?is)<{tag}\b[^>]*>(.*?)</{tag}>', text)
    if not match:
        return ''
    value = match.group(1).strip()
    cdata = re.fullmatch(r'(?is)<!\[CDATA\[(.*?)]]>', value)
    return html.unescape(cdata.group(1) if cdata else value).strip()


def parse_tool_value(raw: str) -> object:
    value = xml_value(f'<x>{raw}</x>', 'x')
    try:
        return json.loads(value)
    except (json.JSONDecodeError, TypeError):
        return value


def parse_tool_params(raw: str) -> dict[str, object]:
    raw = raw.strip()
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except (json.JSONDecodeError, TypeError):
        return {
            match.group(1): parse_tool_value(match.group(2))
            for match in re.finditer(
                r'(?is)<([\w.-]+)\b[^>]*>(.*?)</\1>',
                raw,
            )
        }


def parse_tool_calls(text: str) -> list[tuple[str, dict[str, object]]]:
    text = re.sub(r'(?is)```.*?```', '', text or '').strip()
    blocks = re.findall(
        r'(?is)<tool_call\b[^>]*>(.*?)</tool_call>|'
        r'<function_call\b[^>]*>(.*?)</function_call>|'
        r'<invoke\b[^>]*>(.*?)</invoke>',
        text,
    )
    result = []
    for match in blocks:
        block = next((part for part in match if part), '')
        name = (
            xml_value(block, 'tool_name')
            or xml_value(block, 'name')
            or xml_value(block, 'function')
        )
        params = (
            xml_value(block, 'parameters')
            or xml_value(block, 'input')
            or xml_value(block, 'arguments')
            or '{}'
        )
        if name:
            result.append((name, parse_tool_params(params)))
    return result


def content_blocks(
    text: str,
    tools: object = None,
    choice: dict[str, Any] | None = None,
) -> tuple[list[dict[str, object]], str]:
    calls = parse_tool_calls(text) if isinstance(tools, list) and tools else []
    if choice:
        calls = _apply_choice_filter_anthropic(calls, choice)
    text = strip_tool_markup(text)
    if calls:
        content = ([{'type': 'text', 'text': text}] if text else []) + [
            {
                'type': 'tool_use',
                'id': f'toolu_{uuid.uuid4()}',
                'name': name,
                'input': args,
            }
            for name, args in calls
        ]
        return content, 'tool_use'
    return [{'type': 'text', 'text': text}], 'end_turn'


def streamable_text(text: str) -> str:
    match = re.search(
        r'(?is)<tool_calls\b|<tool_call\b|<function_call\b|<invoke\b',
        text or '',
    )
    return text[:match.start()].rstrip() if match else text


def _stream_buffered_blocks(
    content: list[dict[str, object]],
    start_index: int = 0,
    chunk_size: int = 32,
) -> Iterator[dict[str, object]]:
    for offset, block in enumerate(content):
        index = start_index + offset
        if block['type'] == 'tool_use':
            arguments = json.dumps(block.get('input') or {}, ensure_ascii=False)
            yield {
                'type': 'content_block_start',
                'index': index,
                'content_block': {
                    'type': 'tool_use',
                    'id': block['id'],
                    'name': block['name'],
                    'input': {},
                },
            }
            for position in range(0, len(arguments), chunk_size):
                yield {
                    'type': 'content_block_delta',
                    'index': index,
                    'delta': {
                        'type': 'input_json_delta',
                        'partial_json': arguments[position:position + chunk_size],
                    },
                }
            yield {'type': 'content_block_stop', 'index': index}
        else:
            yield {
                'type': 'content_block_start',
                'index': index,
                'content_block': {'type': 'text', 'text': ''},
            }
            yield {
                'type': 'content_block_delta',
                'index': index,
                'delta': {
                    'type': 'text_delta',
                    'text': block.get('text') or '',
                },
            }
            yield {'type': 'content_block_stop', 'index': index}


def stream_events(
    chunks: Iterable[dict[str, object]],
    model: str,
    input_tokens: int,
    output_tokens: Callable[[str], int],
    tools: object = None,
    choice: dict[str, Any] | None = None,
) -> Iterator[dict[str, object]]:
    message_id = f'msg_{uuid.uuid4()}'
    created = int(time.time())
    current_text = ''
    streamed_text = ''
    tool_mode = isinstance(tools, list) and bool(tools)
    tool_started = False
    text_open = False
    yield {
        'type': 'message_start',
        'message': {
            'id': message_id,
            'type': 'message',
            'role': 'assistant',
            'model': model,
            'content': [],
            'stop_reason': None,
            'stop_sequence': None,
            'usage': {'input_tokens': input_tokens, 'output_tokens': 0},
        },
    }
    if not tool_mode:
        text_open = True
        yield {
            'type': 'content_block_start',
            'index': 0,
            'content_block': {'type': 'text', 'text': ''},
        }
    for chunk in chunks:
        choice_chunk = (chunk.get('choices') or [{}])[0]
        delta = choice_chunk.get('delta') or {}
        text_delta = delta.get('content', '') if isinstance(delta, dict) else ''
        if text_delta:
            current_text += text_delta
            if not tool_started:
                visible = (
                    streamable_text(current_text) if tool_mode else current_text
                )
                if visible.startswith(streamed_text):
                    text_delta = visible[len(streamed_text):]
                    if text_delta:
                        if not text_open:
                            text_open = True
                            yield {
                                'type': 'content_block_start',
                                'index': 0,
                                'content_block': {'type': 'text', 'text': ''},
                            }
                        streamed_text = visible
                        yield {
                            'type': 'content_block_delta',
                            'index': 0,
                            'delta': {
                                'type': 'text_delta',
                                'text': text_delta,
                            },
                        }
                tool_started = tool_mode and visible != current_text
        if choice_chunk.get('finish_reason'):
            content, stop_reason = content_blocks(
                current_text,
                tools,
                choice,
            )
            if text_open:
                yield {'type': 'content_block_stop', 'index': 0}
            if stop_reason == 'tool_use':
                start_index = 1 if text_open else 0
                if content and content[0]['type'] == 'text':
                    remaining = str(content[0].get('text') or '')[
                        len(streamed_text):
                    ]
                    if remaining and not text_open:
                        yield {
                            'type': 'content_block_start',
                            'index': 0,
                            'content_block': {'type': 'text', 'text': ''},
                        }
                    if remaining:
                        yield {
                            'type': 'content_block_delta',
                            'index': 0,
                            'delta': {
                                'type': 'text_delta',
                                'text': remaining,
                            },
                        }
                    if remaining and not text_open:
                        yield {'type': 'content_block_stop', 'index': 0}
                    start_index = 1
                    content = content[1:]
                yield from _stream_buffered_blocks(content, start_index)
            yield {
                'type': 'message_delta',
                'delta': {
                    'stop_reason': stop_reason,
                    'stop_sequence': None,
                },
                'usage': {'output_tokens': output_tokens(current_text)},
            }
            break
    yield {'type': 'message_stop', 'created': created}


def _handle_active(
    body: dict[str, Any],
    runtime: BridgeRuntime,
) -> dict[str, Any] | Iterator[dict[str, Any]]:
    request = message_request(body, runtime=runtime)
    if body.get('stream'):
        def iterator() -> Iterator[dict[str, Any]]:
            try:
                chunks = stream_text_chat_completion(
                    request.backend,
                    request.messages,
                    request.model,
                    runtime=runtime,
                )
                yield from stream_events(
                    chunks,
                    request.model,
                    count_message_tokens(request.messages, request.model),
                    lambda text: count_text_tokens(text, request.model),
                    request.tools,
                    request.choice,
                )
            finally:
                request.backend.close()
        return iterator()
    try:
        chunks = stream_text_chat_completion(
            request.backend,
            request.messages,
            request.model,
            runtime=runtime,
        )
        text = collect_chat_content(chunks)
        choice = request.choice or {'mode': 'auto'}
        if (
            isinstance(request.tools, list)
            and request.tools
            and choice.get('mode') in {'required', 'forced'}
        ):
            calls = _apply_choice_filter_anthropic(
                parse_tool_calls(text) if text else [],
                choice,
            )
            if not calls:
                forced = choice.get('forced_name', '')
                nudge = (
                    f"You did not call any tool. You MUST call '{forced}' now."
                    if forced
                    else 'You did not call any tool. Call exactly one tool now.'
                )
                retry_messages = [
                    *request.messages,
                    {'role': 'assistant', 'content': text},
                    {'role': 'user', 'content': nudge},
                ]
                retry_chunks = stream_text_chat_completion(
                    request.backend,
                    retry_messages,
                    request.model,
                    runtime=runtime,
                )
                retry_text = collect_chat_content(retry_chunks)
                retry_calls = _apply_choice_filter_anthropic(
                    parse_tool_calls(retry_text) if retry_text else [],
                    choice,
                )
                if retry_calls:
                    text = retry_text
        return message_response(
            request.model,
            text,
            count_message_tokens(request.messages, request.model),
            count_text_tokens(text, request.model),
            request.tools,
            request.choice,
        )
    finally:
        request.backend.close()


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
            request_text(
                body.get('system'),
                body.get('messages'),
                body.get('tools'),
            )
        )
    model = str(body.get('model') or 'auto')
    if should_use_api_backend(
        identity or {},
        model,
        relay_ready(active),
    ):
        return relay_message(body, active)
    return _handle_active(body, active)
