from __future__ import annotations

import asyncio
import json

from fastapi import HTTPException
import pytest

from app import chatgpt_core_settings as settings, vision
from app.routers import chatgpt_core as router


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(vision, 'VISION_CONFIG_PATH', tmp_path / 'vision.json')
    for name in (
        'CHATGPT_CORE_DATA_DIR',
        'CHATGPT_CORE_IMAGES_DIR',
        'CHATGPT_CORE_ENABLED',
        'STORAGE_BACKEND',
    ):
        monkeypatch.delenv(name, raising=False)
    router.set_runtime(None)
    yield
    router.set_runtime(None)


def payload(response):
    return json.loads(response.body)


def test_delete_uses_post_and_rejects_empty_list(tmp_path) -> None:
    runtime = router.create_pool_runtime(tmp_path / 'pool', enabled=True)
    router.set_runtime(runtime)
    with pytest.raises(HTTPException) as caught:
        asyncio.run(router.delete_accounts({'token_ids': []}))
    assert caught.value.status_code == 400

    added = payload(
        asyncio.run(
            router.add_accounts({
                'tokens': 'offline-token',
                'type': 'Plus',
            })
        )
    )
    token_id = added['items'][0]['token_id']
    deleted = payload(
        asyncio.run(
            router.delete_accounts({
                'token_ids': [token_id],
            })
        )
    )
    assert deleted['removed'] == 1
    assert router.current_runtime().accounts.list_tokens() == []


def test_snapshot_health_scores_do_not_relist_pool(tmp_path) -> None:
    runtime = router.create_pool_runtime(tmp_path / 'pool', enabled=True)
    router.set_runtime(runtime)
    asyncio.run(
        router.add_accounts({
            'tokens': 'token-a\ntoken-b',
            'type': 'Plus',
        })
    )
    calls = []
    original = runtime.accounts.list_public_accounts

    def counted():
        calls.append(1)
        return original()

    runtime.accounts.list_public_accounts = counted
    status = payload(asyncio.run(router.get_status()))
    assert len(status['accounts']) == 2
    assert calls == []


def test_default_dir_uses_vibe_home_and_migrates_legacy_once(
    tmp_path, monkeypatch
) -> None:
    home = tmp_path / 'vibe-home'
    legacy = tmp_path / 'legacy'
    legacy.mkdir()
    (legacy / 'accounts.json').write_text(
        json.dumps([{'access_token': 'placeholder-token'}]),
        encoding='utf-8',
    )
    monkeypatch.setattr(settings, 'VIBE_SELLER_DIR', home)
    monkeypatch.setattr(settings, 'LEGACY_DATA_DIR', legacy)
    assert settings.default_data_dir() == home / 'chatgpt_core'
    assert settings.migrate_legacy_data_dir() is True
    migrated = home / 'chatgpt_core' / 'accounts.json'
    assert json.loads(migrated.read_text(encoding='utf-8')) == [
        {'access_token': 'placeholder-token'}
    ]
    # The legacy store is copied, never moved: it is the only copy until
    # the user confirms the new home is the real one.
    assert (legacy / 'accounts.json').exists()
    assert not (home / 'chatgpt_core.migrating').exists()

    # Existing target is never overwritten or merged silently.
    (legacy / 'accounts.json').write_text('[]', encoding='utf-8')
    assert settings.migrate_legacy_data_dir() is False
    assert json.loads(migrated.read_text(encoding='utf-8')) == [
        {'access_token': 'placeholder-token'}
    ]


def test_pool_runtime_in_throwaway_home_never_takes_legacy_store(
    tmp_path, monkeypatch
) -> None:
    """A test-only pool must leave the real legacy account store alone.

    Regression: the suite forces a throwaway VIBE_HOME that is deleted at
    exit; building any pool runtime used to rename the repo-local store
    into that home, so the real accounts were deleted with it.
    """
    throwaway_home = tmp_path / 'throwaway-home'
    legacy = tmp_path / 'legacy'
    legacy.mkdir()
    (legacy / 'accounts.json').write_text(
        json.dumps([{'access_token': 'placeholder-token'}]),
        encoding='utf-8',
    )
    monkeypatch.setattr(settings, 'VIBE_SELLER_DIR', throwaway_home)
    monkeypatch.setattr(settings, 'LEGACY_DATA_DIR', legacy)

    router.create_pool_runtime(tmp_path / 'pool', enabled=True)

    assert (legacy / 'accounts.json').exists()
    assert not (throwaway_home / 'chatgpt_core').exists()


def test_isolated_default_runtime_does_not_import_legacy_data(tmp_path, monkeypatch):
    home = tmp_path / 'isolated-home'
    legacy = tmp_path / 'legacy'
    legacy.mkdir()
    (legacy / 'fixture.txt').write_text('fixture', encoding='utf-8')
    monkeypatch.setattr(settings, 'VIBE_SELLER_DIR', home)
    monkeypatch.setattr(settings, 'LEGACY_DATA_DIR', legacy)
    monkeypatch.setenv('VIBE_HOME', str(home))
    settings.create_runtime(settings.build_core_config({}))
    assert not (home / 'chatgpt_core' / 'fixture.txt').exists()
    assert (legacy / 'fixture.txt').is_file()


@pytest.mark.parametrize(
    ('home_name', 'imported'), [('.vibe-seller', True), ('elsewhere', False)]
)
def test_startup_imports_the_legacy_pool_into_the_real_home_only(
    tmp_path, monkeypatch, home_name, imported
) -> None:
    home = tmp_path / home_name
    legacy = tmp_path / 'legacy'
    legacy.mkdir()
    (legacy / 'fixture.txt').write_text('fixture', encoding='utf-8')
    monkeypatch.setattr(settings.Path, 'home', lambda: tmp_path)
    monkeypatch.setattr(settings, 'VIBE_SELLER_DIR', home)
    monkeypatch.setattr(settings, 'LEGACY_DATA_DIR', legacy)
    monkeypatch.delenv('CHATGPT_CORE_DATA_DIR', raising=False)

    assert settings.migrate_legacy_pool_at_startup() is imported
    assert (home / 'chatgpt_core' / 'fixture.txt').exists() is imported


def test_proxy_is_forwarded_and_masked_in_public_settings(tmp_path) -> None:
    config = settings.build_core_config({
        'proxy': 'socks5://proxy.example.com:1080',
    })
    assert config.proxy == 'socks5h://proxy.example.com:1080'
    public = settings.public_settings(config)
    assert public['proxy_set'] is True
    assert public['proxy'] == '••••1080'
