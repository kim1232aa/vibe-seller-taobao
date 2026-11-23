"""CDP driver adapter implementing QianniuScanTransport for POST /scan."""

from __future__ import annotations

from collections.abc import Sequence
import inspect
import json
from typing import Any, Protocol, runtime_checkable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.main_3_4 import repository as repo
from app.main_3_4.scanner import (
    DEFAULT_ALL_SUCAI_URL,
    PageShapeUnexpectedError,
    QianniuScanTransport,
    ScanAnomaly,
    ScanError,
    ScannedPageResult,
    ScannedWorkbenchItem,
    scan_all_sucai_page,
)
from app.main_3_4.slot_state import normalize_scan_entry
from app.main_3_4.state import WorkbenchItemStatus
from app.models.main_3_4 import Main34Item

DEFAULT_MAX_SCAN_PAGES = 50
_RESCANNABLE_STATUSES = (
    WorkbenchItemStatus.UNSCANNED.value,
    WorkbenchItemStatus.MISSING_3_4.value,
    WorkbenchItemStatus.DONE.value,
)


@runtime_checkable
class CdpScanDriver(Protocol):
    """Protocol for an injected CDP driver matching M17's page shape."""

    def open_page(self, url: str) -> Any: ...

    def evaluate(self, script: str) -> Any: ...

    def wait(self, target: str | int = '#icestarkNode') -> Any: ...


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


class CdpScanTransport:
    """Adapts a sync or async CDP driver to ``QianniuScanTransport``."""

    def __init__(self, driver: CdpScanDriver) -> None:
        for attr in ('open_page', 'evaluate', 'wait'):
            if not callable(getattr(driver, attr, None)):
                raise TypeError(
                    f'CDP scan driver must define callable {attr}()'
                )
        self._driver = driver

    async def open_page(self, url: str) -> None:
        await _maybe_await(self._driver.open_page(url))

    async def evaluate(self, script: str) -> Any:
        return await _maybe_await(self._driver.evaluate(script))

    async def wait(self, target: str | int = '#icestarkNode') -> None:
        await _maybe_await(self._driver.wait(target))


def adapt_scan_driver(
    driver: CdpScanDriver | QianniuScanTransport,
) -> QianniuScanTransport:
    """Wrap *driver* in ``CdpScanTransport`` unless already adapted."""
    if isinstance(driver, CdpScanTransport):
        return driver
    return CdpScanTransport(driver)


def build_all_sucai_page_url(
    base_url: str, page: int, page_size: int | None = None
) -> str:
    """Return *base_url* with ``current=<page>`` (and optional ``pageSize``)."""
    parts = urlsplit(base_url or DEFAULT_ALL_SUCAI_URL)
    params = dict(parse_qsl(parts.query, keep_blank_values=True))
    params['current'] = str(page)
    if page_size is not None:
        params['pageSize'] = str(page_size)
    elif 'pageSize' not in params:
        params['pageSize'] = '20'
    return urlunsplit((
        parts.scheme,
        parts.netloc,
        parts.path,
        urlencode(params),
        parts.fragment,
    ))


async def scan_store_inventory(
    driver: CdpScanDriver | QianniuScanTransport,
    *,
    start_url: str = DEFAULT_ALL_SUCAI_URL,
    max_pages: int = DEFAULT_MAX_SCAN_PAGES,
) -> ScannedPageResult:
    """Scan Qianniu ``all_sucai`` pages via an injected CDP driver."""
    if max_pages < 1:
        raise ValueError(f'max_pages must be >= 1; got {max_pages}')
    transport = adapt_scan_driver(driver)

    all_items: list[ScannedWorkbenchItem] = []
    all_anomalies: list[ScanAnomaly] = []
    seen_pages: set[int] = set()
    requested_pages: set[int] = set()
    next_url = start_url
    last_pagination = None

    for _ in range(max_pages):
        try:
            page_result = await scan_all_sucai_page(
                transport, url_or_query=next_url, raise_on_error=False
            )
        except ScanError as exc:
            return ScannedPageResult(error=exc)
        except Exception as exc:
            return ScannedPageResult(
                error=PageShapeUnexpectedError(
                    f'CDP scan driver failed: {exc}',
                    evidence=f'{type(exc).__name__}: {exc}',
                )
            )

        if not page_result.ok:
            return page_result

        all_items.extend(page_result.items)
        all_anomalies.extend(page_result.anomalies)
        pag = page_result.pagination
        last_pagination = pag
        if pag is None or not pag.has_next_page or pag.next_page is None:
            break
        if pag.current_page in seen_pages or pag.next_page in requested_pages:
            break
        seen_pages.add(pag.current_page)
        requested_pages.add(pag.next_page)
        next_url = build_all_sucai_page_url(
            start_url, pag.next_page, page_size=pag.page_size
        )

    return ScannedPageResult(
        items=all_items,
        pagination=last_pagination,
        anomalies=all_anomalies,
        error=None,
    )


async def upsert_scan_entries(
    db: AsyncSession,
    store_id: str,
    entries: Sequence[Any],
    now: str,
) -> list[Main34Item]:
    """Persist scanned items & slot_occupancy without resetting in-progress work."""
    records = [
        normalize_scan_entry(e, has_valid_3_4_fn=repo.has_valid_3_4_image)
        for e in entries
    ]
    touched: list[Main34Item] = []
    by_item_id: dict[str, Main34Item] = {}
    for item_id, title, srcs, cur_imgs, occ_json, scanned_status in records:
        existing = (
            by_item_id.get(item_id)
            or (
                await db.execute(
                    select(Main34Item).where(
                        Main34Item.store_id == store_id,
                        Main34Item.item_id == item_id,
                    )
                )
            ).scalar_one_or_none()
        )
        src_json = json.dumps(srcs, ensure_ascii=False)
        cur_json = json.dumps(cur_imgs, ensure_ascii=False)
        if existing is None:
            row = Main34Item(
                store_id=store_id,
                item_id=item_id,
                title=title,
                source_images=src_json,
                current_3_4_images=cur_json,
                slot_occupancy=occ_json,
                status=scanned_status,
                last_scanned_at=now,
                created_at=now,
                updated_at=now,
            )
            db.add(row)
            existing = row
        else:
            existing.title = title or existing.title
            existing.source_images = src_json
            existing.current_3_4_images = cur_json
            if occ_json is not None:
                existing.slot_occupancy = occ_json
            existing.last_scanned_at = now
            existing.updated_at = now
            if existing.status in _RESCANNABLE_STATUSES:
                existing.status = scanned_status
        by_item_id[item_id] = existing
        if existing not in touched:
            touched.append(existing)

    await db.commit()
    for row in touched:
        await db.refresh(row)
    return touched
