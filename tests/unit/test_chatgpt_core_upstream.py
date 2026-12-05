from __future__ import annotations

import base64
import io
import json

from PIL import Image
import pytest

from app.chatgpt_core.accounts import AccountService
from app.chatgpt_core.config import CoreConfig
from app.chatgpt_core.errors import ImageGenerationError
from app.chatgpt_core.protocol import openai_v1_image_generations
from app.chatgpt_core.protocol.conversation import (
    ConversationRequest,
    stream_image_outputs_with_pool,
)
from app.chatgpt_core.runtime import BridgeRuntime
from app.chatgpt_core.services.image_quota_errors import (
    is_image_quota_unavailable,
)
from app.chatgpt_core.services.image_store import ImageStore
from app.chatgpt_core.services.image_upstream_routing_service import (
    ImageUpstreamRoutingService,
)
from app.chatgpt_core.storage.memory import MemoryStorageBackend


def png_bytes(size=(2, 1)):
    buffer = io.BytesIO()
    Image.new('RGB', size, (30, 60, 90)).save(buffer, format='PNG')
    return buffer.getvalue()


class FakeImageBackend:
    def __init__(self, access_token):
        self.access_token = access_token
        self.closed = False

    def stream_conversation(self, **kwargs):
        yield json.dumps({
            'conversation_id': f'conversation-{self.access_token}',
            'v': {
                'message': {
                    'id': f'message-{self.access_token}',
                    'author': {'role': 'tool'},
                    'metadata': {'async_task_type': 'image_gen'},
                    'content': {
                        'content_type': 'multimodal_text',
                        'parts': [{
                            'content_type': 'image_asset_pointer',
                            'asset_pointer': 'file-service://result-file',
                        }],
                    },
                },
            },
        })
        yield '[DONE]'

    def resolve_conversation_image_urls(self, *args):
        return ['memory://result-file']

    def download_image_bytes(self, urls):
        return [png_bytes()]

    def get_current_node(self, conversation_id):
        return f'message-{self.access_token}'

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.close()


def make_runtime(tmp_path, **config_kwargs):
    config = CoreConfig(
        enabled=True,
        images_dir=tmp_path / 'images',
        image_signing_secret='offline-test-secret',
        **config_kwargs,
    )
    accounts = AccountService(MemoryStorageBackend(), config=config)
    accounts.add_account_items([
        {'access_token': 'credential-a', 'quota': 3},
        {'access_token': 'credential-b', 'quota': 3},
    ])
    runtime = BridgeRuntime(config, accounts)
    runtime.backend_factory = FakeImageBackend
    return runtime


class StubRelay:
    def __init__(self, results):
        self.results = results
        self.calls = []

    def is_enabled(self):
        return True

    def _next(self, name, body):
        self.calls.append({'name': name, 'body': body})
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    def responses_image_generation(self, body):
        return self._next('responses', body)

    def image_generation(self, body):
        return self._next('generation', body)

    def image_edit(self, body):
        return self._next('edit', body)


def test_upstream_router_falls_back_and_records_attempts(tmp_path) -> None:
    runtime = make_runtime(tmp_path)
    relay = StubRelay([
        RuntimeError('Bearer should-not-leak failed'),
        {'created': 1, 'data': [{'b64_json': 'encoded'}]},
    ])
    service = ImageUpstreamRoutingService(runtime, api_backend=relay)

    result = service.generate(
        {'prompt': 'placeholder'},
        lambda body: {'data': [{'b64_json': 'local'}]},
    )

    assert result['image_upstream'] == 'api_backend'
    attempts = result['image_upstream_attempts']
    assert attempts[0]['status'] == 'failed'
    assert 'should-not-leak' not in attempts[0]['error']
    assert 'Bearer ***' in attempts[0]['error']
    assert attempts[1]['status'] == 'success'


