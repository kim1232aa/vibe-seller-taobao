"""Offline API tests for the competitor router and JD/KS collect router."""

from __future__ import annotations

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
from app.collect_publish_repo import get_collected_item
from app.competitor.policy import ScanPolicy, ShopPacer
from app.competitor.service import CompetitorService
from app.competitor.store import SnapshotStore
from app.database import get_db
from app.models.base import Base
from app.models.user import User
from app.routers import competitor as rc
from app.taobao_collect import jd_capture, kuaishou_capture

pytestmark = pytest.mark.unit

ROWS = [{
    'item_id': '100000000001', 'title': 'acme widget-006',
    'price': '¥129.00', 'sold_text': '月销 200+',
    'image': '//img.alicdn.com/a.jpg',
    'url': 'https://item.taobao.com/item.htm?id=100000000001',
}]
JD_WARE = {
    'skuHeadVO': {'skuTitle': 'acme widget-006', 'skuId': '100000000001'},
    'price': {'p': '499.00', 'op': '769.00'},
    'itemShopInfo': {'shopId': 1, 'shopName': 'acme 旗舰店'},
    'mainImageVO': {'carouselArea': [{'imageUrl': 'jfs/t1/a.jpg'}]},
    'stockVO': {'stockStateName': '有货'},
}
KS_PAYLOAD = {
    'result': 1,
    'data': {'itemInfo': {
        'itemId': '16231231243212', 'title': 'acme 快手商品',
        'price': 9900, 'imageUrls': ['https://u1-203.ecukwai.com/a.jpg'],
    }},
}


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.now += seconds


class FakePage:
    def __init__(self, html='<html>所有宝贝</html>', rows=None, url=''):
        self.url = url or (
            'https://shop123456.taobao.com/search.htm'
            '?orderType=hotsell_desc&pageNo=1'
        )
        self._html = html
        self._rows = ROWS if rows is None else rows
        self.handlers: dict[str, list] = {}

    async def goto(self, url, **_kw):
        self.url = url

    async def content(self):
        return self._html

    async def evaluate(self, _expr):
        return self._rows

    def on(self, event, handler):
        self.handlers.setdefault(event, []).append(handler)

    def remove_listener(self, event, handler):
        self.handlers.get(event, []).remove(handler)

    def add_init_script(self, _js):
        return None

    def emit(self, response):
        for handler in self.handlers.get('response', []):
            handler(response)


class _FakeResponse:
    def __init__(self, url, payload):
        self.url = url
        self._payload = payload

    async def json(self):
        return self._payload


@pytest_asyncio.fixture
async def client(tmp_path, monkeypatch):
    engine = create_async_engine('sqlite+aiosqlite:///:memory:')
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    clock = _Clock()
    page = FakePage()

    async def opener(_store, _url):
        return page, None

    service = CompetitorService(
        store=SnapshotStore(tmp_path),
        pacer=ShopPacer(
            ScanPolicy(max_pages=2), clock=clock, sleep=clock.sleep
        ),
        opener=opener, settle_s=0, xhr_wait_s=0, sleep=clock.sleep,
    )
    monkeypatch.setattr(rc, '_service', service)

    test_app = FastAPI()
    test_app.include_router(rc.competitor_router)
    test_app.include_router(rc.cross_platform_collect_router)

    async def _db_override():
        session = maker()
        try:
            yield session
        finally:
            await session.close()

    async def _user_override():
        return User(
            id='u-admin', username='admin', email='admin@example.com',
            password_hash='x', role='admin',
        )

    test_app.dependency_overrides[get_db] = _db_override
    test_app.dependency_overrides[get_current_user] = _user_override
    transport = ASGITransport(app=test_app)
    async with AsyncClient(
        transport=transport, base_url='http://testserver'
    ) as ac:
        yield ac, service, page, maker

    await engine.dispose()


class TestCompetitorPolicyRoutes:
    async def test_get_policy_exposes_floors_and_notice(self, client):
        ac, _service, _page, _maker = client
        res = await ac.get('/api/competitor/policy')
        assert res.status_code == 200
        body = res.json()
        assert body['policy']['min_interval_floor_s'] == 30.0
        assert '频繁扫描同行可能触发风控' in body['risk_notice']
        assert body['env']['min_interval_s'] == 'COMPETITOR_SCAN_MIN_INTERVAL_S'

    async def test_put_policy_clamps_and_reports(self, client):
        ac, service, _page, _maker = client
        res = await ac.put(
            '/api/competitor/policy',
            json={'min_interval_s': 1, 'max_pages': 500},
        )
        assert res.status_code == 200
        body = res.json()
        assert body['policy']['min_interval_s'] == 30.0
        assert body['policy']['max_pages'] == 10
        assert len(body['notes']) == 2
        assert service.policy.max_pages == 10


