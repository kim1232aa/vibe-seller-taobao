"""Discover selectable models for one AI profile or gateway."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import httpx

from app.vision_magpie import magpie_is_loopback

_TIMEOUT_S = 10.0
_MAX_MODELS = 2000


def _first(env: Mapping[str, Any], keys: tuple[str, ...]) -> str:
    for key in keys:
        value = env.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ''


def _models_url(base_url: str) -> str:
    base = base_url.rstrip('/')
    if base.endswith('/v1'):
        return f'{base}/models'
    return f'{base}/v1/models'


def extract_gateway_model_entries(payload: Any) -> list[dict[str, Any]]:
    """Parse ``/v1/models`` JSON payload keeping modality & display metadata."""
    if not isinstance(payload, Mapping):
        return []
    rows = payload.get('data')
    if not isinstance(rows, list):
        return []
    entries: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        raw_id = row.get('id') or row.get('name') or row.get('model')
        if not isinstance(raw_id, str) or not raw_id.strip():
            continue
        model_id = raw_id.strip()
        if model_id in seen:
            continue
        seen.add(model_id)
        raw_label = (
            row.get('display_name')
            or row.get('name')
            or row.get('label')
            or model_id
        )
        label = (
            raw_label.strip()
            if isinstance(raw_label, str) and raw_label.strip()
            else model_id
        )
        modalities = row.get('modalities')
        entries.append({
            'id': model_id,
            'label': label,
            'modalities': modalities if isinstance(modalities, Mapping) else None,
            'type': str(row.get('type') or '').strip().lower(),
            'owned_by': str(row.get('owned_by') or '').strip(),
        })
        if len(entries) >= _MAX_MODELS:
            break
    return entries


def _models(payload: Any) -> list[dict[str, str]]:
    return [
        {'id': entry['id'], 'label': entry['label']}
        for entry in extract_gateway_model_entries(payload)
    ]


async def list_profile_models(
    profile: Mapping[str, Any] | None,
    *,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Return ``{models, error}`` for *profile* without exposing secrets."""
    env = (profile or {}).get('env') or {}
    if not isinstance(env, Mapping):
        env = {}
    base_url = _first(
        env, ('OPENAI_BASE_URL', 'ANTHROPIC_BASE_URL', 'KIMI_BASE_URL')
    )
    if not base_url:
        return {'models': [], 'error': 'no_base_url'}
    api_key = _first(
        env,
        (
            'OPENAI_API_KEY',
            'ANTHROPIC_AUTH_TOKEN',
            'ANTHROPIC_API_KEY',
            'KIMI_API_KEY',
        ),
    )
    is_loopback = magpie_is_loopback(base_url)
    if not api_key and not is_loopback:
        return {'models': [], 'error': 'no_api_key'}

    headers = {'Accept': 'application/json'}
    if api_key:
        headers['Authorization'] = f'Bearer {api_key}'
        headers['x-api-key'] = api_key
    if (profile or {}).get('api_format') in ('anthropic', 'auto', None):
        headers['anthropic-version'] = '2023-06-01'

    owns_client = client is None
    active = client or httpx.AsyncClient(
        timeout=_TIMEOUT_S, trust_env=not is_loopback
    )
    try:
        response = await active.get(_models_url(base_url), headers=headers)
    except Exception as exc:  # noqa: BLE001 - surfaced as a UI state
        return {'models': [], 'error': type(exc).__name__}
    finally:
        if owns_client:
            await active.aclose()

    if response.status_code < 200 or response.status_code >= 300:
        return {'models': [], 'error': f'http_{response.status_code}'}
    try:
        payload = response.json()
    except ValueError:
        return {'models': [], 'error': 'invalid_json'}
    models = _models(payload)
    if not models:
        return {'models': [], 'error': 'no_models'}
    return {'models': models, 'error': None}
