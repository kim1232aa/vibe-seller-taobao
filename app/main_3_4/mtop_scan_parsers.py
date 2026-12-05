"""Pure MTOP response, table, pagination, and row parsers for 3:4 scans."""

from __future__ import annotations

from collections.abc import Mapping
import json
import re
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.main_3_4.http_mtop import (
    MtopErrorKind,
    MtopResponse,
    classify_mtop_response,
    parse_jsonp_or_json,
    response_block,
)
from app.main_3_4.scanner import (
    MAX_MAIN_3_4_SLOTS,
    PageShapeUnexpectedError,
    PaginationInfo,
    ScanAnomaly,
    ScanErrorCode,
    Scanned34Image,
    ScannedPageResult,
    ScannedWorkbenchItem,
    strip_image_thumbnail_suffix,
)
from app.main_3_4.slot_state import SlotOccupancy
from app.main_3_4.state import WorkbenchItemStatus

_PIX_RE = re.compile(r'([1-9][0-9]{0,5})x([1-9][0-9]{0,5})')
_DIM_RE = re.compile(r'[1-9][0-9]{0,5}')
_ITEM_ID_LINE_RE = re.compile(r'^ID[:：]\s*[A-Za-z0-9_-]*$', re.IGNORECASE)


def _shape_error(page: int, reason: str) -> ScannedPageResult:
    return ScannedPageResult(
        error=PageShapeUnexpectedError(
            'Malformed all_sucai MTOP list response',
            evidence=f'MTOP page {page}: {reason}',
        )
    )


def _object(value: object, name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f'{name} must be an object')
    return value


def _number(value: object, name: str) -> int:
    if isinstance(value, str) and re.fullmatch(r'[0-9]{1,16}', value):
        value = int(value)
    if type(value) is not int or value < 0:
        raise ValueError(f'{name} must be a non-negative integer')
    return value


def _pos_dim(value: object) -> int | None:
    if type(value) is int and 1 <= value <= 999999:
        return value
    if isinstance(value, str) and _DIM_RE.fullmatch(value.strip()):
        return int(value.strip())
    return None


def _dimensions(entry: Mapping[str, Any]) -> tuple[int | None, int | None]:
    pix = entry.get('pix')
    if isinstance(pix, str) and (m := _PIX_RE.fullmatch(pix.strip())):
        return int(m[1]), int(m[2])
    w, h = _pos_dim(entry.get('width')), _pos_dim(entry.get('height'))
    return (w, h) if w is not None and h is not None else (None, None)


def _pagination(
    data: dict[str, Any], table: dict[str, Any], page: int, page_size: int
) -> PaginationInfo:
    sources = [table] + [
        raw
        for node in (data, table)
        if isinstance(raw := node.get('pagination'), dict)
    ]
    totals = set()
    for src in sources:
        if 'total' in src:
            totals.add(_number(src['total'], 'total'))
        for key, req_val in (('current', page), ('pageSize', page_size)):
            if key in src and _number(src[key], key) != req_val:
                raise ValueError(f'Response {key} does not match the request')
    if len(totals) != 1:
        raise ValueError('Response must supply a consistent total')
    total = totals.pop()
    pages = (total + page_size - 1) // page_size
    if page > max(1, pages):
        raise ValueError('Requested page is beyond the response total')
    return PaginationInfo(
        total,
        page,
        page_size,
        pages,
        page < pages,
        page + 1 if page < pages else None,
    )


def _column_images(
    row: dict[str, Any], name: str, *, required: bool = True
) -> list[Any]:
    if name not in row:
        if required:
            raise ValueError(f'Missing {name} column')
        return []
    col = row[name]
    if col is None:
        return []
    values = _object(col, name).get('value')
    if values is None:
        return []
    if not isinstance(values, list) or len(values) > MAX_MAIN_3_4_SLOTS:
        raise ValueError(f'{name}.value must have at most 5 slots')
    return values


def _image_url(entry: object) -> str:
    raw = _object(entry, 'Image slot').get('url')
    if raw == '':
        return ''
    if not isinstance(raw, str) or raw != raw.strip():
        raise ValueError('Invalid image URL')
    try:
        parts = urlsplit(f'https:{raw}' if raw.startswith('//') else raw)
    except ValueError:
        raise ValueError('Invalid image URL') from None
    if (
        parts.scheme not in ('http', 'https')
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or any(ord(char) <= 32 for char in raw)
    ):
        raise ValueError('Invalid image URL')
    return raw


