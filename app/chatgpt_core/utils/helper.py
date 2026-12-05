from __future__ import annotations

import base64
from collections.abc import Iterable, Iterator
import json
from typing import Any
import uuid

from fastapi import HTTPException

IMAGE_MODELS = {'gpt-image-2', 'codex-gpt-image-2'}
MAX_IMAGE_COUNT = 20


def new_uuid() -> str:
    return str(uuid.uuid4())


def is_image_chat_request(body: dict[str, object]) -> bool:
    model = str(body.get('model') or '').strip()
    modalities = body.get('modalities')
    if model in IMAGE_MODELS:
        return True
    return isinstance(modalities, list) and 'image' in {
        str(item or '').strip().lower() for item in modalities
    }


def ensure_ok(response: object, context: str) -> None:
    status = int(getattr(response, 'status_code', 0))
    if 200 <= status < 300:
        return
    body: Any = getattr(response, 'text', '')
    try:
        body = response.json()
    except Exception:
        pass
    raise RuntimeError(f'{context} failed: status={status}, body={body}')


def sse_json_stream(items: Iterable[object]) -> Iterator[str]:
    yield ': stream-open\n\n'
    try:
        for item in items:
            yield f'data: {json.dumps(item, ensure_ascii=False)}\n\n'
    except Exception as exc:
        error = (
            exc.to_openai_error()
            if hasattr(exc, 'to_openai_error')
            else {
                'error': {
                    'message': str(exc),
                    'type': exc.__class__.__name__,
                },
            }
        )
        yield f'data: {json.dumps(error, ensure_ascii=False)}\n\n'
    yield 'data: [DONE]\n\n'


def anthropic_sse_stream(items: Iterable[object]) -> Iterator[str]:
    try:
        for item in items:
            event = (
                str(item.get('type') or 'message_delta')
                if isinstance(item, dict)
                else 'message_delta'
            )
            yield f'event: {event}\n'
            yield f'data: {json.dumps(item, ensure_ascii=False)}\n\n'
    except Exception as exc:
        error = {
            'type': 'error',
            'error': {
                'type': exc.__class__.__name__,
                'message': str(exc),
            },
        }
        yield 'event: error\n'
        yield f'data: {json.dumps(error, ensure_ascii=False)}\n\n'


def iter_sse_payloads(response: object) -> Iterator[str]:
    for raw_line in response.iter_lines():
        if not raw_line:
            continue
        line = (
            raw_line.decode('utf-8', errors='ignore')
            if isinstance(raw_line, bytes)
            else str(raw_line)
        )
        if not line.startswith('data:'):
            continue
        payload = line[5:].strip()
        if payload:
            yield payload


def extract_response_prompt(input_value: object) -> str:
    if isinstance(input_value, str):
        return input_value.strip()
    if isinstance(input_value, dict):
        role = str(input_value.get('role') or '').strip().lower()
        if role and role != 'user':
            return ''
        return extract_prompt_from_message_content(input_value.get('content'))
    if not isinstance(input_value, list):
        return ''
    prompts: list[str] = []
    for item in input_value:
        if not isinstance(item, dict):
            continue
        if str(item.get('type') or '') == 'input_text':
            text = str(item.get('text') or '').strip()
            if text:
                prompts.append(text)
            continue
        role = str(item.get('role') or '').strip().lower()
        if role and role != 'user':
            continue
        prompt = extract_prompt_from_message_content(item.get('content'))
        if prompt:
            prompts.append(prompt)
    return '\n'.join(prompts).strip()


def has_response_image_generation_tool(body: dict[str, object]) -> bool:
    tools = body.get('tools')
    if isinstance(tools, list):
        for tool in tools:
            if (
                isinstance(tool, dict)
                and str(tool.get('type') or '') == 'image_generation'
            ):
                return True
    choice = body.get('tool_choice')
    return (
        isinstance(choice, dict)
        and str(choice.get('type') or '') == 'image_generation'
    )


def extract_prompt_from_message_content(content: object) -> str:
    if isinstance(content, str):
        return content.strip()
    if not isinstance(content, list):
        return ''
    parts = []
    for item in content:
        if not isinstance(item, dict):
            continue
        item_type = str(item.get('type') or '')
        if item_type == 'text':
            text = str(item.get('text') or '').strip()
        elif item_type == 'input_text':
            text = str(
                item.get('text') or item.get('input_text') or ''
            ).strip()
        else:
            continue
        if text:
            parts.append(text)
    return '\n'.join(parts).strip()


def decode_data_image(value: str) -> tuple[bytes, str] | None:
    if not value.startswith('data:'):
        return None
    header, separator, data = value.partition(',')
    if not separator:
        return None
    mime = header.split(';')[0].removeprefix('data:') or 'image/png'
    try:
        return base64.b64decode(data), mime
    except (ValueError, TypeError):
        return None


def extract_image_from_message_content(
    content: object,
) -> list[tuple[bytes, str]]:
    if not isinstance(content, list):
        return []
    images = []
    for item in content:
        if not isinstance(item, dict):
            continue
        item_type = str(item.get('type') or '')
        value = ''
        if item_type == 'image_url':
            url_object = item.get('image_url') or item
            value = (
                str(url_object.get('url') or '')
                if isinstance(url_object, dict)
                else str(url_object)
            )
        elif item_type == 'input_image':
            value = str(item.get('image_url') or '')
        if value:
            decoded = decode_data_image(value)
            if decoded is not None:
                images.append(decoded)
    return images


def extract_chat_image(body: dict[str, object]) -> list[tuple[bytes, str]]:
    messages = body.get('messages')
    if not isinstance(messages, list):
        return []
    for message in reversed(messages):
        if not isinstance(message, dict):
            continue
        if str(message.get('role') or '').lower() != 'user':
            continue
        images = extract_image_from_message_content(message.get('content'))
        if images:
            return images
    return []


def extract_chat_prompt(body: dict[str, object]) -> str:
    direct = str(body.get('prompt') or '').strip()
    if direct:
        return direct
    messages = body.get('messages')
    if not isinstance(messages, list):
        return ''
    prompts = []
    for message in messages:
        if not isinstance(message, dict):
            continue
        if str(message.get('role') or '').lower() != 'user':
            continue
        prompt = extract_prompt_from_message_content(message.get('content'))
        if prompt:
            prompts.append(prompt)
    return '\n'.join(prompts).strip()


def parse_image_count(raw_value: object) -> int:
    try:
        value = int(raw_value or 1)
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=400,
            detail={'error': 'n must be an integer'},
        ) from exc
    if value < 1 or value > MAX_IMAGE_COUNT:
        raise HTTPException(
            status_code=400,
            detail={'error': f'n must be between 1 and {MAX_IMAGE_COUNT}'},
        )
    return value


def build_chat_image_markdown_content(image_result: dict[str, object]) -> str:
    data = image_result.get('data')
    items = data if isinstance(data, list) else []
    images = []
    for index, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            continue
        encoded = str(item.get('b64_json') or '').strip()
        if encoded:
            images.append(f'![image_{index}](data:image/png;base64,{encoded})')
    return '\n\n'.join(images) if images else 'Image generation completed.'
