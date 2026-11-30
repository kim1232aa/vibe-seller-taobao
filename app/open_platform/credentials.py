"""Credential resolution: env first, then the app settings table.

Secrets never leave this module in the clear: :class:`Credentials`
masks itself in ``repr``, and nothing here logs a value.  The settings
table is read with a caller-supplied session factory so the adapter
stays testable without a database, and it is opened read-only.

Environment names (all optional; a channel is configured only when its
minimum set is present):

==========  ==============================================
taobao      ``VIBE_TOP_APP_KEY``, ``VIBE_TOP_APP_SECRET``,
            ``VIBE_TOP_SESSION``
pdd         ``VIBE_PDD_CLIENT_ID``, ``VIBE_PDD_CLIENT_SECRET``,
            ``VIBE_PDD_ACCESS_TOKEN``
douyin      ``VIBE_DOUYIN_APP_KEY``, ``VIBE_DOUYIN_APP_SECRET``,
            ``VIBE_DOUYIN_ACCESS_TOKEN``
==========  ==============================================

The settings table holds the same names lowercased under an
``open_platform_`` prefix (``open_platform_taobao_app_key``); an
existing row is used only when the environment variable is absent.
"""

from __future__ import annotations

from collections.abc import Mapping
import os
from typing import Any

from sqlalchemy import select

from app.models.app_settings import AppSettings
from app.open_platform.base import Credentials, mask

SETTINGS_PREFIX = 'open_platform_'


class CredentialError(Exception):
    """A required credential is absent; the message names its env var."""


ENV: dict[str, dict[str, str]] = {
    'taobao': {
        'app_key': 'VIBE_TOP_APP_KEY',
        'app_secret': 'VIBE_TOP_APP_SECRET',
        'session': 'VIBE_TOP_SESSION',
    },
    'pdd': {
        'app_key': 'VIBE_PDD_CLIENT_ID',
        'app_secret': 'VIBE_PDD_CLIENT_SECRET',
        'access_token': 'VIBE_PDD_ACCESS_TOKEN',
    },
    'douyin': {
        'app_key': 'VIBE_DOUYIN_APP_KEY',
        'app_secret': 'VIBE_DOUYIN_APP_SECRET',
        'access_token': 'VIBE_DOUYIN_ACCESS_TOKEN',
    },
}

# Fields without which the channel cannot be called at all.
REQUIRED: dict[str, tuple[str, ...]] = {
    'taobao': ('app_key', 'app_secret'),
    'pdd': ('app_key', 'app_secret'),
    'douyin': ('app_key', 'app_secret'),
}

# Fields a *publish* needs on top of the above.
PUBLISH_REQUIRED: dict[str, tuple[str, ...]] = {
    'taobao': ('session',),
    'pdd': ('access_token',),
    'douyin': ('access_token',),
}


def _settings_key(platform: str, field: str) -> str:
    return f'{SETTINGS_PREFIX}{platform}_{field}'


def _missing(platform: str, fields: tuple[str, ...]) -> CredentialError:
    names = '、'.join(ENV[platform][field] for field in fields)
    return CredentialError(
        f'{platform} 渠道缺少凭证：{names}。'
        f'请设置环境变量（或在设置页配置 {platform} 凭证）后重试。'
    )


def from_mapping(
    platform: str,
    values: Mapping[str, Any],
    *,
    require_publish: bool = False,
) -> Credentials:
    """Build credentials from an already-resolved field mapping."""
    fields = REQUIRED[platform]
    if require_publish:
        fields += PUBLISH_REQUIRED[platform]
    missing = tuple(f for f in fields if not _clean(values.get(f)))
    if missing:
        raise _missing(platform, missing)
    extra = {
        key: str(value)
        for key, value in values.items()
        if key not in ('app_key', 'app_secret', 'session', 'access_token')
        and value is not None
    }
    return Credentials(
        app_key=str(values['app_key']),
        app_secret=str(values['app_secret']),
        session=_clean(values.get('session')),
        access_token=_clean(values.get('access_token')),
        extra=extra,
    )


def from_env(platform: str, *, require_publish: bool = False) -> Credentials:
    """Resolve purely from the environment; raises when incomplete."""
    mapping = ENV.get(platform)
    if mapping is None:
        raise CredentialError(f'未知渠道: {platform}')
    values = {field: os.environ.get(name) for field, name in mapping.items()}
    return from_mapping(platform, values, require_publish=require_publish)


async def resolve(
    platform: str,
    session_factory: Any | None = None,
    *,
    require_publish: bool = False,
) -> Credentials:
    """Env first, then the settings table for whatever is still missing."""
    mapping = ENV.get(platform)
    if mapping is None:
        raise CredentialError(f'未知渠道: {platform}')
    values: dict[str, Any] = {
        field: os.environ.get(name) for field, name in mapping.items()
    }
    if session_factory is not None and not all(
        _clean(values.get(field)) for field in mapping
    ):
        stored = await _read_settings(platform, session_factory)
        for field, value in stored.items():
            if not _clean(values.get(field)):
                values[field] = value
    return from_mapping(platform, values, require_publish=require_publish)


async def _read_settings(platform: str, session_factory: Any) -> dict[str, str]:
    """SELECT the channel's rows; never writes, never logs a value."""
    keys = [_settings_key(platform, field) for field in ENV[platform]]
    async with session_factory() as db:
        rows = await db.execute(
            select(AppSettings.key, AppSettings.value).where(
                AppSettings.key.in_(keys)
            )
        )
        found = {key: value for key, value in rows.all()}
    out: dict[str, str] = {}
    for field in ENV[platform]:
        value = found.get(_settings_key(platform, field))
        if value is not None:
            out[field] = value
    return out


def configured(platform: str) -> bool:
    """Whether the environment alone can build usable credentials."""
    mapping = ENV.get(platform)
    if mapping is None:
        return False
    return all(
        _clean(os.environ.get(mapping[field])) for field in REQUIRED[platform]
    )


def masked_summary(platform: str) -> dict[str, str]:
    """A log-safe view: presence and a mask, never a value."""
    mapping = ENV.get(platform)
    if mapping is None:
        return {}
    out: dict[str, str] = {}
    for field, name in mapping.items():
        value = os.environ.get(name)
        out[field] = mask(value) if value else '<unset>'
    return out


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


__all__ = [
    'ENV',
    'PUBLISH_REQUIRED',
    'REQUIRED',
    'CredentialError',
    'configured',
    'from_env',
    'from_mapping',
    'masked_summary',
    'resolve',
]
