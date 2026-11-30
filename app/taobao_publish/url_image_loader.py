"""Download a source image and push it into the seller's picture space.

Two shapes are exposed because two adapters need different things:

- :func:`url_image_loader` returns ``ImageFile`` bytes for the browser
  submit adapter (it re-uploads through the page itself);
- :func:`url_picture_uploader` returns the picture-space receipt for the
  local channel, keeping upload route and picture type separate.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
import hashlib
import mimetypes
import re
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit

import httpx

from app.main_3_4.http_qianniu import UploadedImage, parse_upload_response
from app.taobao_publish.upload import (
    STREAM_UPLOAD_PREPARE_URL,
    ImageFile,
    ImageRoute,
    route_order,
)
from app.taobao_publish.upload_service import UploadService
from app.taobao_publish.upload_transport import PageUploadTransport

MAX_BYTES = 20 * 1024 * 1024
TIMEOUT_S = 45
_NAME_RE = re.compile(r'[^A-Za-z0-9._-]+')


def _clean_name(url: str, content_type: str | None) -> str:
    name = urlsplit(url).path.rsplit('/', 1)[-1]
    name = _NAME_RE.sub('_', name).strip('._') or 'image'
    if '.' not in name:
        ext = mimetypes.guess_extension(content_type or '') or '.jpg'
        name = f'{name}{ext}'
    return name[:80]


async def _download(url: str) -> tuple[bytes, str] | None:
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ''
        if (
            parsed.scheme not in ('https', 'http')
            or parsed.username is not None
            or parsed.port not in (None, 443, 80)
            or not any(
                host == domain or host.endswith(f'.{domain}')
                for domain in (
                    'alicdn.com',
                    'tbcdn.cn',
                    'taobaocdn.com',
                    'taobaocdn.net',
                )
            )
        ):
            return None
        async with httpx.AsyncClient(trust_env=False) as client:
            async with client.stream('GET', url, timeout=TIMEOUT_S) as response:
                content_type = response.headers.get('content-type', '').lower()
                if response.status_code != 200 or (
                    content_type and not content_type.startswith('image/')
                ):
                    return None
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(data) + len(chunk) > MAX_BYTES:
                        return None
                    data.extend(chunk)
                return (
                    (bytes(data), content_type or 'image/jpeg')
                    if data
                    else None
                )
    except (httpx.HTTPError, OSError, ValueError):
        return None


async def url_image_loader(_page: Any):
    """Return download bytes only; the legacy adapter owns the upload."""

    async def load(url: str) -> ImageFile | None:
        url = 'https:' + url if url.startswith('//') else url
        if (got := await _download(url)) is None:
            return None
        data, content_type = got
        return ImageFile(_clean_name(url, content_type), data, content_type)

    return load


def _regular_url(folder_id: int | None) -> str:
    if folder_id is None:
        return STREAM_UPLOAD_PREPARE_URL
    uri = urlsplit(STREAM_UPLOAD_PREPARE_URL)
    query = dict(parse_qsl(uri.query))
    query['folderId'] = str(folder_id)
    return uri._replace(query=urlencode(query)).geturl()


def configured_routes() -> tuple[ImageRoute, ...]:
    return (ImageRoute.RANDOM, ImageRoute.REGULAR)


async def url_picture_uploader(
    page: Any,
    *,
    route: ImageRoute = ImageRoute.RANDOM,
    folder_id: int | None = None,
):
    """Execute only routes with a complete observed multipart contract."""
    candidates = route_order(route)
    regular = ImageRoute.REGULAR in candidates
    load = await url_image_loader(page)

    async def upload(
        url: str,
        *,
        picture_type: str | None = None,
        item_id: str | None = None,
    ) -> UploadedImage | None:
        if not regular:
            raise ValueError(f'图片上传线路 {route.name} 的协议尚未验证')
        if (image := await load(url)) is None:
            return None
        fields = {'name': image.filename}
        if item_id is not None:
            fields['item_id'] = item_id
        transport = PageUploadTransport(
            page,
            image.data,
            image.filename,
            image.content_type or 'application/octet-stream',
            _regular_url(folder_id),
            fields=fields,
            bytes_field_name='file',
        )
        digest = await asyncio.to_thread(lambda: hashlib.sha256(image.data).hexdigest())

        def parse(raw: dict[str, Any]) -> UploadedImage:
            receipt = parse_upload_response(
                str(raw.get('body') or ''),
                status=int(raw.get('status') or 0),
            )
            return replace(
                receipt, source_sha256=digest, source_size=len(image.data)
            )

        return await UploadService(transport=transport, parse=parse).upload()

    return upload
