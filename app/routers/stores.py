import asyncio
from datetime import UTC, datetime
import json
import logging
import shutil
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app import telemetry
from app.auth import get_current_user
from app.browser.bookmarks import read_bookmarks, read_ziniao_bookmarks
from app.browser.external_cdp import (
    is_external_cdp_store,
    is_taobao_store,
    sanitize_external_cdp_meta,
)
from app.browser.launch_guards import BrowserBusyError
from app.browser.manager import (
    atomic_write_json,
    browser_manager,
    store_slug as _store_slug,
)
from app.browser.pdd_auth import PDD_HOME_URL, is_pdd_related_url
from app.browser.ziniao_startup import ZiniaoAccountConflictError
from app.database import get_db
from app.main_3_4.x5sec import bring_page_to_front, get_opened_challenge
from app.models.browser_session import BrowserSession
from app.models.event import Event
from app.models.schedule import Schedule
from app.models.store import Store
from app.models.store_email_link import StoreEmailLink
from app.models.task import Task
from app.models.user import User
from app.routers.external_browser import router as external_browser_router
from app.scheduler.cron import remove_schedule_job
from app.schemas.store import (
    CategoryPropsUpdate,
    StoreCreate,
    StoreResponse,
    StoreUpdate,
)
from app.store_category_props_repo import (
    load_store_category_props,
    save_store_category_props,
)
from app.store_markets import markets_for_update
from app.store_metadata import (
    save_market_edit,
    store_metadata_path,
    store_write_lock,
)
from app.task_states import ACTIVE
from app.telemetry_events import TelemetryEvent
from app.workspace.manager import VIBE_SELLER_DIR, workspace_manager

logger = logging.getLogger(__name__)

router = APIRouter(prefix='/api/stores', tags=['stores'])
router.include_router(external_browser_router)

# Statuses that block rename/delete
_BLOCKING_STATUSES = {s.value for s in ACTIVE} | {'queued'}


async def _refuse_taken_slug(
    db: AsyncSession, name: str, store_id: str | None = None
) -> None:
    """409 when another store's name already reduces to *name*'s slug."""
    try:
        slug = _store_slug(name)
    except ValueError:
        # A name with no ASCII falls back to `store-<id prefix>`, which
        # is unique by construction.
        return
    rows = (await db.execute(select(Store.id, Store.name))).all()
    for other_id, other_name in rows:
        if other_id == store_id:
            continue
        try:
            other = _store_slug(other_name, other_id)
        except ValueError:
            continue
        if other == slug:
            raise HTTPException(
                status_code=409,
                detail=(
                    f'Name collides with existing store {other_name!r}: '
                    f'both reduce to the same folder name {slug!r} '
                    '(names are slugified to ASCII for on-disk paths). '
                    'Choose a different name.'
                ),
            )


def _store_managed_dirs(slug: str):
    """Every on-disk dir keyed by a store's slug — the one list that
    create-purge and delete share (workspace, bin wrapper, browser
    profiles + the aux profile)."""
    return [
        workspace_manager.root / 'stores' / slug,
        VIBE_SELLER_DIR / 'bin' / slug,
        VIBE_SELLER_DIR / 'browser_profiles' / slug,
        VIBE_SELLER_DIR / 'browser_profiles' / f'{slug}-aux',
    ]


def _purge_store_dirs(slug: str) -> None:
    """Remove every slug-keyed dir (best-effort). Pure filesystem — hand
    to a thread. Used to wipe an orphaned folder before a same-name store
    is (re)created so it never inherits a deleted store's workspace/notes
    (even across a different backend), and by delete when delete_files."""
    for d in _store_managed_dirs(slug):
        if d.exists():
            shutil.rmtree(d, ignore_errors=True)


