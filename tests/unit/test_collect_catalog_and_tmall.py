"""Unit tests for the Taobao/Tmall catalog contract, Tmall recipes, and ledger.

All identifiers are synthetic (``acme``, ``100000000001``) and the ledger runs
in ``tmp_path``; nothing here touches a real store or the network.
"""

from __future__ import annotations

import json
from pathlib import Path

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
from app.database import get_db
from app.models.base import Base
from app.models.store import Store
from app.models.user import User
from app.routers.collect import collect_router
from app.taobao_collect import catalog, compiler, ledger, selection
from app.taobao_collect.models import RPA_CODES, RpaError

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[2]
_RECIPES_TMALL = (
    _ROOT / 'app' / 'skills_v2' / 'qianniu-collect' / 'recipes' / 'tmall'
)

_TMALL_VERIFIED = {'tmall_shop_overview'}
_TMALL_UNVERIFIED = {
    'tmall_inventory_product',
    'tmall_product_image_detail',
    'tmall_product_lost_to_competitor',
    'tmall_product_overall_metrics',
    'tmall_product_refund_by_sku',
    'tmall_product_refund_completed',
    'tmall_product_refund_overall',
    'tmall_product_refund_reason',
    'tmall_product_roi',
    'tmall_product_sku_metrics',
    'tmall_product_traffic_by_audience',
    'tmall_product_traffic_source',
}


class TestTmallRecipeAssets:
    """The 13 ported Tmall recipes keep their upstream metadata verbatim."""

    TMALL_IDS = _TMALL_VERIFIED | _TMALL_UNVERIFIED

    def test_all_13_tmall_recipes_exist_with_upstream_status(self):
        files = sorted(_RECIPES_TMALL.glob('*.json'))
        assert len(files) == 13
        by_id = {m['id']: m for m in selection.list_recipes(platform='tmall')}
        assert set(by_id) == self.TMALL_IDS
        assert by_id['tmall_shop_overview']['verified'] is True
        for rid in _TMALL_UNVERIFIED:
            assert by_id[rid]['verified'] is False
        assert by_id['tmall_inventory_product']['needsParams'] is True
        assert by_id['tmall_product_overall_metrics']['needsParams'] is True
        assert by_id['tmall_shop_overview']['domains'] == ['经营总览']

    def test_inventory_recipe_declares_inventory_capabilities(self):
        loaded = selection.load_recipe('tmall_inventory_product')
        assert loaded is not None
        caps = loaded['raw']['collection']['capabilities']
        assert caps['before'] == ['inventory_context']
        assert caps['after'] == ['inventory_capture']

    def test_every_tmall_recipe_compiles_offline(self):
        for rid in sorted(self.TMALL_IDS):
            loaded = selection.load_recipe(rid)
            assert loaded is not None, rid
            params = (
                {'productIds': ['100000000001']}
                if loaded['meta'].get('needsParams')
                else None
            )
            if rid == 'tmall_inventory_product':
                params = {'scope': 'all'}
            compiled = compiler.compile_execution(
                loaded['raw'],
                start='2026-10-03',
                end='2026-11-01',
                params=params,
                run_id='run_tmall_01',
            )
            assert compiled['recipe_id'] == rid
            assert compiled['ops']
            assert compiled['catalog_contract']['platform'] == 'tmall'

    def test_recipe_stats_cover_both_platforms(self):
        assert selection.recipe_stats('taobao')['total'] == 16
        tmall = selection.recipe_stats('tmall')
        assert tmall['total'] == 13
        assert tmall['verified'] == 1
        assert tmall['needs_params'] == 12
        assert tmall['by_domain']['经营总览'] == {
            'total': 1,
            'verified': 1,
            'needs_params': 0,
            'runnable': 1,
        }


