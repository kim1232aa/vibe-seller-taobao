"""Unit tests for collected_items and publish_records persistence."""

from __future__ import annotations

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app import models  # noqa: F401
from app.collect_publish_repo import (
    complete_publish_record,
    create_publish_record,
    find_collected_item_by_source,
    get_collected_item,
    list_collected_items,
    list_publish_records,
    published_stores_by_collected_ids,
    serialize_collected_detail,
    serialize_collected_summary,
    serialize_publish_record,
    upsert_collected_item,
)
from app.database import _ensure_added_columns  # noqa: PLC2701
from app.models.base import Base
from app.models.store import Store

pytestmark = pytest.mark.unit


@pytest_asyncio.fixture
async def db():
    engine = create_async_engine('sqlite+aiosqlite:///:memory:')
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_maker = async_sessionmaker(
        engine, class_=AsyncSession, expire_on_commit=False
    )
    async with session_maker() as session:
        yield session
    await engine.dispose()


def _sample_detail(item_id: str = '100000000001') -> dict:
    return {
        'item_id': item_id,
        'platform': 'taobao',
        'title': '测试儿童纯棉内裤',
        'price': '36.9',
        'origin_price': '39.9',
        'category_id': '50010850',
        'shop_name': '测试母婴店',
        'seller_nick': 'seller_a',
        'images': ['https://img.alicdn.com/a.jpg'],
        'images_3_4': ['https://img.alicdn.com/a_34.jpg'],
        'skus': [
            {
                'skuId': '101',
                'propPath': '1627207:28320',
                'price': '36.9',
                'quantity': 100,
                'logistics_time': '预计后天送达',
            }
        ],
        'sku_props': [
            {
                'pid': '1627207',
                'name': '颜色分类',
                'hasImage': 'true',
                'values': [{'vid': '28320', 'name': '白色', 'image': ''}],
            }
        ],
        'source': 'ice_ssr',
    }


@pytest.mark.asyncio
async def test_upsert_list_and_publish_store_provenance(db: AsyncSession):
    store1 = Store(id='store-1', name='店铺甲', platforms='["taobao"]')
    store2 = Store(id='store-2', name='店铺乙', platforms='["taobao"]')
    db.add_all([store1, store2])
    await db.commit()

    item = await upsert_collected_item(
        db,
        platform='taobao',
        item_id='100000000001',
        source_url='https://item.taobao.com/item.htm?id=100000000001&ft=t',
        canonical_url='https://item.taobao.com/item.htm?id=100000000001',
        detail=_sample_detail(),
        collect_store_id='store-1',
        collect_store_name='店铺甲',
    )
    assert item.collect_count == 1
    assert item.sku_count == 1

    # Re-collecting increments collect_count and refreshes detail without dupes.
    item2 = await upsert_collected_item(
        db,
        platform='taobao',
        item_id='100000000001',
        source_url='https://item.taobao.com/item.htm?id=100000000001',
        canonical_url='https://item.taobao.com/item.htm?id=100000000001',
        detail={**_sample_detail(), 'price': '33.9'},
        collect_store_id='store-1',
        collect_store_name='店铺甲',
    )
    assert item2.id == item.id
    assert item2.collect_count == 2
    assert item2.price == '33.9'

    await create_publish_record(
        db,
        collected_item=item2,
        store_id='store-1',
        store_name='店铺甲',
        target_platform='taobao',
        endpoint_mode='v2',
        status='failed',
        payload={'id': '100000000001_taobao'},
        error='slider required',
    )
    await create_publish_record(
        db,
        collected_item=item2,
        store_id='store-2',
        store_name='店铺乙',
        target_platform='taobao',
        endpoint_mode='v2',
        status='published',
        payload={'id': '100000000001_taobao'},
        target_item_id='999888777',
    )

    items, total = await list_collected_items(db, q='儿童')
    assert total == 1
    assert len(items) == 1

    stores_map = await published_stores_by_collected_ids(db, items)
    stores = stores_map[item.id]
    assert len(stores) == 2
    # Published store sorts ahead of failed store.
    assert stores[0]['store_id'] == 'store-2'
    assert stores[0]['store_name'] == '店铺乙'
    assert stores[0]['status'] == 'published'
    assert stores[0]['target_item_id'] == '999888777'
    assert stores[1]['store_id'] == 'store-1'
    assert stores[1]['status'] == 'failed'

    found = await find_collected_item_by_source(
        db,
        platform='taobao',
        item_id='100000000001',
        url='https://item.taobao.com/item.htm?id=100000000001',
    )
    assert found is not None
    assert found.id == item.id

    pub_s2, pub_s2_total = await list_collected_items(
        db, published_store_id='store-2'
    )
    assert pub_s2_total == 1
    assert pub_s2[0].id == item.id
    pub_s1, pub_s1_total = await list_collected_items(
        db, published_store_id='store-1'
    )
    assert pub_s1_total == 0
    assert pub_s1 == []

    by_url_recs = await list_publish_records(
        db, source_url='https://item.taobao.com/item.htm?id=100000000001'
    )
    assert len(by_url_recs) == 2

    fetched = await get_collected_item(db, item.id)
    records = await list_publish_records(db, collected_item_id=item.id)
    summary = serialize_collected_summary(fetched, stores)
    full = serialize_collected_detail(fetched, stores, records)
    assert summary['sku_count'] == 1
    assert full['detail']['skus'][0]['logistics_time'] == '预计后天送达'
    assert len(full['publish_records']) == 2


