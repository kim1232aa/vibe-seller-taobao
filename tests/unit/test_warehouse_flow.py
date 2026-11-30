from types import SimpleNamespace

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models.base import Base
from app.models.collect_publish import CollectedItem, PublishRecord
from app.models.store import Store

pytestmark = pytest.mark.unit


def test_copy_cannot_submit_an_edit_page_or_another_item():
    from app.taobao_publish import warehouse as w

    base = 'https://item.upload.taobao.com/sell/v2/publish.htm'
    assert w.is_copy_url(base + '?itemId=100000000001&copyItem=true', '100000000001')
    for query in ('?itemId=100000000001', '?itemId=100000000001&copyItem=false',
                  '?itemId=100000000002&copyItem=true',
                  '?itemId=100000000001&itemId=100000000002&copyItem=true'):
        assert not w.is_copy_url(base + query, '100000000001')
    assert not w.is_copy_url(base.replace('https:', 'http:') + '?itemId=100000000001&copyItem=true', '100000000001')


def test_new_id_must_come_from_creation_not_an_echo_of_the_source():
    from app.taobao_publish import warehouse as w

    src, dst = '100000000001', '100000000002'
    assert w.receipt_item({'success': True, 'data': {'itemId': dst}}, src) == dst
    for body in ({'success': True, 'data': {'itemId': src}},
                 {'success': False, 'data': {'itemId': dst}},
                 {'sourceId': dst}, {'data': {'itemId': [dst]}},
                 {'success': True, 'data': {'itemId': dst, 'itemNewId': '100000000003'}}):
        assert w.receipt_item(body, src) is None


def test_readback_of_same_sku_count_with_changed_price_is_not_a_match():
    from app.taobao_publish import warehouse as w

    a = {'title': '样品', 'category_id': '42', 'freight_template': '区域模板',
         'ship_from': '某市', 'ship_code': '001', 'weight_kg': '0.24',
         'dispatch_time': '48小时内发货', 'stock_rule': '付款减库存',
         'sku_rows': [[['p:v'], '19.90', 20, 'w1']], 'quantity': '20',
         'image_urls': ['https://img.alicdn.com/mock/a.jpg'], 'price': '19.90'}
    assert not w.differences(a, dict(a), '区域模板', images=True)
    assert w.differences(a, {**a, 'sku_rows': [[['p:v'], '29.90', 20, 'w1']]}, '区域模板', images=True)
    assert w.differences(a, {**a, 'freight_template': '全国包邮'}, '区域模板', images=True)
    assert w.differences(a, {**a, 'image_urls': []}, '区域模板', images=True)


@pytest.mark.asyncio
async def test_a_restart_cannot_resubmit_an_uncertain_warehouse_attempt():
    from app.taobao_publish import warehouse_ledger as ledger

    engine = create_async_engine('sqlite+aiosqlite:///:memory:')
    async with engine.begin() as c:
        await c.run_sync(Base.metadata.create_all)
    make_session = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with make_session() as db:
            rec = CollectedItem(id='sample', platform='taobao', item_id='100000000001',
                                source_url='https://example.com/item', canonical_url='https://example.com/item')
            st = Store(id='store-example', name='示例店')
            db.add_all([rec, st]); await db.commit()
            first = await ledger.prepare(db, rec, st, {'freight_options': ['区域模板'], 'snapshot': 'A'})
            claimed = await ledger.claim(db, first.id, 'A')
            assert claimed
        async with make_session() as db:
            rec = await db.get(CollectedItem, 'sample'); st = await db.get(Store, 'store-example')
            second = await ledger.prepare(db, rec, st, {'freight_options': ['区域模板'], 'snapshot': 'B'})
            assert second.id == first.id
            assert not await ledger.claim(db, second.id, 'A')
            assert second.status not in {'prepared', 'warehoused'}
            await ledger.finish(db, second.id, 'awaiting_verification', '请查仓库，不要再发', '100000000002')
            assert not await ledger.claim(db, second.id, 'A')
            assert (await db.get(PublishRecord, first.id)).target_item_id == '100000000002'
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_an_old_preview_cannot_claim_reprepared_product():
    from app.taobao_publish import warehouse_ledger as ledger

    engine = create_async_engine('sqlite+aiosqlite:///:memory:')
    async with engine.begin() as c:
        await c.run_sync(Base.metadata.create_all)
    make_session = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with make_session() as db:
            rec = CollectedItem(id='sample', platform='taobao', item_id='100000000001')
            st = Store(id='store-example', name='示例店');db.add_all([rec, st]);await db.commit()
            first = await ledger.prepare(db, rec, st, {'snapshot': 'A'})
            await ledger.prepare(db, rec, st, {'snapshot': 'B'})
            assert not await ledger.claim(db, first.id, 'A')
            assert await ledger.claim(db, first.id, 'B')
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_warehouse_reports_native_category_error_before_upload(monkeypatch):
    from app.taobao_publish import warehouse as w
    from app.taobao_publish import warehouse_images

    item_id = '100000000001'
    image = 'https://img.alicdn.com/example.jpg'
    form = {
        'freight_template': '示例模板', 'shelf': ['放入仓库'],
        'originals': [image], 'image_urls': [image],
    }
    uploads = []
    page = SimpleNamespace(
        url=f'{w.TAOBAO_V2_PUBLISH_URL}?copyItem=true&itemId={item_id}',
    )

    async def read_snapshot(_page):
        return form

    async def select_shelf(_page):
        pass

    async def evaluate(_script, scope=None):
        if scope in ('catProp', None):
            return ['必填项适用人群不能为空']
        return []

    async def upload(_page, urls, _dimensions):
        uploads.extend(urls)

    page.evaluate = evaluate
    monkeypatch.setattr(w, 'snapshot', read_snapshot)
    monkeypatch.setattr(w, 'select_instock', select_shelf)
    monkeypatch.setattr(warehouse_images, 'fill_main_images', upload)
    with pytest.raises(w.CheckError, match='必填项适用人群不能为空'):
        await w.prepare_form(page, item_id, form, '示例模板')
    assert uploads == []


