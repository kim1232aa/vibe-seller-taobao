from __future__ import annotations

import asyncio
import io
import json
from types import SimpleNamespace

from PIL import Image
import pytest

from app import vision
from app.buyershow.same_conv import ChatGPTSameConvAdapter
from app.routers import chatgpt_core as chatgpt_router


@pytest.fixture(autouse=True)
def _isolated_settings(tmp_path, monkeypatch):
    monkeypatch.setattr(
        vision, 'VISION_CONFIG_PATH', tmp_path / 'vision.json'
    )
    chatgpt_router.set_runtime(None)
    yield
    chatgpt_router.set_runtime(None)


class FakeBackend:
    def __init__(self, token: str, *, events=None):
        self.token = token
        self.events = list(events or [])
        self.session = SimpleNamespace(close=lambda: None)
        self.calls = []

    def stream_conversation(self, **kwargs):
        self.calls.append(kwargs)
        yield from self.events

    def resolve_conversation_image_urls(self, *args, **kwargs):
        return ['memory://result']

    def download_image_bytes(self, urls):
        buf = io.BytesIO()
        Image.new('RGB', (2, 2), (20, 30, 40)).save(buf, format='PNG')
        return [buf.getvalue()]

    def get_current_node(self, conversation_id):
        return 'message-1'

    def close(self):
        pass


def make_runtime(tmp_path, *, accounts, enabled=True):
    runtime = chatgpt_router.create_pool_runtime(
        tmp_path / 'pool', enabled=enabled
    )
    runtime.accounts.add_account_items(accounts)
    chatgpt_router.set_runtime(runtime)
    return runtime


def test_availability_reports_missing_curl_cffi(tmp_path, monkeypatch):
    make_runtime(
        tmp_path,
        accounts=[{'access_token': 'offline-token', 'type': 'Plus'}],
    )
    monkeypatch.setattr(
        'importlib.util.find_spec', lambda name: None
    )
    ok, reason = ChatGPTSameConvAdapter().availability()
    assert ok is False
    assert 'curl_cffi' in reason
    assert '不可用' in reason


def test_same_conv_reuses_same_plus_account_across_steps(
    tmp_path, monkeypatch
):
    runtime = make_runtime(
        tmp_path,
        accounts=[
            {'access_token': 'plus-a', 'type': 'Plus', 'quota': 2},
            {'access_token': 'plus-b', 'type': 'Plus', 'quota': 2},
        ],
    )
    used = []

    def backend_factory(token):
        used.append(token)
        return FakeBackend(
            token,
            events=[
                {
                    'conversation_id': 'conv-1',
                    'message_id': 'msg-1',
                    'text': '反推内容',
                    'file_ids': ['file-1'],
                    'sediment_ids': [],
                }
            ],
        )

    adapter = ChatGPTSameConvAdapter(
        backend_factory=backend_factory,
        token_provider=lambda: runtime.accounts.get_text_access_token(),
    )
    assert runtime.accounts.has_plus_account()
    source = tmp_path / 'source.png'
    Image.new('RGB', (2, 2), (20, 30, 40)).save(source, format='PNG')

    reverse = asyncio.run(adapter.reverse_in_conversation(source))
    generation = asyncio.run(adapter.generate_in_conversation(
        product_paths=[source],
        prompt='继续',
        conversation_id=reverse['conversation_id'],
        parent_message_id=reverse['message_id'],
        account_token_id=reverse['token_id'],
    ))

    assert reverse['token_id']
    assert generation['image_bytes'].startswith(b'\x89PNG')
    assert len(set(used)) == 1
    assert used[0] in {'plus-a', 'plus-b'}


def test_status_uses_has_plus_account_and_hides_local_paths(
    tmp_path,
) -> None:
    make_runtime(
        tmp_path,
        accounts=[{'access_token': 'expired', 'type': 'Plus', 'quota': 0}],
    )
    status = json.loads(asyncio.run(chatgpt_router.get_status()).body)
    assert status['enabled'] is True
    assert status['plus_available'] is False
    assert status['ready'] is False
    assert status['data_dir_ready'] is True
    assert str(tmp_path) not in json.dumps(status)
    assert status['accounts'][0]['quota'] == 0


def test_refresh_accounts_route_is_explicit_and_calls_public_method(
    tmp_path, monkeypatch
):
    runtime = make_runtime(
        tmp_path,
        accounts=[{'access_token': 'offline-token', 'type': 'Plus'}],
    )
    called = []

    def fake_refresh(tokens):
        called.append(list(tokens))
        return {'refreshed': len(tokens), 'errors': []}

    monkeypatch.setattr(
        runtime.accounts, 'refresh_accounts', fake_refresh
    )
    result = json.loads(asyncio.run(chatgpt_router.refresh_accounts({})).body)
    assert called == [['offline-token']]
    assert result['refreshed'] == 1


def test_update_settings_prefers_ui_and_does_not_store_env_secret(
    tmp_path, monkeypatch
):
    saved = asyncio.run(chatgpt_router.save_config({
        'enabled': False,
        'api': {
            'enabled': True,
            'base_url': 'https://relay.example.com',
            'api_key': '',
        },
    }))
    persisted = json.loads(vision.VISION_CONFIG_PATH.read_text('utf-8'))
    assert persisted['chatgpt_core']['enabled'] is False
    assert 'api_key' not in persisted['chatgpt_core'].get('api', {})
    assert json.loads(saved.body)['enabled'] is False
