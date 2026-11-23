"""Shared offline fixtures and fakes for 3:4 workbench wiring tests."""

from __future__ import annotations

from contextlib import contextmanager
import http.client
import io
import json
import socket
import urllib.request

import aiohttp
import httpx
from PIL import Image, ImageDraw
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app import vision
from app.main import app
from app.main_3_4 import orchestrator, repository as repo
from app.main_3_4.review import VisionReviewOutcome
from app.main_3_4.state import WorkbenchItemStatus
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
