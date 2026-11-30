"""Silent Taobao/Tmall/1688 login-state keepalive for running store browsers.

Design (ported from the reference project's scheduler semantics):
- One ``asyncio.Lock`` per store: a keepalive run is SKIPPED when the
  store is busy (a task or manual window operation holds the lock),
  never queued behind it.
- Staggered daily slots with a 120s grace window: a slot missed by
  sleep/hibernate is DROPPED, never caught up in a storm, and fires at
  most once per store per day (mark-ran-BEFORE-exec, so even a crash
  after marking does not cause a retry loop).
- The check is silent: open a fresh tab on the platform home URL,
  settle, judge login from CDP cookies, dwell ~8s (the site visit
  itself renews credentials), re-check, then snapshot cookies to the
  encrypted vault. No autofill, no slider automation, no retries.
- Non-clobbering checkPatch: a transient probe failure records
  ``last_check_error`` but NEVER clears a previous successful
  ``last_login_at``.
"""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import (
    UTC,
    date,
    datetime,
    time as dt_time,
    timedelta,
    tzinfo,
)
import json
import logging
from pathlib import Path
from zoneinfo import ZoneInfo

from app.browser import cookie_vault, taobao_auth
from app.browser.chrome import PROFILES_DIR
from app.browser.wrapper import store_slug
from app.utils.timezone import get_server_timezone
from app.workspace.manager import VIBE_SELLER_DIR

logger = logging.getLogger(__name__)

_LAST_LOGGED_TZ: str | None = None

CdpSend = Callable[[str, dict], Awaitable[dict]]
OpenTab = Callable[[str], Awaitable[CdpSend]]

_KEEPALIVE_DIR = VIBE_SELLER_DIR / 'taobao_keepalive'
_GRACE_SECONDS = 120
_DWELL_SECONDS = 8
_SLOT_BASE = dt_time(10, 0)
_SLOT_STAGGER_MINUTES = 30

# Per-store busy locks. Whoever operates the store's browser (task
# runner, manual window, keepalive itself) holds the store's lock;
# the keepalive tries to acquire without waiting and SKIPS when busy.
_STORE_LOCKS: dict[str, asyncio.Lock] = {}


def store_lock(store_id: str) -> asyncio.Lock:
    """The shared busy-lock for a store (tasks hold it, keepalive defers)."""
    lock = _STORE_LOCKS.get(store_id)
    if lock is None:
        lock = _STORE_LOCKS[store_id] = asyncio.Lock()
    return lock


@dataclass(frozen=True)
class CheckState:
    """Durable per-store check result (non-clobbering on failure)."""

    store_id: str
    platform: str
    last_check_at: str | None = None
    last_login_at: str | None = None
    last_check_error: str | None = None
    last_slot_day: str | None = None
    last_slot_hhmm: str | None = None
    last_slot_at: str | None = None


def state_path(store_id: str, platform: str) -> Path:
    return _KEEPALIVE_DIR / f'{store_id}-{platform}.json'


def _legacy_utc_slot_at(raw: dict) -> str | None:
    """Reconstruct an aware UTC timestamp for pre-timezone state files."""
    day = raw.get('last_slot_day')
    if not isinstance(day, str) or not day:
        return None
    hhmm = raw.get('last_slot_hhmm')
    try:
        parsed_day = date.fromisoformat(day)
        parsed_time = (
            dt_time.fromisoformat(hhmm)
            if isinstance(hhmm, str) and hhmm
            else dt_time(0, 0)
        )
    except ValueError:
        return None
    return datetime.combine(parsed_day, parsed_time, tzinfo=UTC).isoformat(
        timespec='seconds'
    )


def load_state(store_id: str, platform: str) -> CheckState:
    path = state_path(store_id, platform)
    try:
        raw = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return CheckState(store_id, platform)
    if not isinstance(raw, dict):
        return CheckState(store_id, platform)
    last_slot_at = (
        raw.get('last_slot_at')
        if 'last_slot_at' in raw
        else _legacy_utc_slot_at(raw)
    )
    return CheckState(
        store_id=store_id,
        platform=platform,
        last_check_at=raw.get('last_check_at'),
        last_login_at=raw.get('last_login_at'),
        last_check_error=raw.get('last_check_error'),
        last_slot_day=raw.get('last_slot_day'),
        last_slot_hhmm=raw.get('last_slot_hhmm'),
        last_slot_at=last_slot_at,
    )


