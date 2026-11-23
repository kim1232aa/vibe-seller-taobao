"""Offline unit tests for CdpSucaiDriver (fake Playwright/CDP, zero network)."""

from __future__ import annotations

import ast
from contextlib import asynccontextmanager
from pathlib import Path
import sys
from typing import Any

import pytest

from app.main_3_4.cdp_driver import CdpDriverError, CdpSucaiDriver
from app.main_3_4.qianniu_spec import (
    ALL_SUCAI_ROUTE_SPEC,
    VERIFIED_ALL_SUCAI_ROUTE,
)
from app.main_3_4.scan_transport import CdpScanDriver, adapt_scan_driver
from app.main_3_4.scanner import ALL_SUCAI_SCAN_JS, QianniuScanTransport
from app.main_3_4.sucai_steps import (
    CARD_BODY_SELECTOR,
    CONFIRM_BUTTON_SELECTOR,
    LOCAL_UPLOAD_SELECTOR,
    PROBE_CONFIRM_BUTTON_JS,
    PROBE_FRAME_URL_JS,
    PROBE_PUBLISH_DIALOG_JS,
    PROBE_UPLOADED_CARDS_JS,
    PUBLISH_ACTION_SELECTOR,
    PUBLISH_CONFIRM_SELECTOR,
    PUBLISH_DIALOG_TITLE,
    SELECTOR_IFRAME_SUBSTRING,
    UPLOAD_COMPLETE_SELECTOR,
    UPLOAD_DIALOG_TEXT,
    UPLOAD_MATERIAL_SELECTOR,
    SucaiPageDriver,
)
from app.main_3_4.sucai_transport import SucaiWritebackTransport
from app.main_3_4.writeback import VerifiedSession, WriteExecutionResult

pytestmark = pytest.mark.unit

ITEM_ID = '100000000001'
CDN_BASE = 'https://img.alicdn.test/bao/uploaded/i1'


class FakeResponse:
    def __init__(self, status: int = 200) -> None:
        self.status = status


class FakeFileChooser:
    def __init__(self, error: Exception | None = None) -> None:
        self.files: list[str] = []
        self._error = error

    async def set_files(self, files: list[str]) -> None:
        if self._error is not None:
            raise self._error
        self.files = list(files)


class FakeLocator:
    def __init__(
        self,
        *,
        count_val: int = 1,
        wait_error: Exception | None = None,
        click_error: Exception | None = None,
        click_log: list[str] | None = None,
        on_click: Any = None,
        label: str = '',
        child_factory: Any = None,
    ) -> None:
        self._count = count_val
        self._wait_error = wait_error
        self._click_error = click_error
        self._click_log = click_log if click_log is not None else []
        self._on_click = on_click
        self._label = label
        self._child_factory = child_factory
        self._index = 0

    def locator(self, selector: str, **_kwargs: Any) -> FakeLocator:
        if self._child_factory is not None:
            return self._child_factory(f'{self._label}>{selector}')
        return FakeLocator(
            count_val=self._count,
            click_log=self._click_log,
            on_click=self._on_click,
            label=f'{self._label}>{selector}',
        )

    def nth(self, index: int) -> FakeLocator:
        clone = FakeLocator(
            count_val=self._count,
            wait_error=self._wait_error,
            click_error=self._click_error,
            click_log=self._click_log,
            on_click=self._on_click,
            label=f'{self._label}[{index}]',
            child_factory=self._child_factory,
        )
        clone._index = index
        return clone

    @property
    def first(self) -> FakeLocator:
        return self.nth(0)

    async def count(self) -> int:
        return self._count

    async def wait_for(self, *, state: str = 'visible', timeout: int = 0):
        _ = state, timeout
        if self._wait_error is not None:
            raise self._wait_error

    async def click(self, *, timeout: int = 0) -> None:
        _ = timeout
        if self._click_error is not None:
            raise self._click_error
        if self._on_click is not None:
            self._on_click(self._index)
        self._click_log.append(self._label)


