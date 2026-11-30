"""Pure parsing layer and scanner protocol for Qianniu all_sucai workbench.

Verified live route (2026-11-24 real store facts):
- Page: https://myseller.taobao.com/home.htm/SellManage/all_sucai?current=1&pageSize=20
- Container: #icestarkNode
- Rows: table tbody tr with 5 td cells (0: checkbox, 1: title+ID, 2: 1:1, 3: 3:4, 4: actions)
- Pagination: "共N件商品", query param current=N, default pageSize=20.
- Thumbnails: suffix like _320x320q80_.webp; stripping it yields original image.
- 3:4 filled image readback: natural dimensions 240x320 (aspect 3:4).

No browser launch and no Playwright imports in this module.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
import inspect
import json
import re
from typing import Any, Protocol, runtime_checkable
import urllib.parse

from app.main_3_4.slot_state import (
    SlotOccupancy as ScannedSlotOccupancy,
    parse_td3_slots_from_raw,
)
from app.main_3_4.slot_utils import extract_td2_source_urls
from app.main_3_4.state import WorkbenchItemStatus

DEFAULT_ALL_SUCAI_URL = (
    'https://myseller.taobao.com/home.htm/SellManage/all_sucai'
    '?current=1&pageSize=20'
)
EXPECTED_TD_COUNT = 5
MAX_MAIN_3_4_SLOTS = 5
THUMBNAIL_SUFFIX_320_WEBP = '_320x320q80_.webp'
VALID_SHELF_STATUSES = frozenset({'on_sale', 'in_stock', 'delisted'})


class ScanErrorCode(StrEnum):
    """Typed error codes for scanning failures."""

    LOGIN_REQUIRED = 'LOGIN_REQUIRED'
    PAGE_SHAPE_UNEXPECTED = 'PAGE_SHAPE_UNEXPECTED'
    HUMAN_REQUIRED = 'HUMAN_REQUIRED'
    MTOP_ERROR = 'MTOP_ERROR'
    SDK_UNAVAILABLE = 'SDK_UNAVAILABLE'


class ScanError(Exception):
    """Base error for Qianniu scanning anomalies and violations."""

    def __init__(
        self,
        code: ScanErrorCode,
        message: str,
        evidence: str = '',
    ) -> None:
        super().__init__(
            f'[{code.value}] {message}: {evidence}'
            if evidence
            else f'[{code.value}] {message}'
        )
        self.code = code
        self.message = message
        self.evidence = evidence


class LoginRequiredError(ScanError):
    """Raised when Qianniu page requires authentication or shows a login wall."""

    def __init__(
        self,
        message: str = 'Login required on Qianniu page',
        evidence: str = '',
    ) -> None:
        super().__init__(ScanErrorCode.LOGIN_REQUIRED, message, evidence)


class PageShapeUnexpectedError(ScanError):
    """Raised when page DOM shape violates contract (#icestarkNode or 5-td rows)."""

    def __init__(
        self, message: str = 'Page shape unexpected', evidence: str = ''
    ) -> None:
        super().__init__(ScanErrorCode.PAGE_SHAPE_UNEXPECTED, message, evidence)


@runtime_checkable
class QianniuScanTransport(Protocol):
    """Transport protocol for scanning Qianniu all_sucai pages without Playwright."""

    async def open_page(self, url: str) -> None: ...
    async def evaluate(self, script: str) -> Any: ...
    async def wait(self, target: str | int = '#icestarkNode') -> None: ...


@dataclass(frozen=True)
class Scanned34Image:
    """One 3:4 image slot observed on scan or readback."""

    url: str
    width: int | None = None
    height: int | None = None
    raw_url: str | None = None
    slot_index: int | None = None

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {'url': self.url}
        if self.width is not None:
            d['width'] = self.width
        if self.height is not None:
            d['height'] = self.height
        if self.slot_index is not None:
            d['slot_index'] = self.slot_index
        return d


@dataclass(frozen=True)
class ScanAnomaly:
    """Anomalous condition encountered during row or page scan."""

    item_id: str | None
    row_index: int
    anomaly_type: str
    detail: str


@dataclass(frozen=True)
class ScannedWorkbenchItem:
    """Parsed and mapped item ready for workbench insertion or update."""

    item_id: str
    title: str
    source_images: list[str]
    current_3_4_images: list[Scanned34Image]
    empty_slot_count: int
    status: str
    anomalies: list[str] = field(default_factory=list)
    slot_occupancy: list[ScannedSlotOccupancy] = field(default_factory=list)
    shelf_status: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            'item_id': self.item_id,
            'title': self.title,
            'source_images': json.dumps(self.source_images),
            'current_3_4_images': json.dumps([
                img.to_dict() for img in self.current_3_4_images
            ]),
            'slot_occupancy': [s.to_dict() for s in self.slot_occupancy],
            'shelf_status': self.shelf_status,
            'status': self.status,
            'empty_slot_count': self.empty_slot_count,
            'anomalies': list(self.anomalies),
        }

    def to_workbench_item_fields(self, store_id: str = '') -> dict[str, Any]:
        """Map to fields matching Main34Item model contract."""
        return {
            'store_id': store_id,
            'item_id': self.item_id,
            'title': self.title,
            'source_images': json.dumps(self.source_images),
            'current_3_4_images': json.dumps([
                img.to_dict() for img in self.current_3_4_images
            ]),
            'slot_occupancy': (
                json.dumps([s.to_dict() for s in self.slot_occupancy])
                if self.slot_occupancy
                else None
            ),
            'shelf_status': self.shelf_status,
            'status': self.status,
        }


