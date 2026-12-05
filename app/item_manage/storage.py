"""Durable previews and one-way execution claims, isolated from app models."""

from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
from typing import Any


class PlanStore:
    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def connection(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.path, timeout=10) as conn:
            conn.execute(
                'CREATE TABLE IF NOT EXISTS item_manage_plans ('
                'id TEXT PRIMARY KEY, store_id TEXT NOT NULL, '
                'owner_id TEXT NOT NULL, state TEXT NOT NULL, '
                'payload TEXT NOT NULL)'
            )
            yield conn

    def save(self, plan: dict[str, Any]) -> None:
        with self.connection() as conn:
            conn.execute(
                'INSERT INTO item_manage_plans VALUES (?, ?, ?, ?, ?) '
                'ON CONFLICT(id) DO UPDATE SET '
                'state=excluded.state, payload=excluded.payload',
                (
                    plan['id'],
                    plan['store_id'],
                    plan['owner_id'],
                    plan['state'],
                    json.dumps(plan, ensure_ascii=False, allow_nan=False),
                ),
            )

    def get(self, store_id: str, owner_id: str, plan_id: str) -> dict | None:
        with self.connection() as conn:
            row = conn.execute(
                'SELECT payload FROM item_manage_plans '
                'WHERE id=? AND store_id=? AND owner_id=?',
                (plan_id, store_id, owner_id),
            ).fetchone()
        return json.loads(row[0]) if row else None

    def claim(self, plan: dict, target: str = 'executing') -> bool:
        value = {**plan, 'state': target}
        with self.connection() as conn:
            result = conn.execute(
                'UPDATE item_manage_plans SET state=?, payload=? '
                'WHERE id=? AND store_id=? AND owner_id=? AND state=?',
                (
                    target,
                    json.dumps(value, ensure_ascii=False),
                    plan['id'],
                    plan['store_id'],
                    plan['owner_id'],
                    'preview',
                ),
            )
            return result.rowcount == 1
