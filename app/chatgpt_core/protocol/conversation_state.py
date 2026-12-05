from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
import json
import re
from typing import Any

from ..utils.helper import extract_image_from_message_content

FILE_SERVICE_ID_RE = re.compile(r'file-service://([A-Za-z0-9_-]+)')
REAL_IMAGE_FILE_ID_RE = re.compile(r'\bfile_00000000[a-f0-9]{24}\b')
SEDIMENT_ID_RE = re.compile(r'sediment://([A-Za-z0-9_-]+)')


def message_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif (
                isinstance(item, dict)
                and str(item.get('type') or '')
                in {'text', 'input_text', 'output_text'}
            ):
                parts.append(str(item.get('text') or ''))
        return ''.join(parts)
    return ''


def normalize_messages(
    messages: object,
    system: Any = None,
    *,
    global_system_prompt: str = '',
) -> list[dict[str, Any]]:
    normalized = []
    if global_system_prompt:
        normalized.append({
            'role': 'system',
            'content': global_system_prompt,
        })
    system_text = message_text(system)
    if system_text:
        normalized.append({'role': 'system', 'content': system_text})
    if not isinstance(messages, list):
        return normalized
    for message in messages:
        if not isinstance(message, dict):
            continue
        role = message.get('role', 'user')
        content = message.get('content', '')
        text = message_text(content)
        images: list[tuple[bytes, str]] = []
        if role == 'user':
            images.extend(extract_image_from_message_content(content))
            if isinstance(content, list):
                for part in content:
                    if (
                        not isinstance(part, dict)
                        or part.get('type') != 'image'
                    ):
                        continue
                    data = part.get('data')
                    if isinstance(data, (bytes, bytearray)):
                        images.append((
                            bytes(data),
                            str(part.get('mime') or 'image/png'),
                        ))
        if images:
            parts: list[Any] = []
            if text:
                parts.append({'type': 'text', 'text': text})
            for data, mime in images:
                parts.append({'type': 'image', 'data': data, 'mime': mime})
            normalized.append({'role': role, 'content': parts})
        else:
            normalized.append({'role': role, 'content': text})
    return normalized


def assistant_history_text(messages: list[dict[str, Any]]) -> str:
    return ''.join(
        str(item.get('content') or '')
        for item in messages
        if item.get('role') == 'assistant'
    )


def assistant_history_messages(messages: list[dict[str, Any]]) -> list[str]:
    return [
        str(item.get('content') or '')
        for item in messages
        if item.get('role') == 'assistant' and item.get('content')
    ]


@dataclass
class ConversationState:
    text: str = ''
    conversation_id: str = ''
    message_id: str = ''
    file_ids: list[str] = field(default_factory=list)
    sediment_ids: list[str] = field(default_factory=list)
    blocked: bool = False
    tool_invoked: bool | None = None
    turn_use_case: str = ''


def assistant_message_text(message: dict[str, Any]) -> str:
    content = message.get('content') or {}
    parts = content.get('parts') or []
    if not isinstance(parts, list):
        return ''
    return ''.join(part for part in parts if isinstance(part, str))


def strip_history(text: str, history_text: str = '') -> str:
    text = str(text or '')
    history_text = str(history_text or '')
    while history_text and text.startswith(history_text):
        text = text[len(history_text):]
    return text


def apply_patch_op(
    operation: dict[str, Any],
    current_text: str,
    history_text: str = '',
) -> str:
    operation_type = operation.get('o')
    value = str(operation.get('v') or '')
    if operation_type == 'append':
        return current_text + value
    if operation_type == 'replace':
        return strip_history(value, history_text)
    return current_text


def apply_text_patch(
    event: dict[str, Any],
    current_text: str = '',
    history_text: str = '',
) -> str:
    if event.get('p') == '/message/content/parts/0':
        return apply_patch_op(event, current_text, history_text)
    operations = event.get('v')
    if (
        isinstance(operations, str)
        and current_text
        and not event.get('p')
        and not event.get('o')
    ):
        return current_text + operations
    if event.get('o') == 'patch' and isinstance(operations, list):
        text = current_text
        for item in operations:
            if isinstance(item, dict):
                text = apply_text_patch(item, text, history_text)
        return text
    if not isinstance(operations, list):
        return current_text
    text = current_text
    for item in operations:
        if isinstance(item, dict):
            text = apply_text_patch(item, text, history_text)
    return text


def assistant_text(
    event: dict[str, Any],
    current_text: str = '',
    history_text: str = '',
) -> str:
    for candidate in (event, event.get('v')):
        if not isinstance(candidate, dict):
            continue
        message = candidate.get('message')
        if not isinstance(message, dict):
            continue
        role = str(
            (message.get('author') or {}).get('role') or ''
        ).lower()
        if role != 'assistant':
            continue
        text = assistant_message_text(message)
        if text:
            return strip_history(text, history_text)
    return apply_text_patch(event, current_text, history_text)


def event_assistant_text(
    event: dict[str, Any],
    history_text: str = '',
) -> str:
    for candidate in (event, event.get('v')):
        if not isinstance(candidate, dict):
            continue
        message = candidate.get('message')
        if (
            isinstance(message, dict)
            and (message.get('author') or {}).get('role') == 'assistant'
        ):
            return strip_history(
                assistant_message_text(message),
                history_text,
            )
    return ''


def add_unique(values: list[str], candidates: list[str]) -> None:
    for candidate in candidates:
        if candidate and candidate not in values:
            values.append(candidate)


