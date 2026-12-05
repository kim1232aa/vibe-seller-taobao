"""Offline unit tests for unified gateway pool, Gemini native routing, 9Router discovery, and profile sync."""

from __future__ import annotations

import base64
import io
import json
from pathlib import Path

from fastapi import FastAPI
import httpx
from httpx import ASGITransport, AsyncClient, MockTransport, Response
from PIL import Image
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import vision
from app.ai.profiles import ProfileManager
from app.auth import get_current_user
from app.database import get_db
from app.main_3_4 import gateway_models, model_registry
from app.models.base import Base
from app.models.user import User
from app.rest_secret_guard import SecretGuardMiddleware
from app.routers import profiles as profiles_router, vision as vision_router

pytestmark = pytest.mark.unit


def _png_bytes(width: int = 800, height: int = 800) -> bytes:
    buf = io.BytesIO()
    Image.new('RGB', (width, height), (245, 245, 245)).save(buf, format='PNG')
    return buf.getvalue()


@pytest.fixture(autouse=True)
def _isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(vision, 'VISION_CONFIG_PATH', tmp_path / 'vision.json')
    monkeypatch.setattr(
        'app.ai.profiles.PROFILES_PATH', tmp_path / 'profiles.json'
    )
    for env in (
        'KIE_API_KEY',
        'MAGPIE_API_KEY',
        'MAGPIE_BASE_URL',
        'BIRDSUN_KEYS',
        'BIRDSUN_BASE',
        'NANO_BANANA_KEY',
        'NANO_BANANA_BASE',
        'VISION_FAKE',
    ):
        monkeypatch.delenv(env, raising=False)
    gateway_models.clear_gateway_models_cache()
    yield
    gateway_models.clear_gateway_models_cache()


async def test_unified_gateway_routes_gemini_image_via_generate_content_and_falls_back(
    tmp_path: Path,
):
    vision.save_vision_config(
        extra={
            'image_providers': [
                {
                    'id': 'gemini-relay',
                    'name': 'Gemini Relay',
                    'base_url': 'https://relay.example',
                    'api_key': 'sk-key-1\nsk-key-2',
                }
            ]
        }
    )
    ref_file = tmp_path / 'ref.png'
    ref_file.write_bytes(_png_bytes(400, 400))
    portrait_b64 = base64.b64encode(_png_bytes(768, 1024)).decode('ascii')
    seen_paths: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> Response:
        seen_paths.append((request.url.path, request.headers.get('Authorization', '')))
        if request.url.path.endswith(':generateContent'):
            # First key fails 429 -> should rotate to second key!
            if request.headers.get('Authorization') == 'Bearer sk-key-1':
                return Response(429, json={'error': {'message': 'rate limited'}})
            body = json.loads(request.content.decode('utf-8'))
            assert body['generationConfig']['imageConfig']['aspectRatio'] == '3:4'
            return Response(
                200,
                json={
                    'candidates': [
                        {
                            'content': {
                                'parts': [
                                    {
                                        'inlineData': {
                                            'mimeType': 'image/png',
                                            'data': portrait_b64,
                                        }
                                    }
                                ]
                            }
                        }
                    ]
                },
            )
        return Response(404, json={'error': 'not found'})

    async with AsyncClient(transport=MockTransport(handler)) as client:
        out = await vision.generate_image(
            prompt='clean product shot',
            model='gemini-relay:gemini-nano-banana-2.1',
            reference_images=['ref.png'],
            task_dir=tmp_path,
            aspect_ratio='3:4',
            provider='magpie',
            client=client,
        )

    assert len(out) > 0
    assert seen_paths == [
        ('/v1beta/models/gemini-nano-banana-2.1:generateContent', 'Bearer sk-key-1'),
        ('/v1beta/models/gemini-nano-banana-2.1:generateContent', 'Bearer sk-key-2'),
    ]