@pytest.mark.asyncio
async def test_warehouse_copy_fills_only_a_blank_verified_category_default(
    monkeypatch,
):
    from playwright.async_api import async_playwright

    from app.taobao_publish import warehouse as w
    from app.taobao_publish import warehouse_images

    item_id = '100000000001'
    image = 'https://img.alicdn.com/example.jpg'
    form = {
        'freight_template': '示例模板', 'shelf': ['放入仓库'],
        'originals': [image], 'image_urls': [image],
    }
    selected = {'value': 101, 'text': '成人'}
    existing = [{'value': 102, 'text': '通用'}]

    async def read_snapshot(_page):
        return form

    async def no_io(*_args):
        pass

    monkeypatch.setattr(w, 'snapshot', read_snapshot)
    monkeypatch.setattr(w, 'select_instock', no_io)
    monkeypatch.setattr(warehouse_images, 'fill_main_images', no_io)
    copy_url = f'{w.TAOBAO_V2_PUBLISH_URL}?copyItem=true&itemId={item_id}'
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            context = await browser.new_context(service_workers='block')

            async def offline_route(route):
                if route.request.url == copy_url:
                    await route.fulfill(body='<div id="sell-field-catProp"></div>',
                                        content_type='text/html; charset=utf-8')
                else:
                    await route.abort()

            await context.route('**/*', offline_route)
            page = await context.new_page()
            await page.goto(copy_url)
            await page.evaluate('''({selected, existing}) => {
                const values = {'p-81': [], 'p-82': existing, 'p-83': [], 'p-84': []};
                const props = {name: 'catProp', value: values, dataSource: [
                    {name: 'p-81', label: '适用人群', required: true, uiType: 'checkbox', dataSource: [selected, ...existing]},
                    {name: 'p-82', label: '用途', required: true, uiType: 'checkbox', dataSource: [selected, ...existing]},
                    {name: 'p-83', label: '适用对象', required: true, uiType: 'checkbox', dataSource: [selected, ...existing]},
                    {name: 'p-84', label: '示例属性', required: true, uiType: 'checkbox', dataSource: [selected]},
                ]};
                const component = {
                    getData: () => props,
                    setProps: patch => Object.assign(props, patch),
                };
                document.getElementById('sell-field-catProp').__reactFiber$test = {
                    memoizedProps: props,
                };
                window.GlobalStore = {engine: {
                    getComponent: name => name === 'catProp' ? component : null,
                    getModels: () => ({catProp: props.value}),
                }};
            }''', {'selected': selected, 'existing': existing})
            await w.prepare_form(
                page, item_id, form, '示例模板',
                source_category={'p-83': existing},
                category_defaults={
                    '适用人群': ['成人'], 'p-82': ['成人'],
                    'p-83': ['成人'], 'p-84': ['无此选项'],
                },
            )
            actual = await page.evaluate(
                "() => GlobalStore.engine.getModels('formValues').catProp"
            )
            assert actual == {
                'p-81': [selected], 'p-82': existing, 'p-83': [], 'p-84': [],
            }
        finally:
            await browser.close()


def test_live_v2_global_message_success_url_extracts_created_primary_id():
    from app.taobao_publish import warehouse as w

    src, dst = '100000000001', '100000000002'
    ok_body = {
        'models': {
            'globalMessage': {
                'type': 'success',
                'successUrl': f'success.htm?primaryId={dst}&catId=123456&isEdit=false&pageStyle=',
            }
        }
    }
    assert w.receipt_item(ok_body, src) == dst
    for bad in (
        {'models': {'globalMessage': {'type': 'error', 'successUrl': f'success.htm?primaryId={dst}&isEdit=false'}}},
        {'models': {'globalMessage': {'type': 'success', 'successUrl': f'success.htm?primaryId={dst}&isEdit=true'}}},
        {'models': {'globalMessage': {'type': 'success', 'successUrl': f'success.htm?primaryId={src}&isEdit=false'}}},
        {'models': {'globalMessage': {'type': 'success', 'successUrl': f'other.htm?primaryId={dst}&isEdit=false'}}},
        {'models': {'globalMessage': {'type': 'success', 'successUrl': f'success.htm?primaryId={dst}&primaryId=100000000003&isEdit=false'}}},
    ):
        assert w.receipt_item(bad, src) is None
