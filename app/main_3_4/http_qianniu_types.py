"""Shared constants, data types, and small helpers for the Qianniu HTTP channel."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
import re
from typing import Any
from urllib.parse import urlsplit

from app.main_3_4.http_mtop import (  # noqa: F401
    SESSION_NAMES,
    MtopErrorKind,
)
from app.main_3_4.qianniu_spec import MAX_MAIN_3_4_SLOTS
from app.main_3_4.writeback import WritebackGateCode
from app.taobao_publish.upload_transport import (  # noqa: F401
    PAGE_UPLOAD_CHUNK_CHARS,
    PAGE_UPLOAD_JS,
    page_upload_chunks,
)

_PAGE_UPLOAD_CHUNKED_JS = PAGE_UPLOAD_JS

API = 'mtop.taobao.sell.pc.manage.async'
UPLOAD_ORIGIN = 'https://stream-upload.taobao.com'
UPLOAD_URL = f'{UPLOAD_ORIGIN}/api/upload.api'
PUBLISH_PATH = (
    '/taobao/manager/fastEdit.htm?optType=sucaiEditItem&action=submit'
)
TABLE_PATH = '/taobao/manager/table.htm'
MAX_SLOTS = MAX_MAIN_3_4_SLOTS
READBACK_LOCK_PREFIX = 'HTTP readback locked:'
Image = Mapping[str, Any]
CookieProvider = Callable[[], Awaitable[Mapping[str, str]]]


class QianniuHttpError(RuntimeError):
    def __init__(
        self,
        detail: str,
        kind: MtopErrorKind = MtopErrorKind.API_ERROR,
        *,
        punish_url: str | None = None,
    ):
        self.kind = kind
        self.punish_url = punish_url
        super().__init__(detail)


@dataclass(frozen=True)
class UploadedImage:
    url: str
    pix: str
    width: int
    height: int
    file_name: str
    size: int
    file_id: str
    folder_id: str | None = None
    source_sha256: str | None = None
    source_size: int | None = None

    def as_slot(self) -> dict[str, str]:
        return {'url': self.url, 'pix': self.pix, 'name': self.file_name}


@dataclass(frozen=True)
class PublishResult:
    ok: bool
    error_code: str = ''
    message: str = ''
    error_kind: MtopErrorKind | None = None
    punish_url: str | None = None


def _pix(raw: object) -> tuple[int, int]:
    match = re.fullmatch(r'([1-9][0-9]{0,5})x([1-9][0-9]{0,5})', str(raw))
    if not match:
        raise ValueError('Invalid pix')
    return int(match[1]), int(match[2])


def _cdn(url: object) -> str:
    if not isinstance(url, str) or not url or url != url.strip():
        raise ValueError('Missing or invalid image URL')
    normalized = 'https:' + url if url.startswith('//') else url
    parsed = urlsplit(normalized)
    if (
        parsed.scheme != 'https'
        or parsed.netloc.lower() != 'img.alicdn.com'
        or not parsed.path.startswith('/')
    ):
        raise ValueError('Unexpected image URL origin')
    return normalized


def _kind_of(kind: str) -> MtopErrorKind:
    try:
        return MtopErrorKind(kind)
    except ValueError:
        return MtopErrorKind.API_ERROR


def _gate_code(kind: MtopErrorKind | None) -> WritebackGateCode:
    if kind is MtopErrorKind.HUMAN_REQUIRED:
        return WritebackGateCode.SECURITY_CHECK_REQUIRED
    if kind in (
        MtopErrorKind.TOKEN_EXPIRED,
        MtopErrorKind.SESSION_EXPIRED,
        MtopErrorKind.MISSING_SESSION_COOKIE,
    ):
        return WritebackGateCode.SESSION_UNAVAILABLE
    return WritebackGateCode.UNVERIFIED_WRITEBACK_ROUTE


def _hint(code: WritebackGateCode) -> str:
    if code is WritebackGateCode.SECURITY_CHECK_REQUIRED:
        return 'Complete verification manually in the bound Qianniu session; no automatic retries.'
    if code is WritebackGateCode.SESSION_UNAVAILABLE:
        return 'Log into the bound managed Qianniu browser, open the material center, and try again.'
    if code is WritebackGateCode.READBACK_UNAVAILABLE:
        return (
            '发布已提交成功，回读验证暂时不可用（风控/网络），请稍后重新回读；'
            'do not re-upload, the publish already went through.'
        )
    return 'Check the product and its current slots in Qianniu before trying again.'


# After a successful publish these failures only mean "could not look", so the
# item is not locked and a later read-only /readback can settle it. A genuine
# content mismatch never lands here.
READBACK_RETRYABLE_KINDS = frozenset({
    MtopErrorKind.HUMAN_REQUIRED,
    MtopErrorKind.NETWORK_ERROR,
    MtopErrorKind.TOKEN_EXPIRED,
    MtopErrorKind.SESSION_EXPIRED,
    MtopErrorKind.MISSING_SESSION_COOKIE,
    MtopErrorKind.PARSE_ERROR,
})
