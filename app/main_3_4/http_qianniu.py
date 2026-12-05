"""Qianniu HTTP upload, publish, and read-only verification.

Structural facade: the implementation lives in the ``http_qianniu_*``
submodules and every symbol is re-exported here so existing import paths keep
working unchanged. Submodules resolve test-patchable collaborators
(``upload_gate``, ``recover_punish``, ``auto_solve_enabled``,
``bootstrap_mtop_tokens``) through this module at call time.
"""

from __future__ import annotations

import logging

from app.main_3_4.http_mtop import (  # noqa: F401
    SESSION_NAMES,
    MtopErrorKind,
    MtopResponse,
    bootstrap_mtop_tokens,
    browser_client_headers,
    call_mtop,
    extract_punish_url,
    format_cookie_header,
    parse_jsonp_or_json,
    response_block,
    serialize_mtop_data,
)
from app.main_3_4.http_qianniu_cookies import (
    _extract_http_cookies,
    _has_required_http_cookies,
    _with_expired_mtop_tokens,
    http_contract,
)
from app.main_3_4.http_qianniu_publish import (
    ItemImages,
    _envelope,
    _portrait,
    _result,
    _square,
    _square_readback,
    publish_main_images,
    read_item_images,
    read_sucai_tab_num,
    verify_http_readback,
)
from app.main_3_4.http_qianniu_transport import HttpQianniuWritebackTransport
from app.main_3_4.http_qianniu_types import (
    API,
    MAX_SLOTS,
    PUBLISH_PATH,
    READBACK_LOCK_PREFIX,
    READBACK_RETRYABLE_KINDS,
    TABLE_PATH,
    UPLOAD_ORIGIN,
    UPLOAD_URL,
    CookieProvider,
    Image,
    PublishResult,
    QianniuHttpError,
    UploadedImage,
    _cdn,
    _gate_code,
    _hint,
    _kind_of,
    _pix,
)
from app.main_3_4.http_qianniu_upload import (
    _read_image,
    _upload_body,
    parse_upload_response,
    upload_image,
    upload_image_in_page,
)
from app.main_3_4.qianniu_spec import (  # noqa: F401
    MAX_MAIN_3_4_SLOTS,
    VERIFIED_MODAL_MAX_BYTES,
)
from app.main_3_4.readback_slots import (  # noqa: F401
    check_prewrite_slots,
    verify_readback_slots,
)
from app.main_3_4.state import (  # noqa: F401
    ReadbackOutcome,
    WorkbenchItemStatus,
    WritebackStatus,
    apply_readback,
    begin_writeback,
    enter_readback,
)
from app.main_3_4.writeback import (  # noqa: F401
    ExpectedSlotImage,
    MeasuredSlotImage,
    QianniuItemSnapshot,
    ReadbackStatus,
    SlotReadbackResult,
    WritebackContract,
    WritebackGate,
    WritebackGateCode,
    WritebackOutcome,
    WritebackRequest,
    WritebackSlotTarget,
    WriteMode,
)
from app.main_3_4.writeback_slots import append_manual_fallback  # noqa: F401
from app.main_3_4.x5sec import (  # noqa: F401
    auto_solve_enabled,
    bring_page_to_front,
    challenge_tab,
    get_opened_challenge,
    open_challenge,
    record_pending_challenge,
    recover_punish,
    remember_challenge_opened,
)
from app.taobao_publish.submit_contract import GateResolution  # noqa: F401
from app.taobao_publish.upload_gate import upload_gate
from app.taobao_publish.upload_service import (  # noqa: F401
    UploadFailure,
    UploadPaused,
    UploadService,
)
from app.taobao_publish.upload_transport import (
    PAGE_UPLOAD_CHUNK_CHARS,
    PAGE_UPLOAD_JS,
    PageUploadTransport,
    UploadTransportError,
    page_upload_chunks,
)

_PAGE_UPLOAD_CHUNKED_JS = PAGE_UPLOAD_JS

logger = logging.getLogger(__name__)

__all__ = [
    'API',
    'CookieProvider',
    'ExpectedSlotImage',
    'GateResolution',
    'HttpQianniuWritebackTransport',
    'Image',
    'ItemImages',
    'MAX_MAIN_3_4_SLOTS',
    'MAX_SLOTS',
    'MeasuredSlotImage',
    'MtopErrorKind',
    'MtopResponse',
    'PAGE_UPLOAD_CHUNK_CHARS',
    'PAGE_UPLOAD_JS',
    'PUBLISH_PATH',
    'PageUploadTransport',
    'PublishResult',
    'QianniuHttpError',
    'QianniuItemSnapshot',
    'READBACK_LOCK_PREFIX',
    'READBACK_RETRYABLE_KINDS',
    'ReadbackOutcome',
    'ReadbackStatus',
    'SESSION_NAMES',
    'TABLE_PATH',
    'UPLOAD_ORIGIN',
    'UPLOAD_URL',
    'UploadFailure',
    'UploadPaused',
    'UploadService',
    'UploadTransportError',
    'UploadedImage',
    'VERIFIED_MODAL_MAX_BYTES',
    'WorkbenchItemStatus',
    'WriteMode',
    'WritebackContract',
    'WritebackGate',
    'WritebackGateCode',
    'WritebackOutcome',
    'WritebackRequest',
    'WritebackSlotTarget',
    'WritebackStatus',
    '_PAGE_UPLOAD_CHUNKED_JS',
    '_cdn',
    '_envelope',
    '_extract_http_cookies',
    '_gate_code',
    '_has_required_http_cookies',
    '_hint',
    '_kind_of',
    '_pix',
    '_portrait',
    '_read_image',
    '_result',
    '_square',
    '_square_readback',
    '_upload_body',
    '_with_expired_mtop_tokens',
    'append_manual_fallback',
    'apply_readback',
    'auto_solve_enabled',
    'begin_writeback',
    'bootstrap_mtop_tokens',
    'bring_page_to_front',
    'browser_client_headers',
    'call_mtop',
    'challenge_tab',
    'check_prewrite_slots',
    'enter_readback',
    'extract_punish_url',
    'format_cookie_header',
    'get_opened_challenge',
    'http_contract',
    'logger',
    'open_challenge',
    'page_upload_chunks',
    'parse_jsonp_or_json',
    'parse_upload_response',
    'publish_main_images',
    'read_item_images',
    'read_sucai_tab_num',
    'record_pending_challenge',
    'recover_punish',
    'remember_challenge_opened',
    'response_block',
    'serialize_mtop_data',
    'upload_gate',
    'upload_image',
    'upload_image_in_page',
    'verify_http_readback',
    'verify_readback_slots',
]
