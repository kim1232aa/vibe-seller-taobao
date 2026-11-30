"""One durable warehouse creation attempt per shop and source listing."""

from datetime import UTC, datetime
import json
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import func, select, update
from sqlalchemy.orm import selectinload as _orm_placeholder
from sqlalchemy.dialects.sqlite import insert

from app.models.collect_publish import PublishRecord


MODE = 'warehouse_copy'


async def get(db, pk):
    return (await db.execute(select(PublishRecord).where(PublishRecord.id == pk).execution_options(populate_existing=True))).scalar_one_or_none()


def key(record, store):
    return str(uuid5(NAMESPACE_URL, f'warehouse:{store.id}:{record.platform}:{record.item_id}'))


async def prepare(db, record, store, payload):
    now = datetime.now(UTC).isoformat()
    pk = key(record, store)
    values = dict(
        id=pk, collected_item_id=record.id, store_id=store.id, store_name=store.name,
        source_platform=record.platform, source_item_id=record.item_id,
        source_url=record.source_url, canonical_url=record.canonical_url,
        target_platform='taobao', endpoint_mode=MODE, status='prepared',
        payload_json=json.dumps(payload, ensure_ascii=False), created_at=now,
        updated_at=now,
    )
    stmt = insert(PublishRecord).values(**values)
    await db.execute(stmt.on_conflict_do_update(
        index_elements=['id'], set_={
            'payload_json': stmt.excluded.payload_json, 'updated_at': now,
            'status': 'prepared', 'error': None,
        }, where=PublishRecord.status.in_(('prepared', 'precheck_failed')),
    ))
    await db.commit()
    return await get(db, pk)


async def claim(db, pk, snapshot):
    result = await db.execute(update(PublishRecord).where(
        PublishRecord.id == pk, PublishRecord.endpoint_mode == MODE,
        PublishRecord.status == 'prepared',
        func.json_extract(PublishRecord.payload_json, '$.snapshot') == snapshot,
    ).values(status='submitting', updated_at=datetime.now(UTC).isoformat())
    .execution_options(synchronize_session=False))
    await db.commit()
    return result.rowcount == 1


async def finish(db, pk, status, message='', item_id=None, *, audit=None, manual=False):
    if status not in ('precheck_failed', 'awaiting_verification', 'warehoused'):
        raise ValueError('Unexpected warehouse outcome')
    now = datetime.now(UTC).isoformat()
    values = {'status': status, 'error': message or None, 'updated_at': now}
    if item_id:
        values['target_item_id'] = item_id
    if audit:
        values['fix_log_json'] = json.dumps(audit, ensure_ascii=False)
    if status == 'warehoused':
        if not item_id:
            raise ValueError('Confirmed warehouse entry must have a target ID')
        values['published_at'] = now
    allowed = ('submitting', 'awaiting_verification')
    if status == 'precheck_failed':
        if manual:
            values.update(target_item_id=None, published_at=None)
        else:
            allowed = ('submitting',)
    result = await db.execute(update(PublishRecord).where(
        PublishRecord.id == pk, PublishRecord.endpoint_mode == MODE,
        PublishRecord.status.in_(allowed),
    ).values(**values).execution_options(synchronize_session=False))
    await db.commit()
    if manual and result.rowcount != 1:
        return None
    return await get(db, pk)
