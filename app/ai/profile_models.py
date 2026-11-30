"""Discover selectable models for one AI profile.

The Settings picker only had the configured model id and the static
provider catalog. A custom OpenAI/Anthropic-compatible profile (Magpie,
for example) exposes its live model list at ``/v1/models``; this module
reads it server-side so the browser never receives the API key.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import httpx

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


def _models(payload: Any) -> list[dict[str, str]]:
    if not isinstance(payload, Mapping):
        return []
    rows = payload.get('data')
    if not isinstance(rows, list):
        return []
    models: list[dict[str, str]] = []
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
        raw_label = row.get('name') or row.get('label') or model_id
        label = raw_label.strip() if isinstance(raw_label, str) else model_id
        models.append({'id': model_id, 'label': label or model_id})
        if len(models) >= _MAX_MODELS:
            break
    return models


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
    if not api_key:
        return {'models': [], 'error': 'no_api_key'}

    headers = {
        'Accept': 'application/json',
        'Authorization': f'Bearer {api_key}',
        'x-api-key': api_key,
    }
    if (profile or {}).get('api_format') in ('anthropic', 'auto', None):
        headers['anthropic-version'] = '2023-06-01'

    owns_client = client is None
    active = client or httpx.AsyncClient(timeout=_TIMEOUT_S)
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
