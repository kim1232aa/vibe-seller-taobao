"""Dependency providers and wiring helpers for the 3:4 workbench router."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime, timedelta
import logging
from typing import Any

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app import vision
from app.database import get_db
from app.main_3_4.orchestrator import (
    FetcherLike,
    OrchestrationResult,
    generate_candidates_for_item,
)
from app.main_3_4.qianniu_spec import (
    DEFAULT_MANUAL_UPLOAD_URL,
    VERIFIED_ALL_SUCAI_ROUTE,
)
from app.main_3_4.repository import is_supported_store, store_platforms
from app.main_3_4.review import VisionReviewer
from app.main_3_4.scan_transport import CdpScanDriver
from app.main_3_4.scanner import QianniuScanTransport
from app.main_3_4.session_provider import (
    CdpConnector,
    make_session_provider,
    resolve_session_for_store,
)
from app.main_3_4.source_fetcher import HttpSourceImageFetcher
from app.main_3_4.sucai_transport import SucaiWritebackTransport
from app.main_3_4.vision_reviewer import MagpieVisionReviewer
from app.main_3_4.writeback import WritebackContract
from app.models.store import Store
from app.vision_magpie import validate_magpie_base_url

logger = logging.getLogger(__name__)

CandidateGeneratorFn = Callable[..., Awaitable[OrchestrationResult]]


def get_browser_manager() -> Any:
    """Return the runtime ``BrowserManager`` singleton (overrideable)."""
    from app.browser.manager import browser_manager  # noqa: PLC0415

    return browser_manager


def get_session_connector() -> CdpConnector | None:
    """Return an optional CDP connector override for tests (None = real)."""
    return None


async def _request_resources() -> AsyncIterator[
    list[Callable[[], Awaitable[None]]]
]:
    closers: list[Callable[[], Awaitable[None]]] = []
    try:
        yield closers
    finally:
        for close in reversed(closers):
            try:
                await close()
            except Exception:
                logger.debug('CDP session cleanup failed', exc_info=True)


def _unwrap_dep(value: Any, fallback: Callable[[], Any]) -> Any:
    return fallback() if hasattr(value, 'dependency') else value


async def _load_taobao_store(
    store_id: str | None, db: Any
) -> tuple[Store, str] | None:
    if not store_id or db is None or hasattr(db, 'dependency'):
        return None
    get_fn = getattr(db, 'get', None)
    if not callable(get_fn):
        return None
    store = await get_fn(Store, store_id)
    if store is None or not is_supported_store(store):
        return None
    platform_id = next(
        (p for p in store_platforms(store) if p in ('taobao', 'tmall')),
        'taobao',
    )
    return store, platform_id


def get_vision_reviewer() -> VisionReviewer | None:
    """Build ``MagpieVisionReviewer`` when Magpie key + https base exist."""
    key = vision.get_magpie_api_key()
    base = vision.get_magpie_base_url()
    if not key or not base:
        return None
    try:
        validate_magpie_base_url(base)
    except vision.VisionConfigError:
        return None
    return MagpieVisionReviewer()


async def get_writeback_contract(
    store_id: str | None = None,
    db: AsyncSession | None = Depends(get_db),
    manager: Any = Depends(get_browser_manager),
    connector: CdpConnector | None = Depends(get_session_connector),
    _closers: list[Callable[[], Awaitable[None]]] | None = Depends(
        _request_resources
    ),
) -> WritebackContract:
    """Dependency hook for verified writeback route + session; fail-closed."""
    resolved = await _load_taobao_store(store_id, db)
    if resolved is None:
        return WritebackContract()
    store, platform_id = resolved
    resolved_manager = _unwrap_dep(manager, get_browser_manager)
    resolved_connector = _unwrap_dep(connector, get_session_connector)

    opened, cleanup = await resolve_session_for_store(
        store,
        manager=resolved_manager,
        connector=resolved_connector,
    )
    if opened is None:
        return WritebackContract()
    if isinstance(_closers, list) and cleanup is not None:
        _closers.append(cleanup)

    return WritebackContract(
        transport=SucaiWritebackTransport(opened.driver, store_name=store.name),
        verified_route=VERIFIED_ALL_SUCAI_ROUTE,
        session_provider=make_session_provider(
            opened, manager=resolved_manager, platform_id=platform_id
        ),
        manual_upload_url=DEFAULT_MANUAL_UPLOAD_URL,
    )


async def get_scan_driver(
    store_id: str | None = None,
    db: AsyncSession | None = Depends(get_db),
    manager: Any = Depends(get_browser_manager),
    connector: CdpConnector | None = Depends(get_session_connector),
    _closers: list[Callable[[], Awaitable[None]]] | None = Depends(
        _request_resources
    ),
) -> CdpScanDriver | QianniuScanTransport | None:
    """Dependency hook for an authenticated CDP scan driver; fail-closed."""
    resolved = await _load_taobao_store(store_id, db)
    if resolved is None:
        return None
    store, _platform_id = resolved
    resolved_manager = _unwrap_dep(manager, get_browser_manager)
    resolved_connector = _unwrap_dep(connector, get_session_connector)

    opened, cleanup = await resolve_session_for_store(
        store,
        manager=resolved_manager,
        connector=resolved_connector,
    )
    if opened is None:
        return None
    if isinstance(_closers, list) and cleanup is not None:
        _closers.append(cleanup)
    return opened.driver


def get_source_fetcher() -> FetcherLike:
    """Dependency hook for source-image downloads; defaults to SSRF-safe httpx."""
    return HttpSourceImageFetcher()


def get_candidate_generator() -> CandidateGeneratorFn:
    """Dependency hook returning the candidate generation orchestrator."""
    return generate_candidates_for_item


def monotonic_iso_clock(after_iso: str | None) -> Callable[[], str]:
    """Return a clock strictly later than *after_iso* for ordered retries."""

    def _clock() -> str:
        now_dt = datetime.now(UTC)
        if after_iso:
            try:
                prev_dt = datetime.fromisoformat(after_iso)
                if prev_dt.tzinfo is None:
                    prev_dt = prev_dt.replace(tzinfo=UTC)
                if now_dt <= prev_dt:
                    now_dt = prev_dt + timedelta(microseconds=1)
            except ValueError:
                pass
        return now_dt.isoformat()

    return _clock


def format_scan_error_detail(exc: Any) -> str:
    """Format ``<CODE>: <evidence>`` for ScanResponse.detail."""
    evidence = (getattr(exc, 'evidence', '') or '').strip()
    message = (getattr(exc, 'message', '') or '').strip()
    code = getattr(getattr(exc, 'code', None), 'value', 'SCAN_ERROR')
    reason = evidence or message or 'scan failed'
    return f'{code}: {reason}'
