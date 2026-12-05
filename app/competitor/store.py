"""Local JSON storage for watched competitor shops and their snapshots.

Snapshots are plain files under ``<VIBE_HOME>/data/competitor/`` so a scan is
fully local and inspectable; nothing here writes to Taobao. Every file write is
atomic (tmp + replace) and runs off the event loop.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import re
from typing import Any
import uuid

from app.competitor.shop_url import ShopRef
from app.competitor.snapshot import ShopSnapshot, now_iso

_SAFE_KEY_RE = re.compile(r'[^A-Za-z0-9._-]+')


def default_root() -> Path:
    """Return ``<VIBE_HOME>/data/competitor`` (created lazily on first write)."""
    from app.config import DATA_DIR  # noqa: PLC0415

    return DATA_DIR / 'competitor'


def safe_key(key: str) -> str:
    """Filesystem-safe form of a shop key (no separators, no ``.``/``..``)."""
    cleaned = _SAFE_KEY_RE.sub('-', str(key or '')).strip('-.')
    return cleaned[:80] or 'shop'


@dataclass
class ShopRecord:
    """One watched competitor shop, including its durable human pause."""

    key: str
    shop_id: str | None = None
    host: str = ''
    entry_url: str = ''
    platform: str = 'taobao'
    label: str = ''
    raw_input: str = ''
    template_used: bool = False
    created_at: str = field(default_factory=now_iso)
    last_scan_at: str | None = None
    paused: bool = False
    pause_reason: str | None = None

    def as_dict(self) -> dict[str, Any]:
        """Serialize for storage / API responses."""
        return {
            'key': self.key,
            'shop_id': self.shop_id,
            'host': self.host,
            'entry_url': self.entry_url,
            'platform': self.platform,
            'label': self.label,
            'raw_input': self.raw_input,
            'template_used': self.template_used,
            'created_at': self.created_at,
            'last_scan_at': self.last_scan_at,
            'paused': self.paused,
            'pause_reason': self.pause_reason,
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> ShopRecord:
        """Rebuild from storage, tolerating missing keys."""
        return cls(
            key=str(raw.get('key') or ''),
            shop_id=raw.get('shop_id'),
            host=str(raw.get('host') or ''),
            entry_url=str(raw.get('entry_url') or ''),
            platform=str(raw.get('platform') or 'taobao'),
            label=str(raw.get('label') or ''),
            raw_input=str(raw.get('raw_input') or ''),
            template_used=bool(raw.get('template_used')),
            created_at=str(raw.get('created_at') or now_iso()),
            last_scan_at=raw.get('last_scan_at'),
            paused=bool(raw.get('paused')),
            pause_reason=raw.get('pause_reason'),
        )

    @classmethod
    def from_ref(cls, ref: ShopRef, *, label: str = '') -> ShopRecord:
        """Create a record from a parsed shop reference."""
        return cls(
            key=ref.key,
            shop_id=ref.shop_id,
            host=ref.host,
            entry_url=ref.entry_url,
            platform=ref.platform,
            label=label or ref.host or ref.key,
            raw_input=ref.raw_input,
            template_used=ref.template_used,
        )


def _read_json(path: Path, default: Any) -> Any:
    try:
        with path.open('r', encoding='utf-8') as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return default


def _write_json_atomic(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f'.{path.name}.{uuid.uuid4().hex[:8]}.tmp')
    with tmp.open('w', encoding='utf-8') as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


class SnapshotStore:
    """Async facade over the local shop registry and snapshot files."""

    def __init__(self, root: Path | None = None) -> None:
        self.root = Path(root) if root is not None else default_root()

    @property
    def shops_path(self) -> Path:
        """Path of the shop registry file."""
        return self.root / 'shops.json'

    def snapshot_dir(self, shop_key: str) -> Path:
        """Directory holding one shop's snapshot files."""
        return self.root / 'snapshots' / safe_key(shop_key)

    async def list_shops(self) -> list[ShopRecord]:
        """Return every watched shop, newest first."""
        raw = await asyncio.to_thread(_read_json, self.shops_path, [])
        rows = raw if isinstance(raw, list) else []
        records = [
            ShopRecord.from_dict(r) for r in rows if isinstance(r, Mapping)
        ]
        return sorted(records, key=lambda r: r.created_at, reverse=True)

    async def get_shop(self, shop_key: str) -> ShopRecord | None:
        """Return one watched shop by key."""
        for record in await self.list_shops():
            if record.key == shop_key:
                return record
        return None

    async def save_shop(self, record: ShopRecord) -> ShopRecord:
        """Insert or refresh a shop, preserving its pause state."""
        records = await self.list_shops()
        existing = next((r for r in records if r.key == record.key), None)
        if existing is not None:
            record.created_at = existing.created_at
            record.last_scan_at = existing.last_scan_at
            record.paused = existing.paused
            record.pause_reason = existing.pause_reason
        records = [r for r in records if r.key != record.key]
        records.append(record)
        await asyncio.to_thread(
            _write_json_atomic,
            self.shops_path,
            [r.as_dict() for r in records],
        )
        return record

    async def _update_shop(
        self, shop_key: str, **changes: Any
    ) -> ShopRecord | None:
        record = await self.get_shop(shop_key)
        if record is None:
            return None
        for key, value in changes.items():
            setattr(record, key, value)
        records = [
            r for r in await self.list_shops() if r.key != shop_key
        ]
        records.append(record)
        await asyncio.to_thread(
            _write_json_atomic,
            self.shops_path,
            [r.as_dict() for r in records],
        )
        return record

    async def set_pause(self, shop_key: str, reason: str) -> ShopRecord | None:
        """Persist a human pause so it survives a server restart."""
        return await self._update_shop(
            shop_key, paused=True, pause_reason=reason
        )

    async def clear_pause(self, shop_key: str) -> ShopRecord | None:
        """Human confirmed the browser is clean: lift the durable pause."""
        return await self._update_shop(
            shop_key, paused=False, pause_reason=None
        )

    async def touch_scan(self, shop_key: str, scanned_at: str) -> None:
        """Record the wall-clock time of the last successful scan."""
        await self._update_shop(shop_key, last_scan_at=scanned_at)

    async def save_snapshot(self, snapshot: ShopSnapshot) -> ShopSnapshot:
        """Write one snapshot file; the id is sortable by scan time."""
        if not snapshot.snapshot_id:
            stamp = datetime.now(UTC).strftime('%Y%m%dT%H%M%S')
            snapshot.snapshot_id = f'{stamp}-{uuid.uuid4().hex[:6]}'
        path = self.snapshot_dir(snapshot.shop_key) / (
            f'{safe_key(snapshot.snapshot_id)}.json'
        )
        await asyncio.to_thread(
            _write_json_atomic, path, snapshot.as_dict()
        )
        return snapshot

    async def list_snapshots(self, shop_key: str) -> list[dict[str, Any]]:
        """Return snapshot summaries (no item rows), newest first."""
        directory = self.snapshot_dir(shop_key)
        paths = await asyncio.to_thread(
            lambda: sorted(directory.glob('*.json'), reverse=True)
            if directory.is_dir()
            else []
        )
        out: list[dict[str, Any]] = []
        for path in paths:
            raw = await asyncio.to_thread(_read_json, path, {})
            if not isinstance(raw, Mapping):
                continue
            items = raw.get('items')
            out.append({
                'snapshot_id': str(raw.get('snapshot_id') or path.stem),
                'scanned_at': str(raw.get('scanned_at') or ''),
                'pages': int(raw.get('pages') or 0),
                'item_count': len(items) if isinstance(items, list) else 0,
                'source': str(raw.get('source') or 'dom'),
                'truncated': bool(raw.get('truncated')),
                'challenge': raw.get('challenge'),
                'notes': raw.get('notes') or [],
            })
        return sorted(out, key=lambda r: r['scanned_at'], reverse=True)

    async def get_snapshot(
        self, shop_key: str, snapshot_id: str
    ) -> ShopSnapshot | None:
        """Load one full snapshot by id."""
        path = self.snapshot_dir(shop_key) / f'{safe_key(snapshot_id)}.json'
        raw = await asyncio.to_thread(_read_json, path, None)
        if not isinstance(raw, Mapping):
            return None
        return ShopSnapshot.from_dict(raw)

    async def latest_snapshot(
        self, shop_key: str, *, exclude: str | None = None
    ) -> ShopSnapshot | None:
        """Return the newest snapshot, optionally skipping one id."""
        for row in await self.list_snapshots(shop_key):
            if row['snapshot_id'] == exclude:
                continue
            found = await self.get_snapshot(shop_key, row['snapshot_id'])
            if found is not None:
                return found
        return None
