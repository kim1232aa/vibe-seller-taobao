"""Local file transport for fixed in-task workbench REST routes."""

import asyncio
import base64
import binascii
import json
from pathlib import Path
import re
from typing import Any
from uuid import uuid4

import httpx

_IMAGE_TYPES = {
    '.jpg': 'image/jpeg',
    '.jpeg': 'image/jpeg',
    '.png': 'image/png',
    '.webp': 'image/webp',
}
_VIDEO_TYPES = {
    '.mp4': 'video/mp4',
    '.mov': 'video/quicktime',
    '.webm': 'video/webm',
    '.mkv': 'video/x-matroska',
}
_DOWNLOAD_CONTENT_TYPES = frozenset({
    'application/zip',
    'application/octet-stream',
    'audio/mpeg',
    'application/x-subrip',
    'video/mp4',
    'image/png',
    'image/jpeg',
    'image/webp',
    'image/gif',
    'image/bmp',
    'text/markdown',
})
_MAX_IMAGE_BYTES = 20 * 1024 * 1024
_MAX_UPLOAD_BYTES = 40 * 1024 * 1024
_MAX_VIDEO_BYTES = 80 * 1024 * 1024
_MAX_EXCEL_BYTES = 12 * 1024 * 1024
_MAX_JSON_BYTES = 16 * 1024 * 1024
_MAX_DOWNLOAD_BYTES = 512 * 1024 * 1024
_DOWNLOAD_CHUNK_SIZE = 1024 * 1024


def task_workspace(vibe_dir: Path, task_id: str | None) -> Path:
    if not task_id or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', task_id):
        raise ValueError('未找到当前任务的工作区。')
    tasks = (vibe_dir / 'tasks').resolve()
    root = tasks / task_id
    if root.resolve() != root or not root.is_dir():
        raise ValueError('未找到当前任务的工作区。')
    return root


def _contain_task_file(
    root: Path,
    raw: str,
    *,
    outside_msg: str,
    invalid_msg: str,
) -> Path:
    if not isinstance(raw, str) or not raw.strip() or '\x00' in raw:
        raise ValueError(invalid_msg)
    source = Path(raw)
    if not source.is_absolute():
        source = root / source
    if not source.is_relative_to(root):
        raise ValueError(outside_msg)
    relative = source.relative_to(root)
    if (
        not relative.parts
        or any(p.startswith('.') for p in relative.parts)
        or source.resolve() != source
        or not source.is_file()
    ):
        raise ValueError(invalid_msg)
    return source


def contain_task_path(root: Path, raw: str) -> Path:
    """Resolve and validate that *raw* is an ordinary file inside *root*."""
    return _contain_task_file(
        root,
        raw,
        outside_msg='只能使用当前任务工作区内的文件。',
        invalid_msg='只支持当前任务中的普通文件，不接受隐藏文件或链接。',
    )


def _read_bounded(source: Path, limit: int, too_big_msg: str) -> bytes:
    with source.open('rb') as stream:
        payload = stream.read(limit + 1)
    if not payload or len(payload) > limit:
        raise ValueError(too_big_msg)
    return payload


def read_task_images(
    root: Path,
    paths: list[str],
) -> list[tuple[str, tuple[str, bytes, str]]]:
    files = []
    remaining = _MAX_UPLOAD_BYTES
    for raw in paths:
        source = _contain_task_file(
            root,
            raw,
            outside_msg='只能上传当前任务工作区内的参考图。',
            invalid_msg='只支持当前任务中的普通图片文件，不接受隐藏文件或链接。',
        )
        mime = _IMAGE_TYPES.get(source.suffix.lower())
        if mime is None:
            raise ValueError('参考图只支持 JPG、PNG 和 WebP。')
        limit = min(_MAX_IMAGE_BYTES, remaining)
        payload = _read_bounded(
            source,
            limit,
            '参考图不能为空，每张最多 20 MB，每次最多 40 MB。',
        )
        files.append(('files', (source.name, payload, mime)))
        remaining -= len(payload)
    return files


