import asyncio
import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.auth import get_current_user
from app.database import get_db
from app.models.base import Base
from app.models.collect_publish import CollectedItem
from app.models.store import Store
from app.taobao_collect import seller_listing

pytestmark = pytest.mark.unit


class SellerEditPage:
    def __init__(self, item_id, *, can_edit=True):
        self.url = f'{seller_listing.EDIT_PAGE_URL}?itemId={item_id}'
        self.can_edit = can_edit

    async def evaluate(self, script, *_args):
        if script != seller_listing.SELLER_LISTING_JS:
            return '当前登录账号发生变化' if not self.can_edit else ''
        if not self.can_edit:
            return {'status': 'unavailable'}
        return {
            'status': 'ok',
            'listing': {'title': '示例', 'category': {'id': '99'}},
        }

    async def close(self):
        pass


@pytest.fixture
async def setup_client(monkeypatch, tmp_path):
    from app.routers import warehouse as routes
    monkeypatch.setattr(routes, 'WAREHOUSE_LOCK_DIR', tmp_path)
    from app.taobao_publish import warehouse as w

    engine = create_async_engine('sqlite+aiosqlite:///:memory:')
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    make = async_sessionmaker(engine, expire_on_commit=False)
    async with make() as db:
        db.add_all([Store(id='s', name='示例', platforms='["taobao"]'), CollectedItem(id='rec', platform='taobao', item_id='100000000001', collect_store_id='s', detail_json='{"legacy":"keep"}')]); await db.commit()
    app = FastAPI(); app.include_router(routes.router)
    async def get_session():
        async with make() as db:
            yield db
    app.dependency_overrides[get_db] = get_session
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(role='admin')
    public = {'title':'示例', 'category_id':'99','sku_count':1,'image_count':1,'freight_template':'按地区','freight_options':['按地区','店内另一个模板'],'ship_from':'某市','weight_kg':'0.24','dispatch_time':'48 小时'}
    snap = {'stock_rule':'付款减库存', 'price':'12', 'quantity':'3', 'ship_from':'某市', 'ship_code':'1', 'weight_kg':'0.24','category_id':'99','title':'示例','freight_template':'按地区', 'dispatch_time':'48 小时','sku_rows':[[['1:1'],'12','3','']], 'image_urls':['https://img.alicdn.com/example.jpg'], 'originals':['https://img.alicdn.com/example.jpg']}
    class Page:
        async def close(self): pass
    calls = []
    async def read(*args): return None, dict(snap), dict(public), {'legacy':'keep','category_id':'99'}
    async def copy(*args): return Page()
    async def fill(page, item_id, source, name, **_options): return {**source,'freight_template':name}
    async def send(*args): calls.append('click'); return '100000000002',''
    async def check(_, item, *__): calls.append(('verify',item)); return True
    async def context(store, db):
        async def cleanup(): pass
        return SimpleNamespace(driver=SimpleNamespace(page=SimpleNamespace(context=None))), cleanup
    async def source(_context, item_id):
        return SellerEditPage(item_id)

    monkeypatch.setattr(w, 'source_page', source)
    monkeypatch.setattr(routes,'_context',context)
    monkeypatch.setattr(routes,'_read',read);monkeypatch.setattr(w,'copy_page',copy);monkeypatch.setattr(w,'prepare_form',fill);monkeypatch.setattr(w,'send_once',send);monkeypatch.setattr(routes,'_verify',check)
    async with AsyncClient(transport=ASGITransport(app=app),base_url='http://test') as client:
        yield client,calls,routes,make
    await engine.dispose()


@pytest.mark.asyncio
async def test_warehouse_flow_preserves_collection_and_records_only_confirmed_success(setup_client):
    client,calls,_,make=setup_client
    body={'collected_item_id':'rec','store_id':'s'}
    response=await client.post('/api/publish/warehouse/prepare',json=body)
    assert response.status_code==200,response.text
    assert response.json()['freight_template']=='按地区'
    async with make() as db:
        record=await db.get(CollectedItem,'rec'); assert json.loads(record.detail_json)['legacy']=='keep'
    wrong=await client.post('/api/publish/warehouse/execute',json={**body,'freight_template':'不存在'})
    assert wrong.status_code==409
    assert not calls
    post={**body,'freight_template':'按地区'}
    a=(await client.post('/api/publish/warehouse/execute',json=post)).json()
    b=(await client.post('/api/publish/warehouse/execute',json=post)).json()
    assert (a['status'],a['target_item_id'])==('warehoused','100000000002'), a['message']
    assert b['status']=='already_warehoused', b['message']
    assert calls==['click',('verify','100000000002')]


