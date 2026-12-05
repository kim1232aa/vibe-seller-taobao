"""HTTP adapter for the v11 Muse single-video and video-group protocols."""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
import re
import tempfile
from typing import Any
from urllib.parse import quote

import httpx
from PIL import Image, ImageOps

from app.muse import MuseError
from app.muse.media import convert_group_video
from app.muse.models import (
    SEGMENT_INDICES,
    GroupStatus,
    MuseSegmentRequest,
    SegmentStatus,
    validate_group_id,
    validate_segment_index,
)
from app.video_studio import stage7_remote, storage
from app.video_studio.safe_paths import MAX_ASSET_BYTES

_GROUPS = '/v1/videos/groups'
_GENERATIONS = '/v1/videos/generations'
_MAX_DOWNLOAD_BYTES = stage7_remote.MAX_DOWNLOAD_BYTES
_AGENT = (
    'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) '
    'AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36'
)
_GROUP_STATUSES = ('queued', 'processing', 'paused', 'completed')
_SEGMENT_STATUSES = {
    'pending': 'running',
    'processing': 'running',
    'completed': 'done',
    'failed': 'error',
}


class MuseGroupRejected(MuseError):
    """The gateway reported a definite group submission failure."""


@dataclass(frozen=True)
class MuseGroupSegment:
    status: SegmentStatus


@dataclass(frozen=True)
class MuseGroupPoll:
    id: str
    status: GroupStatus
    segments: dict[int, MuseGroupSegment]


@dataclass(frozen=True)
class MuseProtocol:
    reference_transport: str = 'base64'
    reference_limit: int | None = None

    @classmethod
    def from_env(cls) -> MuseProtocol:
        transport = os.environ.get('WORKBENCH_MUSE_IMAGE_TRANSPORT', '').strip()
        if transport not in ('', 'url', 'base64'):
            raise MuseError(
                'MUSE_PROTOCOL_CONFIG_INVALID',
                'WORKBENCH_MUSE_IMAGE_TRANSPORT 仅支持 url 或 base64',
            )
        raw_limit = os.environ.get('MUSE_REFERENCE_LIMIT', '').strip()
        try:
            limit = int(raw_limit) if raw_limit else None
            if limit is not None and limit < 1:
                raise ValueError
        except ValueError as exc:
            raise MuseError(
                'MUSE_PROTOCOL_CONFIG_INVALID',
                'MUSE_REFERENCE_LIMIT 必须是正整数',
            ) from exc
        return cls(transport or 'base64', limit)

    def check_reference_count(self, paths: Sequence[Path], *, group: bool):
        original_limit = 10 if group else 20
        limit = min(self.reference_limit or original_limit, original_limit)
        if not 1 <= len(paths) <= limit:
            raise MuseError(
                'MUSE_REFERENCE_LIMIT',
                f'Muse 每段必须包含 1 至 {limit} 张参考图',
            )


def reference_jpeg(path: Path) -> bytes:
    try:
        if not 0 < path.stat().st_size <= MAX_ASSET_BYTES:
            raise ValueError
        with Image.open(path) as source:
            image = ImageOps.exif_transpose(source).convert('RGB')
            image.thumbnail((1280, 1280), Image.Resampling.BILINEAR)
            output = BytesIO()
            image.save(output, format='JPEG', quality=70)
            return output.getvalue()
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise MuseError(
            'MUSE_REFERENCE_INVALID', 'Muse 参考图无效或超过大小限制'
        ) from exc


def _validate_idempotency_key(value: str) -> None:
    if not isinstance(value, str) or not re.fullmatch('[0-9a-f]{32}', value):
        raise MuseError('INVALID_MUSE_IDEMPOTENCY_KEY', 'Muse 幂等键格式不正确')


def _normalize_status(status: str) -> str:
    status = status.strip().lower()
    if status in ('done', 'success', 'complete', 'completed', 'succeeded'):
        return 'done'
    if status in ('error', 'failed', 'failure', 'canceled', 'cancelled'):
        return 'failed'
    if status in ('queue', 'queued', 'pending', 'not_start', 'submitted'):
        return 'queue'
    return 'run'