@dataclass(frozen=True)
class PaginationInfo:
    """Extracted pagination metadata from the all_sucai page."""

    total_items: int
    current_page: int
    page_size: int = 20
    total_pages: int = 1
    has_next_page: bool = False
    next_page: int | None = None


@dataclass(frozen=True)
class ScannedPageResult:
    """Result of scanning an all_sucai page."""

    items: list[ScannedWorkbenchItem] = field(default_factory=list)
    pagination: PaginationInfo | None = None
    anomalies: list[ScanAnomaly] = field(default_factory=list)
    error: ScanError | None = None

    @property
    def ok(self) -> bool:
        return self.error is None

    def raise_for_error(self) -> None:
        if self.error is not None:
            raise self.error


def strip_image_thumbnail_suffix(url: str) -> str:
    """Strip Taobao/AliCDN thumbnail suffixes to obtain the original image URL."""
    if not url:
        return ''
    clean = url.strip()
    if clean.startswith('//'):
        clean = f'https:{clean}'

    if clean.endswith(THUMBNAIL_SUFFIX_320_WEBP):
        return clean[: -len(THUMBNAIL_SUFFIX_320_WEBP)]

    m = re.search(
        r'_(?:\d+x\d+|[Qq]\d+)[^/]*\.(?:webp|jpg|jpeg|png)$',
        clean,
        re.IGNORECASE,
    )
    if m:
        return clean[: m.start()]
    m2 = re.search(r'_(?:\d+x\d+|[Qq]\d+)[^/]*$', clean, re.IGNORECASE)
    if m2:
        return clean[: m2.start()]
    return clean


def _parse_pos_query_int(
    params: dict[str, list[str]], key: str, raw_query: str, default: int
) -> int:
    if key not in params or not params[key]:
        return default
    val_str = params[key][0]
    try:
        val = int(val_str)
        if val <= 0:
            raise ValueError(f'{key} must be >= 1, got {val}')
        return val
    except ValueError as err:
        raise PageShapeUnexpectedError(
            f'Invalid {key} query parameter: {val_str!r}',
            evidence=f'{key}={val_str!r}, query={raw_query!r}',
        ) from err


def parse_pagination(
    pagination_text: str | None,
    current_url_or_query: str = '',
    default_page_size: int = 20,
) -> PaginationInfo:
    """Parse pagination from '共N件商品' text and current=N query."""
    if not pagination_text or not str(pagination_text).strip():
        raise PageShapeUnexpectedError(
            'Missing pagination text: could not find "共N件商品"',
            evidence=f'pagination_text={pagination_text!r}',
        )
    text_str = str(pagination_text).strip()
    m = re.search(r'共\s*(\d+)\s*件商品', text_str)
    if not m:
        raise PageShapeUnexpectedError(
            'Cannot extract total items count: expected pattern "共N件商品"',
            evidence=f'text={text_str!r}',
        )
    total_items, current_page, page_size = int(m.group(1)), 1, default_page_size
    if current_url_or_query:
        query = (
            current_url_or_query.split('?', 1)[1]
            if '?' in current_url_or_query
            else current_url_or_query
        )
        params = urllib.parse.parse_qs(query)
        current_page = _parse_pos_query_int(
            params, 'current', current_url_or_query, 1
        )
        page_size = _parse_pos_query_int(
            params, 'pageSize', current_url_or_query, default_page_size
        )
    if total_items == 0:
        return PaginationInfo(0, current_page, page_size, 0, False, None)
    total_pages = (total_items + page_size - 1) // page_size
    has_next = current_page < total_pages
    return PaginationInfo(
        total_items,
        current_page,
        page_size,
        total_pages,
        has_next,
        current_page + 1 if has_next else None,
    )