def extract_conversation_ids(payload: str) -> tuple[str, list[str], list[str]]:
    match = re.search(r'"conversation_id"\s*:\s*"([^"]+)"', payload)
    conversation_id = match.group(1) if match else ''
    file_ids: list[str] = []
    add_unique(file_ids, FILE_SERVICE_ID_RE.findall(payload))
    add_unique(file_ids, REAL_IMAGE_FILE_ID_RE.findall(payload))
    return conversation_id, file_ids, SEDIMENT_ID_RE.findall(payload)


def is_image_tool_event(event: dict[str, Any]) -> bool:
    value = event.get('v')
    message = event.get('message') or (
        value.get('message') if isinstance(value, dict) else None
    )
    if not isinstance(message, dict):
        return False
    metadata = message.get('metadata') or {}
    content = message.get('content') or {}
    if (message.get('author') or {}).get('role') != 'tool':
        return False
    if metadata.get('async_task_type') == 'image_gen':
        return True
    if content.get('content_type') != 'multimodal_text':
        return False
    return any(
        isinstance(part, dict)
        and (
            part.get('content_type') == 'image_asset_pointer'
            or str(part.get('asset_pointer') or '').startswith(
                ('file-service://', 'sediment://')
            )
        )
        for part in content.get('parts') or []
    )


def _is_user_message_event(event: dict[str, Any]) -> bool:
    value = event.get('v')
    message = event.get('message') or (
        value.get('message') if isinstance(value, dict) else None
    )
    if not isinstance(message, dict):
        return False
    author = message.get('author') or {}
    return str(author.get('role') or '').lower() == 'user'


def update_conversation_state(
    state: ConversationState,
    payload: str,
    event: dict[str, Any] | None = None,
) -> None:
    conversation_id, file_ids, sediment_ids = extract_conversation_ids(payload)
    if conversation_id and not state.conversation_id:
        state.conversation_id = conversation_id
    is_patch = isinstance(event, dict) and event.get('o') == 'patch'
    is_user = isinstance(event, dict) and _is_user_message_event(event)
    image_context = (
        (isinstance(event, dict) and is_image_tool_event(event))
        or (state.tool_invoked is True and not is_user)
        or (
            is_patch
            and not is_user
            and ('asset_pointer' in payload or 'file-service://' in payload)
        )
    )
    if image_context:
        add_unique(state.file_ids, file_ids)
        add_unique(state.sediment_ids, sediment_ids)
    if not isinstance(event, dict):
        return
    state.conversation_id = str(
        event.get('conversation_id') or state.conversation_id
    )
    value = event.get('v')
    if isinstance(value, dict):
        state.conversation_id = str(
            value.get('conversation_id') or state.conversation_id
        )
        message = value.get('message')
        if isinstance(message, dict) and message.get('id'):
            state.message_id = str(message['id'])
    message = event.get('message')
    if isinstance(message, dict) and message.get('id'):
        state.message_id = str(message['id'])
    if event.get('type') == 'moderation':
        moderation = event.get('moderation_response')
        if isinstance(moderation, dict) and moderation.get('blocked') is True:
            state.blocked = True
    if event.get('type') == 'server_ste_metadata':
        metadata = event.get('metadata')
        if isinstance(metadata, dict):
            if isinstance(metadata.get('tool_invoked'), bool):
                state.tool_invoked = metadata['tool_invoked']
            state.turn_use_case = str(
                metadata.get('turn_use_case') or state.turn_use_case
            )


def conversation_base_event(
    event_type: str,
    state: ConversationState,
    **extra: Any,
) -> dict[str, Any]:
    return {
        'type': event_type,
        'text': state.text,
        'conversation_id': state.conversation_id,
        'message_id': state.message_id,
        'file_ids': list(state.file_ids),
        'sediment_ids': list(state.sediment_ids),
        'blocked': state.blocked,
        'tool_invoked': state.tool_invoked,
        'turn_use_case': state.turn_use_case,
        **extra,
    }


def iter_conversation_payloads(
    payloads: Iterator[str],
    history_text: str = '',
    history_messages: list[str] | None = None,
) -> Iterator[dict[str, Any]]:
    state = ConversationState()
    history_messages = history_messages or []
    history_index = 0
    for payload in payloads:
        if not payload:
            continue
        if payload == '[DONE]':
            yield conversation_base_event('conversation.done', state, done=True)
            break
        try:
            event = json.loads(payload)
        except json.JSONDecodeError:
            update_conversation_state(state, payload)
            yield conversation_base_event(
                'conversation.raw',
                state,
                payload=payload,
            )
            continue
        if not isinstance(event, dict):
            yield conversation_base_event(
                'conversation.event',
                state,
                raw=event,
            )
            continue
        update_conversation_state(state, payload, event)
        historical = event_assistant_text(event, history_text)
        if (
            history_index < len(history_messages)
            and historical == history_messages[history_index]
        ):
            history_index += 1
            state.text = ''
            continue
        next_text = assistant_text(event, state.text, history_text)
        if next_text != state.text:
            delta = (
                next_text[len(state.text):]
                if next_text.startswith(state.text)
                else next_text
            )
            state.text = next_text
            yield conversation_base_event(
                'conversation.delta',
                state,
                raw=event,
                delta=delta,
            )
            continue
        yield conversation_base_event('conversation.event', state, raw=event)
