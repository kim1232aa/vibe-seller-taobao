"""Persisted settings for the optional ChatGPT account-pool bridge.

This is the host-application adapter: the core package still reads its
environment contract, while the Settings UI stores its values in the same
``vision.json`` store as the existing image integrations. Access tokens stay
in the core's own account storage and are never copied into this document.
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import tempfile
from typing import Any

from app.chatgpt_core.accounts import AccountService
from app.chatgpt_core.config import (
    ROUTE_STRATEGIES,
    APIBackendConfig,
    CoreConfig,
    normalize_proxy_url,
)
from app.chatgpt_core.runtime import BridgeRuntime
from app.chatgpt_core.storage.factory import create_storage_backend
from app.chatgpt_core.storage.json_storage import JSONStorageBackend
from app.config import VIBE_SELLER_DIR
from app.vision import load_vision_config, mask_key, save_vision_config

CONFIG_SECTION = 'chatgpt_core'
_MAINTENANCE_INTERVALS = (
    'refresh_account_interval_minutes',
    'abnormal_account_cleanup_interval_minutes',
)
_REMOVAL_OPTIONS = (
    'auto_remove_invalid_accounts',
    'auto_remove_rate_limited_accounts',
)
LEGACY_DATA_DIR = (
    Path(__file__).resolve().parent.parent / 'data' / 'chatgpt_core'
)


def stored_settings() -> dict[str, Any]:
    raw = load_vision_config().get(CONFIG_SECTION)
    return dict(raw) if isinstance(raw, dict) else {}


def _env_bool(name: str) -> bool:
    return str(os.environ.get(name) or '').strip().lower() in {
        '1',
        'true',
        'yes',
        'on',
    }


def _maintenance_interval(data: dict[str, Any], key: str, default: int) -> int:
    raw = data.get(key, data.get(key.removesuffix('s'), default))
    try:
        value = int(str(raw))
    except (TypeError, ValueError):
        return default
    return value if 1 <= value <= 525_600 else default


def _removal_enabled(value: object) -> bool:
    return value is True or (
        isinstance(value, str)
        and value.strip().lower() in {'true', '1', 'yes', 'on'}
    )


def default_data_dir() -> Path:
    override = str(os.environ.get('CHATGPT_CORE_DATA_DIR') or '').strip()
    return Path(override) if override else VIBE_SELLER_DIR / 'chatgpt_core'


def migrate_legacy_data_dir() -> bool:
    """Copy the previous repo-local pool only when no target exists.

    The legacy directory is never moved or deleted: VIBE_HOME can be a
    throwaway directory (tests force one and remove it at exit), so moving
    the only copy of the account store there would destroy it. The copy is
    staged beside the target and renamed into place, so a failed copy leaves
    no half-written store; an existing target is never overwritten.
    """
    target = VIBE_SELLER_DIR / 'chatgpt_core'
    if (
        not LEGACY_DATA_DIR.is_dir()
        or target.exists()
        or target.resolve() == LEGACY_DATA_DIR.resolve()
    ):
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        with tempfile.TemporaryDirectory(dir=target.parent) as staging:
            copied = Path(staging) / target.name
            shutil.copytree(LEGACY_DATA_DIR, copied)
            if target.exists():
                return False
            copied.rename(target)
    except OSError:
        return False
    return True


def migrate_legacy_pool_at_startup() -> bool:
    """Server start's one-time import of a repo-local pool.

    Only the real home imports it, and before anything builds a runtime:
    the first runtime creates the target dir, which ends the offer. It
    copies a directory tree, so it never runs on the event loop.
    """
    real_home = (Path.home() / '.vibe-seller').resolve()
    if (
        os.environ.get('CHATGPT_CORE_DATA_DIR')
        or VIBE_SELLER_DIR.resolve() != real_home
    ):
        return False
    return migrate_legacy_data_dir()


def _default_images_dir(data_dir: Path) -> Path:
    return Path(
        str(os.environ.get('CHATGPT_CORE_IMAGES_DIR') or '').strip()
        or data_dir / 'images'
    )


def _stored_api_key(settings: dict[str, Any]) -> str:
    env_key = str(os.environ.get('CHATGPT_CORE_API_KEY') or '').strip()
    if env_key:
        return env_key
    api = settings.get('api')
    if isinstance(api, dict):
        return str(api.get('api_key') or '').strip()
    return ''


def build_core_config(settings: dict[str, Any] | None = None) -> CoreConfig:
    data = stored_settings() if settings is None else dict(settings)
    requested_strategy = str(data.get('account_route_strategy') or '')
    if requested_strategy and requested_strategy not in ROUTE_STRATEGIES:
        raise ValueError('Unknown route strategy')
    data_dir = default_data_dir()
    images_dir = _default_images_dir(data_dir)
    raw_api = data.get('api')
    api = dict(raw_api) if isinstance(raw_api, dict) else {}
    api_key = _stored_api_key(data)
    base = CoreConfig.from_env()
    return CoreConfig(
        enabled=(
            bool(data.get('enabled'))
            if 'enabled' in data
            else _env_bool('CHATGPT_CORE_ENABLED')
        ),
        allow_anonymous=base.allow_anonymous,
        account_route_strategy=str(
            data.get('account_route_strategy') or base.account_route_strategy
        ),
        image_account_concurrency=int(
            data.get('image_account_concurrency')
            or base.image_account_concurrency
        ),
        auto_remove_invalid_accounts=_removal_enabled(
            data.get(
                'auto_remove_invalid_accounts',
                base.auto_remove_invalid_accounts,
            )
        ),
        auto_remove_rate_limited_accounts=_removal_enabled(
            data.get(
                'auto_remove_rate_limited_accounts',
                base.auto_remove_rate_limited_accounts,
            )
        ),
        default_cooldown_seconds=float(
            data.get('default_cooldown_seconds')
            if data.get('default_cooldown_seconds') is not None
            else base.default_cooldown_seconds
        ),
        global_system_prompt=base.global_system_prompt,
        sensitive_words=base.sensitive_words,
        review=base.review,
        api=APIBackendConfig(
            enabled=bool(api.get('enabled', base.api.enabled)),
            base_url=str(api.get('base_url') or base.api.base_url),
            api_key=api_key,
            default_model=str(
                api.get('default_model') or base.api.default_model
            ),
            timeout_seconds=base.api.timeout_seconds,
        ),
        data_dir=data_dir,
        images_dir=images_dir,
        base_url=base.base_url
        or str(os.environ.get('VIBE_PUBLIC_BASE_URL') or '').rstrip('/'),
        image_signing_secret=base.image_signing_secret
        or str(os.environ.get('JWT_SECRET') or ''),
        image_poll_timeout_seconds=base.image_poll_timeout_seconds,
        image_poll_interval_seconds=base.image_poll_interval_seconds,
        image_poll_initial_wait_seconds=base.image_poll_initial_wait_seconds,
        image_max_retries=base.image_max_retries,
        text_response_retries=base.text_response_retries,
        image_sentinel_max_retries=base.image_sentinel_max_retries,
        image_upstream_order=base.image_upstream_order,
        proxy=normalize_proxy_url(
            data.get('proxy') if 'proxy' in data else base.proxy
        ),
        refresh_account_interval_minutes=_maintenance_interval(
            data,
            _MAINTENANCE_INTERVALS[0],
            base.refresh_account_interval_minutes,
        ),
        abnormal_account_cleanup_interval_minutes=_maintenance_interval(
            data,
            _MAINTENANCE_INTERVALS[1],
            base.abnormal_account_cleanup_interval_minutes,
        ),
    )


def create_runtime(config: CoreConfig) -> BridgeRuntime:
    data_dir = config.data_dir or default_data_dir()
    data_dir.mkdir(parents=True, exist_ok=True)
    backend = str(os.environ.get('STORAGE_BACKEND') or 'json').strip().lower()
    if backend == 'json':
        storage = JSONStorageBackend(data_dir / 'accounts.json')
    else:
        storage = create_storage_backend(data_dir)
    return BridgeRuntime(config, AccountService(storage, config=config))


def get_relay_api_key() -> str:
    """Read the runtime relay key, env override included (never persisted)."""
    return _stored_api_key(stored_settings())


def get_persisted_relay_api_key() -> str:
    """Return only the key stored in the host settings, never the env value.

    Used by the secret-restore path so a UI save with an empty key cannot
    copy an env-provided secret into the settings file.
    """
    api = stored_settings().get('api')
    if isinstance(api, dict):
        return str(api.get('api_key') or '').strip()
    return ''


def public_settings(config: CoreConfig) -> dict[str, Any]:
    api_key = config.api.api_key
    return {
        'enabled': config.enabled,
        'account_route_strategy': config.account_route_strategy,
        'image_account_concurrency': config.image_account_concurrency,
        'default_cooldown_seconds': config.default_cooldown_seconds,
        'data_dir_ready': bool(config.data_dir and config.data_dir.is_dir()),
        'proxy_set': bool(config.proxy),
        'proxy': mask_key(config.proxy),
        'api': {
            'enabled': config.api.enabled,
            'base_url': config.api.base_url,
            'default_model': config.api.default_model,
            'api_key_set': bool(api_key),
            'api_key_masked': mask_key(api_key),
        },
        'route_strategies': sorted(ROUTE_STRATEGIES),
        **{
            key: getattr(config, key)
            for key in (*_MAINTENANCE_INTERVALS, *_REMOVAL_OPTIONS)
        },
    }


def update_settings(body: dict[str, Any]) -> CoreConfig:
    current = stored_settings()
    for key in (
        'enabled',
        'account_route_strategy',
        'image_account_concurrency',
        'default_cooldown_seconds',
        'proxy',
    ):
        if key in body:
            current[key] = body[key]
    for key in _MAINTENANCE_INTERVALS:
        incoming = key if key in body else key.removesuffix('s')
        if incoming in body:
            value = _maintenance_interval({key: body[incoming]}, key, 0)
            if not value:
                raise ValueError(f'{key} must be an integer from 1 to 525600')
            current[key] = value
    for key in _REMOVAL_OPTIONS:
        if key in body:
            if not isinstance(body[key], bool):
                raise ValueError(f'{key} must be a boolean')
            current[key] = body[key]
    if isinstance(body.get('api'), dict):
        api = dict(current.get('api') or {})
        for key in ('enabled', 'base_url', 'default_model'):
            if key in body['api']:
                api[key] = body['api'][key]
        if body['api'].get('api_key'):
            api['api_key'] = str(body['api']['api_key']).strip()
        if body['api'].get('clear_api_key') is True or (
            'api_key' in body['api'] and body['api']['api_key'] is None
        ):
            api.pop('api_key', None)
        current['api'] = api
    config = build_core_config(current)
    if config.account_route_strategy not in ROUTE_STRATEGIES:
        raise ValueError('Unknown route strategy')
    if config.api.base_url:
        config.api.normalized_base_url()
    save_vision_config(extra={CONFIG_SECTION: current})
    return config