def extract_item_id_and_title(td1_text: str) -> tuple[str, str]:
    """Extract item_id and clean title from td[1] text matching 'ID:xxx'."""
    if not td1_text or not str(td1_text).strip():
        raise PageShapeUnexpectedError(
            'Empty td[1] content: expected product title and ID:xxx',
            evidence=f'td1_text={td1_text!r}',
        )

    text_str = str(td1_text).strip()
    m = re.search(r'ID[:：]\s*([A-Za-z0-9_-]+)', text_str)
    if not m:
        raise PageShapeUnexpectedError(
            'Missing ID:xxx in td[1]',
            evidence=f'td1_text={text_str!r}',
        )

    item_id = m.group(1).strip()
    title = re.sub(r'ID[:：]\s*[A-Za-z0-9_-]+', '', text_str).strip()
    title = re.sub(r'\s+', ' ', title).strip()
    return item_id, title


def _parse_int_opt(val: Any) -> int | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        return int(val)
    except (ValueError, TypeError):
        return None


def _extract_images_and_empty_from_td3(
    td3_raw: Any,
) -> tuple[list[Scanned34Image], int, list[ScannedSlotOccupancy]]:
    """Extract 3:4 images, .image-empty count, and DOM slot occupancy."""
    images_3_4: list[Scanned34Image] = []
    empty_count = 0
    raw_slots: Any = None

    if isinstance(td3_raw, dict):
        raw_slots = td3_raw.get('td3_slots') or td3_raw.get('slots')
        empty_count = int(
            td3_raw.get('empty_count')
            or td3_raw.get('empty_slot_count')
            or td3_raw.get('td3_empty_count')
            or 0
        )
        raw_items = td3_raw.get('images') or td3_raw.get('td3_images') or []
    elif isinstance(td3_raw, list):
        raw_items = td3_raw
    else:
        raw_items = []

    if isinstance(raw_slots, list) and raw_slots:
        occupancy = parse_td3_slots_from_raw(
            raw_slots,
            strip_thumb_fn=strip_image_thumbnail_suffix,
            max_slots=MAX_MAIN_3_4_SLOTS,
        )
        images_3_4 = [
            Scanned34Image(
                url=occ.url,
                width=occ.width,
                height=occ.height,
                raw_url=occ.raw_url,
                slot_index=occ.slot_index,
            )
            for occ in occupancy
            if occ.occupied and occ.url
        ]
        if not (isinstance(td3_raw, dict) and 'td3_empty_count' in td3_raw):
            empty_count = sum(1 for occ in occupancy if not occ.occupied)
        return images_3_4, empty_count, occupancy

    for item in raw_items:
        if isinstance(item, dict):
            if item.get('is_empty') or item.get('class') == 'image-empty':
                empty_count += 1
                continue
            src = item.get('src') or item.get('url') or ''
            if src:
                w = _parse_int_opt(
                    item.get('naturalWidth') or item.get('width')
                )
                h = _parse_int_opt(
                    item.get('naturalHeight') or item.get('height')
                )
                s_idx = _parse_int_opt(item.get('slot_index'))
                images_3_4.append(
                    Scanned34Image(
                        url=strip_image_thumbnail_suffix(src),
                        width=w,
                        height=h,
                        raw_url=src,
                        slot_index=(
                            s_idx
                            if s_idx is not None
                            and 1 <= s_idx <= MAX_MAIN_3_4_SLOTS
                            else None
                        ),
                    )
                )
        elif isinstance(item, str) and item.strip():
            images_3_4.append(
                Scanned34Image(
                    url=strip_image_thumbnail_suffix(item),
                    raw_url=item.strip(),
                )
            )

    return images_3_4, empty_count, []


def _extract_images_from_td2(td2_raw: Any) -> list[str]:
    """Extract 1:1 image URLs from td[2]."""
    return extract_td2_source_urls(td2_raw, strip_image_thumbnail_suffix)


