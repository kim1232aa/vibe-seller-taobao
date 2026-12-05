"""CDP & progressive page scan transport, DB upsert, and shelf reconciliation."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import dataclass
import inspect
import json
import logging
import time
from typing import Any, Protocol, runtime_checkable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.main_3_4 import repository as repo
from app.main_3_4.cdp_driver import CdpSucaiDriver
from app.main_3_4.mtop_scan_transport import (
    MtopScanTransport,
    PageMtopScanTransport,
    ProgressiveScanResult,
    collect_shelf_item_ids,
)
from app.main_3_4.scan_checkpoint import (
    ScanCheckpoint as ScanCheckpoint,
    apply_item_filters as apply_item_filters,
    build_shelf_counts as build_shelf_counts,
    clear_scan_checkpoint as clear_scan_checkpoint,
    load_scan_checkpoint as load_scan_checkpoint,
    save_scan_checkpoint as save_scan_checkpoint,
)
from app.main_3_4.scanner import (
    DEFAULT_ALL_SUCAI_URL,
    VALID_SHELF_STATUSES,
    PageShapeUnexpectedError,
    PaginationInfo,
    QianniuScanTransport,
    ScanAnomaly,
    ScanError,
    ScanErrorCode,
    ScannedPageResult,
    ScannedWorkbenchItem,
    scan_all_sucai_page,
)
from app.main_3_4.schemas import ScanRequest, ScanResponse, WorkbenchItemOut
from app.main_3_4.slot_state import normalize_scan_entry
from app.main_3_4.state import WorkbenchItemStatus
from app.models.main_3_4 import Main34Item
from app.taobao_publish.submit_contract import GateResolution

DEFAULT_MAX_SCAN_PAGES = 500
logger = logging.getLogger(__name__)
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


async def scan_store_inventory_pages(
    driver: CdpScanDriver | QianniuScanTransport,
    *,
    start_url: str = DEFAULT_ALL_SUCAI_URL,
    start_page: int = 1,
    max_pages: int = DEFAULT_MAX_SCAN_PAGES,
    on_page: Callable[[ScannedPageResult], Any] | None = None,
) -> ProgressiveScanResult:
    """Scan Qianniu ``all_sucai`` pages via CDP with optional per-page persist."""
    if type(start_page) is not int or start_page < 1:
        raise ValueError(f'start_page must be >= 1; got {start_page}')
    if type(max_pages) is not int or max_pages < 1:
        raise ValueError(f'max_pages must be >= 1; got {max_pages}')
    transport = adapt_scan_driver(driver)

    all_items: list[ScannedWorkbenchItem] = []
    all_anomalies: list[ScanAnomaly] = []
    seen_pages: set[int] = set()
    requested_pages: set[int] = set()
    next_url = (
        build_all_sucai_page_url(start_url, start_page)
        if start_page > 1
        else start_url
    )
    last_pagination: PaginationInfo | None = None
    last_completed: int | None = None
    last_total: int | None = None
    pages_scanned = 0
    current_target_page = start_page

    for _ in range(max_pages):
        try:
            page_result = await scan_all_sucai_page(
                transport, url_or_query=next_url, raise_on_error=False
            )
        except ScanError as exc:
            return ProgressiveScanResult(
                items=all_items,
                pagination=last_pagination,
                anomalies=all_anomalies,
                error=exc,
                start_page=start_page,
                last_completed_page=last_completed,
                next_page=current_target_page,
                total_items=last_total,
                pages_scanned=pages_scanned,
                complete_from_page_one=False,
            )
        except Exception as exc:
            return ProgressiveScanResult(
                items=all_items,
                pagination=last_pagination,
                anomalies=all_anomalies,
                error=PageShapeUnexpectedError(
                    f'CDP scan driver failed: {exc}',
                    evidence=f'{type(exc).__name__}: {exc}',
                ),
                start_page=start_page,
                last_completed_page=last_completed,
                next_page=current_target_page,
                total_items=last_total,
                pages_scanned=pages_scanned,
                complete_from_page_one=False,
            )

        if not page_result.ok:
            return ProgressiveScanResult(
                items=all_items,
                pagination=last_pagination,
                anomalies=all_anomalies,
                error=page_result.error,
                start_page=start_page,
                last_completed_page=last_completed,
                next_page=current_target_page,
                total_items=last_total,
                pages_scanned=pages_scanned,
                complete_from_page_one=False,
            )

        if on_page is not None:
            await _maybe_await(on_page(page_result))

        all_items.extend(page_result.items)
        all_anomalies.extend(page_result.anomalies)
        pag = page_result.pagination
        last_pagination = pag
        pages_scanned += 1
        if pag is not None:
            last_completed = pag.current_page
            last_total = pag.total_items
        if pag is None or not pag.has_next_page or pag.next_page is None:
            return ProgressiveScanResult(
                items=all_items,
                pagination=last_pagination,
                anomalies=all_anomalies,
                error=None,
                start_page=start_page,
                last_completed_page=last_completed,
                next_page=None,
                total_items=last_total,
                pages_scanned=pages_scanned,
                complete_from_page_one=(start_page == 1),
            )
        if pag.current_page in seen_pages or pag.next_page in requested_pages:
            break
        seen_pages.add(pag.current_page)
        requested_pages.add(pag.next_page)
        current_target_page = pag.next_page
        next_url = build_all_sucai_page_url(
            start_url, pag.next_page, page_size=pag.page_size
        )

    return ProgressiveScanResult(
        items=all_items,
        pagination=last_pagination,
        anomalies=all_anomalies,
        error=None,
        start_page=start_page,
        last_completed_page=last_completed,
        next_page=None,
        total_items=last_total,
        pages_scanned=pages_scanned,
        complete_from_page_one=(start_page == 1),
    )


async def scan_store_inventory(
    driver: CdpScanDriver | QianniuScanTransport,
    *,
    start_url: str = DEFAULT_ALL_SUCAI_URL,
    max_pages: int = DEFAULT_MAX_SCAN_PAGES,
) -> ScannedPageResult:
    """Scan Qianniu ``all_sucai`` pages via an injected CDP driver."""
    prog = await scan_store_inventory_pages(
        driver, start_url=start_url, max_pages=max_pages
    )
    if not prog.ok:
        return ScannedPageResult(error=prog.error)
    return ScannedPageResult(
        items=prog.items,
        pagination=prog.pagination,
        anomalies=prog.anomalies,
        error=None,
    )


async def upsert_scan_entries(
    db: AsyncSession,
    store_id: str,
    entries: Sequence[Any],
    now: str,
) -> list[Main34Item]:
    """Persist scanned items & slot_occupancy without resetting in-progress work."""
    records = []
    for entry in entries:
        norm = normalize_scan_entry(
            entry, count_valid_3_4_fn=repo.count_valid_3_4_images
        )
        shelf = getattr(entry, 'shelf_status', None)
        if shelf is not None and shelf not in VALID_SHELF_STATUSES:
            raise ValueError(f'Invalid shelf_status: {shelf!r}')
        records.append((*norm, shelf))

    touched: list[Main34Item] = []
    batch_item_ids = list({rec[0] for rec in records})
    by_item_id: dict[str, Main34Item] = {}
    if batch_item_ids:
        existing_rows = (
            await db.execute(
                select(Main34Item).where(
                    Main34Item.store_id == store_id,
                    Main34Item.item_id.in_(batch_item_ids),
                )
            )
        ).scalars()
        for row in existing_rows:
            by_item_id[row.item_id] = row
    for (
        item_id,
        title,
        srcs,
        cur_imgs,
        occ_json,
        scanned_status,
        shelf,
    ) in records:
        existing = by_item_id.get(item_id)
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
                shelf_status=shelf,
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
            # The scan entry is authoritative: a scan without per-slot
            # occupancy must not leave the previous scan's occupancy in
            # place next to freshly overwritten image lists.
            existing.slot_occupancy = occ_json
            if shelf is not None:
                existing.shelf_status = shelf
            elif existing.shelf_status == 'delisted':
                existing.shelf_status = None
            existing.last_scanned_at = now
            existing.updated_at = now
            if existing.status in _RESCANNABLE_STATUSES:
                existing.status = scanned_status
        by_item_id[item_id] = existing
        if existing not in touched:
            touched.append(existing)

    await db.commit()
    if touched:
        ids = [row.id for row in touched]
        reload = select(Main34Item).where(Main34Item.id.in_(ids))
        await db.execute(reload.execution_options(populate_existing=True))
    return touched


async def apply_shelf_statuses(
    db: AsyncSession,
    store_id: str,
    on_sale_ids: set[str],
    in_stock_ids: set[str],
    now: str,
) -> int:
    """Update ``shelf_status`` to ``on_sale`` / ``in_stock`` for matching items."""
    target_ids = on_sale_ids | in_stock_ids
    if not target_ids:
        return 0
    rows = list(
        (
            await db.execute(
                select(Main34Item).where(
                    Main34Item.store_id == store_id,
                    Main34Item.item_id.in_(target_ids),
                )
            )
        ).scalars()
    )
    updated = 0
    for row in rows:
        target = 'on_sale' if row.item_id in on_sale_ids else 'in_stock'
        if row.shelf_status != target:
            row.shelf_status = target
            row.updated_at = now
            updated += 1
    if updated:
        await db.commit()
    return updated


async def reconcile_delisted_items(
    db: AsyncSession,
    store_id: str,
    present_item_ids: set[str],
    now: str,
) -> int:
    """Mark stored items absent from a complete full scan as ``delisted``."""
    rows = list(
        (
            await db.execute(
                select(Main34Item).where(Main34Item.store_id == store_id)
            )
        ).scalars()
    )
    delisted = 0
    for row in rows:
        if row.item_id not in present_item_ids:
            if row.shelf_status != 'delisted':
                row.shelf_status = 'delisted'
                row.updated_at = now
            delisted += 1
    await db.commit()
    return delisted


async def _scan_human_gate(
    db: AsyncSession,
    store_id: str,
    detail: str,
    *,
    last_completed_page: int | None = None,
    next_page: int | None = None,
    total_items: int | None = None,
    persisted_count: int = 0,
) -> ScanResponse:
    return ScanResponse(
        ok=False,
        store_id=store_id,
        scanned_count=0,
        gate_resolution=GateResolution.HUMAN_REQUIRED.value,
        detail=detail,
        last_completed_page=last_completed_page,
        next_page=next_page,
        total_items=total_items,
        persisted_count=persisted_count,
        counts=await repo.build_counts(db, store_id),
        shelf_counts=await build_shelf_counts(db, store_id),
        items=[],
    )


def _scan_ok_response(
    store_id: str,
    now: str,
    counts: dict[str, int],
    items: list[WorkbenchItemOut],
    detail: str | None = None,
    *,
    shelf_counts: dict[str, int] | None = None,
    last_completed_page: int | None = None,
    total_items: int | None = None,
    persisted_count: int | None = None,
) -> ScanResponse:
    return ScanResponse(
        ok=True,
        store_id=store_id,
        scanned_count=len(items),
        gate_resolution=GateResolution.RESOLVED.value,
        detail=detail,
        last_scanned_at=now,
        last_completed_page=last_completed_page,
        next_page=None,
        total_items=total_items,
        persisted_count=(
            len(items) if persisted_count is None else persisted_count
        ),
        counts=counts,
        shelf_counts=shelf_counts or {},
        items=items,
    )


async def _upsert_guarded(
    db: AsyncSession, store_id: str, entries: Sequence[Any], now: str
) -> list[Main34Item]:
    try:
        return await upsert_scan_entries(db, store_id, entries, now)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


async def _load_ordered_items(
    db: AsyncSession, store_id: str, row_ids: list[str]
) -> list[Main34Item]:
    if not row_ids:
        return []
    rows = list(
        (
            await db.execute(
                select(Main34Item).where(
                    Main34Item.store_id == store_id,
                    Main34Item.id.in_(row_ids),
                )
            )
        ).scalars()
    )
    by_id = {row.id: row for row in rows}
    ordered = []
    for row_id in row_ids:
        if (row := by_id.get(row_id)) is not None:
            await db.refresh(row)
            ordered.append(row)
    return ordered


@dataclass(frozen=True)
class ScanProgressUpdate:
    """Progress snapshot emitted by :func:`execute_store_scan`."""

    phase: str
    start_page: int
    last_completed_page: int | None
    next_page: int | None
    pages_scanned: int
    total_items: int | None
    page_size: int
    persisted_count: int


async def execute_store_scan(
    db: AsyncSession,
    store_id: str,
    body: ScanRequest,
    *,
    scan_driver: Any,
    mtop_transport: Any,
    manager: Any,
    cookies_resolver: Callable[[Any, Any], Any],
    error_formatter: Callable[[Any], str],
    on_progress: Callable[[ScanProgressUpdate], Any] | None = None,
) -> ScanResponse:
    """Execute progressive store scan over MTOP or CDP fallback."""
    started = time.monotonic()
    store = await repo.require_taobao_store(db, store_id)
    now = repo.now_iso()
    if body.items:
        touched = await _upsert_guarded(db, store_id, body.items, now)
        return _scan_ok_response(
            store_id,
            now,
            await repo.build_counts(db, store_id),
            await repo.hydrate_items(db, touched),
            shelf_counts=await build_shelf_counts(db, store_id),
        )
    if scan_driver is None and mtop_transport is None:
        return await _scan_human_gate(
            db,
            store_id,
            'SCANNER_UNAVAILABLE: No verified Qianniu scanner injected; '
            'provide scanned item records to inventory',
        )

    effective_start = body.start_page
    prior_persisted = 0
    prior_last_completed: int | None = None
    prior_total_items: int | None = None
    prior_page_size = 20
    if body.resume:
        ckpt = await load_scan_checkpoint(store_id)
        if ckpt is not None and ckpt.next_page >= 1:
            if body.start_page == 1:
                effective_start = ckpt.next_page
            prior_persisted = max(0, ckpt.persisted_count)
            prior_last_completed = ckpt.last_completed_page
            prior_total_items = ckpt.total_items
            prior_page_size = ckpt.page_size or 20

    row_ids: list[str] = []
    item_ids: set[str] = set()
    state: dict[str, Any] = {
        'last_completed_page': prior_last_completed,
        'next_page': effective_start,
        'pages_scanned': 0,
        'total_items': prior_total_items,
        'page_size': prior_page_size,
        'persisted_count': prior_persisted,
    }

    async def _emit(phase: str) -> None:
        if on_progress is None:
            return
        await _maybe_await(
            on_progress(
                ScanProgressUpdate(
                    phase=phase,
                    start_page=effective_start,
                    last_completed_page=state['last_completed_page'],
                    next_page=state['next_page'],
                    pages_scanned=state['pages_scanned'],
                    total_items=state['total_items'],
                    page_size=state['page_size'],
                    persisted_count=state['persisted_count'],
                )
            )
        )

    async def _on_page(page_result: ScannedPageResult) -> None:
        rows = await _upsert_guarded(db, store_id, page_result.items, now)
        for row in rows:
            if row.id not in row_ids:
                row_ids.append(row.id)
        item_ids.update(item.item_id for item in page_result.items)
        state['pages_scanned'] += 1
        pag = page_result.pagination
        if pag is not None:
            state['last_completed_page'] = pag.current_page
            state['next_page'] = pag.next_page if pag.has_next_page else None
            state['total_items'] = pag.total_items
            state['page_size'] = pag.page_size
        else:
            last_p = (state['last_completed_page'] or (effective_start - 1)) + 1
            state['last_completed_page'] = last_p
            state['next_page'] = last_p + 1
        state['persisted_count'] = prior_persisted + len(row_ids)
        await _emit('scanning_pages')

    await _emit('scanning_pages')
    used_mtop: MtopScanTransport | PageMtopScanTransport | None = None
    try:
        if mtop_transport is not None and body.mode in ('auto', 'mtop'):
            used_mtop = mtop_transport
            prog = await used_mtop.scan_inventory_pages(
                start_page=effective_start, on_page=_on_page
            )
        elif isinstance(scan_driver, (MtopScanTransport, PageMtopScanTransport)):
            used_mtop = scan_driver
            prog = await used_mtop.scan_inventory_pages(
                start_page=effective_start, on_page=_on_page
            )
        elif body.mode != 'cdp' and isinstance(scan_driver, CdpSucaiDriver):
            cookies = await cookies_resolver(store, manager)
            used_mtop = (
                MtopScanTransport(cookies)
                if cookies
                else PageMtopScanTransport(scan_driver)
            )
            prog = await used_mtop.scan_inventory_pages(
                start_page=effective_start, on_page=_on_page
            )
            stub = (
                isinstance(used_mtop, PageMtopScanTransport)
                and used_mtop.page_executor.saw_empty_stub_eval
            )
            sdk_missing = (
                not prog.ok
                and prog.pages_scanned == 0
                and prog.error is not None
                and (prog.error.code == ScanErrorCode.SDK_UNAVAILABLE or stub)
            )
            if sdk_missing and body.mode == 'auto':
                used_mtop = None
                prog = await scan_store_inventory_pages(
                    scan_driver, start_page=effective_start, on_page=_on_page
                )
        else:
            prog = await scan_store_inventory_pages(
                scan_driver, start_page=effective_start, on_page=_on_page
            )
    except asyncio.CancelledError:
        next_pg = state['next_page'] or effective_start
        await save_scan_checkpoint(
            ScanCheckpoint(
                store_id=store_id,
                mode=body.mode,
                next_page=next_pg,
                last_completed_page=state['last_completed_page'],
                total_items=state['total_items'],
                page_size=state['page_size'],
                persisted_count=state['persisted_count'],
                updated_at=repo.now_iso(),
            )
        )
        logger.info(
            'main_3_4 scan cancelled: store=%s last_page=%s next_page=%s '
            'persisted=%s elapsed=%.1fs',
            store_id[:8],
            state['last_completed_page'],
            next_pg,
            state['persisted_count'],
            time.monotonic() - started,
        )
        raise

    if not prog.ok:
        next_pg = prog.next_page or effective_start
        err_code = getattr(
            getattr(prog.error, 'code', None), 'value', 'SCAN_ERROR'
        )
        logger.warning(
            'main_3_4 scan stopped: store=%s mode=%s code=%s last_page=%s '
            'next_page=%s persisted=%s total=%s elapsed=%.1fs',
            store_id[:8],
            body.mode,
            err_code,
            prog.last_completed_page,
            next_pg,
            state['persisted_count'],
            prog.total_items,
            time.monotonic() - started,
        )
        await save_scan_checkpoint(
            ScanCheckpoint(
                store_id=store_id,
                mode=body.mode,
                next_page=next_pg,
                last_completed_page=prog.last_completed_page,
                total_items=prog.total_items,
                page_size=(
                    prog.pagination.page_size if prog.pagination else 20
                ),
                persisted_count=state['persisted_count'],
                updated_at=now,
            )
        )
        return await _scan_human_gate(
            db,
            store_id,
            error_formatter(prog.error),
            last_completed_page=prog.last_completed_page,
            next_page=next_pg,
            total_items=prog.total_items,
            persisted_count=len(row_ids),
        )

    if used_mtop is not None:
        await _emit('scanning_shelf')
        if prog.total_items == 0:
            on_sale_ids, in_stock_ids, shelf_err = set(), set(), None
        else:
            db_active = set(
                await db.scalars(
                    select(Main34Item.item_id).where(
                        Main34Item.store_id == store_id,
                        Main34Item.shelf_status.is_distinct_from('delisted'),
                    )
                )
            )
            known = db_active if len(db_active) == prog.total_items else None
            on_sale_ids, in_stock_ids, shelf_err = await collect_shelf_item_ids(
                used_mtop, known_active_ids=known
            )
        await apply_shelf_statuses(db, store_id, on_sale_ids, in_stock_ids, now)
        if shelf_err is not None:
            logger.warning(
                'main_3_4 shelf scan failed: store=%s code=%s persisted=%s '
                'elapsed=%.1fs',
                store_id[:8],
                getattr(
                    getattr(shelf_err, 'code', None), 'value', 'SCAN_ERROR'
                ),
                state['persisted_count'],
                time.monotonic() - started,
            )
            return await _scan_human_gate(
                db,
                store_id,
                error_formatter(shelf_err),
                last_completed_page=prog.last_completed_page,
                next_page=None,
                total_items=prog.total_items,
                persisted_count=len(row_ids),
            )

    if prog.complete_from_page_one:
        await _emit('reconciling')
        await reconcile_delisted_items(db, store_id, item_ids, now)
    await clear_scan_checkpoint(store_id)
    await _emit('done')

    touched = await _load_ordered_items(db, store_id, row_ids)
    anomaly_detail = (
        f'ANOMALIES: {len(prog.anomalies)} item(s) with 0 source 1:1 images'
        if prog.anomalies
        else None
    )
    logger.info(
        'main_3_4 scan completed: store=%s pages=%s persisted=%s total=%s '
        'elapsed=%.1fs',
        store_id[:8],
        prog.pages_scanned,
        len(touched),
        prog.total_items,
        time.monotonic() - started,
    )
    return _scan_ok_response(
        store_id,
        now,
        await repo.build_counts(db, store_id),
        await repo.hydrate_items(db, touched),
        detail=anomaly_detail,
        shelf_counts=await build_shelf_counts(db, store_id),
        last_completed_page=prog.last_completed_page,
        total_items=prog.total_items,
        persisted_count=len(touched),
    )
