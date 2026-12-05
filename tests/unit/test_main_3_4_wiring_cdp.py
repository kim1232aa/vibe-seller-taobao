"""Offline tests for session_provider, get_writeback_contract, and get_scan_driver."""

from __future__ import annotations

import io
import json
from pathlib import Path
import re
from typing import Any

from fastapi import HTTPException
from PIL import Image, ImageDraw
import pytest

from app import vision
from app.main import app
from app.main_3_4 import (
    cdp_driver,
    repository as repo,
    session_provider,
    wiring,
)
from app.main_3_4.cdp_driver import CdpSucaiDriver
from app.main_3_4.qianniu_spec import (
    ALL_SUCAI_ROUTE_SPEC,
    DEFAULT_MANUAL_UPLOAD_URL,
    VERIFIED_ALL_SUCAI_ROUTE,
)
from app.main_3_4.review import (
    AIReviewVerdict as AV,
    VisionCheckItem,
    VisionReviewOutcome,
)
from app.main_3_4.scan_transport import CdpScanDriver
from app.main_3_4.scanner import ALL_SUCAI_SCAN_JS
from app.main_3_4.state import (
    AIOutcome,
    HumanDecision,
    ItemStateSnapshot,
    WorkbenchItemStatus,
)
from app.main_3_4.sucai_transport import SucaiWritebackTransport
from app.main_3_4.writeback import (
    WritebackContract,
    WritebackGateCode,
    WritebackRequest,
    execute_writeback,
)
from app.models.store import Store
from app.taobao_publish.submit_contract import GateResolution
from tests.unit.test_main_3_4_wiring_helpers import (
    CDN_BASE,
    ITEM_1,
    ITEM_3,
    FakeContext,
    FakeFetcher,
    FakePage,
    FakeResponse,
    FakeReviewer,
    dep_overrides,
    isolate_env_and_network as isolate_env_and_network,
    make_square_png,
    make_writeback_cdp_driver,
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


_LOGGED_IN_COOKIES = [
    {'name': 'unb', 'value': '123456789', 'domain': '.taobao.com'},
    {'name': 'cookie2', 'value': 'abcd1234', 'domain': '.taobao.com'},
]


class FakeBrowserManager:
    def __init__(self, ports: dict[str, int | None] | None = None) -> None:
        self._ports = dict(ports or {})
        self.calls: list[str] = []

    def get_cdp_port(self, store_id: str) -> int | None:
        self.calls.append(store_id)
        return self._ports.get(store_id)


async def _mk_amazon_store(db, name: str = 'acme-amz') -> Store:
    store = Store(
        name=name,
        browser_backend='chrome',
        browser_config='{}',
        platforms=json.dumps(['amazon']),
        countries=json.dumps(['US']),
        platform_countries=json.dumps({'amazon': ['US']}),
    )
    db.add(store)
    await db.commit()
    await db.refresh(store)
    return store


async def _mk_tmall_store(db, name: str = 'acme-tm') -> Store:
    store = Store(
        name=name,
        browser_backend='chrome',
        browser_config='{}',
        platforms=json.dumps(['tmall']),
        countries=json.dumps(['CN']),
        platform_countries='{}',
    )
    db.add(store)
    await db.commit()
    await db.refresh(store)
    return store


def _make_logged_in_scan_driver(
    *,
    cookies: list[dict[str, Any]] | None = None,
    redirect_url: str | None = None,
    dom_login_wall: bool = False,
    scan_payload: dict[str, Any] | None = None,
) -> tuple[CdpSucaiDriver, FakePage]:
    ctx = FakeContext(
        cookies_list=_LOGGED_IN_COOKIES if cookies is None else cookies
    )
    payload = scan_payload or {
        'page_url': ALL_SUCAI_ROUTE_SPEC.page_url,
        'pagination_text': '共 1 件商品',
        'rows': [
            {
                'td_count': 5,
                'td1_text': f'Acme Cotton Tee\nID:{ITEM_1}',
                'td2_images': [f'{CDN_BASE}/1_1.jpg_320x320q80_.webp'],
                'td3_images': [],
                'td3_empty_count': 5,
                'td4_text': '发布',
            }
        ],
    }

    class _NavPage(FakePage):
        async def goto(
            self,
            url: str,
            *,
            wait_until: str = 'domcontentloaded',
            timeout: int = 0,
        ) -> FakeResponse:
            resp = await super().goto(
                url, wait_until=wait_until, timeout=timeout
            )
            if redirect_url is not None:
                self.url = redirect_url
            return resp

    def _eval(script: str) -> Any:
        if script == ALL_SUCAI_SCAN_JS:
            return payload
        if 'has_login_form' in script:
            return {
                'href': redirect_url or ALL_SUCAI_ROUTE_SPEC.page_url,
                'has_login_form': dom_login_wall,
                'has_login_text': dom_login_wall,
            }
        return ''

    page = _NavPage(context=ctx, eval_handler=_eval)
    driver = CdpSucaiDriver(
        page, owns_page=True, timeout_ms=500, poll_interval_s=0.01
    )
    return driver, page


async def test_writeback_contract_four_session_cases(
    async_db_session, monkeypatch
) -> None:
    monkeypatch.setenv('VIBE_MAIN_3_4_WRITEBACK_CHANNEL', 'cdp')
    tb = await mk_store(async_db_session, name='acme-tb')
    tm = await _mk_tmall_store(async_db_session, name='acme-tm')
    amz = await _mk_amazon_store(async_db_session, name='acme-amz')

    # 1. With active logged-in CDP session -> non-empty WritebackContract.
    drv_tb, page_tb = _make_logged_in_scan_driver()
    mgr_ok = FakeBrowserManager({tb.id: 9222, tm.id: 9223, amz.id: 9224})
    contract_ok = await wiring.get_writeback_contract(
        store_id=tb.id,
        db=async_db_session,
        manager=mgr_ok,
        connector=lambda _port: drv_tb,
    )
    assert isinstance(contract_ok.transport, SucaiWritebackTransport)
    assert contract_ok.verified_route and contract_ok.verified_route.strip()
    assert contract_ok.manual_upload_url == DEFAULT_MANUAL_UPLOAD_URL
    assert contract_ok.session_provider is not None
    sess = await contract_ok.session_provider(tb.id)
    assert sess is not None and sess.is_logged_in is True
    assert sess.store_id == tb.id and sess.store_name == tb.name
    assert await contract_ok.session_provider('other-store') is None
    assert page_tb.closed is False

    # Tmall store also succeeds when logged in.
    drv_tm, _ = _make_logged_in_scan_driver()
    contract_tm = await wiring.get_writeback_contract(
        store_id=tm.id,
        db=async_db_session,
        manager=mgr_ok,
        connector=lambda _port: drv_tm,
    )
    assert isinstance(contract_tm.transport, SucaiWritebackTransport)

    # 2. No CDP session (port=None) -> empty fail-closed WritebackContract().
    mgr_none = FakeBrowserManager({})
    contract_no_sess = await wiring.get_writeback_contract(
        store_id=tb.id,
        db=async_db_session,
        manager=mgr_none,
        connector=lambda _port: pytest.fail('connector must not be called'),
    )
    assert contract_no_sess == WritebackContract()
    assert contract_no_sess.transport is None

    # 3. Non-Taobao store -> empty WritebackContract() even if manager has port.
    contract_amz = await wiring.get_writeback_contract(
        store_id=amz.id,
        db=async_db_session,
        manager=mgr_ok,
        connector=lambda _port: pytest.fail('non-taobao must not connect'),
    )
    assert contract_amz == WritebackContract()
    assert contract_amz.transport is None

    # 4a. Not logged in (redirected to login page) -> transport=None & closed.
    drv_redir, page_redir = _make_logged_in_scan_driver(
        cookies=[],
        redirect_url='https://loginmyseller.taobao.com/?redirect_url=x',
    )
    contract_redir = await wiring.get_writeback_contract(
        store_id=tb.id,
        db=async_db_session,
        manager=mgr_ok,
        connector=lambda _port: drv_redir,
    )
    assert contract_redir.transport is None
    assert page_redir.closed is True

    # 4b. Not logged in (missing identity cookies) -> transport=None & closed.
    drv_nocookie, page_nocookie = _make_logged_in_scan_driver(cookies=[])
    contract_nocookie = await wiring.get_writeback_contract(
        store_id=tb.id,
        db=async_db_session,
        manager=mgr_ok,
        connector=lambda _port: drv_nocookie,
    )
    assert contract_nocookie.transport is None
    assert page_nocookie.closed is True

    # 4c. Not logged in (in-page login / slider wall) -> transport=None.
    drv_dom, page_dom = _make_logged_in_scan_driver(dom_login_wall=True)
    contract_dom = await wiring.get_writeback_contract(
        store_id=tb.id,
        db=async_db_session,
        manager=mgr_ok,
        connector=lambda _port: drv_dom,
    )
    assert contract_dom.transport is None
    assert page_dom.closed is True

    # Direct 0-arg call remains fail-closed.
    assert (await wiring.get_writeback_contract()).transport is None


async def test_get_scan_driver_four_session_cases_and_route(
    authenticated_client, async_db_session, ws_dir
) -> None:
    tb = await mk_store(async_db_session, name='acme-tb')
    amz = await _mk_amazon_store(async_db_session, name='acme-amz')

    # 1. With logged-in session -> returns CdpScanDriver-compatible driver.
    drv_ok, _ = _make_logged_in_scan_driver()
    mgr_ok = FakeBrowserManager({tb.id: 9222, amz.id: 9224})
    got = await wiring.get_scan_driver(
        store_id=tb.id,
        db=async_db_session,
        manager=mgr_ok,
        connector=lambda _port: drv_ok,
    )
    assert got is drv_ok
    assert isinstance(got, CdpScanDriver)

    # Through real FastAPI POST /scan (using real get_scan_driver, only manager
    # & connector overridden): scans items AND closes driver tab on teardown.
    drv_route, page_route = _make_logged_in_scan_driver()
    app.dependency_overrides[wiring.get_browser_manager] = lambda: mgr_ok
    app.dependency_overrides[wiring.get_session_connector] = lambda: (
        lambda _port: drv_route
    )
    try:
        scan_resp = await authenticated_client.post(
            f'/api/stores/{tb.id}/main-3-4/scan', json={}
        )
        assert scan_resp.status_code == 200
        body = scan_resp.json()
        assert body['ok'] is True
        assert body['gate_resolution'] == GateResolution.RESOLVED.value
        assert body['scanned_count'] == 1
        assert body['items'][0]['item_id'] == ITEM_1
        assert page_route.closed is True

        amz_resp = await authenticated_client.post(
            f'/api/stores/{amz.id}/main-3-4/scan', json={}
        )
        assert amz_resp.status_code == 400
    finally:
        app.dependency_overrides.pop(wiring.get_browser_manager, None)
        app.dependency_overrides.pop(wiring.get_session_connector, None)

    # 2. No CDP session -> None, and POST /scan keeps HUMAN_REQUIRED.
    mgr_none = FakeBrowserManager({})
    assert (
        await wiring.get_scan_driver(
            store_id=tb.id,
            db=async_db_session,
            manager=mgr_none,
            connector=lambda _port: pytest.fail('must not connect'),
        )
        is None
    )
    with dep_overrides(get_browser_manager=lambda: mgr_none):
        no_sess_resp = await authenticated_client.post(
            f'/api/stores/{tb.id}/main-3-4/scan', json={}
        )
        assert no_sess_resp.status_code == 200
        no_sess_body = no_sess_resp.json()
        assert no_sess_body['ok'] is False
        assert (
            no_sess_body['gate_resolution']
            == GateResolution.HUMAN_REQUIRED.value
        )

    # 3. Non-Taobao store -> None.
    assert (
        await wiring.get_scan_driver(
            store_id=amz.id,
            db=async_db_session,
            manager=mgr_ok,
            connector=lambda _port: pytest.fail('must not connect'),
        )
        is None
    )

    # 4. Not logged in -> None & driver closed.
    drv_logged_out, page_out = _make_logged_in_scan_driver(cookies=[])
    assert (
        await wiring.get_scan_driver(
            store_id=tb.id,
            db=async_db_session,
            manager=mgr_ok,
            connector=lambda _port: drv_logged_out,
        )
        is None
    )
    assert page_out.closed is True
    assert await wiring.get_scan_driver() is None


async def test_writeback_route_gates_preserved_with_real_wiring(
    authenticated_client, async_db_session, ws_dir, monkeypatch
) -> None:
    monkeypatch.setenv('VIBE_MAIN_3_4_WRITEBACK_CHANNEL', 'cdp')
    store = await mk_store(async_db_session, name='acme-tb')
    src_url = f'{CDN_BASE}/src.png'
    await mk_item(
        async_db_session,
        store.id,
        item_id=ITEM_3,
        status=WorkbenchItemStatus.MISSING_3_4.value,
        source_images=[src_url],
    )
    fetcher = FakeFetcher({src_url: make_square_png(600, label='WB')})
    pass_rev = FakeReviewer(
        VisionReviewOutcome(
            verdict=AV.PASS,
            checks=(VisionCheckItem(key='subject_intact', passed=True),),
        )
    )
    with dep_overrides(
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

    # Gate 0: candidate path containment remains enforced (downloads/ rejected).
    outside_dl = ws_dir / 'downloads' / 'acme-tb' / 'bad.png'
    outside_dl.parent.mkdir(parents=True, exist_ok=True)
    outside_dl.write_bytes(make_square_png(600, label='OUT'))
    with pytest.raises(HTTPException):
        repo.contain_candidate_path(str(outside_dl), require_exists=True)

    # Gate 1: human approval still required before writeback (even with session).
    mgr = FakeBrowserManager({store.id: 9222})
    drv_pre, _, _ = make_writeback_cdp_driver(item_id=ITEM_3)
    app.dependency_overrides[wiring.get_browser_manager] = lambda: mgr
    app.dependency_overrides[wiring.get_session_connector] = lambda: (
        lambda _port: drv_pre
    )
    try:
        pre_wb = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_3}/writeback',
            json={},
        )
        assert pre_wb.status_code == 409
    finally:
        app.dependency_overrides.pop(wiring.get_browser_manager, None)
        app.dependency_overrides.pop(wiring.get_session_connector, None)

    hr = await authenticated_client.post(
        f'/api/stores/{store.id}/main-3-4/items/{ITEM_3}/human-review',
        json={'decision': 'approve', 'note': 'ok'},
    )
    assert hr.status_code == 200
    assert hr.json()['status'] == WorkbenchItemStatus.PENDING_WRITEBACK.value

    # Gate 2: readback mismatch returns locked gate & POST /readback locks
    # status at readback_failed while forbidding automatic re-upload.
    def _make_ai_wb_driver(**kw: Any):
        drv, pg, ch = make_writeback_cdp_driver(**kw)
        item = kw.get('item_id', ITEM_1)
        frame = pg.frames[0]
        orig_eval = frame._eval_handler

        def _ai_eval(script: str) -> Any:
            out = orig_eval(script)
            if isinstance(out, list):
                for entry in out:
                    if isinstance(entry, dict) and 'card_text' in entry:
                        ai_name = f'1_{item}_1_ai.jpg'
                        entry['card_text'] = ai_name
                        entry['leaf_texts'] = [ai_name]
            return out

        frame._eval_handler = _ai_eval
        return drv, pg, ch

    drv_bad, page_bad, _ = _make_ai_wb_driver(
        item_id=ITEM_3,
        uploaded_src=f'{CDN_BASE}/up_1.jpg',
        after_src=f'{CDN_BASE}/other.jpg',
    )
    drv_rb_bad, page_rb_bad, _ = _make_ai_wb_driver(
        item_id=ITEM_3,
        uploaded_src=f'{CDN_BASE}/up_1.jpg',
        after_empty=True,
    )
    drv_auto, page_auto, _ = _make_ai_wb_driver(
        item_id=ITEM_3,
        uploaded_src=f'{CDN_BASE}/up_1.jpg',
        after_src=f'{CDN_BASE}/other.jpg',
    )
    bad_drivers = iter((drv_bad, drv_rb_bad, drv_auto))
    app.dependency_overrides[wiring.get_browser_manager] = lambda: mgr
    app.dependency_overrides[wiring.get_session_connector] = lambda: (
        lambda _port: next(bad_drivers)
    )
    try:
        bad_wb = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_3}/writeback',
            json={},
        )
        assert bad_wb.status_code == 200
        bad_body = bad_wb.json()
        assert (
            bad_body['gate_resolution'] == GateResolution.HUMAN_REQUIRED.value
        )
        assert (
            bad_body['gate']['code']
            == WritebackGateCode.READBACK_MISMATCH_LOCKED.value
        )
        assert bad_body['readback_status'] == 'mismatch'
        assert (
            bad_body['item']['status']
            == WorkbenchItemStatus.READBACK_FAILED.value
        )
        assert bad_body['auto_reupload_allowed'] is False
        assert (
            len(bad_body['per_slot']) == 1
            and bad_body['per_slot'][0]['matched'] is False
        )
        assert page_bad.closed is True

        rb_fail = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_3}/readback',
            json={},
        )
        assert rb_fail.status_code == 200
        rb_body = rb_fail.json()
        assert rb_body['readback_status'] == 'mismatch'
        assert (
            rb_body['item']['status']
            == WorkbenchItemStatus.READBACK_FAILED.value
        )
        assert rb_body['auto_reupload_allowed'] is False
        assert page_rb_bad.closed is True

        auto_retry = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_3}/writeback',
            json={'automatic': True},
        )
        assert auto_retry.status_code == 409
        assert page_auto.closed is True
    finally:
        app.dependency_overrides.pop(wiring.get_browser_manager, None)
        app.dependency_overrides.pop(wiring.get_session_connector, None)

    # Happy path on a fresh item: verified writeback + readback -> DONE.
    item_ok = '100000000099'
    await mk_item(
        async_db_session,
        store.id,
        item_id=item_ok,
        status=WorkbenchItemStatus.MISSING_3_4.value,
        source_images=[src_url],
    )
    with dep_overrides(
        get_source_fetcher=lambda: fetcher,
        get_vision_reviewer=lambda: pass_rev,
    ):
        await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{item_ok}/generate'
        )
        await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{item_ok}/ai-review',
            json={},
        )
    await authenticated_client.post(
        f'/api/stores/{store.id}/main-3-4/items/{item_ok}/human-review',
        json={'decision': 'approve', 'note': 'ok'},
    )

    uploaded_ok = f'{CDN_BASE}/ok_99.jpg'
    drv_ok, page_ok, _ = _make_ai_wb_driver(
        item_id=item_ok, uploaded_src=uploaded_ok
    )
    app.dependency_overrides[wiring.get_browser_manager] = lambda: mgr
    app.dependency_overrides[wiring.get_session_connector] = lambda: (
        lambda _port: drv_ok
    )
    try:
        ok_wb = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{item_ok}/writeback',
            json={},
        )
        assert ok_wb.status_code == 200
        ok_body = ok_wb.json()
        assert ok_body['gate_resolution'] == GateResolution.RESOLVED.value
        assert ok_body['readback_status'] == 'matched'
        assert ok_body['item']['status'] == WorkbenchItemStatus.DONE.value
        assert page_ok.closed is True
    finally:
        app.dependency_overrides.pop(wiring.get_browser_manager, None)
        app.dependency_overrides.pop(wiring.get_session_connector, None)

    # Direct contract execution outside FastAPI also resolves end-to-end.
    drv_direct, page_direct, _ = make_writeback_cdp_driver(
        item_id=item_ok, uploaded_src=uploaded_ok
    )
    contract_ok = await wiring.get_writeback_contract(
        store_id=store.id,
        db=async_db_session,
        manager=mgr,
        connector=lambda _port: drv_direct,
    )
    assert contract_ok.transport is not None
    assert contract_ok.verified_route == VERIFIED_ALL_SUCAI_ROUTE

    req = WritebackRequest(
        store_id=store.id,
        store_name=store.name,
        item_id=item_ok,
        candidate_id='cand-99',
        candidate_image_path=str(
            ws_dir / 'main_3_4' / 'acme-tb' / f'1_{item_ok}_1.jpg'
        ),
        state=ItemStateSnapshot(
            status=WorkbenchItemStatus.PENDING_WRITEBACK,
            ai_outcome=AIOutcome.PASS,
            human_decision=HumanDecision.APPROVE,
        ),
    )
    out = await execute_writeback(req, contract_ok)
    assert out.resolution is GateResolution.RESOLVED
    assert out.item_status is WorkbenchItemStatus.DONE
    await drv_direct.close()
    assert page_direct.closed is True


