from __future__ import annotations

import json
from pathlib import Path
import tempfile
from typing import Any
from urllib.parse import quote

from ..errors import OptionalDependencyError
from .base import StorageBackend


class GitStorageBackend(StorageBackend):
    def __init__(
        self,
        repo_url: str,
        token: str = '',
        branch: str = 'main',
        file_path: str = 'accounts.json',
        auth_keys_file_path: str = 'auth_keys.json',
        gallery_file_path: str = 'gallery.json',
        local_cache_dir: Path | None = None,
    ) -> None:
        try:
            from git import Repo  # noqa: PLC0415 — optional GitPython extra
            from git.exc import (  # noqa: PLC0415 — optional GitPython extra
                GitCommandError,
            )
        except ImportError as exc:
            raise OptionalDependencyError('GitPython', 'Git storage') from exc
        self._repo_type = Repo
        self._git_error = GitCommandError
        self.repo_url = repo_url
        self.token = token
        self.branch = branch
        self.file_path = file_path
        self.auth_keys_file_path = auth_keys_file_path
        self.gallery_file_path = gallery_file_path
        self.local_cache_dir = local_cache_dir or (
            Path(tempfile.gettempdir()) / 'chatgpt_core_git_cache'
        )
        self.local_cache_dir.mkdir(parents=True, exist_ok=True)
        self.auth_repo_url = self._build_auth_url(repo_url, token)

    @staticmethod
    def _build_auth_url(repo_url: str, token: str) -> str:
        if not token:
            return repo_url
        encoded = quote(token, safe='')
        if repo_url.startswith('https://'):
            return repo_url.replace('https://', f'https://{encoded}@', 1)
        return repo_url

    def _clone_or_pull(self):
        repo_path = self.local_cache_dir / 'repo'
        if repo_path.exists() and (repo_path / '.git').exists():
            repo = self._repo_type(repo_path)
            repo.remote('origin').pull(self.branch)
            return repo
        return self._repo_type.clone_from(
            self.auth_repo_url,
            repo_path,
            branch=self.branch,
        )

    @staticmethod
    def _safe_path(root: Path, relative: str) -> Path:
        candidate = (root / relative).resolve()
        candidate.relative_to(root.resolve())
        return candidate

    def _load_json_value(self, file_path: str) -> Any:
        repo = self._clone_or_pull()
        path = self._safe_path(Path(repo.working_dir), file_path)
        if not path.exists():
            return None
        return json.loads(path.read_text(encoding='utf-8'))

    def _load_json_list(self, file_path: str) -> list[dict[str, Any]]:
        value = self._load_json_value(file_path)
        return value if isinstance(value, list) else []

    def _save_json_file(self, file_path: str, value: Any, message: str) -> None:
        repo = self._clone_or_pull()
        path = self._safe_path(Path(repo.working_dir), file_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(value, ensure_ascii=False, indent=2) + '\n',
            encoding='utf-8',
        )
        repo.index.add([file_path])
        if repo.is_dirty():
            repo.index.commit(message)
            repo.remote('origin').push(self.branch)

    def load_accounts(self) -> list[dict[str, Any]]:
        return self._load_json_list(self.file_path)

    def save_accounts(self, accounts: list[dict[str, Any]]) -> None:
        self._save_json_file(self.file_path, accounts, 'Update accounts data')

    def load_auth_keys(self) -> list[dict[str, Any]]:
        value = self._load_json_value(self.auth_keys_file_path)
        if isinstance(value, dict):
            value = value.get('items')
        return value if isinstance(value, list) else []

    def save_auth_keys(self, auth_keys: list[dict[str, Any]]) -> None:
        self._save_json_file(
            self.auth_keys_file_path,
            {'items': auth_keys},
            'Update auth keys data',
        )

    def load_gallery_items(self) -> list[dict[str, Any]]:
        return self._load_json_list(self.gallery_file_path)

    def save_gallery_items(self, items: list[dict[str, Any]]) -> None:
        self._save_json_file(
            self.gallery_file_path,
            items,
            'Update gallery items',
        )

    def health_check(self) -> dict[str, Any]:
        try:
            repo = self._clone_or_pull()
            return {
                'status': 'healthy',
                'backend': 'git',
                **self.get_backend_info(),
                'last_commit': repo.head.commit.hexsha[:8],
            }
        except Exception as exc:
            return {
                'status': 'unhealthy',
                'backend': 'git',
                'error': str(exc),
            }

    def get_backend_info(self) -> dict[str, Any]:
        return {
            'type': 'git',
            'description': 'Git repository storage',
            'repo_url': self._mask_token(self.repo_url),
            'branch': self.branch,
            'file_path': self.file_path,
            'auth_keys_file_path': self.auth_keys_file_path,
            'gallery_file_path': self.gallery_file_path,
        }

    @staticmethod
    def _mask_token(url: str) -> str:
        if '@' not in url or '://' not in url:
            return url
        protocol, rest = url.split('://', 1)
        _, host = rest.rsplit('@', 1)
        return f'{protocol}://****@{host}'