def _extract_text(entry: object) -> str:
    raw = (
        entry.get('text') or entry.get('value') or entry.get('title')
        if isinstance(entry, dict)
        else entry
    )
    if not isinstance(raw, str):
        return ''
    clean = ' '.join(raw.split())
    return '' if not clean or _ITEM_ID_LINE_RE.fullmatch(clean) else clean


def _title(row: dict[str, Any]) -> str:
    candidates: list[object] = [row.get('title'), row.get('itemTitle')]
    item_desc = row.get('itemDesc')
    if isinstance(item_desc, dict):
        if isinstance(desc := item_desc.get('desc'), list):
            candidates.extend(desc)
        candidates.append(item_desc)
    else:
        candidates.append(item_desc)
    for cand in candidates:
        if clean := _extract_text(cand):
            return clean
    return ''


def _read_item(
    raw: object, index: int, *, shelf_status: str | None = None
) -> tuple[ScannedWorkbenchItem, ScanAnomaly | None]:
    row = _object(raw, 'Item row')
    raw_id = row.get('itemId')
    if type(raw_id) is int and raw_id > 0:
        raw_id = str(raw_id)
    if not isinstance(raw_id, str) or not re.fullmatch(
        r'[A-Za-z0-9_-]+', raw_id
    ):
        raise ValueError('Invalid itemId')

    sources = [
        strip_image_thumbnail_suffix(url)
        for image in _column_images(row, 'images', required=True)
        if image is not None and (url := _image_url(image))
    ]
    portrait = _column_images(row, 'threeToFourImages', required=False)
    occupancy = []
    images = []
    for slot in range(1, MAX_MAIN_3_4_SLOTS + 1):
        entry = portrait[slot - 1] if slot <= len(portrait) else None
        if entry is None or not (url := _image_url(entry)):
            occupancy.append(SlotOccupancy(slot_index=slot, occupied=False))
            continue
        width, height = _dimensions(entry)
        original = strip_image_thumbnail_suffix(url)
        images.append(Scanned34Image(original, width, height, url, slot))
        occupancy.append(
            SlotOccupancy(slot, True, original, width, height, url)
        )

    anomaly = (
        None
        if sources
        else ScanAnomaly(
            raw_id, index, 'ZERO_1_1_IMAGES', 'Item has no source 1:1 images'
        )
    )
    empty = MAX_MAIN_3_4_SLOTS - len(images)
    status = (
        WorkbenchItemStatus.MISSING_3_4 if empty else WorkbenchItemStatus.DONE
    )
    return ScannedWorkbenchItem(
        raw_id,
        _title(row),
        sources,
        images,
        empty,
        status.value,
        [anomaly.anomaly_type] if anomaly else [],
        occupancy,
        shelf_status=shelf_status,
    ), anomaly


def _read_table(
    raw: object, page: int, page_size: int, *, shelf_status: str | None = None
) -> ScannedPageResult:
    try:
        res = _object(
            json.loads(raw) if isinstance(raw, str) else raw, 'MTOP result'
        )
    except ValueError:
        return _shape_error(page, 'Missing or invalid MTOP business result')
    block = response_block(
        200, '', {**res, 'message': res.get('message') or res.get('msg')}
    )
    if block is not None or res.get('success') is not True:
        return _err(block or MtopErrorKind.API_ERROR, page)
    try:
        data = _object(res.get('data'), 'MTOP business data')
        table = _object(data.get('table'), 'table')
        pag = _pagination(data, table, page, page_size)
        rows = table.get('dataSource')
        exp = min(page_size, pag.total_items - (page - 1) * page_size)
        if not isinstance(rows, list) or len(rows) != exp:
            raise ValueError('Table row count does not match pagination')
    except ValueError as exc:
        return _shape_error(page, str(exc))

    items, anomalies, seen = [], [], set()
    for index, row in enumerate(rows):
        try:
            item, anomaly = _read_item(row, index, shelf_status=shelf_status)
        except ValueError as exc:
            return _shape_error(page, f'Row {index + 1}: {exc}')
        if item.item_id in seen:
            return _shape_error(page, 'Duplicate itemId within the page')
        seen.add(item.item_id)
        items.append(item)
        if anomaly is not None:
            anomalies.append(anomaly)
    return ScannedPageResult(items, pag, anomalies)


_JS_ERROR_KINDS = {
    'human_required': MtopErrorKind.HUMAN_REQUIRED,
    'session_unavailable': MtopErrorKind.SESSION_EXPIRED,
    'network_error': MtopErrorKind.NETWORK_ERROR,
}