class TestCatalogContract:
    """Catalog counts and truthful statuses match the upstream inventory."""

    def test_platform_totals_and_source_status(self):
        info = catalog.catalog_info()
        assert info['ready'] is True
        assert info['total_metrics'] == 2006

        tb = info['platforms']['taobao']
        assert tb['metric_count'] == 933
        assert tb['assigned_metric_count'] == 861
        assert tb['unassigned_metric_count'] == 72
        assert tb['source_count'] == 30
        assert tb['verified_recipe_count'] == 13
        assert tb['source_status_counts'] == {
            'verified': 13,
            'unverified': 1,
            'missing_upstream_recipe': 15,
            'manual_only': 1,
        }

        tm = info['platforms']['tmall']
        assert tm['metric_count'] == 920
        assert tm['source_status_counts'] == {
            'verified': 1,
            'unverified': 12,
            'missing_upstream_recipe': 16,
            'manual_only': 1,
        }

    def test_missing_upstream_recipe_is_never_reported_as_verified(self):
        rows = {s['src_id']: s for s in catalog.catalog_sources('taobao')}
        assert rows['rpa_tb_shop_core_daily']['status'] == (
            'missing_upstream_recipe'
        )
        assert rows['rpa_tb_shop_core_daily']['recipe_exists'] is False
        assert rows['rpa_tb_shop_core_daily']['verified'] is False
        assert rows['rpa_tb_shop_overview']['status'] == 'verified'
        assert rows['taobao_product_product_monitoring']['status'] == (
            'manual_only'
        )
        # A local-only recipe (no upstream source) is still visible.
        assert rows['tb_shop_top_items']['origin'] == 'local_only'
        assert rows['tb_shop_top_items']['status'] == 'unverified'

    def test_only_five_domains_are_collectable(self):
        assert catalog.catalog_domain_ids('taobao') == (
            '经营总览',
            '流量转化',
            '运营推广',
            '商品供给',
            '服务履约',
        )
        with pytest.raises(RpaError) as exc:
            catalog.validate_collection_domain('taobao', '竞争洞察')
        assert exc.value.code == RPA_CODES['INVALID_DOMAIN']

        extra = {
            d['id']: d
            for d in catalog.catalog_domains('taobao', include_extra=True)
        }
        assert extra['竞争洞察']['allowed_for_collection'] is False
        assert extra['竞争洞察']['metric_count'] == 78

    def test_unassigned_metrics_stay_out_of_the_default_listing(self):
        page = catalog.catalog_metrics('taobao', limit=5)
        assert all(m['domain'] is not None for m in page['metrics'])
        wide = catalog.catalog_metrics(
            'taobao', include_unassigned=True, limit=1000
        )
        assert wide['total'] == 933

    def test_metric_lookup_reports_source_status(self):
        meta = catalog.catalog_metric('taobao', 'tb_store_日报_支付金额')
        assert meta is not None
        assert meta['domain'] == '经营总览'
        assert meta['source_status'] == 'missing_upstream_recipe'
        assert meta['recipe_id'] == 'tb_shop_core_daily'
        assert catalog.catalog_metric('taobao', 'acme_not_a_metric') is None
        assert catalog.catalog_metric('jd', 'tb_store_日报_支付金额') is None

    def test_recipe_contract_links_recipe_to_catalog_source(self):
        contract = catalog.recipe_catalog_contract(
            'tb_product_roi', platform='taobao', domains=['商品供给']
        )
        assert contract['catalog_source'] == 'rpa_tb_product_roi'
        assert contract['catalog_metric_count'] == 111
        assert contract['calibration_status'] == 'verified'
        assert contract['domains_valid'] is True

        missing = catalog.recipe_catalog_contract(
            'tb_shop_top_items', platform='taobao', domains=['商品供给']
        )
        assert missing['catalog_source'] is None
        assert missing['calibration_status'] == 'unverified'

        bad = catalog.recipe_catalog_contract(
            'acme_bad', platform='taobao', domains=['竞争洞察']
        )
        assert bad['domains_valid'] is False
        assert bad['invalid_domains'] == ['竞争洞察']

    def test_compile_rejects_disallowed_recipe_domain(self):
        dsl = {
            'id': 'acme_bad_domain',
            'platform': 'taobao',
            'domains': ['竞争洞察'],
            'template': {
                'steps': [
                    {
                        'id': 'acme:goto',
                        'action': 'goto',
                        'url': 'https://example.com/',
                    }
                ]
            },
        }
        with pytest.raises(RpaError) as exc:
            compiler.compile_execution(dsl)
        assert exc.value.code == RPA_CODES['INVALID_DOMAIN']

    def test_validate_metric_records_flags_unknown_and_mismatched(self):
        bad = catalog.validate_metric_records(
            'taobao',
            '经营总览',
            [
                {
                    'metricId': 'acme_unknown',
                    'bizDate': '2026-11-01',
                    'value': 1,
                },
                {
                    'metricId': 'tb_store_日报_支付金额',
                    'bizDate': '2026-11-01',
                    'value': 1,
                },
            ],
        )
        assert bad['ok'] is False
        assert bad['unknown_metric_ids'] == ['acme_unknown']
        assert bad['domain_mismatches'] == []

        mismatched = catalog.validate_metric_records(
            'taobao',
            '服务履约',
            [
                {
                    'metricId': 'tb_store_日报_支付金额',
                    'bizDate': '2026-11-01',
                    'value': 1,
                }
            ],
        )
        assert mismatched['ok'] is False
        assert mismatched['domain_mismatches'][0]['metric_id'] == (
            'tb_store_日报_支付金额'
        )

        ok = catalog.validate_metric_records(
            'taobao',
            '经营总览',
            [
                {
                    'metricId': 'tb_store_日报_支付金额',
                    'bizDate': '2026-11-01',
                    'value': 1,
                }
            ],
        )
        assert ok['ok'] is True
        assert ok['valid_count'] == 1
        assert any('缺配方' in w['message'] for w in ok['warnings'])

    def test_exports_are_bom_prefixed_and_gb18030(self):
        csv_bytes = catalog.export_catalog_csv_bytes(
            platform='taobao', domain='经营总览'
        )
        assert csv_bytes.startswith(b'\xef\xbb\xbf')
        assert 'tb_store_日报_支付金额' in csv_bytes.decode('utf-8-sig')

        gb = catalog.export_catalog_csv_bytes(
            platform='tmall', encoding='gb18030'
        )
        assert not gb.startswith(b'\xef\xbb\xbf')
        assert 'tm_order_买家实付金额' in gb.decode('gb18030')

        payload = json.loads(
            catalog.export_catalog_json_bytes(platform='tmall').decode('utf-8')
        )
        assert payload['info']['platforms']['tmall']['metric_count'] == 920

        with pytest.raises(ValueError, match='unsupported CSV encoding'):
            catalog.export_catalog_csv_bytes(encoding='latin-1')


