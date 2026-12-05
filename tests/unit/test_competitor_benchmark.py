"""TDD tests for domestic operating benchmark analysis & competitor router routes."""

from __future__ import annotations

import base64
import csv
import io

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
from app.auth import create_token
from app.competitor import (
    BENCHMARK_PLATFORMS,
    BenchmarkStore,
    BenchmarkValidationError,
    benchmark_catalog,
    benchmark_routes as br,
    build_sample_csv,
    compute_benchmark_metrics,
    inspect_csv_payload,
    parse_csv_import,
)
from app.database import get_db
from app.main import app as real_app
from app.models.app_settings import AppSettings
from app.models.base import Base
from app.models.store import Store
from app.models.user import User
from app.routers import competitor as rc

pytestmark = pytest.mark.unit


class TestBenchmarkCatalogHonesty:
    def test_taobao_and_tmall_expose_exact_78_items_and_61_plus_17_split(self):
        for plat in ('taobao', 'tmall'):
            cat = benchmark_catalog(plat)
            assert cat['platform'] == plat
            assert cat['has_catalog'] is True
            assert cat['catalog_count'] == 78
            assert cat['overview_count'] == 61
            assert cat['traffic_count'] == 17
            assert cat['auto_peer_available'] is False
            assert len(cat['items']) == 78
            assert any(
                it['source_status'] == 'missing_upstream_recipe'
                for it in cat['items']
            )
            assert any(
                '仅采集本店' in note or '不自动产出同行' in note
                for note in cat['notes']
            )

    def test_pdd_honestly_has_zero_catalog_items_and_custom_only(self):
        cat = benchmark_catalog('pdd')
        assert cat['platform'] == 'pdd'
        assert cat['has_catalog'] is False
        assert cat['catalog_count'] == 0
        assert cat['overview_count'] == 0
        assert cat['traffic_count'] == 0
        assert cat['custom_columns_only'] is True
        assert cat['items'] == []
        assert any('不含' in note and '78' in note for note in cat['notes'])

    def test_unsupported_platform_rejected(self):
        assert BENCHMARK_PLATFORMS == ('taobao', 'tmall', 'pdd')
        with pytest.raises(BenchmarkValidationError):
            benchmark_catalog('amazon')


class TestBenchmarkMathAndEdgeCases:
    def test_comparable_zero_denominator_and_missing_values(self):
        normal = compute_benchmark_metrics(120.0, 100.0)
        assert normal['abs_diff'] == pytest.approx(20.0)
        assert normal['pct_diff'] == pytest.approx(20.0)
        assert normal['status'] == 'comparable'

        neg_peer = compute_benchmark_metrics(-5.0, -10.0)
        assert neg_peer['abs_diff'] == pytest.approx(5.0)
        assert neg_peer['pct_diff'] == pytest.approx(50.0)
        assert neg_peer['status'] == 'comparable'

        zero_den = compute_benchmark_metrics(50.0, 0.0)
        assert zero_den['abs_diff'] == pytest.approx(50.0)
        assert zero_den['pct_diff'] is None
        assert zero_den['status'] == 'zero_denominator'

        miss_own = compute_benchmark_metrics(None, 80.0)
        assert miss_own['abs_diff'] is None
        assert miss_own['pct_diff'] is None
        assert miss_own['status'] == 'missing_own'

        miss_peer = compute_benchmark_metrics(80.0, None)
        assert miss_peer['abs_diff'] is None
        assert miss_peer['pct_diff'] is None
        assert miss_peer['status'] == 'missing_peer'

        miss_both = compute_benchmark_metrics(None, None)
        assert miss_both['status'] == 'missing_both'