@pytest.mark.asyncio
async def test_warehouse_prefers_platform_countries_and_handles_bad_json(
    setup_client,
):
    client, _, _, make = setup_client
    body = {'collected_item_id': 'rec', 'store_id': 's'}
    async with make() as db:
        store = await db.get(Store, 's')
        store.platforms = 'invalid json'
        store.platform_countries = '{"taobao": ["CN"]}'
        await db.commit()
    prepared = await client.post('/api/publish/warehouse/prepare', json=body)
    assert prepared.status_code == 200
    async with make() as db:
        store = await db.get(Store, 's')
        store.platform_countries = 'invalid json'
        await db.commit()
    rejected = await client.post('/api/publish/warehouse/prepare', json=body)
    assert rejected.status_code == 409


@pytest.mark.asyncio
async def test_execute_uses_defaults_for_the_prepared_store_and_category(
    setup_client, monkeypatch,
):
    from app.store_category_props_repo import save_store_category_props
    from app.taobao_publish import warehouse as w

    client, _, _, make = setup_client
    async with make() as db:
        await save_store_category_props(db, 's', '99', {'适用人群': ['成人']})
        await save_store_category_props(db, 's', '98', {'适用人群': ['儿童']})

    async def fill(_page, _item_id, source, freight, **options):
        if options.get('category_defaults') != {'适用人群': ['成人']}:
            raise w.CheckError('必填项适用人群不能为空')
        return {**source, 'freight_template': freight}

    monkeypatch.setattr(w, 'prepare_form', fill)
    body = {'collected_item_id': 'rec', 'store_id': 's'}
    prepared = await client.post('/api/publish/warehouse/prepare', json=body)
    assert prepared.status_code == 200, prepared.text
    response = await client.post(
        '/api/publish/warehouse/execute',
        json={**body, 'freight_template': '按地区'},
    )
    assert response.json()['status'] == 'warehoused', response.text


@pytest.mark.asyncio
async def test_execute_rechecks_source_edit_access_after_account_change(
    setup_client, monkeypatch,
):
    from app.taobao_publish import warehouse as w

    client, calls, _, _ = setup_client
    body = {'collected_item_id': 'rec', 'store_id': 's'}
    prepared = await client.post('/api/publish/warehouse/prepare', json=body)
    assert prepared.status_code == 200, prepared.text

    async def inaccessible_source(_context, item_id):
        return SellerEditPage(item_id, can_edit=False)

    monkeypatch.setattr(w, 'source_page', inaccessible_source)
    response = await client.post(
        '/api/publish/warehouse/execute',
        json={**body, 'freight_template': '按地区'},
    )

    assert response.status_code == 200, response.text
    result = response.json()
    assert result['status'] == 'precheck_failed', result
    assert '当前登录账号发生变化' in result['message']
    assert result['target_item_id'] is None
    assert not calls


@pytest.mark.asyncio
async def test_unknown_receipt_is_not_success_and_not_retried(setup_client,monkeypatch):
    from app.taobao_publish import warehouse as w
    client,calls,_,_=setup_client
    async def timeout(*args): calls.append('clicked'); raise TimeoutError()
    monkeypatch.setattr(w,'send_once',timeout)
    body={'collected_item_id':'rec','store_id':'s'}
    await client.post('/api/publish/warehouse/prepare',json=body)
    post={**body,'freight_template':'按地区'}
    for _ in range(2):
        res=await client.post('/api/publish/warehouse/execute',json=post)
        assert res.json()['status']=='awaiting_verification'
    assert calls==['clicked']


@pytest.mark.asyncio
async def test_refusal_before_the_click_is_a_precheck_failure_not_an_uncertain_submit(setup_client,monkeypatch):
    from app.taobao_publish import warehouse as w
    client,calls,_,_=setup_client
    async def refuse(*args): calls.append('refused'); raise w.NotSubmitted('页面变化')
    monkeypatch.setattr(w,'send_once',refuse)
    body={'collected_item_id':'rec','store_id':'s'}
    await client.post('/api/publish/warehouse/prepare',json=body)
    res=(await client.post('/api/publish/warehouse/execute',json={**body,'freight_template':'按地区'})).json()
    assert res['status']=='precheck_failed', res
    again=(await client.post('/api/publish/warehouse/prepare',json=body)).json()
    assert again.get('status') is None and again['record_id']==res['record_id'], again


