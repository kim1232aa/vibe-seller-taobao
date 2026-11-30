"""Unit/integration tests for collect -> publish preview/execute -> provenance."""

from __future__ import annotations

import json
from types import SimpleNamespace
from urllib.parse import parse_qs

from fastapi import FastAPI
import httpx
from httpx import ASGITransport, AsyncClient, AsyncHTTPTransport
import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app import models  # noqa: F401
from app.auth import get_current_user
from app.collect_publish_repo import (
    create_publish_record,
    upsert_collected_item,
)
from app.database import get_db
from app.main_3_4.http_qianniu import UploadedImage
from app.models.base import Base
from app.models.collect_publish import CollectedItem, PublishRecord
from app.models.store import Store
from app.models.user import User
from app.routers import publish as publish_router_mod
from app.routers.collect import collect_router
from app.routers.publish import publish_router
from app.taobao_publish import (
    cloud_relay,
    form_post,
    page_models,
    xiaoweibao_channel as xwb,
)
from app.taobao_publish.browser_submit import PublishExecutionResult
from app.taobao_publish.submit_contract import GateCode

pytestmark = pytest.mark.unit


@pytest_asyncio.fixture
async def publish_client(monkeypatch):
    async def refuse_external(_transport, request):
        pytest.fail(f'Unexpected external HTTP request: {request.url.host}')

    monkeypatch.setattr(
        AsyncHTTPTransport, 'handle_async_request', refuse_external
    )
    engine = create_async_engine('sqlite+aiosqlite:///:memory:')
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_maker = async_sessionmaker(
        engine, class_=AsyncSession, expire_on_commit=False
    )

    test_app = FastAPI()
    test_app.include_router(collect_router)
    test_app.include_router(publish_router)

    async def _db_override():
        session = session_maker()
        try:
            yield session
        finally:
            await session.close()

    async def _user_override():
        return User(
            id='u-admin',
            username='admin',
            email='admin@example.com',
            password_hash='x',
            role='admin',
        )

    test_app.dependency_overrides[get_db] = _db_override
    test_app.dependency_overrides[get_current_user] = _user_override

    transport = ASGITransport(app=test_app)
    async with AsyncClient(
        transport=transport, base_url='http://testserver'
    ) as client:
        yield client, session_maker

    await engine.dispose()


async def _seed_collected(session_maker):
    async with session_maker() as db:
        db.add_all([
            Store(id='store-1', name='淘宝一店', platforms='["taobao"]'),
            Store(id='store-2', name='天猫二店', platforms='["tmall"]'),
        ])
        await db.commit()
        item = await upsert_collected_item(
            db,
            platform='taobao',
            item_id='100000000001',
            source_url='https://item.taobao.com/item.htm?id=100000000001',
            canonical_url='https://item.taobao.com/item.htm?id=100000000001',
            detail={
                'item_id': '100000000001',
                'platform': 'taobao',
                'title': '儿童纯棉内裤4条装',
                'sub_title': '舒适透气',
                'price': '36.9',
                'category_id': '50010850',
                'images': ['https://img.alicdn.com/a.jpg'],
                'images_3_4': ['https://img.alicdn.com/a_34.jpg'],
                'video_url': 'https://cloud.video.taobao.com/v.mp4',
                'skus': [
                    {
                        'skuId': '901',
                        'propPath': '1627207:1',
                        'price': '36.9',
                        'quantity': 120,
                    }
                ],
                'sku_props': [
                    {
                        'pid': '1627207',
                        'name': '颜色分类',
                        'hasImage': 'true',
                        'values': [{'vid': '1', 'name': '白色', 'image': ''}],
                    }
                ],
                'props': [{'name': '面料', 'values': ['棉']}],
                'desc': {'images': ['https://img.alicdn.com/d1.jpg']},
            },
            collect_store_id='store-1',
            collect_store_name='淘宝一店',
        )
        return item.id


@pytest.mark.asyncio
async def test_preview_and_dry_run_and_filter_rejection(publish_client):
    client, session_maker = publish_client
    record_id = await _seed_collected(session_maker)

    preview = await client.post(
        '/api/publish/preview',
        json={
            'collected_item_id': record_id,
            'store_id': 'store-1',
            'target_platform': 'taobao',
            'endpoint_mode': 'v2',
            'fix_config': {
                'taobaoNoBrand': 1,
                'formatTitle': {'prefix': '【新品】'},
            },
            'overrides': {
                'notes': '儿童 内裤',
                'editWeight': {
                    'long': 200,
                    'width': 150,
                    'height': 40,
                    'weight': 0.3,
                },
            },
        },
    )
    assert preview.status_code == 200
    pdata = preview.json()
    assert pdata['passed_filters'] is True
    assert pdata['payload']['baseInfo']['title'] == '【新品】儿童纯棉内裤4条装'
    assert pdata['payload']['baseInfo']['keywords'] == '儿童 内裤'
    assert pdata['payload']['baseInfo']['editWeight']['weight'] == 0.3
    assert (
        json.loads(pdata['payload']['baseInfo']['params'])['品牌'] == '无品牌'
    )
    assert json.loads(pdata['payload']['descInfo']['image']) == [
        'https://img.alicdn.com/d1.jpg'
    ]
    assert (
        pdata['payload']['videoInfo'] == 'https://cloud.video.taobao.com/v.mp4'
    )

    # Filter reject blocks dry_run/execute cleanly
    filtered_exec = await client.post(
        '/api/publish/execute',
        json={
            'collected_item_id': record_id,
            'store_ids': ['store-1'],
            'filter_config': {'title': '内裤'},
            'dry_run': True,
        },
    )
    assert filtered_exec.status_code == 200
    fbody = filtered_exec.json()
    assert fbody['results'][0]['status'] == 'filtered'
    assert '标题含有[内裤]被过滤' in fbody['results'][0]['error']

    # Dry run persists draft record without calling browser
    dry_exec = await client.post(
        '/api/publish/execute',
        json={
            'collected_item_id': record_id,
            'store_ids': ['store-1'],
            'dry_run': True,
        },
    )
    assert dry_exec.status_code == 200
    assert dry_exec.json()['results'][0]['status'] == 'draft'


