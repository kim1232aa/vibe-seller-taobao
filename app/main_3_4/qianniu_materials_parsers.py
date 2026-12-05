"""Decoding and validation helpers for Qianniu material queries."""

from collections.abc import Mapping
import re
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.main_3_4.http_mtop import (
    MtopErrorKind,
    classify_mtop_response,
    parse_jsonp_or_json,
    response_block,
)
from app.main_3_4.qianniu_material_browser import MaterialReadError

_SESSION_ERRORS = frozenset({
    MtopErrorKind.SESSION_EXPIRED,
    MtopErrorKind.TOKEN_EXPIRED,
    MtopErrorKind.MISSING_SESSION_COOKIE,
})
_IMAGE_KEYS = ('url', 'imageUrl', 'picUrl', 'imgUrl', 'cover', 'src')
_TEXT_KEYS = ('text', 'label', 'value', 'content')
_CONTAINER_KEYS = (
    'items',
    'list',
    'images',
    'pictures',
    'children',
    'defaultValue',
    'value',
)
_RELATIVE_COVER_RE = re.compile(r'(?:[A-Za-z0-9_-]+/)+[A-Za-z0-9_.-]+')
_MAX_EXTRACT_DEPTH = 6


def _error(kind: MtopErrorKind, detail: str = '') -> MaterialReadError:
    code = 'session_unavailable' if kind in _SESSION_ERRORS else kind.value
    return MaterialReadError(code, detail)