class TestCompetitorShopRoutes:
    async def test_add_list_scan_and_diff(self, client):
        ac, service, _page, _maker = client
        res = await ac.post(
            '/api/competitor/shops', json={'input': '123456', 'label': 'acme'}
        )
        assert res.status_code == 200
        assert res.json()['shop']['key'] == 'shop-123456'
        assert res.json()['template_used'] is True

        listed = await ac.get('/api/competitor/shops')
        assert listed.json()['total'] == 1
        assert listed.json()['items'][0]['pacing']['paused'] is False

        scan = await ac.post('/api/competitor/shops/shop-123456/scan', json={})
        assert scan.status_code == 200
        body = scan.json()
        assert body['ok'] is True
        assert body['item_count'] == 1
        assert body['diff']['counts']['added'] == 1

        snapshots = await ac.get('/api/competitor/shops/shop-123456/snapshots')
        assert snapshots.json()['total'] == 1
        sid = snapshots.json()['items'][0]['snapshot_id']
        full = await ac.get(
            f'/api/competitor/shops/shop-123456/snapshots/{sid}'
        )
        assert full.json()['items'][0]['title'] == 'acme widget-006'
        diff = await ac.get('/api/competitor/shops/shop-123456/diff')
        assert diff.json()['counts']['added'] == 1

    async def test_too_soon_scan_is_429(self, client):
        ac, _service, _page, _maker = client
        await ac.post('/api/competitor/shops', json={'input': '123456'})
        assert (
            await ac.post('/api/competitor/shops/shop-123456/scan', json={})
        ).status_code == 200
        again = await ac.post('/api/competitor/shops/shop-123456/scan', json={})
        assert again.status_code == 429
        assert '间隔不足' in again.json()['detail']

    async def test_challenge_pauses_and_resume_is_explicit(self, client):
        ac, service, page, _maker = client
        await ac.post('/api/competitor/shops', json={'input': '123456'})
        page._html = '<html>安全验证 拖动滑块</html>'
        scan = await ac.post('/api/competitor/shops/shop-123456/scan', json={})
        assert scan.status_code == 200
        assert scan.json()['kind'] == 'paused'
        assert scan.json()['snapshot']['truncated'] is True
        blocked = await ac.post('/api/competitor/shops/shop-123456/scan', json={})
        assert blocked.json()['kind'] == 'paused'
        page._html = '<html>所有宝贝</html>'
        await service.store.touch_scan('shop-123456', '2020-01-01T00:00:00+00:00')
        resumed = await ac.post('/api/competitor/shops/shop-123456/resume')
        assert resumed.json()['shop']['paused'] is False
        ok = await ac.post('/api/competitor/shops/shop-123456/scan', json={})
        assert ok.json()['ok'] is True

    async def test_bad_shop_input_is_400(self, client):
        ac, _service, _page, _maker = client
        res = await ac.post(
            '/api/competitor/shops',
            json={'input': 'https://item.taobao.com/item.htm?id=1'},
        )
        assert res.status_code == 400

    async def test_unknown_shop_and_snapshot_are_404(self, client):
        ac, _service, _page, _maker = client
        assert (
            await ac.post('/api/competitor/shops/nope/scan', json={})
        ).status_code == 404
        assert (
            await ac.get('/api/competitor/shops/nope/snapshots/x')
        ).status_code == 404
        assert (
            await ac.get('/api/competitor/shops/nope/diff')
        ).status_code == 404
        assert (
            await ac.post('/api/competitor/shops/nope/resume')
        ).status_code == 404


