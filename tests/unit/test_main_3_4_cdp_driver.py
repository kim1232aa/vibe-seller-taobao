"""Offline unit tests for CdpSucaiDriver (fake Playwright/CDP, zero network)."""

from __future__ import annotations

import ast
from pathlib import Path
import re
import sys
from typing import Any

import pytest

from app.main_3_4.cdp_driver import CdpDriverError, CdpSucaiDriver
from app.main_3_4.qianniu_spec import (
    ALL_SUCAI_ROUTE_SPEC,
    VERIFIED_ALL_SUCAI_ROUTE,
)
from app.main_3_4.scan_transport import (
    CdpScanDriver,
    adapt_scan_driver,
    scan_store_inventory,
)
from app.main_3_4.scanner import (
    ALL_SUCAI_SCAN_JS,
    QianniuScanTransport,
    ScanErrorCode,
)
from app.main_3_4.sucai_steps import (
    SELECTOR_IFRAME_SUBSTRING,
    SucaiPageDriver,
)
from app.main_3_4.sucai_transport import SucaiWritebackTransport
from app.main_3_4.writeback import VerifiedSession, WriteExecutionResult
from tests.unit.test_main_3_4_wiring_helpers import (
    CDN_BASE,
    ITEM_1 as ITEM_ID,
    FakeBrowser,
    FakeContext,
    FakeFileChooser,
    FakeFrame,
    FakeLocator,
    FakePage,
    FakePlaywright,
    make_writeback_cdp_driver,
)

pytestmark = pytest.mark.unit


def _eval_settle_script_on_dom(script: str, dom: dict[str, Any]) -> bool:
    """Evaluate ``_ALL_SUCAI_SETTLE_JS`` semantics against a fake DOM frame."""
    href = str(dom.get('href') or '')
    if any(
        host in href
        for host in (
            'login.taobao.com',
            'loginmyseller.taobao.com',
            'login.m.taobao.com',
        )
    ) or dom.get('has_login'):
        return True
    if not dom.get('has_icestark'):
        return False

    pag_text = str(dom.get('pagination_text') or '')
    pag_match = re.search(r'共\s*(\d+)\s*件商品', pag_text)
    raw_rows = list(dom.get('row_td_counts') or ())

    # Distinguish new cell-consistent predicate from legacy OR predicate.
    if 'querySelectorAll("td")' in script:
        if not pag_match:
            return False
        total = int(pag_match.group(1))
        counts = [c for c in raw_rows if c > 0]
        if total == 0:
            return len(counts) == 0
        if len(counts) < 1:
            return False
        first = counts[0]
        if first < 2:
            return False
        return all(c == first for c in counts)

    return ('共' in pag_text and '件商品' in pag_text) or len(raw_rows) > 0


class FakeTimelinePage(FakePage):
    """FakePage whose DOM advances across ``wait_for_function`` polls."""

    def __init__(self, timeline: list[dict[str, Any]], **kwargs: Any) -> None:
        self._timeline = list(timeline)
        self._dom_idx = 0
        self.settle_timeouts: list[int] = []
        super().__init__(eval_handler=self._eval_dom, **kwargs)

    @property
    def current_dom(self) -> dict[str, Any]:
        return self._timeline[self._dom_idx]

    def _eval_dom(self, script: str) -> Any:
        dom = self.current_dom
        if 'cell_counts' in script or 'has_icestark' in script:
            counts = [c for c in dom.get('row_td_counts', ()) if c > 0]
            pag_m = re.search(
                r'共\s*(\d+)\s*件商品', str(dom.get('pagination_text') or '')
            )
            return {
                'has_icestark': bool(dom.get('has_icestark')),
                'rows': len(counts),
                'raw_rows': len(dom.get('row_td_counts', ())),
                'cells': counts[0] if counts else 0,
                'cell_counts': counts[:10],
                'pagination': pag_m.group(0) if pag_m else '',
                'href': dom.get('href', self.url),
            }
        if script == ALL_SUCAI_SCAN_JS:
            if dom.get('has_login'):
                return {'error': 'LOGIN_REQUIRED', 'evidence': 'login wall'}
            if not dom.get('has_icestark'):
                return {
                    'error': 'PAGE_SHAPE_UNEXPECTED',
                    'evidence': 'Missing #icestarkNode',
                }
            rows = []
            for r_idx, td_cnt in enumerate(dom.get('row_td_counts', ())):
                if td_cnt == 0:
                    continue
                if td_cnt != 5:
                    return {
                        'error': 'PAGE_SHAPE_UNEXPECTED',
                        'evidence': (
                            f'Row {r_idx} has {td_cnt} td cells, '
                            'expected 5 cells (td[0..4])'
                        ),
                    }
                item_num = 100000000001 + r_idx
                rows.append({
                    'td_count': 5,
                    'td1_text': f'Acme Item {r_idx + 1}\nID:{item_num}',
                    'td2_images': [
                        f'{CDN_BASE}/src_{r_idx}.jpg_320x320q80_.webp'
                    ],
                    'td3_images': [],
                    'td3_empty_count': 5,
                    'td4_text': '发布',
                })
            return {
                'page_url': dom.get('href', self.url),
                'pagination_text': dom.get('pagination_text', ''),
                'rows': rows,
            }
        return ''

    async def wait_for_function(self, script: str, *, timeout: int = 0) -> bool:
        self.settle_timeouts.append(timeout)
        while True:
            if _eval_settle_script_on_dom(script, self.current_dom):
                return True
            if self._dom_idx + 1 < len(self._timeline):
                self._dom_idx += 1
            else:
                raise TimeoutError(
                    f'wait_for_function timed out after {timeout}ms'
                )


