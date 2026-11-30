"""Opt-in managed browser startup for collect and local publish."""

from collections.abc import Awaitable, Callable

from sqlalchemy.ext.asyncio import AsyncSession

from app.browser.manager import browser_manager
from app.main_3_4.repository import is_supported_store
from app.main_3_4.session_provider import (
    OpenedSucaiSession,
    SessionFailure,
    resolve_session_for_store,
)
from app.models.store import Store

ResolvedSession = tuple[
    OpenedSucaiSession | None, Callable[[], Awaitable[None]] | None
]


class StoreBrowserStartError(RuntimeError):
    """The managed browser could not be started for the selected store."""


async def resolve_action_session(
    store: Store,
    *,
    route_url: str,
    resolver: Callable[..., Awaitable[ResolvedSession]],
    start_db: AsyncSession | None,
    failure_reason: Callable[[SessionFailure], None] | None = None,
) -> ResolvedSession:
    if (
        start_db is not None
        and resolver is resolve_session_for_store
        and is_supported_store(store)
        and store.external_cdp_port is None
        and browser_manager.get_external_session(store.id) is None
        and browser_manager.get_cdp_port(store.id) is None
    ):
        try:
            await browser_manager.start_session(store, start_db)
        except Exception as exc:
            raise StoreBrowserStartError(
                f'店铺 {store.name} 浏览器启动失败（{type(exc).__name__}）'
            ) from exc
    if failure_reason is None:
        return await resolver(store, route_url=route_url)
    return await resolver(
        store, route_url=route_url, failure_reason=failure_reason
    )
