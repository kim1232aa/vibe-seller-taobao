"""Read/write per-store, per-category default category properties.

The publish page marks some category attributes as required. A collected
item may not carry them at all (the source listing never filled them), and
the system must not invent values. Users therefore configure defaults once
per store and category — the same ``默认属性`` idea the reference app uses
— and every later publish in that category reuses them.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
import json

from sqlalchemy import func, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.store_category_props import StoreCategoryProps

PropValue = str | list[str]


def parse_props(raw: str | None) -> dict[str, PropValue]:
    """Keep only string / list-of-string values; drop everything else."""
    try:
        data = json.loads(raw or '{}')
    except (TypeError, ValueError):
        return {}
    if not isinstance(data, Mapping):
        return {}
    out: dict[str, PropValue] = {}
    for key, value in data.items():
        if not isinstance(key, str) or not key.strip():
            continue
        if isinstance(value, str) and value.strip():
            out[key.strip()] = value.strip()
        elif isinstance(value, list):
            texts = [
                item.strip()
                for item in value
                if isinstance(item, str) and item.strip()
            ]
            if texts:
                out[key.strip()] = texts
    return out


def merge_props(
    defaults: Mapping[str, PropValue] | None,
    explicit: Mapping[str, PropValue] | None,
) -> dict[str, PropValue]:
    """Explicit per-publish values win over stored defaults."""
    return {**(defaults or {}), **(explicit or {})}


async def load_store_category_props(
    db: AsyncSession, store_id: str, category_id: str
) -> dict[str, PropValue]:
    if not store_id or not category_id:
        return {}
    row = (
        await db.execute(
            select(StoreCategoryProps).where(
                StoreCategoryProps.store_id == store_id,
                StoreCategoryProps.category_id == category_id,
            )
        )
    ).scalar_one_or_none()
    return parse_props(row.props_json) if row is not None else {}


async def save_store_category_props(
    db: AsyncSession,
    store_id: str,
    category_id: str,
    props: Mapping[str, PropValue | None],
    *,
    merge: bool = False,
) -> dict[str, PropValue]:
    clean: dict[str, PropValue | None] = {
        **parse_props(json.dumps(dict(props), ensure_ascii=False)),
        **{
            key.strip(): None
            for key, value in props.items()
            if merge and key.strip() and value is None
        },
    }
    insert_row = insert(StoreCategoryProps).values(
        store_id=store_id,
        category_id=category_id,
        props_json=json.dumps(clean, ensure_ascii=False),
        updated_at=datetime.now(UTC).isoformat(),
    )
    incoming = insert_row.excluded.props_json
    statement = insert_row.on_conflict_do_update(
        index_elements=['store_id', 'category_id'],
        set_={
            'props_json': func.json_patch(
                StoreCategoryProps.props_json, incoming
            )
            if merge
            else incoming,
            'updated_at': insert_row.excluded.updated_at,
        },
    ).returning(StoreCategoryProps.props_json)
    stored = (await db.execute(statement)).scalar_one()
    await db.commit()
    return parse_props(stored)


__all__ = [
    'PropValue',
    'load_store_category_props',
    'merge_props',
    'parse_props',
    'save_store_category_props',
]
