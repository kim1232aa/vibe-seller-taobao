from __future__ import annotations

import io
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
import pytest

from app.auth import get_current_user, require_admin
from app.chatgpt_core.accounts import AccountService
from app.chatgpt_core.config import CoreConfig
from app.chatgpt_core.runtime import BridgeRuntime
from app.chatgpt_core.storage.memory import MemoryStorageBackend
from app.free_studio.chatgpt_pool import (
    POOL_MODEL_ID,
    chatgpt_pool_catalog,
)
from app.free_studio.gateway import generate_free_studio_image, models_overview
from app.free_studio.sizes import get_model_capabilities
from app.main_3_4 import model_registry
from app.main_3_4.vision_models_export import all_model_options
from app.routers.chatgpt_core import router as chatgpt_router
from tests.unit.test_chatgpt_core_images import FakeImageBackend, png_bytes

pytestmark = pytest.mark.unit


def _runtime() -> BridgeRuntime:
    accounts = AccountService(MemoryStorageBackend(), config=CoreConfig())
    accounts.add_account_items([
        {'access_token': 'pool-credential', 'quota': 3, 'type': 'Plus'},
    ])
    return BridgeRuntime(
        CoreConfig(enabled=True),
        accounts,
        backend_factory=FakeImageBackend,
    )


def test_pool_model_enters_workbench_catalog_without_changing_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        'app.buyershow.same_conv.ChatGPTSameConvAdapter.availability',
        lambda _self: (True, ''),
    )
    catalog = chatgpt_pool_catalog()
    options = all_model_options()

    assert POOL_MODEL_ID in catalog['generation_models']
    assert POOL_MODEL_ID in options['generation_models']
    assert options['provider_names']['chatgpt-pool'] == 'ChatGPT 号池'
    assert options['default_generation_model'] != POOL_MODEL_ID
    capabilities = get_model_capabilities(POOL_MODEL_ID)
    assert {
        row['value'] for row in capabilities['resolutions']
    } == {'1k', '2k', '4k'}


async def test_pool_is_selectable_with_custom_gateway_model_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        'app.buyershow.same_conv.ChatGPTSameConvAdapter.availability',
        lambda _self: (True, ''),
    )
    monkeypatch.setattr(
        model_registry, 'generation_ids', lambda: ['acme/image-x'],
    )
    monkeypatch.setattr(
        model_registry, 'default_generation', lambda: 'acme/image-x',
    )
    monkeypatch.setattr(
        model_registry,
        'is_customized',
        lambda: {'generation': True, 'review': False},
    )

    assert all_model_options()['generation_models'] == ['acme/image-x']
    options = await models_overview()
    assert POOL_MODEL_ID in options['generation_models']
    assert options['default_generation_model'] == 'acme/image-x'
    assert options['chatgpt_pool']['available'] is True
    assert {
        row['value']
        for row in options['model_capabilities'][POOL_MODEL_ID]['resolutions']
    } == {'1k', '2k', '4k'}


def test_pool_model_is_not_claimed_available_without_ready_accounts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        'app.buyershow.same_conv.ChatGPTSameConvAdapter.availability',
        lambda _self: (False, 'no available Plus account'),
    )
    catalog = chatgpt_pool_catalog()

    assert catalog['available'] is False
    assert catalog['reason'] == 'no available Plus account'


async def test_selected_pool_model_generates_through_account_pool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = _runtime()
    monkeypatch.setattr(
        'app.buyershow.same_conv.ChatGPTSameConvAdapter.availability',
        lambda _self: (True, ''),
    )
    raw = await generate_free_studio_image(
        prompt='Simple geometric placeholder',
        model=POOL_MODEL_ID,
        provider='chatgpt-pool',
        aspect_ratio='',
        output_size='',
        reference_paths=[],
        pool_runtime=runtime,
    )

    with Image.open(io.BytesIO(raw)) as image:
        assert image.size == (2, 1)
    assert runtime.accounts.get_account('pool-credential')['success'] == 1


async def test_selected_pool_model_passes_references_and_size_to_pool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests = []

    class CaptureBackend(FakeImageBackend):
        def stream_conversation(self, **kwargs):
            requests.append(kwargs)
            yield from super().stream_conversation(**kwargs)

        def download_image_bytes(self, urls):
            return [png_bytes((1024, 1024))]

    dimensions = []

    def capture_resize(data, output_size=None, aspect_ratio=None):
        dimensions.append((output_size, aspect_ratio))
        return data

    monkeypatch.setattr(
        'app.chatgpt_core.protocol.images.prepare_image_bytes',
        capture_resize,
    )
    runtime = _runtime()
    runtime.backend_factory = CaptureBackend
    monkeypatch.setattr(
        'app.buyershow.same_conv.ChatGPTSameConvAdapter.availability',
        lambda _self: (True, ''),
    )
    source = tmp_path / 'reference.png'
    source.write_bytes(png_bytes((2, 1)))

    await generate_free_studio_image(
        prompt='Simple geometric placeholder',
        model=POOL_MODEL_ID,
        provider='chatgpt-pool',
        aspect_ratio='1:1',
        output_size='2k',
        reference_paths=[source],
        pool_runtime=runtime,
    )

    assert len(requests) == 1
    request = requests[0]
    assert request['model'] == 'gpt-image-2'
    assert '1:1' in request['prompt']
    assert len(request['images']) == 1
    assert dimensions == [('2k', '1:1')]


def test_pool_models_api_returns_models_without_fetching_upstream() -> None:
    app = FastAPI()
    app.include_router(chatgpt_router)
    admin = SimpleNamespace(id='u-1', username='tester', role='admin')
    app.dependency_overrides[get_current_user] = lambda: admin
    app.dependency_overrides[require_admin] = lambda: admin

    with TestClient(app) as client:
        response = client.get('/api/chatgpt-core/models')

    assert response.status_code == 200
    body = response.json()
    assert body['models'][0]['id'] == POOL_MODEL_ID
    assert body['models'][0]['available'] is False
    assert body['models'][0]['capabilities'] == [
        'text2image',
        'image2image',
        'multi_reference',
    ]
