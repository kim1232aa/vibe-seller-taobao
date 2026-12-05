"""Unit tests for the read-only competitor scan service (fake browser, offline)."""

from __future__ import annotations

import pytest

from app.competitor.policy import ScanPolicy, ShopPacer
from app.competitor.service import CompetitorService
from app.competitor.store import SnapshotStore

pytestmark = pytest.mark.unit

ROWS_PAGE_1 = [
    {
        'item_id': '100000000001', 'title': 'acme widget-006',
        'price': '¥129.00', 'sold_text': '月销 200+',
        'image': '//img.alicdn.com/a.jpg',
        'url': 'https://item.taobao.com/item.htm?id=100000000001',
    },
]
ROWS_PAGE_2 = [
    {
        'item_id': '100000000002', 'title': 'acme widget-007',
        'price': '¥59.00', 'sold_text': '月销 20+',
        'image': '//img.alicdn.com/b.jpg',
        'url': 'https://item.taobao.com/item.htm?id=100000000002',
    },
]


class FakePage:
    """A read-only page: navigation, HTML and DOM rows, no clicks."""

    def __init__(self, html: str = '<html>所有宝贝</html>', *, per_page=None):
        self.url = (
            'https://shop123456.taobao.com/search.htm'
            '?orderType=hotsell_desc&pageNo=1'
        )
        self._html = html
        self._per_page = per_page or {1: ROWS_PAGE_1}
        self.visited: list[str] = []
        self.handlers: dict[str, list] = {}

    async def goto(self, url: str, **_kw):
        self.visited.append(url)
        self.url = url

    async def content(self) -> str:
        return self._html

    async def evaluate(self, _expr: str):
        page_no = 2 if 'pageNo=2' in self.url else 1
        return self._per_page.get(page_no, [])

    def on(self, event, handler):
        self.handlers.setdefault(event, []).append(handler)

    def remove_listener(self, event, handler):
        self.handlers.get(event, []).remove(handler)