class TestCsvInspectionAndParsing:
    def test_inspect_gb18030_and_suggest_long_mapping(self):
        raw_csv = (
            '统计日期,指标名称,指标ID,本店值,同行均值,同行来源,单位\n'
            '2026-12-01,店铺支付金额（本店与同行对标）,tb_store_概览_支付金额,1200.5,1000,peer_avg,元\n'
            '2026-12-01,店铺支付转化率（本店与同行对标）,tb_store_概览_支付转化率,3.5%,0%,peer_avg,%\n'
        ).encode('gb18030')
        inspected = inspect_csv_payload(csv_bytes=raw_csv, platform='taobao')
        assert inspected['encoding'] == 'gb18030'
        assert inspected['delimiter'] == ','
        assert inspected['row_count'] == 2
        sug = inspected['suggested_mapping']
        assert sug['layout'] == 'long'
        assert sug['date_column'] == '统计日期'
        assert sug['metric_column'] == '指标名称'
        assert sug['own_value_column'] == '本店值'
        assert sug['peer_value_column'] == '同行均值'

    def test_reject_own_column_equals_peer_column(self):
        csv_text = '日期,指标,本店值\n2026-12-01,店铺支付金额,100\n'
        with pytest.raises(BenchmarkValidationError, match='不能是同一列'):
            parse_csv_import(
                csv_text=csv_text,
                platform='taobao',
                layout='long',
                column_mapping={
                    'date_column': '日期',
                    'metric_column': '指标',
                    'own_value_column': '本店值',
                    'peer_value_column': '本店值',
                },
            )

    def test_reject_taobao_catalog_metric_id_on_pdd(self):
        csv_text = (
            '日期,指标名称,指标ID,本店值,同行均值,单位\n'
            '2026-12-01,支付金额,tb_store_概览_支付金额,500,400,元\n'
        )
        parsed = parse_csv_import(
            csv_text=csv_text,
            platform='pdd',
            layout='long',
            column_mapping={
                'date_column': '日期',
                'metric_column': '指标名称',
                'metric_id_column': '指标ID',
                'own_value_column': '本店值',
                'peer_value_column': '同行均值',
                'unit_column': '单位',
            },
        )
        assert len(parsed['rows']) == 0
        assert len(parsed['rejected']) == 1
        assert '拼多多' in parsed['rejected'][0]['reason']

    def test_wide_table_import_pairs_and_missing_zero(self):
        csv_text = (
            '日期,店铺支付金额_本店,店铺支付金额_同行均值,店铺支付转化率_本店,店铺支付转化率_同行优秀值\n'
            '2026-12-01,1500,1200,3.2%,4.0%\n'
            '2026-12-02,0,0,-,2.5%\n'
        )
        parsed = parse_csv_import(
            csv_text=csv_text,
            platform='pdd',
            layout='wide',
            column_mapping={
                'date_column': '日期',
                'pairs': [
                    {
                        'metric_name': '店铺支付金额',
                        'own_column': '店铺支付金额_本店',
                        'peer_column': '店铺支付金额_同行均值',
                        'peer_source': 'peer_avg',
                        'unit': '元',
                    },
                    {
                        'metric_name': '店铺支付转化率',
                        'own_column': '店铺支付转化率_本店',
                        'peer_column': '店铺支付转化率_同行优秀值',
                        'peer_source': 'peer_excellent',
                        'unit': '%',
                    },
                ],
            },
        )
        assert len(parsed['rejected']) == 0
        assert len(parsed['rows']) == 4
        by_key = {(r['biz_date'], r['metric_name']): r for r in parsed['rows']}
        amt = by_key[('2026-12-01', '店铺支付金额')]
        assert amt['abs_diff'] == pytest.approx(300.0)
        assert amt['pct_diff'] == pytest.approx(25.0)
        assert amt['peer_source'] == 'peer_avg'
        assert amt['catalog_matched'] is False

        rate_missing = by_key[('2026-12-02', '店铺支付转化率')]
        assert rate_missing['own_value'] is None
        assert rate_missing['peer_value'] == pytest.approx(2.5)
        assert rate_missing['status'] == 'missing_own'

        amt_zero = by_key[('2026-12-02', '店铺支付金额')]
        assert amt_zero['status'] == 'zero_denominator'
        assert amt_zero['abs_diff'] == pytest.approx(0.0)
        assert amt_zero['pct_diff'] is None

    def test_sample_csv_roundtrip_all_platforms_and_layouts(self):
        for plat in ('taobao', 'tmall', 'pdd'):
            for layout in ('long', 'wide'):
                blob = build_sample_csv(plat, layout=layout)
                inspected = inspect_csv_payload(csv_bytes=blob, platform=plat)
                assert inspected['row_count'] >= 3
                parsed = parse_csv_import(
                    csv_bytes=blob,
                    platform=plat,
                    layout=layout,
                    column_mapping=inspected['suggested_mapping'],
                )
                assert parsed['rejected'] == []
                statuses = {r['status'] for r in parsed['rows']}
                assert 'comparable' in statuses
                assert 'zero_denominator' in statuses
                assert statuses & {'missing_own', 'missing_peer', 'missing_both'}


