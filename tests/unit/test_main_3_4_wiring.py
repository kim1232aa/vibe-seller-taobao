"""Offline wiring unit tests and negative controls for 3:4 workbench routes."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
import http.client
import io
import json
from pathlib import Path
import re
import socket
import urllib.request

import aiohttp
from fastapi import HTTPException
import httpx
from PIL import Image, ImageDraw
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import vision
from app.main import app
from app.main_3_4 import (
    orchestrator,
    repository as repo,
    scan_transport,
    source_fetcher,
    vision_reviewer,
    wiring,
)
from app.main_3_4.review import (
    AIReviewVerdict as AV,
    VisionCheckItem,
    VisionReviewOutcome,
)
from app.main_3_4.scanner import QianniuScanTransport, ScanErrorCode
from app.main_3_4.state import DEFAULT_MAX_AUTO_RETRIES, WorkbenchItemStatus
from app.main_3_4.vision_reviewer import MagpieVisionReviewer
from app.main_3_4.writeback import WritebackGateCode
from app.models.main_3_4 import Main34Candidate, Main34Item
from app.models.store import Store
from app.routers import (
    main_3_4 as r_m34,
    main_3_4_actions as r_m34_actions,
)
from app.taobao_publish.submit_contract import GateResolution

pytestmark = pytest.mark.unit

CDN_BASE = 'https://img.alicdn.test/bao/uploaded/i1'
ITEM_1 = '100000000001'
ITEM_2 = '100000000002'
ITEM_3 = 'widget-006'


def _make_square_png(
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
def _isolate_env_and_network(tmp_path, monkeypatch):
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


async def _mk_store(db: AsyncSession, name: str = 'acme-tb') -> Store:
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


async def _mk_item(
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
def _dep_overrides(**mapping):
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


class _FakeSyncDriver:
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


class _FakeAsyncDriver:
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


class _FakeFetcher:
    def __init__(self, responses: dict[str, bytes | Exception]):
        self._responses = dict(responses)
        self.called_urls: list[str] = []

    async def fetch(self, url: str) -> bytes:
        self.called_urls.append(url)
        val = self._responses[url]
        if isinstance(val, Exception):
            raise val
        return val


class _FakeReviewer:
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


async def test_scan_without_driver_returns_human_required_and_ok_false(
    authenticated_client, async_db_session, ws_dir
):
    """Negative control 1: uninjected scan human_required must have ok=False."""
    store = await _mk_store(async_db_session)
    resp = await authenticated_client.post(
        f'/api/stores/{store.id}/main-3-4/scan', json={}
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body['gate_resolution'] == GateResolution.HUMAN_REQUIRED.value
    assert body['ok'] is False
    assert body['scanned_count'] == 0
    assert body['items'] == []
    assert body['detail']


async def test_scan_with_cdp_driver_persists_rows_and_preserves_in_progress(
    authenticated_client, async_db_session, ws_dir
):
    store = await _mk_store(async_db_session)
    existing = await _mk_item(
        async_db_session,
        store.id,
        item_id=ITEM_3,
        status=WorkbenchItemStatus.PENDING_HUMAN_REVIEW.value,
        source_images=[f'{CDN_BASE}/old.jpg'],
    )
    payload_p1 = {
        'page_url': 'https://myseller.taobao.test/all_sucai?current=1&pageSize=20',
        'pagination_text': '共 25 件商品',
        'rows': [
            {
                'td_count': 5,
                'td1_text': f'Acme Tee\nID:{ITEM_1}',
                'td2_images': [
                    f'{CDN_BASE}/1_1_a.jpg_320x320q80_.webp',
                    f'{CDN_BASE}/1_1_b.jpg_320x320q80_.webp',
                ],
                'td3_images': [],
                'td3_empty_count': 5,
                'td4_text': '发布',
            },
            {
                'td_count': 5,
                'td1_text': f'Acme Cap\nID:{ITEM_2}',
                'td2_images': [f'{CDN_BASE}/2_1.jpg_320x320q80_.webp'],
                'td3_images': [
                    {
                        'src': f'{CDN_BASE}/2_34_{i}.jpg_320x320q80_.webp',
                        'naturalWidth': 240,
                        'naturalHeight': 320,
                    }
                    for i in range(1, 6)
                ],
                'td3_empty_count': 0,
                'td4_text': '发布',
            },
        ],
    }
    payload_p2 = {
        'page_url': 'https://myseller.taobao.test/all_sucai?current=2&pageSize=20',
        'pagination_text': '共 25 件商品',
        'rows': [
            {
                'td_count': 5,
                'td1_text': f'Acme Mug\nID:{ITEM_3}',
                'td2_images': [f'{CDN_BASE}/3_1.jpg_320x320q80_.webp'],
                'td3_images': [
                    {
                        'src': f'{CDN_BASE}/3_34_1.jpg',
                        'naturalWidth': 240,
                        'naturalHeight': 320,
                    }
                ],
                'td3_empty_count': 4,
                'td4_text': '发布',
            }
        ],
    }
    driver = _FakeSyncDriver([payload_p1, payload_p2])
    adapted = scan_transport.adapt_scan_driver(driver)
    assert isinstance(adapted, QianniuScanTransport)

    with _dep_overrides(get_scan_driver=lambda: driver):
        resp = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/scan', json={}
        )

    assert resp.status_code == 200
    body = resp.json()
    assert body['ok'] is True
    assert body['gate_resolution'] == GateResolution.RESOLVED.value
    assert body['scanned_count'] == 3
    assert len(driver.opened) == 2
    assert 'current=2' in driver.opened[1]
    by_id = {row['item_id']: row for row in body['items']}
    assert by_id[ITEM_1]['status'] == 'missing_3_4'
    assert by_id[ITEM_1]['source_images'] == [
        f'{CDN_BASE}/1_1_a.jpg',
        f'{CDN_BASE}/1_1_b.jpg',
    ]
    assert by_id[ITEM_2]['status'] == 'done'
    await async_db_session.refresh(existing)
    assert existing.status == WorkbenchItemStatus.PENDING_HUMAN_REVIEW.value
    assert json.loads(existing.source_images) == [f'{CDN_BASE}/3_1.jpg']


@pytest.mark.parametrize(
    ('payload', 'expected_code'),
    [
        (
            {
                'error': 'LOGIN_REQUIRED',
                'evidence': 'Login wall on https://login.taobao.test',
            },
            ScanErrorCode.LOGIN_REQUIRED.value,
        ),
        (
            {
                'login_detected': True,
                'evidence': 'QR login modal',
                'pagination_text': '共 0 件商品',
                'rows': [],
            },
            ScanErrorCode.LOGIN_REQUIRED.value,
        ),
        (
            {
                'has_icestark': False,
                'evidence': 'Missing #icestarkNode',
            },
            ScanErrorCode.PAGE_SHAPE_UNEXPECTED.value,
        ),
        (
            {'pagination_text': '', 'rows': []},
            ScanErrorCode.PAGE_SHAPE_UNEXPECTED.value,
        ),
    ],
)
async def test_scan_surfaces_login_and_unexpected_shape_with_ok_false(
    authenticated_client, async_db_session, ws_dir, payload, expected_code
):
    store = await _mk_store(async_db_session)
    driver = _FakeAsyncDriver(payload)
    with _dep_overrides(get_scan_driver=lambda: driver):
        resp = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/scan', json={}
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body['ok'] is False
    assert body['gate_resolution'] == GateResolution.HUMAN_REQUIRED.value
    assert body['scanned_count'] == 0
    assert body['items'] == []
    assert body['detail'].startswith(f'{expected_code}:')


async def test_generate_produces_candidates_in_contained_main_3_4_dir(
    authenticated_client, async_db_session, ws_dir
):
    """Negative control 2: generate calls orchestrator and creates candidates."""
    store = await _mk_store(async_db_session, name='acme-shop')
    urls = [f'{CDN_BASE}/src_1.png', f'{CDN_BASE}/src_2.png']
    await _mk_item(
        async_db_session,
        store.id,
        item_id=ITEM_3,
        status=WorkbenchItemStatus.MISSING_3_4.value,
        source_images=urls,
    )
    fetcher = _FakeFetcher({
        urls[0]: _make_square_png(600, (200, 50, 50), 'S1'),
        urls[1]: _make_square_png(600, (50, 180, 60), 'S2'),
    })

    with _dep_overrides(get_source_fetcher=lambda: fetcher):
        resp = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_3}/generate'
        )

    assert resp.status_code == 200
    body = resp.json()
    assert body['status'] == WorkbenchItemStatus.AI_REVIEWING.value
    assert body['last_error'] is None
    assert body['latest_candidate'] is not None
    assert fetcher.called_urls == urls

    cands = list(
        (
            await async_db_session.scalars(
                select(Main34Candidate).where(Main34Candidate.item_id == ITEM_3)
            )
        ).all()
    )
    assert len(cands) == 2

    def _verify_paths() -> None:
        for cand in cands:
            cand_path = Path(cand.image_path)
            assert cand_path.parent == ws_dir / 'main_3_4' / 'acme-shop'
            contained = repo.contain_candidate_path(
                cand.image_path, task_id=cand.task_id, require_exists=True
            )
            assert contained == cand_path.resolve()

    await asyncio.to_thread(_verify_paths)

    dl_url = body['latest_candidate']['download_url']
    dl_resp = await authenticated_client.get(dl_url)
    assert dl_resp.status_code == 200
    assert dl_resp.content[:2] == b'\xff\xd8'

    # Negative control for Tower erratum: downloads/ must be rejected by gate.
    def _verify_downloads_rejected() -> None:
        first = Path(cands[0].image_path)
        disallowed = ws_dir / 'downloads' / 'acme-shop' / first.name
        disallowed.parent.mkdir(parents=True, exist_ok=True)
        disallowed.write_bytes(first.read_bytes())
        with pytest.raises(HTTPException) as err_exc:
            repo.contain_candidate_path(str(disallowed), require_exists=True)
        assert err_exc.value.status_code == 400

    await asyncio.to_thread(_verify_downloads_rejected)


async def test_generate_typed_failure_returns_missing_3_4_and_allows_retry_and_409(
    authenticated_client, async_db_session, ws_dir
):
    store = await _mk_store(async_db_session, name='acme-shop')
    url = f'{CDN_BASE}/flaky.png'
    item = await _mk_item(
        async_db_session,
        store.id,
        item_id=ITEM_3,
        status=WorkbenchItemStatus.MISSING_3_4.value,
        source_images=[url],
    )
    bad_fetcher = _FakeFetcher({url: RuntimeError('upstream timeout')})

    with _dep_overrides(get_source_fetcher=lambda: bad_fetcher):
        fail_resp = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_3}/generate'
        )
    assert fail_resp.status_code == 200
    fail_body = fail_resp.json()
    assert fail_body['status'] == WorkbenchItemStatus.MISSING_3_4.value
    assert 'no_usable_images' in (fail_body['last_error'] or '')

    # Retrying after failure (status returned to missing_3_4) must succeed (200).
    good_fetcher = _FakeFetcher({url: _make_square_png(600, label='RETRY-OK')})
    with _dep_overrides(get_source_fetcher=lambda: good_fetcher):
        retry_resp = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_3}/generate'
        )
    assert retry_resp.status_code == 200
    assert retry_resp.json()['status'] == WorkbenchItemStatus.AI_REVIEWING.value

    # Generating while already in GENERATING must return 409.
    item.status = WorkbenchItemStatus.GENERATING.value
    await async_db_session.commit()
    with _dep_overrides(get_source_fetcher=lambda: good_fetcher):
        conflict = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_3}/generate'
        )
    assert conflict.status_code == 409


async def test_ai_reject_auto_retry_regenerates_twice_then_parks(
    authenticated_client, async_db_session, ws_dir
):
    """Negative control 3: auto_retry regenerates via orchestrator & parks at 2."""
    store = await _mk_store(async_db_session, name='acme-shop')
    url = f'{CDN_BASE}/item_1.png'
    await _mk_item(
        async_db_session,
        store.id,
        item_id=ITEM_1,
        status=WorkbenchItemStatus.MISSING_3_4.value,
        source_images=[url],
    )
    fetcher = _FakeFetcher({url: _make_square_png(600, label='GEN')})
    reject = VisionReviewOutcome(
        verdict=AV.REJECT, reasons=('garbled chinese text',)
    )
    reviewer = _FakeReviewer([reject, reject, reject])

    with _dep_overrides(
        get_source_fetcher=lambda: fetcher,
        get_vision_reviewer=lambda: reviewer,
    ):
        gen = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/generate'
        )
        assert gen.status_code == 200
        cand0 = gen.json()['latest_candidate']['candidate_id']

        # Rejection 1 -> auto-retry 1 regenerates new candidate -> ai_reviewing.
        r1 = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/ai-review',
            json={'auto_retry': True},
        )
        assert r1.status_code == 200
        b1 = r1.json()
        assert b1['auto_retried'] is True
        assert b1['parked'] is False
        assert b1['item']['status'] == WorkbenchItemStatus.AI_REVIEWING.value
        assert b1['item']['auto_retry_count'] == 1
        cand1 = b1['item']['latest_candidate']['candidate_id']
        assert cand1 != cand0

        # Rejection 2 -> auto-retry 2 regenerates new candidate -> ai_reviewing.
        r2 = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/ai-review',
            json={'auto_retry': True},
        )
        assert r2.status_code == 200
        b2 = r2.json()
        assert b2['auto_retried'] is True
        assert b2['parked'] is False
        assert b2['item']['status'] == WorkbenchItemStatus.AI_REVIEWING.value
        assert b2['item']['auto_retry_count'] == DEFAULT_MAX_AUTO_RETRIES == 2
        cand2 = b2['item']['latest_candidate']['candidate_id']
        assert cand2 != cand1

        # Rejection 3 -> exhausted 2 auto retries -> parks at ai_rejected.
        r3 = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/ai-review',
            json={'auto_retry': True},
        )
        assert r3.status_code == 200
        b3 = r3.json()
        assert b3['auto_retried'] is False
        assert b3['parked'] is True
        assert b3['auto_retry_eligible'] is False
        assert b3['item']['status'] == WorkbenchItemStatus.AI_REJECTED.value
        assert b3['item']['auto_retry_count'] == 2
        assert b3['item']['latest_candidate']['candidate_id'] == cand2

    cands = list(
        (
            await async_db_session.scalars(
                select(Main34Candidate).where(Main34Candidate.item_id == ITEM_1)
            )
        ).all()
    )
    assert len(cands) == 3
    assert len(fetcher.called_urls) == 3


async def test_ai_reject_auto_retry_passes_allow_retry_to_injected_orchestrator(
    authenticated_client, async_db_session, ws_dir
):
    store = await _mk_store(async_db_session, name='acme-shop')
    url = f'{CDN_BASE}/spy.png'
    await _mk_item(
        async_db_session,
        store.id,
        item_id=ITEM_2,
        status=WorkbenchItemStatus.MISSING_3_4.value,
        source_images=[url],
    )
    fetcher = _FakeFetcher({url: _make_square_png(600, label='SPY')})
    reject = VisionReviewOutcome(verdict=AV.REJECT, reasons=('bad edge',))
    reviewer = _FakeReviewer(reject)
    calls: list[dict] = []

    async def _spy_orchestrate(db, store_id, item_id, **kwargs):
        calls.append({'store_id': store_id, 'item_id': item_id, **kwargs})
        return await orchestrator.generate_candidates_for_item(
            db, store_id, item_id, **kwargs
        )

    with _dep_overrides(
        get_source_fetcher=lambda: fetcher,
        get_vision_reviewer=lambda: reviewer,
        get_candidate_generator=lambda: _spy_orchestrate,
    ):
        await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_2}/generate'
        )
        await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_2}/ai-review',
            json={'auto_retry': True},
        )
        await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_2}/ai-review',
            json={'auto_retry': True},
        )
        await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_2}/ai-review',
            json={'auto_retry': True},
        )

    assert len(calls) == 3
    assert calls[0].get('allow_retry') is not True
    assert calls[1]['allow_retry'] is True
    assert calls[2]['allow_retry'] is True


async def test_ai_review_auto_retry_regenerates_rather_than_flipping_status(
    authenticated_client, async_db_session, ws_dir
):
    """Negative control 3b: ai-review auto_retry produces a new candidate."""
    store = await _mk_store(async_db_session, name='acme-shop')
    url = f'{CDN_BASE}/re_ctrl.png'
    await _mk_item(
        async_db_session,
        store.id,
        item_id=ITEM_3,
        status=WorkbenchItemStatus.MISSING_3_4.value,
        source_images=[url],
    )
    bad_path = ws_dir / 'main_3_4' / 'bad_ctrl.png'
    bad_path.write_bytes(_make_square_png(600, label='SQ'))
    att = await authenticated_client.post(
        f'/api/stores/{store.id}/main-3-4/items/{ITEM_3}/candidates',
        json={'image_path': str(bad_path)},
    )
    assert att.status_code == 200
    old_cand_id = att.json()['latest_candidate']['candidate_id']

    fetcher = _FakeFetcher({url: _make_square_png(600, label='REGEN')})
    with _dep_overrides(get_source_fetcher=lambda: fetcher):
        resp = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_3}/ai-review',
            json={'auto_retry': True},
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body['auto_retried'] is True
    assert body['item']['status'] == WorkbenchItemStatus.AI_REVIEWING.value
    assert body['item']['latest_candidate']['candidate_id'] != old_cand_id


async def test_vision_reviewer_wiring_and_none_fallback_keeps_needs_human(
    authenticated_client, async_db_session, ws_dir, monkeypatch
):
    assert wiring.get_vision_reviewer() is None
    assert r_m34.get_vision_reviewer() is None

    store = await _mk_store(async_db_session, name='acme-shop')
    url = f'{CDN_BASE}/rev.png'
    await _mk_item(
        async_db_session,
        store.id,
        item_id=ITEM_3,
        status=WorkbenchItemStatus.MISSING_3_4.value,
        source_images=[url],
    )
    fetcher = _FakeFetcher({url: _make_square_png(600, label='REV')})

    with _dep_overrides(get_source_fetcher=lambda: fetcher):
        await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_3}/generate'
        )
        rev_resp = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_3}/ai-review',
            json={},
        )
    assert rev_resp.status_code == 200
    body = rev_resp.json()
    assert body['review']['verdict'] == AV.NEEDS_HUMAN.value
    assert 'vision_reviewer_unavailable' in body['review']['reasons']
    assert (
        body['item']['status'] == WorkbenchItemStatus.PENDING_HUMAN_REVIEW.value
    )

    # When Magpie key + https base are set, construct MagpieVisionReviewer
    # dynamically (never with a real key in source).
    monkeypatch.setenv('MAGPIE_API_KEY', 'sk-test-0000')
    monkeypatch.setenv('MAGPIE_BASE_URL', 'https://magpie.test')
    built = r_m34.get_vision_reviewer()
    assert isinstance(built, MagpieVisionReviewer)
    assert built._api_key is None
    assert built._base_url is None

    # Non-https base falls back safely to None.
    monkeypatch.setenv('MAGPIE_BASE_URL', 'http://insecure.test')
    assert r_m34.get_vision_reviewer() is None


async def test_writeback_typed_gate_and_human_review_remain_fail_closed(
    authenticated_client, async_db_session, ws_dir
):
    store = await _mk_store(async_db_session, name='acme-shop')
    url = f'{CDN_BASE}/gate.png'
    await _mk_item(
        async_db_session,
        store.id,
        item_id=ITEM_3,
        status=WorkbenchItemStatus.MISSING_3_4.value,
        source_images=[url],
    )
    fetcher = _FakeFetcher({url: _make_square_png(600, label='GATE')})
    pass_rev = _FakeReviewer(
        VisionReviewOutcome(
            verdict=AV.PASS,
            checks=(VisionCheckItem(key='subject_intact', passed=True),),
        )
    )
    with _dep_overrides(
        get_source_fetcher=lambda: fetcher,
        get_vision_reviewer=lambda: pass_rev,
    ):
        await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_3}/generate'
        )
        await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_3}/ai-review',
            json={},
        )
    hr = await authenticated_client.post(
        f'/api/stores/{store.id}/main-3-4/items/{ITEM_3}/human-review',
        json={'decision': 'approve', 'note': 'looks intact'},
    )
    assert hr.status_code == 200
    assert hr.json()['status'] == WorkbenchItemStatus.PENDING_WRITEBACK.value

    wb = await authenticated_client.post(
        f'/api/stores/{store.id}/main-3-4/items/{ITEM_3}/writeback',
        json={},
    )
    assert wb.status_code == 200
    wb_body = wb.json()
    assert wb_body['gate_resolution'] == GateResolution.HUMAN_REQUIRED.value
    assert (
        wb_body['gate']['code']
        == WritebackGateCode.UNVERIFIED_WRITEBACK_ROUTE.value
    )
    assert (
        wb_body['item']['status'] == WorkbenchItemStatus.PENDING_WRITEBACK.value
    )


@pytest.mark.parametrize(
    'bad_url',
    [
        'file:///etc/passwd',
        'http://127.0.0.1/x.jpg',
        'http://192.168.1.1/x.jpg',
        'http://10.0.0.1/x.jpg',
        'http://172.16.0.1/x.jpg',
        'http://169.254.169.254/latest/meta-data',
        'http://localhost/x.jpg',
        'http://[::1]/x.jpg',
        'http://[::ffff:127.0.0.1]/x.jpg',
        'ftp://img.alicdn.test/x.jpg',
    ],
)
async def test_http_source_fetcher_blocks_ssrf_with_zero_network_calls(
    bad_url: str,
):
    client_calls: list[str] = []

    class _SpyClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url, headers=None):
            client_calls.append(url)
            raise AssertionError(f'Network call should not happen for {url}')

    fetcher = source_fetcher.HttpSourceImageFetcher(
        client_factory=lambda **_kw: _SpyClient()
    )
    with pytest.raises(source_fetcher.UnsafeSourceUrlError):
        await fetcher.fetch(bad_url)
    assert client_calls == []


async def test_http_source_fetcher_blocks_redirect_ssrf_and_checks_headers():
    assert isinstance(
        wiring.get_source_fetcher(), source_fetcher.HttpSourceImageFetcher
    )
    assert isinstance(
        r_m34.get_source_fetcher(), source_fetcher.HttpSourceImageFetcher
    )

    seen_headers: list[dict] = []

    class _RedirectResp:
        status_code = 302
        headers = {'location': 'http://127.0.0.1/secret.png'}
        content = b''

    class _FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url, headers=None):
            seen_headers.append(dict(headers or {}))
            return _RedirectResp()

    async def _pub_dns(_host: str) -> list[str]:
        return ['93.184.216.34']

    fetcher = source_fetcher.HttpSourceImageFetcher(
        client_factory=lambda **_kw: _FakeClient(),
        resolver=_pub_dns,
    )
    with pytest.raises(source_fetcher.UnsafeSourceUrlError):
        await fetcher.fetch('https://img.alicdn.test/redirect.png')
    assert len(seen_headers) == 1
    assert 'Chrome/' in seen_headers[0].get('User-Agent', '')


async def test_http_source_fetcher_enforces_20mb_cap_and_timeout():
    class _StreamResp:
        def __init__(self, chunks, headers=None, status_code=200):
            self._chunks = chunks
            self.headers = headers or {}
            self.status_code = status_code

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def aiter_bytes(self):
            for c in self._chunks:
                yield c

    class _FakeStreamClient:
        def __init__(self, resp=None, error=None):
            self._resp = resp
            self._error = error

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        def stream(self, _method, _url, headers=None):
            if self._error is not None:
                raise self._error
            return self._resp

    async def _pub_dns(_host: str) -> list[str]:
        return ['93.184.216.34']

    assert source_fetcher.DEFAULT_MAX_FETCH_BYTES == 20 * 1024 * 1024
    big = source_fetcher.HttpSourceImageFetcher(
        max_bytes=16,
        client_factory=lambda **_kw: _FakeStreamClient(
            _StreamResp([b'1234567890', b'1234567890'])
        ),
        resolver=_pub_dns,
    )
    with pytest.raises(source_fetcher.SourceFetchError, match='byte limit'):
        await big.fetch('https://img.alicdn.test/huge.jpg')

    timed = source_fetcher.HttpSourceImageFetcher(
        timeout_s=0.5,
        client_factory=lambda **_kw: _FakeStreamClient(
            error=httpx.ReadTimeout('slow')
        ),
        resolver=_pub_dns,
    )
    with pytest.raises(httpx.ReadTimeout):
        await timed.fetch('https://img.alicdn.test/slow.jpg')


def test_cross_platform_and_line_limit_hygiene():
    drive_re = re.compile(r'(?:^|[\s\'"])[A-Za-z]:(?:\\|/(?!/))')
    exe_re = re.compile(r'[A-Za-z0-9_-]+\.exe\b', re.IGNORECASE)
    os_path_tok = 'os.' + 'path'
    for mod in (
        scan_transport,
        source_fetcher,
        wiring,
        vision_reviewer,
        r_m34,
        r_m34_actions,
    ):
        path = Path(mod.__file__)
        text = path.read_text(encoding='utf-8')
        assert len(text.splitlines()) <= 800, path
        assert os_path_tok not in text, path
        assert not drive_re.search(text), path
        assert not exe_re.search(text), path
    self_text = Path(__file__).read_text(encoding='utf-8')
    assert os_path_tok not in self_text
    assert not drive_re.search(self_text)
    assert not exe_re.search(self_text)
