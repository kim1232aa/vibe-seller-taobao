"""Read-only account listings and public (redacted) projections."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .account_events import anonymize_token
from .account_helpers import (
    BLOCKED_STATUSES,
    PLUS_TYPES,
    PUBLIC_ACCOUNT_FIELDS,
    is_jwt_expired,
    status_confidence as account_status_confidence,
    timestamp,
)

if TYPE_CHECKING:
    from .accounts import AccountService


def has_plus_account(service: AccountService) -> bool:
    with service._lock:
        service._restore_expired_locked()
        return any(
            str(account.get('type') or '').lower() in PLUS_TYPES
            and account.get('status') not in BLOCKED_STATUSES | {'待刷新'}
            and not account.get('needs_refresh')
            and account.get('health_status') != 'deactivated'
            and not service._is_jwt_expired(
                str(account.get('access_token') or '')
            )
            for account in service._accounts.values()
        )


def serialize_public_accounts(
    service: AccountService, rows: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    now = service.clock()
    return [
        {k: account[k] for k in PUBLIC_ACCOUNT_FIELDS if k in account}
        | {
            'token_id': anonymize_token(account['access_token']),
            'status_confidence': account_status_confidence(account, now),
            'health_score': round(service._account_health_score(account), 4),
        }
        for account in rows
    ]


def list_public_accounts(
    service: AccountService,
) -> list[dict[str, Any]]:
    return serialize_public_accounts(service, service.list_accounts())


def list_tokens(service: AccountService) -> list[str]:
    with service._lock:
        return list(service._accounts)


def list_abnormal_tokens(service: AccountService) -> list[str]:
    with service._lock:
        return [
            tok
            for item in service._accounts.values()
            if item.get('status') == '异常'
            and (tok := str(item.get('access_token') or ''))
        ]


def list_limited_tokens(service: AccountService) -> list[str]:
    with service._lock:
        now = service.clock()
        return [
            token
            for token, item in service._accounts.items()
            if item['status'] not in BLOCKED_STATUSES
            and (item['status'] in {'限流', '待刷新'} or item['needs_refresh'])
            and (timestamp(item.get('restore_at')) or 0) <= now
            and not is_jwt_expired(token, now)
            and not service._image_inflight.get(token)
        ]


def status_confidence(service: AccountService, account: dict[str, Any]) -> str:
    return account_status_confidence(account, service.clock())
