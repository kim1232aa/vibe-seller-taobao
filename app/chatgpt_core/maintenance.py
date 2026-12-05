from __future__ import annotations

from collections.abc import Callable
from functools import partial
import logging
from threading import Event, RLock, Thread
from typing import Any

from .accounts import AccountService, anonymize_token
from .protocol.conversation import is_rate_limit_error

logger = logging.getLogger(__name__)


def refresh_limited_accounts(
    accounts: AccountService,
    *,
    stop_event: Event | None = None,
) -> dict[str, Any]:
    """Refresh due accounts and end this pass if an upstream rate limit recurs."""
    refreshed = 0
    errors = []
    tokens = accounts.list_limited_tokens() if accounts.config.enabled else []
    for token in tokens:
        if stop_event is not None and stop_event.is_set():
            break
        try:
            refreshed += (
                accounts.fetch_remote_info(token, 'maintenance') is not None
            )
        except Exception as exc:
            errors.append({
                'token': anonymize_token(token),
                'error': type(exc).__name__,
            })
            if is_rate_limit_error(exc):
                break
    return {
        'refreshed': refreshed,
        'errors': errors,
        'items': accounts.list_accounts(),
    }


def cleanup_abnormal_accounts(accounts: AccountService) -> int:
    with accounts._lock:
        config = accounts.config
        if not config.enabled or not config.auto_remove_invalid_accounts:
            return 0
        tokens = [
            token
            for token in accounts.list_abnormal_tokens()
            if accounts._accounts[token].get('health_status') == 'deactivated'
            and not accounts._image_inflight.get(token)
        ]
        return int(accounts.delete_accounts(tokens)['removed']) if tokens else 0


def start_maintenance_watchers(
    accounts: AccountService,
    stop_event: Event | None = None,
    *,
    on_limited: Callable[[AccountService], Any] | None = None,
    on_abnormal: Callable[[AccountService], Any] = cleanup_abnormal_accounts,
) -> tuple[Event, list[Thread]]:
    """Periodic pool upkeep, mirroring the source's background workers."""
    event = stop_event or Event()
    if not accounts.config.enabled:
        return event, []
    refresh_seconds = accounts.config.refresh_account_interval_minutes * 60
    cleanup_seconds = (
        accounts.config.abnormal_account_cleanup_interval_minutes * 60
    )

    def worker(
        action: Callable[[AccountService], Any],
        interval: int,
        *,
        backoff: bool = False,
    ) -> None:
        delay = max(1, interval)
        while not event.is_set():
            try:
                action(accounts)
                delay = max(1, interval)
            except Exception as exc:
                logger.warning(
                    'Account maintenance failed: %s', type(exc).__name__
                )
                if backoff:
                    delay = min(max(delay * 2, 5), max(1, interval))
            event.wait(delay)

    threads = [
        Thread(
            target=worker,
            args=(
                on_limited
                or partial(refresh_limited_accounts, stop_event=event),
                refresh_seconds,
            ),
            kwargs={'backoff': True},
            name='chatgpt-core-limited-account-watcher',
            daemon=True,
        ),
        Thread(
            target=worker,
            args=(on_abnormal, cleanup_seconds),
            name='chatgpt-core-abnormal-account-cleaner',
            daemon=True,
        ),
    ]
    for thread in threads:
        thread.start()
    return event, threads


class MaintenanceController:
    """Owns the watcher threads so a config change replaces exactly one set."""

    def __init__(self) -> None:
        self._lock = RLock()
        self._accounts: AccountService | None = None
        self._schedule: tuple[Any, ...] | None = None
        self._event = Event()
        self._threads: list[Thread] = []

    @property
    def running(self) -> bool:
        return any(thread.is_alive() for thread in self._threads)

    @staticmethod
    def _desired(accounts: AccountService) -> tuple[Any, ...]:
        config = accounts.config
        return (
            id(accounts),
            config.enabled,
            bool(config.auto_remove_invalid_accounts),
            config.refresh_account_interval_minutes,
            config.abnormal_account_cleanup_interval_minutes,
        )

    def configure(self, accounts: AccountService) -> None:
        schedule = self._desired(accounts)
        with self._lock:
            if schedule == self._schedule and self.running:
                return
            self.stop()
            if not accounts.config.enabled:
                return
            self._event, self._threads = start_maintenance_watchers(accounts)
            self._accounts = accounts
            self._schedule = schedule

    def stop(self) -> None:
        with self._lock:
            event, threads = self._event, self._threads
            self._event = Event()
            self._threads = []
            self._schedule = None
            self._accounts = None
        event.set()
        for thread in threads:
            if thread.is_alive():
                thread.join(timeout=5)

    def status(self) -> dict[str, bool]:
        return {'running': self.running}


maintenance_controller = MaintenanceController()