async def test_unified_gateway_discovers_9router_image_endpoint_gemini_images_and_extra_models(
    monkeypatch: pytest.MonkeyPatch,
):
    vision.save_vision_config(
        extra={
            'image_providers': [
                {
                    'id': 'ninerouter',
                    'name': '9Router',
                    'base_url': 'https://nr.example',
                    'api_key': 'sk-nr-test',
                },
                {
                    'id': 'gemini-relay',
                    'name': 'Gemini Relay',
                    'base_url': 'https://gr.example',
                    'api_key': 'sk-gr-test',
                },
                {
                    'id': 'birdsun-gw',
                    'name': 'Birdsun Pool',
                    'base_url': 'https://bs.example/v1',
                    'api_key': 'sk-bs-1\nsk-bs-2',
                    'extra_models': ['gpt-image-2.5-sunburst'],
                },
            ]
        }
    )

    def handler(request: httpx.Request) -> Response:
        if request.url.host == 'nr.example':
            if request.url.path == '/v1/models':
                return Response(200, json={'data': [{'id': 'openai/gpt-5'}]})
            if request.url.path == '/v1/models/image':
                return Response(200, json={'data': [{'id': 'google/nano-banana-2'}]})
        if request.url.host == 'gr.example' and request.url.path == '/v1/models':
            return Response(
                200,
                json={
                    'data': [
                        {'id': 'gemini-4-hydrogen'},
                        {'id': 'gemini-nano-banana-2.1'},
                        {'id': 'gemini-3.1-flash-image'},
                        {'id': 'lyria-3.5'},
                        {
                            'id': 'video-maker',
                            'modalities': {
                                'input': ['text', 'image'],
                                'output': ['video'],
                            },
                        },
                    ]
                },
            )
        if request.url.host == 'bs.example':
            return Response(404, json={'error': 'models disabled'})
        return Response(404)

    transport = MockTransport(handler)
    real_async_client = httpx.AsyncClient
    monkeypatch.setattr(
        gateway_models.httpx,
        'AsyncClient',
        lambda *args, **kwargs: real_async_client(
            *args,
            transport=transport,
            **{k: v for k, v in kwargs.items() if k != 'transport'},
        ),
    )

    catalog = await gateway_models.refresh_gateway_catalog(force=True)
    assert 'ninerouter:google/nano-banana-2' in catalog.generation_models
    assert 'ninerouter:openai/gpt-5' in catalog.review_models
    assert 'gemini-relay:gemini-nano-banana-2.1' in catalog.generation_models
    assert 'gemini-relay:gemini-3.1-flash-image' in catalog.generation_models
    assert 'gemini-relay:gemini-4-hydrogen' in catalog.review_models
    assert 'gemini-relay:lyria-3.5' not in catalog.review_models
    assert 'gemini-relay:video-maker' not in catalog.review_models
    assert 'birdsun-gw:gpt-image-2.5-sunburst' in catalog.generation_models

    # Extra manual models stay accepted in registry even when /v1/models 404s.
    assert 'birdsun-gw:gpt-image-2.5-sunburst' in model_registry.generation_ids()


