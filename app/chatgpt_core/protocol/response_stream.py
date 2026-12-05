from __future__ import annotations

from collections.abc import Iterator
import json
import time
from typing import Any
import uuid

from ..runtime import BridgeRuntime
from .conversation import ConversationRequest, stream_text_deltas
from .tool_calls import (
    _apply_choice_filter,
    _args_semantically_equal,
    _parse_tool_params,
    _safe_text_emit,
    _scan_partial_tool_calls,
    _streamable_text,
    _strip_tool_markup,
    _tool_calls_from_text,
)


def text_output_item(
    text: str,
    item_id: str | None = None,
    status: str = 'completed',
) -> dict[str, Any]:
    return {
        'id': item_id or f'msg_{uuid.uuid4().hex}',
        'type': 'message',
        'status': status,
        'role': 'assistant',
        'content': [{
            'type': 'output_text',
            'text': text,
            'annotations': [],
        }],
    }


def response_created(
    response_id: str,
    model: str,
    created: int,
) -> dict[str, Any]:
    return {
        'type': 'response.created',
        'response': {
            'id': response_id,
            'object': 'response',
            'created_at': created,
            'status': 'in_progress',
            'error': None,
            'incomplete_details': None,
            'model': model,
            'output': [],
            'parallel_tool_calls': False,
        },
    }


def response_completed(
    response_id: str,
    model: str,
    created: int,
    output: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        'type': 'response.completed',
        'response': {
            'id': response_id,
            'object': 'response',
            'created_at': created,
            'status': 'completed',
            'error': None,
            'incomplete_details': None,
            'model': model,
            'output': output,
            'parallel_tool_calls': False,
        },
    }


def function_call_item(
    name: str,
    arguments: str = '',
    item_id: str | None = None,
    call_id: str | None = None,
    status: str = 'in_progress',
) -> dict[str, Any]:
    return {
        'id': item_id or f'fc_{uuid.uuid4().hex}',
        'type': 'function_call',
        'status': status,
        'name': name,
        'arguments': arguments,
        'call_id': call_id or f'call_{uuid.uuid4().hex[:24]}',
    }