def _unpack_row_cells(row_data: Any, row_index: int) -> tuple[str, Any, Any]:
    if isinstance(row_data, dict):
        cells = row_data.get('td_cells') or row_data.get('cells')
        td_count = (
            row_data['td_count']
            if 'td_count' in row_data
            else len(cells)
            if cells is not None
            else EXPECTED_TD_COUNT
        )
        if td_count != EXPECTED_TD_COUNT:
            raise PageShapeUnexpectedError(
                f'Row {row_index} has {td_count} cells, expected {EXPECTED_TD_COUNT} (td[0..4])',
                evidence=f'row_data={row_data!r}',
            )
        if cells and len(cells) == EXPECTED_TD_COUNT:
            td1 = (
                cells[1].get('text', '')
                if isinstance(cells[1], dict)
                else str(cells[1])
            )
            return td1, cells[2], cells[3]
        return (
            row_data.get('td1_text', ''),
            row_data.get('td2_images', []),
            row_data,
        )
    if isinstance(row_data, (list, tuple)):
        if len(row_data) != EXPECTED_TD_COUNT:
            raise PageShapeUnexpectedError(
                f'Row {row_index} has {len(row_data)} cells, expected {EXPECTED_TD_COUNT} (td[0..4])',
                evidence=f'row_data={row_data!r}',
            )
        td1 = (
            row_data[1].get('text', '')
            if isinstance(row_data[1], dict)
            else str(row_data[1])
        )
        return td1, row_data[2], row_data[3]
    raise PageShapeUnexpectedError(
        f'Unexpected row data type {type(row_data)} at index {row_index}',
        evidence=f'row_data={row_data!r}',
    )


def map_row_to_workbench_item(
    row_data: Any,
    row_index: int = 0,
) -> tuple[ScannedWorkbenchItem, list[ScanAnomaly]]:
    """Map a parsed 5-td row to a ScannedWorkbenchItem."""
    anomalies: list[ScanAnomaly] = []
    item_anomalies: list[str] = []
    td1_text, td2_raw, td3_raw = _unpack_row_cells(row_data, row_index)

    item_id, title = extract_item_id_and_title(td1_text)
    source_images = _extract_images_from_td2(td2_raw)
    if len(source_images) == 0:
        anomaly = ScanAnomaly(
            item_id=item_id,
            row_index=row_index,
            anomaly_type='ZERO_1_1_IMAGES',
            detail='Row has 0 source 1:1 images in td[2]',
        )
        anomalies.append(anomaly)
        item_anomalies.append(anomaly.anomaly_type)

    images_3_4, empty_count, slot_occupancy = (
        _extract_images_and_empty_from_td3(td3_raw)
    )
    filled_count = len(images_3_4)
    if filled_count >= MAX_MAIN_3_4_SLOTS:
        status = WorkbenchItemStatus.DONE.value
    else:
        status = WorkbenchItemStatus.MISSING_3_4.value

    item = ScannedWorkbenchItem(
        item_id=item_id,
        title=title,
        source_images=source_images,
        current_3_4_images=images_3_4,
        empty_slot_count=empty_count,
        status=status,
        anomalies=item_anomalies,
        slot_occupancy=slot_occupancy,
    )
    return item, anomalies