async def test_session_provider_revokes_if_port_disappears(
    async_db_session,
) -> None:
    store = await mk_store(async_db_session, name='acme-tb')
    drv, page = _make_logged_in_scan_driver()
    mgr = FakeBrowserManager({store.id: 9222})
    opened = await session_provider.open_verified_session(
        store, manager=mgr, connector=lambda _port: drv
    )
    assert opened is not None
    provide = session_provider.make_session_provider(
        opened, manager=mgr, platform_id='taobao'
    )
    assert await provide(store.id) == opened.session
    mgr._ports[store.id] = None
    assert await provide(store.id) is None
    assert page.closed is False


def test_cdp_wiring_files_cross_platform_and_line_limit() -> None:
    drive_re = re.compile(r'(?:^|[\s\'"])[A-Za-z]:(?:\\|/(?!/))')
    exe_re = re.compile(r'[A-Za-z0-9_-]+\.exe\b', re.IGNORECASE)
    os_path_tok = 'os.' + 'path'
    for mod in (cdp_driver, session_provider, wiring):
        path = Path(mod.__file__)
        text = path.read_text(encoding='utf-8')
        assert len(text.splitlines()) <= 800, path
        assert os_path_tok not in text, path
        assert not drive_re.search(text), path
        assert not exe_re.search(text), path
    self_text = Path(__file__).read_text(encoding='utf-8')
    assert len(self_text.splitlines()) <= 800
    assert os_path_tok not in self_text
    assert not drive_re.search(self_text)
    assert not exe_re.search(self_text)
