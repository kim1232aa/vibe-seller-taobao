"""Unit tests for Wave 2B progressive scan, resume, shelf status & list total."""

from __future__ import annotations

import json
from typing import Any

import pytest
from sqlalchemy import select

from app.browser import chrome as chrome_mod, cookie_vault, taobao_auth
from app.browser.wrapper import store_slug
from app.main_3_4 import wiring
from app.main_3_4.cdp_driver import CdpSucaiDriver
from app.main_3_4.mtop_scan_transport import (
    MtopScanTransport,
    ProgressiveScanResult,
)
from app.main_3_4.qianniu_spec import ALL_SUCAI_ROUTE_SPEC
from app.main_3_4.scan_transport import load_scan_checkpoint
from app.main_3_4.scanner import (
    ALL_SUCAI_SCAN_JS,
    PaginationInfo,
    ScanErrorCode,
    ScannedPageResult,
    ScannedWorkbenchItem,
)
from app.main_3_4.state import WorkbenchItemStatus
from app.models.main_3_4 import Main34Candidate, Main34Item
from app.models.store import Store
from app.taobao_publish.submit_contract import GateResolution
from tests.unit.test_main_3_4_wiring_helpers import (
    CDN_BASE,
    ITEM_1,
    ITEM_2,
    FakeContext,
    FakePage,
    dep_overrides,
    isolate_env_and_network as isolate_env_and_network,
    mk_item,
    mk_store,
    ws_dir as ws_dir,
)

pytestmark = pytest.mark.unit

_COOKIES = {
    '_m_h5_tk': 'tok_9999999999999',
    '_m_h5_tk_enc': 'enc-val',
    'cookie2': 'c2-val',
}


