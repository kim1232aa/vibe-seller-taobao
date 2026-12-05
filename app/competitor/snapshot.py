"""Local snapshot structures for one read-only competitor shop scan."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any


def now_iso() -> str:
    """UTC ISO timestamp used for every snapshot / shop record."""
    return datetime.now(UTC).isoformat()


@dataclass
class ShopItem:
    """One listed item as the shop page publicly shows it.

    ``sold_text`` keeps the displayed wording (``月销 200+`` / ``1.2万人付款``)
    because Taobao rounds it; ``sold`` is only set when a number is explicit.
    ``listed_at`` stays empty when the page does not expose an上架时间 — it is
    never invented.
    """

    item_id: str
    title: str | None = None
    price: str | None = None
    sold_text: str | None = None
    sold: int | None = None
    image: str | None = None
    url: str | None = None
    listed_at: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        """Serialize for storage / API responses."""
        return {
            'item_id': self.item_id,
            'title': self.title,
            'price': self.price,
            'sold_text': self.sold_text,
            'sold': self.sold,
            'image': self.image,
            'url': self.url,
            'listed_at': self.listed_at,
            'extra': dict(self.extra),
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> ShopItem:
        """Rebuild from storage, tolerating missing keys."""
        extra = raw.get('extra')
        sold = raw.get('sold')
        return cls(
            item_id=str(raw.get('item_id') or ''),
            title=_text(raw.get('title')),
            price=_text(raw.get('price')),
            sold_text=_text(raw.get('sold_text')),
            sold=int(sold) if isinstance(sold, int) else None,
            image=_text(raw.get('image')),
            url=_text(raw.get('url')),
            listed_at=_text(raw.get('listed_at')),
            extra=dict(extra) if isinstance(extra, Mapping) else {},
        )


def _text(value: Any) -> str | None:
    if isinstance(value, bool) or value is None:
        return None
    text = str(value).strip()
    return text or None


@dataclass
class ShopSnapshot:
    """Everything one scan of one shop produced, stored as a local JSON file."""

    shop_key: str
    snapshot_id: str
    scanned_at: str
    entry_url: str = ''
    shop_id: str | None = None
    pages: int = 0
    source: str = 'dom'
    items: list[ShopItem] = field(default_factory=list)
    challenge: dict[str, Any] | None = None
    truncated: bool = False
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        """Serialize for storage / API responses."""
        return {
            'shop_key': self.shop_key,
            'snapshot_id': self.snapshot_id,
            'scanned_at': self.scanned_at,
            'entry_url': self.entry_url,
            'shop_id': self.shop_id,
            'pages': self.pages,
            'source': self.source,
            'items': [it.as_dict() for it in self.items],
            'challenge': self.challenge,
            'truncated': self.truncated,
            'notes': list(self.notes),
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> ShopSnapshot:
        """Rebuild from storage, tolerating missing keys."""
        rows = raw.get('items')
        challenge = raw.get('challenge')
        notes = raw.get('notes')
        return cls(
            shop_key=str(raw.get('shop_key') or ''),
            snapshot_id=str(raw.get('snapshot_id') or ''),
            scanned_at=str(raw.get('scanned_at') or ''),
            entry_url=str(raw.get('entry_url') or ''),
            shop_id=_text(raw.get('shop_id')),
            pages=int(raw.get('pages') or 0),
            source=str(raw.get('source') or 'dom'),
            items=[
                ShopItem.from_dict(r)
                for r in rows
                if isinstance(r, Mapping) and r.get('item_id')
            ] if isinstance(rows, list) else [],
            challenge=dict(challenge) if isinstance(challenge, Mapping) else None,
            truncated=bool(raw.get('truncated')),
            notes=[str(n) for n in notes] if isinstance(notes, list) else [],
        )

    def item_map(self) -> dict[str, ShopItem]:
        """Index items by id, keeping the first occurrence of a duplicate."""
        out: dict[str, ShopItem] = {}
        for item in self.items:
            out.setdefault(item.item_id, item)
        return out
