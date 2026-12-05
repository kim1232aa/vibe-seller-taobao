from __future__ import annotations

import importlib
from types import SimpleNamespace

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import pytest

from app.auth import get_current_user

pytestmark = pytest.mark.unit


async def test_price_watch_api_create_check_alert_pause_and_owner(tmp_path):
    assert importlib.util.find_spec('app.routers.price_watch')
    routes = importlib.import_module('app.routers.price_watch')
    service = importlib.import_module('app.taobao_collect.price_watch')
    repository = service.PriceWatchRepository(tmp_path / 'api.sqlite3')
    app = FastAPI()
    app.include_router(routes.price_watch_router)
    user = SimpleNamespace(id='u-acme')
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[routes.get_repository] = lambda: repository
    samples = iter(['100', '90'])

    async def collect(_watch):
        return {'status': 'ok', 'price_text': next(samples), 'basis': 'public'}

    app.dependency_overrides[routes.get_collector] = lambda: collect
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url='http://testserver',
    ) as client:
        created = await client.post(
            '/api/price-watch',
            json={
                'url': 'https://item.taobao.com/item.htm?id=100000000001',
                'label': 'widget-006',
            },
        )
        assert created.status_code == 200
        watch = created.json()
        wid = watch['id']
        for _ in range(2):
            response = await client.post(f'/api/price-watch/{wid}/check')
            assert response.status_code == 200
            assert response.json()['status'] == 'ok'
        alerts = (await client.get('/api/price-watch/alerts')).json()['items']
        assert alerts[0]['direction'] == 'down'
        assert (
            len(
                (
                    await client.get(
                        f'/api/price-watch/{wid}/history',
                    )
                ).json()['items']
            )
            == 2
        )
        paused = await client.patch(
            f'/api/price-watch/{wid}',
            json={
                'paused': True,
                'threshold_percent': '7',
                'interval_minutes': 30,
            },
        )
        assert paused.json()['paused']
        assert paused.json()['threshold_percent'] == '7'
        user = SimpleNamespace(id='u-other')
        assert (await client.get('/api/price-watch')).json()['items'] == []
        assert (
            await client.post(
                f'/api/price-watch/{wid}/check',
            )
        ).status_code == 404
        assert (
            await client.post(
                f'/api/price-watch/alerts/{alerts[0]["id"]}/ack',
            )
        ).status_code == 404


async def test_price_screenshot_endpoint_enforces_watch_owner(
    tmp_path, monkeypatch
):
    routes = importlib.import_module('app.routers.price_watch')
    service = importlib.import_module('app.taobao_collect.price_watch')
    evidence = importlib.import_module(
        'app.taobao_collect.price_watch_evidence'
    )
    monkeypatch.setattr(evidence, 'EVIDENCE_ROOT', tmp_path / 'screenshots')
    repository = service.PriceWatchRepository(tmp_path / 'screenshots.sqlite3')
    watch = repository.create(
        'u-acme',
        {
            'url': 'https://item.taobao.com/item.htm?id=100000000001',
        },
    )
    screenshot_id = 'a' * 32
    path = evidence.evidence_path(watch['id'], screenshot_id)
    path.parent.mkdir(parents=True)
    path.write_bytes(b'\x89PNG\r\n\x1a\nacme')
    app = FastAPI()
    app.include_router(routes.price_watch_router)
    user = SimpleNamespace(id='u-acme')
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[routes.get_repository] = lambda: repository
    url = f'/api/price-watch/{watch["id"]}/screenshots/{screenshot_id}'
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url='http://testserver',
    ) as client:
        response = await client.get(url)
        assert response.status_code == 200
        assert response.content == b'\x89PNG\r\n\x1a\nacme'
        assert response.headers['cache-control'] == 'private, no-store'
        user = SimpleNamespace(id='u-other')
        assert (await client.get(url)).status_code == 404