def test_playwright_not_imported_at_module_top_level(monkeypatch) -> None:
    root = Path(__file__).resolve().parents[2] / 'app' / 'main_3_4'
    for name in ('cdp_driver.py', 'session_provider.py', 'wiring.py'):
        src = (root / name).read_text(encoding='utf-8')
        tree = ast.parse(src)
        for node in tree.body:
            if isinstance(node, ast.Import):
                assert all(
                    not a.name.startswith('playwright') for a in node.names
                ), f'Top-level playwright import in {name}'
            elif isinstance(node, ast.ImportFrom):
                assert not (node.module or '').startswith('playwright'), (
                    f'Top-level playwright import in {name}'
                )

    monkeypatch.setitem(sys.modules, 'playwright', None)
    monkeypatch.setitem(sys.modules, 'playwright.async_api', None)
    driver = CdpSucaiDriver(FakePage())
    assert isinstance(driver, SucaiPageDriver)
    assert isinstance(driver, CdpScanDriver)
    assert isinstance(adapt_scan_driver(driver), QianniuScanTransport)


async def test_connect_over_cdp_lifecycle_and_errors() -> None:
    existing_tab = FakePage(url='https://myseller.taobao.test/home')
    ctx = FakeContext(pages=[existing_tab])
    browser = FakeBrowser(contexts=[ctx])
    pw = FakePlaywright(browser)

    drv = await CdpSucaiDriver.connect(
        cdp_port=9222, playwright_factory=lambda: pw
    )
    assert pw.endpoints == ['http://127.0.0.1:9222']
    assert len(ctx.pages) == 2
    await drv.close()
    assert drv.page.closed is True
    assert existing_tab.closed is False
    assert browser.closed is True
    assert pw.stopped is True

    # Single-tab context (Ziniao keep_last_page invariant): do not close sole tab.
    sole_ctx = FakeContext(pages=[])
    sole_browser = FakeBrowser(contexts=[sole_ctx])
    sole_pw = FakePlaywright(sole_browser)
    sole_drv = await CdpSucaiDriver.connect(
        cdp_port=9223, playwright_factory=lambda: sole_pw
    )
    await sole_drv.close()
    assert sole_drv.page.closed is False
    assert sole_browser.closed is True
    assert sole_pw.stopped is True

    # Invalid port and connect failures clean up and raise CdpDriverError.
    with pytest.raises(CdpDriverError, match='99999'):
        await CdpSucaiDriver.connect(
            cdp_port=99999, playwright_factory=lambda: pw
        )

    bad_pw = FakePlaywright(connect_error=OSError('refused'))
    with pytest.raises(CdpDriverError, match='127.0.0.1:9224'):
        await CdpSucaiDriver.connect(
            cdp_port=9224, playwright_factory=lambda: bad_pw
        )
    assert bad_pw.stopped is True


