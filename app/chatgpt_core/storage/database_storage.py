from __future__ import annotations

import json
from typing import Any

from ..errors import OptionalDependencyError
from .base import StorageBackend


class DatabaseStorageBackend(StorageBackend):
    def __init__(self, database_url: str) -> None:
        self.database_url = database_url
        try:
            from sqlalchemy import (  # noqa: PLC0415 — optional storage extra
                Column,
                Integer,
                MetaData,
                String,
                Table,
                Text,
                create_engine,
            )
            from sqlalchemy.orm import (  # noqa: PLC0415 — optional extra
                Session,
            )
        except ImportError as exc:
            raise OptionalDependencyError(
                'sqlalchemy',
                'Database storage',
            ) from exc
        self._session_type = Session
        self.engine = create_engine(
            database_url,
            pool_pre_ping=True,
            pool_recycle=3600,
        )
        self.metadata = MetaData()
        self.tables = {
            'accounts': Table(
                'accounts',
                self.metadata,
                Column('id', Integer, primary_key=True, autoincrement=True),
                Column(
                    'access_token',
                    String(2048),
                    unique=True,
                    nullable=False,
                    index=True,
                ),
                Column('data', Text, nullable=False),
            ),
            'auth_keys': Table(
                'auth_keys',
                self.metadata,
                Column('id', Integer, primary_key=True, autoincrement=True),
                Column(
                    'key_id',
                    String(255),
                    unique=True,
                    nullable=False,
                    index=True,
                ),
                Column('data', Text, nullable=False),
            ),
            'gallery_items': Table(
                'gallery_items',
                self.metadata,
                Column('id', Integer, primary_key=True, autoincrement=True),
                Column(
                    'item_id',
                    String(64),
                    unique=True,
                    nullable=False,
                    index=True,
                ),
                Column('data', Text, nullable=False),
            ),
        }
        self.metadata.create_all(self.engine)

    def _load(self, kind: str) -> list[dict[str, Any]]:
        from sqlalchemy import select  # noqa: PLC0415 — optional extra

        table = self.tables[kind]
        with self._session_type(self.engine) as session:
            rows = session.execute(select(table.c.data)).scalars().all()
        result = []
        for raw in rows:
            try:
                item = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if isinstance(item, dict):
                result.append(item)
        return result

    def _save(
        self,
        kind: str,
        items: list[dict[str, Any]],
        source_key: str,
        target_key: str,
    ) -> None:
        from sqlalchemy import (  # noqa: PLC0415 — optional storage extra
            delete,
            insert,
        )

        table = self.tables[kind]
        rows = []
        for item in items:
            if not isinstance(item, dict):
                continue
            key = str(item.get(source_key) or '').strip()
            if key:
                rows.append({
                    target_key: key,
                    'data': json.dumps(item, ensure_ascii=False),
                })
        with self._session_type(self.engine) as session:
            with session.begin():
                session.execute(delete(table))
                if rows:
                    session.execute(insert(table), rows)

    def load_accounts(self) -> list[dict[str, Any]]:
        return self._load('accounts')

    def save_accounts(self, accounts: list[dict[str, Any]]) -> None:
        self._save('accounts', accounts, 'access_token', 'access_token')

    def load_auth_keys(self) -> list[dict[str, Any]]:
        return self._load('auth_keys')

    def save_auth_keys(self, auth_keys: list[dict[str, Any]]) -> None:
        self._save('auth_keys', auth_keys, 'id', 'key_id')

    def load_gallery_items(self) -> list[dict[str, Any]]:
        return self._load('gallery_items')

    def save_gallery_items(self, items: list[dict[str, Any]]) -> None:
        self._save('gallery_items', items, 'id', 'item_id')

    def health_check(self) -> dict[str, Any]:
        from sqlalchemy import (  # noqa: PLC0415 — optional storage extra
            func,
            select,
            text,
        )

        try:
            with self._session_type(self.engine) as session:
                session.execute(text('SELECT 1'))
                counts = {
                    kind: session.execute(
                        select(func.count()).select_from(table)
                    ).scalar_one()
                    for kind, table in self.tables.items()
                }
            return {
                'status': 'healthy',
                'backend': 'database',
                'database_url': self._mask_password(self.database_url),
                'account_count': counts['accounts'],
                'auth_key_count': counts['auth_keys'],
                'gallery_count': counts['gallery_items'],
            }
        except Exception as exc:
            return {
                'status': 'unhealthy',
                'backend': 'database',
                'error': str(exc),
            }

    def get_backend_info(self) -> dict[str, Any]:
        lowered = self.database_url.lower()
        db_type = 'unknown'
        for candidate in ('sqlite', 'postgresql', 'postgres', 'mysql'):
            if candidate in lowered:
                db_type = 'postgresql' if candidate == 'postgres' else candidate
                break
        return {
            'type': 'database',
            'db_type': db_type,
            'description': f'Database storage ({db_type})',
            'database_url': self._mask_password(self.database_url),
        }

    @staticmethod
    def _mask_password(url: str) -> str:
        try:
            protocol, rest = url.split('://', 1)
            if '@' not in rest:
                return url
            credentials, host = rest.rsplit('@', 1)
            if ':' not in credentials:
                return url
            username, _ = credentials.split(':', 1)
            return f'{protocol}://{username}:****@{host}'
        except (ValueError, IndexError):
            return url
