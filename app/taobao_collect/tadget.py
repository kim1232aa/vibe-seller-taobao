"""Top-level Playwright navigation client for ``tadget.taobao.com`` endpoints.

``tadget.taobao.com`` blocks in-page ``fetch`` calls and JSONP ``<script>``
tags. Navigating a top-level Playwright page directly to the endpoint with
``domcontentloaded`` and reading ``document.body.innerText`` yields the raw
JSON response text without mtop signing.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import json
import re
from typing import Any
from urllib.parse import quote

TADGET_URL = 'https://tadget.taobao.com/redaction/redaction/json.json'

_PREVIEW_LIMIT = 40
_JSONP_RE = re.compile(
    r'^(?:/\*.*?\*/\s*)?[A-Za-z_$][\w$.]*\s*\((.*)\)$',
    re.DOTALL,
)

__all__ = [
    'PageResult',
    'TADGET_URL',
    'TadgetError',
    'batch_query_url',
    'dir_tree_url',
    'extract_payload',
    'fetch_via_page',
]


class TadgetError(Exception):
    """Raised when top-level page retrieval against tadget fails."""


@dataclass(frozen=True)
class PageResult:
    """Result captured from a top-level page fetch."""

    url: str
    text: str


def _require_token(tb_token: str) -> str:
    if not isinstance(tb_token, str) or not tb_token.strip():
        raise ValueError('tb_token must be a non-empty string')
    return tb_token.strip()


def _build_url(params: list[tuple[str, str]]) -> str:
    query = '&'.join(
        f'{quote(k, safe="")}={quote(v, safe="")}' for k, v in params
    )
    return f'{TADGET_URL}?{query}'


def batch_query_url(
    *,
    tb_token: str,
    page: int = 1,
    cat_id: int | str | None = None,
    key: str | None = None,
) -> str:
    """Build the tadget picture-space ``json_batch_query`` URL."""
    token = _require_token(tb_token)
    if isinstance(page, bool) or not isinstance(page, int) or page < 1:
        raise ValueError('page must be an integer >= 1')
    if cat_id is not None and (
        isinstance(cat_id, bool) or not isinstance(cat_id, int | str)
    ):
        raise ValueError('cat_id must be an int, str, or None')
    if key is not None and not isinstance(key, str):
        raise ValueError('key must be a str or None')

    params: list[tuple[str, str]] = [
        ('cmd', 'json_batch_query'),
        ('_input_charset', 'utf-8'),
    ]
    if cat_id is not None:
        cat_str = str(cat_id)
        if cat_str:
            params.append(('cat_id', cat_str))
    params.extend([
        ('ignore_cat', '0'),
        ('order_by', '0'),
        ('page', str(page)),
        ('client_type', '0'),
        ('deleted', '0'),
        ('status', '0'),
        ('type', '1'),
    ])
    if key is not None and key != '':
        params.append(('key', key))
    params.append(('_tb_token_', token))
    return _build_url(params)


def dir_tree_url(*, tb_token: str) -> str:
    """Build the tadget picture-space ``json_dirTree_query`` URL."""
    token = _require_token(tb_token)
    return _build_url([
        ('cmd', 'json_dirTree_query'),
        ('count', 'true'),
        ('_input_charset', 'utf-8'),
        ('_tb_token_', token),
    ])


def _safe_preview(text: str) -> str:
    snippet = text[:_PREVIEW_LIMIT]
    if len(text) > _PREVIEW_LIMIT:
        return f'{snippet!r}...'
    return repr(snippet)


def extract_payload(text: str) -> Any:
    """Parse raw tadget response text as pure JSON or JSONP.

    Handles pure JSON, JSONP (``callback({...})``), and leading/trailing
    whitespace or UTF-8 BOM. Raises ``ValueError`` with at most the first
    40 characters of the input on parse failure.
    """
    if not isinstance(text, str):
        raise ValueError('tadget payload must be a string')
    cleaned = text.strip().strip('\ufeff').strip()
    if not cleaned:
        raise ValueError('tadget payload is empty')

    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass

    candidate = cleaned[:-1].rstrip() if cleaned.endswith(';') else cleaned
    match = _JSONP_RE.match(candidate)
    if match:
        inner = match.group(1).strip()
        if inner:
            try:
                return json.loads(inner)
            except json.JSONDecodeError:
                pass

    raise ValueError(
        f'Invalid tadget payload (preview={_safe_preview(text)})'
    ) from None


async def _read_page_text(page: Any) -> str:
    inner_text = getattr(page, 'inner_text', None)
    content = getattr(page, 'content', None)
    if callable(inner_text):
        text = await inner_text('body')
        if text is not None and not isinstance(text, str):
            raise TadgetError('tadget page body text must be a string')
        if text:
            return text
        if callable(content):
            fallback = await content()
            if fallback is not None and not isinstance(fallback, str):
                raise TadgetError('tadget page content must be a string')
            return fallback or ''
        return text or ''
    if callable(content):
        fallback = await content()
        if fallback is not None and not isinstance(fallback, str):
            raise TadgetError('tadget page content must be a string')
        return fallback or ''
    raise TadgetError('tadget page lacks inner_text and content methods')


async def fetch_via_page(
    page: Any, url: str, *, settle_s: float = 0.0
) -> PageResult:
    """Navigate a Playwright page to *url* and capture its text body.

    Converts any underlying page exception to ``TadgetError`` without
    forwarding raw exception messages or exception chains that might
    expose cookies or tokens.
    """
    if not isinstance(url, str) or not url.strip():
        raise ValueError('url must be a non-empty string')
    if (
        isinstance(settle_s, bool)
        or not isinstance(settle_s, int | float)
        or settle_s < 0
    ):
        raise ValueError('settle_s must be a non-negative number')

    try:
        await page.goto(url, wait_until='domcontentloaded')
    except Exception as exc:
        raise TadgetError(
            f'tadget page navigation failed ({type(exc).__name__})'
        ) from None

    if settle_s > 0:
        try:
            await asyncio.sleep(settle_s)
        except Exception as exc:
            raise TadgetError(
                f'tadget page settle failed ({type(exc).__name__})'
            ) from None

    try:
        text = await _read_page_text(page)
    except TadgetError:
        raise
    except Exception as exc:
        raise TadgetError(
            f'tadget page read failed ({type(exc).__name__})'
        ) from None

    try:
        current_url = getattr(page, 'url', None)
    except Exception:
        current_url = None
    final_url = (
        current_url if isinstance(current_url, str) and current_url else url
    )
    return PageResult(url=final_url, text=text)