def test_upstream_router_uses_local_pool_when_relay_unconfigured(
    tmp_path,
) -> None:
    runtime = make_runtime(tmp_path)
    relay = StubRelay([])
    relay.is_enabled = lambda: False
    service = ImageUpstreamRoutingService(runtime, api_backend=relay)

    result = service.generate(
        {'prompt': 'placeholder'},
        lambda body: {'data': [{'b64_json': 'local'}]},
    )

    assert result['image_upstream'] == 'local_pool'
    assert result['image_upstream_attempts'][0]['reason'] == '未配置中转 API'
    assert relay.calls == []


def test_upstream_router_raises_on_non_quota_local_failure(tmp_path) -> None:
    runtime = make_runtime(tmp_path)
    relay = StubRelay([])
    relay.is_enabled = lambda: False
    service = ImageUpstreamRoutingService(
        runtime,
        api_backend=relay,
        path=tmp_path / 'routing.json',
    )
    service.update_config([{'id': 'local_pool'}])

    with pytest.raises(RuntimeError, match='local exploded'):
        service.generate(
            {'prompt': 'placeholder'},
            lambda body: (_ for _ in ()).throw(
                RuntimeError('local exploded')
            ),
        )


def test_quota_unavailable_detection_walks_exception_chain() -> None:
    try:
        try:
            raise RuntimeError('no available image quota')
        except RuntimeError as exc:
            raise ImageGenerationError('wrapped') from exc
    except ImageGenerationError as exc:
        assert is_image_quota_unavailable(exc) is True
    assert is_image_quota_unavailable(RuntimeError('other')) is False


def test_image_generation_end_to_end_persists_signed_image(tmp_path) -> None:
    runtime = make_runtime(tmp_path, image_upstream_order=('local_pool',))

    result = openai_v1_image_generations.handle({
        'prompt': 'A simple geometric placeholder',
        'model': 'gpt-image-2',
        'n': 1,
        'response_format': 'b64_json',
    }, runtime=runtime)

    item = result['data'][0]
    decoded = base64.b64decode(item['b64_json'])
    with Image.open(io.BytesIO(decoded)) as image:
        assert image.size == (2, 1)
    assert '/images/' in item['url']
    assert 'token=' in item['url']

    rel = item['url'].split('/images/', 1)[1].split('?', 1)[0]
    store = ImageStore(
        tmp_path / 'images',
        signing_secret='offline-test-secret',
    )
    token = item['url'].split('token=', 1)[1]
    assert store.signer.verify(rel, token) is True
    assert store.signer.verify('other/path.png', token) is False
    assert (tmp_path / 'images' / rel).exists()

    account = runtime.accounts.get_account('credential-a')
    assert account['quota'] == 2
    assert account['success'] == 1
    assert result['image_upstream'] == 'local_pool'


def test_stream_image_edit_closing_generator_releases_slot(tmp_path) -> None:
    runtime = make_runtime(tmp_path)
    outputs = stream_image_outputs_with_pool(
        ConversationRequest(
            prompt='placeholder',
            model='gpt-image-2',
            persist_result=False,
        ),
        accounts=runtime.accounts,
        backend_factory=FakeImageBackend,
    )
    first = next(outputs)
    assert first.conversation_id
    outputs.close()

    # The slot must be free again even though no result was collected.
    token = runtime.accounts.get_local_image_access_token()
    assert token
    runtime.accounts.release_image_slot(token)


def test_image_store_required_when_persisting_without_directory() -> None:
    config = CoreConfig(enabled=True)
    accounts = AccountService(MemoryStorageBackend(), config=config)
    accounts.add_account_items([{'access_token': 'credential-a', 'quota': 1}])
    runtime = BridgeRuntime(config, accounts)
    runtime.backend_factory = FakeImageBackend
    with pytest.raises(Exception) as caught:
        openai_v1_image_generations.handle({
            'prompt': 'placeholder',
            'model': 'gpt-image-2',
        }, runtime=runtime)
    assert 'IMAGES_DIR' in str(caught.value) or '生图' in str(caught.value)
