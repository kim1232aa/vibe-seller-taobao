from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime
from threading import Condition, RLock
import time
from typing import Any

from .account_events import AccountEvents, anonymize_token as anonymize_token
from .account_health import (
    check_account_health_by_token,
    health_check_all,
)
from .account_helpers import (
    BLOCKED_STATUSES,
    PLUS_TYPES,
    PUBLIC_ACCOUNT_FIELDS as PUBLIC_ACCOUNT_FIELDS,
    decode_jwt_claims as decode_jwt_claims,
    decode_jwt_email as decode_jwt_email,
    integer as _integer,
    is_jwt_expired,
    normalize_account,
    normalize_account_type,
    timestamp as _timestamp,
)
from .account_listing import (
    has_plus_account as list_has_plus_account,
    list_abnormal_tokens as query_abnormal_tokens,
    list_limited_tokens as query_limited_tokens,
    list_public_accounts as project_public_accounts,
    list_tokens as query_tokens,
    status_confidence as query_status_confidence,
)
from .config import CoreConfig
from .errors import CredentialRequiredError, InvalidAccessTokenError
from .storage.base import StorageBackend


class AccountService:
    """Thread-safe token pool with source-compatible routing and health."""

    def __init__(
        self,
        storage_backend: StorageBackend,
        *,
        config: CoreConfig | None = None,
        clock: Callable[[], float] = time.time,
        backend_factory: Callable[[str], Any] | None = None,
    ) -> None:
        self.storage = storage_backend
        self.config = config or CoreConfig()
        self.clock = clock
        self.backend_factory = backend_factory
        self._lock = RLock()
        self._image_slot_condition = Condition(self._lock)
        self._selection_clock = 0
        self._last_selected: dict[str, int] = {}
        self._accounts = self._load_accounts()
        self._image_inflight: dict[str, int] = {}
        self._events = AccountEvents()

    def _next_token(self, tokens: list[str]) -> str:
        """Advance one shared rotation cursor over a changing candidate list.

        The source used ``_index % len(candidates)``. Once candidates are
        excluded, filtered by strategy, or restored after a cooldown, the
        modulo lands on the wrong account and can even repeat one. Keep the
        cursor on the last served account instead: the next candidate is the
        one after it, or the least-recently-served one if it left the pool.
        ``smart`` already sorted by health score, so its head wins.
        """
        if self.config.account_route_strategy == 'smart':
            token = tokens[0]
        else:
            token = self._rotated_token(tokens)
        self._selection_clock += 1
        self._last_selected[token] = self._selection_clock
        return token

    def _rotated_token(self, tokens: list[str]) -> str:
        if not self._last_selected:
            return tokens[0]
        last_token = max(
            self._last_selected,
            key=self._last_selected.__getitem__,
        )
        try:
            position = tokens.index(last_token)
        except ValueError:
            # The last served account was deleted, excluded or cooled down;
            # resume from the least recently served candidate, not index 0.
            return min(
                tokens,
                key=lambda item: self._last_selected.get(item, 0),
            )
        return tokens[(position + 1) % len(tokens)]

    def _load_accounts(self) -> dict[str, dict[str, Any]]:
        result: dict[str, dict[str, Any]] = {}
        for item in self.storage.load_accounts():
            normalized = self._normalize_account(item)
            if normalized is not None:
                result[normalized['access_token']] = normalized
        return result

    def _save_accounts(self) -> None:
        self.storage.save_accounts(list(self._accounts.values()))

    @staticmethod
    def _normalize_account_type(value: object) -> str:
        return normalize_account_type(value)

    @staticmethod
    def _normalize_account(item: object) -> dict[str, Any] | None:
        return normalize_account(item)

    def _is_jwt_expired(self, token: str) -> bool:
        return is_jwt_expired(token, self.clock())

    def _restore_expired_locked(self) -> None:
        changed = False
        now = self.clock()
        for account in self._accounts.values():
            if account.get('status') != '限流':
                continue
            restore_at = _timestamp(account.get('restore_at'))
            if restore_at is None or restore_at > now:
                continue
            if (
                not account.get('image_quota_unknown')
                and _integer(account.get('quota')) <= 0
            ):
                account['status'] = '待刷新'
                account['needs_refresh'] = True
                account['restore_at'] = None
                changed = True
                continue
            account['status'] = '正常'
            account['restore_at'] = None
            account['needs_refresh'] = False
            changed = True
        if changed:
            self._save_accounts()

    @staticmethod
    def _is_image_account_available(account: dict[str, Any]) -> bool:
        if account.get('status') in BLOCKED_STATUSES | {'限流', '待刷新'}:
            return False
        if account.get('health_status') == 'deactivated':
            return False
        if account.get('needs_refresh'):
            return False
        if account.get('image_quota_unknown'):
            return True
        return _integer(account.get('quota')) > 0

    def _account_health_score(self, account: dict[str, Any]) -> float:
        success = max(0, _integer(account.get('success')))
        fail = max(0, _integer(account.get('fail')))
        total = success + fail
        success_rate = success / total if total else 0.85
        quota_score = (
            1.0
            if account.get('image_quota_unknown')
            else min(1.0, _integer(account.get('quota')) / 20)
        )
        status_penalty = 0.0 if account.get('status') == '正常' else -1.0
        inflight = self._image_inflight.get(account['access_token'], 0)
        return (
            success_rate * 0.55
            + quota_score * 0.35
            + status_penalty
            - inflight * 0.15
        )

    def _apply_route_strategy(
        self,
        candidates: list[tuple[str, str]],
    ) -> list[str]:
        strategy = self.config.account_route_strategy
        if strategy == 'smart':
            candidates.sort(
                key=lambda pair: self._account_health_score(
                    self._accounts[pair[0]]
                ),
                reverse=True,
            )
        elif strategy == 'plus_first':
            plus = [pair for pair in candidates if pair[1] in PLUS_TYPES]
            candidates = plus or candidates
        elif strategy == 'plus_only':
            candidates = [pair for pair in candidates if pair[1] in PLUS_TYPES]
        elif strategy == 'free_only':
            candidates = [
                pair for pair in candidates if pair[1] not in PLUS_TYPES
            ]
        return [token for token, _ in candidates]

    def _list_ready_candidate_tokens(
        self,
        excluded_tokens: set[str] | None = None,
        account_email: str | None = None,
    ) -> list[str]:
        self._restore_expired_locked()
        excluded = set(excluded_tokens or set())
        candidates = [
            (token, str(account.get('type') or 'free').lower())
            for account in self._accounts.values()
            if self._is_image_account_available(account)
            and (token := str(account.get('access_token') or ''))
            and token not in excluded
            and not self._is_jwt_expired(token)
        ]
        target_email = str(account_email or '').strip().lower()
        if target_email:
            matched = [
                pair
                for pair in candidates
                if str(self._accounts[pair[0]].get('email') or '').lower()
                == target_email
            ]
            if matched:
                candidates = matched
        return self._apply_route_strategy(candidates)

    def _acquire_next_candidate_token(
        self,
        excluded_tokens: set[str] | None = None,
        account_email: str | None = None,
        wait: bool = False,
        wait_timeout: float | None = None,
    ) -> str:
        deadline = (
            None
            if wait_timeout is None
            else self.clock() + max(0.0, wait_timeout)
        )
        with self._image_slot_condition:
            while True:
                ready = self._list_ready_candidate_tokens(
                    excluded_tokens,
                    account_email,
                )
                if not ready:
                    raise RuntimeError('no available image quota')
                available = [
                    token
                    for token in ready
                    if self._image_inflight.get(token, 0)
                    < self.config.image_account_concurrency
                ]
                if available:
                    token = self._next_token(available)
                    self._image_inflight[token] = (
                        self._image_inflight.get(token, 0) + 1
                    )
                    return token
                if not wait:
                    raise RuntimeError('no available image slot')
                if deadline is not None:
                    remaining = deadline - self.clock()
                    if remaining <= 0:
                        raise RuntimeError('no available image slot')
                    self._image_slot_condition.wait(timeout=min(1.0, remaining))
                else:
                    self._image_slot_condition.wait(timeout=1.0)

    def get_local_image_access_token(
        self,
        excluded_tokens: set[str] | None = None,
        account_email: str | None = None,
        wait: bool = False,
        wait_timeout: float | None = None,
    ) -> str:
        target_email = str(account_email or '').strip().lower()
        excluded = set(excluded_tokens or set())
        if target_email and self.config.enabled:
            with self._lock:
                ready = self._list_ready_candidate_tokens(
                    excluded, account_email=target_email
                )
                has_ready = any(
                    str(self._accounts[t].get('email') or '').lower()
                    == target_email
                    for t in ready
                )
                matching = (
                    []
                    if has_ready
                    else [
                        t
                        for t, item in self._accounts.items()
                        if t not in excluded
                        and item.get('status') not in BLOCKED_STATUSES
                        and str(item.get('email') or '').strip().lower()
                        == target_email
                    ]
                )
            for token in matching:
                try:
                    self.fetch_remote_info(token, 'image_preflight')
                except Exception:
                    continue
        return self._acquire_next_candidate_token(
            excluded_tokens, account_email, wait, wait_timeout=wait_timeout
        )

    def _text_account_available(self, account: dict[str, Any]) -> bool:
        token = account.get('access_token')
        return bool(
            account.get('status') not in BLOCKED_STATUSES | {'待刷新'}
            and not account.get('needs_refresh')
            and account.get('health_status') != 'deactivated'
            and token
            and not self._is_jwt_expired(token)
        )

    def list_text_accounts(self) -> list[dict[str, Any]]:
        with self._lock:
            self._restore_expired_locked()
            return [
                {
                    'token_id': anonymize_token(token),
                    'type': account['type'],
                    'default_model_slug': account.get('default_model_slug'),
                }
                for token, account in self._accounts.items()
                if self._text_account_available(account)
            ]

    def get_text_access_token(
        self,
        excluded_tokens: set[str] | None = None,
        account_email: str | None = None,
        *,
        account_id: str | None = None,
    ) -> str:
        excluded = set(excluded_tokens or set())
        with self._lock:
            self._restore_expired_locked()
            candidates = [
                (token, str(account.get('type') or 'free').lower())
                for account in self._accounts.values()
                if self._text_account_available(account)
                and (token := account['access_token']) not in excluded
            ]
            if account_id is not None:
                return next(
                    (
                        token
                        for token, _ in candidates
                        if anonymize_token(token) == account_id
                    ),
                    '',
                )
            target_email = str(account_email or '').strip().lower()
            if target_email:
                matches = [
                    pair
                    for pair in candidates
                    if (
                        str(self._accounts[pair[0]].get('email') or '').lower()
                        == target_email
                    )
                ]
                if matches:
                    matches.sort(
                        key=lambda pair: (
                            self._accounts[pair[0]].get('status') == '正常',
                            pair[1] in PLUS_TYPES,
                        ),
                        reverse=True,
                    )
                    return matches[0][0]
            ordered = self._apply_route_strategy(candidates)
            return self._next_token(ordered) if ordered else ''

    def release_image_slot(self, access_token: str) -> None:
        if not access_token:
            return
        with self._image_slot_condition:
            current = self._image_inflight.get(access_token, 0)
            if current <= 1:
                self._image_inflight.pop(access_token, None)
            else:
                self._image_inflight[access_token] = current - 1
            self._image_slot_condition.notify_all()

    def add_accounts(self, tokens: list[str]) -> dict[str, Any]:
        return self.add_account_items([
            {'access_token': token} for token in tokens
        ])

    def add_account_items(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        payloads: dict[str, dict[str, Any]] = {}
        for item in items:
            normalized = self._normalize_account(item)
            if normalized is not None:
                token = normalized['access_token']
                payloads[token] = {
                    **payloads.get(token, {}),
                    **normalized,
                }
        if not payloads:
            return {'added': 0, 'skipped': 0, 'items': self.list_accounts()}
        added = 0
        skipped = 0
        with self._lock:
            for token, payload in payloads.items():
                current = self._accounts.get(token)
                if current is None:
                    added += 1
                else:
                    skipped += 1
                self._accounts[token] = {
                    **(current or {}),
                    **payload,
                    'access_token': token,
                }
            self._save_accounts()
            imported = [dict(self._accounts[token]) for token in payloads]
            items_copy = [dict(item) for item in self._accounts.values()]
        for account in imported:
            self._events.record('account_import', account)
        return {'added': added, 'skipped': skipped, 'items': items_copy}

    def delete_accounts(self, tokens: list[str]) -> dict[str, Any]:
        targets = {token for token in tokens if token}
        if not targets:
            return {'removed': 0, 'items': self.list_accounts()}
        with self._lock:
            deleted = []
            for token in targets:
                account = self._accounts.pop(token, None)
                if account is not None:
                    deleted.append(account)
                self._image_inflight.pop(token, None)
            if deleted:
                for token in targets:
                    self._last_selected.pop(token, None)
                self._save_accounts()
            items = [dict(item) for item in self._accounts.values()]
        for account in deleted:
            self._events.record('account_delete', account)
        return {'removed': len(deleted), 'items': items}

    def update_account(
        self,
        access_token: str,
        updates: dict[str, Any],
        *,
        refreshed: bool = False,
    ) -> dict[str, Any] | None:
        if not access_token:
            return None
        with self._lock:
            current = self._accounts.get(access_token)
            if current is None:
                return None
            account = self._normalize_account({
                **current,
                **updates,
                'access_token': access_token,
            })
            if account is None:
                return None
            if (
                account.get('status') == '限流'
                and self.config.auto_remove_rate_limited_accounts
            ):
                self._events.status_change(current, account)
                if refreshed:
                    self._events.record(
                        'account_refresh', account, 'account_rate_limited'
                    )
                self.delete_accounts([access_token])
                return None
            self._accounts[access_token] = account
            self._save_accounts()
            self._events.status_change(current, account)
            if refreshed:
                self._events.record('account_refresh', account)
            return dict(account)

    def get_account(self, access_token: str) -> dict[str, Any] | None:
        with self._lock:
            self._restore_expired_locked()
            account = self._accounts.get(access_token)
            return dict(account) if account else None

    def list_accounts(self) -> list[dict[str, Any]]:
        with self._lock:
            self._restore_expired_locked()
            return [dict(item) for item in self._accounts.values()]

    def has_plus_account(self) -> bool:
        return list_has_plus_account(self)

    def list_public_accounts(self) -> list[dict[str, Any]]:
        return project_public_accounts(self)

    def status_confidence(self, account: dict[str, Any]) -> str:
        return query_status_confidence(self, account)

    def list_tokens(self) -> list[str]:
        return query_tokens(self)

    def list_limited_tokens(self) -> list[str]:
        return query_limited_tokens(self)

    def list_abnormal_tokens(self) -> list[str]:
        return query_abnormal_tokens(self)

    def _mark_used(self, account: dict[str, Any]) -> None:
        account['last_used_at'] = datetime.now(UTC).isoformat()

    def mark_text_used(self, access_token: str) -> None:
        with self._lock:
            account = self._accounts.get(access_token)
            if account is None:
                return
            self._mark_used(account)
            self._save_accounts()

    def mark_image_result(
        self,
        access_token: str,
        success: bool,
    ) -> dict[str, Any] | None:
        self.release_image_slot(access_token)
        with self._lock:
            current = self._accounts.get(access_token)
            if current is None:
                return None
            account = dict(current)
            self._mark_used(account)
            if success:
                account['success'] = _integer(account.get('success')) + 1
                if not account.get('image_quota_unknown'):
                    account['quota'] = max(
                        0,
                        _integer(account.get('quota')) - 1,
                    )
                    if account['quota'] == 0:
                        account['status'] = '限流'
                        if _timestamp(account.get('restore_at')) is None:
                            account['needs_refresh'] = True
                    elif account.get('status') in {'限流', '待刷新'}:
                        account['status'] = '正常'
                        account['needs_refresh'] = False
            else:
                account['fail'] = _integer(account.get('fail')) + 1
            self._accounts[access_token] = account
            self._save_accounts()
            self._events.status_change(current, account)
            if (
                account.get('status') == '限流'
                and self.config.auto_remove_rate_limited_accounts
            ):
                self.delete_accounts([access_token])
                return None
            return dict(account)

    def mark_image_failure(
        self,
        access_token: str,
        retry_after: float | None = None,
        *,
        release_slot: bool = True,
    ) -> dict[str, Any] | None:
        if release_slot:
            self.release_image_slot(access_token)
        delay = (
            self.config.default_cooldown_seconds
            if retry_after is None
            else max(0.0, float(retry_after))
        )
        with self._lock:
            current = self._accounts.get(access_token)
            if current is None:
                return None
            account = dict(current)
            account['fail'] = _integer(account.get('fail')) + 1
            account['status'] = '限流'
            account['restore_at'] = self.clock() + delay
            account['needs_refresh'] = False
            self._mark_used(account)
            self._accounts[access_token] = account
            self._save_accounts()
            self._events.record('account_rate_limited', account)
            if self.config.auto_remove_rate_limited_accounts:
                self.delete_accounts([access_token])
                return None
            return dict(account)

    def remove_invalid_token(self, access_token: str, event: str) -> bool:
        if self.config.auto_remove_invalid_accounts:
            with self._lock:
                self._events.record(
                    'account_error', self._accounts.get(access_token)
                )
                return bool(self.delete_accounts([access_token])['removed'])
        self.update_account(
            access_token,
            {
                'status': '异常',
                'quota': 0,
                'health_status': 'deactivated',
                'health_source': event,
            },
        )
        return False

    def _backend_for(self, access_token: str) -> Any:
        self.config.require_external()
        if self.backend_factory is not None:
            return self.backend_factory(access_token)
        from .openai_backend_api import (  # noqa: PLC0415 — avoids an import cycle
            OpenAIBackendAPI,
        )

        return OpenAIBackendAPI(
            access_token,
            config=self.config,
            accounts=self,
        )

    def fetch_remote_info(
        self, access_token: str, event: str = 'fetch_remote_info'
    ) -> dict[str, Any] | None:
        if not access_token:
            raise CredentialRequiredError()
        try:
            with self._backend_for(access_token) as backend:
                result = backend.get_user_info()
            if not result or not any(
                result.get(key) for key in ('email', 'id', 'user_id')
            ):
                raise RuntimeError('Account check returned no identity')
            with self._lock:
                current = self._accounts.get(access_token)
                if current is None:
                    return None
                updates = dict(result)
                if current['status'] == '禁用':
                    updates['status'] = '禁用'
                return self.update_account(
                    access_token,
                    {
                        **updates,
                        'needs_refresh': False,
                        'health_status': 'alive',
                        'health_source': event,
                    },
                    refreshed=True,
                )
        except Exception as exc:
            with self._lock:
                self._events.record(
                    'account_refresh',
                    self._accounts.get(access_token),
                    'account_exception',
                )
            if isinstance(exc, InvalidAccessTokenError):
                self.remove_invalid_token(access_token, event)
            elif event == 'maintenance':
                from .protocol.conversation import (  # noqa: PLC0415 — cycle
                    extract_retry_after_seconds,
                    is_rate_limit_error,
                )

                if is_rate_limit_error(exc):
                    self._back_off_refresh(
                        access_token, extract_retry_after_seconds(exc)
                    )
            raise

    def _back_off_refresh(self, token: str, retry_after: float | None) -> None:
        with self._lock:
            current = self._accounts.get(token)
            if current is None or current['status'] in BLOCKED_STATUSES:
                return
            delay = (
                self.config.default_cooldown_seconds
                if retry_after is None
                else retry_after
            )
            self.update_account(
                token,
                {
                    'status': '限流',
                    'needs_refresh': True,
                    'restore_at': max(
                        _timestamp(current.get('restore_at')) or 0,
                        self.clock() + max(1, delay),
                    ),
                },
            )

    def get_available_access_token(self) -> str:
        attempted: set[str] = set()
        while True:
            token = self._acquire_next_candidate_token(attempted)
            attempted.add(token)
            try:
                account = self.fetch_remote_info(token, 'image_preflight')
            except Exception:
                self.release_image_slot(token)
                if len(attempted) >= len(self._accounts):
                    raise
                continue
            if account and self._is_image_account_available(account):
                return token
            self.release_image_slot(token)

    def refresh_accounts(self, access_tokens: list[str]) -> dict[str, Any]:
        tokens = list(dict.fromkeys(token for token in access_tokens if token))
        if not tokens:
            return {'refreshed': 0, 'errors': [], 'items': self.list_accounts()}
        refreshed = 0
        errors = []
        with ThreadPoolExecutor(max_workers=min(10, len(tokens))) as executor:
            futures = {
                executor.submit(self.fetch_remote_info, token): token
                for token in tokens
            }
            for future in as_completed(futures):
                token = futures[future]
                try:
                    account = future.result()
                except Exception as exc:
                    errors.append({
                        'token': anonymize_token(token),
                        'error': str(exc),
                    })
                    continue
                refreshed += account is not None
        return {
            'refreshed': refreshed,
            'errors': errors,
            'items': self.list_accounts(),
        }

    def check_account_health_by_token(
        self, access_token: str
    ) -> dict[str, str]:
        return check_account_health_by_token(self, access_token)

    def health_check_all(self, mark: bool = True) -> dict[str, list[dict]]:
        return health_check_all(self, mark)
