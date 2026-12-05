from __future__ import annotations

import asyncio
import json

import pytest

from app import vision
from app.chatgpt_core.runtime import default_runtime, resolve_runtime
from app.routers import chatgpt_core as chatgpt_router


@pytest.fixture(autouse=True)
def _isolated_settings(tmp_path, monkeypatch):
    monkeypatch.setattr(
        vision,
        'VISION_CONFIG_PATH',
        tmp_path / 'vision.json',
    )
    for key in ('CHATGPT_CORE_DATA_DIR', 'CHATGPT_CORE_IMAGES_DIR'):
        monkeypatch.delenv(key, raising=False)
    chatgpt_router.set_runtime(None)
    yield
    chatgpt_router.set_runtime(None)


def payload(response):
    return json.loads(response.body)


def test_saved_config_replaces_default_runtime_and_survives_restart(
    tmp_path,
) -> None:
    saved = payload(
        asyncio.run(
            chatgpt_router.save_config({
                'enabled': True,
                'account_route_strategy': 'smart',
                'image_account_concurrency': 3,
                'default_cooldown_seconds': 45,
                'api': {
                    'enabled': True,
                    'base_url': 'https://relay.example.com',
                    'api_key': 'offline-placeholder',
                    'default_model': 'gpt-image-2',
                },
            })
        )
    )
    assert saved['enabled'] is True
    assert saved['account_route_strategy'] == 'smart'
    assert saved['image_account_concurrency'] == 3
    assert saved['api']['api_key_set'] is True
    assert saved['api']['api_key_masked'] == '••••lder'
    assert 'offline-placeholder' not in repr(saved)

    active = resolve_runtime(None)
    assert active.config.enabled is True
    assert active.config.account_route_strategy == 'smart'
    assert active.config.image_account_concurrency == 3
    assert active.config.default_cooldown_seconds == 45
    assert active.config.api.api_key == 'offline-placeholder'
    assert active.config.data_dir.name == 'chatgpt_core'

    chatgpt_router.set_runtime(None)
    restarted = default_runtime()
    assert restarted.config.enabled is True
    assert restarted.config.api.api_key == 'offline-placeholder'


def test_blank_key_preserves_stored_secret(tmp_path) -> None:
    asyncio.run(
        chatgpt_router.save_config({
            'api': {
                'enabled': True,
                'base_url': 'https://relay.example.com',
                'api_key': 'keep-me-offline',
            },
        })
    )
    saved = payload(
        asyncio.run(
            chatgpt_router.save_config({
                'enabled': True,
                'api': {
                    'enabled': True,
                    'base_url': 'https://relay.example.com',
                    'api_key': '',
                },
            })
        )
    )
    assert saved['api']['api_key_set'] is True
    assert default_runtime().config.api.api_key == 'keep-me-offline'


def test_invalid_strategy_and_url_are_rejected(tmp_path) -> None:
    with pytest.raises(chatgpt_router.HTTPException, match='route strategy'):
        asyncio.run(
            chatgpt_router.save_config({
                'account_route_strategy': 'invented',
            })
        )
    with pytest.raises(chatgpt_router.HTTPException, match='HTTP'):
        asyncio.run(
            chatgpt_router.save_config({
                'api': {
                    'enabled': True,
                    'base_url': 'not-a-url',
                    'api_key': 'placeholder',
                },
            })
        )
    assert not vision.VISION_CONFIG_PATH.exists()


def test_maintenance_settings_default_off_adjustable_and_preserve_legacy(
    tmp_path,
) -> None:
    # Seed legacy singular interval keys + extra legacy fields + proxy
    vision.save_vision_config(
        extra={
            'chatgpt_core': {
                'enabled': False,
                'proxy': 'http://127.0.0.1:7890',
                'refresh_account_interval_minute': 12,
                'abnormal_account_cleanup_interval_minute': 25,
                'legacy_custom_flag': 'keep-me',
            }
        }
    )

    initial = payload(asyncio.run(chatgpt_router.get_config()))
    assert initial['auto_remove_invalid_accounts'] is False
    assert initial['auto_remove_rate_limited_accounts'] is False
    assert initial['refresh_account_interval_minutes'] == 12
    assert initial['abnormal_account_cleanup_interval_minutes'] == 25

    # Partial update must preserve legacy fields, proxy, and intervals
    updated = payload(
        asyncio.run(chatgpt_router.save_config({'enabled': True}))
    )
    assert updated['enabled'] is True
    assert updated['refresh_account_interval_minutes'] == 12
    assert updated['abnormal_account_cleanup_interval_minutes'] == 25
    assert updated['auto_remove_invalid_accounts'] is False
    assert updated['auto_remove_rate_limited_accounts'] is False
    assert updated['proxy_set'] is True

    persisted = json.loads(vision.VISION_CONFIG_PATH.read_text('utf-8'))
    assert persisted['chatgpt_core']['legacy_custom_flag'] == 'keep-me'
    assert persisted['chatgpt_core']['proxy'] == 'http://127.0.0.1:7890'

    # Explicit updates to intervals and both auto-remove switches work
    adjusted = payload(
        asyncio.run(
            chatgpt_router.save_config({
                'refresh_account_interval_minutes': 7,
                'abnormal_account_cleanup_interval_minutes': 15,
                'auto_remove_invalid_accounts': True,
                'auto_remove_rate_limited_accounts': True,
            })
        )
    )
    assert adjusted['enabled'] is True
    assert adjusted['refresh_account_interval_minutes'] == 7
    assert adjusted['abnormal_account_cleanup_interval_minutes'] == 15
    assert adjusted['auto_remove_invalid_accounts'] is True
    assert adjusted['auto_remove_rate_limited_accounts'] is True

    # Invalid interval rejected without clobbering saved config
    with pytest.raises(chatgpt_router.HTTPException):
        asyncio.run(
            chatgpt_router.save_config({'refresh_account_interval_minutes': 0})
        )
    reread = payload(asyncio.run(chatgpt_router.get_config()))
    assert reread['refresh_account_interval_minutes'] == 7
