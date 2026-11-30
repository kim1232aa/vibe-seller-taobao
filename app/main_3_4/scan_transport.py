"""CDP & progressive page scan transport, DB upsert, and shelf reconciliation."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
import inspect
import json
from pathlib import Path
import re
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

DEFAULT_MAX_SCAN_PAGES = 50
_RESCANNABLE_STATUSES = (
    WorkbenchItemStatus.UNSCANNED.value,
    WorkbenchItemStatus.MISSING_3_4.value,
    WorkbenchItemStatus.DONE.value,
)
_SAFE_STORE_ID_RE = re.compile(r'^[A-Za-z0-9_-]{1,128}$')


@runtime_checkable
class CdpScanDriver(Protocol):
    """Protocol for an injected CDP driver matching M17's page shape."""

    def open_page(self, url: str) -> Any: ...

    def evaluate(self, script: str) -> Any: ...

    def wait(self, target: str | int = '#icestarkNode') -> Any: ...


@dataclass(frozen=True)
class ScanCheckpoint:
    """Per-store progressive scan checkpoint for manual resume after block."""

    store_id: str
    mode: str
    next_page: int
    last_completed_page: int | None
    total_items: int | None
    page_size: int
    persisted_count: int
    updated_at: str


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
            entry, has_valid_3_4_fn=repo.has_valid_3_4_image
        )
        shelf = getattr(entry, 'shelf_status', None)
        if shelf is not None and shelf not in VALID_SHELF_STATUSES:
            raise ValueError(f'Invalid shelf_status: {shelf!r}')
        records.append((*norm, shelf))

    touched: list[Main34Item] = []
    by_item_id: dict[str, Main34Item] = {}
    for (
        item_id,
        title,
        srcs,
        cur_imgs,
        occ_json,
        scanned_status,
        shelf,
    ) in records:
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
            if occ_json is not None:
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
    for row in touched:
        await db.refresh(row)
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


def _checkpoint_path(store_id: str) -> Path | None:
    if not isinstance(store_id, str) or not _SAFE_STORE_ID_RE.fullmatch(
        store_id
    ):
        return None
    root = repo.VIBE_SELLER_DIR / 'data' / 'main_3_4_scan_checkpoints'
    return root / f'{store_id}.json'


def _read_checkpoint_sync(path: Path) -> ScanCheckpoint | None:
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(raw, dict):
            return None
        return ScanCheckpoint(
            store_id=str(raw['store_id']),
            mode=str(raw.get('mode') or 'auto'),
            next_page=int(raw['next_page']),
            last_completed_page=(
                int(raw['last_completed_page'])
                if raw.get('last_completed_page') is not None
                else None
            ),
            total_items=(
                int(raw['total_items'])
                if raw.get('total_items') is not None
                else None
            ),
            page_size=int(raw.get('page_size') or 20),
            persisted_count=int(raw.get('persisted_count') or 0),
            updated_at=str(raw.get('updated_at') or ''),
        )
    except (OSError, KeyError, TypeError, ValueError):
        return None


def _write_checkpoint_sync(path: Path, checkpoint: ScanCheckpoint) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(asdict(checkpoint), ensure_ascii=False),
        encoding='utf-8',
    )


def _delete_checkpoint_sync(path: Path) -> None:
    if path.exists():
        path.unlink()


async def load_scan_checkpoint(store_id: str) -> ScanCheckpoint | None:
    """Load the saved scan checkpoint for *store_id*, if any."""
    path = _checkpoint_path(store_id)
    if path is None:
        return None
    return await asyncio.to_thread(_read_checkpoint_sync, path)


async def save_scan_checkpoint(checkpoint: ScanCheckpoint) -> None:
    """Persist *checkpoint* off the event loop for subsequent resume."""
    path = _checkpoint_path(checkpoint.store_id)
    if path is None:
        return
    await asyncio.to_thread(_write_checkpoint_sync, path, checkpoint)


async def clear_scan_checkpoint(store_id: str) -> None:
    """Remove any saved scan checkpoint after a complete scan."""
    path = _checkpoint_path(store_id)
    if path is None:
        return
    await asyncio.to_thread(_delete_checkpoint_sync, path)


def apply_item_filters(
    stmt: Any,
    *,
    status: str | None = None,
    shelf_status: str | None = None,
    q: str | None = None,
) -> Any:
    """Apply validated status/shelf_status/search filters to item query."""
    if status:
        if status not in {s.value for s in WorkbenchItemStatus}:
            raise HTTPException(400, detail=f'Invalid status filter: {status}')
        stmt = stmt.where(Main34Item.status == status)
    if shelf_status is not None and shelf_status != '':
        if shelf_status not in repo.VALID_SHELF_STATUSES:
            raise HTTPException(
                400, detail=f'Invalid shelf_status filter: {shelf_status}'
            )
        stmt = stmt.where(Main34Item.shelf_status == shelf_status)
    if q and q.strip():
        needle = f'%{q.strip()}%'
        stmt = stmt.where(
            Main34Item.title.ilike(needle) | Main34Item.item_id.ilike(needle)
        )
    return stmt


async def build_shelf_counts(db: AsyncSession, store_id: str) -> dict[str, int]:
    """Count items by ``shelf_status`` (on_sale/in_stock/delisted/unknown)."""
    rows = (
        await db.execute(
            select(Main34Item.shelf_status).where(
                Main34Item.store_id == store_id
            )
        )
    ).scalars()
    counts = {'on_sale': 0, 'in_stock': 0, 'delisted': 0, 'unknown': 0}
    total = 0
    for shelf in rows:
        key = shelf if shelf in counts else 'unknown'
        counts[key] += 1
        total += 1
    counts['total'] = total
    return counts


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
) -> ScanResponse:
    """Execute progressive store scan over MTOP or CDP fallback."""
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
    if body.resume and body.start_page == 1:
        ckpt = await load_scan_checkpoint(store_id)
        if ckpt is not None and ckpt.next_page >= 1:
            effective_start = ckpt.next_page

    row_ids: list[str] = []
    item_ids: set[str] = set()

    async def _on_page(page_result: ScannedPageResult) -> None:
        rows = await _upsert_guarded(db, store_id, page_result.items, now)
        for row in rows:
            if row.id not in row_ids:
                row_ids.append(row.id)
        item_ids.update(item.item_id for item in page_result.items)

    used_mtop: MtopScanTransport | PageMtopScanTransport | None = None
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

    if not prog.ok:
        next_pg = prog.next_page or effective_start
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
                persisted_count=len(row_ids),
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
        if prog.total_items == 0:
            on_sale_ids, in_stock_ids, shelf_err = set(), set(), None
        else:
            on_sale_ids, in_stock_ids, shelf_err = await collect_shelf_item_ids(
                used_mtop
            )
        if shelf_err is not None:
            return await _scan_human_gate(
                db,
                store_id,
                error_formatter(shelf_err),
                last_completed_page=prog.last_completed_page,
                next_page=None,
                total_items=prog.total_items,
                persisted_count=len(row_ids),
            )
        await apply_shelf_statuses(db, store_id, on_sale_ids, in_stock_ids, now)

    if prog.complete_from_page_one:
        await reconcile_delisted_items(db, store_id, item_ids, now)
    await clear_scan_checkpoint(store_id)

    touched = await _load_ordered_items(db, store_id, row_ids)
    anomaly_detail = (
        f'ANOMALIES: {len(prog.anomalies)} item(s) with 0 source 1:1 images'
        if prog.anomalies
        else None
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