@pytest.mark.asyncio
async def test_prepare_does_not_overwrite_shared_collected_images(setup_client, monkeypatch):
    client, _, routes, make = setup_client
    async with make() as db:
        rec = await db.get(CollectedItem, 'rec')
        rec.detail_json = json.dumps({
            'images': ['https://img.alicdn.com/ORIG.jpg'],
            'desc': {'images': ['https://img.alicdn.com/OD.jpg']},
        })
        await db.commit()
    snap = {'stock_rule': '付款减库存', 'price': '12', 'quantity': '3',
            'ship_from': '某市', 'ship_code': '1', 'weight_kg': '0.24',
            'category_id': '99', 'title': '示例', 'freight_template': '按地区',
            'dispatch_time': '48 小时', 'sku_rows': [[['1:1'], '12', '3', '']],
            'image_urls': ['https://img.alicdn.com/LIVE.jpg'],
            'originals': ['https://img.alicdn.com/LIVE.jpg']}
    public = {'title': '示例', 'category_id': '99', 'sku_count': 1, 'image_count': 1,
              'freight_template': '按地区', 'freight_options': ['按地区'],
              'ship_from': '某市', 'weight_kg': '0.24', 'dispatch_time': '48 小时'}

    async def live_read(*args):
        return None, dict(snap), dict(public), {
            'images': ['https://img.alicdn.com/LIVE.jpg'],
            'desc': {'images': ['https://img.alicdn.com/LD.jpg']},
        }

    monkeypatch.setattr(routes, '_read', live_read)
    res = await client.post(
        '/api/publish/warehouse/prepare',
        json={'collected_item_id': 'rec', 'store_id': 's'},
    )
    assert res.status_code == 200, res.text
    async with make() as db:
        rec = await db.get(CollectedItem, 'rec')
        detail = json.loads(rec.detail_json)
        assert detail['images'] == ['https://img.alicdn.com/ORIG.jpg']
        assert detail['desc']['images'] == ['https://img.alicdn.com/OD.jpg']


@pytest.mark.asyncio
async def test_confirm_not_created_unlocks_stuck_submitting(setup_client, monkeypatch):
    from app.taobao_publish import warehouse as w
    from app.taobao_publish import warehouse_ledger as ledger
    client, calls, _, make = setup_client

    async def crash(*args):
        calls.append('clicked')
        raise TimeoutError()

    monkeypatch.setattr(w, 'send_once', crash)
    body = {'collected_item_id': 'rec', 'store_id': 's'}
    await client.post('/api/publish/warehouse/prepare', json=body)
    await client.post('/api/publish/warehouse/execute', json={**body, 'freight_template': '按地区'})
    # Force the ledger into the crash-before-finish state.
    async with make() as db:
        rec = await db.get(CollectedItem, 'rec')
        store = await db.get(Store, 's')
        row = await ledger.get(db, ledger.key(rec, store))
        row.status = 'submitting'
        await db.commit()
    stuck = (await client.post('/api/publish/warehouse/prepare', json=body)).json()
    assert stuck['status'] == 'awaiting_verification'
    ok = await client.post('/api/publish/warehouse/confirm', json={**body, 'outcome': 'not_created'})
    assert ok.status_code == 200, ok.text
    assert ok.json()['status'] == 'precheck_failed'
    again = (await client.post('/api/publish/warehouse/prepare', json=body)).json()
    assert again.get('status') is None, again


@pytest.mark.asyncio
async def test_manual_resolution_after_timeout_allows_new_prepare(
    setup_client, monkeypatch
):
    from app.taobao_publish import warehouse as w

    client, _, _, _ = setup_client

    async def timeout(*args):
        raise TimeoutError()

    monkeypatch.setattr(w, 'send_once', timeout)
    body = {'collected_item_id': 'rec', 'store_id': 's'}
    await client.post('/api/publish/warehouse/prepare', json=body)
    pending = await client.post(
        '/api/publish/warehouse/execute',
        json={**body, 'freight_template': '按地区'},
    )
    assert pending.json()['status'] == 'awaiting_verification'
    confirmed = await client.post(
        '/api/publish/warehouse/confirm',
        json={**body, 'outcome': 'not_created'},
    )
    assert confirmed.json()['status'] == 'precheck_failed'
    prepared = await client.post('/api/publish/warehouse/prepare', json=body)
    assert prepared.json()['freight_template'] == '按地区'