class TestBenchmarkStoreDedupeAndReimport:
    def test_reimport_skip_conflict_and_overwrite(self, tmp_path):
        store = BenchmarkStore(tmp_path)
        csv_v1 = (
            '日期,指标,本店值,同行基准值,同行来源,单位\n'
            '2026-12-01,店铺支付金额,1200,1000,peer_avg,元\n'
            '2026-12-01,店铺支付金额,1200,1000,peer_avg,元\n'
            '2026-12-01,店铺客单价,150,200,peer_excellent,元\n'
        )
        mapping = {
            'date_column': '日期',
            'metric_column': '指标',
            'own_value_column': '本店值',
            'peer_value_column': '同行基准值',
            'peer_source_column': '同行来源',
            'unit_column': '单位',
        }
        p1 = parse_csv_import(
            csv_text=csv_v1, platform='taobao', layout='long', column_mapping=mapping
        )
        res1 = store.import_parsed(
            store_id='store-tb',
            platform='taobao',
            parsed=p1,
            on_duplicate='skip',
            imported_by='u-admin',
            source_name='sample.csv',
        )
        assert res1['imported'] == 2
        assert res1['unchanged_duplicates'] == 1
        assert res1['reimport_detected'] is False

        # Re-importing exact same file detects reimport and adds nothing
        res_same = store.import_parsed(
            store_id='store-tb',
            platform='taobao',
            parsed=p1,
            on_duplicate='skip',
            imported_by='u-admin',
            source_name='sample.csv',
        )
        assert res_same['reimport_detected'] is True
        assert res_same['imported'] == 0
        assert res_same['unchanged_duplicates'] == 3

        # Re-importing changed value with skip reports conflict and keeps old
        csv_v2 = (
            '日期,指标,本店值,同行基准值,同行来源,单位\n'
            '2026-12-01,店铺支付金额,1300,1000,peer_avg,元\n'
        )
        p2 = parse_csv_import(
            csv_text=csv_v2, platform='taobao', layout='long', column_mapping=mapping
        )
        res_skip = store.import_parsed(
            store_id='store-tb',
            platform='taobao',
            parsed=p2,
            on_duplicate='skip',
            imported_by='u-admin',
            source_name='sample_v2.csv',
        )
        assert res_skip['imported'] == 0
        assert len(res_skip['conflicts']) == 1
        assert store.query(store_id='store-tb', platform='taobao')['records'][0]['own_value'] in (150.0, 1200.0)

        # Overwrite updates existing record cleanly
        res_over = store.import_parsed(
            store_id='store-tb',
            platform='taobao',
            parsed=p2,
            on_duplicate='overwrite',
            imported_by='u-admin',
            source_name='sample_v2.csv',
        )
        assert res_over['updated'] == 1
        rows = store.query(store_id='store-tb', platform='taobao', q='支付金额')['records']
        assert len(rows) == 1
        assert rows[0]['own_value'] == pytest.approx(1300.0)
        assert rows[0]['abs_diff'] == pytest.approx(300.0)