def _row(item_id: str, title: str, *, with_3_4: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {
        'itemId': item_id,
        'catId': '50010850',
        'disabled': False,
        'itemDesc': {'desc': [{'text': title}, {'text': f'ID:{item_id}'}]},
        'images': {
            'value': [{'url': '//img.alicdn.com/sq.jpg_320x320q80_.webp'}]
        },
        'operator_m': {},
    }
    if with_3_4:
        out['threeToFourImages'] = {
            'value': [
                {
                    'url': '//img.alicdn.com/p1.jpg',
                    'width': '600',
                    'height': '800',
                }
            ]
        }
    return out


class _ScriptedMtopExecutor:
    def __init__(self, handler):
        self._handler = handler
        self.calls: list[tuple[str, int]] = []

    async def call_async(self, data_dict):
        jb = json.loads(data_dict['jsonBody'])
        tab = jb['tab']
        page = jb['pagination']['current']
        self.calls.append((tab, page))
        return self._handler(tab, page)


def _mtop_ok(rows: list[dict[str, Any]], *, page: int, size: int, total: int):
    return {
        'ret': ['SUCCESS::调用成功'],
        'data': {
            'result': json.dumps({
                'success': True,
                'data': {
                    'pagination': {
                        'current': page,
                        'pageSize': size,
                        'total': total,
                    },
                    'table': {'dataSource': rows},
                },
            })
        },
    }


async def test_scan_persists_completed_pages_before_block_and_resumes(
    authenticated_client, async_db_session, ws_dir
):
    store = await mk_store(async_db_session, name='acme-resume')
    await mk_item(
        async_db_session,
        store.id,
        item_id='100000000099',
        status=WorkbenchItemStatus.PENDING_HUMAN_REVIEW.value,
        source_images=[f'{CDN_BASE}/old.jpg'],
    )

    def _rows(start_idx: int, end_idx: int) -> list[dict[str, Any]]:
        return [
            _row(str(100000000000 + idx), f'Item {idx}')
            for idx in range(start_idx, end_idx + 1)
        ]

    block_p3 = True

    def handler(tab: str, page: int):
        if tab == 'all_sucai':
            if page == 1:
                return _mtop_ok(_rows(1, 20), page=1, size=20, total=45)
            if page == 2:
                return _mtop_ok(_rows(21, 40), page=2, size=20, total=45)
            if page == 3 and block_p3:
                return {'ret': ['FAIL_SYS_USER_VALIDATE', 'RGV587_ERROR::SM']}
            return _mtop_ok(_rows(41, 45), page=3, size=20, total=45)
        if tab == 'on_sale_sucai':
            return _mtop_ok(
                [
                    _row('100000000001', 'Item 1'),
                    _row('100000000041', 'Item 41'),
                ],
                page=1,
                size=20,
                total=2,
            )
        if tab == 'in_stock_sucai':
            return _mtop_ok(
                [_row('100000000021', 'Item 21')], page=1, size=20, total=1
            )
        raise AssertionError(f'Unexpected tab {tab}')

    executor = _ScriptedMtopExecutor(handler)
    transport = MtopScanTransport({}, executor=executor)

    with dep_overrides(get_mtop_scan_transport=lambda: transport):
        r1 = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/scan', json={'mode': 'mtop'}
        )

    assert r1.status_code == 200
    b1 = r1.json()
    assert b1['ok'] is False
    assert b1['gate_resolution'] == GateResolution.HUMAN_REQUIRED.value
    assert b1['detail'].startswith(f'{ScanErrorCode.HUMAN_REQUIRED.value}:')
    assert b1['last_completed_page'] == 2
    assert b1['next_page'] == 3
    assert b1['persisted_count'] == 40

    rows_after_fail = {
        r.item_id: r
        for r in (
            await async_db_session.scalars(
                select(Main34Item).where(Main34Item.store_id == store.id)
            )
        ).all()
    }
    expected_after_fail = {str(100000000000 + i) for i in range(1, 41)} | {
        '100000000099'
    }
    assert set(rows_after_fail) == expected_after_fail
    # Interrupted scan MUST NOT falsely mark existing items as delisted.
    assert rows_after_fail['100000000099'].shelf_status is None
    ckpt = await load_scan_checkpoint(store.id)
    assert ckpt is not None and ckpt.next_page == 3

    # Clear block & resume from page 3 without re-fetching pages 1 and 2.
    block_p3 = False
    executor.calls.clear()
    with dep_overrides(get_mtop_scan_transport=lambda: transport):
        r2 = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/scan',
            json={'mode': 'mtop', 'resume': True},
        )

    assert r2.status_code == 200
    b2 = r2.json()
    assert b2['ok'] is True
    assert executor.calls == [
        ('all_sucai', 3),
        ('on_sale_sucai', 1),
        ('in_stock_sucai', 1),
    ]
    assert b2['last_completed_page'] == 3
    assert b2['persisted_count'] == 5
    assert b2['shelf_counts'] == {
        'on_sale': 2,
        'in_stock': 1,
        'delisted': 0,
        'unknown': 43,
        'total': 46,
    }
    assert await load_scan_checkpoint(store.id) is None

    # Resumed scan (start > 1) still must NOT mark un-checked items delisted.
    await async_db_session.refresh(rows_after_fail['100000000099'])
    assert rows_after_fail['100000000099'].shelf_status is None