async def test_driver_methods_happy_and_failure_raise_selector_context(
    tmp_path: Path,
) -> None:
    clicks: list[str] = []
    chooser = FakeFileChooser()
    frame = FakeFrame(
        'https://market.m.taobao.com/app/crs-qn/sucai-selector-ng/index',
        locators={
            'text=本地上传': FakeLocator(
                count_val=1, click_log=clicks, label='frame:local_upload'
            ),
            '.image-card': FakeLocator(
                count_val=2, click_log=clicks, label='frame:card'
            ),
        },
        text_locators={
            '1 个文件上传成功': FakeLocator(count_val=1, label='upload_ok'),
        },
        eval_handler=lambda s: 'frame-ok' if 'return' in s else {'ok': True},
    )

    row_loc = FakeLocator(
        count_val=1,
        click_log=clicks,
        label='row',
        child_factory=lambda lbl: FakeLocator(
            count_val=1, click_log=clicks, label=lbl
        ),
    )

    def _row_lookup(pattern: Any) -> FakeLocator:
        if pattern is not None and pattern.search(f'Item Title\nID:{ITEM_ID}'):
            if pattern.search(f'ID:{ITEM_ID}0'):
                return FakeLocator(count_val=2)
            return row_loc
        return FakeLocator(count_val=0)

    page = FakePage(
        locators={
            f'{ALL_SUCAI_ROUTE_SPEC.row_selector}::has_text': _row_lookup,
            '.missing': FakeLocator(
                count_val=0,
                wait_error=TimeoutError('missing'),
                label='.missing',
            ),
            '.multi': FakeLocator(count_val=1, label='.multi'),
        },
        text_locators={
            '选择图片': FakeLocator(count_val=1, label='dialog'),
        },
        frames=[frame],
        chooser=chooser,
        eval_handler=lambda s: 42 if s == '1+41' else {'page': True},
    )

    drv = CdpSucaiDriver(page, timeout_ms=200, poll_interval_s=0.01)

    await drv.open_page(ALL_SUCAI_ROUTE_SPEC.page_url)
    assert page.url == ALL_SUCAI_ROUTE_SPEC.page_url
    await drv.wait('#icestarkNode')
    assert '#icestarkNode' in page.seen_selectors
    await drv.wait(1)

    row = await drv.find_row_by_item_id(ITEM_ID)
    assert row is not None
    await drv.click('td[3] .image-empty', scope=row)
    assert 'row[0]>td:nth-child(4) .image-empty[0]' in clicks

    got_frame = await drv.frame_by_url_substring(SELECTOR_IFRAME_SUBSTRING)
    assert got_frame is frame

    img = tmp_path / f'1_{ITEM_ID}_1.jpg'
    img.write_bytes(b'jpg')
    assert await drv.set_file_chooser_files(
        'text=本地上传', [str(img)], scope=frame
    )
    assert chooser.files == [str(img)]
    assert await drv.wait_for_text('1 个文件上传成功', scope=frame) is True
    assert await drv.wait_for_text('选择图片') is True
    await drv.click('.image-card', scope=frame, index=1)
    assert 'frame:card[1]' in clicks
    assert await drv.evaluate('1+41') == 42
    assert await drv.evaluate('return 1', scope=frame) == 'frame-ok'
    await drv.reload()
    assert 'reload' in page.events

    # Every failure raises CdpDriverError with selector/target context.
    with pytest.raises(CdpDriverError, match='999999'):
        await drv.find_row_by_item_id('999999')
    with pytest.raises(CdpDriverError, match=r'\.missing'):
        await drv.click('.missing')
    with pytest.raises(CdpDriverError, match=r'\.multi'):
        await drv.click('.multi', index=3)
    with pytest.raises(CdpDriverError, match='missing-frame'):
        await drv.frame_by_url_substring('missing-frame')
    with pytest.raises(CdpDriverError, match='text=不存在文本'):
        await drv.wait_for_text('不存在文本', timeout_ms=50)
    with pytest.raises(CdpDriverError, match='text=本地上传'):
        await drv.set_file_chooser_files('text=本地上传', [])
    with pytest.raises(CdpDriverError, match='no_such_trigger'):
        await drv.set_file_chooser_files('no_such_trigger', [str(img)])
    with pytest.raises(CdpDriverError, match='bad_js'):
        await CdpSucaiDriver(
            FakePage(
                eval_handler=lambda _s: (_ for _ in ()).throw(
                    RuntimeError('eval boom')
                )
            )
        ).evaluate('bad_js()')
    with pytest.raises(CdpDriverError, match='https://bad.test'):
        await CdpSucaiDriver(
            FakePage(goto_error=RuntimeError('net error'))
        ).open_page('https://bad.test')
    with pytest.raises(CdpDriverError, match='502'):
        await CdpSucaiDriver(FakePage(goto_status=502)).open_page(
            'https://err.test'
        )
    with pytest.raises(CdpDriverError, match='page.reload'):
        await CdpSucaiDriver(
            FakePage(reload_error=RuntimeError('crashed'))
        ).reload()
    with pytest.raises(CdpDriverError, match='#missing-node'):
        await CdpSucaiDriver(
            FakePage(wait_selector_error=TimeoutError('timeout'))
        ).wait('#missing-node')


