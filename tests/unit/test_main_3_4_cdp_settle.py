"""Exercise all_sucai's injected JavaScript against offline DOM timelines."""

from __future__ import annotations

import asyncio
import json
import subprocess
from typing import Any

import pytest

from app.main_3_4.cdp_driver import CdpDriverError, CdpSucaiDriver
from app.main_3_4.scan_transport import scan_store_inventory
from tests.unit.test_main_3_4_wiring_helpers import FakePage

pytestmark = pytest.mark.unit

_START_URL = 'https://qn.taobao.test/home.htm/SellManage/all_sucai'
_PAGE_1 = f'{_START_URL}?current=1&pageSize=4'
_PAGE_2 = f'{_START_URL}?current=2&pageSize=4'

_DOM_HARNESS_JS = """
const vm = require('node:vm');
const fs = require('node:fs');
const {script, frames} = JSON.parse(fs.readFileSync(0, 'utf8'));
const results = frames.map(frame => {
  const pagination = { innerText: `共 ${frame.total} 件商品` };
  const rows = frame.rows.map(([width, id]) => {
    const cells = Array.from({length: width}, (_, index) => ({
      innerText: index === 1 && id ? `Acme widget\\nID：${id}` : '',
      querySelector: () => null,
      querySelectorAll: () => [],
    }));
    return { querySelectorAll: s => s === 'td' ? cells : [] };
  });
  const loadingTip = {
    getClientRects: () => frame.loading === 'hidden' ? [] : [{}],
  };
  const node = {
    innerText: pagination.innerText,
    querySelectorAll: selector => {
      if (selector === '.next-loading-tip') {
        return frame.loading ? [loadingTip] : [];
      }
      if (selector === 'table tbody tr') return rows;
      if (selector.includes('.next-pagination-item')) {
        return frame.active ? [{ innerText: String(frame.active) }] : [];
      }
      if (selector.startsWith('.next-pagination')) return [pagination];
      return [];
    },
  };
  const context = {
    URL,
    window: { location: new URL(frame.href) },
    getComputedStyle: () => ({ visibility: 'visible' }),
    document: {
      body: { innerText: pagination.innerText },
      querySelector: selector => selector === '#icestarkNode' ? node : null,
    },
  };
  const result = vm.runInNewContext(script, context);
  return typeof result === 'function' ? result() : result;
});
console.log(JSON.stringify(results));
"""


def _dom(
    total: int,
    *rows: tuple[int, str | None],
    loading: str = '',
    active: int | None = None,
) -> dict[str, Any]:
    return {'total': total, 'rows': rows, 'loading': loading, 'active': active}


class _JsTimelinePage(FakePage):
    def __init__(self, timelines: dict[str, list[dict[str, Any]]]) -> None:
        super().__init__(url=next(iter(timelines)))
        self._timelines = timelines
        self._dom_index = 0

    async def _run_js(
        self, script: str, frames: list[dict[str, Any]]
    ) -> list[Any]:
        proc = await asyncio.to_thread(
            subprocess.run,
            ['node', '-e', _DOM_HARNESS_JS],
            input=json.dumps({
                'script': script,
                'frames': [{'href': self.url, **frame} for frame in frames],
            }),
            capture_output=True,
            encoding='utf-8',
            check=True,
        )
        return json.loads(proc.stdout)

    async def wait_for_function(self, script: str, *, timeout: int) -> bool:
        results = await self._run_js(script, self._timelines[self.url])
        for self._dom_index, ready in enumerate(results):
            if ready:
                return True
        raise TimeoutError(f'wait_for_function timed out after {timeout}ms')

    async def evaluate(self, script: str) -> Any:
        frame = self._timelines[self.url][self._dom_index]
        return (await self._run_js(script, [frame]))[0]


async def test_cdp_inventory_waits_for_real_second_page() -> None:
    first_rows = [(5, f'widget-{i:03d}') for i in range(1, 5)]
    last_rows = [(5, f'widget-{i:03d}') for i in range(5, 9)]
    page = _JsTimelinePage({
        _PAGE_1: [_dom(8, *first_rows, active=1)],
        _PAGE_2: [
            _dom(8, (1, None), active=2),
            _dom(8, *first_rows, active=1),
            _dom(8, *first_rows, active=2),
            _dom(8, *last_rows[:1], active=2),
            _dom(8, *last_rows, loading='hidden', active=2),
        ],
    })

    result = await scan_store_inventory(CdpSucaiDriver(page), start_url=_PAGE_1)

    assert result.ok, result.error
    assert [item.item_id for item in result.items] == [
        f'widget-{i:03d}' for i in range(1, 9)
    ]
    assert result.pagination is not None
    assert result.pagination.total_items == 8
    assert result.pagination.current_page == 2
    assert not result.pagination.has_next_page


@pytest.mark.parametrize(
    ('frame', 'evidence'),
    [
        (_dom(0, loading='visible'), 'loading=True'),
        (_dom(1, (4, 'widget-001')), 'cells=4'),
        (_dom(2, (5, 'widget-001')), 'expected_rows=2'),
        (_dom(1, (5, None)), 'product_rows=0'),
        (
            _dom(2, (5, 'widget-001'), (5, 'widget-001')),
            'product_rows=1',
        ),
    ],
    ids=[
        'loading-empty',
        'wrong-width',
        'incomplete',
        'missing-id',
        'duplicate',
    ],
)
async def test_cdp_reports_unsettled_dom_on_reload(
    frame: dict[str, Any], evidence: str
) -> None:
    driver = CdpSucaiDriver(_JsTimelinePage({_PAGE_1: [frame]}))

    with pytest.raises(CdpDriverError, match=evidence) as exc_info:
        await driver.reload()

    assert exc_info.value.action == 'settle_all_sucai'
    assert f'active_page={frame["active"]}' in str(exc_info.value)
    assert f'placeholder={bool(frame["rows"] == [(1, None)])}' in str(exc_info.value)
    if evidence == 'cells=4':
        assert exc_info.value.cause is None
        assert 'unexpected table' in str(exc_info.value)
    else:
        assert isinstance(exc_info.value.cause, TimeoutError)


async def test_cdp_accepts_empty_store_after_loading_finishes() -> None:
    page = _JsTimelinePage({
        _START_URL: [_dom(0, loading='visible'), _dom(0, loading='hidden')],
    })

    await CdpSucaiDriver(page).open_page(_START_URL)

    assert page._dom_index == 1
