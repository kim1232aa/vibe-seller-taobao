from __future__ import annotations

import json
from pathlib import Path
from threading import RLock
from typing import Any

from .base import StorageBackend


class JSONStorageBackend(StorageBackend):
    def __init__(
        self,
        file_path: Path,
        auth_keys_path: Path | None = None,
        gallery_path: Path | None = None,
    ) -> None:
        self.file_path = Path(file_path)
        self.auth_keys_path = auth_keys_path or file_path.with_name(
            'auth_keys.json'
        )
        self.gallery_path = gallery_path or file_path.with_name('gallery.json')
        self._lock = RLock()
        for path in (self.file_path, self.auth_keys_path, self.gallery_path):
            path.parent.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _load_json_list(file_path: Path) -> list[dict[str, Any]]:
        if not file_path.exists():
            return []
        try:
            data = json.loads(file_path.read_text(encoding='utf-8'))
        except (OSError, json.JSONDecodeError, UnicodeError):
            return []
        return data if isinstance(data, list) else []

    @staticmethod
    def _save_json(file_path: Path, value: object) -> None:
        file_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = file_path.with_suffix(file_path.suffix + '.tmp')
        temporary.write_text(
            json.dumps(value, ensure_ascii=False, indent=2) + '\n',
            encoding='utf-8',
        )
        temporary.replace(file_path)

    def load_accounts(self) -> list[dict[str, Any]]:
        with self._lock:
            return self._load_json_list(self.file_path)

    def save_accounts(self, accounts: list[dict[str, Any]]) -> None:
        with self._lock:
            self._save_json(self.file_path, accounts)

    def load_auth_keys(self) -> list[dict[str, Any]]:
        with self._lock:
            if not self.auth_keys_path.exists():
                return []
            try:
                data = json.loads(
                    self.auth_keys_path.read_text(encoding='utf-8')
                )
            except (OSError, json.JSONDecodeError, UnicodeError):
                return []
            if isinstance(data, dict):
                data = data.get('items')
            return data if isinstance(data, list) else []

    def save_auth_keys(self, auth_keys: list[dict[str, Any]]) -> None:
        with self._lock:
            self._save_json(self.auth_keys_path, {'items': auth_keys})

    def load_gallery_items(self) -> list[dict[str, Any]]:
        with self._lock:
            return self._load_json_list(self.gallery_path)

    def save_gallery_items(self, items: list[dict[str, Any]]) -> None:
        with self._lock:
            self._save_json(self.gallery_path, items)

    def health_check(self) -> dict[str, Any]:
        try:
            if self.file_path.exists():
                self.file_path.read_text(encoding='utf-8')
            return {
                'status': 'healthy',
                'backend': 'json',
                **self.get_backend_info(),
            }
        except OSError as exc:
            return {
                'status': 'unhealthy',
                'backend': 'json',
                'error': str(exc),
            }

    def get_backend_info(self) -> dict[str, Any]:
        return {
            'type': 'json',
            'description': 'Local JSON file storage',
            'file_path': str(self.file_path),
            'file_exists': self.file_path.exists(),
            'auth_keys_file_path': str(self.auth_keys_path),
            'auth_keys_file_exists': self.auth_keys_path.exists(),
            'gallery_file_path': str(self.gallery_path),
            'gallery_file_exists': self.gallery_path.exists(),
        }