async def test_cdp_driver_drives_sucai_transport_end_to_end(
    tmp_path: Path,
) -> None:
    """Smoke-check CdpSucaiDriver under real SucaiWritebackTransport."""
    img_path = tmp_path / f'1_{ITEM_ID}_1.jpg'
    img_path.write_bytes(b'jpg')
    uploaded_src = f'{CDN_BASE}/O1CN01slot1_!!{ITEM_ID}.jpg'
    driver, page, chooser = make_writeback_cdp_driver(
        item_id=ITEM_ID, uploaded_src=uploaded_src
    )
    transport = SucaiWritebackTransport(driver, store_name='acme')
    sess = VerifiedSession(
        store_id='s1',
        store_name='acme',
        is_logged_in=True,
        verified_route=VERIFIED_ALL_SUCAI_ROUTE,
    )
    res = await transport.write_main_3_4('s1', ITEM_ID, str(img_path), sess)
    assert isinstance(res, WriteExecutionResult)
    assert res.published is True
    assert res.uploaded_url == uploaded_src
    assert chooser.files == [img_path.as_posix()]
    assert 'reload' in page.events
    assert any(
        'td:nth-child(4) .image-empty' in entry for entry in page.row_clicks
    )


async def test_open_page_waits_past_skeleton_rows_before_scanning() -> None:
    """Reproduces live bug: 1x1 skeleton + pagination must wait for 20x5 rows."""
    skeleton = {
        'href': ALL_SUCAI_ROUTE_SPEC.page_url,
        'has_login': False,
        'has_icestark': True,
        'pagination_text': '共20件商品',
        'row_td_counts': [1],
    }
    settled = {
        'href': ALL_SUCAI_ROUTE_SPEC.page_url,
        'has_login': False,
        'has_icestark': True,
        'pagination_text': '共20件商品',
        'row_td_counts': [5] * 20,
    }
    page = FakeTimelinePage([skeleton, skeleton, skeleton, settled])
    drv = CdpSucaiDriver(page, settle_timeout_ms=4321)

    res = await scan_store_inventory(adapt_scan_driver(drv))
    assert res.ok is True, (
        f'Expected clean 20-item scan after skeleton cleared, got {res.error}'
    )
    assert len(res.items) == 20
    assert page.settle_timeouts == [4321]


async def test_open_page_raises_cdp_driver_error_when_stuck_on_skeleton() -> (
    None
):
    """Skeleton lasting past settle_timeout_ms raises CdpDriverError loudly."""
    skeleton = {
        'href': ALL_SUCAI_ROUTE_SPEC.page_url,
        'has_login': False,
        'has_icestark': True,
        'pagination_text': '共23件商品',
        'row_td_counts': [1],
    }
    page = FakeTimelinePage([skeleton, skeleton, skeleton, skeleton])
    drv = CdpSucaiDriver(page, settle_timeout_ms=2500)

    with pytest.raises(CdpDriverError) as exc_info:
        await drv.open_page(ALL_SUCAI_ROUTE_SPEC.page_url)
    msg = str(exc_info.value)
    assert ALL_SUCAI_ROUTE_SPEC.row_selector in msg
    assert 'rows=1' in msg
    assert 'cells=1' in msg

    scan_page = FakeTimelinePage([skeleton, skeleton, skeleton])
    scan_drv = CdpSucaiDriver(scan_page, settle_timeout_ms=2500)
    scan_res = await scan_store_inventory(adapt_scan_driver(scan_drv))
    assert scan_res.ok is False
    assert scan_res.error is not None
    assert scan_res.error.code == ScanErrorCode.PAGE_SHAPE_UNEXPECTED
    assert 'Row 0 has 1 td cells' not in str(scan_res.error)
    assert 'rows=1 cells=1' in str(scan_res.error)


async def test_settle_accepts_empty_store_and_immediate_login_wall() -> None:
    """Empty store (total=0, rows=0) settles; login wall returns immediately."""
    empty_skeleton = {
        'href': ALL_SUCAI_ROUTE_SPEC.page_url,
        'has_login': False,
        'has_icestark': True,
        'pagination_text': '共0件商品',
        'row_td_counts': [1],
    }
    empty_settled = {
        'href': ALL_SUCAI_ROUTE_SPEC.page_url,
        'has_login': False,
        'has_icestark': True,
        'pagination_text': '共0件商品',
        'row_td_counts': [],
    }
    empty_page = FakeTimelinePage([empty_skeleton, empty_settled])
    empty_drv = CdpSucaiDriver(empty_page, settle_timeout_ms=3000)
    empty_res = await scan_store_inventory(adapt_scan_driver(empty_drv))
    assert empty_res.ok is True
    assert empty_res.items == []
    assert empty_res.pagination is not None
    assert empty_res.pagination.total_items == 0

    login_dom = {
        'href': 'https://loginmyseller.taobao.com/?redirect_url=x',
        'has_login': True,
        'has_icestark': False,
        'pagination_text': '',
        'row_td_counts': [],
    }
    login_page = FakeTimelinePage([login_dom])
    login_drv = CdpSucaiDriver(login_page, settle_timeout_ms=3000)
    # Login page settles immediately in open_page so auth/login checks run.
    await login_drv.open_page(ALL_SUCAI_ROUTE_SPEC.page_url)
    assert login_page._dom_idx == 0