async def test_full_scan_reconciles_on_sale_in_stock_and_delisted_preserving_history(
    authenticated_client, async_db_session, ws_dir
):
    store = await mk_store(async_db_session, name='acme-shelf')
    keep = await mk_item(
        async_db_session,
        store.id,
        item_id=ITEM_1,
        status=WorkbenchItemStatus.PENDING_HUMAN_REVIEW.value,
        source_images=[f'{CDN_BASE}/1.jpg'],
    )
    gone = await mk_item(
        async_db_session,
        store.id,
        item_id='100000000088',
        status=WorkbenchItemStatus.PENDING_WRITEBACK.value,
        source_images=[f'{CDN_BASE}/gone.jpg'],
    )
    cand = Main34Candidate(
        workbench_item_id=gone.id,
        store_id=store.id,
        item_id=gone.item_id,
        slot_index=1,
        image_path='main_3_4/acme-shelf/1_100000000088_1.jpg',
    )
    async_db_session.add(cand)
    await async_db_session.commit()

    def handler(tab: str, page: int):
        assert page == 1
        if tab == 'all_sucai':
            return _mtop_ok(
                [
                    _row(ITEM_1, 'Active OnSale'),
                    _row(ITEM_2, 'Active InStock', with_3_4=True),
                ],
                page=1,
                size=20,
                total=2,
            )
        if tab == 'on_sale_sucai':
            return _mtop_ok(
                [_row(ITEM_1, 'Active OnSale')], page=1, size=20, total=1
            )
        return _mtop_ok(
            [_row(ITEM_2, 'Active InStock')], page=1, size=20, total=1
        )

    transport = MtopScanTransport({}, executor=_ScriptedMtopExecutor(handler))
    with dep_overrides(get_mtop_scan_transport=lambda: transport):
        resp = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/scan', json={'mode': 'mtop'}
        )

    assert resp.status_code == 200
    body = resp.json()
    assert body['ok'] is True
    assert body['shelf_counts'] == {
        'on_sale': 1,
        'in_stock': 1,
        'delisted': 1,
        'unknown': 0,
        'total': 3,
    }
    await async_db_session.refresh(keep)
    await async_db_session.refresh(gone)
    assert keep.shelf_status == 'on_sale'
    assert keep.status == WorkbenchItemStatus.PENDING_HUMAN_REVIEW.value
    assert gone.shelf_status == 'delisted'
    assert gone.status == WorkbenchItemStatus.PENDING_WRITEBACK.value
    kept_cands = (
        await async_db_session.scalars(
            select(Main34Candidate).where(
                Main34Candidate.workbench_item_id == gone.id
            )
        )
    ).all()
    assert len(kept_cands) == 1

    # Re-list on Qianniu -> subsequent scan clears stale 'delisted' state.
    relist_resp = await authenticated_client.post(
        f'/api/stores/{store.id}/main-3-4/scan',
        json={'items': [{'item_id': gone.item_id, 'title': 'Re-listed'}]},
    )
    assert relist_resp.status_code == 200
    await async_db_session.refresh(gone)
    assert gone.shelf_status is None
    assert gone.status == WorkbenchItemStatus.PENDING_WRITEBACK.value