@pytest_asyncio.fixture
async def bench_env(tmp_path, monkeypatch):
    engine = create_async_engine('sqlite+aiosqlite:///:memory:')
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async with maker() as db:
        db.add_all([
            AppSettings(key='auth_required', value='true'),
            User(
                id='u-admin', username='admin', email='admin@example.com',
                password_hash='x', role='admin', is_active=True,
            ),
            User(
                id='u-member', username='member', email='member@example.com',
                password_hash='x', role='member', is_active=True,
            ),
            User(
                id='u-bot', username='ai_bot', email='bot@example.com',
                password_hash='x', role='ai_bot', is_active=True,
            ),
            Store(id='store-tb', name='淘宝店铺', platforms='["taobao"]'),
            Store(id='store-pdd', name='拼多多店铺', platforms='["pdd"]'),
            Store(id='store-amz', name='亚马逊店铺', platforms='["amazon"]'),
        ])
        await db.commit()

    bstore = BenchmarkStore(tmp_path)
    monkeypatch.setattr(br, '_benchmark_store', bstore)

    test_app = FastAPI()
    test_app.include_router(rc.competitor_router)

    async def _db_override():
        session = maker()
        try:
            yield session
        finally:
            await session.close()

    test_app.dependency_overrides[get_db] = _db_override
    test_app.dependency_overrides[br.get_benchmark_store] = lambda: bstore
    transport = ASGITransport(app=test_app)
    async with AsyncClient(transport=transport, base_url='http://testserver') as ac:
        yield ac, bstore

    await engine.dispose()


def _auth_header(user_id: str, role: str) -> dict[str, str]:
    token = create_token(user_id, role)
    return {'Authorization': f'Bearer {token}'}