def stream_text_response(
    backend: Any,
    body: dict[str, Any],
    *,
    messages: list[dict[str, Any]],
    function_tools: list[dict[str, Any]],
    choice: dict[str, Any],
    runtime: BridgeRuntime,
) -> Iterator[dict[str, Any]]:
    model = str(body.get('model') or 'auto').strip() or 'auto'
    response_id = f'resp_{uuid.uuid4().hex}'
    item_id = f'msg_{uuid.uuid4().hex}'
    created = int(time.time())
    full_text = ''
    streamed_visible = ''
    text_item_added = False
    output_items: list[dict[str, Any]] = []
    tool_started = False
    call_states: list[dict[str, Any]] = []
    yield response_created(response_id, model, created)

    def emit_text_delta(delta_text: str) -> Iterator[dict[str, Any]]:
        nonlocal text_item_added, streamed_visible
        if not delta_text:
            return
        if not text_item_added:
            text_item_added = True
            yield {
                'type': 'response.output_item.added',
                'output_index': 0,
                'item': text_output_item('', item_id, 'in_progress'),
            }
        streamed_visible += delta_text
        yield {
            'type': 'response.output_text.delta',
            'item_id': item_id,
            'output_index': 0,
            'content_index': 0,
            'delta': delta_text,
        }

    def emit_tool_progress(
        partials: list[dict[str, Any]],
    ) -> Iterator[dict[str, Any]]:
        if not choice.get('parallel', True):
            partials = partials[:1]
        if choice.get('mode') == 'forced' and choice.get('forced_name'):
            forced = choice['forced_name']
            partials = [
                partial for partial in partials
                if (partial['name'] or '') in ('', forced)
            ]
        for index, partial in enumerate(partials):
            output_index = index + (1 if text_item_added else 0)
            if index >= len(call_states):
                call_states.append({
                    'item_id': f'fc_{uuid.uuid4().hex}',
                    'call_id': f'call_{uuid.uuid4().hex[:24]}',
                    'name': '',
                    'added': False,
                    'mode': 'unknown',
                    'emitted_args': '',
                    'done': False,
                })
            state = call_states[index]
            if not state['added'] and partial['name']:
                state['name'] = partial['name']
                state['added'] = True
                yield {
                    'type': 'response.output_item.added',
                    'output_index': output_index,
                    'item': function_call_item(
                        state['name'],
                        '',
                        state['item_id'],
                        state['call_id'],
                    ),
                }
            if not state['added']:
                continue
            args_text = partial['args_text']
            if state['mode'] == 'unknown' and args_text:
                head = args_text.lstrip()
                if head.startswith(('{', '[')):
                    state['mode'] = 'json'
                elif head.startswith('<'):
                    state['mode'] = 'xml'
            if state['mode'] == 'json':
                pending = args_text[:-1] if args_text.endswith('\\') else args_text
                if pending.startswith(state['emitted_args']):
                    difference = pending[len(state['emitted_args']):]
                    if difference:
                        state['emitted_args'] = pending
                        yield {
                            'type': 'response.function_call_arguments.delta',
                            'item_id': state['item_id'],
                            'output_index': output_index,
                            'delta': difference,
                        }
            elif (
                state['mode'] == 'xml'
                and partial['args_complete']
                and not state['emitted_args']
            ):
                canonical = json.dumps(
                    _parse_tool_params(args_text),
                    ensure_ascii=False,
                )
                state['emitted_args'] = canonical
                yield {
                    'type': 'response.function_call_arguments.delta',
                    'item_id': state['item_id'],
                    'output_index': output_index,
                    'delta': canonical,
                }

    request = ConversationRequest(model=model, messages=messages)
    deltas = stream_text_deltas(backend, request, runtime=runtime)
    for delta in deltas:
        full_text += delta
        if not tool_started:
            visible = _streamable_text(full_text)
            if visible != full_text:
                tool_started = True
            visible = _safe_text_emit(visible)
            if visible.startswith(streamed_visible):
                difference = visible[len(streamed_visible):]
                if difference:
                    yield from emit_text_delta(difference)
        if tool_started and function_tools:
            yield from emit_tool_progress(_scan_partial_tool_calls(full_text))

    if not tool_started:
        if not text_item_added:
            text_item_added = True
            yield {
                'type': 'response.output_item.added',
                'output_index': 0,
                'item': text_output_item('', item_id, 'in_progress'),
            }
        tail = full_text[len(streamed_visible):]
        if tail:
            yield {
                'type': 'response.output_text.delta',
                'item_id': item_id,
                'output_index': 0,
                'content_index': 0,
                'delta': tail,
            }
        yield {
            'type': 'response.output_text.done',
            'item_id': item_id,
            'output_index': 0,
            'content_index': 0,
            'text': full_text,
        }
        item = text_output_item(full_text, item_id)
        output_items.append(item)
        yield {
            'type': 'response.output_item.done',
            'output_index': 0,
            'item': item,
        }
        yield response_completed(response_id, model, created, output_items)
        return

    if text_item_added:
        visible_final = _strip_tool_markup(full_text)
        if visible_final.startswith(streamed_visible):
            tail = visible_final[len(streamed_visible):]
            if tail:
                yield {
                    'type': 'response.output_text.delta',
                    'item_id': item_id,
                    'output_index': 0,
                    'content_index': 0,
                    'delta': tail,
                }
                streamed_visible = visible_final
        yield {
            'type': 'response.output_text.done',
            'item_id': item_id,
            'output_index': 0,
            'content_index': 0,
            'text': streamed_visible,
        }
        text_item = text_output_item(streamed_visible, item_id)
        output_items.append(text_item)
        yield {
            'type': 'response.output_item.done',
            'output_index': 0,
            'item': text_item,
        }

    if function_tools:
        yield from emit_tool_progress(_scan_partial_tool_calls(full_text))
        final_calls = _apply_choice_filter(
            _tool_calls_from_text(full_text),
            choice,
        )
        for index, call in enumerate(final_calls):
            output_index = index + (
                1 if output_items and output_items[0]['type'] == 'message' else 0
            )
            canonical_args = call['function']['arguments']
            canonical_name = call['function']['name']
            if index >= len(call_states):
                call_states.append({
                    'item_id': f'fc_{uuid.uuid4().hex}',
                    'call_id': f'call_{uuid.uuid4().hex[:24]}',
                    'name': canonical_name,
                    'added': True,
                    'mode': 'json',
                    'emitted_args': '',
                    'done': False,
                })
                yield {
                    'type': 'response.output_item.added',
                    'output_index': output_index,
                    'item': function_call_item(
                        canonical_name,
                        '',
                        call_states[index]['item_id'],
                        call_states[index]['call_id'],
                    ),
                }
            state = call_states[index]
            if not _args_semantically_equal(
                state['emitted_args'],
                canonical_args,
            ):
                difference = canonical_args[len(state['emitted_args']):]
                if difference:
                    yield {
                        'type': 'response.function_call_arguments.delta',
                        'item_id': state['item_id'],
                        'output_index': output_index,
                        'delta': difference,
                    }
                state['emitted_args'] = canonical_args
            if not state['done']:
                state['done'] = True
                yield {
                    'type': 'response.function_call_arguments.done',
                    'item_id': state['item_id'],
                    'output_index': output_index,
                    'arguments': state['emitted_args'],
                }
                completed = function_call_item(
                    state['name'] or canonical_name,
                    state['emitted_args'],
                    state['item_id'],
                    state['call_id'],
                    'completed',
                )
                output_items.append(completed)
                yield {
                    'type': 'response.output_item.done',
                    'output_index': output_index,
                    'item': completed,
                }
    yield response_completed(response_id, model, created, output_items)
