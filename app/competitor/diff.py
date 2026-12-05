"""Diff two shop snapshots into 新上架 / 下架 / 改价.

A missing item is only evidence of a下架 when both scans covered the same
ground: if either scan stopped early (page cap, challenge, empty page) the
result carries an explicit coverage warning instead of claiming a delisting.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any

from app.competitor.snapshot import ShopItem, ShopSnapshot

_PRICE_RE = re.compile(r'(\d+(?:\.\d{1,2})?)')


def price_value(text: str | None) -> float | None:
    """Parse a displayed price (``¥1,299.00起``) into a comparable number."""
    if not text:
        return None
    found = _PRICE_RE.search(str(text).replace(',', ''))
    if not found:
        return None
    try:
        return round(float(found.group(1)), 2)
    except ValueError:
        return None


def _item_row(item: ShopItem) -> dict[str, Any]:
    return {
        'item_id': item.item_id,
        'title': item.title,
        'image': item.image,
        'url': item.url,
        'price': item.price,
        'sold_text': item.sold_text,
        'listed_at': item.listed_at,
    }


@dataclass
class SnapshotDiff:
    """The three required change buckets plus coverage caveats."""

    shop_key: str
    base_snapshot_id: str | None
    target_snapshot_id: str
    base_scanned_at: str | None
    target_scanned_at: str
    added: list[dict[str, Any]] = field(default_factory=list)
    removed: list[dict[str, Any]] = field(default_factory=list)
    price_changed: list[dict[str, Any]] = field(default_factory=list)
    sold_changed: list[dict[str, Any]] = field(default_factory=list)
    unchanged_count: int = 0
    warnings: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        """Serialize for the API / UI."""
        return {
            'shop_key': self.shop_key,
            'base_snapshot_id': self.base_snapshot_id,
            'target_snapshot_id': self.target_snapshot_id,
            'base_scanned_at': self.base_scanned_at,
            'target_scanned_at': self.target_scanned_at,
            'added': self.added,
            'removed': self.removed,
            'price_changed': self.price_changed,
            'sold_changed': self.sold_changed,
            'unchanged_count': self.unchanged_count,
            'counts': {
                'added': len(self.added),
                'removed': len(self.removed),
                'price_changed': len(self.price_changed),
                'sold_changed': len(self.sold_changed),
            },
            'warnings': self.warnings,
        }


def diff_snapshots(
    base: ShopSnapshot | None, target: ShopSnapshot
) -> SnapshotDiff:
    """Compare *base* (older) with *target* (newer); no base means all new."""
    out = SnapshotDiff(
        shop_key=target.shop_key,
        base_snapshot_id=base.snapshot_id if base else None,
        target_snapshot_id=target.snapshot_id,
        base_scanned_at=base.scanned_at if base else None,
        target_scanned_at=target.scanned_at,
    )
    new_map = target.item_map()
    if base is None:
        out.added = [_item_row(it) for it in new_map.values()]
        out.warnings.append('这是该店铺第一次扫描，没有可对比的上一次快照')
        return out
    old_map = base.item_map()
    for item_id, item in new_map.items():
        old = old_map.get(item_id)
        if old is None:
            out.added.append(_item_row(item))
            continue
        old_price, new_price = price_value(old.price), price_value(item.price)
        if old_price != new_price:
            out.price_changed.append({
                **_item_row(item),
                'old_price': old.price,
                'new_price': item.price,
                'delta': (
                    round(new_price - old_price, 2)
                    if old_price is not None and new_price is not None
                    else None
                ),
            })
        elif old.sold_text != item.sold_text and (
            old.sold_text or item.sold_text
        ):
            out.sold_changed.append({
                **_item_row(item),
                'old_sold_text': old.sold_text,
                'new_sold_text': item.sold_text,
            })
        else:
            out.unchanged_count += 1
    for item_id, item in old_map.items():
        if item_id not in new_map:
            out.removed.append(_item_row(item))
    if base.truncated or target.truncated:
        out.warnings.append(
            '有一次扫描未读完整店铺（页数上限或中途暂停），'
            '"下架"可能只是这次没扫到，请人工复核'
        )
    if base.pages != target.pages:
        out.warnings.append(
            f'两次扫描页数不同（{base.pages} → {target.pages}），'
            '对比范围可能不一致'
        )
    if base.challenge or target.challenge:
        out.warnings.append('有一次扫描遇到风控拦截，结果不完整')
    return out
