"""Pure parsing layer and scanner protocol for Qianniu all_sucai workbench.

Verified live route (2026-11-24 real store facts):
- Page: https://myseller.taobao.com/home.htm/SellManage/all_sucai?current=1&pageSize=20
- Container: #icestarkNode
- Table rows: table tbody tr with exactly 5 td cells (indices 0..4):
  - td[0]: row checkbox
  - td[1]: product title + ID:xxx
  - td[2]: 1:1 main images (thumbnails img.image-item)
  - td[3]: 3:4 main images (empty slot .image-empty, filled img.image-item)
  - td[4]: actions column (发布 / 商品装修)
- Pagination: "共N件商品", query param current=N, default pageSize=20.
- Thumbnails: suffix like _320x320q80_.webp; stripping it yields original image.
- 3:4 filled image readback: natural dimensions 240x320 (aspect 3:4).

This module contains NO browser launch and NO Playwright imports.
All interactions go through the QianniuScanTransport protocol or evaluate callable.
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

try:
    from app.main_3_4.state import WorkbenchItemStatus
except ImportError:
    # Standalone fallback when running in worktrees before M14 domain layer is merged.
    class WorkbenchItemStatus(StrEnum):
        UNSCANNED = 'unscanned'
        MISSING_3_4 = 'missing_3_4'
        GENERATING = 'generating'
        AI_REVIEWING = 'ai_reviewing'
        AI_REJECTED = 'ai_rejected'
        PENDING_HUMAN_REVIEW = 'pending_human_review'
        HUMAN_REJECTED = 'human_rejected'
        PENDING_WRITEBACK = 'pending_writeback'
        WRITING = 'writing'
        PENDING_PUBLISH = 'pending_publish'
        READBACK_CHECKING = 'readback_checking'
        READBACK_FAILED = 'readback_failed'
        DONE = 'done'
        SKIPPED = 'skipped'

DEFAULT_ALL_SUCAI_URL = (
    'https://myseller.taobao.com/home.htm/SellManage/all_sucai'
    '?current=1&pageSize=20'
)
EXPECTED_TD_COUNT = 5
MAX_MAIN_3_4_SLOTS = 5
THUMBNAIL_SUFFIX_320_WEBP = '_320x320q80_.webp'


class ScanErrorCode(StrEnum):
    """Typed error codes for scanning failures."""

    LOGIN_REQUIRED = 'LOGIN_REQUIRED'
    PAGE_SHAPE_UNEXPECTED = 'PAGE_SHAPE_UNEXPECTED'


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
        self,
        message: str = 'Page shape unexpected',
        evidence: str = '',
    ) -> None:
        super().__init__(ScanErrorCode.PAGE_SHAPE_UNEXPECTED, message, evidence)


@runtime_checkable
class QianniuScanTransport(Protocol):
    """Transport protocol for scanning Qianniu all_sucai pages.

    NO browser launch and NO Playwright imports in this module.
    The caller injects the CDP-backed or Playwright implementation.
    """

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

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {'url': self.url}
        if self.width is not None:
            d['width'] = self.width
        if self.height is not None:
            d['height'] = self.height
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

    def to_dict(self) -> dict[str, Any]:
        return {
            'item_id': self.item_id,
            'title': self.title,
            'source_images': json.dumps(self.source_images),
            'current_3_4_images': json.dumps(
                [img.to_dict() for img in self.current_3_4_images]
            ),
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
            'current_3_4_images': json.dumps(
                [img.to_dict() for img in self.current_3_4_images]
            ),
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
    """Strip Taobao/AliCDN thumbnail suffixes to obtain the original image URL.

    Removes _320x320q80_.webp and other thumbnail scaling suffixes.
    Normalizes protocol-relative // to https://.

    Example:
        'https://img.alicdn.com/.../xxx.jpg_320x320q80_.webp'
        -> 'https://img.alicdn.com/.../xxx.jpg'
    """
    if not url:
        return ''
    clean = url.strip()
    if clean.startswith('//'):
        clean = f'https:{clean}'

    # Check exact contract suffix first
    if clean.endswith(THUMBNAIL_SUFFIX_320_WEBP):
        return clean[: -len(THUMBNAIL_SUFFIX_320_WEBP)]

    # AliCDN thumbnail suffixes, e.g. _320x320.jpg, _240x320q90.jpg, _50x50.png, _Q75.jpg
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


def parse_pagination(
    pagination_text: str | None,
    current_url_or_query: str = '',
    default_page_size: int = 20,
) -> PaginationInfo:
    """Parse pagination from '共N件商品' text and current=N query.

    Refuses to guess page counts when '共N件商品' is missing.
    """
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

    total_items = int(m.group(1))

    current_page = 1
    page_size = default_page_size

    if current_url_or_query:
        query = current_url_or_query
        if '?' in current_url_or_query:
            query = current_url_or_query.split('?', 1)[1]
        params = urllib.parse.parse_qs(query)
        if 'current' in params and params['current']:
            try:
                current_page = max(1, int(params['current'][0]))
            except ValueError:
                pass
        if 'pageSize' in params and params['pageSize']:
            try:
                page_size = max(1, int(params['pageSize'][0]))
            except ValueError:
                pass

    if total_items == 0:
        total_pages = 0
        has_next_page = False
        next_page = None
    else:
        total_pages = (total_items + page_size - 1) // page_size
        has_next_page = current_page < total_pages
        next_page = current_page + 1 if has_next_page else None

    return PaginationInfo(
        total_items=total_items,
        current_page=current_page,
        page_size=page_size,
        total_pages=total_pages,
        has_next_page=has_next_page,
        next_page=next_page,
    )


def extract_item_id_and_title(td1_text: str) -> tuple[str, str]:
    """Extract item_id and clean title from td[1] text matching 'ID:xxx'.

    Example:
        'Acme 2026 Winter Jacket\\nID:100000000001'
        -> ('100000000001', 'Acme 2026 Winter Jacket')
    """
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


def _extract_images_and_empty_from_td3(
    td3_raw: Any,
) -> tuple[list[Scanned34Image], int]:
    """Extract 3:4 images (with dimensions) and .image-empty count from td[3] representation."""
    images_3_4: list[Scanned34Image] = []
    empty_count = 0

    if isinstance(td3_raw, dict):
        empty_count = int(
            td3_raw.get('empty_count')
            or td3_raw.get('empty_slot_count')
            or td3_raw.get('td3_empty_count')
            or 0
        )
        raw_imgs = td3_raw.get('images') or td3_raw.get('td3_images') or []
        for img in raw_imgs:
            if isinstance(img, dict):
                src = img.get('src') or img.get('url') or ''
                if src:
                    w = img.get('naturalWidth') or img.get('width')
                    h = img.get('naturalHeight') or img.get('height')
                    images_3_4.append(
                        Scanned34Image(
                            url=strip_image_thumbnail_suffix(src),
                            width=int(w) if w is not None else None,
                            height=int(h) if h is not None else None,
                            raw_url=src,
                        )
                    )
            elif isinstance(img, str) and img.strip():
                images_3_4.append(
                    Scanned34Image(
                        url=strip_image_thumbnail_suffix(img),
                        raw_url=img.strip(),
                    )
                )
    elif isinstance(td3_raw, list):
        for item in td3_raw:
            if isinstance(item, dict):
                if item.get('is_empty') or item.get('class') == 'image-empty':
                    empty_count += 1
                else:
                    src = item.get('src') or item.get('url') or ''
                    if src:
                        w = item.get('naturalWidth') or item.get('width')
                        h = item.get('naturalHeight') or item.get('height')
                        images_3_4.append(
                            Scanned34Image(
                                url=strip_image_thumbnail_suffix(src),
                                width=int(w) if w is not None else None,
                                height=int(h) if h is not None else None,
                                raw_url=src,
                            )
                        )
            elif isinstance(item, str) and item.strip():
                images_3_4.append(
                    Scanned34Image(
                        url=strip_image_thumbnail_suffix(item),
                        raw_url=item.strip(),
                    )
                )

    return images_3_4, empty_count


def _extract_images_from_td2(td2_raw: Any) -> list[str]:
    """Extract 1:1 image URLs from td[2] representation."""
    imgs_1_1: list[str] = []
    if isinstance(td2_raw, dict):
        raw_imgs = td2_raw.get('images') or td2_raw.get('td2_images') or []
        for img in raw_imgs:
            if isinstance(img, dict):
                src = img.get('src') or img.get('url') or ''
                if src:
                    imgs_1_1.append(strip_image_thumbnail_suffix(src))
            elif isinstance(img, str) and img.strip():
                imgs_1_1.append(strip_image_thumbnail_suffix(img))
    elif isinstance(td2_raw, list):
        for item in td2_raw:
            if isinstance(item, dict):
                src = item.get('src') or item.get('url') or ''
                if src:
                    imgs_1_1.append(strip_image_thumbnail_suffix(src))
            elif isinstance(item, str) and item.strip():
                imgs_1_1.append(strip_image_thumbnail_suffix(item))
    elif isinstance(td2_raw, str) and td2_raw.strip():
        imgs_1_1.append(strip_image_thumbnail_suffix(td2_raw))
    return imgs_1_1


def map_row_to_workbench_item(
    row_data: Any,
    row_index: int = 0,
) -> tuple[ScannedWorkbenchItem, list[ScanAnomaly]]:
    """Map a parsed 5-td row to a ScannedWorkbenchItem.

    Contract rules:
    - 0 filled 3:4 slots -> status='missing_3_4'
    - 5 filled 3:4 slots -> status='done' (done-candidate for caller to confirm)
    - 1..4 filled 3:4 slots -> status='missing_3_4' (partially missing)
    - 0 1:1 source images -> reported as scan anomaly, never silently skipped.
    """
    anomalies: list[ScanAnomaly] = []
    item_anomalies: list[str] = []

    # Verify 5-td cell count
    if isinstance(row_data, dict):
        if 'td_count' in row_data:
            td_count = row_data['td_count']
        elif 'td_cells' in row_data:
            td_count = len(row_data['td_cells'])
        elif 'cells' in row_data:
            td_count = len(row_data['cells'])
        else:
            # Pre-extracted shape
            td_count = EXPECTED_TD_COUNT

        if td_count != EXPECTED_TD_COUNT:
            raise PageShapeUnexpectedError(
                f'Row {row_index} has {td_count} cells, expected {EXPECTED_TD_COUNT} (td[0..4])',
                evidence=f'row_data={row_data!r}',
            )

        td1_text = (
            row_data.get('td1_text')
            or (
                row_data.get('td_cells', [None, {}])[1].get('text')
                if len(row_data.get('td_cells', [])) > 1
                else ''
            )
            or (
                row_data.get('cells', [None, {}])[1].get('text')
                if len(row_data.get('cells', [])) > 1
                else ''
            )
            or ''
        )
        td2_raw = (
            row_data.get('td2_images')
            or (
                row_data.get('td_cells', [None, None, {}])[2]
                if len(row_data.get('td_cells', [])) > 2
                else None
            )
            or (
                row_data.get('cells', [None, None, {}])[2]
                if len(row_data.get('cells', [])) > 2
                else None
            )
            or []
        )
        td3_raw = (
            row_data
            if 'td3_images' in row_data or 'td3_empty_count' in row_data
            else (
                row_data.get('td_cells', [None, None, None, {}])[3]
                if len(row_data.get('td_cells', [])) > 3
                else None
            )
            or (
                row_data.get('cells', [None, None, None, {}])[3]
                if len(row_data.get('cells', [])) > 3
                else None
            )
            or {}
        )

    elif isinstance(row_data, (list, tuple)):
        td_count = len(row_data)
        if td_count != EXPECTED_TD_COUNT:
            raise PageShapeUnexpectedError(
                f'Row {row_index} has {td_count} cells, expected {EXPECTED_TD_COUNT} (td[0..4])',
                evidence=f'row_data={row_data!r}',
            )
        td1_text = (
            row_data[1].get('text', '')
            if isinstance(row_data[1], dict)
            else str(row_data[1])
        )
        td2_raw = row_data[2]
        td3_raw = row_data[3]
    else:
        raise PageShapeUnexpectedError(
            f'Unexpected row data type {type(row_data)} at index {row_index}',
            evidence=f'row_data={row_data!r}',
        )

    item_id, title = extract_item_id_and_title(td1_text)

    # 1:1 main images from td[2]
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

    # 3:4 main images from td[3]
    images_3_4, empty_count = _extract_images_and_empty_from_td3(td3_raw)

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
    )
    return item, anomalies


# CDP / browser evaluate JS script that extracts rows and page state from DOM.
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

  const container = document.querySelector('#icestarkNode');
  if (!container) {
    if (isLogin) {
      return {
        error: 'LOGIN_REQUIRED',
        evidence: 'Login wall detected; missing #icestarkNode on ' + href
      };
    }
    return {
      error: 'PAGE_SHAPE_UNEXPECTED',
      evidence: 'Missing #icestarkNode container on ' + href
    };
  }

  // Find pagination text, e.g. "共 25 件商品"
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
    if (m) {
      paginationText = m[0];
    }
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

    const td3Images = [];
    let emptyCount = 0;
    if (tds[3]) {
      const imgs = tds[3].querySelectorAll('img.image-item, img');
      for (const img of imgs) {
        if (img.src) {
          td3Images.push({
            src: img.src,
            naturalWidth: img.naturalWidth || null,
            naturalHeight: img.naturalHeight || null
          });
        }
      }
      emptyCount = tds[3].querySelectorAll('.image-empty').length;
    }

    const td4Text = tds[4] ? (tds[4].innerText || '') : '';

    rows.push({
      td_count: tdCount,
      td1_text: td1Text,
      td2_images: td2Images,
      td3_images: td3Images,
      td3_empty_count: emptyCount,
      td4_text: td4Text
    });
  }

  return {
    page_url: href,
    pagination_text: paginationText,
    rows: rows
  };
})()"""


