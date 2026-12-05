from __future__ import annotations

from copy import deepcopy
from threading import RLock
from typing import Any

from .base import StorageBackend


class MemoryStorageBackend(StorageBackend):
    def __init__(self) -> None:
        self._accounts: list[dict[str, Any]] = []
        self._auth_keys: list[dict[str, Any]] = []
        self._gallery_items: list[dict[str, Any]] = []
        self._lock = RLock()

    def load_accounts(self) -> list[dict[str, Any]]:
        with self._lock:
            return deepcopy(self._accounts)

    def save_accounts(self, accounts: list[dict[str, Any]]) -> None:
        with self._lock:
            self._accounts = deepcopy(accounts)

    def load_auth_keys(self) -> list[dict[str, Any]]:
        with self._lock:
            return deepcopy(self._auth_keys)

    def save_auth_keys(self, auth_keys: list[dict[str, Any]]) -> None:
        with self._lock:
            self._auth_keys = deepcopy(auth_keys)

    def load_gallery_items(self) -> list[dict[str, Any]]:
        with self._lock:
            return deepcopy(self._gallery_items)

    def save_gallery_items(self, items: list[dict[str, Any]]) -> None:
        with self._lock:
            self._gallery_items = deepcopy(items)

    def health_check(self) -> dict[str, Any]:
        return {
            'status': 'healthy',
            'backend': 'memory',
            'account_count': len(self._accounts),
            'auth_key_count': len(self._auth_keys),
            'gallery_count': len(self._gallery_items),
        }

    def get_backend_info(self) -> dict[str, Any]:
        return {
            'type': 'memory',
            'description': 'In-memory runtime storage',
        }