@pytest.mark.asyncio
async def test_publish_response_columns_upgrade_without_losing_legacy_row():
    engine = create_async_engine('sqlite+aiosqlite:///:memory:')
    try:
        async with engine.begin() as conn:
            await conn.exec_driver_sql(
                'CREATE TABLE schedules (id TEXT PRIMARY KEY)'
            )
            await conn.exec_driver_sql(
                'CREATE TABLE publish_records (id TEXT PRIMARY KEY)'
            )
            await conn.exec_driver_sql(
                "INSERT INTO publish_records (id) VALUES ('acme-legacy')"
            )
            await conn.run_sync(_ensure_added_columns)
            await conn.run_sync(_ensure_added_columns)
            rows = await conn.exec_driver_sql(
                'SELECT id, response_status, response_body FROM publish_records'
            )
            assert rows.one() == ('acme-legacy', None, None)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_publish_response_diagnostics_roundtrip_and_update(db):
    db.add(Store(id='acme-store', name='acme'))
    await db.commit()
    item = await upsert_collected_item(
        db,
        platform='taobao',
        item_id='100000000001',
        source_url='https://example.com/item',
        canonical_url='https://example.com/item',
        detail={'title': 'acme'},
    )
    row = await create_publish_record(
        db,
        collected_item=item,
        store_id='acme-store',
        store_name='acme',
        target_platform='taobao',
        endpoint_mode='v2',
        status='item_created',
        payload={},
        target_item_id='100000000002',
        response_status=201,
        response_body='{"cookie2":"example-cookie","message":"created"}',
    )
    initial = serialize_publish_record(row)
    assert initial['response_status'] == 201
    assert 'created' in initial['response_body']
    assert 'example-cookie' not in initial['response_body']

    completed = await complete_publish_record(
        db,
        row,
        status='needs_desc_backfill',
        fix_log=[],
        gate_code=None,
        error='acme',
        response_status=422,
        response_body='{"tokenValue":"example-token","message":"edit failed"}',
    )
    assert completed.id == row.id
    (stored,) = await list_publish_records(db, collected_item_id=item.id)
    result = serialize_publish_record(stored)
    assert result['response_status'] == 422
    assert 'edit failed' in result['response_body']
    assert 'example-token' not in result['response_body']
    assert result['target_item_id'] == '100000000002'

    await complete_publish_record(
        db,
        row,
        status='needs_desc_backfill',
        fix_log=[],
        gate_code=None,
        error='acme',
    )
    assert row.response_status == result['response_status']
    assert row.response_body == result['response_body']


@pytest.mark.asyncio
async def test_warehoused_status_outranks_draft_and_matches_published_store_filter(db):
    item = await upsert_collected_item(
        db,
        platform='taobao',
        item_id='100000000001',
        source_url='https://item.taobao.com/item.htm?id=100000000001',
        canonical_url='https://item.taobao.com/item.htm?id=100000000001',
        detail=_sample_detail(),
        collect_store_id='store-1',
        collect_store_name='示例店铺',
    )
    await create_publish_record(
        db,
        collected_item=item,
        store_id='store-1',
        store_name='示例店铺',
        target_platform='taobao',
        endpoint_mode='v2',
        status='draft',
        payload={'id': '100000000001_taobao'},
    )
    await create_publish_record(
        db,
        collected_item=item,
        store_id='store-1',
        store_name='示例店铺',
        target_platform='taobao',
        endpoint_mode='warehouse_copy',
        status='warehoused',
        payload={'id': '100000000001_taobao'},
        target_item_id='100000000002',
    )
    stores = (await published_stores_by_collected_ids(db, [item]))[item.id]
    assert len(stores) == 1
    assert stores[0]['status'] == 'warehoused'
    assert stores[0]['target_item_id'] == '100000000002'

    matched, total = await list_collected_items(db, published_store_id='store-1')
    assert total == 1
    assert matched[0].id == item.id