async def test_merge_legacy_gateways_and_create_profile_from_gateway(
    tmp_path: Path,
):
    db_path = tmp_path / 'profiles_gw.db'
    engine = create_async_engine(f'sqlite+aiosqlite:///{db_path}')
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_maker = async_sessionmaker(engine, expire_on_commit=False)

    async with session_maker() as db:
        db.add(
            User(
                id='u-admin',
                username='admin',
                email='admin@example.com',
                password_hash='x',
                role='admin',
            )
        )
        await db.commit()

    vision.save_vision_config(
        magpie_base_url='https://magpie.example',
        magpie_api_key='sk-magpie-secret-9999',
        default_provider='kie',
        extra={
            'nano_banana_base': 'https://nano.example',
            'nano_banana_key': 'sk-nano-secret-8888',
            'birdsun_base': 'https://birdsun.example/v1',
            'birdsun_keys': ['sk-bird-1111', 'sk-bird-2222'],
            'workbench_default_generation_model': 'nano:gemini-nano-banana-2.1',
        },
    )

    async def _override_db():
        db = session_maker()
        try:
            yield db
        finally:
            await db.close()

    mini = FastAPI()
    mini.include_router(vision_router.router)
    mini.include_router(profiles_router.router)
    mini.dependency_overrides[get_db] = _override_db
    mini.dependency_overrides[get_current_user] = lambda: User(
        id='u-admin', username='admin', role='admin'
    )

    async with AsyncClient(
        transport=ASGITransport(app=SecretGuardMiddleware(mini)),
        base_url='http://test',
    ) as client:
        merged = await client.post('/api/vision/gateways/merge-legacy')
        assert merged.status_code == 200
        body = merged.json()
        assert body['ok'] is True
        assert set(body['merged_ids']) == {'gemini-relay', 'birdsun-gw'}
        assert body['config']['default_provider'] == 'magpie'
        assert body['config']['nano_banana_api_key_set'] is False
        assert body['config']['birdsun_api_keys_set'] is False
        # Plaintext secrets never appear in API response
        assert 'sk-nano-secret-8888' not in merged.text
        assert 'sk-bird-1111' not in merged.text

        raw_cfg = vision.load_vision_config()
        assert (
            raw_cfg['workbench_default_generation_model']
            == 'gemini-relay:gemini-nano-banana-2.1'
        )

        # Create a Direct API profile directly from the merged gateway without sending keys!
        synced = await client.post(
            '/api/profiles/from-gateway',
            json={
                'gateway_id': 'gemini-relay',
                'name': 'Gemini Relay Direct',
                'model': 'gemini-4-hydrogen',
                'set_as_default': True,
            },
        )
        assert synced.status_code == 200
        sdata = synced.json()
        assert sdata['ok'] is True
        assert sdata['created'] is True
        assert sdata['profile_id'] == 'gemini-relay-direct'
        assert sdata['base_url'] == 'https://nano.example'
        assert sdata['model'] == 'gemini-4-hydrogen'
        assert 'sk-nano-secret-8888' not in synced.text

        # Stored profile has the real secret server-side
        stored = ProfileManager.get_profile('gemini-relay-direct')
        assert stored is not None
        assert stored['backend'] == 'direct'
        assert stored['env']['ANTHROPIC_BASE_URL'] == 'https://nano.example'
        assert stored['env']['ANTHROPIC_AUTH_TOKEN'] == 'sk-nano-secret-8888'
        assert stored['env']['ANTHROPIC_MODEL'] == 'gemini-4-hydrogen'

    await engine.dispose()


async def test_duplicate_labels_in_same_gateway_include_channel_suffix(
    monkeypatch: pytest.MonkeyPatch,
):
    vision.save_vision_config(
        magpie_base_url='https://magpie.example',
        magpie_api_key='sk-magpie-test',
    )

    def handler(request: httpx.Request) -> Response:
        if request.url.host == 'magpie.example' and request.url.path == '/v1/models':
            return Response(
                200,
                json={
                    'data': [
                        {
                            'id': 'auto/MiniMax-Image',
                            'display_name': 'MiniMax Image',
                        },
                        {
                            'id': 'minimax-code/MiniMax-Image',
                            'display_name': 'MiniMax Image',
                        },
                        {
                            'id': 'minimax-code-global/MiniMax-Image',
                            'display_name': 'MiniMax Image',
                        },
                        {
                            'id': 'auto/gpt-image-2',
                            'display_name': 'GPT Image 2',
                        },
                    ]
                },
            )
        return Response(404)

    transport = MockTransport(handler)
    real_async_client = httpx.AsyncClient
    monkeypatch.setattr(
        gateway_models.httpx,
        'AsyncClient',
        lambda *args, **kwargs: real_async_client(
            *args,
            transport=transport,
            **{k: v for k, v in kwargs.items() if k != 'transport'},
        ),
    )

    catalog = await gateway_models.refresh_gateway_catalog(force=True)
    assert catalog.model_labels['auto/MiniMax-Image'] == (
        'Magpie / MiniMax Image (auto)'
    )
    assert catalog.model_labels['minimax-code/MiniMax-Image'] == (
        'Magpie / MiniMax Image (minimax-code)'
    )
    assert catalog.model_labels['minimax-code-global/MiniMax-Image'] == (
        'Magpie / MiniMax Image (minimax-code-global)'
    )
    assert catalog.model_labels['auto/gpt-image-2'] == 'Magpie / GPT Image 2'