@pytest.mark.asyncio
async def test_publish_platform_uses_actual_store_configuration(publish_client):
    client, make = publish_client
    record_id = await _seed_collected(make)
    async with make() as db:
        store = await db.get(Store, 'store-1')
        store.platforms = 'invalid json'
        store.platform_countries = '{"tmall": ["CN"]}'
        await db.commit()
    body = {
        'collected_item_id': record_id,
        'store_ids': ['store-1'],
        'dry_run': True,
    }
    for preferred, mode in ((None, 'v2'), ('taobao', 'spuBased')):
        response = await client.post(
            '/api/publish/execute',
            json={**body, 'target_platform': preferred, 'endpoint_mode': mode},
        )
        assert response.status_code == 200, response.text
        (result,) = response.json()['results']
        assert result['target_platform'] == 'tmall'
        assert result['endpoint_mode'] == 'default'

    for path in ('/preview', '/listing-options', '/xwb/status'):
        rejected = await client.post(
            f'/api/publish{path}',
            json={
                'collected_item_id': record_id,
                'store_id': 'store-1',
                'target_platform': 'taobao',
            },
        )
        assert rejected.status_code == 409

    async with make() as db:
        store = await db.get(Store, 'store-1')
        store.platform_countries = '{"amazon": ["US"]}'
        await db.commit()
    rejected = await client.post('/api/publish/execute', json=body)
    assert rejected.status_code == 409
    invalid = await client.post(
        '/api/publish/execute',
        json={**body, 'target_platform': 'amazon'},
    )
    assert invalid.status_code == 400


def test_3_4_validation_reads_the_draft_slot():
    state = publish_router_mod.GoodsState(
        mainImage=['https://img.alicdn.com/a.jpg'],
        threeToFourImage=['https://img.alicdn.com/vertical.jpg'],
    )
    assert not any(
        issue['code'] == 'main_3_4_disabled'
        for issue in publish_router_mod._soft_publish_validation(state)[
            'errors'
        ]
    )
    state.is_three_four_image = False
    assert any(
        issue['code'] == 'main_3_4_disabled'
        for issue in publish_router_mod._soft_publish_validation(state)[
            'errors'
        ]
    )


@pytest.mark.asyncio
@pytest.mark.parametrize('channel', ['local', 'duotao'])
async def test_publish_dry_run_records_shelf_action_without_browser(
    publish_client,
    monkeypatch,
    channel,
):
    client, session_maker = publish_client
    record_id = await _seed_collected(session_maker)

    async def no_browser(*_args, **_kwargs):
        pytest.fail('dry-run must not open a store browser')

    monkeypatch.setattr(
        publish_router_mod, 'resolve_action_session', no_browser
    )
    response = await client.post(
        '/api/publish/execute',
        json={
            'collected_item_id': record_id,
            'store_ids': ['store-1'],
            'channel': channel,
            'dry_run': True,
            'listing_by_store': {'store-1': {'shelf_status': 'instock'}},
        },
    )
    assert response.status_code == 200, response.text
    (result,) = response.json()['results']
    assert result['status'] == 'draft'
    assert result['payload']['listing']['shelf_status'] == 'instock'
    history = await client.get(
        '/api/publish/records', params={'store_id': 'store-1'}
    )
    assert history.json()[0]['payload']['listing']['shelf_status'] == 'instock'
    preview = await client.post(
        '/api/publish/preview',
        json={
            'collected_item_id': record_id,
            'store_id': 'store-1',
            'shelf_status': 'onsale',
        },
    )
    assert preview.status_code == 200
    assert preview.json()['payload']['listing']['shelf_status'] == 'onsale'


