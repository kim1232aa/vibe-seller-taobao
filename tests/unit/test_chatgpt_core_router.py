import asyncio
import json

import pytest

from app.buyershow.same_conv import ChatGPTSameConvAdapter
from app.routers import chatgpt_core as chatgpt_router


def payload(response):
    return json.loads(response.body)


@pytest.fixture(autouse=True)
def _isolated_pool(tmp_path, monkeypatch):
    for key in (
        'CHATGPT_CORE_ENABLED',
        'CHATGPT_ACCESS_TOKEN',
        'CHATGPT_CORE_DATA_DIR',
        'CHATGPT_CORE_IMAGES_DIR',
        'STORAGE_BACKEND',
    ):
        monkeypatch.delenv(key, raising=False)
    runtime = chatgpt_router.create_pool_runtime(
        tmp_path / 'pool',
        enabled=False,
    )
    chatgpt_router.set_runtime(runtime)
    yield runtime
    chatgpt_router.set_runtime(None)


def test_status_is_offline_without_credentials_or_transport(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        chatgpt_router,
        'curl_cffi_available',
        lambda: False,
    )
    status = payload(asyncio.run(chatgpt_router.get_status()))
    assert status['enabled'] is False
    assert status['account_count'] == 0
    assert status['ready'] is False
    assert status['curl_cffi_available'] is False
    assert 'Web' in status['curl_cffi_message']
    assert status['data_dir_ready'] is True
    assert 'data_dir' not in status


def test_add_edit_delete_and_redaction(tmp_path) -> None:
    raw_a = 'offline-account-a-token'
    raw_b = 'offline-account-b-token'
    result = payload(asyncio.run(chatgpt_router.add_accounts({
        'tokens': f'{raw_a}\n{raw_b}',
        'type': 'Plus',
    })))
    assert result['added'] == 2

    listed = payload(asyncio.run(chatgpt_router.list_accounts()))['accounts']
    assert len(listed) == 2
    serialized = repr(listed)
    assert raw_a not in serialized
    assert raw_b not in serialized
    assert 'access_token' not in serialized
    token_id = listed[0]['token_id']
    assert token_id.startswith('token:')
    assert listed[0]['type'] == 'Plus'
    assert isinstance(listed[0]['health_score'], float)

    changed = payload(asyncio.run(chatgpt_router.update_account(
        token_id,
        {'status': '限流', 'restore_at': 9999999999},
    )))
    assert changed['status'] == '限流'
    assert payload(asyncio.run(chatgpt_router.get_status()))['limited_count'] == 1

    deleted = payload(asyncio.run(chatgpt_router.delete_accounts({
        'token_ids': [token_id],
    })))
    assert deleted['removed'] == 1
    assert len(payload(asyncio.run(chatgpt_router.list_accounts()))['accounts']) == 1


def test_pool_persists_across_runtime_reloads(tmp_path) -> None:
    asyncio.run(chatgpt_router.add_accounts({'tokens': 'persistent-token'}))
    reloaded = chatgpt_router.create_pool_runtime(
        tmp_path / 'pool',
        enabled=True,
    )
    chatgpt_router.set_runtime(reloaded)
    assert len(payload(asyncio.run(chatgpt_router.list_accounts()))['accounts']) == 1
    assert payload(asyncio.run(chatgpt_router.get_status()))['enabled'] is True


def test_same_conv_uses_pool_and_backend_from_default_runtime(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        'app.buyershow.same_conv.importlib.util.find_spec',
        lambda name: object() if name == 'curl_cffi' else None,
    )
    runtime = chatgpt_router.create_pool_runtime(
        tmp_path / 'pool',
        enabled=True,
    )
    chatgpt_router.set_runtime(runtime)
    asyncio.run(chatgpt_router.add_accounts({
        'tokens': 'pool-token',
        'type': 'Plus',
        'items': [{
            'access_token': 'pool-token',
            'type': 'Plus',
            'quota': 2,
        }],
    }))
    assert ChatGPTSameConvAdapter().availability() == (True, '')
    # Production constructs its backend from this same pool runtime. No
    # network call is made; the test inspects only the injected factory path.
    runtime.backend_factory = lambda token: runtime.accounts.get_account(token)
    factory, _, _, token = ChatGPTSameConvAdapter()._resolve_runtime()
    assert factory(token)['access_token'] == 'pool-token'