def parse_all_sucai_payload(
    payload: Any,
    current_url_or_query: str = '',
    *,
    raise_on_error: bool = False,
) -> ScannedPageResult:
    """Parse evaluated page payload and return typed ScannedPageResult.

    Refuses to invent data on login wall, missing container, or unexpected row shape.
    """
    if payload is None:
        err = PageShapeUnexpectedError(
            'Evaluation returned None', evidence='payload=None'
        )
        if raise_on_error:
            raise err
        return ScannedPageResult(error=err)

    if isinstance(payload, dict):
        # Check explicit error code from evaluation
        raw_error = payload.get('error')
        evidence = str(payload.get('evidence') or payload.get('detail') or '')

        if raw_error == ScanErrorCode.LOGIN_REQUIRED or payload.get(
            'login_detected'
        ):
            err = LoginRequiredError(
                message='Login wall detected on Qianniu workbench',
                evidence=evidence or 'login wall indicators found',
            )
            if raise_on_error:
                raise err
            return ScannedPageResult(error=err)

        if raw_error == ScanErrorCode.PAGE_SHAPE_UNEXPECTED:
            err = PageShapeUnexpectedError(
                message='Page shape does not match verified all_sucai contract',
                evidence=evidence or 'container or row shape violation',
            )
            if raise_on_error:
                raise err
            return ScannedPageResult(error=err)

        if 'has_icestark' in payload and not payload['has_icestark']:
            err = PageShapeUnexpectedError(
                'Missing #icestarkNode container',
                evidence=evidence or 'has_icestark=False',
            )
            if raise_on_error:
                raise err
            return ScannedPageResult(error=err)

        raw_rows = payload.get('rows')
        if raw_rows is None:
            # Payload might directly contain rows under another key
            raw_rows = payload.get('items')

        pag_text = payload.get('pagination_text') or payload.get(
            'total_items_text'
        )
        page_url = (
            payload.get('page_url') or current_url_or_query or DEFAULT_ALL_SUCAI_URL
        )

    elif isinstance(payload, list):
        # Raw list of rows
        raw_rows = payload
        pag_text = None
        page_url = current_url_or_query or DEFAULT_ALL_SUCAI_URL
    else:
        err = PageShapeUnexpectedError(
            f'Unexpected payload type: {type(payload)}',
            evidence=f'payload={payload!r}',
        )
        if raise_on_error:
            raise err
        return ScannedPageResult(error=err)

    if raw_rows is None:
        err = PageShapeUnexpectedError(
            'Payload missing rows collection', evidence=f'payload={payload!r}'
        )
        if raise_on_error:
            raise err
        return ScannedPageResult(error=err)

    # Parse pagination if text available
    pagination: PaginationInfo | None = None
    if pag_text:
        try:
            pagination = parse_pagination(
                pag_text, current_url_or_query=page_url
            )
        except ScanError as p_err:
            if raise_on_error:
                raise p_err
            return ScannedPageResult(error=p_err)

    items: list[ScannedWorkbenchItem] = []
    all_anomalies: list[ScanAnomaly] = []

    for r_idx, row in enumerate(raw_rows):
        try:
            item, anomalies = map_row_to_workbench_item(row, row_index=r_idx)
            items.append(item)
            all_anomalies.extend(anomalies)
        except ScanError as r_err:
            if raise_on_error:
                raise r_err
            return ScannedPageResult(error=r_err)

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
    """Scan all_sucai page using an injected transport or evaluate callable.

    NO browser launch inside this module; caller provides execution layer.
    """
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
