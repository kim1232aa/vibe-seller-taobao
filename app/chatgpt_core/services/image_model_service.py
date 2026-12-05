from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
from threading import RLock
from typing import Any

DEFAULT_IMAGE_MODELS = [
    {
        'id': 'gpt-image-2',
        'display_name': 'GPT Image 2',
        'provider': 'chatgpt',
        'owned_by': 'chatgpt',
        'status': 'available',
        'enabled': True,
        'capabilities': ['text2image', 'image2image', 'multi_reference'],
        'sizes': ['auto', '1k', '2k', '4k'],
        'default_output_size': '1k',
        'max_n': 20,
        'supports_stream': True,
        'supports_multi_image': True,
    },
    {
        'id': 'codex-gpt-image-2',
        'display_name': 'Codex GPT Image 2',
        'provider': 'codex',
        'owned_by': 'chatgpt',
        'status': 'available',
        'enabled': False,
        'capabilities': ['text2image', 'image2image', 'multi_reference'],
        'sizes': ['auto', '1k', '2k', '4k'],
        'default_output_size': '1k',
        'max_n': 20,
        'supports_stream': True,
        'supports_multi_image': True,
    },
]


class ImageModelService:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path
        self._lock = RLock()

    def _overrides(self) -> list[dict[str, Any]]:
        if self.path is None or not self.path.exists():
            return []
        try:
            raw = json.loads(self.path.read_text(encoding='utf-8'))
        except (OSError, json.JSONDecodeError, UnicodeError):
            return []
        if isinstance(raw, dict):
            raw = raw.get('models')
        if not isinstance(raw, list):
            return []
        return [dict(item) for item in raw if isinstance(item, dict)]

    def list_models(
        self,
        *,
        include_disabled: bool = False,
        capability: str = '',
    ) -> list[dict[str, Any]]:
        with self._lock:
            by_id = {
                str(item['id']): deepcopy(item)
                for item in DEFAULT_IMAGE_MODELS
            }
            for override in self._overrides():
                model_id = str(override.get('id') or '').strip()
                if model_id:
                    current = by_id.get(model_id, {'id': model_id})
                    current.update(override)
                    by_id[model_id] = current
        models = list(by_id.values())
        if not include_disabled:
            models = [item for item in models if item.get('enabled')]
        if capability:
            models = [
                item for item in models
                if capability in set(item.get('capabilities') or [])
            ]
        return sorted(
            models,
            key=lambda item: (
                not bool(item.get('enabled')),
                str(item.get('provider') or ''),
                str(item.get('id') or ''),
            ),
        )

    def get_model(self, model_id: str) -> dict[str, Any] | None:
        return next(
            (
                item for item in self.list_models(include_disabled=True)
                if item.get('id') == model_id
            ),
            None,
        )

    def openai_models(self) -> list[dict[str, Any]]:
        return [
            {
                'id': item['id'],
                'object': 'model',
                'created': 0,
                'owned_by': item.get('owned_by') or 'chatgpt',
                'permission': [],
                'root': item['id'],
                'parent': None,
            }
            for item in self.list_models()
        ]