def _error_from_js_tag(tag: str, page: int) -> ScannedPageResult:
    if tag == 'parse_error':
        return _shape_error(page, 'Malformed page MTOP response')
    from app.main_3_4.mtop_scan_transport import MtopScanError  # noqa: PLC0415

    if tag == 'sdk_unavailable':
        err = MtopScanError(
            MtopErrorKind.API_ERROR,
            page,
            code_override=ScanErrorCode.SDK_UNAVAILABLE,
            message_override='Qianniu page MTOP SDK is unavailable',
        )
        return ScannedPageResult(error=err)
    kind = _JS_ERROR_KINDS.get(tag, MtopErrorKind.API_ERROR)
    return ScannedPageResult(error=MtopScanError(kind, page))


def _err(kind: MtopErrorKind, page: int) -> ScannedPageResult:
    from app.main_3_4.mtop_scan_transport import MtopScanError  # noqa: PLC0415

    return ScannedPageResult(error=MtopScanError(kind, page))


def _classify_mtop_body(
    status: int,
    body: Mapping[str, Any],
    page: int,
    page_size: int,
    shelf: str | None,
) -> ScannedPageResult:
    res = classify_mtop_response(httpx.Response(status, json=dict(body)))
    if res.error_kind is not None:
        return _err(res.error_kind, page)
    return _read_table(
        _unwrap_mtop_data(res.data), page, page_size, shelf_status=shelf
    )


def _interpret_http_envelope(
    status: int, body: Any, page: int, page_size: int, shelf: str | None
) -> ScannedPageResult:
    if isinstance(body, str):
        try:
            body = parse_jsonp_or_json(body)
        except ValueError:
            body = None
    if kind := response_block(status, '', body):
        return _err(kind, page)
    if 300 <= status < 400:
        return _err(MtopErrorKind.SESSION_EXPIRED, page)
    if not status or status >= 500:
        return _err(MtopErrorKind.NETWORK_ERROR, page)
    if isinstance(body, dict) and 'ret' in body:
        return _classify_mtop_body(status, body, page, page_size, shelf)
    if not 200 <= status < 300:
        return _err(MtopErrorKind.API_ERROR, page)
    if isinstance(body, dict):
        payload = (
            body.get('result')
            if 'result' in body and 'success' not in body
            else body
        )
        return _read_table(payload, page, page_size, shelf_status=shelf)
    return _shape_error(page, 'Malformed page MTOP response body')


def _interpret_executor_output(
    raw: Any, page: int, page_size: int, *, shelf_status: str | None = None
) -> ScannedPageResult:
    if isinstance(raw, MtopResponse):
        if raw.error_kind is not None:
            return _err(raw.error_kind, page)
        return _read_table(
            _unwrap_mtop_data(raw.data),
            page,
            page_size,
            shelf_status=shelf_status,
        )
    if not isinstance(raw, Mapping):
        return _shape_error(page, 'Malformed MTOP executor response')
    if isinstance(err_tag := raw.get('error'), str) and err_tag:
        return _error_from_js_tag(err_tag, page)
    if 'status' in raw and type(raw['status']) is int:
        return _interpret_http_envelope(
            raw['status'], raw.get('body'), page, page_size, shelf_status
        )
    if kind := response_block(200, '', dict(raw)):
        return _err(kind, page)
    if 'ret' in raw:
        return _classify_mtop_body(200, raw, page, page_size, shelf_status)
    if 'error_kind' in raw:
        ek = raw.get('error_kind')
        if ek is not None:
            valid = {m.value for m in MtopErrorKind}
            resolved = (
                ek
                if isinstance(ek, MtopErrorKind)
                else MtopErrorKind(str(ek))
                if str(ek) in valid
                else MtopErrorKind.API_ERROR
            )
            return _err(resolved, page)
        data = raw.get('data')
        inner = _unwrap_mtop_data(data) if isinstance(data, Mapping) else None
        return _read_table(inner, page, page_size, shelf_status=shelf_status)
    if 'success' in raw or 'data' in raw:
        return _read_table(
            dict(raw), page, page_size, shelf_status=shelf_status
        )
    return _shape_error(page, 'Unexpected MTOP executor mapping')


def _unwrap_mtop_data(data: Mapping[str, Any]) -> object:
    if 'result' in data:
        return data.get('result')
    return {'success': True, 'data': dict(data)} if 'table' in data else None
