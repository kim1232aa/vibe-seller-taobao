"""Offline wiring unit tests for 3:4 scan, generate, and fetcher."""

from __future__ import annotations

import asyncio
import io
import json
from pathlib import Path
import re

from fastapi import HTTPException
import httpx
from PIL import Image, ImageDraw
import pytest
from sqlalchemy import select

from app import vision
from app.main_3_4 import (
    repository as repo,
    scan_transport,
    source_fetcher,
    vision_reviewer,
    wiring,
)
from app.main_3_4.scanner import QianniuScanTransport, ScanErrorCode
from app.main_3_4.state import WorkbenchItemStatus
from app.models.main_3_4 import Main34Candidate
from app.routers import (
    main_3_4 as r_m34,
    main_3_4_actions as r_m34_actions,
)
from app.taobao_publish.submit_contract import GateResolution
from tests.unit.test_main_3_4_wiring_helpers import (
    CDN_BASE,
    ITEM_1,
    ITEM_2,
    ITEM_3,
    FakeAsyncDriver,
    FakeFetcher,
    FakeSyncDriver,
    dep_overrides,
    isolate_env_and_network as isolate_env_and_network,
    make_square_png,
    mk_item,
    mk_store,
    ws_dir as ws_dir,
)

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _stub_pure_ai_generation(monkeypatch):
    async def _stub_brief(*_args, **_kwargs) -> str:
        return (
            'Recompose the product photo into a full-bleed 3:4 main image '
            'while keeping the product and all existing copy intact.'
        )

    async def _stub_gen(**kwargs) -> bytes:
        aspect = kwargs.get('aspect_ratio', '3:4')
        w, h = (1024, 1024) if aspect == '1:1' else (1086, 1448)
        img = Image.new('RGB', (w, h), (242, 238, 232))
        draw = ImageDraw.Draw(img)
        draw.rectangle([w // 5, h // 5, 4 * w // 5, 4 * h // 5], fill=(45, 110, 190))
        draw.rectangle([w // 4, 4 * h // 5 + 20, 3 * w // 4, h - 40], fill=(220, 90, 60))
        buf = io.BytesIO()
        img.save(buf, format='JPEG')
        return buf.getvalue()

    monkeypatch.setattr(
        'app.main_3_4.ai_generator.write_auto_brief', _stub_brief
    )
    monkeypatch.setattr(vision, 'generate_image', _stub_gen)


async def test_scan_without_driver_returns_human_required_and_ok_false(
    authenticated_client, async_db_session, ws_dir
):
    """Negative control 1: uninjected scan human_required must have ok=False."""
    store = await mk_store(async_db_session)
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
    store = await mk_store(async_db_session)
    existing = await mk_item(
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
    driver = FakeSyncDriver([payload_p1, payload_p2])
    adapted = scan_transport.adapt_scan_driver(driver)
    assert isinstance(adapted, QianniuScanTransport)

    with dep_overrides(get_scan_driver=lambda: driver):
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
    store = await mk_store(async_db_session)
    driver = FakeAsyncDriver(payload)
    with dep_overrides(get_scan_driver=lambda: driver):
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
    store = await mk_store(async_db_session, name='acme-shop')
    urls = [f'{CDN_BASE}/src_1.png', f'{CDN_BASE}/src_2.png']
    await mk_item(
        async_db_session,
        store.id,
        item_id=ITEM_3,
        status=WorkbenchItemStatus.MISSING_3_4.value,
        source_images=urls,
    )
    fetcher = FakeFetcher({
        urls[0]: make_square_png(600, (200, 50, 50), 'S1'),
        urls[1]: make_square_png(600, (50, 180, 60), 'S2'),
    })

    with dep_overrides(get_source_fetcher=lambda: fetcher):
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
    store = await mk_store(async_db_session, name='acme-shop')
    url = f'{CDN_BASE}/flaky.png'
    item = await mk_item(
        async_db_session,
        store.id,
        item_id=ITEM_3,
        status=WorkbenchItemStatus.MISSING_3_4.value,
        source_images=[url],
    )
    bad_fetcher = FakeFetcher({url: RuntimeError('upstream timeout')})

    with dep_overrides(get_source_fetcher=lambda: bad_fetcher):
        fail_resp = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_3}/generate'
        )
    assert fail_resp.status_code == 200
    fail_body = fail_resp.json()
    assert fail_body['status'] == WorkbenchItemStatus.MISSING_3_4.value
    assert 'no_usable_images' in (fail_body['last_error'] or '')

    # Retrying after failure (status returned to missing_3_4) must succeed (200).
    good_fetcher = FakeFetcher({url: make_square_png(600, label='RETRY-OK')})
    with dep_overrides(get_source_fetcher=lambda: good_fetcher):
        retry_resp = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_3}/generate'
        )
    assert retry_resp.status_code == 200
    assert retry_resp.json()['status'] == WorkbenchItemStatus.AI_REVIEWING.value

    # Generating while already in GENERATING must return 409.
    item.status = WorkbenchItemStatus.GENERATING.value
    await async_db_session.commit()
    with dep_overrides(get_source_fetcher=lambda: good_fetcher):
        conflict = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_3}/generate'
        )
    assert conflict.status_code == 409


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
