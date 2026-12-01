"""Read Qianniu all_sucai inventory via cookie MTOP or in-page window.lib.mtop."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
import inspect
import json
import re
from typing import Any, Protocol, runtime_checkable
from urllib.parse import urlsplit

import httpx

from app.main_3_4.http_mtop import (
    APP_KEY,
    MtopErrorKind,
    MtopResponse,
    call_mtop,
    classify_mtop_response,
    parse_jsonp_or_json,
    response_block,
    serialize_mtop_data,
)
from app.main_3_4.scanner import (
    MAX_MAIN_3_4_SLOTS,
    PageShapeUnexpectedError,
    PaginationInfo,
    ScanAnomaly,
    ScanError,
    ScanErrorCode,
    Scanned34Image,
    ScannedPageResult,
    ScannedWorkbenchItem,
    strip_image_thumbnail_suffix,
)
from app.main_3_4.slot_state import SlotOccupancy
from app.main_3_4.state import WorkbenchItemStatus

_API = 'mtop.taobao.sell.pc.manage.async'
_TABLE_PATH = '/taobao/manager/table.htm'
_DEFAULT_PAGE_SIZE = 20
_DEFAULT_MAX_PAGES = 500
DEFAULT_MTOP_PAGE_DELAY_S = 0.35
_PIX_RE = re.compile(r'([1-9][0-9]{0,5})x([1-9][0-9]{0,5})')
_DIM_RE = re.compile(r'[1-9][0-9]{0,5}')
_ITEM_ID_LINE_RE = re.compile(r'^ID[:：]\s*[A-Za-z0-9_-]*$', re.IGNORECASE)

VALID_SUCAI_TABS = frozenset({'all_sucai', 'on_sale_sucai', 'in_stock_sucai'})
TAB_TO_SHELF_STATUS = {
    'on_sale_sucai': 'on_sale',
    'in_stock_sucai': 'in_stock',
}


@runtime_checkable
class MtopExecutor(Protocol):
    """Single-attempt async executor returning an MTOP response or page envelope."""

    async def call_async(self, data_dict: Mapping[str, Any]) -> Any: ...


_LOGIN_KINDS = frozenset({
    MtopErrorKind.MISSING_SESSION_COOKIE,
    MtopErrorKind.SESSION_EXPIRED,
    MtopErrorKind.TOKEN_EXPIRED,
})


def _error_meta(kind: MtopErrorKind) -> tuple[ScanErrorCode, str]:
    if kind is MtopErrorKind.HUMAN_REQUIRED:
        return (
            ScanErrorCode.HUMAN_REQUIRED,
            'Complete verification manually in the bound Qianniu session',
        )
    if kind in _LOGIN_KINDS:
        return (
            ScanErrorCode.LOGIN_REQUIRED,
            'Bound Qianniu session is missing or expired',
        )
    if kind is MtopErrorKind.PARSE_ERROR:
        return (
            ScanErrorCode.PAGE_SHAPE_UNEXPECTED,
            'Malformed Qianniu MTOP response',
        )
    return ScanErrorCode.MTOP_ERROR, 'Qianniu MTOP list request failed'


class MtopScanError(ScanError):
    """Preserve the MTOP failure category without leaking cookies or bodies."""

    def __init__(
        self,
        kind: MtopErrorKind,
        page: int,
        *,
        code_override: ScanErrorCode | None = None,
        message_override: str | None = None,
    ) -> None:
        code, message = _error_meta(kind)
        if code_override is not None:
            code = code_override
            message = message_override or 'Qianniu page MTOP SDK is unavailable'
        super().__init__(
            code, message, evidence=f'{message} (page={page}; {kind.value})'
        )
        self.kind = kind


@dataclass(frozen=True)
class ProgressiveScanResult:
    """Result of scanning pages incrementally with optional per-page persist."""

    items: list[ScannedWorkbenchItem] = field(default_factory=list)
    pagination: PaginationInfo | None = None
    anomalies: list[ScanAnomaly] = field(default_factory=list)
    error: ScanError | None = None
    start_page: int = 1
    last_completed_page: int | None = None
    next_page: int | None = None
    total_items: int | None = None
    pages_scanned: int = 0
    complete_from_page_one: bool = False

    @property
    def ok(self) -> bool:
        return self.error is None


_PAGE_MTOP_TEMPLATE = r"""(async (params) => {
  const origin = location.origin;
  const host = (location.hostname || '').toLowerCase();
  if (/^login(?:\.m|myseller)?\.taobao\.com$/i.test(host)) return {error: 'session_unavailable'};
  if (!['https://qn.taobao.com', 'https://myseller.taobao.com'].includes(origin)) return {error: 'sdk_unavailable'};
  const bodyText = document.body ? (document.body.innerText || '') : '';
  if (document.querySelector('#login, #login-box, .login-box') ||
      bodyText.includes('亲，请登录') || bodyText.includes('密码登录') || bodyText.includes('扫码登录')) {
    return {error: 'session_unavailable'};
  }
  const chal = [...document.querySelectorAll('#baxia-dialog-content, #nc_1_wrapper, iframe[src*="/punish"]')].some(
    el => el.getClientRects().length > 0
  );
  if (/\b(?:punish|captcha|verify)\b|__x5sec/i.test(location.pathname) || chal) return {error: 'human_required'};
  const target = new URL(params.url), mtop = window.lib?.mtop;
  if (typeof mtop !== 'function') return {error: 'sdk_unavailable'};
  const req = mtop({
    api: params.api, v: params.v, appKey: params.appKey, type: 'post',
    dataType: 'json', data: JSON.stringify(params.data), ttid: '11320@taobao_WEB_9.9.99',
  });
  if (typeof req?.__getTokenFromCookie !== 'function' || typeof req?.__processRequestUrl !== 'function') {
    return {error: 'sdk_unavailable'};
  }
  req.options = {H5Request: true, postJSON: true, prefix: 'h5api', subDomain: 'm', mainDomain: 'taobao.com'};
  try {
    await req.__getTokenFromCookie();
    req.__processRequestUrl(() => {});
    const {path, querystring, postdata} = req.options;
    if (new URL(path, origin).href !== target.href || !querystring?.sign || postdata?.data !== req.params.data) {
      return {error: 'sdk_unavailable'};
    }
    target.search = new URLSearchParams(querystring);
    const resp = await fetch(target, {
      method: 'POST', credentials: 'include', redirect: 'manual', cache: 'no-store',
      headers: {Accept: 'application/json', 'Content-Type': 'application/x-www-form-urlencoded'},
      body: new URLSearchParams({data: postdata.data}), signal: AbortSignal.timeout(15000),
    });
    if (resp.type === 'opaqueredirect') return {status: 302, body: null};
    const text = await resp.text();
    try {
      return {status: resp.status, body: JSON.parse(text)};
    } catch {
      if (/baxia-dialog-content|nc_1_wrapper|FAIL_SYS_USER_VALIDATE|RGV587|punish/i.test(text)) {
        return {error: 'human_required'};
      }
      if (/loginmyseller\.taobao\.com|login\.taobao\.com|login-box|扫码登录|密码登录/i.test(text)) {
        return {error: 'session_unavailable'};
      }
      return {status: resp.status, body: null};
    }
  } catch {
    return {error: 'network_error'};
  }
})(__PARAMS__)"""


def build_page_mtop_script(
    data_dict: Mapping[str, Any],
    *,
    api: str = _API,
    version: str = '1.0',
    app_key: str = APP_KEY,
) -> str:
    """Build a single-argument IIFE for in-page ``window.lib.mtop`` POST."""
    params_json = json.dumps(
        {
            'url': f'https://h5api.m.taobao.com/h5/{api}/{version}/',
            'api': api,
            'v': version,
            'appKey': app_key,
            'data': dict(data_dict),
        },
        ensure_ascii=False,
        separators=(',', ':'),
        allow_nan=False,
    )
    return _PAGE_MTOP_TEMPLATE.replace('__PARAMS__', params_json)


@dataclass
class CookieMtopExecutor:
    """Single-attempt cookie-signed MTOP executor for managed stores."""

    cookies: Mapping[str, str] = field(repr=False)
    client: httpx.AsyncClient | None = field(default=None, repr=False)

    async def call_async(self, data_dict: Mapping[str, Any]) -> MtopResponse:
        return await call_mtop(
            _API, '1.0', data_dict, self.cookies, client=self.client
        )


@dataclass
class PageMtopExecutor:
    """In-page ``window.lib.mtop`` executor; never reads or exports cookies."""

    driver_or_page: Any = field(repr=False)
    saw_empty_stub_eval: bool = field(default=False, init=False)

    async def call_async(self, data_dict: Mapping[str, Any]) -> Any:
        script = build_page_mtop_script(data_dict)
        eval_fn = getattr(self.driver_or_page, 'evaluate', None)
        if not callable(eval_fn):
            return {'error': 'sdk_unavailable'}
        try:
            res = eval_fn(script)
            raw = await res if inspect.isawaitable(res) else res
        except Exception:
            return {'error': 'network_error'}
        if raw == '':
            self.saw_empty_stub_eval = True
        return raw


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
    if tag == 'sdk_unavailable':
        err = MtopScanError(
            MtopErrorKind.API_ERROR,
            page,
            code_override=ScanErrorCode.SDK_UNAVAILABLE,
            message_override='Qianniu page MTOP SDK is unavailable',
        )
        return ScannedPageResult(error=err)
    if tag == 'parse_error':
        return _shape_error(page, 'Malformed page MTOP response')
    kind = _JS_ERROR_KINDS.get(tag, MtopErrorKind.API_ERROR)
    return ScannedPageResult(error=MtopScanError(kind, page))


def _err(kind: MtopErrorKind, page: int) -> ScannedPageResult:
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


class _BaseMtopScanTransport:
    """Shared single-page and progressive MTOP scanner over an ``MtopExecutor``."""

    def _get_executor(self) -> MtopExecutor:
        raise NotImplementedError

    async def scan_page(
        self,
        page: int,
        *,
        page_size: int = _DEFAULT_PAGE_SIZE,
        tab: str = 'all_sucai',
    ) -> ScannedPageResult:
        """Read one ``table.htm`` page and return validated server pagination."""
        if type(page) is not int or page < 1:
            raise ValueError('page must be a positive integer')
        if type(page_size) is not int or page_size < 1:
            raise ValueError('page_size must be a positive integer')
        if tab not in VALID_SUCAI_TABS:
            raise ValueError(f'Unsupported sucai tab: {tab!r}')
        data = {
            'url': _TABLE_PATH,
            'jsonBody': serialize_mtop_data({
                'tab': tab,
                'pagination': {'current': page, 'pageSize': page_size},
                'filtertab': '',
                'filter': {},
                'table': {},
            }),
        }
        raw = await self._get_executor().call_async(data)
        return _interpret_executor_output(
            raw, page, page_size, shelf_status=TAB_TO_SHELF_STATUS.get(tab)
        )

    async def _refresh_cookies_if_available(self) -> bool:
        refresher = getattr(self, 'cookie_refresher', None)
        cookies = getattr(self, 'cookies', None)
        if not callable(refresher) or not isinstance(cookies, dict):
            return False
        try:
            res = refresher()
            fresh = await res if inspect.isawaitable(res) else res
        except Exception:
            return False
        if isinstance(fresh, Mapping) and fresh:
            cookies.update(fresh)
            return True
        return False

    async def scan_inventory_pages(
        self,
        *,
        page_size: int = _DEFAULT_PAGE_SIZE,
        max_pages: int = _DEFAULT_MAX_PAGES,
        tab: str = 'all_sucai',
        start_page: int = 1,
        on_page: Callable[[ScannedPageResult], Any] | None = None,
        page_delay_s: float = 0.0,
    ) -> ProgressiveScanResult:
        """Scan pages sequentially, calling ``on_page`` after each valid page."""
        for name, val in (
            ('page_size', page_size),
            ('max_pages', max_pages),
            ('start_page', start_page),
        ):
            if type(val) is not int or val < 1:
                raise ValueError(f'{name} must be a positive integer')
        if tab not in VALID_SUCAI_TABS:
            raise ValueError(f'Unsupported sucai tab: {tab!r}')

        items: list[ScannedWorkbenchItem] = []
        anomalies: list[ScanAnomaly] = []
        seen: set[str] = set()
        total: int | None = None
        last_completed: int | None = None
        last_pagination: PaginationInfo | None = None
        pages_scanned = 0

        def done(
            err: ScanError | None = None, nxt: int | None = None
        ) -> ProgressiveScanResult:
            return ProgressiveScanResult(
                items,
                last_pagination,
                anomalies,
                err,
                start_page,
                last_completed,
                nxt,
                total,
                pages_scanned,
                err is None and start_page == 1,
            )

        for step in range(max_pages):
            if step > 0 and step % 20 == 0:
                await self._refresh_cookies_if_available()
            if step > 0 and page_delay_s > 0:
                await asyncio.sleep(page_delay_s)
            page = start_page + step
            result = await self.scan_page(page, page_size=page_size, tab=tab)
            if (
                not result.ok
                and result.error is not None
                and result.error.code
                in (ScanErrorCode.HUMAN_REQUIRED, ScanErrorCode.LOGIN_REQUIRED)
                and await self._refresh_cookies_if_available()
            ):
                result = await self.scan_page(
                    page, page_size=page_size, tab=tab
                )
            if not result.ok:
                return done(result.error, page)
            probe_client = getattr(self, 'client', None)
            if (
                tab == 'all_sucai'
                and getattr(self, 'probe_missing_dim_urls', False)
                and probe_client is not None
                and result.items
            ):
                from app.main_3_4.broken_slot_probe import (  # noqa: PLC0415
                    prune_broken_3_4_slots_in_items,
                )

                pruned_items = await prune_broken_3_4_slots_in_items(
                    result.items, client=probe_client
                )
                result = replace(result, items=pruned_items)
            pag = result.pagination
            assert pag is not None
            fresh_ids = {item.item_id for item in result.items}
            if seen & fresh_ids:
                return done(
                    _shape_error(page, 'Duplicate itemId across pages').error,
                    page,
                )
            if total is not None and total != pag.total_items:
                return done(
                    _shape_error(
                        page, 'Inventory total changed during scan'
                    ).error,
                    page,
                )
            if on_page is not None:
                cb_res = on_page(result)
                if inspect.isawaitable(cb_res):
                    await cb_res
            total, last_pagination, last_completed = pag.total_items, pag, page
            pages_scanned += 1
            seen.update(fresh_ids)
            items.extend(result.items)
            anomalies.extend(result.anomalies)
            if not pag.has_next_page:
                return done()
        return done(
            _shape_error(
                start_page + max_pages - 1,
                'Page limit reached before the final page',
            ).error,
            start_page + max_pages,
        )

    async def scan_inventory(
        self,
        *,
        page_size: int = _DEFAULT_PAGE_SIZE,
        max_pages: int = _DEFAULT_MAX_PAGES,
        tab: str = 'all_sucai',
        start_page: int = 1,
    ) -> ScannedPageResult:
        """Read all pages in order, or fail without a partial inventory."""
        prog = await self.scan_inventory_pages(
            page_size=page_size,
            max_pages=max_pages,
            tab=tab,
            start_page=start_page,
        )
        if not prog.ok:
            return ScannedPageResult(error=prog.error)
        return ScannedPageResult(prog.items, prog.pagination, prog.anomalies)


@dataclass(frozen=True)
class MtopScanTransport(_BaseMtopScanTransport):
    """Scan with bound store cookies or an injected ``MtopExecutor``."""

    cookies: Mapping[str, str] = field(default_factory=dict, repr=False)
    client: httpx.AsyncClient | None = field(default=None, repr=False)
    executor: MtopExecutor | None = field(default=None, repr=False)
    page_delay_s: float | None = None
    cookie_refresher: Callable[[], Any] | None = field(
        default=None, repr=False
    )
    probe_missing_dim_urls: bool | None = None

    def _get_executor(self) -> MtopExecutor:
        return self.executor or CookieMtopExecutor(self.cookies, self.client)

    def _effective_page_delay_s(self, override: float | None) -> float:
        if override is not None:
            return max(0.0, float(override))
        if self.page_delay_s is not None:
            return max(0.0, float(self.page_delay_s))
        return DEFAULT_MTOP_PAGE_DELAY_S if self.executor is None else 0.0

    async def scan_inventory_pages(
        self,
        *,
        page_size: int = _DEFAULT_PAGE_SIZE,
        max_pages: int = _DEFAULT_MAX_PAGES,
        tab: str = 'all_sucai',
        start_page: int = 1,
        on_page: Callable[[ScannedPageResult], Any] | None = None,
        page_delay_s: float | None = None,
    ) -> ProgressiveScanResult:
        delay = self._effective_page_delay_s(page_delay_s)
        if self.executor is None and self.client is None:
            should_probe = (
                True
                if self.probe_missing_dim_urls is None
                else self.probe_missing_dim_urls
            )
            async with httpx.AsyncClient(trust_env=False) as client:
                return await replace(
                    self,
                    client=client,
                    probe_missing_dim_urls=should_probe,
                ).scan_inventory_pages(
                    page_size=page_size,
                    max_pages=max_pages,
                    tab=tab,
                    start_page=start_page,
                    on_page=on_page,
                    page_delay_s=delay,
                )
        return await super().scan_inventory_pages(
            page_size=page_size,
            max_pages=max_pages,
            tab=tab,
            start_page=start_page,
            on_page=on_page,
            page_delay_s=delay,
        )


class PageMtopScanTransport(_BaseMtopScanTransport):
    """In-page MTOP scanner using ``window.lib.mtop`` on a logged-in page."""

    def __init__(self, driver_or_page: Any) -> None:
        if driver_or_page is None:
            raise ValueError('A CDP driver or page is required')
        self.page_executor = PageMtopExecutor(driver_or_page)

    def _get_executor(self) -> MtopExecutor:
        return self.page_executor


async def collect_shelf_item_ids(
    transport: _BaseMtopScanTransport,
    *,
    page_size: int = _DEFAULT_PAGE_SIZE,
    max_pages: int = _DEFAULT_MAX_PAGES,
    known_active_ids: set[str] | None = None,
) -> tuple[set[str], set[str], ScanError | None]:
    """Read ``on_sale_sucai`` and ``in_stock_sucai`` itemId sets over MTOP."""
    ids_by_tab: dict[str, set[str]] = {
        'on_sale_sucai': set(),
        'in_stock_sucai': set(),
    }
    on_sale_res = await transport.scan_inventory_pages(
        page_size=page_size, max_pages=max_pages, tab='on_sale_sucai'
    )
    ids_by_tab['on_sale_sucai'] = {item.item_id for item in on_sale_res.items}
    if not on_sale_res.ok:
        return ids_by_tab['on_sale_sucai'], set(), on_sale_res.error

    on_sale_ids = ids_by_tab['on_sale_sucai']
    if (
        known_active_ids
        and len(known_active_ids) > page_size
        and on_sale_ids.issubset(known_active_ids)
        and (len(known_active_ids) - len(on_sale_ids)) > page_size
    ):
        p1 = await transport.scan_inventory_pages(
            page_size=page_size, max_pages=1, tab='in_stock_sucai'
        )
        p1_ids = {item.item_id for item in p1.items}
        expected_rem = len(known_active_ids) - len(on_sale_ids)
        if (
            p1.total_items == expected_rem
            and p1_ids
            and p1_ids.issubset(known_active_ids - on_sale_ids)
        ):
            return on_sale_ids, set(known_active_ids - on_sale_ids), None

    in_stock_res = await transport.scan_inventory_pages(
        page_size=page_size, max_pages=max_pages, tab='in_stock_sucai'
    )
    ids_by_tab['in_stock_sucai'] = {
        item.item_id for item in in_stock_res.items
    }
    if not in_stock_res.ok:
        return (
            ids_by_tab['on_sale_sucai'],
            ids_by_tab['in_stock_sucai'],
            in_stock_res.error,
        )
    return ids_by_tab['on_sale_sucai'], ids_by_tab['in_stock_sucai'], None