def save_state(state: CheckState) -> None:
    path = state_path(state.store_id, state.platform)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                'last_check_at': state.last_check_at,
                'last_login_at': state.last_login_at,
                'last_check_error': state.last_check_error,
                'last_slot_day': state.last_slot_day,
                'last_slot_hhmm': state.last_slot_hhmm,
                'last_slot_at': state.last_slot_at,
            },
            ensure_ascii=False,
        ),
        encoding='utf-8',
    )


def _resolve_timezone(timezone: str | tzinfo | None = None) -> tzinfo:
    if isinstance(timezone, tzinfo):
        return timezone
    return ZoneInfo(timezone or get_server_timezone())


def _in_zone(now: datetime | None, tz: tzinfo) -> datetime:
    if now is None:
        return datetime.now(tz)
    if now.tzinfo is None:
        return now.replace(tzinfo=tz)
    return now.astimezone(tz)


def slot_time(index: int) -> dt_time:
    """Staggered daily slot for store ``index`` (10:00 + 30min steps)."""
    base = datetime(2000, 1, 1, _SLOT_BASE.hour, _SLOT_BASE.minute)
    return (base + timedelta(minutes=_SLOT_STAGGER_MINUTES * index)).time()


def _last_slot_local_day(state: CheckState, tz: tzinfo) -> str | None:
    if state.last_slot_at:
        try:
            recorded = datetime.fromisoformat(state.last_slot_at)
        except ValueError:
            recorded = None
        if recorded is not None:
            if recorded.tzinfo is None:
                recorded = recorded.replace(tzinfo=UTC)
            return recorded.astimezone(tz).date().isoformat()
    return state.last_slot_day


def slot_due(
    index: int,
    now: datetime,
    state: CheckState,
    *,
    grace_seconds: int = _GRACE_SECONDS,
    timezone: str | tzinfo | None = None,
) -> bool:
    """True when the store's slot is firing NOW (within the grace window).

    A slot outside the window, or already recorded for today, is not
    due. Slots missed entirely (the machine slept through them) are
    dropped: ``now`` past the window simply returns False — never a
    catch-up storm on wake.
    """
    tz = _resolve_timezone(timezone)
    local_now = _in_zone(now, tz)
    slot = slot_time(index)
    slot_dt = datetime.combine(local_now.date(), slot, tzinfo=tz)
    delta = (
        local_now.astimezone(UTC) - slot_dt.astimezone(UTC)
    ).total_seconds()
    if delta < 0 or delta > grace_seconds:
        return False
    return _last_slot_local_day(state, tz) != local_now.date().isoformat()


def mark_ran(
    state: CheckState,
    now: datetime,
    *,
    timezone: str | tzinfo | None = None,
) -> CheckState:
    """Record the slot BEFORE executing it (crash-safe, once per day)."""
    local_now = _in_zone(now, _resolve_timezone(timezone))
    return replace(
        state,
        last_slot_day=local_now.date().isoformat(),
        last_slot_hhmm=local_now.strftime('%H:%M'),
        last_slot_at=local_now.isoformat(timespec='seconds'),
    )


def apply_check_result(
    state: CheckState, logged_in: bool | None, error: str | None
) -> CheckState:
    """Non-clobbering checkPatch.

    A completed check (``logged_in`` is not None) updates login info
    and clears the error; a transient failure (``logged_in`` is None)
    records the error but PRESERVES ``last_login_at`` — a dead CDP
    port must not rewrite history as "logged out".
    """
    now = datetime.now(UTC).isoformat(timespec='seconds')
    if logged_in is None:
        return replace(state, last_check_at=now, last_check_error=error)
    return replace(
        state,
        last_check_at=now,
        last_login_at=now if logged_in else None,
        last_check_error=None,
    )


def managed_platforms(store) -> list[str]:
    """Store platforms that have a seller spec (taobao/tmall/ali1688)."""
    return cookie_vault.store_taobao_platforms(
        getattr(store, 'platforms', None)
    )


def store_slot_index(store, stores: list) -> int:
    """Stable stagger position for a store among all stores."""
    ordered = sorted(s.id for s in stores)
    return ordered.index(store.id) if store.id in ordered else 0