class TestLedgerContract:
    """The store ledger enforces the catalog contract and deduplicates."""

    def _ledger(self, tmp_path) -> ledger.CoverageLedger:
        return ledger.CoverageLedger(
            tmp_path / 'store-acme', store_id='store-acme', platform='taobao'
        )

    def test_unknown_metric_id_is_rejected_with_a_code(self, tmp_path):
        store_ledger = self._ledger(tmp_path)
        res = store_ledger.import_records(
            '经营总览',
            [{'metricId': 'acme_unknown', 'bizDate': '2026-11-01', 'value': 1}],
        )
        assert res['ok'] is False
        assert res['code'] == RPA_CODES['CATALOG_VALIDATION_FAILED']
        assert res['rejected'][0]['code'] == RPA_CODES['UNKNOWN_METRIC_ID']
        assert not store_ledger.records_path.exists()

    def test_domain_mismatch_is_rejected(self, tmp_path):
        store_ledger = self._ledger(tmp_path)
        res = store_ledger.import_records(
            '服务履约',
            [
                {
                    'metricId': 'tb_store_日报_支付金额',
                    'bizDate': '2026-11-01',
                    'value': 1,
                }
            ],
        )
        assert res['ok'] is False
        assert '采集域' in res['rejected'][0]['reason']

    def test_valid_import_dedups_and_records_coverage(self, tmp_path):
        store_ledger = self._ledger(tmp_path)
        items = [
            {
                'metricId': 'tb_store_日报_支付金额',
                'bizDate': '2026-11-01',
                'value': 100.5,
            },
            {
                'metricId': 'tb_store_日报_支付买家数',
                'bizDate': '2026-11-01',
                'value': 20,
            },
        ]
        first = store_ledger.import_records(
            '经营总览',
            items,
            coverage_start='2026-11-01',
            coverage_end='2026-11-01',
        )
        assert first['ok'] is True
        assert first['imported'] == 2
        assert first['coverageRecorded'] is True
        assert first['warnings'], 'a missing upstream recipe must warn'

        second = store_ledger.import_records(
            '经营总览',
            items,
            coverage_start='2026-11-01',
            coverage_end='2026-11-01',
        )
        assert second['imported'] == 0
        assert second['duplicates'] == 2

        plan = store_ledger.plan_collection(
            '2026-11-01', '2026-11-03', domains=['经营总览']
        )
        assert plan['status'] == 'COLLECTION_REQUIRED'
        assert plan['awaitCollect'][0]['missingDays'] == 2
        assert plan['awaitCollect'][0]['metricCount'] == 28

        summary = store_ledger.summary()
        assert summary['total_records'] == 2
        assert summary['domains'][0]['record_count'] == 2
        # The newest batch is the dedup re-import; the first one added both.
        assert [b['imported'] for b in summary['recent_imports'][:2]] == [0, 2]

    def test_empty_result_requires_paired_coverage(self, tmp_path):
        store_ledger = self._ledger(tmp_path)
        with pytest.raises(ValueError, match='coverage_start'):
            store_ledger.import_records('经营总览', [])
        with pytest.raises(ValueError, match='together'):
            store_ledger.import_records(
                '经营总览', [], coverage_start='2026-11-01'
            )

        res = store_ledger.import_records(
            '经营总览',
            [],
            coverage_start='2026-11-01',
            coverage_end='2026-11-02',
        )
        assert res['imported'] == 0
        assert res['coverageRecorded'] is True
        assert not store_ledger.records_path.exists()
        assert (
            store_ledger.plan_collection(
                '2026-11-01', '2026-11-02', domains=['经营总览']
            )['status']
            == 'NO_COLLECTION_REQUIRED'
        )

    def test_csv_export_honours_encoding_and_layout(self, tmp_path):
        store_ledger = self._ledger(tmp_path)
        store_ledger.import_records(
            '经营总览',
            [
                {
                    'metricId': 'tb_store_日报_支付金额',
                    'bizDate': '2026-11-01',
                    'value': 100.5,
                }
            ],
            coverage_start='2026-11-01',
            coverage_end='2026-11-01',
        )
        blob, rows = store_ledger.export_csv_bytes(encoding='gb18030')
        assert rows == 1
        text = blob.decode('gb18030')
        assert '日期,平台,采集域,商品ID' in text
        assert '店铺支付金额' in text
        assert '2026-11-01,taobao,经营总览,,100.5' in text

        long_blob, long_rows = store_ledger.export_csv_bytes(
            encoding='utf-8-sig', layout='long'
        )
        assert long_rows == 1
        assert long_blob.startswith(b'\xef\xbb\xbf')

        with pytest.raises(ValueError, match='unsupported CSV encoding'):
            store_ledger.export_csv_bytes(encoding='latin-1')

    def test_ledger_cli_round_trip(self, tmp_path, capsys):
        store_dir = tmp_path / 'cli-store'
        rc = ledger.main([
            'import',
            '--store-id',
            'store-acme',
            '--store-dir',
            str(store_dir),
            '--empty',
            '--coverage-start',
            '2026-11-01',
            '--coverage-end',
            '2026-11-02',
        ])
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload['coverageRecorded'] is True

        assert (
            ledger.main([
                'summary',
                '--store-id',
                'store-acme',
                '--store-dir',
                str(store_dir),
            ])
            == 0
        )
        summary = json.loads(capsys.readouterr().out)
        assert summary['store_id'] == 'store-acme'
        assert summary['domains'][0]['covered_days'] == 2

        assert (
            ledger.main([
                'plan',
                '--store-id',
                'store-acme',
                '--store-dir',
                str(store_dir),
                '--start',
                '2026-11-01',
                '--end',
                '2026-11-02',
            ])
            == 0
        )
        plan = json.loads(capsys.readouterr().out)
        assert plan['status'] == 'NO_COLLECTION_REQUIRED'

        rc_bad = ledger.main([
            'plan',
            '--store-id',
            'store-acme',
            '--store-dir',
            str(store_dir),
            '--domain',
            '竞争洞察',
        ])
        assert rc_bad == 1
        assert (
            json.loads(capsys.readouterr().out)['code']
            == (RPA_CODES['INVALID_DOMAIN'])
        )


