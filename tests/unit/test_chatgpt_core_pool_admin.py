"""Pool-admin actions ported from chatgpt2api's account center.

Per-account proxy editing, refresh-after-import, and copy / export of one
account through the admin reveal route (never through a list response).
"""

import asyncio
import json
from types import SimpleNamespace

from fastapi import HTTPException
import pytest

from app import vision
from app.chatgpt_core.accounts import anonymize_token
from app.routers import chatgpt_core as router, secrets as secrets_router

pytestmark = pytest.mark.unit


def payload(response):
    return json.loads(response.body)


@pytest.fixture(autouse=True)
def runtime(tmp_path, monkeypatch):
    monkeypatch.setattr(vision, 'VISION_CONFIG_PATH', tmp_path / 'vision.json')
    for name in (
        'CHATGPT_CORE_DATA_DIR',
        'CHATGPT_CORE_IMAGES_DIR',
        'CHATGPT_CORE_ENABLED',
        'STORAGE_BACKEND',
    ):
        monkeypatch.delenv(name, raising=False)
    pool = router.create_pool_runtime(tmp_path / 'pool', enabled=True)
    router.set_runtime(pool)
    yield pool
    router.set_runtime(None)


def test_update_sets_per_account_proxy_and_hides_it(runtime) -> None:
    runtime.accounts.add_accounts(['tok-proxy'])
    token_id = anonymize_token('tok-proxy')

    public = payload(
        asyncio.run(
            router.update_account(
                token_id,
                {
                    'proxy': 'socks5://proxy.example.com:1080',
                    'proxy_enabled': True,
                },
            )
        )
    )

    stored = runtime.accounts.get_account('tok-proxy')
    assert stored['proxy'] == 'socks5h://proxy.example.com:1080'
    assert stored['proxy_enabled'] is True
    assert public['proxy_enabled'] is True
    assert 'proxy' not in public
    assert 'access_token' not in public


def test_update_without_changes_is_refused(runtime) -> None:
    runtime.accounts.add_accounts(['tok-noop'])
    with pytest.raises(HTTPException) as caught:
        asyncio.run(
            router.update_account(anonymize_token('tok-noop'), {'x': 1})
        )
    assert caught.value.status_code == 400


def test_import_with_refresh_refreshes_only_the_new_tokens(
    runtime, monkeypatch
) -> None:
    runtime.accounts.add_accounts(['tok-old'])
    seen = []

    def fake_refresh(tokens):
        seen.append(list(tokens))
        return {'refreshed': len(tokens), 'errors': [], 'items': []}

    monkeypatch.setattr(runtime.accounts, 'refresh_accounts', fake_refresh)
    result = payload(
        asyncio.run(
            router.add_accounts({'tokens': 'tok-a\ntok-b', 'refresh': True})
        )
    )

    assert seen == [['tok-a', 'tok-b']]
    assert result['added'] == 2
    assert result['refreshed'] == 2
    assert all('access_token' not in item for item in result['items'])


def test_import_without_refresh_flag_does_not_call_upstream(
    runtime, monkeypatch
) -> None:
    def boom(_tokens):
        raise AssertionError('refresh must be opt-in')

    monkeypatch.setattr(runtime.accounts, 'refresh_accounts', boom)
    result = payload(asyncio.run(router.add_accounts({'tokens': 'tok-c'})))
    assert result['added'] == 1


def _reveal(field, token_id):
    request = SimpleNamespace(state=SimpleNamespace())
    user = SimpleNamespace(username='admin', role='admin')
    return asyncio.run(
        secrets_router.reveal_secret(
            {'resource': 'chatgpt_account', 'id': token_id, 'field': field},
            request,
            user,
        )
    )


def test_reveal_returns_token_and_cpa_export_record(
    runtime, monkeypatch
) -> None:
    monkeypatch.setattr(
        secrets_router, 'mark_secret_disclosure', lambda _request: None
    )
    runtime.accounts.add_account_items([
        {
            'access_token': 'tok-export',
            'refresh_token': 'refresh-placeholder',
            'email': 'user@example.com',
        }
    ])
    token_id = anonymize_token('tok-export')

    token = payload(_reveal('access_token', token_id))
    assert token['value'] == 'tok-export'

    record = json.loads(payload(_reveal('export', token_id))['value'])
    assert set(record) == {
        'id_token',
        'access_token',
        'refresh_token',
        'account_id',
        'last_refresh',
        'email',
        'type',
        'expired',
    }
    assert record['access_token'] == 'tok-export'
    assert record['refresh_token'] == 'refresh-placeholder'
    assert record['type'] == 'codex'


def test_reveal_unknown_account_or_field_is_404(runtime) -> None:
    runtime.accounts.add_accounts(['tok-x'])
    for field, token_id in (
        ('access_token', 'token:missing'),
        ('password', anonymize_token('tok-x')),
    ):
        with pytest.raises(HTTPException) as caught:
            _reveal(field, token_id)
        assert caught.value.status_code == 404