@pytest.mark.asyncio
async def test_partial_gallery_then_complete_recollect_matches_published_detail(db):
    from app.routers.collect import _persist_and_respond
    from app.taobao_collect.detail import normalise_detail
    from app.taobao_publish.payload_dto import collected_detail_to_goods_state

    urls = [f'https://img.alicdn.com/d{i}.jpg' for i in range(13)]
    url = 'https://example.com/item'
    target = dict(platform='taobao', item_id='100000000001', source_url=url, canonical_url=url, store=None)
    async def save(detail):
        return (await _persist_and_respond(db, detail_data=detail, **target)).detail

    html = '<p>Keep this text</p>' + ''.join(f'<img src="{u}">' for u in urls)
    await save({'images': urls[:5], 'desc': {'images': urls, 'html': html}, 'other': {'kept': True}})
    partial = await save({'images': urls[:2], 'desc': {'images': urls[:4], 'source': 'dom_fallback'}})
    assert partial['images'] == urls[:5]
    assert partial['desc']['images'] == urls
    assert partial['other'] == {'kept': True}
    assert collected_detail_to_goods_state(partial).description == urls
    from app.taobao_publish.descriptions import pc_image_sources
    from app.taobao_publish.fixes import ReleaseImages
    from app.taobao_publish.release_content import description_input
    new_order = [urls[6], urls[4], urls[5]]
    exact = normalise_detail({'itemId': target['item_id'], 'images': urls[2:4], 'descInfo': {'image': new_order}})
    saved = await save(exact)
    assert saved['images'] == urls[2:4]
    assert saved['desc']['images'] == new_order
    state = collected_detail_to_goods_state(saved)
    assert state.description == new_order
    published_pc = description_input(state, ReleaseImages()).pc
    assert list(pc_image_sources(published_pc)) == new_order
    assert 'Keep this text' in published_pc


@pytest.mark.asyncio
async def test_thin_recollect_keeps_previously_collected_fields(db: AsyncSession):
    rich = {
        **_sample_detail(),
        'images': ['https://img.alicdn.com/a.jpg', 'https://img.alicdn.com/b.jpg'],
        'images_3_4': ['https://img.alicdn.com/a_34.jpg'],
        'stock': 250,
        'video_url': 'https://cloud.video.taobao.com/v.mp4',
        'desc': {'images': ['https://img.alicdn.com/d1.jpg']},
    }
    item = await upsert_collected_item(
        db,
        platform='taobao',
        item_id='100000000001',
        source_url='https://item.taobao.com/item.htm?id=100000000001',
        canonical_url='https://item.taobao.com/item.htm?id=100000000001',
        detail=rich,
        collect_store_id='store-1',
        collect_store_name='店铺甲',
    )

    # A thin re-collect (missing 3:4/skus/desc/video/stock, no store) must not
    # wipe the rich fields, and a real price update still applies.
    thin = {
        'item_id': '100000000001',
        'platform': 'taobao',
        'title': '测试儿童纯棉内裤',
        'price': '33.9',
        'images': ['https://img.alicdn.com/a.jpg'],
        'images_3_4': [],
        'skus': [],
        'stock': None,
        'video_url': None,
        'desc': {'images': []},
    }
    again = await upsert_collected_item(
        db,
        platform='taobao',
        item_id='100000000001',
        source_url='https://item.taobao.com/item.htm?id=100000000001',
        canonical_url='https://item.taobao.com/item.htm?id=100000000001',
        detail=thin,
    )
    assert again.id == item.id
    assert again.collect_count == 2
    assert again.price == '33.9'
    import json as _json

    assert _json.loads(again.images_3_4_json) == rich['images_3_4']
    assert again.sku_count == 1
    assert again.collect_store_id == 'store-1'
    assert again.collect_store_name == '店铺甲'
    merged = _json.loads(again.detail_json)
    assert merged['stock'] == 250
    assert merged['video_url'] == rich['video_url']
    assert merged['desc']['images'] == rich['desc']['images']
    assert len(merged['skus']) == 1