@pytest_asyncio.fixture
async def collect_catalog_client(tmp_path, monkeypatch):
    monkeypatch.setenv('QIANNIU_SYCM_LEDGER_DIR', str(tmp_path / 'ledger'))
    engine = create_async_engine('sqlite+aiosqlite:///:memory:')
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_maker = async_sessionmaker(
        engine, class_=AsyncSession, expire_on_commit=False
    )
    test_app = FastAPI()
    test_app.include_router(collect_router)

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
        yield client, session_maker

    await engine.dispose()


class TestCollectCatalogRoutes:
    """The catalog/coverage routes answer with truthful data and refusals."""

    async def test_catalog_browse_and_export(self, collect_catalog_client):
        client, _ = collect_catalog_client
        res = await client.get('/api/collect/catalog?platform=taobao&limit=5')
        assert res.status_code == 200
        body = res.json()
        assert body['platform'] == 'taobao'
        assert body['info']['platforms']['taobao']['metric_count'] == 933
        # 861 assigned metrics include the 78 竞争洞察 rows, which are not
        # collectable: 861 - 78 = 783.
        assert body['total'] == 783
        assert body['returned'] == 5
        assert len(body['domains']) == 5
        assert any(
            s['status'] == 'missing_upstream_recipe' for s in body['sources']
        )

        bad_domain = await client.get(
            '/api/collect/catalog', params={'domain': '竞争洞察'}
        )
        assert bad_domain.status_code == 400
        assert 'INVALID_DOMAIN' in bad_domain.json()['detail']

        bad_platform = await client.get(
            '/api/collect/catalog', params={'platform': 'jd'}
        )
        assert bad_platform.status_code == 400

        csv_res = await client.get(
            '/api/collect/catalog/export',
            params={'platform': 'taobao', 'format': 'csv'},
        )
        assert csv_res.status_code == 200
        assert csv_res.content.startswith(b'\xef\xbb\xbf')
        assert (
            'attachment; filename="collect-catalog-taobao.csv"'
            in (csv_res.headers['content-disposition'])
        )

        json_res = await client.get(
            '/api/collect/catalog/export',
            params={'platform': 'tmall', 'format': 'json'},
        )
        assert json_res.status_code == 200
        assert json_res.json()['platforms']['tmall']['total'] == 771

    async def test_validate_route_reports_unknown_metric(
        self, collect_catalog_client
    ):
        client, _ = collect_catalog_client
        res = await client.post(
            '/api/collect/catalog/validate',
            json={
                'platform': 'taobao',
                'domain': '经营总览',
                'items': [
                    {
                        'metricId': 'acme_unknown',
                        'bizDate': '2026-11-01',
                        'value': 1,
                    }
                ],
            },
        )
        assert res.status_code == 200
        body = res.json()
        assert body['ok'] is False
        assert body['unknown_metric_ids'] == ['acme_unknown']

        bad = await client.post(
            '/api/collect/catalog/validate',
            json={'platform': 'taobao', 'domain': '竞争洞察', 'items': []},
        )
        assert bad.status_code == 400

    async def test_recipes_route_is_catalog_enriched(
        self, collect_catalog_client
    ):
        client, _ = collect_catalog_client
        res = await client.get('/api/collect/recipes?platform=tmall')
        assert res.status_code == 200
        body = res.json()
        assert body['total'] == 13
        assert body['stats']['verified'] == 1
        overview = next(
            i for i in body['items'] if i['id'] == 'tmall_shop_overview'
        )
        assert overview['calibration_status'] == 'verified'
        assert overview['catalog_source'] == 'rpa_tm_shop_overview'

        all_platforms = await client.get('/api/collect/recipes')
        assert all_platforms.json()['total'] == 40
        assert (
            all_platforms.json()['stats_by_platform']['taobao']['total'] == 16
        )
        assert all_platforms.json()['stats_by_platform']['tmall']['total'] == 13
        assert all_platforms.json()['stats_by_platform']['pdd']['total'] == 11

    async def test_coverage_requires_an_authorized_store(
        self, collect_catalog_client
    ):
        client, session_maker = collect_catalog_client
        async with session_maker() as db:
            db.add_all([
                Store(
                    id='store-acme', name='acme 淘宝店', platforms='["taobao"]'
                ),
                Store(id='store-other', name='Other', platforms='["amazon"]'),
            ])
            await db.commit()

        missing = await client.get('/api/collect/coverage?store_id=acme-none')
        assert missing.status_code == 404

        denied = await client.get(
            '/api/collect/coverage', params={'store_id': 'store-other'}
        )
        assert denied.status_code == 403
        assert '未授权' in denied.json()['detail']

        wrong_platform = await client.get(
            '/api/collect/coverage',
            params={'store_id': 'store-acme', 'platform': 'tmall'},
        )
        assert wrong_platform.status_code == 403

        ok = await client.get(
            '/api/collect/coverage', params={'store_id': 'store-acme'}
        )
        assert ok.status_code == 200
        assert ok.json()['platform'] == 'taobao'
        assert ok.json()['total_records'] == 0

    async def test_coverage_plan_import_and_export(
        self, collect_catalog_client
    ):
        client, session_maker = collect_catalog_client
        async with session_maker() as db:
            db.add(
                Store(
                    id='store-acme', name='acme 淘宝店', platforms='["taobao"]'
                )
            )
            await db.commit()

        plan = await client.post(
            '/api/collect/coverage/plan',
            json={
                'store_id': 'store-acme',
                'platform': 'taobao',
                'start': '2026-11-01',
                'end': '2026-11-02',
                'domains': ['经营总览'],
            },
        )
        assert plan.status_code == 200
        assert plan.json()['status'] == 'COLLECTION_REQUIRED'

        imported = await client.post(
            '/api/collect/coverage/import',
            json={
                'store_id': 'store-acme',
                'domain': '经营总览',
                'items': [
                    {
                        'metricId': 'tb_store_日报_支付金额',
                        'bizDate': '2026-11-01',
                        'value': 10,
                    }
                ],
                'coverage_start': '2026-11-01',
                'coverage_end': '2026-11-02',
            },
        )
        assert imported.status_code == 200
        assert imported.json()['imported'] == 1
        assert imported.json()['coverageRecorded'] is True

        rejected = await client.post(
            '/api/collect/coverage/import',
            json={
                'store_id': 'store-acme',
                'domain': '经营总览',
                'items': [
                    {
                        'metricId': 'acme_unknown',
                        'bizDate': '2026-11-01',
                        'value': 1,
                    }
                ],
            },
        )
        assert rejected.status_code == 200
        assert rejected.json()['ok'] is False

        records = await client.get(
            '/api/collect/coverage/records',
            params={'store_id': 'store-acme', 'domain': '经营总览'},
        )
        assert records.status_code == 200
        assert records.json()['returned'] == 1

        invalid_domain = await client.get(
            '/api/collect/coverage/records',
            params={'store_id': 'store-acme', 'domain': '竞争洞察'},
        )
        assert invalid_domain.status_code == 400

        csv_res = await client.get(
            '/api/collect/coverage/export',
            params={'store_id': 'store-acme', 'encoding': 'gb18030'},
        )
        assert csv_res.status_code == 200
        assert '日期,平台,采集域' in csv_res.content.decode('gb18030')

        json_res = await client.get(
            '/api/collect/coverage/export',
            params={'store_id': 'store-acme', 'format': 'json'},
        )
        assert json_res.status_code == 200
        assert json_res.json()['summary']['total_records'] == 1

    async def test_recipe_run_refuses_a_store_on_another_platform(
        self, collect_catalog_client
    ):
        client, session_maker = collect_catalog_client
        async with session_maker() as db:
            db.add(Store(id='store-amz', name='Amz', platforms='["amazon"]'))
            await db.commit()

        res = await client.post(
            '/api/collect/recipes/run',
            json={'recipe_id': 'tmall_shop_overview', 'store_id': 'store-amz'},
        )
        assert res.status_code == 403
        assert '未授权 tmall' in res.json()['detail']

        dry = await client.post(
            '/api/collect/recipes/run',
            json={'recipe_id': 'tmall_shop_overview', 'dry_run': True},
        )
        assert dry.status_code == 200
        assert dry.json()['catalog_contract']['platform'] == 'tmall'
        assert dry.json()['catalog_contract']['catalog_source'] == (
            'rpa_tm_shop_overview'
        )
