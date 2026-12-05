"""Settings for the birdsun / nano-banana gateways and the workbench model
lists: what an admin can set from Settings, and what the server enforces.
"""

from __future__ import annotations

import base64
from io import BytesIO
import json

from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient, MockTransport, Response
from PIL import Image
import pytest

from app import vision, vision_catalog
from app.auth import get_current_user
from app.main_3_4 import model_registry
from app.main_3_4.ai_generator import generate_ai_3_4_image
from app.main_3_4.ai_orchestration import merge_retry_generation_kwargs
from app.main_3_4.reviewer_select import reviewer_for_model
from app.main_3_4.schemas import RetryRequest
from app.main_3_4.vision_models_export import (
    all_model_options,
    builtin_generation_model_ids,
)
from app.main_3_4.vision_reviewer import VERIFIED_REVIEW_MODEL_IDS
from app.models.main_3_4 import Main34Candidate
from app.models.user import User
from app.rest_secret_guard import SecretGuardMiddleware
from app.routers import vision as vision_router

pytestmark = pytest.mark.unit

_BIRD_A = 'sk-bird-aaaa1111'
_BIRD_B = 'sk-bird-bbbb2222'
_NANO = 'sk-nano-cccc3333'


@pytest.fixture(autouse=True)
def _isolated_vision(tmp_path, monkeypatch):
    monkeypatch.setattr(vision, 'VISION_CONFIG_PATH', tmp_path / 'vision.json')
    monkeypatch.setattr(
        vision_catalog, '_cache_path', lambda: tmp_path / 'vision_catalog.json'
    )
    for env in (
        'KIE_API_KEY',
        'MAGPIE_API_KEY',
        'MAGPIE_BASE_URL',
        'BIRDSUN_KEYS',
        'BIRDSUN_BASE',
        'NANO_BANANA_KEY',
        'NANO_BANANA_BASE',
        'MAGPIE_REVIEW_MODEL',
        'VISION_FAKE',
    ):
        monkeypatch.delenv(env, raising=False)
    vision_catalog.reset()
    yield
    vision_catalog.reset()


def _client(role: str = 'admin') -> AsyncClient:
    mini = FastAPI()
    mini.include_router(vision_router.router)
    mini.dependency_overrides[get_current_user] = lambda: User(
        id=f'user-{role}', username=role, role=role
    )
    return AsyncClient(
        transport=ASGITransport(app=SecretGuardMiddleware(mini)),
        base_url='http://test',
    )


def _stored() -> dict:
    return json.loads(vision.VISION_CONFIG_PATH.read_text('utf-8'))


async def test_magpie_base_url_accepts_loopback_http_and_drops_v1_suffix():
    async with _client() as c:
        saved = await c.put('/api/vision/config', json={
            'magpie_base_url': 'http://127.0.0.1:34251/v1',
        })
        assert saved.status_code == 200
        body = saved.json()
        assert body['magpie_base_url'] == 'http://127.0.0.1:34251'
        assert body['magpie_base_url_set'] is True
        assert _stored()['magpie_base_url'] == 'http://127.0.0.1:34251'
        bad = await c.put('/api/vision/config', json={
            'magpie_base_url': 'ftp://127.0.0.1:34251',
        })
        assert bad.status_code == 400


async def test_image_providers_are_listed_masked_and_keep_their_key():
    async with _client() as c:
        saved = await c.put('/api/vision/config', json={
            'image_providers': [{
                'id': 'local',
                'name': '本机 Magpie',
                'base_url': 'http://127.0.0.1:34251/v1',
                'api_key': 'test-gateway-key',
            }],
        })
        assert saved.status_code == 200
        assert 'test-gateway-key' not in saved.text
        row = saved.json()['image_providers'][0]
        assert row['id'] == 'local'
        assert row['name'] == '本机 Magpie'
        assert row['base_url'] == 'http://127.0.0.1:34251'
        assert row['api_key_set'] is True

        kept = await c.put('/api/vision/config', json={
            'image_providers': [{
                'id': 'local',
                'name': '本机 Magpie',
                'base_url': 'http://127.0.0.1:34251',
                'api_key': '',
            }],
        })
        assert kept.status_code == 200
        assert kept.json()['image_providers'][0]['api_key_set'] is True

        bad_id = await c.put('/api/vision/config', json={
            'image_providers': [{
                'id': 'magpie', 'name': 'x',
                'base_url': 'http://127.0.0.1:1',
            }],
        })
        assert bad_id.status_code == 400