class FakeFrame:
    def __init__(
        self,
        url: str,
        *,
        locators: dict[str, FakeLocator] | None = None,
        text_locators: dict[str, FakeLocator] | None = None,
        eval_handler: Any = None,
    ) -> None:
        self.url = url
        self._locators = locators or {}
        self._text_locators = text_locators or {}
        self._eval_handler = eval_handler

    def locator(self, selector: str, **_kwargs: Any) -> FakeLocator:
        if selector in self._locators:
            return self._locators[selector]
        return FakeLocator(count_val=0, label=selector)

    def get_by_text(self, text: str) -> FakeLocator:
        if text in self._text_locators:
            return self._text_locators[text]
        return FakeLocator(
            count_val=0,
            wait_error=TimeoutError(f'text {text!r} not visible'),
            label=f'text={text}',
        )

    async def evaluate(self, script: str) -> Any:
        if self._eval_handler is not None:
            return self._eval_handler(script)
        return None


class FakeContext:
    def __init__(
        self,
        pages: list[Any] | None = None,
        cookies_list: list[dict[str, Any]] | None = None,
        new_page_factory: Any = None,
    ) -> None:
        self.pages = list(pages) if pages is not None else []
        self._cookies = list(cookies_list) if cookies_list is not None else []
        self._new_page_factory = new_page_factory

    async def new_page(self) -> Any:
        if self._new_page_factory is not None:
            p = self._new_page_factory()
        else:
            p = FakePage(context=self)
        self.pages.append(p)
        return p

    async def cookies(self) -> list[dict[str, Any]]:
        return list(self._cookies)


class FakePage:
    def __init__(
        self,
        *,
        url: str = 'about:blank',
        context: FakeContext | None = None,
        goto_status: int = 200,
        goto_error: Exception | None = None,
        reload_status: int = 200,
        reload_error: Exception | None = None,
        wait_selector_error: Exception | None = None,
        locators: dict[str, FakeLocator] | None = None,
        text_locators: dict[str, FakeLocator] | None = None,
        frames: list[Any] | None = None,
        chooser: FakeFileChooser | None = None,
        chooser_error: Exception | None = None,
        eval_handler: Any = None,
    ) -> None:
        self.url = url
        self.context = context
        self._goto_status = goto_status
        self._goto_error = goto_error
        self._reload_status = reload_status
        self._reload_error = reload_error
        self._wait_selector_error = wait_selector_error
        self._locators = locators or {}
        self._text_locators = text_locators or {}
        self.frames = list(frames) if frames is not None else []
        self._chooser = chooser
        self._chooser_error = chooser_error
        self._eval_handler = eval_handler
        self.closed = False
        self.events: list[str] = []
        self.seen_selectors: list[str] = []

    async def goto(
        self,
        url: str,
        *,
        wait_until: str = 'domcontentloaded',
        timeout: int = 0,
    ) -> FakeResponse:
        _ = wait_until, timeout
        self.events.append(f'goto:{url}')
        if self._goto_error is not None:
            raise self._goto_error
        self.url = url
        return FakeResponse(self._goto_status)

    async def reload(
        self, *, wait_until: str = 'domcontentloaded', timeout: int = 0
    ) -> FakeResponse:
        _ = wait_until, timeout
        self.events.append('reload')
        if self._reload_error is not None:
            raise self._reload_error
        return FakeResponse(self._reload_status)

    async def wait_for_selector(
        self, selector: str, *, state: str = 'visible', timeout: int = 0
    ) -> None:
        _ = state, timeout
        self.seen_selectors.append(selector)
        if self._wait_selector_error is not None:
            raise self._wait_selector_error

    def locator(self, selector: str, **kwargs: Any) -> FakeLocator:
        self.seen_selectors.append(selector)
        key = selector
        if 'has_text' in kwargs:
            key = f'{selector}::has_text'
        if key in self._locators:
            loc = self._locators[key]
            if callable(loc):
                return loc(kwargs.get('has_text'))
            return loc
        if selector in self._locators:
            loc = self._locators[selector]
            if callable(loc):
                return loc(kwargs.get('has_text'))
            return loc
        return FakeLocator(count_val=0, label=selector)

    def get_by_text(self, text: str) -> FakeLocator:
        if text in self._text_locators:
            return self._text_locators[text]
        return FakeLocator(
            count_val=0,
            wait_error=TimeoutError(f'text {text!r} missing'),
            label=f'text={text}',
        )

    @asynccontextmanager
    async def expect_file_chooser(self, *, timeout: int = 0):
        _ = timeout
        if self._chooser_error is not None:
            raise self._chooser_error

        class _Box:
            def __init__(self, val: FakeFileChooser) -> None:
                self._val = val

            @property
            async def value(self) -> FakeFileChooser:
                return self._val

        yield _Box(self._chooser or FakeFileChooser())

    async def evaluate(self, script: str) -> Any:
        if self._eval_handler is not None:
            return self._eval_handler(script)
        return None

    async def close(self) -> None:
        self.closed = True