async def test_external_cdp_uses_page_mtop_no_cookie_export_and_sdk_auto_fallback(
    authenticated_client, async_db_session, ws_dir
):
    ext_store = Store(
        name='acme-ext',
        browser_backend='chrome',
        browser_config='{}',
        platforms=json.dumps(['taobao']),
        countries=json.dumps(['CN']),
        platform_countries='{}',
        external_cdp_port=64958,
    )
    async_db_session.add(ext_store)
    await async_db_session.commit()
    await async_db_session.refresh(ext_store)

    class _NoCookieCtx(FakeContext):
        async def cookies(self):
            raise AssertionError('Must NOT export cookies for MTOP scan!')

    mode_flag = {'kind': 'ok'}

    def eval_handler(script: str):
        if script == ALL_SUCAI_SCAN_JS:
            return {
                'page_url': ALL_SUCAI_ROUTE_SPEC.page_url,
                'pagination_text': '共 1 件商品',
                'rows': [
                    {
                        'td_count': 5,
                        'td1_text': f'DOM Fallback Tee\nID:{ITEM_2}',
                        'td2_images': [f'{CDN_BASE}/dom.jpg'],
                        'td3_images': [],
                        'td3_empty_count': 5,
                        'td4_text': '发布',
                    }
                ],
            }
        if 'mtop.taobao.sell.pc.manage.async' in script:
            if mode_flag['kind'] == 'sdk_unavailable':
                return {'error': 'sdk_unavailable'}
            if mode_flag['kind'] == 'human_required':
                return {
                    'status': 200,
                    'body': {'ret': ['FAIL_SYS_USER_VALIDATE', 'RGV587']},
                }
            if '"tab":"on_sale_sucai"' in script:
                return {
                    'status': 200,
                    'body': _mtop_ok(
                        [_row(ITEM_1, 'Page MTOP Tee')],
                        page=1,
                        size=20,
                        total=1,
                    ),
                }
            if '"tab":"in_stock_sucai"' in script:
                return {
                    'status': 200,
                    'body': _mtop_ok([], page=1, size=20, total=0),
                }
            return {
                'status': 200,
                'body': _mtop_ok(
                    [_row(ITEM_1, 'Page MTOP Tee')], page=1, size=20, total=1
                ),
            }
        return ''

    page = FakePage(
        url=ALL_SUCAI_ROUTE_SPEC.page_url,
        context=_NoCookieCtx(cookies_list=[]),
        eval_handler=eval_handler,
    )
    driver = CdpSucaiDriver(page, timeout_ms=500, poll_interval_s=0.01)

    with dep_overrides(get_scan_driver=lambda: driver):
        # 1. External browser with window.lib.mtop uses PageMtopScanTransport without goto.
        ok_resp = await authenticated_client.post(
            f'/api/stores/{ext_store.id}/main-3-4/scan', json={'mode': 'auto'}
        )
        assert ok_resp.status_code == 200
        ok_body = ok_resp.json()
        assert ok_body['ok'] is True
        assert [i['item_id'] for i in ok_body['items']] == [ITEM_1]
        assert ok_body['items'][0]['shelf_status'] == 'on_sale'
        assert page.events == []

        # 2. sdk_unavailable in auto mode falls back smoothly to CdpScanTransport DOM scan.
        mode_flag['kind'] = 'sdk_unavailable'
        fb_resp = await authenticated_client.post(
            f'/api/stores/{ext_store.id}/main-3-4/scan', json={'mode': 'auto'}
        )
        assert fb_resp.status_code == 200
        fb_body = fb_resp.json()
        assert fb_body['ok'] is True
        assert [i['item_id'] for i in fb_body['items']] == [ITEM_2]
        assert len(page.events) == 1 and page.events[0].startswith('goto:')

        # 3. sdk_unavailable in strict mtop mode does NOT fall back.
        strict_resp = await authenticated_client.post(
            f'/api/stores/{ext_store.id}/main-3-4/scan', json={'mode': 'mtop'}
        )
        assert strict_resp.status_code == 200
        strict_body = strict_resp.json()
        assert strict_body['ok'] is False
        assert strict_body['detail'].startswith(
            f'{ScanErrorCode.SDK_UNAVAILABLE.value}:'
        )

        # 4. human_required in auto mode NEVER falls back to DOM scan.
        mode_flag['kind'] = 'human_required'
        events_before = len(page.events)
        gate_resp = await authenticated_client.post(
            f'/api/stores/{ext_store.id}/main-3-4/scan', json={'mode': 'auto'}
        )
        assert gate_resp.status_code == 200
        gate_body = gate_resp.json()
        assert gate_body['ok'] is False
        assert gate_body['detail'].startswith(
            f'{ScanErrorCode.HUMAN_REQUIRED.value}:'
        )
        assert len(page.events) == events_before


