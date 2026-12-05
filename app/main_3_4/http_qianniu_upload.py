"""Qianniu image upload: raw HTTPS fallback and browser-page transport."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
import mimetypes
from pathlib import Path
from typing import Any

import httpx

from app.main_3_4.http_mtop import (
    MtopErrorKind,
    browser_client_headers,
    extract_punish_url,
    format_cookie_header,
    parse_jsonp_or_json,
    response_block,
)
from app.main_3_4.http_qianniu_types import (
    UPLOAD_ORIGIN,
    UPLOAD_URL,
    QianniuHttpError,
    UploadedImage,
    _cdn,
    _kind_of,
    _pix,
)
from app.main_3_4.qianniu_spec import VERIFIED_MODAL_MAX_BYTES
from app.taobao_publish.upload_service import (
    UploadFailure,
    UploadPaused,
    UploadService,
)
from app.taobao_publish.upload_transport import (
    PageUploadTransport,
    UploadTransportError,
)


def _upload_body(raw: str) -> Any:
    try:
        return parse_jsonp_or_json(raw)
    except ValueError:
        return None


def parse_upload_response(
    raw: str, *, status: int = 200, location: str = ''
) -> UploadedImage:
    body = _upload_body(raw)
    kind = response_block(status, location, body)
    punish_url = extract_punish_url(location, body, raw, origin=UPLOAD_ORIGIN)
    if kind is MtopErrorKind.HUMAN_REQUIRED or (kind is None and punish_url):
        raise QianniuHttpError(
            'Upload session or verification blocked',
            MtopErrorKind.HUMAN_REQUIRED,
            punish_url=punish_url,
        )
    if kind is not None:
        raise QianniuHttpError('Upload session or verification blocked', kind)
    if not 200 <= status < 300:
        raise QianniuHttpError(f'Upload HTTP {status}')
    if (
        not isinstance(body, dict)
        or body.get('success') is not True
        or body.get('status') != 0
    ):
        raise QianniuHttpError('Upload did not return success')
    try:
        obj = body['object']
        url = obj['url']
        _cdn(url)
        pix = obj['pix']
        width, height = _pix(pix)
        name, file_id = obj['fileName'], obj['fileId']
        size = int(obj['size'])
        folder_id = obj.get('folderId')
        if folder_id is not None:
            if type(folder_id) not in (str, int) or not str(folder_id).strip():
                raise ValueError('Invalid folderId')
            folder_id = str(folder_id)
        if (
            not isinstance(name, str)
            or not name.strip()
            or not isinstance(file_id, str)
            or not file_id.strip()
            or size <= 0
        ):
            raise ValueError('Incomplete image metadata')
    except (KeyError, TypeError, ValueError) as exc:
        raise QianniuHttpError(
            'Upload image metadata is invalid', MtopErrorKind.PARSE_ERROR
        ) from exc
    return UploadedImage(
        url, pix, width, height, name, size, file_id, folder_id
    )


async def upload_image_in_page(
    file_path: str | Path,
    page: Any,
    *,
    timeout_s: float = 90,
) -> UploadedImage:
    """Upload through the bound browser page so the request carries its fingerprint.

    The raw-HTTPS upload is answered with ``RGV587`` / ``FAIL_SYS_USER_VALIDATE``
    because a bare HTTP client has no browser fingerprint, TLS profile, or page
    origin. The same multipart POST issued from the logged-in page's own
    JavaScript context is accepted, so the writeback transports prefer this
    path and keep ``upload_image`` only as a fallback.

    Pacing and challenge handling live in ``UploadService``; this function only
    binds the page transport and translates its verdict into ``QianniuHttpError``.
    """
    # Resolve patchable collaborators through the facade module so tests can
    # monkeypatch them at their original ``http_qianniu`` namespace.
    from app.main_3_4 import http_qianniu as _qn  # noqa: PLC0415

    path = Path(file_path)
    try:
        content = await asyncio.to_thread(_read_image, path)
    except OSError as exc:
        raise QianniuHttpError('Candidate image could not be read') from exc
    params = (
        '?_input_charset=utf-8&appkey=tu&folderId=0'
        '&picCompress=false&watermark=false'
    )
    mime = mimetypes.guess_type(path.name)[0] or 'application/octet-stream'
    punish_url = None

    def response_challenge(raw: Mapping[str, Any]) -> str | None:
        nonlocal punish_url
        body = str(raw.get('body') or '')
        punish_url = extract_punish_url(
            str(raw.get('location') or ''),
            _upload_body(body),
            body,
            origin=UPLOAD_ORIGIN,
        )
        return punish_url

    async def recover():
        try:
            return await _qn.recover_punish(page, punish_url=punish_url)
        except Exception:
            return {'cleared': False}

    service = UploadService(
        transport=PageUploadTransport(
            page,
            content,
            path.name,
            mime,
            UPLOAD_URL + params,
            timeout_s=timeout_s,
        ),
        parse=lambda raw: parse_upload_response(
            str(raw.get('body') or ''),
            status=int(raw.get('status') or 0),
            location=str(raw.get('location') or ''),
        ),
        gate=_qn.upload_gate,
        challenger=recover if _qn.auto_solve_enabled() else None,
        response_challenge=response_challenge,
    )
    try:
        return await service.upload()
    except UploadPaused as exc:
        raise QianniuHttpError(str(exc), MtopErrorKind.HUMAN_REQUIRED) from exc
    except QianniuHttpError as exc:
        if exc.kind is MtopErrorKind.HUMAN_REQUIRED and not exc.punish_url:
            exc.punish_url = punish_url
        raise
    except (UploadFailure, UploadTransportError) as exc:
        kind = _kind_of(exc.kind)
        raise QianniuHttpError(
            str(exc), kind, punish_url=getattr(exc, 'punish_url', None)
        ) from exc


def _read_image(path: Path) -> bytes:
    if not path.is_file():
        raise QianniuHttpError('Candidate image is not a readable file')
    with path.open('rb') as stream:
        content = stream.read(VERIFIED_MODAL_MAX_BYTES + 1)
    if not content or len(content) > VERIFIED_MODAL_MAX_BYTES:
        raise QianniuHttpError(
            'Candidate image is empty or exceeds the 20 MB limit'
        )
    return content


async def upload_image(
    file_path: str | Path,
    cookies: Mapping[str, str],
    *,
    client: httpx.AsyncClient | None = None,
) -> UploadedImage:
    if not cookies.get('cookie2'):
        raise QianniuHttpError(
            'Upload requires an active seller session',
            MtopErrorKind.MISSING_SESSION_COOKIE,
        )
    path = Path(file_path)
    try:
        content = await asyncio.to_thread(_read_image, path)
    except OSError as exc:
        raise QianniuHttpError('Candidate image could not be read') from exc
    params = {
        '_input_charset': 'utf-8',
        'appkey': 'tu',
        'folderId': '0',
        'picCompress': 'false',
        'watermark': 'false',
    }
    mime = mimetypes.guess_type(path.name)[0] or 'application/octet-stream'
    headers = {
        'Accept': 'application/json, text/plain, */*',
        'Origin': 'https://market.m.taobao.com',
        'Referer': 'https://market.m.taobao.com/',
        **browser_client_headers(),
        'Cookie': format_cookie_header(cookies, required=('cookie2',)),
    }
    try:
        async with httpx.AsyncClient(trust_env=False) as default_client:
            response = await (client or default_client).post(
                UPLOAD_URL,
                params=params,
                headers=headers,
                files={
                    'name': (None, path.name),
                    'file': (path.name, content, mime),
                },
                follow_redirects=False,
                timeout=30,
            )
    except (httpx.HTTPError, OSError) as exc:
        raise QianniuHttpError(
            f'Upload network failure ({type(exc).__name__})',
            MtopErrorKind.NETWORK_ERROR,
        ) from exc
    return parse_upload_response(
        response.text,
        status=response.status_code,
        location=response.headers.get('location', ''),
    )
