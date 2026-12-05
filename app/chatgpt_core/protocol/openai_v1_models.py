from __future__ import annotations

from typing import Any

from ..relay_routing import relay_backend, relay_ready
from ..runtime import BridgeRuntime, resolve_runtime
from ..services.image_model_service import ImageModelService
from ..utils.helper import IMAGE_MODELS

EXTRA_TEXT_MODELS = {
    'gpt-5',
    'gpt-5-mini',
    'gpt-5.1',
    'gpt-5.2',
    'gpt-5.3',
    'gpt-5.3-mini',
    'gpt-5.4',
    'gpt-5.5',
}


def _model_item(model: str, owned_by: str = 'chatgpt') -> dict[str, Any]:
    return {
        'id': model,
        'object': 'model',
        'created': 0,
        'owned_by': owned_by,
        'permission': [],
        'root': model,
        'parent': None,
    }


def _fallback_models() -> dict[str, Any]:
    names = sorted({'auto'} | IMAGE_MODELS | EXTRA_TEXT_MODELS)
    data = [_model_item(model) for model in names]
    seen = {item['id'] for item in data}
    for item in ImageModelService().openai_models():
        if item['id'] not in seen:
            data.append(item)
            seen.add(item['id'])
    return {'object': 'list', 'data': data}


def _merge_models(
    data: list[dict[str, Any]],
    runtime: BridgeRuntime,
) -> dict[str, Any]:
    seen = {
        str(item.get('id') or '')
        for item in data
        if isinstance(item, dict)
    }
    for model in sorted(IMAGE_MODELS | EXTRA_TEXT_MODELS):
        if model not in seen:
            data.append(_model_item(model))
            seen.add(model)
    for item in ImageModelService().openai_models():
        if item['id'] not in seen:
            data.append(item)
            seen.add(item['id'])
    if relay_ready(runtime):
        for model in relay_backend(runtime).list_models():
            if model['id'] and model['id'] not in seen:
                data.append(_model_item(model['id'], 'api-backend'))
                seen.add(model['id'])
    return {'object': 'list', 'data': data}


def list_models(
    *,
    runtime: BridgeRuntime | None = None,
) -> dict[str, Any]:
    active = resolve_runtime(runtime)
    if not active.config.enabled:
        return _fallback_models()
    try:
        with active.backend(active.accounts.get_text_access_token()) as backend:
            result = backend.list_models()
        data = result.get('data')
    except Exception:
        data = None
    if not isinstance(data, list):
        data = list(_fallback_models()['data'])
    return _merge_models(list(data), active)
