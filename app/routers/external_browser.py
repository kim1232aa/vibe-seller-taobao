"""REST API for probing and binding an external running browser via local CDP."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
import json
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.browser.external_cdp import (
    EXTERNAL_BROWSER_MANUAL_CLOSE_MSG,
    LOOPBACK_HOST,
    ExternalCdpProbeResult,
    OwnershipInspector,
    build_external_cdp_meta,
    is_external_cdp_store,
    probe_external_cdp,
    sanitize_external_cdp_meta,
    store_managed_profile_dir,
    validate_cdp_port,
    validate_loopback_host,
)
from app.browser.manager import browser_manager
from app.config import AI_BOT_ROLE
from app.database import get_db
from app.models.store import Store
from app.models.user import User
from app.schemas.external_browser import (
    ExternalBrowserBindingResponse,
    ExternalBrowserBindRequest,
    ExternalBrowserBindResponse,
    ExternalBrowserMetaOut,
    ExternalBrowserProbeRequest,
    ExternalBrowserProbeResponse,
    ExternalBrowserUnbindResponse,
    ExternalPageOut,
    PortOwnershipOut,
)

router = APIRouter(tags=['external-browser'])
_EXTERNAL_BIND_LOCK = asyncio.Lock()


def get_external_browser_manager() -> Any:
    """Return runtime BrowserManager singleton (overrideable in tests)."""
    return browser_manager


def get_external_cdp_client() -> Any | None:
    """Return optional httpx-compatible client override for tests."""
    return None


def get_ownership_inspector() -> OwnershipInspector | None:
    """Return optional port-ownership inspector override for tests."""
    return None


def _refuse_ai_bot(user: User) -> None:
    if user.role == AI_BOT_ROLE:
        raise HTTPException(
            status_code=403,
            detail=(
                'Only a signed-in human user can configure or probe an '
                'external browser binding'
            ),
        )


async def _require_store(db: AsyncSession, store_id: str) -> Store:
    store = await db.get(Store, store_id)
    if store is None:
        raise HTTPException(status_code=404, detail='Store not found')
    return store


async def _require_supported_store(db: AsyncSession, store_id: str) -> Store:
    store = await _require_store(db, store_id)
    if not is_external_cdp_store(store):
        raise HTTPException(
            status_code=400,
            detail=(
                'External CDP browser attachment is only supported for '
                'taobao, tmall, or pdd stores'
            ),
        )
    return store


def _validate_target(cdp_port: Any, host: str | None) -> tuple[str, int]:
    try:
        clean_host = (
            validate_loopback_host(host) if host is not None else LOOPBACK_HOST
        )
        clean_port = validate_cdp_port(cdp_port)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return clean_host, clean_port


def _probe_to_response(
    result: ExternalCdpProbeResult,
) -> ExternalBrowserProbeResponse:
    own = result.ownership
    return ExternalBrowserProbeResponse(
        port=result.port,
        host=result.host,
        alive=result.alive,
        is_cdp_browser=result.is_cdp_browser,
        status=result.status,
        browser=result.browser,
        protocol_version=result.protocol_version,
        ws_url_valid=result.ws_url_valid,
        total_pages=result.total_pages,
        taobao_pages=[
            ExternalPageOut(
                title=p.title,
                url=p.url,
                is_seller_page=p.is_seller_page,
                is_login_wall=p.is_login_wall,
            )
            for p in result.taobao_pages
        ],
        has_qianniu_page=result.has_qianniu_page,
        login_wall_detected=result.login_wall_detected,
        ownership=own.ownership,
        ownership_detail=PortOwnershipOut(
            ownership=own.ownership,
            pid=own.pid,
            user_data_dir=own.user_data_dir,
            listen_address=own.listen_address,
            non_loopback_warning=bool(
                own.non_loopback_only or own.non_loopback_exposed
            ),
            remote_allow_origins_warning=own.remote_allow_origins_warning,
            checked_at=own.checked_at,
        ),
        error=result.error,
    )


def _binding_payload(store: Store, manager: Any) -> dict[str, Any]:
    meta = sanitize_external_cdp_meta(store.external_cdp_meta)
    source_fn = getattr(manager, 'active_session_source', None)
    source = source_fn(store.id) if callable(source_fn) else 'none'
    bound = store.external_cdp_port is not None
    return {
        'store_id': store.id,
        'external_cdp_port': store.external_cdp_port,
        'host': LOOPBACK_HOST if bound else None,
        'ownership': meta['ownership'] if meta else 'unknown',
        'meta': ExternalBrowserMetaOut(**meta) if meta else None,
        'active_session_source': source,
        'shadowed_by_managed': bool(bound and source == 'managed'),
    }


@router.get(
    '/{store_id}/external-browser',
    response_model=ExternalBrowserBindingResponse,
)
async def get_external_browser_binding(
    store_id: str,
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
    manager: Any = Depends(get_external_browser_manager),
):
    """Return the store's external CDP binding and sanitized ownership meta."""
    store = await _require_store(db, store_id)
    return ExternalBrowserBindingResponse(**_binding_payload(store, manager))