# Injected DOM extraction script. Login check is independent of container presence.
ALL_SUCAI_SCAN_JS = """(() => {
  const href = window.location.href || '';
  const bodyText = document.body ? (document.body.innerText || '') : '';
  const loginForm = document.querySelector('#login, #login-box, .login-box, #baxia-dialog-content, #nc_1_wrapper');
  const isLogin = href.includes('login.taobao.com') ||
                  href.includes('login.m.taobao.com') ||
                  !!loginForm ||
                  bodyText.includes('亲，请登录') ||
                  bodyText.includes('密码登录') ||
                  bodyText.includes('扫码登录');

  if (isLogin) {
    return {
      error: 'LOGIN_REQUIRED',
      evidence: 'Login wall detected on ' + href + (loginForm ? ' (form found)' : '')
    };
  }

  const container = document.querySelector('#icestarkNode');
  if (!container) {
    return {
      error: 'PAGE_SHAPE_UNEXPECTED',
      evidence: 'Missing #icestarkNode container on ' + href
    };
  }

  let paginationText = '';
  const pagCandidates = container.querySelectorAll('.next-pagination, [class*="pagination"], [class*="total"]');
  for (const el of pagCandidates) {
    const t = el.innerText || '';
    if (t.includes('共') && t.includes('件商品')) {
      paginationText = t;
      break;
    }
  }
  if (!paginationText) {
    const m = (container.innerText || '').match(/共\\s*\\d+\\s*件商品/);
    if (m) paginationText = m[0];
  }

  const trs = container.querySelectorAll('table tbody tr');
  const rows = [];
  for (let rIdx = 0; rIdx < trs.length; rIdx++) {
    const tr = trs[rIdx];
    const tds = tr.querySelectorAll('td');
    const tdCount = tds.length;
    if (tdCount === 0) continue;
    if (tdCount !== 5) {
      return {
        error: 'PAGE_SHAPE_UNEXPECTED',
        evidence: `Row ${rIdx} has ${tdCount} td cells, expected 5 cells (td[0..4])`
      };
    }

    const td1Text = tds[1] ? (tds[1].innerText || '') : '';
    const td2Images = [];
    if (tds[2]) {
      const imgs = tds[2].querySelectorAll('img.image-item, img');
      for (const img of imgs) {
        if (img.src) td2Images.push(img.src);
      }
    }

    const td3Images = [], td3Slots = [];
    let emptyCount = 0;
    if (tds[3]) {
      const hasClassed = tds[3].querySelector('img.image-item') !== null;
      const nodes = tds[3].querySelectorAll(hasClassed ? 'img.image-item, .image-empty' : 'img, .image-empty');
      for (const node of nodes) {
        if (node.classList && node.classList.contains('image-empty')) {
          if (node.parentElement && node.parentElement.closest && node.parentElement.closest('.image-empty')) continue;
          emptyCount += 1;
          if (td3Slots.length < 5) td3Slots.push({ slot_index: td3Slots.length + 1, occupied: false, src: null, naturalWidth: null, naturalHeight: null });
          continue;
        }
        if (node.closest && node.closest('.image-empty')) continue;
        if (node.src) {
          const slotIdx = td3Slots.length + 1;
          const nw = node.naturalWidth || null, nh = node.naturalHeight || null;
          td3Images.push({ src: node.src, naturalWidth: nw, naturalHeight: nh, slot_index: slotIdx });
          if (td3Slots.length < 5) td3Slots.push({ slot_index: slotIdx, occupied: true, src: node.src, naturalWidth: nw, naturalHeight: nh });
        }
      }
    }
    rows.push({ td_count: tdCount, td1_text: td1Text, td2_images: td2Images, td3_images: td3Images, td3_empty_count: emptyCount, td3_slots: td3Slots, td4_text: tds[4] ? (tds[4].innerText || '') : '' });
  }

  return {
    page_url: href,
    pagination_text: paginationText,
    rows: rows
  };
})()"""


def _fail_scan(
    err: ScanError,
    *,
    raise_on_error: bool,
    pagination: PaginationInfo | None = None,
) -> ScannedPageResult:
    if raise_on_error:
        raise err
    return ScannedPageResult(pagination=pagination, error=err)


