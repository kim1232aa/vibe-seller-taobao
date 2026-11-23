"""Shared offline fixtures and fakes for 3:4 workbench wiring tests."""

from __future__ import annotations

from contextlib import asynccontextmanager, contextmanager
import http.client
import io
import json
import socket
from typing import Any
import urllib.request

import aiohttp
import httpx
from PIL import Image, ImageDraw
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app import vision
from app.main import app
from app.main_3_4 import orchestrator, repository as repo
from app.main_3_4.cdp_driver import CdpSucaiDriver
from app.main_3_4.qianniu_spec import ALL_SUCAI_ROUTE_SPEC
from app.main_3_4.review import VisionReviewOutcome
from app.main_3_4.scanner import ALL_SUCAI_SCAN_JS
from app.main_3_4.state import WorkbenchItemStatus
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
    UPLOAD_COMPLETE_SELECTOR,
    UPLOAD_DIALOG_TEXT,
    UPLOAD_MATERIAL_SELECTOR,
)
from app.models.main_3_4 import Main34Item
from app.models.store import Store
from app.routers import main_3_4 as r_m34

CDN_BASE = 'https://img.alicdn.test/bao/uploaded/i1'
ITEM_1 = '100000000001'
ITEM_2 = '100000000002'
ITEM_3 = 'widget-006'


def make_square_png(
    size: int = 600,
    color: tuple[int, int, int] = (30, 110, 200),
    label: str = 'ITEM',
) -> bytes:
    img = Image.new('RGB', (size, size), (248, 248, 248))
    draw = ImageDraw.Draw(img)
    margin = max(20, size // 6)
    draw.rectangle([margin, margin, size - margin, size - margin], fill=color)
    draw.text((margin + 12, margin + 12), label, fill=(255, 255, 255))
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    return buf.getvalue()


@pytest.fixture(autouse=True)
def isolate_env_and_network(tmp_path, monkeypatch):
    real_async_send = httpx.AsyncClient.send

    def _deny(*_args, **_kwargs):
        raise AssertionError('Real network call attempted in offline unit test')

    async def _guarded_async_send(self, request, *args, **kwargs):
        if isinstance(self._transport, httpx.ASGITransport):
            return await real_async_send(self, request, *args, **kwargs)
        raise AssertionError(
            f'Real network call attempted in offline unit test: {request.url}'
        )

    monkeypatch.setattr(urllib.request, 'urlopen', _deny)
    monkeypatch.setattr(urllib.request.OpenerDirector, 'open', _deny)
    monkeypatch.setattr(http.client.HTTPConnection, 'request', _deny)
    monkeypatch.setattr(http.client.HTTPSConnection, 'request', _deny)
    monkeypatch.setattr(socket, 'create_connection', _deny)
    monkeypatch.setattr(httpx.AsyncClient, 'send', _guarded_async_send)
    monkeypatch.setattr(httpx.Client, 'send', _deny)
    monkeypatch.setattr(httpx, 'get', _deny)
    monkeypatch.setattr(aiohttp.ClientSession, '_request', _deny)

    monkeypatch.setattr(vision, 'VISION_CONFIG_PATH', tmp_path / 'vision.json')
    monkeypatch.delenv('MAGPIE_API_KEY', raising=False)
    monkeypatch.delenv('MAGPIE_BASE_URL', raising=False)
    monkeypatch.delenv('MAGPIE_REVIEW_MODEL', raising=False)


@pytest.fixture
def ws_dir(tmp_path, monkeypatch):
    ws_root = tmp_path / 'ws'
    for sub in ('main_3_4', 'tasks', 'stores', 'downloads', 'data'):
        (ws_root / sub).mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(repo, 'VIBE_SELLER_DIR', ws_root)
    monkeypatch.setattr(orchestrator, 'VIBE_SELLER_DIR', ws_root)
    return ws_root


async def mk_store(db: AsyncSession, name: str = 'acme-tb') -> Store:
    store = Store(
        name=name,
        browser_backend='chrome',
        browser_config='{}',
        platforms=json.dumps(['taobao']),
        countries=json.dumps(['CN']),
        platform_countries='{}',
    )
    db.add(store)
    await db.commit()
    await db.refresh(store)
    return store


async def mk_item(
    db: AsyncSession,
    store_id: str,
    *,
    item_id: str = ITEM_3,
    status: str = WorkbenchItemStatus.MISSING_3_4.value,
    source_images: list[str] | None = None,
) -> Main34Item:
    item = Main34Item(
        store_id=store_id,
        item_id=item_id,
        title=f'Product {item_id}',
        source_images=json.dumps(
            source_images if source_images is not None else [],
            ensure_ascii=False,
        ),
        current_3_4_images='[]',
        status=status,
    )
    db.add(item)
    await db.commit()
    await db.refresh(item)
    return item


@contextmanager
def dep_overrides(**mapping):
    applied = []
    for name, factory in mapping.items():
        dep = getattr(r_m34, name, None)
        if dep is not None:
            app.dependency_overrides[dep] = factory
            applied.append(dep)
    try:
        yield
    finally:
        for dep in applied:
            app.dependency_overrides.pop(dep, None)


class FakeSyncDriver:
    def __init__(self, payloads: list[dict] | dict):
        self.payloads = (
            list(payloads) if isinstance(payloads, list) else [payloads]
        )
        self.opened: list[str] = []
        self.waited: list[str | int] = []
        self.scripts: list[str] = []

    def open_page(self, url: str) -> None:
        self.opened.append(url)

    def wait(self, target: str | int = '#icestarkNode') -> None:
        self.waited.append(target)

    def evaluate(self, script: str) -> dict:
        self.scripts.append(script)
        idx = min(len(self.scripts) - 1, len(self.payloads) - 1)
        return self.payloads[idx]


class FakeAsyncDriver:
    def __init__(self, payload: dict):
        self.payload = payload
        self.opened: list[str] = []
        self.waited: list[str | int] = []
        self.scripts: list[str] = []

    async def open_page(self, url: str) -> None:
        self.opened.append(url)

    async def wait(self, target: str | int = '#icestarkNode') -> None:
        self.waited.append(target)

    async def evaluate(self, script: str) -> dict:
        self.scripts.append(script)
        return self.payload


class FakeFetcher:
    def __init__(self, responses: dict[str, bytes | Exception]):
        self._responses = dict(responses)
        self.called_urls: list[str] = []

    async def fetch(self, url: str) -> bytes:
        self.called_urls.append(url)
        val = self._responses[url]
        if isinstance(val, Exception):
            raise val
        return val


class FakeReviewer:
    def __init__(
        self, outcomes: list[VisionReviewOutcome] | VisionReviewOutcome
    ):
        self.supports_image_input = True
        self.model = 'stub-vision'
        self._outcomes = (
            list(outcomes) if isinstance(outcomes, list) else [outcomes]
        )
        self.calls: list[str] = []

    async def inspect(self, review_input):
        self.calls.append(review_input.candidate_image_path)
        idx = min(len(self.calls) - 1, len(self._outcomes) - 1)
        return self._outcomes[idx]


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


def make_writeback_cdp_driver(
    *,
    item_id: str = ITEM_1,
    uploaded_src: str = f'{CDN_BASE}/O1CN01slot1_!!{ITEM_1}.jpg',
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
