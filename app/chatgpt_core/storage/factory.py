from __future__ import annotations

from collections.abc import Mapping
import os
from pathlib import Path

from .base import StorageBackend
from .json_storage import JSONStorageBackend


def create_storage_backend(
    data_dir: Path,
    *,
    environ: Mapping[str, str] | None = None,
) -> StorageBackend:
    env = os.environ if environ is None else environ
    backend_type = str(env.get('STORAGE_BACKEND') or 'json').lower().strip()
    if backend_type == 'json':
        return JSONStorageBackend(
            data_dir / 'accounts.json',
            data_dir / 'auth_keys.json',
            data_dir / 'gallery.json',
        )
    if backend_type in {
        'sqlite',
        'postgres',
        'postgresql',
        'mysql',
        'database',
    }:
        from .database_storage import (  # noqa: PLC0415 — optional backend
            DatabaseStorageBackend,
        )

        database_url = str(env.get('DATABASE_URL') or '').strip()
        if not database_url:
            database_url = f'sqlite:///{data_dir / "accounts.db"}'
        return DatabaseStorageBackend(database_url)
    if backend_type == 'git':
        from .git_storage import (  # noqa: PLC0415 — optional GitPython extra
            GitStorageBackend,
        )

        repo_url = str(env.get('GIT_REPO_URL') or '').strip()
        if not repo_url:
            raise ValueError('GIT_REPO_URL is required for git storage')
        return GitStorageBackend(
            repo_url=repo_url,
            token=str(env.get('GIT_TOKEN') or ''),
            branch=str(env.get('GIT_BRANCH') or 'main'),
            file_path=str(env.get('GIT_FILE_PATH') or 'accounts.json'),
            auth_keys_file_path=str(
                env.get('GIT_AUTH_KEYS_FILE_PATH') or 'auth_keys.json'
            ),
            gallery_file_path=str(
                env.get('GIT_GALLERY_FILE_PATH') or 'gallery.json'
            ),
            local_cache_dir=data_dir / 'git_cache',
        )
    raise ValueError(f'Unknown storage backend: {backend_type}')