def parse_all_sucai_payload(
    payload: Any,
    current_url_or_query: str = '',
    *,
    raise_on_error: bool = False,
) -> ScannedPageResult:
    """Parse evaluated page payload and return typed ScannedPageResult.

    Enforces:
    1. Login wall reported as LOGIN_REQUIRED regardless of container.
    2. Mandatory pagination evidence: missing '共N件商品' reports PAGE_SHAPE_UNEXPECTED.
    3. Empty rows only permitted when total_items == 0; non-zero total with rows=[]
       reports PAGE_SHAPE_UNEXPECTED.
    """
    if payload is None:
        return _fail_scan(
            PageShapeUnexpectedError(
                'Evaluation returned None', evidence='payload=None'
            ),
            raise_on_error=raise_on_error,
        )

    if isinstance(payload, dict):
        raw_error = payload.get('error')
        evidence = str(payload.get('evidence') or payload.get('detail') or '')

        if (
            raw_error == ScanErrorCode.LOGIN_REQUIRED
            or payload.get('login_detected')
            or payload.get('is_login')
        ):
            return _fail_scan(
                LoginRequiredError(
                    message='Login wall detected on Qianniu workbench',
                    evidence=evidence or 'login wall indicators found',
                ),
                raise_on_error=raise_on_error,
            )

        if raw_error == ScanErrorCode.PAGE_SHAPE_UNEXPECTED:
            return _fail_scan(
                PageShapeUnexpectedError(
                    message='Page shape does not match verified all_sucai contract',
                    evidence=evidence or 'container or row shape violation',
                ),
                raise_on_error=raise_on_error,
            )

        if 'has_icestark' in payload and not payload['has_icestark']:
            return _fail_scan(
                PageShapeUnexpectedError(
                    'Missing #icestarkNode container',
                    evidence=evidence or 'has_icestark=False',
                ),
                raise_on_error=raise_on_error,
            )

        raw_rows = payload.get('rows')
        if raw_rows is None:
            raw_rows = payload.get('items')

        pag_text = payload.get('pagination_text') or payload.get(
            'total_items_text'
        )
        page_url = (
            payload.get('page_url')
            or current_url_or_query
            or DEFAULT_ALL_SUCAI_URL
        )

    elif isinstance(payload, list):
        raw_rows = payload
        pag_text = None
        page_url = current_url_or_query or DEFAULT_ALL_SUCAI_URL
    else:
        return _fail_scan(
            PageShapeUnexpectedError(
                f'Unexpected payload type: {type(payload)}',
                evidence=f'payload={payload!r}',
            ),
            raise_on_error=raise_on_error,
        )

    if raw_rows is None:
        return _fail_scan(
            PageShapeUnexpectedError(
                'Payload missing rows collection',
                evidence=f'payload={payload!r}',
            ),
            raise_on_error=raise_on_error,
        )

    if not pag_text or not str(pag_text).strip():
        return _fail_scan(
            PageShapeUnexpectedError(
                'Missing pagination evidence: could not find "共N件商品" on page',
                evidence=f'pagination_text={pag_text!r}, page_url={page_url!r}',
            ),
            raise_on_error=raise_on_error,
        )

    try:
        pagination = parse_pagination(pag_text, current_url_or_query=page_url)
    except ScanError as p_err:
        return _fail_scan(p_err, raise_on_error=raise_on_error)

    items: list[ScannedWorkbenchItem] = []
    all_anomalies: list[ScanAnomaly] = []

    for r_idx, row in enumerate(raw_rows):
        try:
            item, anomalies = map_row_to_workbench_item(row, row_index=r_idx)
            items.append(item)
            all_anomalies.extend(anomalies)
        except ScanError as r_err:
            return _fail_scan(r_err, raise_on_error=raise_on_error)

    if pagination.total_items > 0 and len(items) == 0:
        return _fail_scan(
            PageShapeUnexpectedError(
                f'Inconsistent page state: total items is {pagination.total_items} but parsed rows count is 0',
                evidence=f'total_items={pagination.total_items}, rows_count=0, page_url={page_url!r}',
            ),
            raise_on_error=raise_on_error,
            pagination=pagination,
        )

    if pagination.total_items == 0 and len(items) > 0:
        return _fail_scan(
            PageShapeUnexpectedError(
                f'Inconsistent page state: total items is 0 but parsed rows count is {len(items)}',
                evidence=f'total_items=0, rows_count={len(items)}, page_url={page_url!r}',
            ),
            raise_on_error=raise_on_error,
            pagination=pagination,
        )

    return ScannedPageResult(
        items=items,
        pagination=pagination,
        anomalies=all_anomalies,
        error=None,
    )


async def scan_all_sucai_page(
    transport_or_evaluator: QianniuScanTransport | Callable[[str], Any],
    url_or_query: str = DEFAULT_ALL_SUCAI_URL,
    *,
    raise_on_error: bool = False,
) -> ScannedPageResult:
    """Scan all_sucai page using an injected transport or evaluate callable."""
    if hasattr(transport_or_evaluator, 'evaluate') and callable(
        transport_or_evaluator.evaluate
    ):
        transport = transport_or_evaluator
        if hasattr(transport, 'open_page') and callable(transport.open_page):
            await transport.open_page(url_or_query)
        if hasattr(transport, 'wait') and callable(transport.wait):
            await transport.wait('#icestarkNode')
        eval_call = transport.evaluate
    elif callable(transport_or_evaluator):
        eval_call = transport_or_evaluator
    else:
        raise TypeError(
            f'Expected QianniuScanTransport or callable, got {type(transport_or_evaluator)}'
        )

    res = eval_call(ALL_SUCAI_SCAN_JS)
    if inspect.isawaitable(res):
        payload = await res
    else:
        payload = res

    return parse_all_sucai_payload(
        payload,
        current_url_or_query=url_or_query,
        raise_on_error=raise_on_error,
    )