@router.post(
    '/{store_id}/external-browser/probe',
    response_model=ExternalBrowserProbeResponse,
)
async def probe_store_external_browser(
    store_id: str,
    body: ExternalBrowserProbeRequest = Body(
        default_factory=ExternalBrowserProbeRequest
    ),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
    cdp_client: Any = Depends(get_external_cdp_client),
    ownership_inspector: OwnershipInspector | None = Depends(
        get_ownership_inspector
    ),
):
    """Read-only probe of a local 127.0.0.1 CDP port without saving."""
    _refuse_ai_bot(user)
    store = await _require_supported_store(db, store_id)
    target_port = (
        body.cdp_port if body.cdp_port is not None else store.external_cdp_port
    )
    if target_port is None:
        raise HTTPException(
            status_code=400, detail='cdp_port is required to probe'
        )
    clean_host, clean_port = _validate_target(target_port, body.host)
    result = await probe_external_cdp(
        clean_port,
        host=clean_host,
        expected_profile_dir=store_managed_profile_dir(store),
        client=cdp_client,
        ownership_inspector=ownership_inspector,
    )
    return _probe_to_response(result)


async def _refuse_binding_conflicts(
    db: AsyncSession, store: Store, clean_port: int, manager: Any
) -> None:
    source_fn = getattr(manager, 'active_session_source', None)
    if callable(source_fn) and source_fn(store.id) == 'managed':
        raise HTTPException(
            status_code=409,
            detail=(
                f'Store "{store.name}" already has an active built-in browser '
                'session; stop it before attaching an external browser port'
            ),
        )
    db_other = (
        await db.execute(
            select(Store).where(
                Store.external_cdp_port == clean_port,
                Store.id != store.id,
            )
        )
    ).scalar_one_or_none()
    if db_other is not None:
        raise HTTPException(
            status_code=409,
            detail=(
                f'CDP port {clean_port} is already bound to store '
                f'"{db_other.name}" ({db_other.id}); one port cannot be shared '
                'across stores'
            ),
        )
    conflict_fn = getattr(manager, 'find_port_conflict_store', None)
    conflict = (
        conflict_fn(store.id, clean_port) if callable(conflict_fn) else None
    )
    if conflict is not None:
        other_id, kind = conflict
        other_store = await db.get(Store, other_id)
        label = other_store.name if other_store is not None else other_id
        raise HTTPException(
            status_code=409,
            detail=(
                f'CDP port {clean_port} is already in use by {kind} session '
                f'of store "{label}" ({other_id})'
            ),
        )


@router.put(
    '/{store_id}/external-browser',
    response_model=ExternalBrowserBindResponse,
)
async def bind_store_external_browser(
    store_id: str,
    body: ExternalBrowserBindRequest,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
    manager: Any = Depends(get_external_browser_manager),
    cdp_client: Any = Depends(get_external_cdp_client),
    ownership_inspector: OwnershipInspector | None = Depends(
        get_ownership_inspector
    ),
):
    """Bind a local 127.0.0.1 CDP port to a supported store."""
    _refuse_ai_bot(user)
    async with _EXTERNAL_BIND_LOCK:
        store = await _require_supported_store(db, store_id)
        clean_host, clean_port = _validate_target(body.cdp_port, body.host)
        await _refuse_binding_conflicts(db, store, clean_port, manager)

        probe = await probe_external_cdp(
            clean_port,
            host=clean_host,
            expected_profile_dir=store_managed_profile_dir(store),
            client=cdp_client,
            ownership_inspector=ownership_inspector,
        )
        if probe.status == 'unsafe_endpoint':
            raise HTTPException(
                status_code=400,
                detail=probe.error or 'Unsafe non-loopback CDP endpoint',
            )

        now = datetime.now(UTC).isoformat()
        meta = build_external_cdp_meta(
            ownership=probe.ownership.ownership,
            pid=probe.ownership.pid,
            user_data_dir=probe.ownership.user_data_dir,
            bound_at=now,
        )
        attach_fn = getattr(manager, 'attach_external_session', None)
        if callable(attach_fn):
            attached = attach_fn(
                store.id,
                clean_port,
                host=clean_host,
                alive=bool(
                    probe.alive and probe.is_cdp_browser and probe.ws_url_valid
                ),
                pid=meta['pid'],
                user_data_dir=meta['user_data_dir'],
                ownership=meta['ownership'],
                bound_at=meta['bound_at'],
            )
            if attached is False:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f'Cannot attach CDP port {clean_port} to store '
                        f'"{store.name}": port or session conflict detected'
                    ),
                )

        store.external_cdp_port = clean_port
        store.external_cdp_meta = json.dumps(meta, ensure_ascii=False)
        store.updated_at = now
        await db.commit()
        await db.refresh(store)

        return ExternalBrowserBindResponse(
            **_binding_payload(store, manager),
            probe=_probe_to_response(probe),
        )


@router.delete(
    '/{store_id}/external-browser',
    response_model=ExternalBrowserUnbindResponse,
)
async def unbind_store_external_browser(
    store_id: str,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
    manager: Any = Depends(get_external_browser_manager),
):
    """Unbind the store's external CDP port without closing the browser."""
    _refuse_ai_bot(user)
    store = await _require_store(db, store_id)
    store.external_cdp_port = None
    store.external_cdp_meta = None
    store.updated_at = datetime.now(UTC).isoformat()
    await db.commit()

    detach_fn = getattr(manager, 'detach_external_session', None)
    if callable(detach_fn):
        detach_fn(store.id)

    return ExternalBrowserUnbindResponse(
        ok=True,
        store_id=store.id,
        external_cdp_port=None,
        message=EXTERNAL_BROWSER_MANUAL_CLOSE_MSG,
    )