async def check_store_login(
    send: CdpSend,
    url: str,
    spec: taobao_auth.PlatformSpec,
    *,
    dwell_seconds: float = _DWELL_SECONDS,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> bool | None:
    """Silent login check on one already-open tab.

    Returns ``True``/``False`` when judged, ``None`` on probe failure
    (never fabricated). A logged-in tab dwells (the site visit itself
    renews credentials) and is re-judged before reporting.
    """
    try:
        settled = await taobao_auth.settle_page(send)
        cookies = await cookie_vault.read_session_cookies(send)
        first = taobao_auth.judge_login(cookies, settled.url, spec)
        if not first.logged_in:
            return False
        await sleep(dwell_seconds)
        cookies = await cookie_vault.read_session_cookies(send)
        second = taobao_auth.judge_login(cookies, settled.url, spec)
        return second.logged_in
    except (OSError, ValueError, cookie_vault.VaultUnavailableError) as e:
        logger.warning('Keepalive probe failed: %s', e)
        return None


def store_profile_dir(store) -> Path:
    """Resolve the managed profile dir using the same slug rule as Chrome."""
    name = getattr(store, 'name', '') or ''
    store_id = getattr(store, 'id', None)
    return PROFILES_DIR / store_slug(name, store_id)


async def run_keepalive_once(
    store,
    spec: taobao_auth.PlatformSpec,
    open_tab: OpenTab,
    *,
    busy: asyncio.Lock | None = None,
    vault: cookie_vault.CookieVault | None = None,
    profile_dir: Path | None = None,
    now: datetime | None = None,
    timezone: str | tzinfo | None = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> CheckState:
    """One keepalive run for one store+platform.

    Skips (returns the loaded state unchanged) when the store's busy
    lock is held. ``open_tab(url)`` opens a fresh tab in the store's
    RUNNING browser and returns the tab's CDP send; on success the
    same session's cookies are snapshotted to the encrypted vault —
    vault failures are logged and swallowed (the browser keeps
    working; backup is best-effort).
    """
    now = _in_zone(now, _resolve_timezone(timezone))
    state = await asyncio.to_thread(load_state, store.id, spec.id)
    lock = busy if busy is not None else store_lock(store.id)
    if lock.locked():
        logger.info(
            'Keepalive skipped for %s (%s): store busy', store.id, spec.id
        )
        return state
    if vault is None and profile_dir is None:
        try:
            profile_dir = store_profile_dir(store)
            vault = cookie_vault.CookieVault(PROFILES_DIR)
        except ValueError:
            vault = None
    async with lock:
        send = await open_tab(spec.home_url)
        logged_in = await check_store_login(
            send, spec.home_url, spec, sleep=sleep
        )
        new_state = apply_check_result(
            state,
            logged_in,
            None if logged_in is not None else 'probe failed',
        )
        if logged_in and vault is not None and profile_dir is not None:
            try:
                cookies = await cookie_vault.read_session_cookies(send)
                await vault.save(profile_dir, spec, cookies)
            except cookie_vault.VaultUnavailableError as e:
                logger.warning(
                    'Keepalive cookie backup skipped for %s: %s',
                    store.id,
                    e,
                )
    await asyncio.to_thread(save_state, new_state)
    return new_state


async def sweep_due_stores(
    stores: list,
    open_tab_for,
    *,
    now: datetime | None = None,
    timezone: str | tzinfo | None = None,
    vault: cookie_vault.CookieVault | None = None,
    is_busy=None,
) -> list[CheckState]:
    """Run the due keepalive for each managed store, in slot order.

    ``open_tab_for(store, platform)`` returns ``open_tab`` or None when
    the browser isn't running. Busy stores are skipped WITHOUT spending
    their daily slot (so if the task finishes inside the 120s grace
    window the next 20s tick still catches it); once execution begins,
    the slot is mark-ran BEFORE probing so a crash cannot loop.
    """
    tz = _resolve_timezone(timezone)
    now = _in_zone(now, tz)
    results: list[CheckState] = []
    managed = [
        (store, platform)
        for store in stores
        for platform in managed_platforms(store)
    ]
    for store, platform in managed:
        spec = taobao_auth.platform_of(platform)
        if spec is None:
            continue
        state = await asyncio.to_thread(load_state, store.id, platform)
        index = store_slot_index(store, stores)
        if not slot_due(index, now, state, timezone=tz):
            continue
        if store_lock(store.id).locked() or (
            is_busy is not None and is_busy(store)
        ):
            logger.info(
                'Keepalive deferred for %s (%s): store busy',
                store.id,
                platform,
            )
            continue
        open_tab = await open_tab_for(store, platform)
        if open_tab is None:
            state = mark_ran(state, now, timezone=tz)
            await asyncio.to_thread(save_state, state)
            logger.info(
                'Keepalive slot spent for %s (%s): browser not running',
                store.id,
                platform,
            )
            results.append(state)
            continue
        state = mark_ran(state, now, timezone=tz)
        await asyncio.to_thread(save_state, state)
        profile_dir = None
        if vault is not None:
            try:
                profile_dir = store_profile_dir(store)
            except ValueError:
                profile_dir = None
        results.append(
            await run_keepalive_once(
                store,
                spec,
                open_tab,
                vault=vault,
                profile_dir=profile_dir,
                now=now,
                timezone=tz,
            )
        )
    return results


async def _read_configured_timezone(db) -> str:
    """Return ``default_schedule_timezone`` from AppSettings, else server tz."""
    from app.models.app_settings import AppSettings  # noqa: PLC0415

    row = await db.get(AppSettings, 'default_schedule_timezone')
    if row and row.value:
        try:
            ZoneInfo(row.value)
            return row.value
        except (KeyError, ValueError):
            logger.warning(
                'Invalid default_schedule_timezone %r; falling back to %s',
                row.value,
                get_server_timezone(),
            )
    return get_server_timezone()


async def keepalive_tick(*, timezone: str | tzinfo | None = None) -> int:
    """Scheduler entry: check due slots for running Taobao stores.

    Bounded and best-effort — any failure is logged and the tick ends;
    the next tick retries nothing (slots were already marked). Returns
    the number of checks performed (0 most ticks). Temporary tabs opened
    for the probe are closed once the tick finishes.
    """
    from sqlalchemy import select  # noqa: PLC0415

    from app.database import async_session  # noqa: PLC0415
    from app.models.store import Store  # noqa: PLC0415

    try:
        async with async_session() as db:
            stores = list((await db.execute(select(Store))).scalars().all())
            if timezone is None:
                timezone = await _read_configured_timezone(db)
    except Exception as e:  # noqa: BLE001 - scheduler must survive
        logger.warning('Keepalive tick could not list stores: %s', e)
        return 0

    global _LAST_LOGGED_TZ
    tz_label = str(_resolve_timezone(timezone))
    if tz_label != _LAST_LOGGED_TZ:
        logger.info('Taobao keepalive using timezone %s', tz_label)
        _LAST_LOGGED_TZ = tz_label

    from app.browser.manager import browser_manager  # noqa: PLC0415

    closers = []

    async def open_tab_for(store, platform):
        # Keepalive only probes product-managed browsers; externally attached
        # user browsers never get background tabs or cookie-vault backups.
        is_ext = getattr(browser_manager, 'is_external_session', None)
        if callable(is_ext) and is_ext(store.id):
            return None
        source_fn = getattr(browser_manager, 'active_session_source', None)
        if callable(source_fn) and source_fn(store.id) != 'managed':
            return None
        if browser_manager.get_cdp_port(store.id) is None:
            return None

        async def open_tab(url: str) -> CdpSend:
            opened = await browser_manager.open_keepalive_tab(store.id, url)
            if opened is None:
                raise OSError('store browser is not running')
            send, close = opened
            closers.append(close)
            return send

        return open_tab

    try:
        results = await sweep_due_stores(
            stores,
            open_tab_for,
            timezone=timezone,
            vault=cookie_vault.CookieVault(PROFILES_DIR),
            is_busy=lambda s: browser_manager.is_store_busy(s.id),
        )
        return len(results)
    except Exception as e:  # noqa: BLE001 - scheduler must survive
        logger.warning('Keepalive sweep failed: %s', e)
        return 0
    finally:
        for close in closers:
            try:
                await close()
            except Exception as e:  # noqa: BLE001 - best-effort cleanup
                logger.debug('Keepalive tab close failed: %s', e)


def register_taobao_keepalive(
    scheduler, *, timezone: str | None = None
) -> None:
    """Register the 20s Taobao-family login keepalive heartbeat job."""
    effective_tz = timezone or get_server_timezone()
    scheduler.add_job(
        keepalive_tick,
        'interval',
        seconds=20,
        id='taobao_keepalive',
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    logger.info(
        'Taobao keepalive tick registered '
        '(every 20 s, 120s slot grace, timezone=%s)',
        effective_tz,
    )