class _Clock:
    """Fake monotonic clock so the 30s pacing never really waits."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.now += seconds


def _service(tmp_path, page: FakePage | None, **kw) -> CompetitorService:
    async def opener(_store, _url):
        return page, None

    clock = _Clock()
    return CompetitorService(
        store=SnapshotStore(tmp_path),
        pacer=ShopPacer(
            kw.pop('policy', ScanPolicy(max_pages=2, page_gap_s=5)),
            clock=clock, sleep=clock.sleep,
        ),
        opener=opener,
        settle_s=0,
        xhr_wait_s=0,
        sleep=clock.sleep,
        **kw,
    )


class TestScan:
    async def test_first_scan_stores_a_snapshot_and_reports_all_new(self, tmp_path):
        service = _service(tmp_path, FakePage())
        record = await service.add_shop('123456', label='acme 同行')
        outcome = await service.scan(record.key)
        assert outcome.ok is True
        assert outcome.kind == 'ok'
        assert outcome.item_count == 1
        assert outcome.snapshot['source'] == 'dom'
        assert outcome.diff['counts']['added'] == 1
        assert any('未验证模板' in n for n in outcome.notes)
        rows = await service.store.list_snapshots(record.key)
        assert len(rows) == 1
        assert (await service.store.get_shop(record.key)).last_scan_at

    async def test_second_scan_diffs_against_the_previous_one(self, tmp_path):
        page = FakePage(per_page={1: ROWS_PAGE_1})
        service = _service(tmp_path, page)
        record = await service.add_shop('123456')
        first = await service.scan(record.key)
        assert first.ok
        await service.store.touch_scan(record.key, '2020-01-01T00:00:00+00:00')
        page._per_page = {1: [
            {**ROWS_PAGE_1[0], 'price': '¥99.00'},
            ROWS_PAGE_2[0],
        ]}
        second = await service.scan(record.key)
        assert second.ok
        counts = second.diff['counts']
        assert counts['added'] == 1
        assert counts['price_changed'] == 1
        assert second.diff['price_changed'][0]['delta'] == -30.0

    async def test_wall_clock_gap_blocks_a_too_soon_scan(self, tmp_path):
        service = _service(tmp_path, FakePage())
        record = await service.add_shop('123456')
        assert (await service.scan(record.key)).ok
        again = await service.scan(record.key)
        assert again.ok is False
        assert again.kind == 'cooldown'
        assert '间隔不足' in again.error

    async def test_challenge_pauses_durably_and_keeps_partial_items(self, tmp_path):
        page = FakePage('<html>安全验证 请拖动滑块</html>')
        service = _service(tmp_path, page)
        record = await service.add_shop('123456')
        outcome = await service.scan(record.key)
        assert outcome.ok is False
        assert outcome.kind == 'paused'
        assert '拦截/验证标记' in outcome.challenge
        assert outcome.snapshot['challenge']['page'] == 1
        assert outcome.snapshot['truncated'] is True
        stored = await service.store.get_shop(record.key)
        assert stored.paused is True
        blocked = await service.scan(record.key)
        assert blocked.kind == 'paused'
        assert blocked.snapshot is None

    async def test_resume_requires_an_explicit_call(self, tmp_path):
        page = FakePage('<html>验证码</html>')
        service = _service(tmp_path, page)
        record = await service.add_shop('123456')
        await service.scan(record.key)
        page._html = '<html>所有宝贝</html>'
        await service.store.touch_scan(record.key, '2020-01-01T00:00:00+00:00')
        assert (await service.scan(record.key)).kind == 'paused'
        await service.resume(record.key)
        outcome = await service.scan(record.key)
        assert outcome.ok is True

    async def test_pagination_stops_when_a_page_adds_nothing(self, tmp_path):
        page = FakePage(per_page={1: ROWS_PAGE_1, 2: []})
        service = _service(tmp_path, page)
        record = await service.add_shop('123456')
        outcome = await service.scan(record.key)
        assert outcome.ok
        assert outcome.pages == 2
        assert outcome.item_count == 1
        assert outcome.snapshot['truncated'] is False
        assert len(page.visited) == 1
        assert 'pageNo=2' in page.visited[0]
        assert any('没有新商品' in n for n in outcome.notes)

    async def test_page_cap_marks_the_snapshot_truncated(self, tmp_path):
        page = FakePage(per_page={1: ROWS_PAGE_1, 2: ROWS_PAGE_2})
        service = _service(tmp_path, page)
        record = await service.add_shop('123456')
        outcome = await service.scan(record.key, max_pages=99)
        assert outcome.ok
        assert outcome.pages == 2
        assert outcome.item_count == 2
        assert outcome.snapshot['truncated'] is True
        assert len(page.visited) == 1
        assert 'pageNo=2' in page.visited[0]
        assert any('页数上限' in n for n in outcome.notes)

    async def test_max_pages_can_only_lower_the_policy(self, tmp_path):
        page = FakePage(per_page={1: ROWS_PAGE_1, 2: ROWS_PAGE_2})
        service = _service(tmp_path, page, policy=ScanPolicy(max_pages=1))
        record = await service.add_shop('123456')
        outcome = await service.scan(record.key, max_pages=5)
        assert outcome.pages == 1
        assert page.visited == []

    async def test_no_session_is_reported_not_retried(self, tmp_path):
        service = _service(tmp_path, None)
        record = await service.add_shop('123456')
        outcome = await service.scan(record.key)
        assert outcome.ok is False
        assert outcome.kind == 'no_session'

    async def test_unknown_shop_is_not_found(self, tmp_path):
        service = _service(tmp_path, FakePage())
        outcome = await service.scan('shop-nope')
        assert outcome.kind == 'not_found'

    async def test_pasted_shop_url_is_used_verbatim(self, tmp_path):
        url = 'https://acme.tmall.com/category.htm'
        page = FakePage()
        page.url = url
        service = _service(tmp_path, page)
        record = await service.add_shop(url)
        assert record.entry_url == url
        assert record.template_used is False
        outcome = await service.scan(record.key)
        assert outcome.ok
        assert outcome.snapshot['entry_url'] == url
        assert not any('未验证模板' in n for n in outcome.notes)


class TestDiffEndpointLogic:
    async def test_diff_defaults_to_the_two_newest(self, tmp_path):
        page = FakePage()
        service = _service(tmp_path, page)
        record = await service.add_shop('123456')
        await service.scan(record.key)
        await service.store.touch_scan(record.key, '2020-01-01T00:00:00+00:00')
        page._per_page = {1: ROWS_PAGE_2}
        await service.scan(record.key)
        result = await service.diff(record.key, base_id=None, target_id=None)
        assert result is not None
        assert result['counts']['added'] == 1
        assert result['counts']['removed'] == 1

    async def test_diff_without_snapshots_is_none(self, tmp_path):
        service = _service(tmp_path, FakePage())
        record = await service.add_shop('123456')
        assert await service.diff(record.key, base_id=None, target_id=None) is None
