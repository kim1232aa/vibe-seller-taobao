from __future__ import annotations

import asyncio
import hashlib
import logging
from typing import Any

from app import request_log

logger = logging.getLogger(__name__)
_EVENT_ERRORS = {
    'account_error': 'account_exception',
    'account_rate_limited': 'account_rate_limited',
}


def anonymize_token(token: object) -> str:
    value = str(token or '').strip()
    if not value:
        return 'token:empty'
    digest = hashlib.sha256(value.encode('utf-8')).hexdigest()[:10]
    return f'token:{digest}'


class AccountEvents:
    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:
            pass

    def record(
        self,
        operation: str,
        account: dict[str, Any] | None,
        error: str | None = None,
    ) -> None:
        if account is None:
            return
        try:
            error = error or _EVENT_ERRORS.get(operation)
            request_log.record_account_event(
                account_id=anonymize_token(account.get('access_token')),
                email=str(
                    account.get('email') or account.get('account_email') or ''
                ),
                account_type=str(account.get('type') or ''),
                account_status=str(account.get('status') or ''),
                quota=(
                    None
                    if account.get('image_quota_unknown')
                    else account.get('quota', 0)
                ),
                operation=operation,
                failed=error is not None,
                error_summary=error,
                loop=self._loop,
            )
        except Exception:
            logger.warning('Could not prepare account request log')

    def status_change(self, before: dict, after: dict) -> None:
        status = after.get('status')
        status_changed = status != before.get('status')
        deactivated = (
            after.get('health_status') == 'deactivated'
            and before.get('health_status') != 'deactivated'
        )
        if status_changed and status == '限流':
            self.record('account_rate_limited', after)
        elif (status_changed and status == '异常') or deactivated:
            self.record('account_error', after)
