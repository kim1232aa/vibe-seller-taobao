from __future__ import annotations

import base64
from datetime import UTC, datetime
import json
from typing import Any

from .account_events import anonymize_token

PLUS_TYPES = {'plus', 'pro', 'prolite', 'team', 'business', 'enterprise'}
BLOCKED_STATUSES = {'禁用', '异常'}
PUBLIC_ACCOUNT_FIELDS = (
    'type',
    'status',
    'email',
    'account_email',
    'user_id',
    'quota',
    'initial_quota',
    'image_quota_unknown',
    'source_type',
    'export_type',
    'limits_progress',
    'default_model_slug',
    'restore_at',
    'needs_refresh',
    'success',
    'fail',
    'last_used_at',
    'proxy_enabled',
    'health_status',
    'health_source',
)


def timestamp(value: object) -> float | None:
    if value in (None, ''):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    try:
        return float(text)
    except ValueError:
        pass
    try:
        parsed = datetime.fromisoformat(text.replace('Z', '+00:00'))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.timestamp()


def decode_jwt_claims(token: str) -> dict[str, Any]:
    value = str(token or '').strip()
    if not value.startswith('eyJ') or value.count('.') < 2:
        return {}
    try:
        part = value.split('.', 2)[1]
        part += '=' * (-len(part) % 4)
        payload = json.loads(base64.urlsafe_b64decode(part).decode('utf-8'))
        return payload if isinstance(payload, dict) else {}
    except (ValueError, UnicodeError, json.JSONDecodeError):
        return {}


def decode_jwt_email(token: str) -> str | None:
    payload = decode_jwt_claims(token)
    profile = payload.get('https://api.openai.com/profile') or {}
    email = profile.get('email') or payload.get('email')
    return str(email).strip() if email else None


def integer(value: object, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def is_jwt_expired(token: str, now: float) -> bool:
    expiration = decode_jwt_claims(token).get('exp')
    if expiration is None:
        return False
    try:
        return float(expiration) <= now
    except (TypeError, ValueError):
        return False


def normalize_account_type(value: object) -> str:
    raw = str(value or '').strip()
    key = raw.lower().replace('-', '_').replace(' ', '_')
    compact = key.replace('_', '')
    aliases = {
        'free': 'free',
        'plus': 'Plus',
        'pro': 'Pro',
        'prolite': 'ProLite',
        'team': 'Team',
        'business': 'Team',
        'enterprise': 'Enterprise',
    }
    return aliases.get(compact) or aliases.get(key) or raw or 'free'


def normalize_account(item: object) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    token = str(
        item.get('access_token') or item.get('accessToken') or ''
    ).strip()
    if not token:
        return None
    normalized = dict(item)
    normalized.pop('accessToken', None)
    normalized['access_token'] = token
    if str(normalized.get('type') or '').lower() == 'codex':
        normalized['export_type'] = 'codex'
        normalized['source_type'] = 'codex'
        normalized.pop('type', None)
    normalized['type'] = normalize_account_type(
        normalized.get('type') or normalized.get('plan_type')
    )
    normalized['status'] = normalized.get('status') or '正常'
    normalized['quota'] = max(0, integer(normalized.get('quota')))
    normalized['initial_quota'] = max(
        integer(normalized.get('initial_quota')),
        normalized['quota'],
    )
    normalized['image_quota_unknown'] = bool(
        normalized.get('image_quota_unknown')
    )
    normalized['source_type'] = str(
        normalized.get('source_type') or 'web'
    ).lower()
    if (
        normalized['source_type'] == 'codex'
        and normalized['quota'] == 0
        and not normalized.get('limits_progress')
        and normalized['status'] not in BLOCKED_STATUSES | {'限流'}
        and not normalized.get('last_used_at')
    ):
        normalized['image_quota_unknown'] = True
    normalized['email'] = (
        normalized.get('email') or decode_jwt_email(token) or None
    )
    normalized['user_id'] = normalized.get('user_id') or None
    limits = normalized.get('limits_progress')
    normalized['limits_progress'] = limits if isinstance(limits, list) else []
    normalized['default_model_slug'] = (
        normalized.get('default_model_slug') or None
    )
    normalized['restore_at'] = normalized.get('restore_at') or None
    if normalized['status'] == '待刷新':
        normalized['needs_refresh'] = True
    elif normalized['status'] == '正常' and (
        normalized['image_quota_unknown'] or normalized['quota'] > 0
    ):
        normalized['needs_refresh'] = False
    else:
        normalized['needs_refresh'] = bool(
            normalized.get('needs_refresh', False)
        )
    normalized['success'] = max(0, integer(normalized.get('success')))
    normalized['fail'] = max(0, integer(normalized.get('fail')))
    normalized['last_used_at'] = normalized.get('last_used_at') or None
    normalized['refresh_token'] = normalized.get('refresh_token') or ''
    normalized['id_token'] = normalized.get('id_token') or ''
    normalized['proxy'] = str(normalized.get('proxy') or '').strip()
    normalized['proxy_enabled'] = bool(
        normalized.get('proxy_enabled', bool(normalized['proxy']))
    )
    return normalized


def status_confidence(account: dict[str, Any], now: float) -> str:
    if account.get('status') == '禁用':
        return 'disabled'
    token = str(account.get('access_token') or '')
    if is_jwt_expired(token, now):
        return 'stale'
    restore_at = timestamp(account.get('restore_at'))
    if account.get('status') == '限流' and (restore_at or 0) > now:
        return 'cooldown'
    if account.get('health_status') in {'alive', 'deactivated'}:
        return 'verified'
    return 'unverified'


__all__ = [
    'BLOCKED_STATUSES',
    'PLUS_TYPES',
    'PUBLIC_ACCOUNT_FIELDS',
    'anonymize_token',
    'decode_jwt_claims',
    'decode_jwt_email',
    'integer',
    'is_jwt_expired',
    'normalize_account',
    'normalize_account_type',
    'status_confidence',
    'timestamp',
]