async def test_custom_gateway_prefix_is_accepted_in_the_model_list():
    async with _client() as c:
        await c.put('/api/vision/config', json={
            'image_providers': [{
                'id': 'local', 'name': '本机 Magpie',
                'base_url': 'http://127.0.0.1:34251',
            }],
        })
        models = (await c.get('/api/vision/workbench-models')).json()
        listed = [*models['generation_models'], 'local:gptfree-pool/gpt-image-2']
        put = await c.put('/api/vision/workbench-models', json={
            'generation_models': listed,
        })
        assert put.status_code == 200
        assert 'local:gptfree-pool/gpt-image-2' in put.json()['generation_models']
        unknown = await c.put('/api/vision/workbench-models', json={
            'generation_models': [*listed, 'nosuch:vendor/model'],
        })
        assert unknown.status_code == 400


async def test_changing_provider_url_requires_entering_the_key_again():
    provider = {'id': 'acme', 'base_url': 'https://first.example'}
    async with _client() as c:
        created = await c.put('/api/vision/config', json={
            'image_providers': [{**provider, 'api_key': 'test-only-key'}],
        })
        assert created.status_code == 200
        updated = await c.put('/api/vision/config', json={
            'image_providers': [{**provider, 'base_url': 'https://second.example'}],
        })
        assert updated.status_code == 200
        assert updated.json()['image_providers'][0]['api_key_set'] is False


async def test_deleted_provider_models_are_no_longer_offered():
    selected = 'acme:vendor/model'
    async with _client() as c:
        created = await c.put('/api/vision/config', json={
            'image_providers': [{'id': 'acme', 'base_url': 'https://acme.example'}],
        })
        assert created.status_code == 200
        listed = await c.put('/api/vision/workbench-models', json={
            'generation_models': [selected, 'vendor/model:variant'],
            'default_generation_model': selected,
        })
        assert listed.status_code == 200
        deleted = await c.put('/api/vision/config', json={'image_providers': []})
        assert deleted.status_code == 200
        models = (await c.get('/api/vision/workbench-models')).json()
        assert models['generation_models'] == ['vendor/model:variant']
        assert models['default_generation_model'] == 'vendor/model:variant'


@pytest.mark.parametrize('provider', ['birdsun', 'nano'])
@pytest.mark.parametrize('model', ['demo-image', 'vendor/demo-image'])
async def test_selected_gateway_handles_first_generation_and_retry(
    tmp_path, provider, model,
):
    vision.save_vision_config(
        magpie_base_url='https://default.example',
        extra={
            'birdsun_base': 'https://birdsun.example/v1',
            'birdsun_keys': [_BIRD_A],
            'nano_banana_base': 'https://nano.example',
            'nano_banana_key': _NANO,
        },
    )
    with BytesIO() as buffer:
        Image.new('RGB', (750, 1000), 'white').save(buffer, format='PNG')
        picture = buffer.getvalue()
    encoded = base64.b64encode(picture).decode('ascii')
    calls = []

    def gateway(request):
        calls.append(request.url.host)
        if request.url.host == 'nano.example':
            return Response(200, json={'candidates': [{'content': {'parts': [
                {'inlineData': {'data': encoded}},
            ]}}]})
        return Response(200, json={'data': [{'b64_json': encoded}]})

    async def _stub_brief(ref_path, **_kwargs) -> str:
        assert ref_path.is_file()
        return 'Recompose the product into a full-bleed 3:4 main image.'

    selected = f'{provider}:{model}'
    async with AsyncClient(transport=MockTransport(gateway)) as client:
        first = await generate_ai_3_4_image(
            picture, 'widget-006', model=selected, ai_mode='full_image',
            output_dir=tmp_path, brief_fn=_stub_brief, client=client,
        )
        history = merge_retry_generation_kwargs(RetryRequest(), [Main34Candidate(
            slot_index=1, model=first.model_used, generation_method='ai',
            generation_note=first.generation_note,
        )])
        second = await generate_ai_3_4_image(
            picture, 'widget-006', model=history['ai_models']['1'],
            ai_mode='full_image', output_dir=tmp_path,
            brief_fn=_stub_brief, client=client,
        )
    assert calls == [f'{provider}.example'] * 2
    assert json.loads(first.generation_note)['model'] == selected
    assert history['ai_models']['1'] == selected
    assert first.output_path.is_file()
    assert second.output_path.is_file()