class TestBenchmarkRouterAndPermissions:
    async def test_requires_auth_when_auth_enabled(self, bench_env):
        ac, _ = bench_env
        res = await ac.get('/api/competitor/benchmark/catalog', params={'platform': 'taobao'})
        assert res.status_code == 401

    async def test_cross_platform_and_overseas_store_authorization_enforced(self, bench_env):
        ac, _ = bench_env
        hdr = _auth_header('u-member', 'member')

        # Unknown store -> 404
        r404 = await ac.get(
            '/api/competitor/benchmark/records',
            params={'store_id': 'store-missing'},
            headers=hdr,
        )
        assert r404.status_code == 404

        # PDD store asking for Taobao catalog/records -> 403
        r_cross = await ac.get(
            '/api/competitor/benchmark/records',
            params={'store_id': 'store-pdd', 'platform': 'taobao'},
            headers=hdr,
        )
        assert r_cross.status_code == 403
        assert '未授权' in r_cross.json()['detail']

        # Overseas store -> 403
        r_amz = await ac.get(
            '/api/competitor/benchmark/records',
            params={'store_id': 'store-amz'},
            headers=hdr,
        )
        assert r_amz.status_code == 403

        # PDD store reading its own catalog check via store_id+platform='taobao' -> 403
        r_cat = await ac.get(
            '/api/competitor/benchmark/catalog',
            params={'store_id': 'store-pdd', 'platform': 'taobao'},
            headers=hdr,
        )
        assert r_cat.status_code == 403

    async def test_end_to_end_sample_csv_import_query_export_and_write_permission(self, bench_env):
        ac, _ = bench_env
        member_hdr = _auth_header('u-member', 'member')
        bot_hdr = _auth_header('u-bot', 'ai_bot')

        # 1. Fetch Taobao 78-item catalog & PDD 0-item catalog
        tb_cat = await ac.get(
            '/api/competitor/benchmark/catalog',
            params={'store_id': 'store-tb', 'platform': 'taobao'},
            headers=member_hdr,
        )
        assert tb_cat.status_code == 200
        assert tb_cat.json()['catalog_count'] == 78

        pdd_cat = await ac.get(
            '/api/competitor/benchmark/catalog',
            params={'store_id': 'store-pdd', 'platform': 'pdd'},
            headers=member_hdr,
        )
        assert pdd_cat.status_code == 200
        assert pdd_cat.json()['catalog_count'] == 0
        assert pdd_cat.json()['custom_columns_only'] is True

        # 2. Download sample CSV for PDD and inspect it
        sample_resp = await ac.get(
            '/api/competitor/benchmark/sample-csv',
            params={'platform': 'pdd', 'layout': 'wide'},
            headers=member_hdr,
        )
        assert sample_resp.status_code == 200
        b64 = base64.b64encode(sample_resp.content).decode('ascii')

        inspected = await ac.post(
            '/api/competitor/benchmark/inspect-csv',
            json={'csv_base64': b64, 'platform': 'pdd'},
            headers=member_hdr,
        )
        assert inspected.status_code == 200
        mapping = inspected.json()['suggested_mapping']
        assert mapping['layout'] == 'wide'

        # 3. Import for PDD store
        imported = await ac.post(
            '/api/competitor/benchmark/import',
            json={
                'store_id': 'store-pdd',
                'platform': 'pdd',
                'layout': 'wide',
                'csv_base64': b64,
                'column_mapping': mapping,
                'on_duplicate': 'skip',
                'source_name': 'pdd_sample.csv',
            },
            headers=member_hdr,
        )
        assert imported.status_code == 200
        imp_body = imported.json()
        assert imp_body['imported'] >= 4
        assert imp_body['rejected'] == []

        # 4. Query records & verify summary counts
        recs = await ac.get(
            '/api/competitor/benchmark/records',
            params={'store_id': 'store-pdd', 'platform': 'pdd'},
            headers=member_hdr,
        )
        assert recs.status_code == 200
        body = recs.json()
        assert body['platform'] == 'pdd'
        assert body['summary']['zero_denominator_count'] >= 1
        assert body['summary']['missing_own_count'] + body['summary']['missing_peer_count'] >= 1

        # 5. Export CSV & verify formula-safe output
        exported = await ac.get(
            '/api/competitor/benchmark/export',
            params={'store_id': 'store-pdd', 'platform': 'pdd', 'encoding': 'utf-8-sig'},
            headers=member_hdr,
        )
        assert exported.status_code == 200
        text = exported.content.decode('utf-8-sig')
        rows = list(csv.reader(io.StringIO(text)))
        assert '绝对差异' in rows[0]
        assert '百分比差异(%)' in rows[0]

        denied = await ac.post(
            '/api/competitor/benchmark/import',
            json={'store_id': 'store-pdd', 'platform': 'pdd', 'layout': 'rows'},
            headers=bot_hdr,
        )
        assert denied.status_code == 403

    async def test_formula_injection_is_neutralized_in_csv_export(self, bench_env):
        ac, _ = bench_env
        hdr = _auth_header('u-admin', 'admin')
        imported = await ac.post(
            '/api/competitor/benchmark/import',
            json={
                'store_id': 'store-pdd',
                'platform': 'pdd',
                'layout': 'rows',
                'rows': [{
                    'biz_date': '2026-12-01',
                    'metric_name': '=CMD|calc',
                    'own_value': 10,
                    'peer_value': 5,
                    'peer_source': 'peer_avg',
                    'unit': '元',
                }],
            },
            headers=hdr,
        )
        assert imported.status_code == 200
        exported = await ac.get(
            '/api/competitor/benchmark/export',
            params={'store_id': 'store-pdd', 'platform': 'pdd'},
            headers=hdr,
        )
        assert exported.status_code == 200
        text = exported.content.decode('utf-8-sig')
        assert "'=CMD|calc" in text

    def test_benchmark_routes_are_mounted_on_real_app(self):
        found: set[tuple[str, str]] = set()
        stack = list(real_app.routes)
        while stack:
            route = stack.pop()
            children = getattr(route, 'effective_candidates', None)
            if callable(children):
                stack.extend(children())
            elif getattr(route, 'path', None):
                for method in getattr(route, 'methods', set()):
                    found.add((method, route.path))
        for method, path in (
            ('GET', '/api/competitor/benchmark/catalog'),
            ('GET', '/api/competitor/benchmark/sample-csv'),
            ('POST', '/api/competitor/benchmark/inspect-csv'),
            ('POST', '/api/competitor/benchmark/import'),
            ('GET', '/api/competitor/benchmark/records'),
            ('GET', '/api/competitor/benchmark/export'),
        ):
            assert (method, path) in found, (method, path)
