"""Admin REST surface for the optional ChatGPT account pool."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
import importlib.util
import json
import logging
from pathlib import Path
from threading import RLock
from typing import Any

from fastapi import APIRouter, Depends, FastAPI, HTTPException
from fastapi.responses import JSONResponse

from app.auth import require_admin
from app.buyershow.same_conv import ChatGPTSameConvAdapter
from app.chatgpt_core.account_helpers import PLUS_TYPES, is_jwt_expired
from app.chatgpt_core.account_listing import serialize_public_accounts
from app.chatgpt_core.accounts import AccountService, anonymize_token
from app.chatgpt_core.config import CoreConfig, normalize_proxy_url
from app.chatgpt_core.maintenance import maintenance_controller
from app.chatgpt_core.runtime import (
    BridgeRuntime,
    default_runtime,
    set_default_runtime,
)
from app.chatgpt_core_settings import (
    build_core_config,
    create_runtime,
    public_settings,
    update_settings,
)

logger = logging.getLogger(__name__)
_NO_STORE = {'Cache-Control': 'no-store'}
_runtime_lock = RLock()
_lifespan_count = 0


def _start_maintenance() -> None:
    global _lifespan_count
    with _runtime_lock:
        if _lifespan_count == 0:
            maintenance_controller.configure(current_runtime().accounts)
        _lifespan_count += 1


def _stop_maintenance() -> None:
    global _lifespan_count
    with _runtime_lock:
        _lifespan_count = max(0, _lifespan_count - 1)
        if _lifespan_count == 0:
            maintenance_controller.stop()


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    await asyncio.to_thread(_start_maintenance)
    try:
        yield
    finally:
        await asyncio.to_thread(_stop_maintenance)


router = APIRouter(
    prefix='/api/chatgpt-core', tags=['chatgpt-core'], lifespan=_lifespan
)


def set_runtime(runtime: BridgeRuntime | None) -> None:
    set_default_runtime(runtime)
    if runtime is None:
        maintenance_controller.stop()


def current_runtime() -> BridgeRuntime:
    with _runtime_lock:
        return default_runtime()


async def _runtime() -> BridgeRuntime:
    """The first call builds the pool from disk; keep that off the loop."""
    return await asyncio.to_thread(current_runtime)


def create_pool_runtime(data_dir: Path, *, enabled: bool) -> BridgeRuntime:
    settings = {
        'enabled': enabled,
    }
    config = build_core_config(settings)
    config = CoreConfig(**{
        **config.__dict__,
        'data_dir': data_dir,
        'images_dir': data_dir / 'images',
    })
    return create_runtime(config)


def curl_cffi_available() -> bool:
    return importlib.util.find_spec('curl_cffi') is not None


def _has_usable_plus(runtime: BridgeRuntime) -> bool:
    """Same-conv gate for the panel: JWT valid and image quota left.

    ``AccountService.has_plus_account()`` checks type/status/JWT only, so an
    exhausted zero-quota Plus token would still count. The same-conv token
    provider additionally requires quota>0 (or unknown quota), and the panel
    mirrors that here so the UI cannot show ready when generation would fail.
    """
    accounts = runtime.accounts
    now = accounts.clock()
    for account in accounts.list_accounts():
        type_name = str(account.get('type') or '').lower()
        if type_name not in PLUS_TYPES:
            continue
        if not accounts._is_image_account_available(account):
            continue
        if account.get('status') in {'限流', '待刷新'}:
            continue
        if account.get('needs_refresh'):
            continue
        if account.get('health_status') == 'deactivated':
            continue
        token = str(account.get('access_token') or '')
        if is_jwt_expired(token, now):
            continue
        if bool(account.get('image_quota_unknown')):
            return True
        try:
            if int(account.get('quota') or 0) > 0:
                return True
        except (TypeError, ValueError):
            continue
    return False


async def _account_snapshot(service: AccountService) -> list[dict[str, Any]]:
    return await asyncio.to_thread(service.list_public_accounts)


async def _account_status() -> dict[str, Any]:
    runtime = await _runtime()
    accounts = runtime.accounts
    rows = await asyncio.to_thread(accounts.list_accounts)
    public = await asyncio.to_thread(serialize_public_accounts, accounts, rows)
    config = runtime.config
    now = accounts.clock()
    available = sum(
        1
        for item in rows
        if accounts._is_image_account_available(item)
        and not is_jwt_expired(str(item.get('access_token') or ''), now)
    )
    limited = sum(
        1 for item in rows if item.get('status') in {'限流', '待刷新'}
    )
    abnormal = sum(1 for item in rows if item.get('status') == '异常')
    plus_available = bool(config.enabled and _has_usable_plus(runtime))
    has_curl = curl_cffi_available()
    same_conv = ChatGPTSameConvAdapter()
    same_ok, same_reason = await asyncio.to_thread(same_conv.availability)
    data_dir = config.data_dir
    data_ready = bool(data_dir and data_dir.is_dir())
    relay_configured = config.api.is_ready() if config.enabled else False
    return {
        **public_settings(config),
        'account_count': len(rows),
        'available_count': available,
        'limited_count': limited,
        'abnormal_count': abnormal,
        'plus_available': plus_available,
        'data_dir_ready': data_ready,
        'curl_cffi_available': has_curl,
        'curl_cffi_message': (
            ''
            if has_curl
            else '未安装 curl_cffi，ChatGPT Web 同会话客户端无法创建；'
            '请安装可选依赖 curl_cffi。中转 API 仍可使用 httpx。'
        ),
        'relay_configured': relay_configured,
        'same_conv_available': same_ok,
        'same_conv_reason': same_reason,
        'ready': bool(config.enabled and available and has_curl),
        'accounts': public,
        'maintenance_running': maintenance_controller.running,
    }


@router.get('/status', dependencies=[Depends(require_admin)])
async def get_status() -> JSONResponse:
    return JSONResponse(await _account_status(), headers=_NO_STORE)


@router.get('/models', dependencies=[Depends(require_admin)])
async def list_pool_models() -> JSONResponse:
    from app.free_studio.chatgpt_pool import chatgpt_pool_catalog  # noqa: PLC0415

    catalog = await asyncio.to_thread(chatgpt_pool_catalog)
    return JSONResponse(catalog, headers=_NO_STORE)


@router.post('/accounts/refresh', dependencies=[Depends(require_admin)])
async def refresh_accounts(body: dict[str, Any] | None = None) -> JSONResponse:
    """Refresh account information on explicit admin request."""
    runtime = await _runtime()
    ids = _split_tokens((body or {}).get('token_ids'))
    tokens = (
        [await asyncio.to_thread(_token_for_id, runtime, item) for item in ids]
        if ids
        else await asyncio.to_thread(runtime.accounts.list_tokens)
    )
    result = await asyncio.to_thread(runtime.accounts.refresh_accounts, tokens)
    result['items'] = await _account_snapshot(runtime.accounts)
    return JSONResponse(result, headers=_NO_STORE)


@router.get('/accounts', dependencies=[Depends(require_admin)])
async def list_accounts() -> JSONResponse:
    runtime = await _runtime()
    accounts = await _account_snapshot(runtime.accounts)
    return JSONResponse({'accounts': accounts}, headers=_NO_STORE)


def _split_tokens(raw: object) -> list[str]:
    """Accept pasted token lists, JSON exports and Bearer/JWT values.

    Never split a JSON document on commas: an exported ``accessToken`` or a
    nested account object contains commas that are part of the credential
    envelope, not delimiters.
    """
    if isinstance(raw, list):
        result = []
        for item in raw:
            if isinstance(item, dict):
                value = (
                    item.get('access_token')
                    or item.get('accessToken')
                    or item.get('token')
                )
                if value:
                    result.extend(_split_tokens(value))
            else:
                result.extend(_split_tokens(item))
        return result
    text = str(raw or '').strip()
    if not text:
        return []
    if text.startswith(('{', '[')):
        try:
            parsed = json.loads(text)
        except (TypeError, ValueError):
            pass
        else:
            if isinstance(parsed, dict):
                value = (
                    parsed.get('access_token')
                    or parsed.get('accessToken')
                    or parsed.get('token')
                )
                return _split_tokens(value) if value else []
            if isinstance(parsed, list):
                return _split_tokens(parsed)
    if text.lower().startswith('bearer '):
        text = text[7:].strip()
    return [
        line.strip().strip(',').strip()
        for line in text.splitlines()
        if line.strip().strip(',').strip()
    ]


@router.post('/accounts', dependencies=[Depends(require_admin)])
async def add_accounts(body: dict[str, Any]) -> JSONResponse:
    runtime = await _runtime()
    tokens = _split_tokens(body.get('tokens') or body.get('access_tokens'))
    items = body.get('items')
    if isinstance(items, list) and items:
        result = await asyncio.to_thread(
            runtime.accounts.add_account_items,
            items,
        )
    elif tokens:
        account_type = str(body.get('type') or '').strip()
        result = await asyncio.to_thread(
            runtime.accounts.add_account_items,
            [
                {
                    'access_token': token,
                    **({'type': account_type} if account_type else {}),
                }
                for token in tokens
            ],
        )
    else:
        raise HTTPException(status_code=400, detail='请至少粘贴一条 token')
    if body.get('refresh'):
        added_tokens = (
            [
                str(item.get('access_token') or item.get('accessToken') or '')
                for item in items
                if isinstance(item, dict)
            ]
            if isinstance(items, list) and items
            else tokens
        )
        refreshed = await asyncio.to_thread(
            runtime.accounts.refresh_accounts,
            [token for token in added_tokens if token],
        )
        result['refreshed'] = refreshed.get('refreshed', 0)
        result['errors'] = refreshed.get('errors', [])
    result.pop('items', None)
    result['items'] = await _account_snapshot(runtime.accounts)
    return JSONResponse(result, headers=_NO_STORE)


def _token_for_id(runtime: BridgeRuntime, token_id: str) -> str:
    for token in runtime.accounts.list_tokens():
        if anonymize_token(token) == token_id:
            return token
    raise HTTPException(status_code=404, detail='账号不存在')


@router.patch('/accounts/{token_id}', dependencies=[Depends(require_admin)])
async def update_account(token_id: str, body: dict[str, Any]) -> JSONResponse:
    runtime = await _runtime()
    token = await asyncio.to_thread(_token_for_id, runtime, token_id)
    allowed = {
        key: body[key]
        for key in (
            'status',
            'type',
            'quota',
            'restore_at',
            'account_email',
            'proxy',
            'proxy_enabled',
        )
        if key in body
    }
    if 'proxy' in allowed:
        allowed['proxy'] = normalize_proxy_url(allowed['proxy'])
    if not allowed:
        raise HTTPException(
            status_code=400, detail='还没有检测到改动，请修改后再保存'
        )
    updated = await asyncio.to_thread(
        runtime.accounts.update_account,
        token,
        allowed,
    )
    if updated is None:
        raise HTTPException(status_code=404, detail='账号不存在')
    public = next(
        (
            item
            for item in await _account_snapshot(runtime.accounts)
            if item.get('token_id') == token_id
        ),
        None,
    )
    if public is None:
        raise HTTPException(status_code=404, detail='账号不存在')
    return JSONResponse(public, headers=_NO_STORE)


@router.post('/accounts/delete', dependencies=[Depends(require_admin)])
async def delete_accounts(
    body: dict[str, Any] | None = None,
) -> JSONResponse:
    runtime = await _runtime()
    raw = body or {}
    ids = _split_tokens(raw.get('token_ids') or raw.get('tokens'))
    if not ids:
        raise HTTPException(status_code=400, detail='请至少选择一个账号')
    tokens = [
        await asyncio.to_thread(_token_for_id, runtime, item) for item in ids
    ]
    result = await asyncio.to_thread(runtime.accounts.delete_accounts, tokens)
    result['items'] = await _account_snapshot(runtime.accounts)
    return JSONResponse(result, headers=_NO_STORE)


def _apply_settings(body: dict[str, Any]) -> None:
    with _runtime_lock:
        config = update_settings(body)
        active = current_runtime()
        if active.config.data_dir != config.data_dir:
            maintenance_controller.stop()
            runtime = create_runtime(config)
        else:
            if not config.enabled:
                maintenance_controller.stop()
            with active.accounts._lock:
                active.accounts.config = config
            runtime = replace(active, config=config)
        set_runtime(runtime)
        if _lifespan_count:
            maintenance_controller.configure(runtime.accounts)


@router.post('/config', dependencies=[Depends(require_admin)])
async def save_config(body: dict[str, Any]) -> JSONResponse:
    try:
        await asyncio.to_thread(_apply_settings, body)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return JSONResponse(await _account_status(), headers=_NO_STORE)


@router.get('/config', dependencies=[Depends(require_admin)])
async def get_config() -> JSONResponse:
    return JSONResponse(
        public_settings((await _runtime()).config),
        headers=_NO_STORE,
    )
