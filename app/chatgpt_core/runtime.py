from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .accounts import AccountService
from .config import CoreConfig
from .errors import BridgeConfigurationError
from .services.image_store import ImageStore
from .storage.factory import create_storage_backend
from .storage.memory import MemoryStorageBackend


@dataclass
class BridgeRuntime:
    config: CoreConfig
    accounts: AccountService
    backend_factory: Callable[[str], Any] | None = None
    relay_factory: Callable[[BridgeRuntime], Any] | None = None
    _image_store: ImageStore | None = field(default=None, init=False)

    @classmethod
    def from_env(cls) -> BridgeRuntime:
        config = CoreConfig.from_env()
        storage = (
            create_storage_backend(config.data_dir)
            if config.data_dir is not None
            else MemoryStorageBackend()
        )
        return cls(config, AccountService(storage, config=config))

    def backend(self, access_token: str) -> Any:
        self.config.require_external()
        if self.backend_factory is not None:
            return self.backend_factory(access_token)
        from .openai_backend_api import (  # noqa: PLC0415 — import cycle
            OpenAIBackendAPI,
        )

        return OpenAIBackendAPI(
            access_token,
            config=self.config,
            accounts=self.accounts,
        )

    def image_store(self) -> ImageStore:
        if self._image_store is None:
            root = self.config.images_dir
            if root is None and self.config.data_dir is not None:
                root = self.config.data_dir / 'images'
            if root is None:
                raise BridgeConfigurationError(
                    'CHATGPT_CORE_IMAGES_DIR is required to persist images'
                )
            self._image_store = ImageStore(
                root,
                base_url=self.config.base_url,
                signing_secret=self.config.image_signing_secret,
            )
        return self._image_store


_default_runtime: BridgeRuntime | None = None


def set_default_runtime(runtime: BridgeRuntime | None) -> None:
    global _default_runtime
    _default_runtime = runtime


def default_runtime() -> BridgeRuntime:
    global _default_runtime
    if _default_runtime is None:
        try:
            from app.chatgpt_core_settings import (  # noqa: PLC0415 — host adapter
                build_core_config,
                create_runtime,
            )
        except ImportError:
            _default_runtime = BridgeRuntime.from_env()
        else:
            _default_runtime = create_runtime(build_core_config())
    return _default_runtime


def resolve_runtime(runtime: BridgeRuntime | None) -> BridgeRuntime:
    """Reuse one runtime so the account pool survives between requests.

    The original ``BridgeRuntime.from_env()`` per call produced a fresh,
    empty account pool for every protocol request, so injected accounts and
    health state were lost between two calls.
    """
    return runtime if runtime is not None else default_runtime()