def _object(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise MaterialReadError(
            'parse_error',
            f'expected an object, got {type(value).__name__}',
        )
    return value


def _decode_dict(value: object) -> dict[str, Any]:
    try:
        if isinstance(value, str):
            value = parse_jsonp_or_json(value)
    except ValueError as exc:
        raise MaterialReadError('parse_error') from exc
    return _object(value)


def _decode_json(value: object) -> Any:
    if isinstance(value, str):
        try:
            return parse_jsonp_or_json(value)
        except ValueError as exc:
            raise MaterialReadError('parse_error') from exc
    return value


def require_material_response(raw: object, *, mtop: bool) -> dict[str, Any]:
    response = _object(raw)
    if response.get('error') in (
        'session_unavailable',
        'human_required',
        'network_error',
        'sdk_unavailable',
    ):
        raise MaterialReadError(response['error'])
    status, body = response.get('status'), response.get('body')
    if type(status) is not int:
        raise MaterialReadError('parse_error')
    if isinstance(body, str):
        try:
            body = parse_jsonp_or_json(body)
        except ValueError:
            body = None
    kind = response_block(status, '', body)
    if kind is not None:
        raise _error(kind)
    if 300 <= status < 400:
        raise MaterialReadError('session_unavailable')
    if not status or status >= 500:
        raise MaterialReadError('network_error')
    if mtop:
        result = classify_mtop_response(httpx.Response(status, json=body))
        if result.error_kind is not None:
            raise _error(result.error_kind, result.error)
        if result.data.get('success') is False:
            raise MaterialReadError(
                'api_error', result.error or 'mtop data.success is false'
            )
        return result.data
    if not 200 <= status < 300:
        raise MaterialReadError(
            'api_error', f'http status {status} outside 2xx'
        )
    payload = _decode_dict(body)
    if payload.get('success') is False:
        raise MaterialReadError('api_error', 'payload.success is false')
    if 'data' in payload and payload['data'] is not None:
        inner = _decode_dict(payload['data'])
        if inner.get('success') is False:
            raise MaterialReadError('api_error', 'data.success is false')
        return inner
    return payload


def _unsigned(value: object) -> int:
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        value = int(value) if len(value) <= 16 else None
    if type(value) is not int or value < 0:
        raise MaterialReadError('parse_error')
    return value


def _text(value: object) -> str | None:
    if isinstance(value, str):
        return value.strip()[:512] or None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    return None


def _first(data: Mapping[str, Any], *keys: str) -> Any:
    return next((data[key] for key in keys if data.get(key) is not None), None)


def _bad_url(value: object, where: str) -> MaterialReadError:
    """A ``parse_error`` whose evidence is the URL's host, never its path."""
    if isinstance(value, Mapping):
        value = next(
            (value[key] for key in _IMAGE_KEYS if value.get(key) is not None),
            None,
        )
    host = '?'
    if isinstance(value, str):
        try:
            host = (urlsplit(value).hostname or '(none)').lower()
        except ValueError:
            host = '(malformed)'
    return MaterialReadError(
        'parse_error', f'{where}: untrusted image host={host!r}'
    )


def _image_url(value: object) -> str | None:
    if isinstance(value, Mapping):
        value = _first(value, *_IMAGE_KEYS)
    if value is None or value == '':
        return None
    if not isinstance(value, str) or any(
        ch.isspace() or ord(ch) < 32 for ch in value
    ):
        raise MaterialReadError('parse_error', 'image url: not a plain string')
    normalized = 'https:' + value if value.startswith('//') else value
    # Alibaba's CDN answers over TLS; the material pages still emit plain
    # http:// links for video covers. Upgrade before the host check, so the
    # allow-list below still decides.
    if normalized.startswith('http://'):
        normalized = 'https://' + normalized[len('http://') :]
    try:
        parts = urlsplit(normalized)
        host = (parts.hostname or '').lower()
    except ValueError as exc:
        # urlsplit raises before a host exists (e.g. 'http://[::1/x').
        # Never read a bare IPv6/bracket fragment back into the log.
        raise MaterialReadError(
            'parse_error', 'image url: malformed, unparseable authority'
        ) from exc
    if (
        parts.scheme != 'https'
        or parts.netloc.lower() != host
        or not host.endswith('.alicdn.com')
        or not parts.path
        or '\\' in normalized
    ):
        raise _bad_url(value, 'image url')
    return normalized


def _cover_url(value: object) -> str | None:
    if isinstance(value, Mapping):
        value = _first(value, *_IMAGE_KEYS)
    if value is None or value == '':
        return None
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    if not stripped:
        return None
    if stripped.startswith(('https://', 'http://', '//')) or '://' in stripped:
        return _image_url(stripped)
    rel = stripped.lstrip('/')
    if (
        '..' in rel
        or '\\' in rel
        or any(ch in rel for ch in ('?', '#', '@'))
        or any(ch.isspace() or ord(ch) < 32 for ch in rel)
        or not _RELATIVE_COVER_RE.fullmatch(rel)
    ):
        return None
    prefix = (
        'https://img.alicdn.com/'
        if rel.startswith(('bao/upload/', 'bao/uploaded/'))
        else 'https://img.alicdn.com/bao/upload/'
    )
    return _image_url(prefix + rel)


def _row_error(
    index: int, item_id: str | None, exc: Exception
) -> MaterialReadError:
    """A parse failure naming WHICH row broke, for the server log only."""
    if isinstance(exc, MaterialReadError):
        evidence = f'row {index} (item_id={item_id or "unknown"}): {exc.evidence or exc.code}'
        return MaterialReadError(exc.code, evidence)
    return MaterialReadError(
        'parse_error',
        f'row {index} (item_id={item_id or "unknown"}): not an object',
    )


def _page_data(
    data: dict[str, Any],
    page: int,
    *,
    page_keys: tuple[str, ...] = ('currentPage', 'current'),
    total_keys: tuple[str, ...] = ('total',),
    rows_keys: tuple[str, ...] = ('list', 'dataSource', 'rows'),
    echo_offset: int = 0,
) -> tuple[int, int, list[Any]]:
    """Return ``(page_size, total, rows)`` for *page*, or raise.

    The response's page number must equal *page* plus ``echo_offset``: a page
    that is merely non-empty proves nothing, since the server falls back to
    its defaults for an out-of-range request.
    """
    pagination = _object(data.get('pagination', data))
    current = _unsigned(_first(pagination, *page_keys))
    size = _unsigned(pagination.get('pageSize'))
    total = _unsigned(_first(pagination, *total_keys))
    rows = _first(data, *rows_keys)
    shape = (
        f'page: requested={page} echoed={current} size={size} '
        f'total={total} '
        f'rows={len(rows) if isinstance(rows, list) else type(rows).__name__}'
    )
    if size <= 0 or not isinstance(rows, list):
        raise MaterialReadError('parse_error', shape)
    if current - echo_offset != page:
        raise MaterialReadError('parse_error', shape)
    if len(rows) > size or (not rows and (page - 1) * size < total):
        raise MaterialReadError('parse_error', shape)
    if rows and (page - 1) * size + len(rows) > total:
        raise MaterialReadError('parse_error', shape)
    return size, total, rows


def _looks_like_url(value: str) -> bool:
    return value.startswith(('https://', 'http://', '//')) or '://' in value


def _row_item_id(value: object) -> str | None:
    """Best-effort item id for error evidence, before full parsing."""
    if not isinstance(value, Mapping):
        return None
    domain = value.get('domainInfo')
    if isinstance(domain, Mapping):
        info = domain.get('info')
        if isinstance(info, Mapping):
            found = _text(_first(info, 'itemId'))
            if found:
                return found
        found = _text(domain.get('domainId'))
        if found:
            return found
    return _text(value.get('itemId')) or _text(value.get('domainId'))