@pytest.mark.asyncio
async def test_execute_passes_cat_prop_overrides_to_the_local_channel(
    publish_client, monkeypatch
):
    client, session_maker = publish_client
    record_id = await _seed_collected(session_maker)
    seen = {}

    class _Adapter:
        async def execute_publish(self, page, state, **kwargs):
            seen.update(kwargs)
            return PublishExecutionResult(
                status='published', item_new_id='2001', payload={'id': state.id}
            )

    async def resolve(_store, *, route_url=None, failure_reason=None):
        async def cleanup():
            pass

        return SimpleNamespace(driver=SimpleNamespace(page=None)), cleanup

    async def uploader(_page, **_options):
        return None

    monkeypatch.setattr(
        publish_router_mod, 'resolve_session_for_store', resolve
    )
    monkeypatch.setattr(
        publish_router_mod, 'LocalQianniuChannel', lambda **_kw: _Adapter()
    )
    monkeypatch.setattr(publish_router_mod, 'url_picture_uploader', uploader)
    pinned = {
        'store-1': {
            '是否一次性': '一次性',
            '适用场景': ['日常通勤', '旅行出差'],
        }
    }
    resp = await client.post(
        '/api/publish/execute',
        json={
            'collected_item_id': record_id,
            'store_ids': ['store-1'],
            'cat_prop_by_store': pinned,
        },
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()['results'][0]['status'] == 'published'
    assert seen['cat_prop_overrides'] == pinned['store-1']


@pytest.mark.asyncio
@pytest.mark.parametrize('channel', ['local', 'duotao'])
async def test_category_defaults_follow_final_category_per_store(
    publish_client, monkeypatch, channel,
):
    client, maker = publish_client
    record_id = await _seed_collected(maker)
    async with maker() as db:
        for sid, cid, text in (
            ('store-1', '50010850', '来源类目值'),
            ('store-1', '20002', '目标店值'),
            ('store-2', '20002', '另一店值'),
        ):
            db.add(models.StoreCategoryProps(
                store_id=sid, category_id=cid,
                props_json=json.dumps({'面料': text}),
            ))
        await db.commit()
    seen = {}

    async def capture(_self, _page, state, **options):
        seen.update(options)
        return PublishExecutionResult(status='draft', payload={'id': state.id})

    async def resolve(*args, **kwargs):
        async def cleanup():
            pass
        return SimpleNamespace(driver=SimpleNamespace(page=None)), cleanup

    monkeypatch.setattr(publish_router_mod, 'resolve_action_session', resolve)
    monkeypatch.setattr(
        publish_router_mod.LocalQianniuChannel, 'execute_publish', capture
    )
    reply = await client.post('/api/publish/execute', json={
        'collected_item_id': record_id, 'store_ids': ['store-1'],
        'channel': channel, 'fix_config': {'target_category': '20002'},
        'cat_prop_by_store': {'store-1': {'p-2': '本次值'}},
    })
    assert reply.status_code == 200, reply.text
    assert seen.get('cat_prop_defaults') == {'面料': '目标店值'}
    assert seen['cat_prop_overrides'] == {'p-2': '本次值'}


@pytest.mark.asyncio
async def test_execute_rejects_cat_prop_overrides_on_unverified_channels(
    publish_client,
):
    client, session_maker = publish_client
    record_id = await _seed_collected(session_maker)
    resp = await client.post(
        '/api/publish/execute',
        json={
            'collected_item_id': record_id,
            'store_ids': ['store-1'],
            'channel': 'legacy',
            'dry_run': True,
            'cat_prop_by_store': {'store-1': {'是否一次性': '一次性'}},
        },
    )
    assert resp.status_code == 400
    assert '不会忽略设置提交' in resp.json()['detail']


@pytest.mark.asyncio
async def test_cloud_dry_run_persists_channel_diagnostics(publish_client):
    client, session_maker = publish_client
    record_id = await _seed_collected(session_maker)
    response = await client.post(
        '/api/publish/execute',
        json={
            'collected_item_id': record_id,
            'store_ids': ['store-1'],
            'channel': 'cloud',
            'relay_base': 'https://relay.example.com',
            'relay_session': 'example-session',
            'dry_run': True,
        },
    )
    assert response.status_code == 200, response.text
    result = response.json()['results'][0]
    assert result['status'] == 'draft'
    assert {
        'unverified': publish_router_mod.CloudRelayClient.UNVERIFIED_BODY_NOTE
    } in result['fix_log']
    assert 'example-session' not in json.dumps(result)


@pytest.mark.asyncio
async def test_live_execute_records_published_and_gate_per_store(
    publish_client, monkeypatch
):
    client, session_maker = publish_client
    record_id = await _seed_collected(session_maker)
    cleanups = []

    class _FakeAdapter:
        async def execute_publish(self, page, state, **kwargs):
            if getattr(page, 'store_id', None) == 'store-1':
                return PublishExecutionResult(
                    status='published',
                    item_new_id='9988776655',
                    payload={'id': state.id},
                    applied_fixes=('fixTitle',),
                )
            return PublishExecutionResult(
                status='gate_required',
                reasons=('Submit requires seller action: slider_required',),
                payload={'id': state.id},
                gate_code=GateCode.SLIDER_REQUIRED,
            )

    async def _fake_resolve(store, *, route_url=None, failure_reason=None):
        page = SimpleNamespace(store_id=store.id)

        async def _cleanup():
            cleanups.append(store.id)

        return SimpleNamespace(driver=SimpleNamespace(page=page)), _cleanup

    monkeypatch.setattr(
        publish_router_mod, 'resolve_session_for_store', _fake_resolve
    )
    monkeypatch.setattr(
        publish_router_mod,
        '_build_submit_adapter',
        lambda *args, **kwargs: _FakeAdapter(),
    )

    resp = await client.post(
        '/api/publish/execute',
        json={
            'collected_item_id': record_id,
            'store_ids': ['store-1', 'store-2'],
            'target_platform': 'tmall',
            'endpoint_mode': 'tmall_standard',
            'channel': 'legacy',
            'dry_run': False,
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert len(body['results']) == 2
    assert cleanups == ['store-1', 'store-2']

    by_store = {s['store_id']: s for s in body['published_stores']}
    assert by_store['store-1']['status'] == 'published'
    assert by_store['store-1']['target_item_id'] == '9988776655'
    assert by_store['store-2']['status'] == 'gate_required'
    assert by_store['store-2']['gate_code'] == 'slider_required'

    # Collect lookup by URL now immediately reveals which stores published it
    by_url = (
        await client.get(
            '/api/collect/by-url',
            params={'url': 'https://item.taobao.com/item.htm?id=100000000001'},
        )
    ).json()
    assert len(by_url['published_stores']) == 2
    assert by_url['published_stores'][0]['store_name'] == '淘宝一店'
    assert by_url['published_stores'][0]['target_item_id'] == '9988776655'

    history = (
        await client.get(
            '/api/publish/records', params={'collected_item_id': record_id}
        )
    ).json()
    assert len(history) == 2


@pytest.mark.asyncio
async def test_pending_backfill_record_is_actionable_and_opens_no_browser(
    publish_client, monkeypatch
):
    client, session_maker = publish_client
    record_id = await _seed_collected(session_maker)

    async def refuse_browser(*_args, **_kwargs):
        pytest.fail('a pending item must not open a browser or create another')

    monkeypatch.setattr(
        publish_router_mod, 'resolve_session_for_store', refuse_browser
    )
    async with session_maker() as db:
        item = await db.get(CollectedItem, record_id)
        await create_publish_record(
            db,
            collected_item=item,
            store_id='store-1',
            store_name='淘宝一店',
            target_platform='taobao',
            endpoint_mode='v2',
            status='needs_desc_backfill',
            payload={'id': 'example'},
            target_item_id='1102670602916',
            error='详情待回填',
        )
    response = await client.post(
        '/api/publish/execute',
        json={'collected_item_id': record_id, 'store_ids': ['store-1']},
    )
    assert response.status_code == 200
    (result,) = response.json()['results']
    assert result['status'] == 'needs_desc_backfill'
    assert result['target_item_id'] == '1102670602916'
    assert '继续补详情' in result['error']


@pytest.mark.asyncio
@pytest.mark.parametrize('resume', [False, True])
async def test_completed_store_is_reused_on_publish_retry(publish_client, monkeypatch, resume):
    client, session_maker = publish_client
    record_id = await _seed_collected(session_maker)

    async def no_new_browser(*_args, **_kwargs):
        pytest.fail('a completed store must not create or backfill another listing')

    monkeypatch.setattr(publish_router_mod, 'resolve_session_for_store', no_new_browser)
    async with session_maker() as db:
        old = await create_publish_record(
            db, collected_item=await db.get(CollectedItem, record_id),
            store_id='store-1', store_name='acme', target_platform='taobao',
            endpoint_mode='v2', status='published', payload={},
            target_item_id='100000000002',
        )
        old_id = old.id
    response = await client.post('/api/publish/execute', json={
        'collected_item_id': record_id, 'store_ids': ['store-1'],
        'resume_description': resume,
    })

    assert response.status_code == 200, response.text
    (result,) = response.json()['results']
    assert (result['id'], result['status'], result['target_item_id']) == (
        old_id, 'published', '100000000002',
    )
    async with session_maker() as db:
        assert len((await db.scalars(select(PublishRecord))).all()) == 1


def test_weight_override_keeps_unedited_collected_dimensions():
    item = CollectedItem(
        item_id='100000000001',
        detail_json=json.dumps({'editWeight': {'long': 200, 'width': 150, 'height': 40, 'weight': 0.3}}),
    )
    state = publish_router_mod._build_state_from_record(
        item, target_platform='taobao',
        overrides={'editWeight': {'weight': 0.5, 'long': None}},
    )
    assert state.editWeight.model_dump() == {
        'long': 200, 'width': 150, 'height': 40, 'weight': 0.5,
    }


@pytest.mark.asyncio
async def test_execute_with_form_fields_uses_verified_mapper(
    publish_client, monkeypatch
):
    client, session_maker = publish_client
    record_id = await _seed_collected(session_maker)
    seen = {}

    class _FakePage:
        url = 'https://item.upload.taobao.com/sell/v2/publish.htm'

        class _Ctx:
            async def cookies(self, _urls):
                return [{'name': '_tb_token_', 'value': 'tb-tok'}]

        context = _Ctx()

        async def goto(self, url, **_kw):
            self.url = url

        async def content(self):
            return '<input name="_tb_token_" value="tb-tok">'

        async def evaluate(self, script, arg):
            if 'FormData(form)' in script:
                return {
                    'action': arg['endpoint'],
                    'fields': [['_tb_token_', '']],
                    'hasFiles': False,
                }
            seen.update(arg)
            return {
                'status': 200,
                'body': json.dumps({
                    'success': True,
                    'data': {'itemNewId': '555444333'},
                }),
            }

    async def _fake_resolve(store, *, route_url=None, failure_reason=None):
        async def _cleanup():
            return None

        return SimpleNamespace(
            driver=SimpleNamespace(page=_FakePage())
        ), _cleanup

    async def load_fixture(_page):
        async def no_external_image(_url):
            return None

        return no_external_image

    monkeypatch.setattr(publish_router_mod, 'url_image_loader', load_fixture)
    monkeypatch.setattr(
        publish_router_mod, 'resolve_session_for_store', _fake_resolve
    )
    resp = await client.post(
        '/api/publish/execute',
        json={
            'collected_item_id': record_id,
            'store_ids': ['store-1'],
            'channel': 'legacy',
            'form_fields': {'title': '已映射标题'},
            'dry_run': False,
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body['results'][0]['status'] == 'published'
    assert body['results'][0]['target_item_id'] == '555444333'
    assert 'title=' in seen['body']


class _PublishPage:
    """A logged-in publish page that carries ``models.formValues``."""

    def __init__(self, store_id):
        self.store_id = store_id
        self.url = 'https://item.upload.taobao.com/sell/v2/publish.htm'
        self.posts = []
        self.cookies = [
            {
                'name': name,
                'value': value,
                'domain': 'item.upload.taobao.com',
                'path': '/',
            }
            for name, value in (
                ('_tb_token_', 'tb'),
                ('x-gpf-render-trace-id', 'render-id'),
                ('x-xsrf-token', 'xsrf-id'),
            )
        ]
        page = self

        class _Ctx:
            async def cookies(self, _urls=None):
                return page.cookies

        self.context = _Ctx()

    async def goto(self, url, **_kw):
        self.url = url
        return SimpleNamespace(status=200)

    async def content(self):
        return '<html></html>'

    async def evaluate(self, script, arg=None):
        if 'x5secdata' in script:
            return {'value': '', 'source': ''}
        if script == page_models.READ_LIVE_FIELD_JS:
            return {'found': False}
        if script == page_models.NATIVE_SUBMIT_JS:
            # Mirrors the real script on a page with no GlobalStore.
            return {'available': False, 'reason': 'page_runtime_missing'}
        if 'formValues' in script:
            return {
                'found': True,
                'source': 'test',
                'auctionType': 'b',
                'formValues': {
                    'title': '',
                    'saleProp': [],
                    'sku': [],
                    'images': [],
                    'desc': '',
                },
            }
        self.posts.append(arg)
        return {
            'status': 200,
            'body': json.dumps({
                'success': True,
                'data': {'itemNewId': '600100200300'},
            }),
        }


@pytest.mark.asyncio
async def test_execute_defaults_to_local_channel_end_to_end(
    publish_client, monkeypatch
):
    """No ``channel`` given: the local qianniu wire runs and is recorded."""
    client, session_maker = publish_client
    record_id = await _seed_collected(session_maker)
    pages = {}

    async def _fake_resolve(store, *, route_url=None, failure_reason=None):
        page = _PublishPage(store.id)
        pages[store.id] = page

        async def _cleanup():
            return None

        return SimpleNamespace(driver=SimpleNamespace(page=page)), _cleanup

    async def _fake_uploader(_page, **_options):
        async def upload(url, **_kwargs):
            return 'https://img.alicdn.com/hosted/' + url.rsplit('/', 1)[1]

        return upload

    monkeypatch.setattr(
        publish_router_mod, 'resolve_session_for_store', _fake_resolve
    )
    # Rehosting is the page upload path; it is covered by its own tests and
    # must not be exercised against a fake page here.
    monkeypatch.setattr(
        publish_router_mod, 'url_picture_uploader', _fake_uploader
    )

    resp = await client.post(
        '/api/publish/execute',
        json={
            'collected_item_id': record_id,
            'store_ids': ['store-1'],
            'dry_run': False,
        },
    )
    assert resp.status_code == 200, resp.text
    results = resp.json()['results']
    assert len(results) == 1
    assert results[0]['status'] == 'published'
    assert results[0]['target_item_id'] == '600100200300'
    assert results[0]['store_name'] == '淘宝一店'
    assert results[0]['source_url'].endswith('id=100000000001')
    assert len(pages['store-1'].posts) == 2

    sent = pages['store-1'].posts[0]
    assert sent['url'].endswith('/sell/v2/submit.htm')
    body = dict(pair.split('=', 1) for pair in sent['body'].split('&'))
    assert body['catId'] == '50010850'
    assert 'jsonBody' in body and 'itemId' not in body
    assert sent['headers']['x-gpf-renderid'] == 'render-id'
    assert sent['headers']['x-xsrf-token'] == 'xsrf-id'

    by_url = await client.get(
        '/api/collect/by-url',
        params={'url': 'https://item.taobao.com/item.htm?id=100000000001'},
    )
    stores = by_url.json()['published_stores']
    assert [s['store_name'] for s in stores] == ['淘宝一店']
    assert stores[0]['status'] == 'published'


@pytest.mark.asyncio
async def test_publish_persists_all_image_receipts_and_resumes_frozen_detail(
    publish_client, monkeypatch,
):
    client, sessions = publish_client
    collected_id = await _seed_collected(sessions)
    cdn = 'https://img.alicdn.com/'
    pc = f'<p>原说明</p><img src="{cdn}pc.jpg"><img src="{cdn}pc.jpg">'
    mobile = [
        {'type': 'text', 'value': '原无线说明'},
        {'type': 'image', 'value': cdn + 'mobile.jpg'},
    ]
    submissions = []
    uploads = []
    checkpoints = []

    class Page(_PublishPage):
        async def evaluate(self, script, arg=None):
            if script == page_models.EXTRACT_MODELS_JS:
                model = await super().evaluate(script, arg)
                model['formValues'].update({
                    'saleProp': {}, 'sku': [], 'threeToFourImages': [],
                    'wirelessDesc': [],
                })
                return model
            if script != form_post.POST_FORM_JS:
                return await super().evaluate(script, arg)
            data = parse_qs(arg['body'])
            form = json.loads(data['jsonBody'][0])
            submissions.append((data.get('itemId'), form))
            async with sessions() as db:
                row = await db.scalar(select(PublishRecord))
                checkpoints.append((row.status, json.loads(row.payload_json)))
            if len(submissions) == 2:
                return {'status': 0, 'body': '', 'error': 'TimeoutError'}
            return {
                'status': 200,
                'body': '{"success":true,"data":{"itemNewId":"600100200300"}}',
            }

    async def resolve(store, **_kwargs):
        return SimpleNamespace(driver=SimpleNamespace(page=Page(store.id))), None

    async def uploader(_page, **_kwargs):
        async def upload(url, *, picture_type, item_id):
            uploads.append((url, picture_type, item_id))
            name = url.rsplit('/', 1)[-1]
            return UploadedImage(
                cdn + 'hosted/' + name, '900x1200', 900, 1200, name,
                12345, str(1000 + len(uploads)), '15',
            )
        return upload

    monkeypatch.setattr(publish_router_mod, 'resolve_session_for_store', resolve)
    monkeypatch.setattr(publish_router_mod, 'url_picture_uploader', uploader)
    request = {
        'collected_item_id': collected_id, 'store_ids': ['store-1'],
        'overrides': {
            'pcDescription': pc, 'wirelessDesc': mobile,
            'description': [cdn + 'pc.jpg', cdn + 'pc.jpg'],
            'saleProp': [{
                'pid': '1', 'name': '颜色',
                'value': [{'vid': '2', 'text': '蓝', 'image': cdn + 'color.jpg'}],
            }],
            'sku': [{
                'skuId': '901', 'price': '36.9', 'store': 0,
                'props': [{'id': '1', 'value': '2', 'text': '蓝'}],
                'image': cdn + 'sku.jpg',
            }],
        },
    }
    first = await client.post('/api/publish/execute', json=request)
    assert first.status_code == 200, first.text
    original, = first.json()['results']
    assert original['status'] == 'needs_desc_backfill'
    assert checkpoints[0][0] == 'awaiting_verification'
    assert checkpoints[0][1]['receipt_check']['pc'] == pc
    assert checkpoints[0][1]['receipt_check']['mobile'] == mobile
    assert [entry['picture_type'] for entry in checkpoints[0][1]['image_receipts']] == [
        'main_1_1', 'main_3_4', 'color', 'sku',
    ]

    resumed = await client.post('/api/publish/execute', json={
        **request, 'resume_description': True,
        'overrides': {'pcDescription': '<p>后来的说明</p>', 'wirelessDesc': []},
    })
    assert resumed.status_code == 200, resumed.text
    finished, = resumed.json()['results']
    assert finished['status'] == 'published'
    assert finished['id'] == original['id']
    assert finished['target_item_id'] == '600100200300'
    assert [item_id for item_id, _ in submissions] == [
        None, ['600100200300'], ['600100200300'],
    ]
    assert '原说明' in submissions[-1][1]['desc']
    assert '后来的说明' not in submissions[-1][1]['desc']
    assert submissions[-1][1]['wirelessDesc'][0] == mobile[0]
    assert len(uploads) == 6

    history = await client.get('/api/publish/records', params={'collected_item_id': collected_id})
    assert history.status_code == 200, history.text
    saved, = history.json()
    receipts = saved['payload']['image_receipts']
    assert [entry['picture_type'] for entry in receipts] == [
        'main_1_1', 'main_3_4', 'color', 'sku', 'pc_desc', 'pc_desc', 'mobile_desc',
    ]
    assert [entry['position'] for entry in receipts if entry['picture_type'] == 'pc_desc'] == [1, 2]
    assert receipts[4]['source_url'] == receipts[5]['source_url'] == cdn + 'pc.jpg'
    assert receipts[4]['uploaded'] == receipts[5]['uploaded']
    assert receipts[4]['uploaded'] == {
        'url': cdn + 'hosted/pc.jpg', 'file_id': '1005', 'file_name': 'pc.jpg',
        'pix': '900x1200', 'width': 900, 'height': 1200, 'size': 12345,
        'folder_id': '15',
    }


@pytest.mark.asyncio
@pytest.mark.parametrize('reply', ['timeout', 'unconfirmed_receipt', 'disconnected'])
async def test_uncertain_create_record_prevents_duplicate_submit(publish_client, monkeypatch, reply):
    client, sessions = publish_client
    record_id = await _seed_collected(sessions)
    attempted = []

    class Page(_PublishPage):
        async def evaluate(self, script, arg=None):
            if script != form_post.POST_FORM_JS:
                return await super().evaluate(script, arg)
            attempted.append(self.store_id)
            if reply == 'timeout':
                return {'status': 0, 'body': '', 'error': 'TimeoutError'}
            if reply == 'disconnected':
                raise RuntimeError('browser disconnected during submit')
            return {'status': 200, 'body': '{"success":true}'}

    async def resolve(store, **_kwargs):
        return SimpleNamespace(driver=SimpleNamespace(page=Page(store.id))), None

    async def uploader(_page, **_kwargs):
        async def upload(url, **_kwargs):
            return url
        return upload

    monkeypatch.setattr(publish_router_mod, 'resolve_session_for_store', resolve)
    monkeypatch.setattr(publish_router_mod, 'url_picture_uploader', uploader)
    request = {'collected_item_id': record_id, 'store_ids': ['store-1']}
    first = await client.post('/api/publish/execute', json=request)
    second = await client.post('/api/publish/execute', json={**request, 'resume_description': True})
    assert first.status_code == second.status_code == 200
    (original,) = first.json()['results']
    (reused,) = second.json()['results']
    assert original['status'] == reused['status'] == 'awaiting_verification'
    assert original['id'] == reused['id']
    assert original['target_item_id'] is None
    assert attempted == ['store-1']
    async with sessions() as db:
        assert len((await db.scalars(select(PublishRecord))).all()) == 1

    confirmation = f"/api/publish/records/{original['id']}/confirm-not-created"
    confirmed = await client.post(confirmation)
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()['status'] == 'confirmed_not_created'
    assert (await client.post(confirmation)).status_code == 409
    assert attempted == ['store-1']
    await client.post('/api/publish/execute', json=request)
    assert attempted == ['store-1', 'store-1']


@pytest.mark.asyncio
@pytest.mark.parametrize('created,needs_backfill,expected', [(True, True, 'needs_desc_backfill'), (True, False, 'published'), (False, True, 'confirmed_not_created')])
async def test_operator_resolves_a_receipt_id_without_a_new_submission(publish_client, created, needs_backfill, expected):
    client, make = publish_client
    pk = await _seed_collected(make)
    async with make() as db:
        record = await create_publish_record(db, collected_item=await db.get(CollectedItem, pk),
            store_id='store-1', store_name='acme', target_platform='taobao', endpoint_mode='v2',
            status='awaiting_verification', target_item_id='100000000009', payload={'receipt_check': {'needs_backfill': needs_backfill}})
        path = f'/api/publish/records/{record.id}/confirm-' + ('created' if created else 'not-created')
    assert (await client.post(path, json={'target_item_id':'100000000099'})).status_code == 409
    verified = await client.post(path, json={'target_item_id':'100000000009'})
    assert verified.status_code == 200, verified.text
    assert verified.json()['status'] == expected
    async with make() as db:
        assert len((await db.scalars(select(PublishRecord))).all()) == 1


@pytest.mark.asyncio
async def test_failed_publish_diagnostics_are_in_execute_and_history(
    publish_client, monkeypatch
):
    client, make = publish_client
    record_id = await _seed_collected(make)

    class Page(_PublishPage):
        async def evaluate(self, script, arg=None):
            result = await super().evaluate(script, arg)
            if script == form_post.POST_FORM_JS:
                return {
                    'status': 202,
                    'body': json.dumps({
                        'success': True,
                        'data': {'itemNewId': '100000000001'},
                        'tokenValue': 'example-no-store',
                        'message': 'echo xsrf-id',
                    }),
                }
            return result

    page = Page('store-1')

    async def resolve(_store, *, route_url=None, failure_reason=None):
        async def cleanup():
            pass

        return SimpleNamespace(driver=SimpleNamespace(page=page)), cleanup

    async def uploader(_page, **_options):
        async def upload(url, **_kwargs):
            return url

        return upload

    monkeypatch.setattr(
        publish_router_mod, 'resolve_session_for_store', resolve
    )
    monkeypatch.setattr(publish_router_mod, 'url_picture_uploader', uploader)
    response = await client.post(
        '/api/publish/execute',
        json={'collected_item_id': record_id, 'store_ids': ['store-1']},
    )
    assert response.status_code == 200
    (result,) = response.json()['results']
    assert result['status'] == 'awaiting_verification'
    assert result['response_status'] == 202
    assert 'HTTP 202' in result['error']
    assert '等于源商品 ID=是' in result['error']
    for sensitive in ('example-no-store', 'xsrf-id'):
        assert sensitive not in result['response_body']
    assert 'success' in result['response_body']
    assert len(page.posts) == 1

    history = await client.get(
        '/api/publish/records', params={'collected_item_id': record_id}
    )
    assert history.status_code == 200
    assert history.json() == [result]


@pytest.mark.asyncio
async def test_local_persists_creation_before_backfill_and_refuses_duplicate(
    publish_client,
    monkeypatch,
):
    client, make = publish_client
    record_id = await _seed_collected(make)
    page = _PublishPage('store-1')
    seen_ids = []

    async def resolve(_store, *, route_url=None, failure_reason=None):
        async def cleanup():
            pass

        return SimpleNamespace(driver=SimpleNamespace(page=page)), cleanup

    async def uploader(_page, **_options):
        async def upload(url, *, item_id=None, **_kwargs):
            if item_id:
                async with make() as db:
                    row = (await db.scalars(select(PublishRecord))).one()
                    assert row.status == 'item_created'
                    assert row.response_status == 200
                    assert json.loads(row.response_body)['success'] is True
                    assert row.target_item_id == item_id
                    assert row.source_url.endswith('id=100000000001')
                    seen_ids.append(row.id)
                return None
            return 'https://img.alicdn.com/hosted/' + url.rsplit('/', 1)[1]

        return upload

    monkeypatch.setattr(
        publish_router_mod, 'resolve_session_for_store', resolve
    )
    monkeypatch.setattr(publish_router_mod, 'url_picture_uploader', uploader)
    body = {'collected_item_id': record_id, 'store_ids': ['store-1']}
    response = await client.post('/api/publish/execute', json=body)
    (result,) = response.json()['results']
    assert result['status'] == 'needs_desc_backfill'
    assert seen_ids == [result['id']]
    retry = await client.post('/api/publish/execute', json=body)
    assert retry.json()['results'][0]['id'] == result['id']
    assert len(page.posts) == 1


@pytest.mark.asyncio
async def test_execute_duotao_channel_records_x5_provenance(
    publish_client, monkeypatch
):
    client, session_maker = publish_client
    record_id = await _seed_collected(session_maker)

    async def _fake_resolve(store, *, route_url=None, failure_reason=None):
        page = _PublishPage(store.id)

        async def _cleanup():
            return None

        return SimpleNamespace(driver=SimpleNamespace(page=page)), _cleanup

    async def _fake_uploader(_page, **_options):
        async def upload(url, **_kwargs):
            return 'https://img.alicdn.com/hosted/' + url.rsplit('/', 1)[1]

        return upload

    monkeypatch.setattr(
        publish_router_mod, 'resolve_session_for_store', _fake_resolve
    )
    monkeypatch.setattr(
        publish_router_mod, 'url_picture_uploader', _fake_uploader
    )
    resp = await client.post(
        '/api/publish/execute',
        json={
            'collected_item_id': record_id,
            'store_ids': ['store-1'],
            'channel': 'duotao',
            'dry_run': False,
        },
    )
    assert resp.status_code == 200, resp.text
    result = resp.json()['results'][0]
    assert result['status'] == 'published'
    assert result['target_item_id'] == '600100200300'


@pytest.mark.asyncio
async def test_execute_cloud_channel_unconfigured_is_400(
    publish_client, monkeypatch
):
    client, session_maker = publish_client
    record_id = await _seed_collected(session_maker)
    for name in ('VIBE_RELAY_BASE', 'VIBE_RELAY_SESSION'):
        monkeypatch.delenv(name, raising=False)
    resp = await client.post(
        '/api/publish/execute',
        json={
            'collected_item_id': record_id,
            'store_ids': ['store-1'],
            'channel': 'cloud',
            'dry_run': False,
        },
    )
    assert resp.status_code == 400
    assert '未配置' in resp.json()['detail']


@pytest.mark.asyncio
async def test_execute_rejects_unknown_channel(publish_client):
    client, session_maker = publish_client
    record_id = await _seed_collected(session_maker)
    resp = await client.post(
        '/api/publish/execute',
        json={
            'collected_item_id': record_id,
            'store_ids': ['store-1'],
            'channel': 'nope',
        },
    )
    assert resp.status_code == 400
    assert '未知发布通道' in resp.json()['detail']


@pytest.mark.asyncio
async def test_execute_respects_captcha_auto_solve_off_setting(
    publish_client, monkeypatch
):
    client, session_maker = publish_client
    record_id = await _seed_collected(session_maker)
    seen_auto_solve = []

    class _FakeAdapter:
        async def execute_publish(self, page, state, **kwargs):
            seen_auto_solve.append(kwargs.get('auto_solve_slider'))
            return PublishExecutionResult(
                status='gate_required',
                reasons=('Submit requires seller action: slider_required',),
                payload={'id': state.id},
                gate_code=GateCode.SLIDER_REQUIRED,
            )

    async def _fake_resolve(store, *, route_url=None, failure_reason=None):
        async def _cleanup():
            return None

        return SimpleNamespace(
            driver=SimpleNamespace(page=SimpleNamespace(store_id=store.id))
        ), _cleanup

    monkeypatch.setattr(
        publish_router_mod, 'resolve_session_for_store', _fake_resolve
    )
    monkeypatch.setattr(
        publish_router_mod, 'LocalQianniuChannel', lambda **_kw: _FakeAdapter()
    )

    monkeypatch.setenv('CAPTCHA_AUTO_SOLVE', 'false')
    resp = await client.post(
        '/api/publish/execute',
        json={
            'collected_item_id': record_id,
            'store_ids': ['store-1'],
            'auto_solve_slider': True,
            'dry_run': False,
        },
    )
    assert resp.status_code == 200
    assert seen_auto_solve == [False]
    assert resp.json()['results'][0]['gate_code'] == 'slider_required'

    monkeypatch.setenv('CAPTCHA_AUTO_SOLVE', 'true')
    resp2 = await client.post(
        '/api/publish/execute',
        json={
            'collected_item_id': record_id,
            'store_ids': ['store-1'],
            'dry_run': False,
        },
    )
    assert resp2.status_code == 200
    assert seen_auto_solve == [False, True]


@pytest.mark.asyncio
async def test_xwb_status_and_dry_run_and_execute_routes(
    publish_client, monkeypatch
):
    client, session_maker = publish_client
    record_id = await _seed_collected(session_maker)
    calls = []

    class _MockXwbClient(xwb.XiaoweibaoClient):
        def __init__(self, base_url=xwb.DEFAULT_XWB_BASE, **_kw):
            def handler(request: httpx.Request) -> httpx.Response:
                calls.append((
                    request.method,
                    request.url.path,
                    dict(request.url.params),
                ))
                if request.url.path == '/api/Top/GetPublishCount':
                    return httpx.Response(
                        200, json={'code': 200, 'msg': 'ok', 'data': 12}
                    )
                if request.url.path == '/api/Top/check':
                    return httpx.Response(200, json={'code': 200, 'msg': 'ok'})
                return httpx.Response(
                    200,
                    json={'code': 200, 'data': {'itemId': '100000000002'}},
                )

            super().__init__(
                base_url,
                client=httpx.AsyncClient(
                    transport=httpx.MockTransport(handler),
                    trust_env=False,
                ),
            )

    monkeypatch.setattr(publish_router_mod, 'XiaoweibaoClient', _MockXwbClient)

    status_resp = await client.post(
        '/api/publish/xwb/status',
        json={
            'store_id': 'store-1',
            'target_platform': 'taobao',
            'xwb_store_name': 'acme',
            'check_cookie': True,
        },
    )
    assert status_resp.status_code == 200, status_resp.text
    sdata = status_resp.json()
    assert sdata['ok'] is True
    assert sdata['publish_count'] == 12
    assert sdata['cookie_check']['ok'] is True
    assert calls == [
        (
            'GET',
            '/api/Top/GetPublishCount',
            {'name': 'acme', 'isTmall': 'false'},
        ),
        ('GET', '/api/Top/check', {'name': 'acme'}),
    ]
    calls.clear()

    dry = await client.post(
        '/api/publish/execute',
        json={
            'collected_item_id': record_id,
            'store_ids': ['store-1'],
            'channel': 'xwb',
            'xwb_store_name': 'acme',
            'dry_run': True,
        },
    )
    assert dry.status_code == 200, dry.text
    assert calls == []
    dres = dry.json()['results'][0]
    assert dres['status'] == 'draft'
    assert dres['payload']['dry_run_request']['submit']['url'].endswith(
        '/api/Top/AlibabaItemPublishDistributeSubmit'
    )
    assert {'unverified': xwb.UNVERIFIED_STR_NOTE} in dres['fix_log']

    live = await client.post(
        '/api/publish/execute',
        json={
            'collected_item_id': record_id,
            'store_ids': ['store-1'],
            'channel': 'xwb',
            'xwb_store_name': 'acme',
            'dry_run': False,
        },
    )
    assert live.status_code == 200, live.text
    lres = live.json()['results'][0]
    assert lres['status'] == 'awaiting_verification'
    assert lres['target_item_id'] == '100000000002'
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_cloud_refresh_hosts_route(publish_client, monkeypatch):
    client, _ = publish_client

    async def fake_refresh(url):
        assert url == cloud_relay.DEFAULT_SERVER_INFO_URL
        return 'http://198.51.100.11:42176', ['http://198.51.100.11:42176']

    monkeypatch.setattr(publish_router_mod, 'refresh_relay_hosts', fake_refresh)
    resp = await client.post('/api/publish/cloud/refresh-hosts', json={})
    assert resp.status_code == 200
    assert resp.json()['reachable_host'] == 'http://198.51.100.11:42176'


def test_publish_log_carries_structured_missing_props():
    res = SimpleNamespace(
        applied=(),
        unsupported=(),
        reasons=('发布页必填项未匹配',),
        missing_props=(
            {
                'name': 'p-657533554',
                'label': '是否一次性',
                'field': '是否一次性 (p-657533554)',
                'reason': 'choose_required',
                'options': [{'text': '是', 'value': 1}],
                'multiple': False,
            },
        ),
    )
    log = publish_router_mod._publish_log(res, 'local', [])
    rows = [row for row in log if 'missing_props' in row]
    assert len(rows) == 1
    parsed = json.loads(rows[0]['missing_props'])
    assert parsed[0]['name'] == 'p-657533554'
    assert parsed[0]['options'][0]['text'] == '是'