def _retry_after(response: httpx.Response, attempt: int) -> float:
    value = response.headers.get('Retry-After', '')
    if value.isdigit():
        return min(60, int(value))
    if value:
        try:
            seconds = (
                parsedate_to_datetime(value) - datetime.now(UTC)
            ).total_seconds()
            return max(0, min(60, seconds))
        except (TypeError, ValueError, OverflowError):
            pass
    return 2**attempt


def _response_object(response: httpx.Response) -> dict[str, Any]:
    if len(response.content) <= stage7_remote.MAX_BODY_BYTES:
        try:
            payload = response.json()
        except ValueError:
            return {}
        if isinstance(payload, dict):
            return payload
    return {}


def _url(value: str, *, allow_query: bool) -> httpx.URL:
    url = httpx.URL(value)
    if (
        url.scheme not in ('http', 'https')
        or not url.host
        or url.userinfo
        or url.fragment
        or (not allow_query and url.query)
    ):
        raise ValueError('Invalid video URL')
    return url


def _upstream_error(
    code: str, message: str, *, retryable: bool = False
) -> MuseError:
    return MuseError(code, message, status_code=502, retryable=retryable)


class MuseClient:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        client: httpx.AsyncClient,
        protocol: MuseProtocol | None = None,
        reference_uploader: Callable[[Path], str] | None = None,
        poll_interval: float = 3,
        poll_timeout: float = 4 * 60 * 60,
    ) -> None:
        api_key = api_key.strip()
        try:
            self._base = str(_url(base_url.strip(), allow_query=False)).rstrip(
                '/'
            )
        except (ValueError, httpx.InvalidURL) as exc:
            raise MuseError(
                'MUSE_GATEWAY_NOT_CONFIGURED',
                '共享视频网关地址无效',
                status_code=409,
            ) from exc
        if not api_key:
            raise MuseError(
                'MUSE_GATEWAY_NOT_CONFIGURED',
                '共享视频网关尚未配置 API 密钥',
                status_code=409,
            )
        self.protocol = protocol or MuseProtocol.from_env()
        if any(not 32 <= ord(char) <= 126 for char in api_key):
            raise MuseError(
                'MUSE_AUTH_INVALID', 'Muse 密钥无法用作单行 HTTP 头'
            )
        self._headers = {
            'Authorization': f'Bearer {api_key}',
            'User-Agent': _AGENT,
        }
        self.identity = sha256(
            f'{self._base.lower()}\n{api_key}'.encode()
        ).hexdigest()
        self._reference_uploader = reference_uploader
        self._http = client
        self.poll_interval = poll_interval
        self.poll_timeout = poll_timeout

    @property
    def uses_groups(self) -> bool:
        return self.protocol.reference_transport == 'url'

    def encode_references(
        self, paths: Sequence[Path], *, group: bool
    ) -> list[str]:
        self.protocol.check_reference_count(paths, group=group)
        if self.uses_groups:
            if self._reference_uploader is None:
                raise MuseError(
                    'MUSE_REFERENCE_UPLOAD_NOT_CONFIGURED',
                    'Muse URL 模式需要配置参考图对象存储',
                    status_code=409,
                )
            result = []
            for path in paths:
                try:
                    result.append(
                        str(
                            _url(
                                self._reference_uploader(path), allow_query=True
                            )
                        )
                    )
                except (ValueError, httpx.InvalidURL) as exc:
                    raise MuseError(
                        'MUSE_REFERENCE_INVALID', 'Muse 参考图地址无效'
                    ) from exc
            return result
        return [
            'data:image/jpeg;base64,'
            + base64.b64encode(reference_jpeg(path)).decode('ascii')
            for path in paths
        ]

    async def _request(
        self,
        method: str,
        path: str,
        *,
        headers: dict | None = None,
        **kwargs: Any,
    ) -> httpx.Response:
        try:
            return await self._http.request(
                method,
                self._base + path,
                headers={**self._headers, **(headers or {})},
                follow_redirects=False,
                timeout=60,
                **kwargs,
            )
        except httpx.HTTPError as exc:
            raise _upstream_error(
                'MUSE_GATEWAY_CONNECTION_FAILED',
                'Muse 网关连接失败',
                retryable=True,
            ) from exc

    def _check_status(self, response: httpx.Response, action: str) -> None:
        if not response.is_success:
            status = response.status_code
            raise _upstream_error(
                'MUSE_GATEWAY_HTTP_ERROR',
                f'Muse {action}失败（HTTP {status}）',
                retryable=status == 429 or status >= 500,
            )

    def single_payload(
        self, model: str, segment: MuseSegmentRequest
    ) -> dict[str, Any]:
        hd = segment.resolution == '1080p'
        sizes = {
            '9:16': ('720x1280', '1080x1920'),
            '16:9': ('1280x720', '1920x1080'),
            '1:1': ('1024x1024', '1080x1080'),
        }
        body = {
            'model': model,
            **segment.model_dump(),
            'aspect_ratio': segment.ratio,
            'size': sizes[segment.ratio][hd],
        }
        if hd:
            body['metadata'] = {
                'resolution': segment.resolution,
                'aspect_ratio': segment.ratio,
            }
        return body

    async def _group_request(
        self,
        method: str,
        path: str,
        *,
        expected: int,
        key: str | None = None,
        body: dict | None = None,
    ) -> httpx.Response:
        headers = {}
        if key is not None:
            _validate_idempotency_key(key)
            headers['Idempotency-Key'] = key
        response = await self._request(method, path, headers=headers, json=body)
        if response.status_code == expected:
            return response
        status = response.status_code
        error = (
            MuseGroupRejected
            if method == 'POST'
            and path == _GROUPS
            and 400 <= status < 500
            and status != 409
            else MuseError
        )
        raise error(
            'MUSE_GROUP_HTTP_ERROR',
            f'Muse 视频组接口返回 HTTP {status}',
            status_code=status if 400 <= status < 500 else 502,
            retryable=status == 409 or status >= 500,
        )

    def _group_snapshot(
        self,
        response: httpx.Response,
        gid: str | None = None,
    ) -> MuseGroupPoll:
        payload = (
            _response_object(response) if len(response.content) <= 65536 else {}
        )
        error = _upstream_error(
            'MUSE_GROUP_INVALID_RESPONSE', 'Muse 视频组响应格式无效'
        )
        try:
            returned_id = validate_group_id(payload.get('id'))
        except MuseError:
            raise error from None
        status, rows = payload.get('status'), payload.get('segments')
        if (
            (gid is not None and returned_id != gid)
            or payload.get('object') != 'video.group'
            or status not in _GROUP_STATUSES
            or not isinstance(rows, list)
            or len(rows) != len(SEGMENT_INDICES)
        ):
            raise error
        segments = {}
        for index, row in zip(SEGMENT_INDICES, rows, strict=True):
            if (
                not isinstance(row, dict)
                or type(row.get('index')) is not int
                or row['index'] != index
            ):
                raise error
            phase = row.get('status')
            if not isinstance(phase, str) or phase not in _SEGMENT_STATUSES:
                raise error
            if status == 'completed' and phase != 'completed':
                raise error
            if phase == 'completed' and row.get(
                'url'
            ) != self._segment_endpoint(returned_id, index):
                raise error
            local = _SEGMENT_STATUSES[phase]
            if local == 'running' and status == 'paused':
                local = 'idle'
            segments[index] = MuseGroupSegment(local)
        return MuseGroupPoll(returned_id, status, segments)

    async def submit_group(
        self,
        model: str,
        segments: Sequence[MuseSegmentRequest],
        key: str,
    ) -> MuseGroupPoll:
        if len(segments) != len(SEGMENT_INDICES):
            raise MuseError(
                'INVALID_MUSE_SEGMENT_COUNT', 'Muse 视频组必须包含三段'
            )
        body = {
            'model': model,
            'segments': [
                self._group_segment_payload(segment) for segment in segments
            ],
        }
        response = await self._group_request(
            'POST', _GROUPS, expected=202, key=key, body=body
        )
        return self._group_snapshot(response)

    @staticmethod
    def _group_segment_payload(segment: MuseSegmentRequest) -> dict[str, Any]:
        body = segment.model_dump(exclude={'ratio'})
        body['aspect_ratio'] = segment.ratio
        return body

    async def recover_group(self, key: str) -> MuseGroupPoll:
        response = await self._group_request(
            'GET', _GROUPS, expected=200, key=key
        )
        return self._group_snapshot(response)

    async def poll_group(self, gid: str) -> MuseGroupPoll:
        response = await self._group_request(
            'GET', f'{_GROUPS}/{validate_group_id(gid)}', expected=200
        )
        return self._group_snapshot(response, gid)

    @staticmethod
    def _segment_endpoint(gid: str, index: int) -> str:
        return f'{_GROUPS}/{gid}/segments/{index}/content'

    async def download_segment(self, gid: str, i: int, target: Path) -> None:
        await self._download(
            self._base
            + self._segment_endpoint(
                validate_group_id(gid), validate_segment_index(i)
            ),
            target,
            headers=self._headers,
            group=True,
        )

    async def abandon_group(self, key: str) -> None:
        await self._group_request(
            'POST', f'{_GROUPS}/abandon', expected=204, key=key
        )

    async def submit_single_and_poll(
        self,
        payload: dict[str, Any],
        target: Path,
        *,
        task_id: str | None = None,
        on_submitted: Callable[[str], Awaitable[None]] | None = None,
    ) -> str:
        if not task_id:
            response = await self._single_request(
                'POST', _GENERATIONS, json=payload
            )
            task_id = stage7_remote.extract_task_id(_response_object(response))
            if not task_id:
                raise _upstream_error(
                    'MUSE_SINGLE_SUBMIT_FIELDS_ASSUMPTION',
                    'Muse 单段提交响应假设失败：没有找到 task_id、taskId 或 id',
                )
            if on_submitted is not None:
                await on_submitted(task_id)
        if task_id in ('.', '..') or any(
            char in task_id for char in '/\\\n\r\x00'
        ):
            raise _upstream_error(
                'MUSE_SINGLE_TASK_ID_INVALID',
                'Muse 单段任务 ID 无法用于查询路径',
            )
        try:
            async with asyncio.timeout(self.poll_timeout):
                return await self._poll_single(task_id, target)
        except TimeoutError as exc:
            raise MuseError(
                'MUSE_SINGLE_POLL_TIMEOUT',
                'Muse 单段任务等待超时，可继续查询同一任务',
                status_code=504,
                retryable=True,
            ) from exc

    async def _single_request(
        self, method: str, path: str, **kwargs
    ) -> httpx.Response:
        for attempt in range(3):
            try:
                response = await self._request(
                    method,
                    path,
                    headers={'Accept': 'application/json'},
                    **kwargs,
                )
                self._check_status(response, '单段请求')
                return response
            except MuseError as exc:
                if not exc.retryable or attempt == 2:
                    raise
                delay = (
                    _retry_after(response, attempt)
                    if exc.code == 'MUSE_GATEWAY_HTTP_ERROR'
                    else 2**attempt
                )
                await asyncio.sleep(delay)
        raise AssertionError('Unreachable')

    async def _poll_single(self, task_id: str, target: Path) -> str:
        path = '/v1/videos/tasks/' + quote(task_id, safe='')
        while True:
            response = await self._single_request('GET', path)
            payload = _response_object(response)
            normalized = _normalize_status(
                stage7_remote.extract_status(payload)
            )
            if normalized == 'failed':
                raise _upstream_error(
                    'MUSE_SINGLE_TASK_FAILED', 'Muse 网关报告单段生成失败'
                )
            if normalized == 'done':
                url = stage7_remote.extract_url(payload)
                if (
                    not url
                    and str(payload.get('object', '')).strip().lower()
                    == 'video'
                ):
                    await self._download(
                        f'{self._base}/v1/videos/{quote(task_id, safe="")}/content',
                        target,
                        headers=self._headers,
                    )
                    return task_id
                if not url:
                    raise _upstream_error(
                        'MUSE_SINGLE_RESULT_FIELDS_ASSUMPTION',
                        'Muse 单段结果假设失败：完成响应中缺少 file_urls/result_urls/files/result 的视频 URL',
                    )
                await self._download(url, target)
                return task_id
            await asyncio.sleep(self.poll_interval)

    async def _download(
        self,
        url: str,
        target: Path,
        *,
        headers: dict[str, str] | None = None,
        group: bool = False,
    ) -> None:
        try:
            parsed = _url(url, allow_query=True)
        except (ValueError, httpx.InvalidURL) as exc:
            raise _upstream_error(
                'MUSE_CONTENT_ASSUMPTION',
                'Muse 视频内容地址不是有效的 HTTP(S) URL',
            ) from exc
        try:
            async with self._http.stream(
                'GET',
                parsed,
                headers=headers,
                auth=None,
                follow_redirects=headers is None,
                timeout=httpx.Timeout(180),
            ) as response:
                if headers and response.status_code in (401, 403):
                    self._check_status(response, '视频下载')
                if (
                    headers
                    and response.is_redirect
                    and response.has_redirect_location
                ):
                    await self._download(
                        str(response.url.join(response.headers['location'])),
                        target,
                        group=group,
                    )
                    return
                self._check_status(response, '视频下载')
                if group and response.status_code != 200:
                    raise _upstream_error(
                        'MUSE_CONTENT_INVALID',
                        'Muse 组内容端点必须返回 HTTP 200',
                    )
                await self._write_video(response, target, group=group)
        except httpx.HTTPError as exc:
            raise _upstream_error(
                'MUSE_CONTENT_DOWNLOAD_FAILED',
                'Muse 视频内容下载失败',
                retryable=True,
            ) from exc
        except OSError as exc:
            raise MuseError(
                'MUSE_CONTENT_WRITE_FAILED',
                'Muse 视频内容写入失败',
                status_code=500,
            ) from exc

    async def _write_video(
        self, response: httpx.Response, target: Path, *, group: bool = False
    ) -> None:
        def open_temp():
            target.parent.mkdir(parents=True, exist_ok=True)
            return tempfile.NamedTemporaryFile(
                dir=target.parent, prefix='.muse-video-', delete=False
            )

        stream = await asyncio.to_thread(open_temp)
        tmp = Path(stream.name)
        total = 0
        head = b''
        try:
            async for chunk in response.aiter_bytes(128 * 1024):
                total += len(chunk)
                if total > _MAX_DOWNLOAD_BYTES:
                    raise _upstream_error(
                        'MUSE_CONTENT_TOO_LARGE',
                        'Muse 视频内容超过本地下载大小限制',
                    )
                if len(head) < 8:
                    head += chunk[: 8 - len(head)]
                await asyncio.to_thread(stream.write, chunk)
            await asyncio.to_thread(stream.close)
            await asyncio.to_thread(storage.ensure_outside_repo, target)
            if head[4:8] == b'ftyp' or (
                not group and head[4:8] in (b'moov', b'mdat', b'free', b'wide')
            ):
                await asyncio.to_thread(os.replace, tmp, target)
            elif group and (
                head[:4] == bytes.fromhex('1a45dfa3')
                or head[4:8] in (b'moov', b'mdat', b'free', b'wide')
            ):
                await asyncio.to_thread(convert_group_video, tmp, target)
            else:
                raise _upstream_error(
                    'MUSE_CONTENT_INVALID', 'Muse 内容端点未返回可用视频文件'
                )
        finally:
            await asyncio.to_thread(stream.close)
            await asyncio.to_thread(tmp.unlink, missing_ok=True)
