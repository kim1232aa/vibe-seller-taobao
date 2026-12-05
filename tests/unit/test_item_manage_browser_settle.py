"""A changed tab label must not relabel stale source rows as target data."""

import pytest

from app.item_manage.browser_gateway import BrowserItemGateway
from tests.unit import test_item_manage_browser as browser_fixtures

browser_page = browser_fixtures.browser_page
pytestmark = pytest.mark.unit


async def test_waits_for_scope_data_before_accepting_a_readback(browser_page):
    gateway = BrowserItemGateway(browser_page)
    await browser_page.evaluate("""() => {
      const tab=document.querySelectorAll('[role=tab]')[1];
      tab.onclick=()=>{
        scope='inventory';
        document.querySelectorAll('[role=tab]').forEach((el,i)=>
          el.setAttribute('aria-selected',String(i===1)));
        setTimeout(render,100);
      };
    }""")
    # These products remain on sale; the inventory tab is actually empty.
    result = await gateway.read_item('100000000001', 'inventory')
    assert result is None