class FakeBrowser:
    def __init__(self, contexts: list[FakeContext] | None = None) -> None:
        self.contexts = list(contexts) if contexts is not None else []
        self.closed = False
        self.new_context_calls = 0

    async def new_context(self) -> FakeContext:
        self.new_context_calls += 1
        ctx = FakeContext()
        self.contexts.append(ctx)
        return ctx

    async def close(self) -> None:
        self.closed = True


class FakePlaywright:
    def __init__(
        self,
        browser: FakeBrowser | None = None,
        *,
        connect_error: Exception | None = None,
    ) -> None:
        self._browser = browser or FakeBrowser()
        self._connect_error = connect_error
        self.endpoints: list[str] = []
        self.stopped = False

        class _Chromium:
            def __init__(self, outer: FakePlaywright) -> None:
                self._outer = outer

            async def connect_over_cdp(
                self, endpoint: str, *, timeout: int = 0
            ) -> FakeBrowser:
                _ = timeout
                self._outer.endpoints.append(endpoint)
                if self._outer._connect_error is not None:
                    raise self._outer._connect_error
                return self._outer._browser

        self.chromium = _Chromium(self)

    async def start(self) -> FakePlaywright:
        return self

    async def stop(self) -> None:
        self.stopped = True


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
            # Ensure prefix ID:1000000000010 does NOT match ID:100000000001.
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