def read_task_video(
    root: Path,
    raw: str,
) -> list[tuple[str, tuple[str, bytes, str]]]:
    """Read a reference video inside *root* for multipart field ``file``."""
    source = _contain_task_file(
        root,
        raw,
        outside_msg='只能上传当前任务工作区内的参考视频。',
        invalid_msg='只支持当前任务中的普通视频文件，不接受隐藏文件或链接。',
    )
    mime = _VIDEO_TYPES.get(source.suffix.lower())
    if mime is None:
        raise ValueError('参考视频仅支持 MP4、MOV、WebM 和 MKV。')
    payload = _read_bounded(
        source,
        _MAX_VIDEO_BYTES,
        '参考视频不能为空且不能超过 80 MB。',
    )
    return [('file', (source.name, payload, mime))]


def read_task_excel_b64(root: Path, raw: str) -> tuple[str, str]:
    """Read a ``.xlsx`` workbook inside *root* and encode it as base64."""
    source = _contain_task_file(
        root,
        raw,
        outside_msg='只能读取当前任务工作区内的 Excel 文件。',
        invalid_msg='只支持当前任务中的普通文件，不接受隐藏文件或链接。',
    )
    if source.suffix.lower() != '.xlsx':
        raise ValueError('只支持 .xlsx 格式的 Excel 工作簿。')
    payload = _read_bounded(
        source,
        _MAX_EXCEL_BYTES,
        'Excel 文件不能为空且不能超过 12 MiB。',
    )
    return source.name, base64.b64encode(payload).decode('ascii')


def read_task_json(root: Path, raw: str) -> dict[str, Any]:
    """Read a JSON object file inside *root* (e.g. store-health scored.json)."""
    source = _contain_task_file(
        root,
        raw,
        outside_msg='只能读取当前任务工作区内的 JSON 文件。',
        invalid_msg='只支持当前任务中的普通文件，不接受隐藏文件或链接。',
    )
    if source.suffix.lower() != '.json':
        raise ValueError('体检文件仅支持 .json 格式。')
    payload = _read_bounded(
        source,
        _MAX_JSON_BYTES,
        'JSON 文件不能为空且不能超过 16 MB。',
    )
    try:
        parsed = json.loads(payload.decode('utf-8-sig'))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ValueError(f'无法解析 JSON 文件：{exc}') from exc
    if not isinstance(parsed, dict):
        raise ValueError('体检报告 JSON 顶层必须是对象。')
    return parsed


def _new_download(root: Path, name: str):
    safe = Path(name or 'artifact.bin').name or 'artifact.bin'
    stem, ext = Path(safe).stem or 'artifact', Path(safe).suffix
    target = root / f'{stem}_{uuid4().hex[:12]}{ext}'
    return target, target.open('xb')


