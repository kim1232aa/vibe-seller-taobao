"""Async SQLAlchemy repository for collected items and publish records."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
import json
from typing import Any

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.collect_publish import CollectedItem, PublishRecord
from app.models.store import Store
from app.taobao_publish.submit_endpoints import diagnostic_body
from app.text_utils import sanitize_json


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _safe_json_loads(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return default


def _safe_json_dumps(value: Any) -> str:
    return json.dumps(sanitize_json(value), ensure_ascii=False)


def _str_or_none(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _response_diagnostic(body: str | None) -> str | None:
    return diagnostic_body(body, {})[:4000] if body is not None else None


def _as_list(value: Any) -> list[Any]:
    return list(value) if isinstance(value, (list, tuple)) else []


def _is_empty_value(value: Any) -> bool:
    """True for None/empty string/empty list/empty dict; 0 and False are kept."""
    return value is None or value == '' or value == [] or value == {}


def _merge_detail(old: Any, new: Any) -> Any:
    """Field-level merge: empty new values never clobber existing ones.

    Non-empty new values win; nested dicts merge recursively so a partial
    re-collect (e.g. ``desc.images=[]``) keeps previously collected fields.
    """
    if _is_empty_value(new):
        return old
    if isinstance(new, Mapping) and isinstance(old, Mapping):
        merged = dict(old)
        for key, value in new.items():
            merged[key] = (
                _merge_detail(old[key], value) if key in old else value
            )
        return merged
    return new


def _partial_gallery(old: list, new: list) -> list:
    if not old or all(entry in new for entry in old):
        return list(new)
    merged = list(old)
    position = len(merged)
    for entry in reversed(new):
        if entry in merged:
            position = merged.index(entry)
        else:
            merged.insert(position, entry)
    return merged


def _merge_collection(old: Mapping, new: Mapping) -> dict:
    merged = _merge_detail(old, new)
    provenance = new.get('image_list_sources') or {}
    for key in ('images', 'images_3_4'):
        if isinstance(new.get(key), list):
            merged[key] = (
                list(new[key])
                if key in provenance
                else _partial_gallery(old.get(key) or [], new[key])
            )
    old_desc, new_desc = old.get('desc') or {}, new.get('desc') or {}
    if (
        isinstance(old_desc, Mapping)
        and isinstance(new_desc, Mapping)
        and isinstance(new_desc.get('images'), list)
    ):
        complete = (
            new_desc.get('image_list_source')
            or new_desc.get('source') == 'pc_desc_url'
            and new_desc.get('html')
        )
        merged['desc']['images'] = (
            list(new_desc['images'])
            if complete
            else _partial_gallery(
                old_desc.get('images') or [], new_desc['images']
            )
        )
        if complete and not new_desc.get('html') and old_desc.get('html'):
            merged['desc']['html_image_list_changed'] = True
        if new_desc.get('html') and complete:
            merged['desc'].pop('html_image_list_changed', None)
    for alias, canonical in [
        ('mainImage', 'images'),
        ('threeToFourImage', 'images_3_4'),
    ]:
        if (
            alias in old
            and alias not in new
            and canonical in old
            and old[alias] == old[canonical]
        ):
            merged[alias] = merged[canonical]
    if (
        'description' in old
        and 'description' not in new
        and isinstance(old_desc, Mapping)
        and old['description'] == old_desc.get('images')
        and isinstance(merged.get('desc'), Mapping)
    ):
        merged['description'] = merged['desc']['images']
    if (
        new.get('outer_id_source') == 'property'
        and old.get('outer_id')
        and old.get('outer_id_source') != 'property'
    ):
        merged['outer_id'] = old['outer_id']
        merged['outer_id_source'] = (
            old.get('outer_id_source') or 'previous_record'
        )
    return merged


async def upsert_collected_item(
    db: AsyncSession,
    *,
    platform: str,
    item_id: str,
    source_url: str,
    canonical_url: str,
    detail: Mapping[str, Any],
    collect_store_id: str | None = None,
    collect_store_name: str | None = None,
) -> CollectedItem:
    """Insert or refresh a persisted collected item without losing fields."""
    clean_detail = sanitize_json(dict(detail))
    now = _now_iso()

    # Acquire the SQLite writer before reading the previous snapshot, including
    # the first-collect race where a different worker inserts this item first.
    await db.execute(
        insert(CollectedItem)
        .values(
            platform=platform,
            item_id=item_id,
            collect_count=0,
        )
        .on_conflict_do_nothing(index_elements=['platform', 'item_id'])
    )
    existing = (
        await db.scalars(
            select(CollectedItem)
            .where(
                CollectedItem.platform == platform,
                CollectedItem.item_id == item_id,
            )
            .execution_options(populate_existing=True)
        )
    ).one()
    old_detail = _safe_json_loads(existing.detail_json, {})
    if existing.collect_count and isinstance(old_detail, Mapping):
        clean_detail = _merge_collection(old_detail, clean_detail)

    images = _as_list(clean_detail.get('images'))
    images_3_4 = _as_list(clean_detail.get('images_3_4'))
    skus = _as_list(clean_detail.get('skus'))

    fields = {
        'source_url': source_url or canonical_url,
        'canonical_url': canonical_url or source_url,
        'collect_store_id': collect_store_id,
        'collect_store_name': collect_store_name,
        'title': str(clean_detail.get('title') or ''),
        'price': _str_or_none(clean_detail.get('price')),
        'origin_price': _str_or_none(clean_detail.get('origin_price')),
        'category_id': _str_or_none(clean_detail.get('category_id')),
        'shop_name': _str_or_none(clean_detail.get('shop_name')),
        'seller_nick': _str_or_none(clean_detail.get('seller_nick')),
        'images_json': _safe_json_dumps(images),
        'images_3_4_json': _safe_json_dumps(images_3_4),
        'sku_count': len(skus),
        'raw_source': _str_or_none(clean_detail.get('source')),
        'detail_json': _safe_json_dumps(clean_detail),
        'collected_at': now,
        'updated_at': now,
    }
    if not collect_store_id:
        fields['collect_store_id'] = existing.collect_store_id
    if not collect_store_name and (
        not collect_store_id or existing.collect_store_id == collect_store_id
    ):
        fields['collect_store_name'] = existing.collect_store_name

    for key, value in fields.items():
        setattr(existing, key, value)
    existing.collect_count = int(existing.collect_count or 0) + 1
    await db.commit()
    await db.refresh(existing)
    return existing


async def get_collected_item(
    db: AsyncSession, record_id: str
) -> CollectedItem | None:
    """Return one collected record by primary key."""
    return await db.get(CollectedItem, record_id)


async def find_collected_item_by_source(
    db: AsyncSession,
    *,
    platform: str | None = None,
    item_id: str | None = None,
    url: str | None = None,
) -> CollectedItem | None:
    """Find a collected record by (platform, item_id) or source/canonical URL."""
    if item_id:
        stmt = select(CollectedItem).where(CollectedItem.item_id == item_id)
        if platform:
            stmt = stmt.where(CollectedItem.platform == platform)
        row = (
            await db.execute(
                stmt.order_by(CollectedItem.collected_at.desc()).limit(1)
            )
        ).scalar_one_or_none()
        if row is not None:
            return row
    if url:
        clean_url = url.strip()
        row = (
            await db.execute(
                select(CollectedItem)
                .where(
                    or_(
                        CollectedItem.canonical_url == clean_url,
                        CollectedItem.source_url == clean_url,
                    )
                )
                .order_by(CollectedItem.collected_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if row is not None:
            return row
    return None


async def list_collected_items(
    db: AsyncSession,
    *,
    q: str | None = None,
    platform: str | None = None,
    store_id: str | None = None,
    published_store_id: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[CollectedItem], int]:
    """List persisted collected items newest first with total count."""
    filters = []
    if platform:
        filters.append(CollectedItem.platform == platform.strip().lower())
    if store_id:
        filters.append(CollectedItem.collect_store_id == store_id.strip())
    if published_store_id:
        pub_subq = (
            select(PublishRecord.collected_item_id)
            .where(
                PublishRecord.store_id == published_store_id.strip(),
                PublishRecord.status.in_(('published', 'warehoused')),
            )
            .scalar_subquery()
        )
        filters.append(CollectedItem.id.in_(pub_subq))
    if q and q.strip():
        needle = f'%{q.strip()}%'
        filters.append(
            or_(
                CollectedItem.item_id.ilike(needle),
                CollectedItem.title.ilike(needle),
                CollectedItem.source_url.ilike(needle),
                CollectedItem.canonical_url.ilike(needle),
                CollectedItem.shop_name.ilike(needle),
            )
        )

    count_stmt = select(func.count(CollectedItem.id))
    list_stmt = select(CollectedItem)
    for cond in filters:
        count_stmt = count_stmt.where(cond)
        list_stmt = list_stmt.where(cond)

    total = int((await db.execute(count_stmt)).scalar() or 0)
    rows = list(
        (
            await db.execute(
                list_stmt
                .order_by(CollectedItem.collected_at.desc())
                .limit(limit)
                .offset(offset)
            )
        ).scalars()
    )
    return rows, total


async def create_publish_record(
    db: AsyncSession,
    *,
    collected_item: CollectedItem,
    store_id: str,
    store_name: str,
    target_platform: str,
    endpoint_mode: str,
    status: str,
    payload: Mapping[str, Any],
    filter_result: Mapping[str, Any] | None = None,
    fix_log: Any | None = None,
    target_item_id: str | None = None,
    gate_code: str | None = None,
    error: str | None = None,
    response_status: int | None = None,
    response_body: str | None = None,
) -> PublishRecord:
    """Create a per-store publish log row tied to a collected item."""
    now = _now_iso()
    row = PublishRecord(
        collected_item_id=collected_item.id,
        store_id=store_id,
        store_name=store_name,
        source_platform=collected_item.platform,
        source_item_id=collected_item.item_id,
        source_url=collected_item.source_url,
        canonical_url=collected_item.canonical_url,
        target_platform=target_platform,
        endpoint_mode=endpoint_mode,
        target_item_id=_str_or_none(target_item_id),
        status=status,
        payload_json=_safe_json_dumps(dict(payload)),
        filter_result_json=(
            _safe_json_dumps(dict(filter_result))
            if filter_result is not None
            else None
        ),
        fix_log_json=(
            _safe_json_dumps(fix_log) if fix_log is not None else None
        ),
        gate_code=_str_or_none(gate_code),
        error=_str_or_none(error),
        response_status=response_status,
        response_body=_response_diagnostic(response_body),
        published_at=now if status == 'published' else None,
        created_at=now,
        updated_at=now,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


def _unconfirmed_creation():
    previous_unknown = and_(
        PublishRecord.status == 'failed',
        PublishRecord.target_item_id.is_(None),
        or_(
            PublishRecord.error.startswith('提交未返回新商品 ID'),
            PublishRecord.error.startswith('提交响应不可读，结果未知'),
            and_(
                PublishRecord.response_status == 0,
                PublishRecord.error.startswith('提交请求异常：'),
                ~PublishRecord.error.contains(
                    'Publish page changed before submit'
                ),
            ),
        ),
    )
    return and_(
        PublishRecord.endpoint_mode != 'warehouse_copy',
        or_(PublishRecord.status == 'awaiting_verification', previous_unknown),
    )


async def existing_publish_record(
    db: AsyncSession,
    item: CollectedItem,
    store_id: str,
    target_platform: str,
) -> PublishRecord | None:
    return await db.scalar(
        select(PublishRecord)
        .where(
            PublishRecord.source_platform == item.platform,
            PublishRecord.source_item_id == item.item_id,
            PublishRecord.store_id == store_id,
            PublishRecord.target_platform == target_platform,
            or_(
                PublishRecord.status.in_((
                    'item_created',
                    'needs_desc_backfill',
                    'published',
                ))
                & PublishRecord.target_item_id.is_not(None),
                _unconfirmed_creation(),
            ),
        )
        .order_by(PublishRecord.created_at.desc())
        .limit(1)
    )


async def resolve_publish_receipt(
    db: AsyncSession,
    record_id: str,
    target_item_id: str | None,
    *,
    created: bool,
    needs_backfill: bool = True,
) -> PublishRecord | None:
    if created and not target_item_id:
        return None
    now = _now_iso()
    status = 'confirmed_not_created'
    note = '用户已核查目标店铺，确认该次提交未建品'
    if created:
        status = 'needs_desc_backfill' if needs_backfill else 'published'
        note = '店主已在目标店铺核实新商品 ID'
    result = await db.scalars(
        update(PublishRecord)
        .where(
            PublishRecord.id == record_id,
            PublishRecord.target_item_id == target_item_id,
            _unconfirmed_creation(),
        )
        .values(
            status=status,
            error=note,
            updated_at=now,
            **({'published_at': now} if status == 'published' else {}),
        )
        .returning(PublishRecord)
    )
    row = result.one_or_none()
    await db.commit()
    return row


async def complete_publish_record(
    db: AsyncSession,
    row: PublishRecord,
    *,
    status: str,
    fix_log: Any,
    gate_code: str | None,
    error: str | None,
    response_status: int | None = None,
    response_body: str | None = None,
    target_item_id: str | None = None,
    payload: Mapping[str, Any] | None = None,
) -> PublishRecord:
    now = _now_iso()
    row.status = status
    if target_item_id is not None:
        row.target_item_id = target_item_id
    if payload is not None:
        row.payload_json = _safe_json_dumps(dict(payload))
    row.fix_log_json = _safe_json_dumps(fix_log)
    row.gate_code = gate_code
    row.error = error
    if response_status is not None or response_body is not None:
        row.response_status = response_status
        row.response_body = _response_diagnostic(response_body)
    row.updated_at = now
    row.published_at = now if status == 'published' else None
    await db.commit()
    await db.refresh(row)
    return row


async def list_publish_records(
    db: AsyncSession,
    *,
    collected_item_id: str | None = None,
    store_id: str | None = None,
    source_url: str | None = None,
    source_item_id: str | None = None,
    source_platform: str | None = None,
    status: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[PublishRecord]:
    """List publish records filtered by record, store, or source link."""
    stmt = select(PublishRecord)
    if collected_item_id:
        stmt = stmt.where(PublishRecord.collected_item_id == collected_item_id)
    if store_id:
        stmt = stmt.where(PublishRecord.store_id == store_id)
    if source_item_id:
        stmt = stmt.where(PublishRecord.source_item_id == source_item_id)
    if source_platform:
        stmt = stmt.where(PublishRecord.source_platform == source_platform)
    if source_url:
        clean = source_url.strip()
        stmt = stmt.where(
            or_(
                PublishRecord.canonical_url == clean,
                PublishRecord.source_url == clean,
            )
        )
    if status:
        stmt = stmt.where(PublishRecord.status == status)
    return list(
        (
            await db.execute(
                stmt
                .order_by(PublishRecord.created_at.desc())
                .limit(limit)
                .offset(offset)
            )
        ).scalars()
    )


def _rank_status(status: str) -> int:
    order = {
        'published': 7,
        'warehoused': 6,
        'item_created': 5,
        'needs_desc_backfill': 4,
        'awaiting_verification': 3,
        'submitting': 3,
        'gate_required': 2,
        'prepared': 1,
        'draft': 1,
        'filtered': 0,
        'precheck_failed': 0,
        'failed': 0,
    }
    return order.get(status, 0)


async def published_stores_by_collected_ids(
    db: AsyncSession,
    collected_items: Iterable[CollectedItem],
) -> dict[str, list[dict[str, Any]]]:
    """Return per-store publish status summaries for each collected item.

    Matches by ``collected_item_id`` AND by ``(source_platform,
    source_item_id)`` so records survive link variants or re-collections.
    Each store appears at most once per item, prioritizing ``published``
    and latest attempt.
    """
    items = list(collected_items)
    if not items:
        return {}
    item_ids = [it.id for it in items]
    src_item_ids = list({it.item_id for it in items})
    rows = (
        await db.execute(
            select(
                PublishRecord.id,
                PublishRecord.collected_item_id,
                PublishRecord.store_id,
                PublishRecord.store_name,
                PublishRecord.source_platform,
                PublishRecord.source_item_id,
                PublishRecord.target_platform,
                PublishRecord.target_item_id,
                PublishRecord.status,
                PublishRecord.gate_code,
                PublishRecord.error,
                PublishRecord.published_at,
                PublishRecord.updated_at,
            )
            .where(
                or_(
                    PublishRecord.collected_item_id.in_(item_ids),
                    PublishRecord.source_item_id.in_(src_item_ids),
                )
            )
            .order_by(PublishRecord.created_at.desc())
            .limit(2000)
        )
    ).all()
    store_ids = {r.store_id for r in rows}
    store_names: dict[str, str] = {}
    if store_ids:
        store_rows = (
            await db.execute(
                select(Store.id, Store.name).where(Store.id.in_(store_ids))
            )
        ).all()
        store_names = {sid: name for sid, name in store_rows}

    by_key: dict[tuple[str, str], dict[str, Any]] = defaultdict(dict)
    by_cid: dict[str, dict[str, Any]] = defaultdict(dict)
    for row in rows:
        for bucket in (
            by_cid[row.collected_item_id],
            by_key[(row.source_platform, row.source_item_id)],
        ):
            prev = bucket.get(row.store_id)
            if prev is None or (
                _rank_status(row.status),
                row.updated_at,
            ) > (_rank_status(prev.status), prev.updated_at):
                bucket[row.store_id] = row

    result: dict[str, list[dict[str, Any]]] = {}
    for item in items:
        merged: dict[str, Any] = {}
        for store_id, rec in by_key.get(
            (item.platform, item.item_id), {}
        ).items():
            merged[store_id] = rec
        for store_id, rec in by_cid.get(item.id, {}).items():
            prev = merged.get(store_id)
            if prev is None or (
                _rank_status(rec.status),
                rec.updated_at,
            ) > (_rank_status(prev.status), prev.updated_at):
                merged[store_id] = rec
        summaries = [
            {
                'record_id': rec.id,
                'store_id': rec.store_id,
                'store_name': store_names.get(rec.store_id) or rec.store_name,
                'status': rec.status,
                'target_platform': rec.target_platform,
                'target_item_id': rec.target_item_id,
                'gate_code': rec.gate_code,
                'error': rec.error,
                'published_at': rec.published_at,
                'updated_at': rec.updated_at,
            }
            for rec in sorted(
                merged.values(),
                key=lambda r: (
                    _rank_status(r.status),
                    r.published_at or r.updated_at or '',
                ),
                reverse=True,
            )
        ]
        result[item.id] = summaries
    return result


def serialize_collected_summary(
    item: CollectedItem,
    published_stores: list[dict[str, Any]],
) -> dict[str, Any]:
    """Serialize one CollectedItem for list view (keeps summary + store list)."""
    images = _safe_json_loads(item.images_json, [])
    images_3_4 = _safe_json_loads(item.images_3_4_json, [])
    return {
        'id': item.id,
        'platform': item.platform,
        'item_id': item.item_id,
        'source_url': item.source_url,
        'canonical_url': item.canonical_url,
        'collect_store_id': item.collect_store_id,
        'collect_store_name': item.collect_store_name,
        'title': item.title,
        'price': item.price,
        'origin_price': item.origin_price,
        'category_id': item.category_id,
        'shop_name': item.shop_name,
        'seller_nick': item.seller_nick,
        'images': images,
        'images_3_4': images_3_4,
        'sku_count': item.sku_count,
        'raw_source': item.raw_source,
        'collect_count': item.collect_count,
        'collected_at': item.collected_at,
        'updated_at': item.updated_at,
        'published_stores': published_stores,
    }


def serialize_collected_detail(
    item: CollectedItem,
    published_stores: list[dict[str, Any]],
    publish_records: list[PublishRecord] | None = None,
) -> dict[str, Any]:
    """Serialize full un-simplified CollectedItem + store publish history."""
    out = serialize_collected_summary(item, published_stores)
    out['detail'] = _safe_json_loads(item.detail_json, {})
    if publish_records is not None:
        out['publish_records'] = [
            serialize_publish_record(rec) for rec in publish_records
        ]
    return out


def serialize_publish_record(rec: PublishRecord) -> dict[str, Any]:
    """Serialize one PublishRecord with full payload, filters, and fixes."""
    return {
        'id': rec.id,
        'collected_item_id': rec.collected_item_id,
        'store_id': rec.store_id,
        'store_name': rec.store_name,
        'source_platform': rec.source_platform,
        'source_item_id': rec.source_item_id,
        'source_url': rec.source_url,
        'canonical_url': rec.canonical_url,
        'target_platform': rec.target_platform,
        'endpoint_mode': rec.endpoint_mode,
        'target_item_id': rec.target_item_id,
        'status': rec.status,
        'payload': _safe_json_loads(rec.payload_json, {}),
        'filter_result': _safe_json_loads(rec.filter_result_json, None),
        'fix_log': _safe_json_loads(rec.fix_log_json, None),
        'gate_code': rec.gate_code,
        'error': rec.error,
        'response_status': rec.response_status,
        'response_body': rec.response_body,
        'published_at': rec.published_at,
        'created_at': rec.created_at,
        'updated_at': rec.updated_at,
    }
