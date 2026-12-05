import asyncio
import json
import logging
import os

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.browser import aux_browser
from app.browser.chrome import PROFILES_DIR
from app.browser.cookie_vault import CredentialVault, VaultUnavailableError
from app.browser.launch_guards import BrowserBusyError
from app.browser.manager import browser_manager
from app.browser.taobao_auth import autofill_login, platform_of
from app.browser.win_app_locator import ZINIAO_SPEC, locate
from app.browser.ziniao_launcher import build_launcher_bat
from app.database import get_db
from app.main_3_4.x5sec import (
    bring_page_to_front,
    challenge_status,
    challenge_tab,
    clear_pending_challenge,
    get_opened_challenge,
    get_pending_challenge,
    open_challenge,
    recover_punish,
    remember_challenge_opened,
)
from app.models.app_settings import AppSettings
from app.models.store import Store
from app.models.user import User
from app.taobao_publish.upload_gate import upload_gate

logger = logging.getLogger(__name__)

router = APIRouter(tags=['browser'])

# One autofill at a time per store: the dsh contract is a single explicit
# submit against one login page, and two fills into the same form race the
# same inputs. Keyed by store id; a request that arrives while the lock is
# held answers 409 instead of queueing a second submit.
_AUTOFILL_LOCKS: dict[str, asyncio.Lock] = {}


def _autofill_lock(store_id: str) -> asyncio.Lock:
    lock = _AUTOFILL_LOCKS.get(store_id)
    if lock is None:
        lock = _AUTOFILL_LOCKS[store_id] = asyncio.Lock()
    return lock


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


def _store_platforms(store: Store) -> list[str]:
    try:
        parsed = json.loads(store.platforms) if store.platforms else []
    except ValueError:
        return []
    if not isinstance(parsed, list):
        return []
    return [
        p
        for p in parsed
        if isinstance(p, str) and platform_of(p, 'seller') is not None
    ]


async def _stored_credentials(store: Store) -> tuple[str, str] | None:
    """Resolve the stored seller password for this store, or None.

    The dsh vault contract: one encrypted per-store password, decrypted
    in memory, used once, never logged or returned. A bound Ziniao
    account's password is the ZINIAO CLIENT login, not the Taobao seller
    account, so it is never filled into the site form. The username is
    the store name — CredentialVault stores the password only, so a
    wrong pairing is the site's own "账号或密码不正确", not a silent
    success.
    """
    try:
        vault = CredentialVault(PROFILES_DIR)
        password = await vault.get_password(store.id)
    except VaultUnavailableError:
        return None
    if not password:
        return None
    return store.name, password


@router.post('/api/stores/{store_id}/autofill-login')
async def autofill_store_login(
    store_id: str,
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    """One explicit account/password fill, like the dsh 自动登录 button.

    Ported from ``refs/dsh-plugin-shop-accounts/lib/autologin.mjs``: the
    caller is a user click, the fill runs once, and a failed judgement is
    reported as ``needsUser`` — never retried in the background, never a
    keepalive, never a captcha bypass. The slider still follows
    ``captcha_auto_solve`` (default off): with it off the helper only
    detects the slider and hands it to the person in the window.
    """
    store = await db.get(Store, store_id)
    if not store:
        raise HTTPException(status_code=404, detail='Store not found')
    platforms = _store_platforms(store)
    if not platforms:
        raise HTTPException(
            status_code=400,
            detail='This store has no Taobao-family seller platform '
            '(taobao / tmall / ali1688) to autofill',
        )
    creds = await _stored_credentials(store)
    if creds is None:
        raise HTTPException(
            status_code=409,
            detail=json.dumps(
                {
                    'status': 'no_credentials',
                    'reason': '本机没有保存该店铺的卖家账号密码'
                    '（加密凭据库），无法代填；'
                    '请先用密码登录一次或在设置里补上卖家账号',
                },
                ensure_ascii=False,
            ),
        )
    username, password = creds
    spec = platform_of(platforms[0], 'seller')
    if spec is None:  # guarded by _store_platforms; keep the type narrow
        raise HTTPException(status_code=400, detail='Unsupported platform')
    lock = _autofill_lock(store_id)
    if lock.locked():
        raise HTTPException(
            status_code=409,
            detail='该店铺已在代填中，请等这一轮结束再试',
        )
    async with lock:
        try:
            page = await _store_page(store_id, store, db)
        except BrowserBusyError as e:
            raise HTTPException(status_code=503, detail=str(e)) from e
        # autologin.mjs:450-462 — reuse a platform page when there is one;
        # otherwise open the login URL in this store's own window (never
        # a second browser). A page already on an https site is left
        # where it is so the site can show its own login redirect.
        if not str(getattr(page, 'url', '') or '').startswith('https://'):
            await page.goto(spec.login_url, wait_until='commit', timeout=8000)
        attempt = await autofill_login(page, spec, username, password)
    return {
        'status': attempt.status,
        'filled': attempt.status == 'submitted' or attempt.submitted,
        'logged_in': attempt.logged_in,
        'needsUser': not attempt.logged_in,
        'reason': attempt.hint or attempt.message or attempt.status,
        'fields': {
            'username': username,
            'submitted': attempt.submitted,
            'frame_id': attempt.frame_id,
            'selector': attempt.selector,
        },
        'platform': spec.id,
    }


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
    fallback = get_pending_challenge(store_id)
    saved = get_opened_challenge(store_id)
    if saved is not None:
        tab, url, before = saved
        if tab.context is page.context and not tab.is_closed():
            page = tab
            if mode == 'manual':
                await bring_page_to_front(tab)
                return {
                    'opened': True,
                    'url': url,
                    'x5sec_before': before,
                    'reason': None,
                }
        elif fallback:
            page = await challenge_tab(page, fallback)
    elif fallback:
        page = await challenge_tab(page, fallback)
    if mode == 'auto':
        await bring_page_to_front(page)
        opened = await recover_punish(page, fallback_url=fallback)
        if opened.get('cleared'):
            _verification_cleared(store_id)
    else:
        opened = await open_challenge(page, fallback_url=fallback)
    if opened.get('opened'):
        remember_challenge_opened(
            store_id, page, opened['url'], opened.get('x5sec_before')
        )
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
    saved = get_opened_challenge(store_id)
    url = before = None
    if saved is not None and saved[0].context is page.context:
        _, url, before = saved
    if url is None:
        return {
            'challenged': bool(get_pending_challenge(store_id)),
            'cleared': False,
            'x5sec_changed': False,
            'reason': 'no challenge baseline',
        }
    result = await challenge_status(page, url=url, before=before)
    if result.get('cleared'):
        _verification_cleared(store_id)
    return result


def _verification_cleared(store_id: str) -> None:
    clear_pending_challenge(store_id)
    upload_gate.clear_cooldown()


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