async def test_provider_key_mask_round_trips_by_id_and_url():
    rows = [
        {'id': 'first', 'base_url': 'https://first.example', 'api_key': _BIRD_A},
        {'id': 'second', 'base_url': 'https://second.example', 'api_key': _BIRD_B},
    ]
    async with _client() as c:
        created = await c.put('/api/vision/config', json={'image_providers': rows})
        assert created.status_code == 200
        updated = await c.put('/api/vision/config', json={'image_providers': [
            {**rows[1], 'api_key': '****2222'},
            {**rows[0], 'base_url': 'https://first.example/v1/', 'api_key': '****1111'},
        ]})
        assert updated.status_code == 200
        assert [(row['id'], row['api_key_masked'])
                for row in updated.json()['image_providers']] == [
            ('second', '••••2222'), ('first', '••••1111'),
        ]
        assert _BIRD_A not in updated.text and _BIRD_B not in updated.text
        invalid = await c.put('/api/vision/config', json={'image_providers': [
            {**rows[0], 'base_url': 'https://third.example', 'api_key': '****1111'},
        ]})
        assert invalid.status_code == 400
        saved = await c.get('/api/vision/config')
        assert saved.json()['image_providers'] == updated.json()['image_providers']


async def test_clearing_one_provider_key_keeps_both_provider_rows():
    first = {'id': 'first', 'base_url': 'https://first.example'}
    second = {'id': 'second', 'base_url': 'https://second.example'}
    async with _client() as c:
        created = await c.put('/api/vision/config', json={'image_providers': [
            {**first, 'api_key': _BIRD_A}, {**second, 'api_key': _BIRD_B},
        ]})
        assert created.status_code == 200
        cleared = await c.put('/api/vision/config', json={'image_providers': [
            {**first, 'api_key': None}, second,
        ]})
        assert cleared.status_code == 200
        assert [(row['id'], row['api_key_set'])
                for row in cleared.json()['image_providers']] == [
            ('first', False), ('second', True),
        ]


async def test_gateway_keys_are_saved_masked_kept_and_cleared():
    async with _client() as c:
        put = await c.put(
            '/api/vision/config',
            json={
                'birdsun_api_keys': f'{_BIRD_A}\n {_BIRD_B} \n{_BIRD_A}\n',
                'birdsun_base_url': 'https://birdsun.example/v1/',
                'nano_banana_api_key': _NANO,
                'nano_banana_base_url': 'https://nano.example',
            },
        )
        assert put.status_code == 200, put.text
        body = put.json()
        assert body['birdsun_key_count'] == 2
        assert body['birdsun_api_keys_set'] is True
        assert body['birdsun_base_url'] == 'https://birdsun.example/v1'
        assert body['nano_banana_api_key_set'] is True
        assert body['nano_banana_api_key_masked'].endswith('3333')
        for secret in (_BIRD_A, _BIRD_B, _NANO):
            assert secret not in put.text
        assert vision.get_birdsun_api_keys() == [_BIRD_A, _BIRD_B]
        assert vision.backend_configured('birdsun')
        assert vision.backend_configured('nano')

        # Empty key fields (an untouched form) keep the stored keys.
        keep = await c.put(
            '/api/vision/config',
            json={
                'birdsun_api_keys': '',
                'nano_banana_api_key': '',
                'nano_banana_base_url': 'https://nano2.example',
            },
        )
        assert keep.status_code == 200, keep.text
        assert vision.get_birdsun_api_keys() == [_BIRD_A, _BIRD_B]
        assert vision.get_nano_banana_api_key() == _NANO
        assert vision.get_nano_banana_base() == 'https://nano2.example'

        # An echoed mask also keeps the stored key.
        echo = await c.put(
            '/api/vision/config',
            json={'nano_banana_api_key': body['nano_banana_api_key_masked']},
        )
        assert echo.status_code == 200, echo.text
        assert vision.get_nano_banana_api_key() == _NANO

        # Erasing needs the explicit list.
        cleared = await c.put(
            '/api/vision/config',
            json={'clear_secrets': ['birdsun_api_keys', 'nano_banana_api_key']},
        )
        assert cleared.status_code == 200, cleared.text
        assert cleared.json()['birdsun_api_keys_set'] is False
        assert cleared.json()['nano_banana_api_key_set'] is False
        assert not vision.backend_configured('birdsun')
        assert _stored()['birdsun_base'] == 'https://birdsun.example/v1'


@pytest.mark.parametrize(
    'body',
    [
        {'birdsun_base_url': 'http://birdsun.example'},
        {'nano_banana_base_url': 'ftp://nano.example'},
        {'clear_secrets': ['not-a-secret']},
        {'birdsun_api_keys': 123},
    ],
)
async def test_invalid_gateway_fields_are_400_and_write_nothing(body):
    vision.save_vision_config(kie_api_key='sk-kie-0000')
    before = vision.VISION_CONFIG_PATH.read_bytes()
    async with _client() as c:
        r = await c.put('/api/vision/config', json=body)
    assert r.status_code == 400, r.text
    assert vision.VISION_CONFIG_PATH.read_bytes() == before


