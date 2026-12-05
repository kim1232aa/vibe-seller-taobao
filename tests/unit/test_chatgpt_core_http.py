from __future__ import annotations

import base64
import json
from types import SimpleNamespace

from fastapi import FastAPI
import httpx
import pytest

from app import vision
from app.auth import get_current_user, require_admin
from app.chatgpt_core.runtime import default_runtime
from app.rest_secret_guard import SecretGuardMiddleware
from app.routers import chatgpt_core as chatgpt_router
from app.routers.chatgpt_core import router, set_runtime


@pytest.fixture(autouse=True)
def _isolated_runtime(tmp_path, monkeypatch):
    for key in (
        'CHATGPT_CORE_ENABLED',
        'CHATGPT_ACCESS_TOKEN',
        'CHATGPT_CORE_DATA_DIR',
        'CHATGPT_CORE_IMAGES_DIR',
        'STORAGE_BACKEND',
    ):
        monkeypatch.delenv(key, raising=False)
    runtime = chatgpt_router.create_pool_runtime(
        tmp_path / 'pool', enabled=False
    )
    set_runtime(runtime)
    yield
    set_runtime(None)


def _app(role='admin'):
    app = FastAPI()
    app.include_router(router)
    user = SimpleNamespace(id='u-1', username='tester', role=role)
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[require_admin] = lambda: user
    return SecretGuardMiddleware(app)


async def test_http_disabled_status_and_redacted_account_lifecycle(tmp_path):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_app()),
        base_url='http://test',
    ) as client:
        status = (await client.get('/api/chatgpt-core/status')).json()
        assert status['enabled'] is False
        assert status['ready'] is False
        assert status['account_count'] == 0

        added = await client.post(
            '/api/chatgpt-core/accounts',
            json={
                'tokens': 'offline-http-token\nsecond-offline-token',
                'type': 'Plus',
            },
        )
        assert added.status_code == 200
        assert added.json()['added'] == 2

        listed = await client.get('/api/chatgpt-core/accounts')
        assert listed.status_code == 200
        accounts = listed.json()['accounts']
        assert len(accounts) == 2
        assert 'offline-http-token' not in listed.text
        assert 'access_token' not in listed.text
        assert 'fp' not in listed.text
        token_id = accounts[0]['token_id']

        deleted = await client.request(
            'POST',
            '/api/chatgpt-core/accounts/delete',
            json={'token_ids': [token_id]},
        )
        assert deleted.status_code == 200
        assert deleted.json()['removed'] == 1


async def test_http_config_save_refreshes_runtime_and_masks_key(tmp_path):
    original_path = vision.VISION_CONFIG_PATH
    vision.VISION_CONFIG_PATH = tmp_path / 'vision.json'
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=_app()),
            base_url='http://test',
        ) as client:
            response = await client.post(
                '/api/chatgpt-core/config',
                json={
                    'enabled': True,
                    'account_route_strategy': 'smart',
                    'image_account_concurrency': 2,
                    'default_cooldown_seconds': 15,
                    'api': {
                        'enabled': True,
                        'base_url': 'https://relay.example.com',
                        'api_key': 'offline-relay-secret',
                        'default_model': 'auto',
                    },
                },
            )
            assert response.status_code == 200
            body = response.json()
            assert body['enabled'] is True
            assert body['api']['api_key_set'] is True
            assert 'offline-relay-secret' not in response.text
            active = default_runtime()
            assert active.config.enabled is True
            assert active.config.account_route_strategy == 'smart'
            assert active.config.api.api_key == 'offline-relay-secret'
    finally:
        vision.VISION_CONFIG_PATH = original_path


def _jwt_with_exp(exp: int) -> str:
    hdr = base64.urlsafe_b64encode(b'{"alg":"none"}').decode().rstrip('=')
    body = (
        base64
        .urlsafe_b64encode(json.dumps({'exp': exp}).encode())
        .decode()
        .rstrip('=')
    )
    return f'{hdr}.{body}.sig'


async def test_http_status_counts_and_maintenance_config_guard(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(vision, 'VISION_CONFIG_PATH', tmp_path / 'vision.json')
    monkeypatch.setattr(chatgpt_router, 'curl_cffi_available', lambda: True)
    runtime = chatgpt_router.create_pool_runtime(
        tmp_path / 'pool-counts', enabled=True
    )
    expired_plus = _jwt_with_exp(100)
    usable_plus = _jwt_with_exp(9999999999)
    runtime.accounts.add_account_items([
        {'access_token': expired_plus, 'type': 'Plus', 'quota': 5},
        {
            'access_token': 'pending-refresh-plus',
            'type': 'Plus',
            'quota': 0,
            'status': '待刷新',
        },
        {
            'access_token': 'deactivated-plus',
            'type': 'Plus',
            'quota': 5,
            'health_status': 'deactivated',
        },
    ])
    set_runtime(runtime)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_app()),
        base_url='http://test',
    ) as client:
        res1 = await client.get('/api/chatgpt-core/status')
        assert res1.status_code == 200
        s1 = res1.json()
        assert s1['account_count'] == 3
        assert s1['available_count'] == 0
        assert s1['limited_count'] == 1
        assert s1['plus_available'] is False
        assert s1['ready'] is False
        confs = {
            a['email'] or a['token_id']: a['status_confidence']
            for a in s1['accounts']
        }
        assert 'stale' in confs.values()
        assert 'verified' in confs.values()

        bad = await client.post(
            '/api/chatgpt-core/config',
            json={'refresh_account_interval_minutes': 0},
        )
        assert bad.status_code == 400

        runtime.accounts.add_account_items([
            {'access_token': usable_plus, 'type': 'Plus', 'quota': 2},
        ])
        res2 = await client.get('/api/chatgpt-core/status')
        s2 = res2.json()
        assert s2['available_count'] == 1
        assert s2['plus_available'] is True
        assert s2['ready'] is True