@router.get('', response_model=list[StoreResponse])
async def list_stores(
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    # Sort stores by most recent task update (active stores first)
    latest_task = (
        select(
            Task.store_id,
            func.max(Task.updated_at).label('last_task_at'),
        )
        .where(Task.store_id.is_not(None))
        .group_by(Task.store_id)
        .subquery()
    )
    result = await db.execute(
        select(Store)
        .outerjoin(latest_task, Store.id == latest_task.c.store_id)
        .order_by(
            # COALESCE: stores with no tasks get '' which sorts last
            func.coalesce(latest_task.c.last_task_at, '').desc(),
            Store.created_at.desc(),
        )
    )
    stores = result.scalars().all()
    return [_to_response(s) for s in stores]


@router.post('', response_model=StoreResponse)
async def create_store(
    data: StoreCreate,
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    async with store_write_lock:
        await _refuse_taken_slug(db, data.name)
        store = Store(
            name=data.name,
            browser_backend=data.browser_backend,
            browser_config=json.dumps(data.browser_config),
            ziniao_account_id=data.ziniao_account_id,
            browser_oauth=data.browser_oauth,
            platforms=json.dumps(data.platforms),
            countries=json.dumps(data.countries),
            platform_countries=json.dumps(data.platform_countries),
        )
        db.add(store)
        await db.commit()
        await db.refresh(store)

    existing_count = (
        await db.execute(select(func.count()).select_from(Store))
    ).scalar() or 0
    telemetry.send(
        TelemetryEvent.STORE_CREATED,
        {
            'browser_backend': data.browser_backend,
            'platform_count': len(data.platforms or []),
            'country_count': len(data.countries or []),
            'is_first_store': existing_count <= 1,
        },
    )

    # Create store directory + seed metadata.json + profile files
    try:
        slug = _store_slug(data.name, store.id)
        # A new store always starts fresh. The slug passed the live-conflict
        # check above, so any dir still on disk is an ORPHAN left by a
        # deleted same-slug store — wipe it (workspace/notes/wrapper/
        # profiles) before seeding so the new store never inherits the old
        # one's data, even across a different backend, and regardless of
        # whether the delete removed files. See _purge_store_dirs.
        await asyncio.to_thread(_purge_store_dirs, slug)
        store_dir = workspace_manager.root / 'stores' / slug
        store_dir.mkdir(parents=True, exist_ok=True)
        meta_file = store_dir / 'metadata.json'
        if not meta_file.exists():
            payload = json.dumps(
                {'platforms': data.platform_countries},
                indent=2,
            )
            await asyncio.to_thread(meta_file.write_text, payload)
        # Scaffold profile files (STORE.md, notes, logistics,
        # browser-routing for Ziniao)
        platform = data.platforms[0] if data.platforms else ''
        country = data.countries[0] if data.countries else ''
        await workspace_manager.create_store_profile(
            slug=slug,
            name=data.name,
            platform=platform,
            country=country,
            backend=data.browser_backend,
        )
    except Exception as e:
        logger.warning(f'Failed to create store workspace dir: {e}')

    return _to_response(store)


@router.put('/{store_id}', response_model=StoreResponse)
async def update_store(
    store_id: str,
    data: StoreUpdate,
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    # Under the same lock as create: a rename is a claim on a slug too.
    async with store_write_lock:
        return await _update_store(store_id, data, db)


async def _update_store(
    store_id: str, data: StoreUpdate, db: AsyncSession
) -> StoreResponse:
    store = await db.get(Store, store_id)
    if not store:
        raise HTTPException(status_code=404, detail='Store not found')

    # Handle name change with slug rename
    if data.name is not None and data.name != store.name:
        # Block rename if active tasks
        active_count = (
            await db.execute(
                select(func.count())
                .select_from(Task)
                .where(
                    Task.store_id == store_id,
                    Task.status.in_(_BLOCKING_STATUSES),
                )
            )
        ).scalar_one()
        if active_count > 0:
            raise HTTPException(
                status_code=409,
                detail='Cannot rename store with active tasks',
            )

        # Block if active (running) browser session
        session = (
            await db.execute(
                select(BrowserSession).where(
                    BrowserSession.store_id == store_id,
                    BrowserSession.status == 'running',
                )
            )
        ).scalar_one_or_none()
        if session:
            raise HTTPException(
                status_code=409,
                detail='Cannot rename store with active browser'
                ' session. Stop the browser first.',
            )

        # Unique by slug, which an identical name is a special case of.
        await _refuse_taken_slug(db, data.name, store_id)

        old_slug = _store_slug(store.name, store.id)
        new_slug = _store_slug(data.name, store.id)

        if old_slug != new_slug:
            # Scalars only into the thread — an ORM attribute read off
            # the loop could trigger a lazy load on a session that is
            # not thread-safe.
            await asyncio.to_thread(
                _rename_store_dirs,
                store.browser_backend,
                store.id,
                old_slug,
                new_slug,
                store.name,
                data.name,
            )

        store.name = data.name

    mapping = markets_for_update(
        data.platforms,
        data.countries,
        data.platform_countries,
        saved=json.loads(store.platform_countries or '{}'),
        legacy_platforms=json.loads(store.platforms or '[]'),
        legacy_countries=json.loads(store.countries or '[]'),
    )
    if data.browser_config is not None:
        store.browser_config = json.dumps(data.browser_config)
    if data.platforms is not None:
        store.platforms = json.dumps(data.platforms)
    if data.countries is not None:
        store.countries = json.dumps(data.countries)
    elif data.platforms == []:
        store.countries = '[]'
    if mapping is not None:
        store.platform_countries = json.dumps(mapping)
        if mapping:
            store.platforms = json.dumps(list(mapping))
            store.countries = json.dumps(sorted({
                country for sites in mapping.values() for country in sites
            }))
    detach = (
        store.external_cdp_port is not None
        and not is_external_cdp_store(store)
    )
    if detach:
        store.external_cdp_port = None
        store.external_cdp_meta = None

    store.updated_at = datetime.now(UTC).isoformat()
    if mapping is None:
        await db.commit()
    else:
        path = store_metadata_path(_store_slug(store.name, store.id))
        await db.flush()
        previous = await asyncio.to_thread(save_market_edit, path, mapping)
        try:
            await db.commit()
        except Exception:
            await asyncio.to_thread(atomic_write_json, path, previous)
            raise
    if detach:
        browser_manager.detach_external_session(store_id)
    await db.refresh(store)
    telemetry.send(TelemetryEvent.STORE_UPDATED, {'store_id': store_id})
    return _to_response(store)


@router.get('/{store_id}', response_model=StoreResponse)
async def get_store(
    store_id: str,
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    store = await db.get(Store, store_id)
    if not store:
        raise HTTPException(status_code=404, detail='Store not found')
    return _to_response(store)


@router.get('/{store_id}/category-props/{category_id}')
async def get_category_props(
    store_id: str,
    category_id: str,
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Defaults applied when a collected item lacks a required category prop."""
    if await db.get(Store, store_id) is None:
        raise HTTPException(status_code=404, detail='Store not found')
    return {
        'store_id': store_id,
        'category_id': category_id,
        'props': await load_store_category_props(db, store_id, category_id),
    }


@router.put('/{store_id}/category-props/{category_id}')
async def put_category_props(
    store_id: str,
    category_id: str,
    body: CategoryPropsUpdate,
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Store the user's default values for one store + category."""
    if await db.get(Store, store_id) is None:
        raise HTTPException(status_code=404, detail='Store not found')
    props = await save_store_category_props(
        db, store_id, category_id, body.props, merge=body.merge
    )
    return {
        'store_id': store_id,
        'category_id': category_id,
        'props': props,
    }


@router.delete('/{store_id}')
async def delete_store(
    store_id: str,
    delete_files: bool = Query(False),
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    store = await db.get(Store, store_id)
    if not store:
        return {'ok': True}

    # Block if active tasks
    active_count = (
        await db.execute(
            select(func.count())
            .select_from(Task)
            .where(
                Task.store_id == store_id,
                Task.status.in_(_BLOCKING_STATUSES),
            )
        )
    ).scalar_one()
    if active_count > 0:
        raise HTTPException(
            status_code=409,
            detail='Cannot delete store with active tasks',
        )

    # Capture telemetry snapshot BEFORE the cascading deletes wipe the
    # rows we want to count.
    task_count_at_deletion = (
        await db.execute(
            select(func.count())
            .select_from(Task)
            .where(Task.store_id == store_id)
        )
    ).scalar_one()

    # Stop browser session and remove .mcp.json entry (external browsers
    # are detached only, never closed or killed).
    await browser_manager.stop_session(store, db)
    browser_manager.detach_external_session(store.id)

    # Clean up referencing tables (no cascade in SQLite)
    await db.execute(
        delete(StoreEmailLink).where(StoreEmailLink.store_id == store_id)
    )
    await db.execute(
        delete(BrowserSession).where(BrowserSession.store_id == store_id)
    )

    # Delete schedules + remove APScheduler jobs
    schedule_rows = (
        (
            await db.execute(
                select(Schedule.id).where(Schedule.store_id == store_id)
            )
        )
        .scalars()
        .all()
    )
    for sid in schedule_rows:
        remove_schedule_job(sid)
    await db.execute(delete(Schedule).where(Schedule.store_id == store_id))

    # Delete tasks belonging to this store
    await db.execute(delete(Task).where(Task.store_id == store_id))
    # Nullify event references (preserve history)
    await db.execute(
        update(Event).where(Event.store_id == store_id).values(store_id=None)
    )

    slug = _store_slug(store.name, store.id)
    age_days: float | None = None
    if store.created_at:
        try:
            age_days = (
                datetime.now(UTC) - datetime.fromisoformat(store.created_at)
            ).total_seconds() / 86400
        except (ValueError, TypeError):
            age_days = None

    await db.delete(store)
    await db.commit()

    telemetry.send(
        TelemetryEvent.STORE_DELETED,
        {
            'browser_backend': store.browser_backend,
            'task_count_at_deletion_bucket': telemetry.count_bucket(
                task_count_at_deletion or 0
            ),
            'age_bucket': telemetry.age_bucket_days(age_days),
        },
    )

    # Delete files if requested (non-blocking). One helper removes every
    # slug-keyed dir (workspace, bin wrapper, browser profiles + aux) for
    # all backends — the per-backend branches here used to miss bin/<slug>/.
    if delete_files:
        await asyncio.to_thread(_purge_store_dirs, slug)

    return {'ok': True}


@router.get('/{store_id}/taobao-session')
async def get_taobao_session_status(
    store_id: str,
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    """Non-sensitive Taobao/Tmall browser, CookieVault & keepalive summary."""
    store = await db.get(Store, store_id)
    if not store:
        raise HTTPException(status_code=404, detail='Store not found')
    from app.browser import cookie_vault, taobao_auth  # noqa: PLC0415
    from app.browser.chrome import PROFILES_DIR  # noqa: PLC0415
    from app.models.app_settings import AppSettings  # noqa: PLC0415
    from app.scheduler import taobao_keepalive  # noqa: PLC0415
    from app.utils.timezone import get_server_timezone  # noqa: PLC0415

    platforms = taobao_keepalive.managed_platforms(store)
    if not platforms:
        return {'supported': False}
    primary = platforms[0]
    spec = taobao_auth.platform_of(primary, 'seller')
    vault_saved = False
    if spec is not None:
        try:
            vault = cookie_vault.CookieVault(PROFILES_DIR)
            profile_dir = PROFILES_DIR / _store_slug(store.name, store.id)
            recs = await vault.load(profile_dir, spec)
            vault_saved = any(
                r.get('name') in ('cookie2', 'unb', 'sgcookie') for r in recs
            )
        except Exception:
            vault_saved = False

    all_stores = list((await db.execute(select(Store))).scalars().all())
    slot_idx = taobao_keepalive.store_slot_index(store, all_stores)
    slot_hhmm = taobao_keepalive.slot_time(slot_idx).strftime('%H:%M')
    keepalive_state = await asyncio.to_thread(
        taobao_keepalive.load_state, store.id, primary
    )
    tz_row = await db.get(AppSettings, 'default_schedule_timezone')
    timezone = (
        tz_row.value if tz_row and tz_row.value else get_server_timezone()
    )
    cdp_port = browser_manager.get_cdp_port(store.id)
    return {
        'supported': True,
        'platform': primary,
        'browser_running': cdp_port is not None,
        'external_browser': browser_manager.is_external_session(store.id),
        'cookie_vault_saved': vault_saved,
        'scheduled_slot_hhmm': slot_hhmm,
        'timezone': timezone,
        'last_check_at': keepalive_state.last_check_at,
        'last_login_at': keepalive_state.last_login_at,
        'last_check_error': keepalive_state.last_check_error,
        'last_slot_at': keepalive_state.last_slot_at,
    }


@router.get('/{store_id}/bookmarks')
async def get_store_bookmarks(
    store_id: str,
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    """Read bookmarks from a store's browser profile."""
    store = await db.get(Store, store_id)
    if not store:
        raise HTTPException(status_code=404, detail='Store not found')
    if store.browser_backend == 'chrome':
        return read_bookmarks(_store_slug(store.name, store.id))
    if store.browser_backend == 'ziniao' and store.browser_oauth:
        return read_ziniao_bookmarks(store.browser_oauth)
    return []


@router.post('/{store_id}/browser/start')
async def start_browser(
    store_id: str,
    open_home: bool = False,
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    """Start the browser session for a store (lazy startup).

    A Ziniao store's client is brought up first: when it is not
    answering (normal mode, not running, leftovers) it is killed and
    relaunched in WebDriver mode — always, no flag. Old wrappers still
    send ``?force=1``; it is ignored.
    """
    store = await db.get(Store, store_id)
    if not store:
        raise HTTPException(status_code=404, detail='Store not found')
    try:
        await browser_manager.start_session(store, db)
    except BrowserBusyError as e:
        # 503, not 500: nothing is known to be wrong with THIS store —
        # somebody else holds the launch lock, or Ziniao is still
        # starting. A hang here is what the caller used to get instead,
        # and `HTTP 000` after 240s is not something an agent or an
        # operator can act on. The message says what to wait for.
        raise HTTPException(status_code=503, detail=str(e)) from e
    except ZiniaoAccountConflictError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f'Failed to start browser: {e}',
        ) from e
    if open_home and is_taobao_store(store):
        ctx = browser_manager.get_context(store_id)
        pages = [
            p
            for p in (getattr(ctx, 'pages', None) or ())
            if not getattr(p, 'is_closed', lambda: False)()
        ]
        if pages and all(
            str(getattr(p, 'url', '') or '') in ('', 'about:blank')
            for p in pages
        ):
            try:
                await pages[0].goto(
                    'https://myseller.taobao.com/home.htm/SellManage/all_sucai?current=1&pageSize=20',
                    wait_until='commit',
                    timeout=8000,
                )
            except Exception:
                logger.debug(
                    'Best-effort Qianniu home navigation skipped',
                    exc_info=True,
                )
        if pages:
            challenge = get_opened_challenge(store_id)
            preferred_page = (
                challenge[0]
                if challenge is not None and challenge[0] in pages
                else next(
                    (
                        page
                        for page in pages
                        if str(getattr(page, 'url', '') or '').startswith((
                            'https://myseller.taobao.com/',
                            'https://qn.taobao.com/',
                        ))
                    ),
                    pages[0],
                )
            )
            await bring_page_to_front(preferred_page)
    elif open_home and is_external_cdp_store(store):
        ctx = browser_manager.get_context(store_id)
        pages = [
            p
            for p in (getattr(ctx, 'pages', None) or ())
            if not getattr(p, 'is_closed', lambda: False)()
        ]
        if pages and all(
            str(getattr(p, 'url', '') or '') in ('', 'about:blank')
            for p in pages
        ):
            try:
                await pages[0].goto(
                    PDD_HOME_URL,
                    wait_until='commit',
                    timeout=8000,
                )
            except Exception:
                logger.debug(
                    'Best-effort PDD home navigation skipped',
                    exc_info=True,
                )
        if pages:
            preferred_page = next(
                (
                    page
                    for page in pages
                    if is_pdd_related_url(str(getattr(page, 'url', '') or ''))
                ),
                pages[0],
            )
            await bring_page_to_front(preferred_page)
    return {'ok': True}


def _to_response(store: Store) -> dict:
    pc = (
        json.loads(store.platform_countries) if store.platform_countries else {}
    )
    # Compute platforms/countries from platform_countries for
    # backward compat; fall back to legacy columns if pc is empty.
    if pc:
        platforms = list(pc.keys())
        countries = sorted({c for cs in pc.values() for c in cs})
    else:
        platforms = json.loads(store.platforms) if store.platforms else []
        countries = json.loads(store.countries) if store.countries else []
    return {
        'id': store.id,
        'name': store.name,
        'browser_backend': store.browser_backend,
        'browser_config': json.loads(store.browser_config)
        if store.browser_config
        else {},
        'ziniao_account_id': store.ziniao_account_id,
        'browser_oauth': store.browser_oauth,
        'platforms': platforms,
        'countries': countries,
        'platform_countries': pc,
        'external_cdp_port': store.external_cdp_port,
        'external_cdp_meta': sanitize_external_cdp_meta(
            store.external_cdp_meta
        ),
        'created_at': store.created_at,
        'updated_at': store.updated_at,
    }


def _rename_store_dirs(
    backend: str,
    store_id: str,
    old_slug: str,
    new_slug: str,
    old_name: str,
    new_name: str,
) -> None:
    """Move a renamed store's on-disk dirs and rewrite .md references.

    Pure filesystem work (dir renames, a tree walk, wrapper removal),
    grouped into one sync helper so the route can hand it to a thread
    with a single ``asyncio.to_thread`` hop. Takes plain scalars —
    never the ORM instance.
    """
    # Rename store knowledge dir
    old_store_dir = workspace_manager.root / 'stores' / old_slug
    new_store_dir = workspace_manager.root / 'stores' / new_slug
    if old_store_dir.exists():
        new_store_dir.parent.mkdir(parents=True, exist_ok=True)
        old_store_dir.rename(new_store_dir)
        # Find-replace old name → new name in .md files
        _replace_name_in_md_files(new_store_dir, old_name, new_name)

    # Rename browser profile dir (Chrome only)
    if backend == 'chrome':
        old_profile = VIBE_SELLER_DIR / 'browser_profiles' / old_slug
        new_profile = VIBE_SELLER_DIR / 'browser_profiles' / new_slug
        if old_profile.exists():
            new_profile.parent.mkdir(parents=True, exist_ok=True)
            old_profile.rename(new_profile)

    # Rename aux Chrome profile dir (Ziniao only)
    if backend == 'ziniao':
        old_aux = VIBE_SELLER_DIR / 'browser_profiles' / f'{old_slug}-aux'
        new_aux = VIBE_SELLER_DIR / 'browser_profiles' / f'{new_slug}-aux'
        if old_aux.exists():
            new_aux.parent.mkdir(parents=True, exist_ok=True)
            old_aux.rename(new_aux)

    # Remove old wrapper (re-add on next session start)
    browser_manager.remove_browser_entry(old_name, backend, store_id)


def _replace_name_in_md_files(directory, old_name: str, new_name: str):
    """Replace store name references in .md files."""
    if not directory.exists():
        return
    for md_file in directory.rglob('*.md'):
        try:
            content = md_file.read_text(encoding='utf-8')
            if old_name in content:
                md_file.write_text(
                    content.replace(old_name, new_name),
                    encoding='utf-8',
                )
        except Exception as e:
            logger.warning('Failed to update %s: %s', md_file, e)