async def test_members_cannot_change_gateways_or_model_lists():
    async with _client('member') as c:
        r1 = await c.put(
            '/api/vision/config', json={'nano_banana_api_key': _NANO}
        )
        r2 = await c.put(
            '/api/vision/workbench-models',
            json={'reset_generation': True},
        )
        r3 = await c.get('/api/vision/workbench-models')
    assert r1.status_code == 403
    assert r2.status_code == 403
    assert r3.status_code == 200
    assert not vision.VISION_CONFIG_PATH.exists()


async def test_model_lists_default_to_the_builtins():
    async with _client() as c:
        r = await c.get('/api/vision/workbench-models')
    body = r.json()
    assert body['generation_models'] == builtin_generation_model_ids()
    assert body['review_models'] == list(VERIFIED_REVIEW_MODEL_IDS)
    assert body['customized'] == {'generation': False, 'review': False}
    assert body['default_review_model'] == VERIFIED_REVIEW_MODEL_IDS[0]


async def test_edited_lists_drive_pickers_allow_list_and_defaults():
    gen = ['nano:gemini-nano-banana-2.1', 'acme/image-x']
    review = ['auto/grok-4.7', 'acme/vision-y']
    async with _client() as c:
        r = await c.put(
            '/api/vision/workbench-models',
            json={
                'generation_models': gen,
                'default_generation_model': 'acme/image-x',
                'review_models': review,
                'default_review_model': 'acme/vision-y',
            },
        )
    assert r.status_code == 200, r.text
    assert r.json()['customized'] == {'generation': True, 'review': True}

    # The picker endpoint serves the same lists the server enforces.
    options = all_model_options()
    assert options['generation_models'] == gen
    assert options['default_generation_model'] == 'acme/image-x'
    assert options['review_models'] == review
    assert options['default_review_model'] == 'acme/vision-y'

    # An added reviewer passes the allow-list; a removed built-in no longer.
    reviewer_for_model(None, 'acme/vision-y')
    with pytest.raises(HTTPException) as exc:
        reviewer_for_model(None, VERIFIED_REVIEW_MODEL_IDS[0])
    assert exc.value.status_code == 400


async def test_removing_the_default_falls_back_and_reset_restores():
    async with _client() as c:
        await c.put(
            '/api/vision/workbench-models',
            json={
                'review_models': ['auto/grok-4.7', 'acme/vision-y'],
                'default_review_model': 'acme/vision-y',
            },
        )
        shrunk = await c.put(
            '/api/vision/workbench-models',
            json={'review_models': ['auto/grok-4.7']},
        )
        assert shrunk.json()['default_review_model'] == 'auto/grok-4.7'

        reset = await c.put(
            '/api/vision/workbench-models', json={'reset_review': True}
        )
    assert reset.json()['review_models'] == list(VERIFIED_REVIEW_MODEL_IDS)
    assert reset.json()['customized']['review'] is False
    assert 'workbench_review_models' not in _stored()


@pytest.mark.parametrize(
    ('body', 'needle'),
    [
        ({'generation_models': ['codex/gpt-image-2']}, 'ignores the size'),
        ({'generation_models': ['plain-id']}, 'vendor/model'),
        ({'generation_models': ['birdsun:']}, 'model name missing'),
        ({'generation_models': []}, 'non-empty'),
        ({'review_models': ['auto/glm-5.3']}, 'text-only'),
        ({'review_models': ['nano:foo']}, 'Magpie ids'),
        ({'review_models': ['acme:vendor/review-model']}, 'Magpie ids'),
        ({'default_review_model': 'acme/not-listed'}, 'must be one of'),
        ({'generation_models': ['a/b c']}, 'invalid model id'),
    ],
)
async def test_invalid_model_lists_are_400_and_write_nothing(body, needle):
    async with _client() as c:
        r = await c.put('/api/vision/workbench-models', json=body)
    assert r.status_code == 400, r.text
    assert needle in r.json()['detail']
    assert not vision.VISION_CONFIG_PATH.exists()


def test_registry_ignores_a_corrupt_stored_list():
    vision.VISION_CONFIG_PATH.write_text(
        json.dumps({'workbench_generation_models': 'not-a-list'}),
        encoding='utf-8',
    )
    assert model_registry.generation_ids() == builtin_generation_model_ids()
