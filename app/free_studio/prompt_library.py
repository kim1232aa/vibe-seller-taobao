from __future__ import annotations

import json
from pathlib import Path
from threading import RLock
import uuid

from app.free_studio import FreeStudioError
from app.free_studio.capabilities import BUILTIN_PROMPT_TEMPLATES
from app.free_studio.storage_utils import (
    atomic_write_json,
    now_iso,
    sanitize_id,
)


class PromptLibrary:
    _lock = RLock()

    def __init__(self, root: Path) -> None:
        self.path = root / 'prompts.json'

    def _load(self) -> dict[str, dict]:
        try:
            data = json.loads(self.path.read_text(encoding='utf-8'))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:
            raise FreeStudioError(
                'prompt_library_unreadable',
                '无法读取提示词库，请检查本地文件',
                status_code=500,
            ) from exc
        if not isinstance(data, dict) or not isinstance(
            data.get('prompts'), dict
        ):
            raise FreeStudioError(
                'prompt_library_unreadable',
                '提示词库文件格式无效',
                status_code=500,
            )
        return data['prompts']

    def _save(self, prompts: dict[str, dict]) -> None:
        atomic_write_json(self.path, {'version': 1, 'prompts': prompts})

    @staticmethod
    def _builtin(prompt_id: str) -> dict | None:
        return next(
            (
                {**row, 'source': 'builtin'}
                for row in BUILTIN_PROMPT_TEMPLATES
                if row['id'] == prompt_id
            ),
            None,
        )

    def list_sync(self) -> list[dict]:
        with self._lock:
            rows = list(self._load().values())
        rows.sort(key=lambda r: (r['updated_at'], r['id']), reverse=True)
        return [
            {**row, 'source': 'builtin'} for row in BUILTIN_PROMPT_TEMPLATES
        ] + [{**row, 'source': 'user'} for row in rows]

    def get_sync(self, prompt_id: str) -> dict:
        ident = sanitize_id(prompt_id, '提示词 ID')
        builtin = self._builtin(ident)
        if builtin is not None:
            return builtin
        with self._lock:
            row = self._load().get(ident)
        if row is None:
            raise FreeStudioError(
                'prompt_not_found',
                '提示词不存在或已删除',
                status_code=404,
            )
        return {**row, 'source': 'user'}

    def save_sync(self, body: dict, prompt_id: str | None = None) -> dict:
        ident = sanitize_id(prompt_id, '提示词 ID') if prompt_id else None
        if ident and self._builtin(ident) is not None:
            raise FreeStudioError(
                'builtin_prompt_readonly',
                '内置提示词只读',
                status_code=403,
            )
        with self._lock:
            rows = self._load()
            if ident is not None and ident not in rows:
                raise FreeStudioError(
                    'prompt_not_found',
                    '提示词不存在或已删除',
                    status_code=404,
                )
            now = now_iso()
            ident = ident or f'prompt_{uuid.uuid4().hex}'
            row = {
                'id': ident,
                'title': body['title'],
                'category': body.get('category', ''),
                'prompt': body['prompt'],
                'created_at': rows.get(ident, {}).get('created_at', now),
                'updated_at': now,
            }
            rows[ident] = row
            self._save(rows)
        return {**row, 'source': 'user'}

    def delete_sync(self, prompt_id: str) -> None:
        ident = sanitize_id(prompt_id, '提示词 ID')
        if self._builtin(ident) is not None:
            raise FreeStudioError(
                'builtin_prompt_readonly',
                '内置提示词只读',
                status_code=403,
            )
        with self._lock:
            rows = self._load()
            if ident not in rows:
                raise FreeStudioError(
                    'prompt_not_found',
                    '提示词不存在或已删除',
                    status_code=404,
                )
            del rows[ident]
            self._save(rows)