@pytest.mark.asyncio
async def test_inflight_send_cannot_be_manually_released(
    setup_client, monkeypatch
):
    from app.taobao_publish import warehouse as w

    client, calls, _, _ = setup_client
    entered, release = asyncio.Event(), asyncio.Event()

    async def slow_send(*args):
        calls.append('sent')
        entered.set()
        await release.wait()
        return '100000000002', ''

    monkeypatch.setattr(w, 'send_once', slow_send)
    body = {'collected_item_id': 'rec', 'store_id': 's'}
    await client.post('/api/publish/warehouse/prepare', json=body)
    execute = {**body, 'freight_template': '按地区'}
    first = asyncio.create_task(
        client.post('/api/publish/warehouse/execute', json=execute)
    )
    try:
        await asyncio.wait_for(entered.wait(), 5)
        refusal = await client.post(
            '/api/publish/warehouse/confirm',
            json={**body, 'outcome': 'not_created'},
        )
        assert refusal.status_code == 409
    finally:
        release.set()
        result = await first
    assert result.json()['status'] == 'warehoused'
    again = await client.post('/api/publish/warehouse/execute', json=execute)
    assert again.json()['status'] == 'already_warehoused'
    assert calls.count('sent') == 1


@pytest.mark.asyncio
async def test_unreachable_warehouse_browser_reports_connection_failure(
    monkeypatch,
):
    from app.browser.base import BrowserSessionInfo
    from app.browser.manager import browser_manager
    from app.main_3_4.session_provider import CdpSucaiDriver
    from app.routers import warehouse as routes
    from app.taobao_publish import warehouse as w

    store = Store(id='s', name='示例', platforms='["taobao"]')
    monkeypatch.setattr(browser_manager, '_active_sessions', {
        store.id: BrowserSessionInfo(cdp_port=19223),
    })

    async def unreachable(**_kwargs):
        raise ConnectionRefusedError()

    monkeypatch.setattr(CdpSucaiDriver, 'connect', unreachable)
    with pytest.raises(w.CheckError, match='浏览器连接不上'):
        await routes._context(store, None)


@pytest.mark.asyncio
async def test_warehouse_confirmation_requires_operator(setup_client):
    from app.config import AI_BOT_ROLE
    client, _, _, _ = setup_client
    client._transport.app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(role=AI_BOT_ROLE)
    res = await client.post('/api/publish/warehouse/confirm', json={'store_id': 's', 'collected_item_id': 'rec', 'outcome': 'not_created'})
    assert res.status_code == 403


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['listing', 'check'])
async def test_prepare_reports_unreadable_seller_form_as_409(setup_client, monkeypatch, failure):
    from app.taobao_collect.seller_listing import SellerListingError
    from app.taobao_publish import warehouse as w
    client, _, routes, _ = setup_client

    async def unreadable(*args):
        if failure == 'listing':
            raise SellerListingError('seller edit form unavailable')
        raise w.CheckError('源商品的运费模板在当前店铺中不可用')

    monkeypatch.setattr(routes, '_read', unreadable)
    res = await client.post('/api/publish/warehouse/prepare',
                            json={'collected_item_id': 'rec', 'store_id': 's'})
    assert res.status_code == 409, res.text
    assert res.json()['detail']


@pytest.mark.asyncio
async def test_confirm_warehoused_requires_target_id_and_closes(setup_client, monkeypatch):
    from app.taobao_publish import warehouse as w
    client, _, _, _ = setup_client

    async def crash(*args):
        raise TimeoutError()

    monkeypatch.setattr(w, 'send_once', crash)
    body = {'collected_item_id': 'rec', 'store_id': 's'}
    await client.post('/api/publish/warehouse/prepare', json=body)
    await client.post('/api/publish/warehouse/execute', json={**body, 'freight_template': '按地区'})
    missing = await client.post('/api/publish/warehouse/confirm', json={**body, 'outcome': 'warehoused'})
    assert missing.status_code == 422
    ok = await client.post('/api/publish/warehouse/confirm', json={
        **body, 'outcome': 'warehoused', 'target_item_id': '100000000099',
    })
    assert ok.status_code == 200, ok.text
    assert ok.json()['status'] == 'warehoused'
    assert ok.json()['target_item_id'] == '100000000099'
    again = (await client.post('/api/publish/warehouse/execute', json={**body, 'freight_template': '按地区'})).json()
    assert again['status'] == 'already_warehoused'
