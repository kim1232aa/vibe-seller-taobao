from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class StorageBackend(ABC):
    @abstractmethod
    def load_accounts(self) -> list[dict[str, Any]]:
        raise NotImplementedError

    @abstractmethod
    def save_accounts(self, accounts: list[dict[str, Any]]) -> None:
        raise NotImplementedError

    @abstractmethod
    def load_auth_keys(self) -> list[dict[str, Any]]:
        raise NotImplementedError

    @abstractmethod
    def save_auth_keys(self, auth_keys: list[dict[str, Any]]) -> None:
        raise NotImplementedError

    @abstractmethod
    def load_gallery_items(self) -> list[dict[str, Any]]:
        raise NotImplementedError

    @abstractmethod
    def save_gallery_items(self, items: list[dict[str, Any]]) -> None:
        raise NotImplementedError

    @abstractmethod
    def health_check(self) -> dict[str, Any]:
        raise NotImplementedError

    @abstractmethod
    def get_backend_info(self) -> dict[str, Any]:
        raise NotImplementedError
