"""Qianniu HTTP upload, publish, and read-only verification."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
import json
import logging
import mimetypes
from pathlib import Path
import re
import time
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.main_3_4.http_mtop import (
    SESSION_NAMES,
    MtopErrorKind,
    MtopResponse,
    browser_client_headers,
    call_mtop,
    format_cookie_header,
    parse_jsonp_or_json,
    response_block,
    serialize_mtop_data,
)
from app.main_3_4.qianniu_spec import (
    MAX_MAIN_3_4_SLOTS,
    VERIFIED_MODAL_MAX_BYTES,
)
from app.main_3_4.readback_slots import (
    check_prewrite_slots,
    verify_readback_slots,
)
from app.main_3_4.state import (
    ReadbackOutcome,
    WorkbenchItemStatus,
    WritebackStatus,
    apply_readback,
    begin_writeback,
    enter_readback,
)
from app.main_3_4.writeback import (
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
from app.main_3_4.writeback_slots import append_manual_fallback
from app.main_3_4.x5sec import auto_solve_enabled, recover_punish
from app.taobao_publish.submit_contract import GateResolution
from app.taobao_publish.upload_gate import upload_gate
from app.taobao_publish.upload_service import (
    UploadFailure,
    UploadPaused,
    UploadService,
)
from app.taobao_publish.upload_transport import (  # noqa: F401
    PAGE_UPLOAD_CHUNK_CHARS,
    PAGE_UPLOAD_JS,
    PageUploadTransport,
    UploadTransportError,
    page_upload_chunks,
)

_PAGE_UPLOAD_CHUNKED_JS = PAGE_UPLOAD_JS

logger = logging.getLogger(__name__)

API = 'mtop.taobao.sell.pc.manage.async'
UPLOAD_URL = 'https://stream-upload.taobao.com/api/upload.api'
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
        self, detail: str, kind: MtopErrorKind = MtopErrorKind.API_ERROR
    ):
        self.kind = kind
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


def parse_upload_response(
    raw: str, *, status: int = 200, location: str = ''
) -> UploadedImage:
    try:
        body = parse_jsonp_or_json(raw)
    except ValueError:
        body = None
    if kind := response_block(status, location, body):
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


_PAGE_UPLOAD_JS = """
async ({b64, name, mime, url}) => {
  const bin = atob(b64);
  const arr = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
  const fd = new FormData();
  fd.append('name', name);
  fd.append('file', new Blob([arr], {type: mime}), name);
  try {
    const r = await fetch(url, {method: 'POST', body: fd, credentials: 'include'});
    return {status: r.status, body: await r.text()};
  } catch (e) {
    return {status: 0, body: '', error: String(e)};
  }
}
"""


# Same request, but the bytes arrive as a base64 chunk list instead of one
# giant string literal. A 400 KB candidate image serializes to >500 KB of
# base64; passing that as a single argument makes the CDP round trip and the
# page's ``atob`` dominate the timeout, so the payload is chunked and decoded
# incrementally.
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
        ),
        gate=upload_gate,
        challenger=(
            (lambda: recover_punish(page)) if auto_solve_enabled() else None
        ),
    )
    try:
        return await service.upload()
    except UploadPaused as exc:
        raise QianniuHttpError(str(exc), MtopErrorKind.HUMAN_REQUIRED) from exc
    except (UploadFailure, UploadTransportError) as exc:
        raise QianniuHttpError(str(exc), _kind_of(exc.kind)) from exc


def _kind_of(kind: str) -> MtopErrorKind:
    try:
        return MtopErrorKind(kind)
    except ValueError:
        return MtopErrorKind.API_ERROR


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


def _envelope(path: str, data: Mapping[str, Any]) -> dict[str, str]:
    return {'url': path, 'jsonBody': serialize_mtop_data(data)}


def _square(images: Sequence[Image] | None) -> list[dict[str, Any]]:
    if not images or len(images) > MAX_SLOTS:
        raise ValueError('Existing 1:1 images.value missing or invalid')
    for image in images:
        if not isinstance(image, Mapping):
            raise ValueError(
                'Existing 1:1 images.value contains malformed data'
            )
        _cdn(image.get('url'))
    return [dict(image) for image in images]


def _portrait(images: Sequence[Image | None]) -> list[dict[str, Any]]:
    if not isinstance(images, (list, tuple)) or len(images) > MAX_SLOTS:
        raise ValueError('Invalid 3:4 slot list')
    slots = []
    for image in images:
        if image is None or image == {'url': ''}:
            slots.append({'url': ''})
            continue
        if not isinstance(image, Mapping):
            raise ValueError('Invalid 3:4 slot data')
        _cdn(image.get('url'))
        w, h = _pix(image.get('pix'))
        if 4 * w != 3 * h:
            raise ValueError('Image pix is not 3:4')
        slots.append(dict(image))
    return slots + [{'url': ''} for _ in range(MAX_SLOTS - len(slots))]


def _result(response: MtopResponse) -> dict[str, Any]:
    if not response.ok:
        raise QianniuHttpError(response.error, response.error_kind)
    try:
        raw = response.data['result']
        result = json.loads(raw) if isinstance(raw, str) else raw
    except (KeyError, ValueError) as exc:
        raise QianniuHttpError(
            'Missing or invalid MTOP business result', MtopErrorKind.PARSE_ERROR
        ) from exc
    if not isinstance(result, dict) or result.get('success') is not True:
        raise QianniuHttpError(
            'MTOP business result did not confirm success',
            MtopErrorKind.PARSE_ERROR,
        )
    return result


async def publish_main_images(
    item_id: str,
    images_1x1: Sequence[Image] | None,
    images_3x4: Sequence[Image | None],
    cookies: Mapping[str, str],
    *,
    client: httpx.AsyncClient | None = None,
    allow_empty_portrait: bool = False,
) -> PublishResult:
    try:
        square = _square(images_1x1)
    except ValueError:
        return PublishResult(
            False,
            'MISSING_1X1_IMAGES',
            'Cannot verify all current 1:1 images; re-scan in Qianniu before publishing',
        )
    try:
        portrait = _portrait(images_3x4)
        if not item_id or (
            not allow_empty_portrait
            and not any(slot['url'] for slot in portrait)
        ):
            raise ValueError('Missing product or 3:4 image')
    except ValueError as exc:
        return PublishResult(False, 'INVALID_PAYLOAD', str(exc))
    columns = {
        'images': {'value': square},
        'threeToFourImages': {'value': portrait, 'isAsyncCrop': False},
        'itemId': item_id,
    }
    data = _envelope(
        PUBLISH_PATH, {'itemId': item_id, 'columnsData': [columns]}
    )
    try:
        result = _result(
            await call_mtop(API, '1.0', data, cookies, client=client)
        )
    except QianniuHttpError as exc:
        return PublishResult(False, exc.kind.value, str(exc), exc.kind)
    msg = result.get('msg')
    text = msg.get('text') if isinstance(msg, dict) else None
    return PublishResult(
        True,
        message='商品主图修改成功！' if text == '商品主图修改成功！' else '',
    )


async def read_sucai_tab_num(
    cookies: Mapping[str, str], *, client: httpx.AsyncClient | None = None
) -> MtopResponse:
    data = _envelope(
        '/taobao/manager/async.htm?optType=queryTabNum', {'tab': 'all_sucai'}
    )
    return await call_mtop(API, '1.0', data, cookies, client=client)


@dataclass(frozen=True)
class ItemImages:
    square: list[dict[str, Any]]
    portrait: list[dict[str, Any]]

    def snapshot(
        self, request: WritebackRequest, *, reloaded: bool = False
    ) -> QianniuItemSnapshot:
        square = []
        for slot, entry in enumerate(self.square, 1):
            try:
                width, height = _pix(entry.get('pix'))
            except ValueError:
                width = height = None
            square.append(
                MeasuredSlotImage(
                    url=_cdn(entry['url']),
                    width=width,
                    height=height,
                    slot_index=slot,
                )
            )
        images = []
        for slot, entry in enumerate(self.portrait, 1):
            if entry['url']:
                w, h = _pix(entry['pix'])
                images.append(
                    MeasuredSlotImage(
                        url=_cdn(entry['url']),
                        width=w,
                        height=h,
                        slot_index=slot,
                    )
                )
        return QianniuItemSnapshot(
            store_name=request.store_name,
            item_id=request.item_id,
            images_3_4=tuple(images),
            images_1_1=tuple(square),
            empty_slot_count=MAX_SLOTS - len(images),
            reloaded=reloaded,
        )


async def read_item_images(
    item_id: str,
    cookies: Mapping[str, str],
    *,
    client: httpx.AsyncClient | None = None,
) -> ItemImages:
    data = _envelope(
        TABLE_PATH,
        {
            'tab': 'all_sucai',
            'pagination': {'current': 1, 'pageSize': 20},
            'filtertab': '',
            'filter': {'queryItemId': item_id},
            'table': {},
        },
    )
    result = _result(await call_mtop(API, '1.0', data, cookies, client=client))
    try:
        rows = result['data']['table']['dataSource']
        if not isinstance(rows, list):
            raise TypeError('dataSource is not a list')
        matches = [
            row
            for row in rows
            if isinstance(row, dict) and str(row.get('itemId')) == item_id
        ]
        if len(matches) != 1:
            raise ValueError('Item not found uniquely')
        row = matches[0]
        square = _square(row['images']['value'])
        portrait = row.get('threeToFourImages')
        portrait_values = (
            portrait.get('value') or [] if isinstance(portrait, Mapping) else []
        )
        return ItemImages(square, _portrait(portrait_values))
    except (KeyError, TypeError, ValueError) as exc:
        raise QianniuHttpError(
            'Cannot verify current product and its complete 1:1/3:4 images; check the bound store and re-scan',
            MtopErrorKind.PARSE_ERROR,
        ) from exc


def verify_http_readback(
    before: ItemImages,
    expected: Sequence[Image],
    after: ItemImages,
    *,
    expected_square: Sequence[Image] | None = None,
) -> str | None:
    if expected_square is None:
        if before.square != after.square:
            return '1:1 main images changed'
    else:
        if len(expected_square) != len(after.square):
            return (
                f'1:1 main image count mismatch: expected '
                f'{len(expected_square)}, got {len(after.square)}'
            )
        for slot, (want, actual) in enumerate(
            zip(expected_square, after.square, strict=True), 1
        ):
            a, b = want.get('url', ''), actual.get('url', '')
            if (bool(a) != bool(b)) or (a and _cdn(a) != _cdn(b)):
                return f'1:1 slot {slot} URL mismatch'
            if a and want.get('pix') != actual.get('pix'):
                return f'1:1 slot {slot} pix mismatch'
    for slot, (want, actual) in enumerate(
        zip(expected, after.portrait, strict=True), 1
    ):
        a, b = want['url'], actual['url']
        if (bool(a) != bool(b)) or (a and _cdn(a) != _cdn(b)):
            return f'3:4 slot {slot} URL mismatch'
        if a and want['pix'] != actual['pix']:
            return f'3:4 slot {slot} pix mismatch'
    return None


def _square_readback(
    before: QianniuItemSnapshot | None,
    after: QianniuItemSnapshot,
    expected: Sequence[ExpectedSlotImage],
) -> tuple[tuple[SlotReadbackResult, ...], str | None]:
    observed = after.images_1_1 or ()
    results = []
    for exp in expected:
        idx = exp.slot_index - 1
        img = observed[idx] if 0 <= idx < len(observed) else None
        reason = None
        if not exp.expected_url:
            reason = 'identity_unknown'
        elif img is None:
            reason = 'missing_slot'
        elif img.url != (
            'https:' + exp.expected_url
            if exp.expected_url.startswith('//')
            else exp.expected_url
        ):
            reason = 'wrong_image'
        elif not img.width or img.width != img.height:
            reason = 'non_1_1_ratio'
        elif (
            exp.expected_pix and exp.expected_pix != f'{img.width}x{img.height}'
        ):
            reason = 'pix_mismatch'
        results.append(
            SlotReadbackResult(
                slot_index=exp.slot_index,
                target_aspect='1:1',
                matched=reason is None,
                reason=reason,
                expected_url=exp.expected_url,
                observed_url=img.url if img else None,
                observed_width=img.width if img else None,
                observed_height=img.height if img else None,
                detail=f'1:1 slot {exp.slot_index}: {reason or "matched"}',
            )
        )
    error = next((row.detail for row in results if not row.matched), None)
    if error is None and before is not None and before.images_1_1 is not None:
        baseline = before.images_1_1
        if observed[: len(baseline)] != baseline:
            error = 'Pre-existing 1:1 main images changed'
        elif len(observed) != len(baseline) + len(expected):
            error = '1:1 main image count mismatch'
    return tuple(results), error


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


@dataclass(frozen=True)
class HttpQianniuWritebackTransport:
    cookies_provider: CookieProvider = field(repr=False)
    client: httpx.AsyncClient | None = field(default=None, repr=False)
    page_provider: Callable[[], Awaitable[Any]] | None = field(
        default=None, repr=False
    )

    async def execute(
        self,
        request: WritebackRequest,
        contract: WritebackContract,
        targets: Sequence[WritebackSlotTarget],
    ) -> WritebackOutcome:
        before = after = expected_url = None
        published = False
        expectations: tuple[ExpectedSlotImage, ...] = ()
        evidence: tuple[SlotReadbackResult, ...] = ()
        uploaded: list[str] = []

        def stop(code: WritebackGateCode, detail: str) -> WritebackOutcome:
            locked = code is WritebackGateCode.READBACK_MISMATCH_LOCKED
            unverifiable = code is WritebackGateCode.READBACK_UNAVAILABLE
            state = request.state
            if locked:
                contract._readback_locked_items.add((
                    request.store_id,
                    request.item_id,
                ))
                state = apply_readback(
                    enter_readback(begin_writeback(state)),
                    ReadbackOutcome.MISMATCH,
                )
                detail = f'{READBACK_LOCK_PREFIX} {detail} Inspect Qianniu manually; do not re-upload.'
            elif unverifiable:
                # The publish went through; park in readback_checking so the
                # item cannot be written again and a /readback can finish it.
                state = enter_readback(begin_writeback(state))
                detail = f'{detail} {_hint(code)}'
            else:
                detail = append_manual_fallback(
                    f'{detail} {_hint(code)}', request.item_id, targets
                )
            if uploaded and not published:
                detail = (
                    f'{detail} Orphaned uploads not attached to the item '
                    f'(slot:file_id url): {", ".join(uploaded)}.'
                )
            keep_expectations = locked or unverifiable
            gate = WritebackGate(
                code,
                detail=detail,
                download_path=request.candidate_image_path,
                manual_upload_url=contract.manual_upload_url,
            )
            return WritebackOutcome(
                resolution=GateResolution.HUMAN_REQUIRED,
                item_status=state.status,
                writeback_status=WritebackStatus.READBACK_FAILED
                if locked
                else WritebackStatus.DONE
                if unverifiable
                else WritebackStatus.PENDING_WRITEBACK,
                readback_status=ReadbackStatus.MISMATCH
                if locked
                else ReadbackStatus.NOT_RUN,
                before_snapshot=before,
                after_snapshot=after,
                expected_url=expected_url,
                expected_slots=expectations if keep_expectations else (),
                per_slot=evidence
                or tuple(
                    SlotReadbackResult(
                        slot_index=slot.slot_index,
                        target_aspect=slot.target_aspect,
                        matched=False,
                        reason='http_verification_failed',
                        expected_url=slot.expected_url,
                        detail=detail,
                    )
                    for slot in expectations
                    if locked
                ),
                write_mode='http',
                auto_reupload_allowed=not locked
                and request.auto_reupload_allowed,
                gate=gate,
                error=detail,
                state=state,
            )

        target_keys = [(t.target_aspect, t.slot_index) for t in targets]
        if len(set(target_keys)) != len(target_keys) or any(
            not 1 <= t.slot_index <= MAX_SLOTS for t in targets
        ):
            return stop(
                WritebackGateCode.ITEM_MISMATCH,
                'HTTP preflight: invalid target slots.',
            )
        square_targets = sorted(
            (t for t in targets if t.target_aspect == '1:1'),
            key=lambda t: t.slot_index,
        )
        portrait_targets = [t for t in targets if t.target_aspect != '1:1']
        try:
            cookies = await self.cookies_provider()
            baseline = await read_item_images(
                request.item_id, cookies, client=self.client
            )
            before = baseline.snapshot(request)
            if portrait_targets:
                check = check_prewrite_slots(
                    before,
                    portrait_targets,
                    recorded_slot_occupancy=request.recorded_slot_occupancy,
                    recorded_occupancy_missing=request.recorded_occupancy_missing,
                )
                if not check.ok:
                    return stop(
                        check.gate_code or WritebackGateCode.ITEM_MISMATCH,
                        check.detail or 'HTTP slot preflight failed.',
                    )
                portrait_targets = list(
                    check.resolved_targets or portrait_targets
                )
            square_indices = [t.slot_index for t in square_targets]
            if square_indices:
                expected_sq_slots = list(
                    range(
                        len(baseline.square) + 1,
                        len(baseline.square) + len(square_indices) + 1,
                    )
                )
                if square_indices != expected_sq_slots:
                    return stop(
                        WritebackGateCode.ITEM_MISMATCH,
                        'HTTP preflight: 1:1 target slots must append '
                        'contiguously after existing 1:1 images.',
                    )
            for target in portrait_targets:
                idx = target.slot_index
                if not 1 <= idx <= len(baseline.portrait) or baseline.portrait[idx - 1]['url']:
                    return stop(WritebackGateCode.ITEM_MISMATCH,
                                f'第 {idx} 格 3:4 位置不可写，请重新盘点。')
            new_square = list(baseline.square)
            new_slots = list(baseline.portrait)
            page = None
            if self.page_provider is not None:
                try:
                    page = await self.page_provider()
                except Exception:
                    page = None
            ordered_uploads = [*square_targets, *portrait_targets]
            for target in ordered_uploads:
                idx = target.slot_index
                if page is not None:
                    image = await upload_image_in_page(target.image_path, page)
                else:
                    image = await upload_image(
                        target.image_path, cookies, client=self.client
                    )
                uploaded.append(f'{idx}:{image.file_id} {image.url}')
                if target.target_aspect == '1:1':
                    if image.width != image.height:
                        return stop(
                            WritebackGateCode.ITEM_MISMATCH,
                            'HTTP upload: returned image is not 1:1.',
                        )
                    new_square.append(image.as_slot())
                else:
                    if 4 * image.width != 3 * image.height:
                        return stop(
                            WritebackGateCode.ITEM_MISMATCH,
                            'HTTP upload: returned image is not 3:4.',
                        )
                    new_slots[idx - 1] = image.as_slot()
            fresh = await read_item_images(
                request.item_id, cookies, client=self.client
            )
            if baseline != fresh:
                return stop(
                    WritebackGateCode.ITEM_MISMATCH,
                    'HTTP preflight: existing images changed during upload; no publish attempted.',
                )
            square_expectations = tuple(
                ExpectedSlotImage(
                    slot_index=t.slot_index,
                    expected_url=_cdn(new_square[t.slot_index - 1]['url']),
                    expected_pix=new_square[t.slot_index - 1]['pix'],
                    candidate_id=t.candidate_id,
                    local_path=t.image_path,
                    target_aspect='1:1',
                )
                for t in square_targets
            )
            portrait_expectations = tuple(
                ExpectedSlotImage(
                    slot_index=t.slot_index,
                    expected_url=_cdn(new_slots[t.slot_index - 1]['url']),
                    candidate_id=t.candidate_id,
                    local_path=t.image_path,
                )
                for t in portrait_targets
            )
            expectations = (*portrait_expectations, *square_expectations)
            expected_url = expectations[0].expected_url
            result = await publish_main_images(
                request.item_id,
                new_square,
                new_slots,
                cookies,
                client=self.client,
                allow_empty_portrait=bool(
                    square_targets and not portrait_targets
                ),
            )
            if not result.ok:
                code = _gate_code(result.error_kind)
                if result.error_kind in (
                    MtopErrorKind.NETWORK_ERROR,
                    MtopErrorKind.PARSE_ERROR,
                ):
                    code = WritebackGateCode.READBACK_MISMATCH_LOCKED
                return stop(code, f'HTTP publish: {result.message}.')
            published = True
            observed = await read_item_images(
                request.item_id, cookies, client=self.client
            )
            after = observed.snapshot(request, reloaded=True)
            strict_error = verify_http_readback(
                fresh,
                new_slots,
                observed,
                expected_square=new_square if square_targets else None,
            )
            if portrait_expectations:
                evaluation = verify_readback_slots(
                    after,
                    expected_item_id=request.item_id,
                    expected_store_name=request.store_name,
                    before_snapshot=before,
                    expected_slots=portrait_expectations,
                    tolerance=contract.aspect_tolerance,
                )
                evidence = evaluation.per_slot if strict_error is None else ()
                strict_error = strict_error or evaluation.error
                if evaluation.status is not ReadbackStatus.MATCHED:
                    strict_error = strict_error or 'Slot verification failed.'
            if square_expectations:
                square_evidence, square_error = _square_readback(
                    before, after, square_expectations
                )
                evidence += square_evidence
                strict_error = strict_error or square_error
            if strict_error:
                return stop(
                    WritebackGateCode.READBACK_MISMATCH_LOCKED,
                    strict_error,
                )
        except QianniuHttpError as exc:
            if published and exc.kind in READBACK_RETRYABLE_KINDS:
                return stop(
                    WritebackGateCode.READBACK_UNAVAILABLE,
                    f'HTTP readback: {exc}.',
                )
            code = (
                WritebackGateCode.READBACK_MISMATCH_LOCKED
                if published
                else _gate_code(exc.kind)
            )
            return stop(
                code,
                f'HTTP {"readback" if published else "preflight/upload"}: {exc}.',
            )
        final = apply_readback(
            enter_readback(begin_writeback(request.state)),
            ReadbackOutcome.MATCHED,
        )
        return WritebackOutcome(
            resolution=GateResolution.RESOLVED,
            item_status=WorkbenchItemStatus.DONE,
            writeback_status=WritebackStatus.DONE,
            readback_status=ReadbackStatus.MATCHED,
            before_snapshot=before,
            after_snapshot=after,
            expected_url=expected_url,
            expected_slots=expectations,
            per_slot=evidence,
            write_mode='http',
            auto_reupload_allowed=False,
            state=final,
        )

    async def readback(
        self,
        request: WritebackRequest,
        contract: WritebackContract,
        expected_slots: tuple[ExpectedSlotImage, ...],
        before_snapshot: QianniuItemSnapshot | None = None,
    ) -> WritebackOutcome:
        """Re-read the item over MTOP and verify; never uploads or publishes."""
        checking = (
            request.state
            if request.state.status is WorkbenchItemStatus.READBACK_CHECKING
            else enter_readback(request.state)
        )
        expectations = tuple(expected_slots)
        try:
            cookies = await self.cookies_provider()
            observed = await read_item_images(
                request.item_id, cookies, client=self.client
            )
        except QianniuHttpError as exc:
            gate = WritebackGate(
                WritebackGateCode.READBACK_UNAVAILABLE,
                detail=f'HTTP readback: {exc}. {_hint(WritebackGateCode.READBACK_UNAVAILABLE)}',
                manual_upload_url=contract.manual_upload_url,
            )
            return WritebackOutcome(
                resolution=GateResolution.HUMAN_REQUIRED,
                item_status=request.state.status,
                writeback_status=WritebackStatus.DONE,
                readback_status=ReadbackStatus.NOT_RUN,
                before_snapshot=before_snapshot,
                expected_slots=expectations,
                write_mode=WriteMode.READBACK_ONLY.value,
                auto_reupload_allowed=request.auto_reupload_allowed,
                gate=gate,
                error=gate.detail,
                state=request.state,
            )
        after = observed.snapshot(request, reloaded=True)
        square = tuple(
            exp for exp in expectations if exp.target_aspect == '1:1'
        )
        portrait = tuple(
            exp for exp in expectations if exp.target_aspect != '1:1'
        )
        evidence, error = _square_readback(before_snapshot, after, square)
        if portrait or not square:
            evaluation = verify_readback_slots(
                after,
                expected_item_id=request.item_id,
                expected_store_name=request.store_name,
                before_snapshot=before_snapshot,
                expected_slots=portrait,
                tolerance=contract.aspect_tolerance,
            )
            evidence = (*evaluation.per_slot, *evidence)
            if (
                evaluation.status is not ReadbackStatus.MATCHED
                or evaluation.error
            ):
                error = error or evaluation.error or 'Slot verification failed.'
        elif (
            before_snapshot is not None
            and before_snapshot.images_3_4 != after.images_3_4
        ):
            error = error or 'Pre-existing 3:4 main images changed'
        matched = error is None
        final = apply_readback(
            checking,
            ReadbackOutcome.MATCHED if matched else ReadbackOutcome.MISMATCH,
        )
        key = (request.store_id, request.item_id)
        if matched:
            contract._readback_locked_items.discard(key)
            return WritebackOutcome(
                resolution=GateResolution.RESOLVED,
                item_status=final.status,
                writeback_status=WritebackStatus.DONE,
                readback_status=ReadbackStatus.MATCHED,
                before_snapshot=before_snapshot,
                after_snapshot=after,
                expected_url=expectations[0].expected_url
                if expectations
                else None,
                expected_slots=expectations,
                per_slot=evidence,
                write_mode=WriteMode.READBACK_ONLY.value,
                auto_reupload_allowed=False,
                state=final,
            )
        contract._readback_locked_items.add(key)
        detail = f'{READBACK_LOCK_PREFIX} {error} Inspect Qianniu manually; do not re-upload.'
        return WritebackOutcome(
            resolution=GateResolution.HUMAN_REQUIRED,
            item_status=final.status,
            writeback_status=WritebackStatus.READBACK_FAILED,
            readback_status=ReadbackStatus.MISMATCH,
            before_snapshot=before_snapshot,
            after_snapshot=after,
            expected_url=expectations[0].expected_url if expectations else None,
            expected_slots=expectations,
            per_slot=evidence,
            write_mode=WriteMode.READBACK_ONLY.value,
            auto_reupload_allowed=False,
            gate=WritebackGate(
                WritebackGateCode.READBACK_MISMATCH_LOCKED,
                detail=detail,
                download_path=request.candidate_image_path,
                manual_upload_url=contract.manual_upload_url,
            ),
            error=detail,
            state=final,
        )


def _extract_http_cookies(
    records: Iterable[Mapping[str, Any]], *, now: float | None = None
) -> dict[str, str]:
    current = time.time() if now is None else now
    jar: dict[str, str] = {}
    for record in records:
        domain = str(record.get('domain') or '').lower()
        name = record.get('name')
        value = record.get('value')
        expires = record.get('expires', -1)
        partition = record.get('partitionKey')
        # A partitioned cookie (Chrome's ``partitionKey`` origin string) still
        # authenticates the request that carries it; only an *opaque* partition
        # is unusable outside the browser. Taobao's ``_m_h5_tk`` mtop token
        # ships partitioned, so filtering on any partitionKey at all silently
        # dropped the token this channel needs.
        if isinstance(partition, dict) and record.get('partitionKeyOpaque'):
            continue
        if (
            domain not in ('.taobao.com', 'taobao.com')
            or record.get('path') != '/'
            or not isinstance(name, str)
            or not name
            or not isinstance(value, str)
            or not value
            or (
                isinstance(expires, (int, float))
                and expires > 0
                and expires <= current
            )
        ):
            continue
        jar[name] = value
    return jar


def _has_required_http_cookies(jar: Mapping[str, str]) -> bool:
    return all(bool(jar.get(name)) for name in SESSION_NAMES)


def http_contract(store: Any, platform: str, manager: Any) -> WritebackContract:
    async def cookies() -> Mapping[str, str]:
        from app.browser import cookie_vault, taobao_auth  # noqa: PLC0415
        from app.browser.chrome import PROFILES_DIR  # noqa: PLC0415
        from app.browser.wrapper import store_slug  # noqa: PLC0415

        external = getattr(manager, 'is_external_session', None)
        source_fn = getattr(manager, 'active_session_source', None)
        if (
            getattr(store, 'external_cdp_port', None)
            or (callable(external) and external(store.id))
            or (callable(source_fn) and source_fn(store.id) == 'external')
        ):
            return {}
        spec = taobao_auth.platform_of(platform, 'seller')
        if spec is None:
            return {}
        vault = cookie_vault.CookieVault(PROFILES_DIR)
        profile = PROFILES_DIR / store_slug(store.name, store.id)
        try:
            records = await vault.load(profile, spec)
        except (ValueError, cookie_vault.VaultUnavailableError):
            records = []
        jar = _extract_http_cookies(records)
        if _has_required_http_cookies(jar):
            return jar
        get_browser = getattr(manager, 'get_browser', None)
        if (
            callable(source_fn)
            and source_fn(store.id) == 'managed'
            and callable(get_browser)
        ):
            browser = get_browser(store.id)
            contexts = getattr(browser, 'contexts', None) or ()
            if contexts:
                try:
                    live = await contexts[0].cookies()
                except Exception:
                    live = []
                live_jar = _extract_http_cookies(live)
                if _has_required_http_cookies(live_jar):
                    try:
                        await vault.save(profile, spec, live)
                    except (ValueError, cookie_vault.VaultUnavailableError):
                        pass
                    return live_jar
        if not _has_required_http_cookies(jar):
            page = await page_for_upload()
            if page is not None:
                try:
                    live = await page.context.cookies()
                except Exception:
                    live = []
                live_jar = _extract_http_cookies(live)
                if _has_required_http_cookies(live_jar):
                    try:
                        await vault.save(profile, spec, live)
                    except (ValueError, cookie_vault.VaultUnavailableError):
                        pass
                    return live_jar
        return jar

    async def page_for_upload() -> Any:
        """Return a logged-in page whose JS context carries the browser fingerprint.

        The raw-HTTPS upload is answered with ``RGV587`` (``FAIL_SYS_USER_VALIDATE``)
        because a bare HTTP client has no fingerprint, TLS profile, or page
        origin. Issuing the identical multipart POST from the bound page's own
        context is accepted, so the transport uploads there when a managed
        browser is live and falls back to ``upload_image`` otherwise.
        """
        source_fn = getattr(manager, 'active_session_source', None)
        source = source_fn(store.id) if callable(source_fn) else 'none'
        if source != 'managed':
            logger.info(
                'HTTP upload falls back to raw HTTP: session source is %r '
                '(no browser page to borrow a fingerprint from)',
                source,
            )
            return None
        get_browser = getattr(manager, 'get_browser', None)
        browser = get_browser(store.id) if callable(get_browser) else None
        get_context = getattr(manager, 'get_context', None)
        context = get_context(store.id) if callable(get_context) else None
        if context is None:
            contexts = getattr(browser, 'contexts', None) or ()
            context = contexts[0] if contexts else None
        if context is None:
            logger.info(
                'HTTP upload falls back: managed browser has no context'
            )
            return None
        pages = list(getattr(context, 'pages', None) or ())
        # Prefer a seller-center tab: the upload must run on a taobao.com
        # origin so the request carries that origin's cookies and fingerprint.
        # Never navigate an existing tab the user may be working in; when no
        # Taobao/Tmall tab is open, open a fresh one on the Qianniu home page.
        for page in pages:
            url = str(getattr(page, 'url', '') or '')
            if 'myseller.taobao.com' in url or 'qn.taobao.com' in url:
                return page
        for page in pages:
            url = str(getattr(page, 'url', '') or '')
            if '.taobao.com' in url or '.tmall.com' in url:
                return page
        try:
            page = await context.new_page()
            await page.goto(
                'https://myseller.taobao.com/home.htm',
                wait_until='domcontentloaded',
                timeout=45000,
            )
            return page
        except Exception:
            logger.info(
                'HTTP upload falls back: no taobao tab and a fresh one could '
                'not be opened'
            )
            return None

    return WritebackContract(
        channel='http',
        http_transport=HttpQianniuWritebackTransport(
            cookies, page_provider=page_for_upload
        ),
    )