class TestCrossPlatformCollect:
    async def test_support_lists_verification_status(self, client):
        ac, _service, _page, _maker = client
        res = await ac.get('/api/collect/cross-platform/support')
        assert res.status_code == 200
        rows = {r['platform']: r for r in res.json()['platforms']}
        assert rows['jd']['verified_fields'] is True
        assert rows['kuaishou']['verified_fields'] is False
        assert '不伪造' in res.json()['risk_notice']

    async def test_jd_item_persists_a_normal_collect_record(
        self, client, monkeypatch
    ):
        ac, _service, _page, maker = client
        url = 'https://item.jd.com/100000000001.html'

        async def fake_open(_db, *, route_url, capture, **_kw):
            page = FakePage('<html>acme</html>', rows=[], url=route_url)
            capture.attach(page)
            page.emit(_FakeResponse(
                'https://api.m.jd.com/?functionId=pc_detailpage_wareBusiness',
                JD_WARE,
            ))
            return page, None

        monkeypatch.setattr(rc, '_open_cross_session', fake_open)
        res = await ac.post(
            '/api/collect/cross-platform/item', json={'url': url}
        )
        assert res.status_code == 200
        body = res.json()
        assert body['platform'] == 'jd'
        assert body['item_id'] == '100000000001'
        assert body['detail']['title'] == 'acme widget-006'
        assert body['detail']['price'] == '499.00'
        assert body['detail']['images'] == [
            'https://img14.360buyimg.com/n1/jfs/t1/a.jpg',
        ]
        async with maker() as session:
            record = await get_collected_item(session, body['record_id'])
            assert record is not None
            assert record.platform == 'jd'
            assert record.title == 'acme widget-006'
        read_back = await ac.get(
            f"/api/collect/cross-platform/record/{body['record_id']}"
        )
        assert read_back.status_code == 200
        assert read_back.json()['detail']['price'] == '499.00'

    async def test_kuaishou_item_flags_unverified_price(
        self, client, monkeypatch
    ):
        ac, _service, _page, maker = client
        url = (
            'https://app.kwaixiaodian.com/merchant/shop/detail'
            '?itemId=16231231243212'
        )

        async def fake_open(_db, *, route_url, capture, **_kw):
            page = FakePage('<html>acme</html>', rows=[], url=route_url)
            capture.attach(page)
            page.emit(_FakeResponse(
                'https://app.kwaixiaodian.com'
                '/rest/app/kwaishop/product/c/detail/h5/componentized',
                KS_PAYLOAD,
            ))
            return page, None

        monkeypatch.setattr(rc, '_open_cross_session', fake_open)
        res = await ac.post(
            '/api/collect/cross-platform/item', json={'url': url}
        )
        assert res.status_code == 200
        body = res.json()
        assert body['platform'] == 'kuaishou'
        assert body['detail']['title'] == 'acme 快手商品'
        assert body['detail']['extension_info']['kuaishou_unverified'] is True
        assert any('未验证' in n for n in body['notes'])
        async with maker() as session:
            record = await get_collected_item(session, body['record_id'])
            assert record is not None and record.platform == 'kuaishou'

    async def test_unsupported_url_is_400(self, client):
        ac, _service, _page, _maker = client
        res = await ac.post(
            '/api/collect/cross-platform/item',
            json={'url': 'https://example.com/x?itemId=1'},
        )
        assert res.status_code == 400

    async def test_empty_input_is_400(self, client):
        ac, _service, _page, _maker = client
        res = await ac.post('/api/collect/cross-platform/item', json={})
        assert res.status_code == 400

    async def test_bad_price_unit_is_400(self, client):
        ac, _service, _page, _maker = client
        res = await ac.post(
            '/api/collect/cross-platform/item',
            json={
                'url': 'https://app.kwaixiaodian.com/x?itemId=16231231243212',
                'price_unit': 'jiao',
            },
        )
        assert res.status_code == 400

    async def test_no_browser_session_is_400(self, client, monkeypatch):
        ac, _service, _page, _maker = client

        async def fake_open(*_a, **_kw):
            return None, None

        monkeypatch.setattr(rc, '_open_cross_session', fake_open)
        res = await ac.post(
            '/api/collect/cross-platform/item',
            json={'url': 'https://item.jd.com/100000000001.html'},
        )
        assert res.status_code == 400
        assert '浏览器会话' in res.json()['detail']

    async def test_login_wall_is_reported_not_bypassed(self, client, monkeypatch):
        ac, _service, _page, _maker = client

        async def fake_open(_db, *, route_url, capture, **_kw):
            page = FakePage('<html>acme</html>', rows=[], url=route_url)
            capture.attach(page)
            page.emit(_FakeResponse(
                'https://app.kwaixiaodian.com'
                '/rest/app/kwaishop/product/c/detail/h5/componentized',
                {'result': 109},
            ))
            return page, None

        monkeypatch.setattr(rc, '_open_cross_session', fake_open)
        res = await ac.post(
            '/api/collect/cross-platform/item',
            json={
                'url': (
                    'https://app.kwaixiaodian.com/merchant/shop/detail'
                    '?itemId=16231231243212'
                ),
            },
        )
        assert res.status_code == 502
        assert '人工' in res.json()['detail']

    async def test_bare_id_needs_an_explicit_platform(self, client):
        ac, _service, _page, _maker = client
        res = await ac.post(
            '/api/collect/cross-platform/item', json={'url': '100000000001'}
        )
        assert res.status_code == 400
        assert '无法判断平台' in res.json()['detail']
        bad = await ac.post(
            '/api/collect/cross-platform/item',
            json={'url': '100000000001', 'platform': 'pdd'},
        )
        assert bad.status_code == 400

    async def test_missing_record_is_404(self, client):
        ac, _service, _page, _maker = client
        res = await ac.get('/api/collect/cross-platform/record/nope')
        assert res.status_code == 404


class TestCaptureWiring:
    def test_jd_capture_is_attached_before_navigation(self):
        page = FakePage(rows=[])
        capture = jd_capture.JdDetailCapture().attach(page)
        assert page.handlers['response']
        assert getattr(page, '_vibe_jd_capture') is capture
        capture.detach()
        assert not page.handlers['response']

    def test_kuaishou_capture_is_attached_before_navigation(self):
        page = FakePage(rows=[])
        capture = kuaishou_capture.KuaishouDetailCapture().attach(page)
        assert page.handlers['response']
        capture.detach()
        assert not page.handlers['response']
