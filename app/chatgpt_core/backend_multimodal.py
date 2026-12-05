from __future__ import annotations

import base64
import time
from typing import Any

from .backend_image_mixin import UPLOAD_PACING_SECONDS, local_image_path
from .errors import CredentialRequiredError
from .utils.helper import ensure_ok

TEXT_PART_TYPES = {'text', 'input_text', 'output_text'}
FILE_PART_TYPES = {'input_video', 'video_url', 'video', 'input_file', 'file'}


def decode_image_base64(image: str) -> bytes:
    file_path = local_image_path(image)
    if file_path is not None:
        return file_path.read_bytes()
    payload = (
        image.split(',', 1)[1]
        if image.startswith('data:') and ',' in image
        else image
    )
    return base64.b64decode(payload)


def mime_from_data_url(value: str) -> str:
    if not isinstance(value, str) or not value.startswith('data:'):
        return ''
    header, _, _ = value.partition(',')
    return header.split(';', 1)[0].removeprefix('data:') or ''


def image_extension(mime: str) -> str:
    extension = mime.split('/', 1)[-1].split('+')[0] or 'png'
    return 'jpg' if extension == 'jpeg' else extension


def split_message_content(
    content: list[Any],
) -> tuple[list[str], list[tuple[bytes, str]], list[tuple[bytes, str, str]]]:
    """Split OpenAI content parts into text, images and file attachments."""
    text_parts: list[str] = []
    images: list[tuple[bytes, str]] = []
    files: list[tuple[bytes, str, str]] = []
    for part in content:
        if not isinstance(part, dict):
            continue
        part_type = str(part.get('type') or '').strip().lower()
        if part_type in TEXT_PART_TYPES:
            text_parts.append(str(part.get('text') or ''))
        elif part_type == 'image':
            data = part.get('data')
            mime = str(part.get('mime') or 'image/png')
            if isinstance(data, (bytes, bytearray)):
                images.append((bytes(data), mime))
            elif isinstance(data, str):
                images.append((
                    decode_image_base64(data),
                    mime_from_data_url(data) or mime,
                ))
        elif part_type in {'image_url', 'input_image'}:
            url_object = part.get('image_url') or part.get('url') or ''
            image_url = (
                str(url_object.get('url') or '')
                if isinstance(url_object, dict)
                else str(url_object)
            )
            if image_url.startswith('data:'):
                images.append((
                    decode_image_base64(image_url),
                    mime_from_data_url(image_url) or 'image/png',
                ))
        elif part_type in FILE_PART_TYPES:
            decoded = decode_file_part(part)
            if decoded is not None:
                files.append(decoded)
    return text_parts, images, files


def decode_file_part(part: dict[str, Any]) -> tuple[bytes, str, str] | None:
    url_object = (
        part.get('video_url') or part.get('file_url') or part.get('url') or ''
    )
    if isinstance(url_object, dict):
        url = str(url_object.get('url') or '')
        filename = str(
            url_object.get('filename')
            or part.get('filename')
            or 'source.mp4'
        )
    else:
        url = str(url_object)
        filename = str(part.get('filename') or 'source.mp4')
    if url.startswith('data:'):
        header, _, payload = url.partition(',')
        mime = (
            header.split(';', 1)[0].removeprefix('data:') or 'video/mp4'
        )
        return base64.b64decode(payload), mime, filename
    if len(url) > 500:
        return base64.b64decode(url), 'video/mp4', filename
    return None


def build_conversation_message(
    backend: Any,
    role: str,
    content: Any,
    *,
    new_uuid: Any,
) -> dict[str, Any]:
    """Convert one OpenAI chat message into the Web conversation shape."""
    if isinstance(content, str):
        return {
            'id': new_uuid(),
            'author': {'role': role},
            'content': {'content_type': 'text', 'parts': [content]},
        }
    if not isinstance(content, list):
        raise RuntimeError('only string or list content is supported')
    text_parts, images, files = split_message_content(content)
    text = ''.join(text_parts)
    if not images and not files:
        return {
            'id': new_uuid(),
            'author': {'role': role},
            'content': {'content_type': 'text', 'parts': [text]},
        }
    if not backend.access_token:
        raise CredentialRequiredError(
            'authenticated account required for multimodal input'
        )
    uploaded = []
    for index, (data, mime) in enumerate(images, start=1):
        extension = image_extension(mime)
        encoded = base64.b64encode(data).decode('ascii')
        uploaded.append(backend._upload_image(
            f'data:{mime};base64,{encoded}',
            f'image_{index}.{extension}',
        ))
    uploaded_files = [
        backend._upload_file(data, mime, filename)
        for data, mime, filename in files
    ]
    parts: list[Any] = [{
        'content_type': 'image_asset_pointer',
        'asset_pointer': f'file-service://{ref["file_id"]}',
        'width': ref['width'],
        'height': ref['height'],
        'size_bytes': ref['file_size'],
    } for ref in uploaded]
    if text:
        parts.append(text)
    attachments = [{
        'id': ref['file_id'],
        'mimeType': ref['mime_type'],
        'name': ref['file_name'],
        'size': ref['file_size'],
        'width': ref['width'],
        'height': ref['height'],
    } for ref in uploaded]
    attachments.extend({
        'id': ref['file_id'],
        'mimeType': ref['mime_type'],
        'name': ref['file_name'],
        'size': ref['file_size'],
    } for ref in uploaded_files)
    return {
        'id': new_uuid(),
        'author': {'role': role},
        'content': {
            'content_type': 'multimodal_text' if uploaded else 'text',
            'parts': parts if uploaded else [text],
        },
        'metadata': {'attachments': attachments} if attachments else {},
    }


def upload_file(
    backend: Any,
    data: bytes,
    mime_type: str = 'video/mp4',
    file_name: str = 'source.mp4',
) -> dict[str, Any]:
    """Upload a video or generic attachment through the Web file service."""
    path = '/backend-api/files'
    response = backend.session.post(
        backend.base_url + path,
        headers=backend._headers(path, {
            'Content-Type': 'application/json',
            'Accept': 'application/json',
        }),
        json={
            'file_name': file_name,
            'file_size': len(data),
            'use_case': 'multimodal',
        },
        timeout=120,
    )
    ensure_ok(response, path)
    metadata = response.json()
    getattr(backend, 'sleep', time.sleep)(UPLOAD_PACING_SECONDS)
    response = backend.session.put(
        metadata['upload_url'],
        headers={
            'Content-Type': mime_type,
            'x-ms-blob-type': 'BlockBlob',
            'x-ms-version': '2020-04-08',
            'Origin': backend.base_url,
            'Referer': backend.base_url + '/',
            'User-Agent': backend.user_agent,
        },
        data=data,
        timeout=300,
    )
    ensure_ok(response, 'file_upload')
    path = f'/backend-api/files/{metadata["file_id"]}/uploaded'
    response = backend.session.post(
        backend.base_url + path,
        headers=backend._headers(path, {
            'Content-Type': 'application/json',
            'Accept': 'application/json',
        }),
        data='{}',
        timeout=60,
    )
    ensure_ok(response, path)
    return {
        'file_id': metadata['file_id'],
        'file_name': file_name,
        'file_size': len(data),
        'mime_type': mime_type,
    }
