import asyncio
import json

import pytest

from app.models.store import Store
from app.schemas.store import StoreCreate
from app.store_metadata import store_write_lock, sync_store_metadata
from app.task_runner_context import build_store_context


@pytest.mark.parametrize(
    ('fields', 'platforms', 'countries', 'mapping'),
    [
        ({}, ['taobao'], ['CN'], {'taobao': ['CN']}),
        ({'platforms': ['pdd']}, ['pdd'], ['CN'], {'pdd': ['CN']}),
        ({'platforms': ['noon']}, ['noon'], ['AE'], {'noon': ['AE']}),
        ({'platforms': ['custom']}, ['custom'], [], {'custom': []}),
        (
            {'platforms': ['tmall', 'amazon']},
            ['tmall', 'amazon'],
            ['CN', 'US'],
            {'tmall': ['CN'], 'amazon': ['US']},
        ),
        (
            {'platforms': ['amazon'], 'countries': ['JP']},
            ['amazon'],
            ['JP'],
            {'amazon': ['JP']},
        ),
        (
            {'platform_countries': {'pdd': ['CN'], 'amazon': ['DE']}},
            ['pdd', 'amazon'],
            ['CN', 'DE'],
            {'pdd': ['CN'], 'amazon': ['DE']},
        ),
    ],
)
def test_create_uses_the_selected_markets(
    fields, platforms, countries, mapping
):
    store = StoreCreate(name='Preset demo', **fields)
    assert store.platforms == platforms
    assert store.countries == countries
    assert store.platform_countries == mapping


async def test_switching_a_store_via_api_drops_the_old_market(
    authenticated_client, async_db_session, tmp_path, monkeypatch
):
    monkeypatch.setattr('app.store_metadata.workspace_manager.root', tmp_path)
    client = authenticated_client
    created = await client.post(
        '/api/stores', json={'name': 'Marketplace demo'}
    )
    created.raise_for_status()
    store_id = created.json()['id']
    path = tmp_path / 'stores' / 'marketplace-demo' / 'metadata.json'
    path.write_text(
        json.dumps({'platforms': {'taobao': ['CN']}, 'other': 'keep'}),
        encoding='utf-8',
    )
    url = '/api/stores/' + store_id
    changed = await client.put(url, json={'platforms': ['pdd']})
    changed.raise_for_status()
    await sync_store_metadata(store_id, async_db_session)
    result = (await client.get(url)).json()
    assert result['platforms'] == ['pdd']
    assert result['platform_countries'] == {'pdd': ['CN']}
    assert json.loads(path.read_text(encoding='utf-8')) == {
        'platforms': {'pdd': ['CN']},
        'other': 'keep',
    }


@pytest.mark.parametrize('legacy', [False, True])
async def test_adding_pdd_keeps_the_amazon_store_s_japan_site(
    authenticated_client, async_db_session, legacy
):
    client = authenticated_client
    if legacy:
        store = Store(
            name='Legacy marketplace', platforms='["amazon"]',
            countries='["JP"]', platform_countries='{}',
        )
        async_db_session.add(store)
        await async_db_session.commit()
        store_id = store.id
    else:
        created = await client.post(
            '/api/stores',
            json={
                'name': 'Mapped marketplace',
                'platform_countries': {'amazon': ['JP']},
            },
        )
        created.raise_for_status()
        store_id = created.json()['id']
    url = f'/api/stores/{store_id}'
    changed = await client.put(url, json={'platforms': ['amazon', 'pdd']})
    changed.raise_for_status()
    assert changed.json()['platform_countries'] == {
        'amazon': ['JP'], 'pdd': ['CN'],
    }
    assert (await client.get(url)).json()['countries'] == ['CN', 'JP']


async def test_name_edit_keeps_the_store_s_existing_market(
    authenticated_client,
):
    client = authenticated_client
    created = await client.post(
        '/api/stores',
        json={
            'name': 'Keep Marketplace demo',
            'platforms': ['amazon'],
            'countries': ['JP'],
        },
    )
    created.raise_for_status()
    changed = await client.put(
        f'/api/stores/{created.json()["id"]}', json={'name': 'Renamed demo'}
    )
    changed.raise_for_status()
    assert changed.json()['platform_countries'] == {'amazon': ['JP']}
    assert changed.json()['countries'] == ['JP']


async def test_task_learnings_merge_into_the_current_market(
    tmp_path, monkeypatch, async_db_session
):
    store = Store(
        id='learning-store', name='Learning demo',
        platform_countries='{"pdd":["CN"],"amazon":["JP"]}',
    )
    async_db_session.add(store)
    await async_db_session.commit()
    monkeypatch.setattr('app.store_metadata.workspace_manager.root', tmp_path)
    demo_dir = tmp_path / 'stores' / 'learning-demo'
    demo_dir.mkdir(parents=True)
    path = demo_dir / 'metadata.json'
    path.write_text(
        '{"platforms":{"amazon":["US"]},"other":"keep"}', encoding='utf-8'
    )
    await sync_store_metadata(store.id, async_db_session)
    await async_db_session.refresh(store)
    expected = {'amazon': ['JP', 'US'], 'pdd': ['CN']}
    assert json.loads(store.platform_countries) == expected
    assert json.loads(path.read_text(encoding='utf-8')) == {
        'platforms': expected,
        'other': 'keep',
    }


def test_context_follows_explicit_market_instead_of_store_order(monkeypatch):
    monkeypatch.setattr('app.task_runner_context.read_bookmarks', lambda _: [])
    monkeypatch.setattr('app.task_runner_context._get_platform_sites', dict)
    store = Store(
        id='demo',
        name='Demo',
        browser_backend='chrome',
        platforms=json.dumps(['taobao', 'pdd']),
        platform_countries='{}',
    )
    pdd = build_store_context(store, task_platform='pdd')
    assert 'https://mms.pinduoduo.com/' in pdd
    assert 'https://myseller.taobao.com/' not in pdd
    tb = build_store_context(store, task_platform='taobao')
    assert 'https://myseller.taobao.com/' in tb
    assert 'https://mms.pinduoduo.com/' not in tb
    overseas = build_store_context(store, task_platform='amazon')
    assert 'https://mms.pinduoduo.com/' not in overseas


def test_store_write_lock_works_across_event_loops():
    async def contend():
        async def hold():
            async with store_write_lock:
                await asyncio.sleep(0)

        await asyncio.gather(hold(), hold())

    asyncio.run(contend())
    asyncio.run(contend())
