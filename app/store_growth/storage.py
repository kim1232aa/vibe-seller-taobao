"""SQLite persistence for store-growth plans, drafts, comments, and feedback.

Isolated from ``app.database`` / ORM models so importing ``app.store_growth``
never introduces startup import cycles. Every database operation is synchronous
and must be invoked via ``asyncio.to_thread`` from async callers.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import sqlite3
from typing import Any

from app import config as app_config
from app.store_growth.errors import StoreGrowthError

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_ALLOWED_STATES = ('draft', 'reviewed', 'approved', 'preview')


def now_iso() -> str:
    """Return an ISO-8601 UTC timestamp string."""
    return datetime.now(UTC).isoformat()


def get_growth_root() -> Path:
    """Return ``<VIBE_HOME>/store_growth``, outside the git repository."""
    override = os.environ.get('VIBE_STORE_GROWTH_DIR', '').strip()
    if override:
        root = Path(override)
    else:
        home = os.environ.get('VIBE_HOME', '').strip()
        base = Path(home) if home else Path(app_config.VIBE_SELLER_DIR)
        root = base / 'store_growth'
    resolved = root.resolve()
    repo = _REPO_ROOT.resolve()
    if resolved == repo or resolved.is_relative_to(repo):
        raise StoreGrowthError(
            'invalid_storage_path',
            '店铺增长数据目录必须位于仓库外',
            status_code=500,
        )
    return root


class GrowthStore:
    """Thread-safe SQLite repository for store-growth workflows."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)

    @contextmanager
    def connection(self):
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.db_path, timeout=10) as conn:
            conn.execute(
                'CREATE TABLE IF NOT EXISTS growth_records ('
                'namespace TEXT NOT NULL, '
                'id TEXT NOT NULL, '
                'store_id TEXT NOT NULL, '
                'owner_id TEXT NOT NULL, '
                'state TEXT NOT NULL, '
                'updated_at TEXT NOT NULL, '
                'payload TEXT NOT NULL, '
                'PRIMARY KEY (namespace, id))'
            )
            conn.execute(
                'CREATE INDEX IF NOT EXISTS idx_growth_scope '
                'ON growth_records (namespace, store_id, owner_id, updated_at)'
            )
            yield conn

    def save(
        self,
        namespace: str,
        record: dict[str, Any],
        *,
        owner_id: str | None = None,
    ) -> dict[str, Any]:
        payload = dict(record)
        updated_at = str(payload.get('updated_at') or now_iso())
        payload['updated_at'] = updated_at
        effective_owner = (
            owner_id if owner_id is not None else str(payload.get('owner_id', ''))
        )
        with self.connection() as conn:
            conn.execute(
                'INSERT INTO growth_records '
                '(namespace, id, store_id, owner_id, state, updated_at, payload) '
                'VALUES (?, ?, ?, ?, ?, ?, ?) '
                'ON CONFLICT(namespace, id) DO UPDATE SET '
                'state=excluded.state, updated_at=excluded.updated_at, '
                'payload=excluded.payload',
                (
                    namespace,
                    str(payload['id']),
                    str(payload['store_id']),
                    effective_owner,
                    str(payload.get('state', '')),
                    updated_at,
                    json.dumps(payload, ensure_ascii=False, allow_nan=False),
                ),
            )
        return payload

    def get(
        self,
        namespace: str,
        store_id: str,
        record_id: str,
        *,
        owner_id: str | None = None,
    ) -> dict[str, Any] | None:
        with self.connection() as conn:
            if owner_id is None:
                row = conn.execute(
                    'SELECT payload FROM growth_records '
                    'WHERE namespace=? AND store_id=? AND id=?',
                    (namespace, store_id, record_id),
                ).fetchone()
            else:
                row = conn.execute(
                    'SELECT payload FROM growth_records '
                    'WHERE namespace=? AND store_id=? AND owner_id=? AND id=?',
                    (namespace, store_id, owner_id, record_id),
                ).fetchone()
        return json.loads(row[0]) if row else None

    def list_records(
        self,
        namespace: str,
        store_id: str,
        *,
        owner_id: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        with self.connection() as conn:
            if owner_id is None:
                rows = conn.execute(
                    'SELECT payload FROM growth_records '
                    'WHERE namespace=? AND store_id=? '
                    'ORDER BY updated_at DESC LIMIT ?',
                    (namespace, store_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    'SELECT payload FROM growth_records '
                    'WHERE namespace=? AND store_id=? AND owner_id=? '
                    'ORDER BY updated_at DESC LIMIT ?',
                    (namespace, store_id, owner_id, limit),
                ).fetchall()
        return [json.loads(r[0]) for r in rows]

    def claim(
        self,
        namespace: str,
        record: dict[str, Any],
        *,
        expected_states: tuple[str, ...] = _DEFAULT_ALLOWED_STATES,
        target_state: str = 'executing',
        owner_id: str | None = None,
    ) -> bool:
        """Atomically transition a record once before a live write."""
        if not expected_states:
            return False
        updated_at = now_iso()
        next_payload = {
            **record,
            'state': target_state,
            'updated_at': updated_at,
        }
        placeholders = ','.join('?' for _ in expected_states)
        effective_owner = (
            owner_id
            if owner_id is not None
            else str(record.get('owner_id', ''))
        )
        with self.connection() as conn:
            result = conn.execute(
                f'UPDATE growth_records SET state=?, updated_at=?, payload=? '
                f'WHERE namespace=? AND id=? AND store_id=? AND owner_id=? '
                f'AND state IN ({placeholders})',
                (
                    target_state,
                    updated_at,
                    json.dumps(next_payload, ensure_ascii=False, allow_nan=False),
                    namespace,
                    str(record['id']),
                    str(record['store_id']),
                    effective_owner,
                    *expected_states,
                ),
            )
            return result.rowcount == 1