def make_writeback_cdp_driver(
    *,
    item_id: str = ITEM_ID,
    uploaded_src: str = f'{CDN_BASE}/O1CN01slot1_!!{ITEM_ID}.jpg',
    after_src: str | None = None,
    after_empty: bool = False,
    empty_after: int = 4,
    cookies: list[dict[str, Any]] | None = None,
) -> tuple[CdpSucaiDriver, FakePage, FakeFileChooser]:
    """Build a fake CDP driver simulating the full Qianniu ``all_sucai`` flow."""
    reloaded = False
    selected = 0
    chooser = FakeFileChooser()
    final_src = after_src or uploaded_src
    cookie_jar = (
        list(cookies)
        if cookies is not None
        else [
            {'name': 'unb', 'value': '123456789', 'domain': '.taobao.com'},
            {'name': 'cookie2', 'value': 'abcd1234', 'domain': '.taobao.com'},
        ]
    )

    def _before_payload() -> dict[str, Any]:
        return {
            'page_url': ALL_SUCAI_ROUTE_SPEC.page_url,
            'pagination_text': '共 1 件商品',
            'rows': [
                {
                    'td_count': 5,
                    'td1_text': f'Acme Tee\nID:{item_id}',
                    'td2_images': [f'{CDN_BASE}/1_1.jpg_320x320q80_.webp'],
                    'td3_images': [],
                    'td3_empty_count': 5,
                    'td4_text': '发布',
                }
            ],
        }

    def _after_payload() -> dict[str, Any]:
        imgs = (
            []
            if after_empty
            else [
                {
                    'src': f'{final_src}_320x320q80_.webp',
                    'naturalWidth': 240,
                    'naturalHeight': 320,
                    'image_id': 'img-1'
                    if final_src == uploaded_src
                    else 'img-wrong',
                }
            ]
        )
        return {
            'page_url': ALL_SUCAI_ROUTE_SPEC.page_url,
            'pagination_text': '共 1 件商品',
            'rows': [
                {
                    'td_count': 5,
                    'td1_text': f'Acme Tee\nID:{item_id}',
                    'td2_images': [f'{CDN_BASE}/1_1.jpg_320x320q80_.webp'],
                    'td3_images': imgs,
                    'td3_empty_count': 5 if after_empty else empty_after,
                    'td4_text': '发布',
                }
            ],
        }

    def _on_card_click(_idx: int) -> None:
        nonlocal selected
        selected += 1

    def _frame_eval(script: str) -> Any:
        if script == PROBE_FRAME_URL_JS:
            return (
                'https://market.m.taobao.com/app/crs-qn/sucai-selector-ng/index'
            )
        if script == PROBE_UPLOADED_CARDS_JS:
            return [
                {
                    'dom_index': 0,
                    'src': uploaded_src,
                    'image_id': 'img-1',
                    'card_text': f'1_{item_id}_1.jpg',
                    'leaf_texts': [f'1_{item_id}_1.jpg'],
                    'img_alt': '',
                    'img_title': '',
                }
            ]
        if script == PROBE_CONFIRM_BUTTON_JS:
            return f'确定（{selected}）' if selected else '确定'
        return ''

    frame = FakeFrame(
        'https://market.m.taobao.com/app/crs-qn/sucai-selector-ng/index',
        locators={
            LOCAL_UPLOAD_SELECTOR: FakeLocator(count_val=1),
            UPLOAD_COMPLETE_SELECTOR: FakeLocator(count_val=1),
            CARD_BODY_SELECTOR: FakeLocator(
                count_val=1, on_click=_on_card_click
            ),
            CONFIRM_BUTTON_SELECTOR: FakeLocator(count_val=1),
        },
        text_locators={
            '1 个文件上传成功': FakeLocator(count_val=1),
            '确定（1）': FakeLocator(count_val=1),
        },
        eval_handler=_frame_eval,
    )

    class _ReloadTrackingPage(FakePage):
        async def reload(
            self, *, wait_until: str = 'domcontentloaded', timeout: int = 0
        ) -> FakeResponse:
            nonlocal reloaded
            reloaded = True
            return await super().reload(wait_until=wait_until, timeout=timeout)

    def _page_eval(script: str) -> Any:
        if script == ALL_SUCAI_SCAN_JS:
            return _after_payload() if reloaded else _before_payload()
        if script == PROBE_PUBLISH_DIALOG_JS:
            return {
                'open': True,
                'has_body': True,
                'text': PUBLISH_DIALOG_TITLE,
            }
        if 'has_login_form' in script:
            return {
                'href': ALL_SUCAI_ROUTE_SPEC.page_url,
                'has_login_form': False,
                'has_login_text': False,
            }
        return ''

    row_clicks: list[str] = []
    row = FakeLocator(
        count_val=1,
        click_log=row_clicks,
        child_factory=lambda lbl: FakeLocator(
            count_val=1, click_log=row_clicks, label=lbl
        ),
    )
    page = _ReloadTrackingPage(
        context=FakeContext(cookies_list=cookie_jar),
        locators={
            f'{ALL_SUCAI_ROUTE_SPEC.row_selector}::has_text': row,
            UPLOAD_MATERIAL_SELECTOR: FakeLocator(count_val=1),
            PUBLISH_CONFIRM_SELECTOR: FakeLocator(count_val=1),
        },
        text_locators={
            UPLOAD_DIALOG_TEXT: FakeLocator(count_val=1),
            PUBLISH_DIALOG_TITLE: FakeLocator(count_val=1),
        },
        frames=[frame],
        chooser=chooser,
        eval_handler=_page_eval,
    )
    _ = PUBLISH_ACTION_SELECTOR
    page.row_clicks = row_clicks  # type: ignore[attr-defined]
    driver = CdpSucaiDriver(
        page, owns_page=True, timeout_ms=500, poll_interval_s=0.01
    )
    return driver, page, chooser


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