def write_task_b64_file(
    root: Path, filename: str, content_base64: str
) -> dict[str, Any]:
    """Decode base64 bytes from an API response into *root*."""
    try:
        data = base64.b64decode(content_base64, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ValueError('服务端返回的文件内容编码无效。') from exc
    if len(data) > _MAX_DOWNLOAD_BYTES:
        raise ValueError('文件超过任务导出上限，请在界面下载。')
    target, stream = _new_download(root, filename)
    saved = False
    try:
        stream.write(data)
        saved = True
    finally:
        stream.close()
        if not saved:
            target.unlink(missing_ok=True)
    return {'file': f'./{target.name}', 'size_bytes': len(data)}


def save_b64_download_sync(
    root: Path, data: dict[str, Any], field: str
) -> dict[str, Any]:
    """Persist base64-encoded download payloads inside *root*."""
    if field == 'download' and isinstance(data.get('download'), dict):
        dl = data['download']
        b64 = dl.get('content_base64')
        if isinstance(b64, str) and b64:
            saved = write_task_b64_file(
                root, str(dl.get('filename') or 'export.xlsx'), b64
            )
            return {
                **data,
                'download': {'filename': dl.get('filename'), **saved},
            }
    if field == 'content_base64' and isinstance(
        data.get('content_base64'), str
    ):
        saved = write_task_b64_file(
            root,
            str(data.get('filename') or 'import.xlsx'),
            data['content_base64'],
        )
        cleaned = {k: v for k, v in data.items() if k != 'content_base64'}
        return {**cleaned, **saved}
    return data


async def execute_task_artifact_call(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    body: dict[str, Any] | None,
    headers: dict[str, str],
    root: Path,
    *,
    content: bytes | None = None,
    download_name: str | None = None,
    download_method: str = 'GET',
    download_body: dict[str, Any] | None = None,
    upload_paths: list[str] | None = None,
    upload_file_path: str | None = None,
    upload_excel_path: str | None = None,
    load_json_path: str | None = None,
    load_json_field: str | None = None,
    check_task_path: str | None = None,
    save_b64_field: str | None = None,
) -> dict | list | None:
    """Run an API HTTP call that reads or writes files in *root*."""
    if download_name is not None:
        return await download_task_artifact(
            client,
            url,
            root,
            download_name,
            method=download_method,
            body=download_body,
        )
    if upload_paths is not None:
        files = await asyncio.to_thread(read_task_images, root, upload_paths)
        resp = await client.post(url, data=body, files=files)
    elif upload_file_path is not None:
        files = await asyncio.to_thread(read_task_video, root, upload_file_path)
        resp = await client.post(url, data=body, files=files)
    else:
        if upload_excel_path is not None:
            fname, b64 = await asyncio.to_thread(
                read_task_excel_b64, root, upload_excel_path
            )
            body = {'filename': fname, 'content_base64': b64}
        elif load_json_path is not None:
            loaded = await asyncio.to_thread(
                read_task_json, root, load_json_path
            )
            body = {**(body or {}), load_json_field or 'report': loaded}
        elif check_task_path is not None:
            resolved = await asyncio.to_thread(
                contain_task_path, root, check_task_path
            )
            body = {**(body or {}), 'path': str(resolved)}
        if method == 'GET':
            resp = await client.get(url, headers=headers)
        elif method == 'POST':
            if content is not None:
                resp = await client.post(url, content=content, headers=headers)
            else:
                resp = await client.post(url, json=body or {}, headers=headers)
        elif method == 'PUT':
            resp = await client.put(url, json=body or {}, headers=headers)
        elif method == 'PATCH':
            resp = await client.patch(url, json=body or {}, headers=headers)
        elif method == 'DELETE':
            resp = await client.delete(url, headers=headers)
        else:
            raise ValueError(f'Unknown method: {method}')
    result = resp.json()
    if save_b64_field is not None and isinstance(result, dict):
        return await asyncio.to_thread(
            save_b64_download_sync, root, result, save_b64_field
        )
    return result


async def download_task_artifact(
    client: httpx.AsyncClient,
    url: str,
    root: Path,
    name: str,
    *,
    method: str = 'GET',
    body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    stream_kwargs: dict[str, Any] = {}
    if method != 'GET':
        stream_kwargs['json'] = body or {}
    async with client.stream(method, url, **stream_kwargs) as response:
        content_type = (
            response.headers
            .get('content-type', '')
            .split(';')[0]
            .strip()
            .lower()
        )
        if content_type == 'application/json':
            await response.aread()
            return response.json()
        response.raise_for_status()
        if content_type not in _DOWNLOAD_CONTENT_TYPES:
            raise ValueError('服务端未返回可下载的工作台文件。')
        target, stream = await asyncio.to_thread(_new_download, root, name)
        size = 0
        saved = False
        try:
            async for chunk in response.aiter_bytes(_DOWNLOAD_CHUNK_SIZE):
                size += len(chunk)
                if size > _MAX_DOWNLOAD_BYTES:
                    raise ValueError('文件超过任务导出上限，请在界面下载。')
                await asyncio.to_thread(stream.write, chunk)
            saved = True
        finally:
            await asyncio.to_thread(stream.close)
            if not saved:
                await asyncio.to_thread(target.unlink)
    return {'file': f'./{target.name}', 'size_bytes': size}
