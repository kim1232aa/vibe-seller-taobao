import asyncio
import logging
import os

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.browser import aux_browser
from app.browser.launch_guards import BrowserBusyError
from app.browser.manager import browser_manager
from app.browser.win_app_locator import ZINIAO_SPEC, locate
from app.browser.ziniao_launcher import build_launcher_bat
from app.database import get_db
from app.main_3_4.x5sec import (
    challenge_status,
    open_challenge,
    recover_punish,
)
from app.models.app_settings import AppSettings
from app.models.store import Store
from app.models.user import User

logger = logging.getLogger(__name__)

router = APIRouter(tags=['browser'])

_CHALLENGE_BASELINE: dict[str, dict[str, object]] = {}


@router.get('/api/ziniao/launcher')
async def download_ziniao_launcher():
    """Download the Ziniao WebDriver launcher batch file.

    Generated at download time (``app/browser/ziniao_launcher.py``)
    with the exe path the shared locator found on this machine, so a
    double-click launches a custom install dir — a Chinese-named
    folder on any drive — exactly like a default one. When nothing is
    located, the script keeps the conventional-path fallback list.
    """
    located = await asyncio.to_thread(locate, ZINIAO_SPEC)
    if located:
        logger.info(
            'ziniao launcher baked with located exe: %s', located.exe_path
        )
    bat = build_launcher_bat(located.exe_path if located else None)
    return Response(
        content=bat,
        media_type='application/octet-stream',
        headers={
            'Content-Disposition': 'attachment; filename="ziniao_webdriver.bat"'
        },
    )


@router.post('/api/browser/web/start')
async def start_web_browser(
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    """Start (or reuse) the store-less orchestrator web browser.

    The web wrapper (``bin/_web/browser-use``) calls this lazily on
    first use, mirroring ``POST /api/stores/{id}/browser/start`` for
    store browsers.
    """
    try:
        await browser_manager.start_web_session(db)
    except BrowserBusyError as e:
        # Busy is not broken — see the same branch in stores.py.
        raise HTTPException(status_code=503, detail=str(e)) from e
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f'Failed to start web browser: {e}',
        ) from e
    return {'ok': True}


async def _store_page(store_id: str, store: Store, db: AsyncSession):
    context = browser_manager.get_context(store_id)
    if context is None:
        await browser_manager.ensure_session(store, db)
        context = browser_manager.get_context(store_id)
    if context is None:
        raise HTTPException(
            status_code=409, detail='Browser session is unavailable'
        )
    pages = [page for page in context.pages if not page.is_closed()]
    return pages[0] if pages else await context.new_page()


@router.post('/api/stores/{store_id}/captcha/solve')
async def solve_captcha(
    store_id: str,
    mode: str = Query('manual', pattern='^(manual|auto)$'),
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    """Open a punish challenge, or try to clear it, on the store's browser.

    ``manual`` (default) opens the challenge page and leaves the drag to a
    person; poll the status endpoint to learn when it passed. ``auto`` runs the
    slider solver once, which works on the login page but is still rejected on
    the upload endpoint.
    """
    store = await db.get(Store, store_id)
    if not store:
        raise HTTPException(status_code=404, detail='Store not found')
    try:
        page = await _store_page(store_id, store, db)
    except BrowserBusyError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    if mode == 'auto':
        return await recover_punish(page)
    opened = await open_challenge(page)
    if opened.get('opened'):
        _CHALLENGE_BASELINE[store_id] = {
            'url': opened.get('url'),
            'before': opened.get('x5sec_before'),
        }
    return opened


@router.get('/api/stores/{store_id}/captcha/status')
async def captcha_state(
    store_id: str,
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    """Report whether the manually cleared challenge produced a new cookie."""
    store = await db.get(Store, store_id)
    if not store:
        raise HTTPException(status_code=404, detail='Store not found')
    page = await _store_page(store_id, store, db)
    saved = _CHALLENGE_BASELINE.get(store_id) or {}
    return await challenge_status(
        page,
        url=saved.get('url'),
        before=saved.get('before'),
    )


@router.post('/api/stores/{store_id}/browser/aux/start')
async def start_aux_browser(
    store_id: str,
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    """Lazily start (or return) a store's AUX browser.

    The aux browser is the store's independent, LOGIN-LESS Chromium for
    sites the main (Ziniao) browser restricts — see
    ``app/browser/aux_browser.py``. The store wrapper's
    ``--session {slug}-aux`` branch calls this and attaches its daemon
    to the returned ``ws`` endpoint (this store's own aux proxy), so an
    aux session can never ambiently attach to another store's browser.
    """
    store = await db.get(Store, store_id)
    if not store:
        raise HTTPException(status_code=404, detail='Store not found')
    if os.environ.get('CI') == 'true':
        headless = True
    else:
        row = await db.get(AppSettings, 'browser_headless')
        headless = bool(row and row.value == 'true')
    try:
        return await aux_browser.start_aux(store, headless)
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f'Failed to start aux browser: {e}',
        ) from e
