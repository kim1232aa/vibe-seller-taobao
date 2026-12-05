"""Submit, monitor, and cancel background 3:4 inventory scan jobs."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import logging
import os
from typing import Any

from fastapi import APIRouter, Body, Depends, FastAPI, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.browser.taobao_slider import solve_slider
from app.database import async_session, get_db
from app.main_3_4 import repository as repo
from app.main_3_4.mtop_scan_transport import MtopScanTransport
from app.main_3_4.scan_jobs import (
    ScanJobManager,
    ScanJobOut,
    ScanProgressCallback,
)
from app.main_3_4.scan_transport import execute_store_scan
from app.main_3_4.schemas import ScanRequest, ScanResponse
from app.main_3_4.session_provider import resolve_session_for_store
from app.main_3_4.wiring import (
    _unwrap_dep,
    format_scan_error_detail,
    get_browser_manager,
    get_mtop_scan_transport,
    get_scan_driver,
    get_session_connector,
    is_external_store_session,
    resolve_managed_mtop_cookies,
)
from app.main_3_4.x5sec import auto_solve_enabled, page_send
from app.models.user import User
from app.routers.main_3_4_video_status import apply_scanned_video_status

logger = logging.getLogger(__name__)


async def _refresh_managed_browser_cookies(
    store: Any, mgr: Any, db: AsyncSession
) -> dict[str, str]:
    if mgr is None or is_external_store_session(store, mgr):
        return {}
    get_ctx = getattr(mgr, 'get_context', None)
    ctx = get_ctx(store.id) if callable(get_ctx) else None
    start_fn = getattr(mgr, 'start_session', None)
    if (
        ctx is None
        and callable(start_fn)
        and not os.environ.get('PYTEST_CURRENT_TEST')
    ):
        try:
            await start_fn(store, db)
            ctx = get_ctx(store.id) if callable(get_ctx) else None
        except Exception:
            return {}
    if ctx is None:
        return {}
    pages = [
        p
        for p in (getattr(ctx, 'pages', None) or ())
        if not getattr(p, 'is_closed', lambda: False)()
    ]
    page = pages[0] if pages else None
    if page is None and callable(getattr(ctx, 'new_page', None)):
        try:
            page = await ctx.new_page()
        except Exception:
            page = None
    if page is not None and callable(getattr(page, 'goto', None)):
        try:
            await page.goto(
                'https://myseller.taobao.com/home.htm/SellManage/all_sucai?current=1&pageSize=20',
                wait_until='commit',
                timeout=10000,
            )
            await asyncio.sleep(2.5)
            if auto_solve_enabled() and callable(
                getattr(page, 'evaluate', None)
            ):
                has_baxia = await page.evaluate(
                    '() => {'
                    '  const el = document.querySelector("#baxia-dialog-content, .baxia-dialog");'
                    '  return !!(el && el.getClientRects().length > 0);'
                    '}'
                )
                if has_baxia:
                    send = await page_send(page)
                    await solve_slider(send)
                    await asyncio.sleep(2.0)
        except Exception:
            logger.debug(
                'Managed cookie refresh navigation failed', exc_info=True
            )
    return await resolve_managed_mtop_cookies(store, mgr)


def get_scan_job_manager(app: FastAPI) -> ScanJobManager:
    manager = getattr(app.state, 'main_3_4_scan_jobs', None)
    if manager is None or manager.session_factory is not async_session:
        app.state.main_3_4_scan_jobs = ScanJobManager(async_session)
    return app.state.main_3_4_scan_jobs


@asynccontextmanager
async def _lifespan(app: FastAPI):
    manager = get_scan_job_manager(app)
    await manager.recover()
    try:
        yield
    finally:
        await manager.stop()


scan_jobs_router = APIRouter(prefix='/scan-jobs', lifespan=_lifespan)


@scan_jobs_router.post('', response_model=ScanJobOut, status_code=202)
async def create_scan_job(
    store_id: str,
    request: Request,
    body: ScanRequest = Body(default_factory=ScanRequest),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
    mtop_transport: Any = Depends(get_mtop_scan_transport),
    browser_mgr: Any = Depends(get_browser_manager),
    connector: Any = Depends(get_session_connector),
):
    """Queue or attach to the active background inventory scan for a store."""
    await repo.require_taobao_store(db, store_id)
    scan_mgr = get_scan_job_manager(request.app)
    resolved_mtop = _unwrap_dep(mtop_transport, get_mtop_scan_transport)
    resolved_browser_mgr = _unwrap_dep(browser_mgr, get_browser_manager)
    resolved_connector = _unwrap_dep(connector, get_session_connector)
    driver_override = request.app.dependency_overrides.get(get_scan_driver)

    async def runner(
        req: ScanRequest, on_progress: ScanProgressCallback
    ) -> ScanResponse:
        cleanup = None
        scan_driver: Any = None
        effective_mtop = resolved_mtop
        session_failures: list[Any] = []
        try:
            async with scan_mgr.session_factory() as worker_db:
                store = await repo.require_taobao_store(worker_db, store_id)
                if effective_mtop is None:
                    if driver_override is not None:
                        cand = driver_override()
                        if hasattr(cand, '__await__'):
                            scan_driver = await cand
                        else:
                            scan_driver = cand
                    else:
                        if req.mode != 'cdp' and not is_external_store_session(
                            store, resolved_browser_mgr
                        ):
                            cookies = await resolve_managed_mtop_cookies(
                                store, resolved_browser_mgr
                            )
                            if cookies:
                                effective_mtop = MtopScanTransport(
                                    cookies,
                                    cookie_refresher=lambda: (
                                        _refresh_managed_browser_cookies(
                                            store,
                                            resolved_browser_mgr,
                                            worker_db,
                                        )
                                    ),
                                )
                        if effective_mtop is None:
                            opened, cleanup = await resolve_session_for_store(
                                store,
                                manager=resolved_browser_mgr,
                                connector=resolved_connector,
                                failure_reason=session_failures.append,
                            )
                            if (
                                opened is None
                                and not getattr(
                                    store, 'external_cdp_port', None
                                )
                                and resolved_browser_mgr is not None
                                and callable(
                                    getattr(
                                        resolved_browser_mgr,
                                        'start_session',
                                        None,
                                    )
                                )
                            ):
                                try:
                                    await resolved_browser_mgr.start_session(
                                        store, worker_db
                                    )
                                    session_failures.clear()
                                    opened, cleanup = (
                                        await resolve_session_for_store(
                                            store,
                                            manager=resolved_browser_mgr,
                                            connector=resolved_connector,
                                            failure_reason=session_failures.append,
                                        )
                                    )
                                except Exception:
                                    logger.warning(
                                        'Auto-starting store browser for scan '
                                        'failed: store=%s',
                                        store_id[:8],
                                        exc_info=True,
                                    )
                            if opened is not None:
                                if opened.session.external:
                                    from app.browser.external_cdp import (  # noqa: PLC0415
                                        assert_external_action_allowed,
                                    )

                                    assert_external_action_allowed(
                                        opened.session, 'open_tab'
                                    )
                                scan_driver = opened.driver
                            elif any(
                                f == 'login_redirect'
                                or getattr(f, 'reason', '') == 'login_redirect'
                                for f in session_failures
                            ):
                                from app.main_3_4.scan_transport import (  # noqa: PLC0415
                                    build_shelf_counts,
                                )
                                from app.taobao_publish.submit_contract import (  # noqa: PLC0415
                                    GateResolution,
                                )

                                return ScanResponse(
                                    ok=False,
                                    store_id=store_id,
                                    scanned_count=0,
                                    gate_resolution=(
                                        GateResolution.HUMAN_REQUIRED.value
                                    ),
                                    detail=(
                                        'LOGIN_REQUIRED: Qianniu session '
                                        'redirected to login'
                                    ),
                                    counts=await repo.build_counts(
                                        worker_db, store_id
                                    ),
                                    shelf_counts=await build_shelf_counts(
                                        worker_db, store_id
                                    ),
                                    items=[],
                                )
                scan = await execute_store_scan(
                    worker_db,
                    store_id,
                    req,
                    scan_driver=scan_driver,
                    mtop_transport=effective_mtop,
                    manager=resolved_browser_mgr,
                    cookies_resolver=resolve_managed_mtop_cookies,
                    error_formatter=format_scan_error_detail,
                    on_progress=on_progress,
                )
                if req.items:
                    return scan
                return await apply_scanned_video_status(
                    worker_db, store, resolved_browser_mgr, scan
                )
        finally:
            if cleanup is not None:
                try:
                    await cleanup()
                except Exception:
                    logger.debug(
                        'Background scan CDP cleanup failed', exc_info=True
                    )

    return await scan_mgr.submit(store_id, user.id, body, runner)


@scan_jobs_router.get('/latest', response_model=ScanJobOut | None)
async def get_latest_scan_job(
    store_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    await repo.require_store(db, store_id)
    return await get_scan_job_manager(request.app).get_latest(store_id)


@scan_jobs_router.get('/{job_id}', response_model=ScanJobOut)
async def get_scan_job(
    store_id: str,
    job_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    await repo.require_store(db, store_id)
    job = await get_scan_job_manager(request.app).get(store_id, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail='Scan job not found')
    return job


@scan_jobs_router.post('/{job_id}/cancel', response_model=ScanJobOut)
async def cancel_scan_job(
    store_id: str,
    job_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    await repo.require_store(db, store_id)
    job = await get_scan_job_manager(request.app).cancel(store_id, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail='Scan job not found')
    return job
