"""Shared REST dispatch, route formatting, and store-isolation helpers."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from string import Formatter
from typing import Any
from urllib.parse import quote, urlencode

from pydantic import BaseModel

ApiCall = Callable[..., Awaitable[Any]]
TaskStore = Callable[..., Awaitable[str]]
GENERATION_TIMEOUT = 25 * 60


@dataclass(frozen=True)
class RestAction:
    """One allowed fixed REST action for an in-task Taobao workbench tool."""

    method: str
    route: str
    query: bool = False
    read_only: bool = False
    timeout: int | None = None
    options_model: type[BaseModel] | None = None


def route_target(action: RestAction, args: BaseModel) -> str:
    """Render an action route template from validated top-level arguments."""
    params: dict[str, str] = {}
    for _, name, _, _ in Formatter().parse(action.route):
        if name is None:
            continue
        value = getattr(args, name)
        if value is None or value == '':
            raise ValueError(f'请指定 {name}。')
        params[name] = quote(str(value), safe='')
    return action.route.format_map(params)


def with_query(path: str, options: dict[str, Any]) -> str:
    """Append non-None query parameters with lowercase booleans."""
    params = {
        key: str(value).lower() if isinstance(value, bool) else value
        for key, value in options.items()
        if value is not None
    }
    return f'{path}?{urlencode(params, doseq=True)}' if params else path


def check_options(action: RestAction, options: dict[str, Any]) -> None:
    """Reject store_id overrides and validate options against Pydantic model."""
    if 'store_id' in options:
        raise ValueError('此工具使用任务绑定的店铺，不接受 options.store_id。')
    if action.options_model is not None:
        action.options_model.model_validate(options)


def is_executing(action: RestAction) -> bool:
    """True when the action mutates state or drives a live store action."""
    return action.method != 'GET' and not action.read_only


async def send_action(
    call_api: ApiCall,
    action: RestAction,
    path: str,
    options: dict[str, Any],
) -> Any:
    """Dispatch a validated action via call_api."""
    if action.method == 'GET':
        return await call_api('GET', with_query(path, options))
    if action.query:
        path, options = with_query(path, options), {}
    if action.timeout is not None:
        return await call_api(
            action.method, path, options, timeout=action.timeout
        )
    return await call_api(action.method, path, options)


def store_base(store: str, workbench: str) -> str:
    """Build store-scoped API prefix."""
    return f'/api/stores/{quote(store, safe="")}/{workbench}'


async def verify_bound_resource_store(
    call_api: ApiCall,
    get_path: str,
    store: str,
    *,
    extract_store: Callable[[dict[str, Any]], Any] | None = None,
    error_message: str,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Fetch a global-ID resource and verify it belongs to *store*.

    Returns ``(resource, passthrough_error)``. When the server returned a
    structured error (such as 404 ``{'detail': ...}``), ``passthrough_error``
    is returned so the caller forwards it unchanged. A resource missing
    ``store_id`` or belonging to another store raises ``ValueError``.
    """
    payload = await call_api('GET', get_path)
    if isinstance(payload, dict) and 'detail' in payload:
        return None, payload
    if not isinstance(payload, dict):
        raise ValueError(error_message)
    owner_store = (
        extract_store(payload)
        if extract_store is not None
        else payload.get('store_id')
    )
    if (
        not isinstance(owner_store, str)
        or not owner_store
        or owner_store != store
    ):
        raise ValueError(error_message)
    return payload, None


def reject_extra_options(
    options: dict[str, Any],
    allowed: frozenset[str],
    action_name: str,
) -> None:
    """Reject unexpected option keys for simple query/flag actions."""
    extra = sorted(set(options) - allowed)
    if extra:
        raise ValueError(
            f'{action_name} 不支持 options 参数：{", ".join(extra)}。'
        )
