"""Short-lived ownership of pages stopped by interactive collection."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
import logging
from types import SimpleNamespace
from typing import Any, Literal
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.config import AI_BOT_ROLE, CORS_ORIGINS
from app.database import get_db
from app.interactive_only import presents_machine_credential
from app.models.user import User
from app.taobao_collect.catalog_routes import classify_recipe_access

logger = logging.getLogger(__name__)

TAKEOVER_TTL_S = 600
MAX_TAKEOVERS = 32

Cleanup = Callable[[], Awaitable[None]]
Retry = Callable[[AsyncSession], Awaitable[Any]]

router = APIRouter(prefix='/takeovers')


class TakeoverRequest(BaseModel):
    human_takeover: bool = False


class TakeoverBlock(BaseModel):
    ok: Literal[False] = False
    human_required: Literal[True] = True
    access_status: str
    human_action_hint: str
    verification_url: str | None
    takeover_id: str | None
    error: str | None = None


@dataclass
class _Lease:
    user_id: str
    page: Any
    cleanup: Cleanup
    retry: Retry
    expiry: asyncio.TimerHandle
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class TakeoverRegistry:
    def __init__(self) -> None:
        self._leases: dict[str, _Lease] = {}
        self._closing: set[asyncio.Task] = set()

    def retain(
        self,
        user_id: str,
        page: Any,
        cleanup: Cleanup | None,
        retry: Retry,
    ) -> str | None:
        if (
            cleanup is None
            or not callable(getattr(page, 'bring_to_front', None))
            or len(self._leases) >= MAX_TAKEOVERS
        ):
            return None
        takeover_id = uuid4().hex
        expiry = asyncio.get_running_loop().call_later(
            TAKEOVER_TTL_S, self._expire, takeover_id
        )
        self._leases[takeover_id] = _Lease(
            user_id, page, cleanup, retry, expiry
        )
        return takeover_id

    def _expire(self, takeover_id: str) -> None:
        lease = self._leases.pop(takeover_id, None)
        if lease is not None:
            task = asyncio.create_task(self._close_expired(lease))
            self._closing.add(task)
            task.add_done_callback(self._closing.discard)

    async def _close_expired(self, lease: _Lease) -> None:
        async with lease.lock:
            await self._close(lease)

    async def _close(self, lease: _Lease) -> None:
        try:
            await lease.cleanup()
        except Exception:
            logger.debug(
                'Collection takeover page cleanup failed', exc_info=True
            )

    def _get(self, takeover_id: str, user_id: str) -> _Lease:
        lease = self._leases.get(takeover_id)
        if lease is None or lease.user_id != user_id:
            raise HTTPException(404, '接管已失效，请重新发起本次采集。')
        return lease

    async def focus(self, takeover_id: str, user_id: str) -> None:
        lease = self._get(takeover_id, user_id)
        async with lease.lock:
            self._get(takeover_id, user_id)
            try:
                await lease.page.bring_to_front()
            except Exception as exc:
                raise HTTPException(
                    409, '验证页已不可用，请在店铺浏览器中检查后重试。'
                ) from exc

    async def retry(
        self,
        takeover_id: str,
        user_id: str,
        db: AsyncSession,
    ) -> Any:
        lease = self._get(takeover_id, user_id)
        async with lease.lock:
            self._get(takeover_id, user_id)
            self._leases.pop(takeover_id)
            lease.expiry.cancel()
            await self._close(lease)
        return await lease.retry(db)


def _registry(request: Request) -> TakeoverRegistry:
    state = request.app.state
    if not hasattr(state, 'collect_takeovers'):
        state.collect_takeovers = TakeoverRegistry()
    return state.collect_takeovers


def require_human(
    request: Request,
    user: User,
    *,
    require_json: bool = True,
) -> None:
    via = getattr(request.state, 'auth_via', None)
    if (
        via not in (None, 'session', 'no_auth')
        or user.role == AI_BOT_ROLE
        or presents_machine_credential(request.scope)
    ):
        raise HTTPException(403, '请由人工在网页中操作，服务凭据不能接管采集。')
    origin = request.headers.get('origin')
    if request.headers.get('sec-fetch-site') == 'cross-site' or (
        origin
        and origin not in CORS_ORIGINS
        and origin != str(request.base_url).rstrip('/')
    ):
        raise HTTPException(403, '请从本应用页面接管采集。')
    if require_json:
        media_type = request.headers.get('content-type', '').partition(';')[0]
        if media_type.strip().lower() != 'application/json':
            raise HTTPException(415, 'Content-Type must be application/json')


def page_from_driver(driver: Any) -> Any:
    page = getattr(driver, 'page', None)
    return page if page is not None else driver


def _verification_url(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    try:
        url = urlsplit(raw)
        if (
            url.scheme in ('http', 'https')
            and url.hostname
            and url.username is None
        ):
            return url._replace(query='', fragment='').geturl()
    except ValueError:
        pass
    return None


def classify_page_access(page: Any, *, error: str, kind: str = '') -> dict:
    url = str(getattr(page, 'url', '') or '')
    if kind != 'LOGIN_REQUIRED':
        try:
            host = urlsplit(url).hostname or ''
        except ValueError:
            host = ''
        if host.startswith(('login.', 'loginmyseller.')) or any(
            mark in error for mark in ('请登录', '扫码登录', '需要登录')
        ):
            kind = 'LOGIN_REQUIRED'
        elif kind == 'human_required':
            error = f'安全验证：{error}'
    return classify_recipe_access(
        SimpleNamespace(
            code=kind,
            ok=False,
            error=error,
            final_url=url,
        )
    )


@dataclass(frozen=True)
class HumanRun:
    registry: TakeoverRegistry
    user_id: str

    @classmethod
    def requested(
        cls,
        request: Request,
        user: User,
        body: TakeoverRequest,
    ) -> HumanRun | None:
        if not body.human_takeover:
            return None
        require_human(request, user)
        return cls(_registry(request), user.id)

    def blocked(
        self,
        page: Any,
        cleanup: Cleanup | None,
        retry: Retry,
        *,
        access: dict,
        error: str | None = None,
        final_url: str | None = None,
    ) -> TakeoverBlock:
        return TakeoverBlock(
            access_status=access['access_status'],
            human_action_hint=access['human_action_hint'],
            verification_url=(
                _verification_url(getattr(page, 'url', None))
                or _verification_url(final_url)
            ),
            takeover_id=self.registry.retain(
                self.user_id, page, cleanup, retry
            ),
            error=error,
        )


@router.post('/{takeover_id}/human-page')
async def human_page(
    takeover_id: str,
    request: Request,
    user: User = Depends(get_current_user),
) -> dict[str, bool]:
    require_human(request, user)
    await _registry(request).focus(takeover_id, user.id)
    return {'focused': True}


@router.post('/{takeover_id}/retry', response_model=None)
async def retry_takeover(
    takeover_id: str,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Any:
    require_human(request, user)
    return await _registry(request).retry(takeover_id, user.id, db)
