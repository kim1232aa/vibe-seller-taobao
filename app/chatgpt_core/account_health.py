"""Per-account reachability probes kept out of the AccountService core."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .account_events import anonymize_token
from .errors import InvalidAccessTokenError

if TYPE_CHECKING:
    from .accounts import AccountService


def check_account_health_by_token(
    service: AccountService, access_token: str
) -> dict[str, str]:
    if not access_token:
        return {'status': 'error', 'detail': 'no_access_token'}
    try:
        with service._backend_for(access_token) as backend:
            info = backend.get_user_info() or {}
        detail = 'ok' if info.get('email') or info.get('id') else 'empty_info'
        return {'status': 'alive', 'detail': detail}
    except InvalidAccessTokenError:
        return {'status': 'deactivated', 'detail': 'invalid_token'}
    except Exception as exc:
        message = str(exc)
        if 'deactivated' in message.lower():
            return {'status': 'deactivated', 'detail': 'account_deactivated'}
        return {
            'status': 'error',
            'detail': f'{type(exc).__name__}: {message[:120]}',
        }


def health_check_all(
    service: AccountService, mark: bool = True
) -> dict[str, list[dict]]:
    result: dict[str, list[dict]] = {
        'alive': [],
        'deactivated': [],
        'error': [],
    }
    for account in service.list_accounts():
        token = account['access_token']
        check = check_account_health_by_token(service, token)
        status = check.get('status', 'error')
        result.setdefault(status, []).append({
            'token_id': anonymize_token(token),
            'email': account.get('email') or '',
            **check,
        })
        if mark and status in {'alive', 'deactivated'}:
            service.update_account(token, {'health_status': status})
    return result
