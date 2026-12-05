"""Unit tests for Pinduoduo (PDD) report catalog, recipes, ledger, and session.

All identifiers are synthetic placeholders (``acme``, ``100000000001``) and
tests run completely offline using in-memory SQLite, ``tmp_path``, and fake CDP
transports.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app import models  # noqa: F401
from app.auth import get_current_user
from app.browser import external_cdp
from app.browser.base import BrowserSessionInfo
from app.browser.manager import BrowserManager
from app.database import get_db
from app.models.base import Base
from app.models.store import Store
from app.models.user import User
from app.routers import (
    collect as collect_router_mod,
    external_browser as ext_router,
)
from app.routers.collect import collect_router
from app.routers.stores import router as stores_router
from app.taobao_collect import catalog, compiler, ledger, rpa, selection
from app.taobao_collect.models import RPA_CODES, RpaError

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[2]
_RECIPES_PDD = (
    _ROOT / 'app' / 'skills_v2' / 'qianniu-collect' / 'recipes' / 'pdd'
)

_PDD_VERIFIED = frozenset({
    'pdd_ads_overview',
    'pdd_product_detail_top10',
    'pdd_product_overview',
    'pdd_service_overview',
    'pdd_service_violation',
    'pdd_shop_overview',
    'pdd_traffic_overview',
    'pdd_transaction_overview',
})
_PDD_UNVERIFIED = frozenset({
    'pdd_ads_star_detail',
    'pdd_product_detail_single',
    'pdd_product_list',
})
_FIVE_DOMAINS = (
    '经营总览',
    '流量转化',
    '运营推广',
    '商品供给',
    '服务履约',
)


class TestPddRecipeInventoryAndCompilation:
    """The 11 PDD recipes (8 verified, 3 unverified) compile and select cleanly."""

    PDD_IDS = _PDD_VERIFIED | _PDD_UNVERIFIED

    def test_all_11_pdd_recipes_discovered_with_8_verified_and_3_unverified(
        self,
    ):
        files = sorted(_RECIPES_PDD.glob('*.json'))
        assert len(files) == 11
        listed = selection.list_recipes(platform='pdd')
        by_id = {m['id']: m for m in listed}
        assert set(by_id) == self.PDD_IDS
        for rid in _PDD_VERIFIED:
            assert by_id[rid]['verified'] is True, rid
            assert by_id[rid]['domains'], rid
            assert by_id[rid]['domainsValid'] is True, rid
        for rid in _PDD_UNVERIFIED:
            assert by_id[rid]['verified'] is False, rid
            assert by_id[rid]['domainsValid'] is True, rid
        assert by_id['pdd_product_detail_single']['needsParams'] is True
        assert by_id['pdd_ads_star_detail']['hasDownload'] is True

    def test_pdd_selection_excludes_unverified_and_supports_domain_filter(self):
        acc = {'id': 'acme-pdd', 'platform': 'pdd'}
        sel = selection.select_recipes_for_account(acc)
        assert sel['ok'] is True
        assert set(sel['picked_ids']) == _PDD_VERIFIED
        assert set(sel['skipped']['unverified']) == {
            'pdd_ads_star_detail',
            'pdd_product_list',
        }
        assert sel['skipped']['needsParams'] == ['pdd_product_detail_single']

        # Filtering by 运营推广 picks only pdd_ads_overview when verified only,
        # and picks both ads recipes when include_unverified=True.
        ads_only = selection.select_recipes_for_account(
            {'id': 'acme-pdd', 'platform': 'pdd', 'collection': {'domains': ['运营推广']}}
        )
        assert ads_only['picked_ids'] == ['pdd_ads_overview']

        ads_all = selection.select_recipes_for_account(
            {'id': 'acme-pdd', 'platform': 'pdd', 'collection': {'domains': ['运营推广']}},
            include_unverified=True,
        )
        assert set(ads_all['picked_ids']) == {
            'pdd_ads_overview',
            'pdd_ads_star_detail',
        }

        # PDD does not support auto product params, so needsParams recipe is
        # gated out even when include_unverified=True unless allow_needs_params=True.
        supply_unver = selection.select_recipes_for_account(
            {'id': 'acme-pdd', 'platform': 'pdd', 'collection': {'domains': ['商品供给']}},
            include_unverified=True,
        )
        assert 'pdd_product_detail_single' in supply_unver['skipped']['needsParams']

        stats = selection.recipe_stats('pdd')
        assert stats['total'] == 11
        assert stats['verified'] == 8
        assert stats['runnable'] == 8
        assert stats['auto_params'] is False

    def test_every_pdd_recipe_compiles_preserving_verified_and_special_steps(
        self,
    ):
        for rid in sorted(self.PDD_IDS):
            loaded = selection.load_recipe(rid)
            assert loaded is not None, rid
            params = (
                {'productIds': ['100000000001']}
                if loaded['meta'].get('needsParams')
                else None
            )
            compiled = compiler.compile_execution(
                loaded['raw'],
                start='2026-10-03',
                end='2026-11-01',
                params=params,
                run_id='run_pdd_01',
            )
            assert compiled['recipe_id'] == rid
            assert compiled['ops']
            contract = compiled['catalog_contract']
            assert contract['platform'] == 'pdd'
            assert contract['domains_valid'] is True
            assert contract['verified'] is (rid in _PDD_VERIFIED), rid

        # pdd_product_overview waitFor uses top-level `selector` without `target`.
        po = compiler.compile_execution(
            selection.load_recipe('pdd_product_overview')['raw']
        )
        wait_ops = [op for op in po['ops'] if op.get('op') == 'wait']
        assert wait_ops
        assert 'goods-overview-new_cardBox' in wait_ops[0]['expr']

        def _walk_ops(ops_list):
            for op in ops_list:
                yield op
                for branch_key in ('ops', 'else_ops'):
                    nested = op.get(branch_key)
                    if isinstance(nested, list):
                        yield from _walk_ops(nested)

        # pdd_product_detail_single while uses compound `allOf` + `not`.
        pds = compiler.compile_execution(
            selection.load_recipe('pdd_product_detail_single')['raw'],
            params={'productId': '100000000001'},
        )
        loop_ops = [op for op in _walk_ops(pds['ops']) if op.get('op') == 'loop']
        assert loop_ops
        assert loop_ops[0]['cond']['op'] == 'allOf'
        assert loop_ops[0]['cond']['conditions'][0]['op'] == 'not'

        # pdd_product_detail_top10 queryAll inside iframe keeps `frame` scoping.
        top10 = compiler.compile_execution(
            selection.load_recipe('pdd_product_detail_top10')['raw']
        )
        iframe_qas = [
            op
            for op in _walk_ops(top10['ops'])
            if op.get('action') == 'queryAll'
            and 'frame-body-01:directions' in op.get('step_id', '')
        ]
        assert iframe_qas
        assert 'goods_data_detail' in iframe_qas[0]['expr']

    async def test_compound_all_of_not_and_selector_fallback_execute(self):
        calls = 0

        async def send(_method, params):
            nonlocal calls
            expr = str(params.get('expression') or '')
            if 'goods-overview-new_cardBox' in expr:
                return {'result': {'value': {'found': True, 'visible': True}}}
            if 'target-row' in expr:
                # Found on the 2nd iteration after clicking next.
                found = calls >= 1
                return {'result': {'value': {'found': found, 'visible': found}}}
            if 'next-btn' in expr:
                if 'hit.el.click()' in expr:
                    calls += 1
                    return {
                        'result': {
                            'value': {
                                'found': True,
                                'visible': True,
                                'clicked': True,
                            }
                        }
                    }
                if 'const r = hit.el.getBoundingClientRect()' in expr:
                    return {
                        'result': {'value': {'found': True, 'visible': False}}
                    }
                return {'result': {'value': {'found': True, 'visible': True}}}
            return {'result': {'value': {'ok': True, 'value': 'done'}}}

        dsl = {
            'id': 'acme_pdd_compound',
            'platform': 'pdd',
            'domains': ['商品供给'],
            'steps': [
                {
                    'id': 'wait-sel',
                    'action': 'waitFor',
                    'selector': '.goods-overview-new_cardBox',
                    'timeoutMs': 200,
                },
                {
                    'id': 'loop-allof',
                    'action': 'while',
                    'maxIterations': 5,
                    'condition': {
                        'allOf': [
                            {
                                'not': {
                                    'kind': 'element',
                                    'target': [{'by': 'css', 'value': '.target-row'}],
                                    'state': 'visible',
                                    'timeoutMs': 50,
                                }
                            },
                            {
                                'kind': 'element',
                                'target': [{'by': 'css', 'value': '.next-btn'}],
                                'state': 'visible',
                                'timeoutMs': 50,
                            },
                        ]
                    },
                    'body': [
                        {
                            'id': 'click-next',
                            'action': 'click',
                            'target': [{'by': 'css', 'value': '.next-btn'}],
                        }
                    ],
                },
            ],
        }
        res = await rpa.run_dsl(
            dsl,
            send=send,
            sleep=lambda _ms: _async_noop(),
        )
        assert res.ok is True, res.error
        assert calls == 1


async def _async_noop():
    return None


class TestPddCatalogAndProtectedValueGuard:
    """PDD catalog ports all 5 domains, 15 sources, 153 metrics, and value guard."""

    def test_pdd_catalog_info_domains_and_sources(self):
        assert catalog.CATALOG_PLATFORMS == ('taobao', 'tmall', 'pdd')
        assert catalog.catalog_domain_ids('pdd') == _FIVE_DOMAINS
        with pytest.raises(RpaError) as exc:
            catalog.validate_collection_domain('pdd', '竞争洞察')
        assert exc.value.code == RPA_CODES['INVALID_DOMAIN']

        info = catalog.catalog_info()
        pdd = info['platforms']['pdd']
        assert pdd['label'] == '拼多多'
        assert pdd['metric_count'] == 153
        assert pdd['assigned_metric_count'] == 131
        assert pdd['unassigned_metric_count'] == 22
        assert pdd['excluded_extra_domain_metrics'] == {'竞争洞察': 0}
        assert pdd['source_count'] == 15
        assert pdd['recipe_count'] == 11
        assert pdd['verified_recipe_count'] == 8
        assert pdd['unverified_recipe_count'] == 3
        assert pdd['source_status_counts'] == {
            'verified': 7,
            'unverified': 3,
            'missing_upstream_recipe': 5,
            'manual_only': 0,
        }

        sources = {s['src_id']: s for s in catalog.catalog_sources('pdd')}
        assert sources['rpa_pdd_shop_overview']['status'] == 'verified'
        assert sources['rpa_pdd_shop_overview']['recipe_id'] == 'pdd_shop_overview'
        assert sources['rpa_pdd_product_list']['status'] == 'unverified'
        assert (
            sources['rpa_pdd_ads_product_daily']['status']
            == 'missing_upstream_recipe'
        )
        assert sources['pdd_ads_overview']['origin'] == 'local_only'
        assert sources['pdd_ads_overview']['status'] == 'verified'

    def test_protected_raw_glyphs_are_never_treated_as_numeric(self, tmp_path):
        # 1. Catalog validation rejects private-use glyphs or [?U+XXXX] in value(s).
        for bad_record in (
            {
                'metricId': 'pdd_shop_overview__实时经营',
                'bizDate': '2026-11-01',
                'value': '\ue001\ue002',
            },
            {
                'metricId': 'pdd_shop_overview__实时经营',
                'bizDate': '2026-11-01',
                'value': '12[?U+E002]',
            },
            {
                'metricId': 'pdd_shop_overview__实时经营',
                'bizDate': '2026-11-01',
                'values': {'成交金额': '\ue3f7'},
            },
            {
                'metricId': 'pdd_shop_overview__实时经营',
                'bizDate': '2026-11-01',
                'metric': '\ue3f7成交',
                'value': 10,
            },
        ):
            res = catalog.validate_metric_records('pdd', '经营总览', [bad_record])
            assert res['ok'] is False, bad_record

        # 2. Ledger import also rejects protected raw values and keeps coverage clean.
        store_ledger = ledger.open_store_ledger(
            'store-pdd-acme', platform='pdd', root_dir=tmp_path
        )
        imp = store_ledger.import_records(
            '经营总览',
            [
                {
                    'metricId': 'pdd_shop_overview__实时经营',
                    'bizDate': '2026-11-01',
                    'value': '\ue001\ue002',
                }
            ],
            coverage_start='2026-11-01',
            coverage_end='2026-11-01',
        )
        assert imp['ok'] is False
        assert imp['coverageRecorded'] is False
        assert not store_ledger.records_path.exists()

    def test_pdd_ledger_is_isolated_from_taobao_on_same_store(self, tmp_path):
        tb_ledger = ledger.open_store_ledger(
            'store-multi', platform='taobao', root_dir=tmp_path
        )
        pdd_ledger = ledger.open_store_ledger(
            'store-multi', platform='pdd', root_dir=tmp_path
        )
        assert tb_ledger.store_dir != pdd_ledger.store_dir

        pdd_ledger.import_records(
            '经营总览',
            [
                {
                    'metricId': 'pdd_shop_overview__实时经营',
                    'bizDate': '2026-11-01',
                    'value': 88.5,
                }
            ],
            coverage_start='2026-11-01',
            coverage_end='2026-11-01',
        )
        assert pdd_ledger.summary()['total_records'] == 1
        assert tb_ledger.summary()['total_records'] == 0


@pytest_asyncio.fixture
async def pdd_api_client(tmp_path, monkeypatch):
    monkeypatch.setenv('QIANNIU_SYCM_LEDGER_DIR', str(tmp_path / 'ledger'))
    engine = create_async_engine('sqlite+aiosqlite:///:memory:')
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_maker = async_sessionmaker(
        engine, class_=AsyncSession, expire_on_commit=False
    )
    test_app = FastAPI()
    test_app.include_router(collect_router)
    test_app.include_router(stores_router)

    async def _db_override():
        session = session_maker()
        try:
            yield session
        finally:
            await session.close()

    async def _user_override():
        return User(
            id='u-admin',
            username='admin',
            email='admin@example.com',
            password_hash='x',
            role='admin',
        )

    test_app.dependency_overrides[get_db] = _db_override
    test_app.dependency_overrides[get_current_user] = _user_override

    async with AsyncClient(
        transport=ASGITransport(app=test_app), base_url='http://testserver'
    ) as client:
        yield client, session_maker, test_app

    await engine.dispose()


class TestPddRoutesPermissionsAndSession:
    """API authorization, ledger ops, external CDP binding, and PDD run handoff."""

    async def test_pdd_catalog_and_authorized_ledger_routes(
        self, pdd_api_client
    ):
        client, sessions, _ = pdd_api_client
        async with sessions() as db:
            db.add_all([
                Store(
                    id='store-pdd',
                    name='acme 拼多多店',
                    platforms='["pdd"]',
                    platform_countries='{"pdd": ["CN"]}',
                ),
                Store(
                    id='store-tb',
                    name='acme 淘宝店',
                    platforms='["taobao"]',
                    platform_countries='{"taobao": ["CN"]}',
                ),
                Store(
                    id='store-amz',
                    name='acme Amazon',
                    platforms='["amazon"]',
                    platform_countries='{"amazon": ["US"]}',
                ),
            ])
            await db.commit()

        cat = await client.get('/api/collect/catalog?platform=pdd&limit=10')
        assert cat.status_code == 200
        cbody = cat.json()
        assert cbody['platform'] == 'pdd'
        assert cbody['total'] == 131
        assert len(cbody['domains']) == 5
        assert any(
            s['status'] == 'missing_upstream_recipe' for s in cbody['sources']
        )

        # Unsupported platform remains rejected.
        assert (
            await client.get('/api/collect/catalog?platform=amazon')
        ).status_code == 400

        # Cross-platform store access is rejected with 403.
        assert (
            await client.get(
                '/api/collect/coverage',
                params={'store_id': 'store-tb', 'platform': 'pdd'},
            )
        ).status_code == 403
        assert (
            await client.get(
                '/api/collect/coverage', params={'store_id': 'store-amz'}
            )
        ).status_code == 403
        assert (
            await client.post(
                '/api/collect/recipes/run',
                json={'recipe_id': 'pdd_shop_overview', 'store_id': 'store-tb'},
            )
        ).status_code == 403

        # Authorized PDD store coverage + official manual import + export.
        cov = await client.get(
            '/api/collect/coverage', params={'store_id': 'store-pdd'}
        )
        assert cov.status_code == 200
        assert cov.json()['platform'] == 'pdd'

        imp = await client.post(
            '/api/collect/coverage/import',
            json={
                'store_id': 'store-pdd',
                'platform': 'pdd',
                'domain': '运营推广',
                'items': [
                    {
                        'metricId': 'pdd_ads_product_daily__总花费(元)',
                        'bizDate': '2026-11-01',
                        'value': 120.5,
                    }
                ],
                'coverage_start': '2026-11-01',
                'coverage_end': '2026-11-01',
                'by': 'manual-official-export',
            },
        )
        assert imp.status_code == 200
        assert imp.json()['imported'] == 1
        assert imp.json()['coverageRecorded'] is True

        csv_exp = await client.get(
            '/api/collect/catalog/export',
            params={'platform': 'pdd', 'format': 'csv'},
        )
        assert csv_exp.status_code == 200
        assert 'pdd_shop_overview__实时经营' in csv_exp.content.decode(
            'utf-8-sig'
        )

    async def test_pdd_external_cdp_probe_and_bind_supported(
        self, pdd_api_client
    ):
        client, sessions, test_app = pdd_api_client
        async with sessions() as db:
            db.add(
                Store(
                    id='store-pdd-ext',
                    name='acme PDD External',
                    platforms='["pdd"]',
                    platform_countries='{"pdd": ["CN"]}',
                )
            )
            await db.commit()

        mgr = BrowserManager()

        class _FakeHttp:
            async def get(self, url: str):
                if url.endswith('/json/version'):
                    return SimpleNamespace(
                        status_code=200,
                        json=lambda: {
                            'Browser': 'Chrome/136.0',
                            'Protocol-Version': '1.3',
                            'webSocketDebuggerUrl': (
                                'ws://127.0.0.1:9233/devtools/browser/pdd1'
                            ),
                        },
                    )
                return SimpleNamespace(
                    status_code=200,
                    json=lambda: [
                        {
                            'type': 'page',
                            'title': '拼多多商家后台',
                            'url': 'https://mms.pinduoduo.com/home/',
                        }
                    ],
                )

        test_app.dependency_overrides[ext_router.get_external_browser_manager] = (
            lambda: mgr
        )
        test_app.dependency_overrides[ext_router.get_external_cdp_client] = (
            lambda: _FakeHttp()
        )
        test_app.dependency_overrides[ext_router.get_ownership_inspector] = (
            lambda: (
                lambda _p, _d=None: external_cdp.PortOwnershipInfo(
                    ownership='other'
                )
            )
        )
        try:
            probe = await client.post(
                '/api/stores/store-pdd-ext/external-browser/probe',
                json={'cdp_port': 9233},
            )
            assert probe.status_code == 200, probe.text
            pbody = probe.json()
            assert pbody['status'] == 'ready'
            assert pbody['has_qianniu_page'] is True

            bind = await client.put(
                '/api/stores/store-pdd-ext/external-browser',
                json={'cdp_port': 9233},
            )
            assert bind.status_code == 200, bind.text
            assert mgr.get_cdp_port('store-pdd-ext') == 9233
        finally:
            test_app.dependency_overrides.clear()

    async def test_pdd_recipe_run_auto_starts_managed_session_and_hands_off_login_and_protected_glyphs(
        self, pdd_api_client, monkeypatch
    ):
        client, sessions, _ = pdd_api_client
        async with sessions() as db:
            db.add(
                Store(
                    id='store-pdd-mgd',
                    name='acme PDD Managed',
                    platforms='["pdd"]',
                    platform_countries='{"pdd": ["CN"]}',
                )
            )
            await db.commit()

        started: list[str] = []
        active_ports: dict[str, int] = {}

        async def _fake_start_session(store, _db):
            started.append(store.id)
            active_ports[store.id] = 9344
            return BrowserSessionInfo(cdp_port=9344, pid=999)

        monkeypatch.setattr(
            collect_router_mod.browser_manager,
            'refresh_external_session',
            AsyncMock(return_value=False),
        )
        monkeypatch.setattr(
            collect_router_mod.browser_manager,
            'get_external_session',
            lambda _sid: None,
        )
        monkeypatch.setattr(
            collect_router_mod.browser_manager,
            'get_cdp_port',
            lambda sid: active_ports.get(sid),
        )
        monkeypatch.setattr(
            collect_router_mod.browser_manager,
            'start_session',
            _fake_start_session,
        )

        # Case 1: Login redirect / missing PASS_ID cookie triggers LOGIN_REQUIRED takeover.
        class _LoginPage:
            url = 'https://mms.pinduoduo.com/login/?redirectUrl=https%3A%2F%2Fmms.pinduoduo.com%2F'
            bring_to_front = AsyncMock()
            close = AsyncMock()

            async def evaluate(self, _expr):
                return {
                    'href': self.url,
                    'has_login_form': True,
                    'has_login_text': True,
                }

        class _LoginDriver:
            def __init__(self, page):
                self.page = page

            async def open_page(self, _url):
                return None

            async def get_cookies(self):
                return []

            async def close(self):
                await self.page.close()

        login_page = _LoginPage()
        monkeypatch.setattr(
            collect_router_mod.CdpSucaiDriver,
            'connect',
            AsyncMock(return_value=_LoginDriver(login_page)),
        )

        res_login = await client.post(
            '/api/collect/recipes/run',
            json={
                'recipe_id': 'pdd_shop_overview',
                'store_id': 'store-pdd-mgd',
                'human_takeover': True,
            },
        )
        assert res_login.status_code == 200, res_login.text
        assert started == ['store-pdd-mgd']
        lbody = res_login.json()
        assert lbody['ok'] is False
        assert lbody['code'] == 'LOGIN_REQUIRED'
        assert lbody['human_required'] is True
        assert lbody['access_status'] == 'login_required'
        assert lbody['takeover_id']

        login_page.url = 'https://mms.pinduoduo.com/antispider/'
        challenge = await client.post(
            '/api/collect/recipes/run',
            json={
                'recipe_id': 'pdd_shop_overview',
                'store_id': 'store-pdd-mgd',
                'human_takeover': True,
            },
        )
        assert challenge.status_code == 200, challenge.text
        block = challenge.json()
        assert block['code'] == 'VERIFICATION_REQUIRED'
        assert block['access_status'] == 'verification_required'
        assert block['takeover_id']

        # Case 2: Authorized PDD session hits unresolved protected glyphs -> protected_data takeover.
        class _ProtectedPage:
            url = 'https://mms.pinduoduo.com/home/'
            bring_to_front = AsyncMock()
            close = AsyncMock()

            async def evaluate(self, _expr):
                return {
                    'href': self.url,
                    'seller': True,
                    'login': False,
                    'verification': False,
                    'denied': False,
                }

            async def send(self, method, params):
                if method == 'Page.navigate':
                    return {'frameId': 'pdd-1'}
                expr = str(params.get('expression') or '')
                if expr == 'location.href':
                    return {'result': {'value': self.url}}
                if 'FAMILY_FALLBACK' in expr:
                    pytest.fail('PDD report runtime must hand off protected glyphs')
                if 'innerText' in expr or 'textContent' in expr:
                    return {
                        'result': {
                            'value': {'found': True, 'text': '成交金额 \ue001\ue002'}
                        }
                    }
                return {'result': {'value': {'found': False, 'visible': False}}}

        class _ProtectedDriver:
            def __init__(self, page):
                self.page = page

            async def open_page(self, _url):
                return None

            async def get_cookies(self):
                pytest.fail('PDD preflight must check the page without reading cookies')

            async def send(self, method, params):
                return await self.page.send(method, params)

            async def close(self):
                await self.page.close()

        monkeypatch.setattr(
            collect_router_mod.CdpSucaiDriver,
            'connect',
            AsyncMock(return_value=_ProtectedDriver(_ProtectedPage())),
        )
        res_prot = await client.post(
            '/api/collect/recipes/run',
            json={
                'recipe_id': 'pdd_shop_overview',
                'store_id': 'store-pdd-mgd',
                'human_takeover': True,
            },
        )
        assert res_prot.status_code == 200, res_prot.text
        pbody = res_prot.json()
        assert pbody['ok'] is False
        assert pbody['code'] == 'PDD_FONT_DECRYPT_FAILED'
        assert pbody['human_required'] is True
        assert pbody['access_status'] == 'protected_data'
        assert pbody['artifact_status'] == {'ok': False, 'reason': 'protected_data'}
        assert pbody['outputs']['home_text'] == '成交金额 \ue001\ue002'
        assert pbody['takeover_id']