async def test_managed_store_prefers_vault_cookies_over_page_mtop(
    authenticated_client, async_db_session, ws_dir, monkeypatch
):
    monkeypatch.setattr(chrome_mod, 'PROFILES_DIR', ws_dir / 'profiles')
    # Key storage differs per OS (DPAPI, Keychain, env) and has its own tests.
    monkeypatch.setattr(cookie_vault, '_master_key', lambda *_, **__: b'3' * 32)
    store = await mk_store(async_db_session, name='acme-managed')
    spec = taobao_auth.platform_of('taobao', 'seller')
    vault = cookie_vault.CookieVault(ws_dir / 'profiles')
    await vault.save(
        ws_dir / 'profiles' / store_slug(store.name, store.id),
        spec,
        [
            {'name': k, 'value': v, 'domain': '.taobao.com', 'path': '/'}
            for k, v in _COOKIES.items()
        ],
    )

    page_evals = []

    class _ManagedMgr:
        def active_session_source(self, _sid):
            return 'managed'

    async def fake_scan_pages(self, **_kw):
        assert dict(self.cookies) == _COOKIES
        tab = _kw.get('tab', 'all_sucai')
        on_page = _kw.get('on_page')
        if tab == 'in_stock_sucai':
            return ProgressiveScanResult(
                items=[],
                pagination=PaginationInfo(0, 1, 20, 0, False, None),
                total_items=0,
                pages_scanned=1,
                complete_from_page_one=True,
            )
        item = ScannedWorkbenchItem(
            ITEM_1,
            'Vault Item',
            [f'{CDN_BASE}/v.jpg'],
            [],
            5,
            WorkbenchItemStatus.MISSING_3_4.value,
        )
        pag = PaginationInfo(1, 1, 20, 1, False, None)
        if on_page is not None:
            await on_page(ScannedPageResult(items=[item], pagination=pag))
        return ProgressiveScanResult(
            items=[item],
            pagination=pag,
            total_items=1,
            pages_scanned=1,
            complete_from_page_one=True,
        )

    monkeypatch.setattr(
        MtopScanTransport, 'scan_inventory_pages', fake_scan_pages
    )
    driver = CdpSucaiDriver(
        FakePage(
            url=ALL_SUCAI_ROUTE_SPEC.page_url,
            eval_handler=lambda s: page_evals.append(s) or '',
        )
    )
    assert isinstance(wiring.get_scan_driver, object)
    with dep_overrides(
        get_scan_driver=lambda: driver,
        get_browser_manager=lambda: _ManagedMgr(),
    ):
        resp = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/scan', json={'mode': 'auto'}
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body['ok'] is True
    assert body['items'][0]['shelf_status'] == 'on_sale'
    assert page_evals == []


async def test_items_endpoint_filters_by_shelf_status_and_returns_real_total(
    authenticated_client, async_db_session, ws_dir
):
    store = await mk_store(async_db_session, name='acme-list-total')
    seeded = [
        ('100000000001', 'Alpha Shirt', 'missing_3_4', 'on_sale'),
        ('100000000002', 'Beta Pants', 'done', 'on_sale'),
        ('100000000003', 'Gamma Shirt', 'missing_3_4', 'in_stock'),
        ('100000000004', 'Delta Hat', 'missing_3_4', 'in_stock'),
        ('100000000005', 'Epsilon Coat', 'done', 'delisted'),
    ]
    for iid, title, st, shelf in seeded:
        async_db_session.add(
            Main34Item(
                store_id=store.id,
                item_id=iid,
                title=title,
                source_images='[]',
                current_3_4_images='[]',
                status=st,
                shelf_status=shelf,
            )
        )
    await async_db_session.commit()

    all_p1 = await authenticated_client.get(
        f'/api/stores/{store.id}/main-3-4/items',
        params={'limit': 2, 'offset': 0},
    )
    assert all_p1.status_code == 200
    b_all = all_p1.json()
    assert len(b_all['items']) == 2
    assert b_all['total'] == 5
    assert b_all['shelf_counts'] == {
        'on_sale': 2,
        'in_stock': 2,
        'delisted': 1,
        'unknown': 0,
        'total': 5,
    }

    on_sale = await authenticated_client.get(
        f'/api/stores/{store.id}/main-3-4/items',
        params={'shelf_status': 'on_sale', 'limit': 1, 'offset': 1},
    )
    assert on_sale.status_code == 200
    assert len(on_sale.json()['items']) == 1
    assert on_sale.json()['total'] == 2
    assert on_sale.json()['items'][0]['shelf_status'] == 'on_sale'

    combined = await authenticated_client.get(
        f'/api/stores/{store.id}/main-3-4/items',
        params={
            'shelf_status': 'in_stock',
            'status': 'missing_3_4',
            'q': 'Shirt',
        },
    )
    assert combined.status_code == 200
    assert combined.json()['total'] == 1
    assert [i['item_id'] for i in combined.json()['items']] == ['100000000003']

    bad = await authenticated_client.get(
        f'/api/stores/{store.id}/main-3-4/items',
        params={'shelf_status': 'bogus'},
    )
    assert bad.status_code == 400
