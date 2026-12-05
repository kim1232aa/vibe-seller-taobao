"""Real Chromium against an intercepted fixture; no external traffic."""

from playwright.async_api import async_playwright
import pytest

from app.item_manage.browser_gateway import BrowserItemGateway
from app.item_manage.errors import ItemManageError

pytestmark = pytest.mark.unit

HTML = """<!doctype html><html><head><meta charset="utf-8"></head><body>
<div role="tablist">
<button role="tab" aria-selected="true" onclick="scope='on_sale';render()">出售中</button>
<button role="tab" aria-selected="false" onclick="scope='inventory';render()">仓库中</button>
<button role="tab" aria-selected="false" onclick="scope='recycle';render()">回收站</button>
</div>
<input aria-label="商品ID" placeholder="商品ID" id="query">
<button onclick="render()">搜索</button>
<table><thead><tr><th></th><th>商品标题</th><th>价格</th><th>库存</th></tr></thead>
<tbody></tbody></table><span id="empty" hidden>暂无商品</span>
<button onclick="apply('inventory')">批量下架</button>
<button onclick="apply('on_sale')">批量上架</button>
<button onclick="apply('recycle')">批量删除</button>
<button onclick="apply('inventory')">恢复到仓库</button>
<script>
let scope='on_sale'; let writes=[];
const items=[{id:'100000000001',title:'widget-006',scope:'on_sale'},
             {id:'100000000002',title:'widget-007',scope:'on_sale'}];
function render(){
 document.querySelectorAll('[role=tab]').forEach((el,i)=>el.setAttribute(
   'aria-selected',String(['on_sale','inventory','recycle'][i]===scope)));
 const shown=items.filter(i=>i.scope===scope&&(!query.value||i.id===query.value));
 document.querySelector('tbody').innerHTML=shown.map(i=>`<tr data-item-id="${i.id}">
 <td><input type="checkbox"></td><td><a href="https://item.taobao.com/item.htm?id=${i.id}">
 ${i.title}</a> 商品ID：${i.id}</td><td>10.00</td><td>5</td></tr>`).join('');
 document.querySelector('#empty').hidden=shown.length>0;
}
function apply(target){
 const ids=[...document.querySelectorAll('tbody tr')].filter(r=>r.querySelector('input').checked)
   .map(r=>r.dataset.itemId);
 writes.push(ids); items.filter(i=>ids.includes(i.id)).forEach(i=>i.scope=target);render();
}
render();
</script></body></html>"""


@pytest.fixture
async def browser_page():
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        context = await browser.new_context()
        await context.route(
            '**/*',
            lambda route: route.fulfill(
                status=200, content_type='text/html', body=HTML
            ),
        )
        page = await context.new_page()
        await page.goto(
            'https://myseller.taobao.com/home.htm/SellManage/on_sale'
        )
        yield page
        await context.close()
        await browser.close()


async def test_bulk_page_action_clears_other_selection_and_reads_target(
    browser_page,
):
    gateway = BrowserItemGateway(browser_page)
    listing = await gateway.list_items('on_sale')
    assert [i.item_id for i in listing] == ['100000000001', '100000000002']
    await browser_page.locator('tbody input').last.check()
    await gateway.apply('down', [listing[0]])
    assert await browser_page.evaluate('writes') == [['100000000001']]
    after = await gateway.read_item('100000000001', 'inventory')
    assert after.title == 'widget-006'
    assert after.scope == 'inventory'
    assert await gateway.read_item('100000000002', 'on_sale') is not None


async def test_recycle_is_observed_and_recovery_returns_to_inventory(
    browser_page,
):
    gateway = BrowserItemGateway(browser_page)
    item = await gateway.read_item('100000000001', 'on_sale')
    await gateway.apply('delete', [item])
    deleted = await gateway.read_item(item.item_id, 'recycle')
    assert deleted is not None
    await gateway.apply('restore', [deleted])
    assert await gateway.read_item(item.item_id, 'inventory') is not None
    assert await browser_page.evaluate('writes') == [
        ['100000000001'],
        ['100000000001'],
    ]


async def test_visible_challenge_stops_before_any_click(browser_page):
    await browser_page.evaluate("""() => {
      const el=document.createElement('div'); el.id='nc_1_wrapper';
      el.textContent='验证码'; document.body.append(el);
    }""")
    with pytest.raises(ItemManageError, match='human_required'):
        await BrowserItemGateway(browser_page).list_items('on_sale')
    assert await browser_page.evaluate('writes') == []


async def test_duplicate_dom_identity_is_rejected(browser_page):
    await browser_page.evaluate("""() => {
      const row=document.querySelector('tbody tr');
      row.parentElement.append(row.cloneNode(true));
    }""")
    with pytest.raises(ItemManageError, match='ambiguous_items'):
        await BrowserItemGateway(browser_page).list_items('on_sale')


async def test_ambiguous_bulk_button_does_not_submit(browser_page):
    gateway = BrowserItemGateway(browser_page)
    item = await gateway.read_item('100000000001', 'on_sale')
    await browser_page.evaluate("""() => {
      const el=[...document.querySelectorAll('button')].find(x=>x.textContent==='批量下架');
      el.parentElement.append(el.cloneNode(true));
    }""")
    with pytest.raises(ItemManageError, match='control_unavailable'):
        await gateway.apply('down', [item])
    assert await browser_page.evaluate('writes') == []


async def test_waits_for_initial_spa_render_before_reading_items(browser_page):
    await browser_page.evaluate("""() => {
      document.querySelector('[role=tablist]').hidden=true;
      document.querySelector('table').hidden=true;
      setTimeout(()=>{
        document.querySelector('[role=tablist]').hidden=false;
        document.querySelector('table').hidden=false;
      },100);
    }""")
    items = await BrowserItemGateway(browser_page).list_items('on_sale')
    assert [i.item_id for i in items] == ['100000000001', '100000000002']
