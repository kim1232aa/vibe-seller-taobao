"""Contracts between the installed app, the seller tools, and the scheduler."""

from apscheduler.schedulers.asyncio import AsyncIOScheduler
import pytest

from app.interactive_only import matching_route
from app.main import app
from app.models.store import Store
from app.scheduler import cron

pytestmark = pytest.mark.unit


def mounted_methods(routes, path):
    for route in routes:
        children = getattr(route, 'effective_candidates', None)
        if callable(children):
            yield from mounted_methods(children(), path)
        elif getattr(route, 'path', None) == path:
            yield from route.methods


@pytest.mark.parametrize(('path', 'verb'), [
    ('/api/marketing/drafts', 'get'),
    ('/api/competitor/shops', 'get'),
    ('/api/collect/cross-platform/support', 'get'),
    ('/api/collect/catalog', 'get'),
    ('/api/collect/coverage/plan', 'post'),
    ('/api/price-watch', 'get'),
    ('/api/stores/{store_id}/item-manage/capabilities', 'get'),
    ('/api/stores/{store_id}/merchant-media/capabilities', 'get'),
    ('/api/stores/{store_id}/merchant-media/crop', 'post'),
    ('/api/image-library/images', 'get'),
    ('/api/video-studio/reverse/capabilities', 'get'),
])
def test_installed_app_serves_seller_tools(path, verb):
    assert verb.upper() in set(mounted_methods(app.routes, path))


async def test_coverage_keeps_taobao_and_tmall_reports_separate(
    authenticated_client, async_db_session, tmp_path, monkeypatch
):
    monkeypatch.setenv('QIANNIU_SYCM_LEDGER_DIR', str(tmp_path))
    async_db_session.add(Store(
        id='store-acme', name='Acme', platforms='["taobao", "tmall"]',
    ))
    await async_db_session.commit()
    scope = {'store_id': 'store-acme', 'platform': 'taobao'}
    client = authenticated_client
    imported = await client.post('/api/collect/coverage/import', json={
        **scope,
        'domain': '经营总览',
        'coverage_start': '2026-11-01',
        'coverage_end': '2026-11-01',
        'items': [{
            'metricId': 'tb_store_日报_支付金额',
            'bizDate': '2026-11-01',
            'value': 10,
        }],
    })
    imported.raise_for_status()
    assert imported.json()['imported'] == 1
    expected_paths = tmp_path / 'store-acme'
    assert (expected_paths / 'records.jsonl').is_file()
    for platform, expected in [('taobao', 1), ('tmall', 0)]:
        params = {**scope, 'platform': platform}
        records = await client.get('/api/collect/coverage/records', params=params)
        records.raise_for_status()
        assert records.json()['returned'] == expected
        summary = await client.get('/api/collect/coverage', params=params)
        summary.raise_for_status()
        assert summary.json()['total_records'] == expected
        assert summary.json()['domains'][0]['covered_days'] == expected


async def test_price_watch_heartbeat_is_registered_once(monkeypatch):
    scheduler = AsyncIOScheduler()
    scheduler.start(paused=True)
    monkeypatch.setattr(cron, 'scheduler', scheduler)
    try:
        cron.start_scheduler()
        cron.start_scheduler()
        assert sum(job.id == 'price_watch' for job in scheduler.get_jobs()) == 1
    finally:
        scheduler.shutdown(wait=False)


def test_marketing_human_confirmation_uses_interactive_route_guard():
    assert matching_route('POST', '/api/marketing/drafts/example/confirm')
