from __future__ import annotations

from collections.abc import Iterator
import json
import time
from typing import Any
import uuid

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


def completion_chunk(
    model: str,
    delta: dict[str, Any],
    finish_reason: str | None = None,
    completion_id: str = '',
    created: int | None = None,
) -> dict[str, Any]:
    return {
        'id': completion_id or f'chatcmpl-{uuid.uuid4().hex}',
        'object': 'chat.completion.chunk',
        'created': created or int(time.time()),
        'model': model,
        'choices': [{
            'index': 0,
            'delta': delta,
            'finish_reason': finish_reason,
        }],
    }


def stream_text_chat_completion_with_tools(
    backend: Any,
    messages: list[dict[str, Any]],
    model: str,
    tools: list[dict[str, Any]],
    choice: dict[str, Any] | None = None,
    **pool_kwargs: Any,
) -> Iterator[dict[str, Any]]:
    del tools
    completion_id = f'chatcmpl-{uuid.uuid4().hex}'
    created = int(time.time())
    sent_role = False
    full_text = ''
    streamed_visible = ''
    tool_started = False
    request = ConversationRequest(model=model, messages=messages)
    call_state: list[dict[str, Any]] = []

    def emit(delta_payload: dict[str, Any]) -> dict[str, Any]:
        nonlocal sent_role
        if not sent_role:
            sent_role = True
            payload = {'role': 'assistant', **delta_payload}
        else:
            payload = delta_payload
        return completion_chunk(
            model,
            payload,
            None,
            completion_id,
            created,
        )

    def progress_chunks(
        partials: list[dict[str, Any]],
    ) -> Iterator[dict[str, Any]]:
        for index, partial in enumerate(partials):
            if index >= len(call_state):
                call_state.append({
                    'id': f'call_{uuid.uuid4().hex[:24]}',
                    'name_emitted': False,
                    'mode': 'unknown',
                    'emitted_args': '',
                })
            state = call_state[index]
            if not state['name_emitted'] and partial['name']:
                yield emit({
                    'content': None,
                    'tool_calls': [{
                        'index': index,
                        'id': state['id'],
                        'type': 'function',
                        'function': {
                            'name': partial['name'],
                            'arguments': '',
                        },
                    }],
                })
                state['name_emitted'] = True
            if not state['name_emitted']:
                continue
            args_text = partial['args_text']
            if state['mode'] == 'unknown' and args_text:
                head = args_text.lstrip()
                if head.startswith(('{', '[')):
                    state['mode'] = 'json'
                elif head.startswith('<'):
                    state['mode'] = 'xml'
            if state['mode'] == 'json':
                pending = args_text
                if pending.endswith('\\'):
                    pending = pending[:-1]
                if pending.startswith(state['emitted_args']):
                    difference = pending[len(state['emitted_args']):]
                    if difference:
                        yield emit({
                            'tool_calls': [{
                                'index': index,
                                'function': {'arguments': difference},
                            }],
                        })
                        state['emitted_args'] = pending
            elif (
                state['mode'] == 'xml'
                and partial['args_complete']
                and not state['emitted_args']
            ):
                canonical = json.dumps(
                    _parse_tool_params(args_text),
                    ensure_ascii=False,
                )
                yield emit({
                    'tool_calls': [{
                        'index': index,
                        'function': {'arguments': canonical},
                    }],
                })
                state['emitted_args'] = canonical

    deltas = stream_text_deltas(backend, request, **pool_kwargs)
    for delta_text in deltas:
        full_text += delta_text
        if not tool_started:
            visible = _streamable_text(full_text)
            if visible != full_text:
                tool_started = True
            visible = _safe_text_emit(visible)
            if visible.startswith(streamed_visible):
                emit_text = visible[len(streamed_visible):]
                if emit_text:
                    yield emit({'content': emit_text})
                    streamed_visible = visible
        if tool_started:
            yield from progress_chunks(_scan_partial_tool_calls(full_text))

    if not tool_started:
        tail = full_text[len(streamed_visible):]
        if tail:
            yield emit({'content': tail})
        if not sent_role:
            yield emit({'content': ''})
        yield completion_chunk(model, {}, 'stop', completion_id, created)
        return

    final_calls = _tool_calls_from_text(full_text)
    yield from progress_chunks(_scan_partial_tool_calls(full_text))
    for index, call in enumerate(final_calls):
        canonical_args = call['function']['arguments']
        if index >= len(call_state):
            call_state.append({
                'id': call['id'],
                'name_emitted': True,
                'mode': 'json',
                'emitted_args': canonical_args,
            })
            yield emit({
                'content': None,
                'tool_calls': [{
                    'index': index,
                    'id': call['id'],
                    'type': 'function',
                    'function': {
                        'name': call['function']['name'],
                        'arguments': canonical_args,
                    },
                }],
            })
            continue
        state = call_state[index]
        if _args_semantically_equal(state['emitted_args'], canonical_args):
            continue
        difference = canonical_args[len(state['emitted_args']):]
        if difference:
            yield emit({
                'tool_calls': [{
                    'index': index,
                    'function': {'arguments': difference},
                }],
            })
        state['emitted_args'] = canonical_args

    if choice:
        kept = _apply_choice_filter(final_calls, choice)
        kept_names = {call['function']['name'] for call in kept}
        if choice.get('mode') == 'forced':
            call_state = [
                state
                for state, call in zip(call_state, final_calls, strict=False)
                if call['function']['name'] in kept_names
            ]
    if not sent_role:
        final_visible = _strip_tool_markup(full_text)
        tail = final_visible[len(streamed_visible):]
        if tail:
            yield emit({'content': tail})
        if not sent_role:
            yield emit({'content': ''})
        yield completion_chunk(model, {}, 'stop', completion_id, created)
        return
    finish_reason = 'tool_calls' if call_state else 'stop'
    yield completion_chunk(model, {}, finish_reason, completion_id, created)
