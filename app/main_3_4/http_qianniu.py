"""Opt-in Qianniu upload, publish, and read-only verification."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
import json
import mimetypes
from pathlib import Path
import re
import time
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.main_3_4.http_mtop import (
    MtopErrorKind,
    MtopResponse,
    call_mtop,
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
)
from app.taobao_publish.submit_contract import GateResolution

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
    return UploadedImage(url, pix, width, height, name, size, file_id)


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
    try:
        async with httpx.AsyncClient(trust_env=False) as default_client:
            response = await (client or default_client).post(
                UPLOAD_URL,
                params=params,
                headers={
                    'Cookie': f'cookie2={cookies["cookie2"]}',
                    'Origin': 'https://market.m.taobao.com',
                },
                files={'file': (path.name, content, mime)},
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
        if not item_id or not any(slot['url'] for slot in portrait):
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
        return ItemImages(
            square, _portrait([] if portrait is None else portrait['value'])
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise QianniuHttpError(
            'Cannot verify current product and its complete 1:1/3:4 images; check the bound store and re-scan',
            MtopErrorKind.PARSE_ERROR,
        ) from exc


def verify_http_readback(
    before: ItemImages, expected: Sequence[Image], after: ItemImages
) -> str | None:
    if before.square != after.square:
        return '1:1 main images changed'
    for slot, (want, actual) in enumerate(
        zip(expected, after.portrait, strict=True), 1
    ):
        a, b = want['url'], actual['url']
        if (bool(a) != bool(b)) or (a and _cdn(a) != _cdn(b)):
            return f'3:4 slot {slot} URL mismatch'
        if a and want['pix'] != actual['pix']:
            return f'3:4 slot {slot} pix mismatch'
    return None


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
    return 'Check the product and its current slots in Qianniu before trying again.'


@dataclass(frozen=True)
class HttpQianniuWritebackTransport:
    cookies_provider: CookieProvider = field(repr=False)
    client: httpx.AsyncClient | None = field(default=None, repr=False)

    async def execute(
        self,
        request: WritebackRequest,
        contract: WritebackContract,
        targets: Sequence[WritebackSlotTarget],
    ) -> WritebackOutcome:
        before = after = expected_url = None
        writing = False
        expectations = ()
        evidence = ()

        def stop(code: WritebackGateCode, detail: str) -> WritebackOutcome:
            locked = code is WritebackGateCode.READBACK_MISMATCH_LOCKED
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
            else:
                detail = f'{detail} {_hint(code)}'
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
                else WritebackStatus.PENDING_WRITEBACK,
                readback_status=ReadbackStatus.MISMATCH
                if locked
                else ReadbackStatus.NOT_RUN,
                before_snapshot=before,
                after_snapshot=after,
                expected_url=expected_url,
                expected_slots=expectations if locked else (),
                per_slot=evidence
                or tuple(
                    SlotReadbackResult(
                        slot_index=slot.slot_index,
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

        indices = [target.slot_index for target in targets]
        if len(set(indices)) != len(indices) or any(
            not 1 <= idx <= MAX_SLOTS for idx in indices
        ):
            return stop(
                WritebackGateCode.ITEM_MISMATCH,
                'HTTP preflight: invalid target slots.',
            )
        try:
            cookies = await self.cookies_provider()
            baseline = await read_item_images(
                request.item_id, cookies, client=self.client
            )
            before = baseline.snapshot(request)
            check = check_prewrite_slots(
                before,
                targets,
                recorded_slot_occupancy=request.recorded_slot_occupancy,
                recorded_occupancy_missing=request.recorded_occupancy_missing,
            )
            if not check.ok:
                return stop(
                    check.gate_code or WritebackGateCode.ITEM_MISMATCH,
                    check.detail or 'HTTP slot preflight failed.',
                )
            targets = check.resolved_targets or tuple(targets)
            indices = [target.slot_index for target in targets]
            if any(
                idx > len(baseline.square) or baseline.portrait[idx - 1]['url']
                for idx in indices
            ):
                return stop(
                    WritebackGateCode.ITEM_MISMATCH,
                    'HTTP preflight: target slot is occupied or has no matching 1:1 source.',
                )
            if max(indices) > 1 and any(
                not baseline.portrait[i - 1]['url'] and i not in indices
                for i in range(1, max(indices))
            ):
                return stop(
                    WritebackGateCode.ITEM_MISMATCH,
                    'HTTP preflight: cannot preserve a gap before a target slot.',
                )
            new_slots = list(baseline.portrait)
            for target in targets:
                idx = target.slot_index
                image = await upload_image(
                    target.image_path, cookies, client=self.client
                )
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
            expectations = tuple(
                ExpectedSlotImage(
                    slot_index=t.slot_index,
                    expected_url=_cdn(new_slots[t.slot_index - 1]['url']),
                    candidate_id=t.candidate_id,
                    local_path=t.image_path,
                )
                for t in targets
            )
            expected_url = expectations[0].expected_url
            writing = True
            result = await publish_main_images(
                request.item_id,
                fresh.square,
                new_slots,
                cookies,
                client=self.client,
            )
            if not result.ok:
                code = _gate_code(result.error_kind)
                if result.error_kind in (
                    MtopErrorKind.NETWORK_ERROR,
                    MtopErrorKind.PARSE_ERROR,
                ):
                    code = WritebackGateCode.READBACK_MISMATCH_LOCKED
                return stop(code, f'HTTP publish: {result.message}.')
            observed = await read_item_images(
                request.item_id, cookies, client=self.client
            )
            after = observed.snapshot(request, reloaded=True)
            evaluation = verify_readback_slots(
                after,
                expected_item_id=request.item_id,
                expected_store_name=request.store_name,
                before_snapshot=before,
                expected_slots=expectations,
                tolerance=contract.aspect_tolerance,
            )
            strict_error = verify_http_readback(fresh, new_slots, observed)
            evidence = evaluation.per_slot if strict_error is None else ()
            error = strict_error or evaluation.error
            if error or evaluation.status is not ReadbackStatus.MATCHED:
                return stop(
                    WritebackGateCode.READBACK_MISMATCH_LOCKED,
                    error or 'Slot verification failed.',
                )
        except QianniuHttpError as exc:
            code = (
                WritebackGateCode.READBACK_MISMATCH_LOCKED
                if writing
                else _gate_code(exc.kind)
            )
            return stop(
                code,
                f'HTTP {"readback" if writing else "preflight/upload"}: {exc}.',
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


def http_contract(store: Any, platform: str, manager: Any) -> WritebackContract:
    async def cookies() -> Mapping[str, str]:
        from app.browser import cookie_vault, taobao_auth  # noqa: PLC0415
        from app.browser.chrome import PROFILES_DIR  # noqa: PLC0415
        from app.browser.wrapper import store_slug  # noqa: PLC0415
        from app.main_3_4.http_mtop import SESSION_NAMES  # noqa: PLC0415

        external = getattr(manager, 'is_external_session', None)
        if getattr(store, 'external_cdp_port', None) or (
            callable(external) and external(store.id)
        ):
            return {}
        spec = taobao_auth.platform_of(platform, 'seller')
        if spec is None:
            return {}
        try:
            profile = PROFILES_DIR / store_slug(store.name, store.id)
            records = await cookie_vault.CookieVault(PROFILES_DIR).load(
                profile, spec
            )
        except (ValueError, cookie_vault.VaultUnavailableError):
            return {}
        now = time.time()
        return {
            record['name']: record['value']
            for record in records
            if record.get('name') in SESSION_NAMES
            and record.get('domain') == '.taobao.com'
            and record.get('path') == '/'
            and not record.get('partitionKey')
            and (record.get('expires', -1) <= 0 or record['expires'] > now)
        }

    return WritebackContract(
        channel='http', http_transport=HttpQianniuWritebackTransport(cookies)
    )
