import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
import pytest

from app import chatgpt_core_settings, vision
from app.ai import direct_backend, direct_tools
from app.ai.claude_backend_manager import resolve_backend
from app.auth import get_current_user, require_admin
from app.chatgpt_core import openai_backend_api
from app.chatgpt_core.errors import InvalidAccessTokenError
from app.chatgpt_core.openai_backend_api import (
    OpenAIBackendAPI,
    RiskControlError,
    is_risk_control_response,
)
from app.free_studio.chatgpt_pool import POOL_MODEL_ID
from app.main_3_4 import gateway_models
from app.routers import (
    chatgpt_core,
    main_3_4_materials,
    profiles,
    vision as vision_router,
)
from app.schemas.task import TaskAISelection
from app.task_ai_selection import validate_model_profile
from app.utils.captcha import CAPTCHA_AUTO_SOLVE_ENV
from tests.unit.test_chatgpt_core_backend import FakeSession

pytestmark = pytest.mark.unit


@pytest.fixture
def imported_pool(tmp_path, monkeypatch):
    monkeypatch.setattr(vision, 'VISION_CONFIG_PATH', tmp_path / 'vision.json')
    monkeypatch.setattr(chatgpt_core_settings, 'VIBE_SELLER_DIR', tmp_path)
    monkeypatch.setenv('CHATGPT_CORE_DATA_DIR', str(tmp_path / 'pool'))
    monkeypatch.setattr(
        'app.ai.profiles.PROFILES_PATH', tmp_path / 'profiles.json'
    )
    monkeypatch.setattr(gateway_models, 'refresh_gateway_catalog', AsyncMock())
    monkeypatch.setattr(
        main_3_4_materials, 'refresh_gateway_catalog', AsyncMock()
    )
    runtime = chatgpt_core.create_pool_runtime(tmp_path / 'pool', enabled=True)
    monkeypatch.setattr('app.chatgpt_core.runtime._default_runtime', runtime)
    monkeypatch.delenv('CHATGPT_ACCESS_TOKEN', raising=False)
    app = FastAPI()
    app.include_router(chatgpt_core.router)
    app.include_router(profiles.router)
    app.include_router(vision_router.router)
    app.include_router(
        main_3_4_materials.materials_router,
        prefix='/api/stores/{store_id}/main-3-4',
    )
    admin = SimpleNamespace(role='admin')
    app.dependency_overrides[get_current_user] = lambda: admin
    app.dependency_overrides[require_admin] = lambda: admin
    app.dependency_overrides[main_3_4_materials._store] = lambda: None
    with TestClient(app) as client:
        imported = client.post(
            '/api/chatgpt-core/accounts',
            json={
                'items': [
                    {
                        'access_token': 'offline-account-a',
                        'type': 'Plus',
                        'quota': 3,
                    },
                    {
                        'access_token': 'offline-account-b',
                        'type': 'Plus',
                        'quota': 3,
                    },
                ]
            },
        )
        assert imported.status_code == 200
        assert imported.json()['added'] == 2
        first = imported.json()['items'][0]['token_id']
        yield client, runtime, f'chatgpt-pool:{first}'


def test_configured_image_catalog_selects_pool_in_workbench_and_settings(
    imported_pool,
    monkeypatch,
):
    client, _, _ = imported_pool
    monkeypatch.setattr(gateway_models, 'cached_gateway_catalog', lambda: None)
    vision.save_vision_config(
        extra={
            'workbench_generation_models': ['acme/image'],
            'workbench_default_generation_model': 'acme/image',
        }
    )
    for url in (
        '/api/stores/acme/main-3-4/ai-models',
        '/api/vision/workbench-models',
    ):
        response = client.get(url)
        assert response.status_code == 200
        data = response.json()
        assert POOL_MODEL_ID in data['generation_models']
        assert data['generation_pool'] is True
        assert data['default_generation_model'] == 'acme/image'
        assert POOL_MODEL_ID not in data['review_models']


def test_pool_model_can_be_hidden_and_restored_in_workbench_settings(
    imported_pool,
):
    client, _, _ = imported_pool
    url = '/api/vision/workbench-models'
    scoped_url = '/api/stores/acme/main-3-4/ai-models'
    removed = client.put(url, json={'generation_models': ['acme/image']})
    assert removed.status_code == 200
    assert removed.json()['generation_models'] == ['acme/image']
    assert client.get(scoped_url).json()['generation_pool'] is False

    restored = client.put(
        url,
        json={
            'generation_models': ['acme/image', POOL_MODEL_ID],
            'default_generation_model': POOL_MODEL_ID,
        },
    )
    assert restored.status_code == 200
    assert (
        client.get(scoped_url).json()['default_generation_model']
        == POOL_MODEL_ID
    )


def test_chat_picker_lists_imported_accounts_without_account_data(
    imported_pool,
):
    client, _, profile_id = imported_pool
    response = client.get('/api/profiles/chatgpt-pool')
    assert response.status_code == 200
    rows = response.json()['profiles']
    assert len(rows) == 2
    assert profile_id in {row['id'] for row in rows}
    assert all(row['env'] == {'OPENAI_MODEL': 'auto'} for row in rows)
    assert 'offline-account' not in response.text
    models = client.get(f'/api/profiles/{profile_id}/models')
    assert models.status_code == 200
    assert models.json()['models'] == [{'id': 'auto', 'label': 'auto'}]
    assert client.get('/api/profiles/readiness').json() == {'ready': True}


class OfflineTextBackend:
    last_conversation_id = None
    last_parent_message_id = None

    def __init__(self, token):
        self.access_token = token

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()

    def stream_conversation(self, *, model, messages, **_kwargs):
        assert self.access_token == 'offline-account-a'
        assert model == 'auto'
        assert messages[-1] == {'role': 'user', 'content': 'Hello'}
        yield json.dumps({
            'message': {
                'id': 'offline-message-1',
                'author': {'role': 'assistant'},
                'content': {'content_type': 'text', 'parts': ['Offline reply']},
            }
        })


async def test_task_direct_request_uses_chosen_pool_account(
    imported_pool, tmp_path
):
    _, runtime, profile_id = imported_pool
    runtime.backend_factory = OfflineTextBackend
    assert resolve_backend(profile_id) == 'direct'
    selection = TaskAISelection(profile_id=profile_id, model='auto')
    await validate_model_profile(selection.profile_id, selection.model)
    run = direct_backend.DirectApiSession(
        'offline-task', 'Hello', profile_id=profile_id, task_dir=tmp_path
    )
    run._protocol, run._endpoint, run._alternate, run._api_timeout = (
        direct_tools.api_settings(profile_id)
    )
    run._messages.append({'role': 'user', 'content': 'Hello'})
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _: pytest.fail('external HTTP call')
        ),
    ) as client:
        reply = await run._request(client, [])
    assert reply.text == 'Offline reply'


class InvalidTextBackend(OfflineTextBackend):
    def stream_conversation(self, **_kwargs):
        assert self.access_token == 'offline-account-a'
        raise InvalidAccessTokenError('offline account disabled upstream')


async def test_pool_chat_does_not_switch_accounts_on_invalid_token(
    imported_pool, tmp_path
):
    _, runtime, profile_id = imported_pool
    runtime.backend_factory = InvalidTextBackend
    run = direct_backend.DirectApiSession(
        'offline-task', 'Hello', profile_id=profile_id, task_dir=tmp_path
    )
    run._protocol, run._endpoint, run._alternate, run._api_timeout = (
        direct_tools.api_settings(profile_id)
    )
    run._messages.append({'role': 'user', 'content': 'Hello'})
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _: pytest.fail('external HTTP call')
        ),
    ) as client:
        with pytest.raises(direct_backend._RunError, match='号池账号'):
            await run._request(client, [])
    assert runtime.accounts.get_account('offline-account-a')['status'] == '异常'
    assert runtime.accounts.get_account('offline-account-b')['status'] == '正常'


@pytest.mark.parametrize('challenge', ['arkose', 'turnstile'])
def test_chat_and_image_requirements_stop_for_manual_verification(
    challenge, monkeypatch
):
    monkeypatch.delenv(CAPTCHA_AUTO_SOLVE_ENV, raising=False)
    solve_calls = []
    monkeypatch.setattr(
        openai_backend_api,
        'solve_turnstile_token',
        lambda dx, p: solve_calls.append((dx, p)) or 'unexpected-token',
    )
    backend = OpenAIBackendAPI(
        'offline-account',
        config=chatgpt_core.CoreConfig(enabled=True),
        session=FakeSession(),
    )
    with pytest.raises(RiskControlError) as exc_info:
        backend._build_requirements({
            'token': 'offline',
            challenge: {'required': True, 'dx': 'dx-payload'},
        })
    assert challenge in str(exc_info.value)
    assert '人工' in str(exc_info.value)
    assert solve_calls == []


def test_turnstile_auto_solve_runs_only_when_captcha_switch_enabled(
    monkeypatch,
):
    monkeypatch.setenv(CAPTCHA_AUTO_SOLVE_ENV, 'true')
    solve_calls = []
    monkeypatch.setattr(
        openai_backend_api,
        'solve_turnstile_token',
        lambda dx, p: solve_calls.append((dx, p)) or 'solved-turnstile',
    )

    class RequirementsSession(FakeSession):
        def post(self, url, **_kwargs):
            return SimpleNamespace(
                status_code=200,
                headers={},
                text='{}',
                json=lambda: {
                    'token': 'req-token',
                    'turnstile': {'required': True, 'dx': 'dx-value'},
                },
            )

    anon_backend = OpenAIBackendAPI(
        '',
        config=chatgpt_core.CoreConfig(enabled=True, allow_anonymous=True),
        session=RequirementsSession(),
    )
    anon_req = anon_backend._get_chat_requirements()
    assert len(solve_calls) == 1
    assert solve_calls[0][0] == 'dx-value'
    assert solve_calls[0][1]
    assert anon_req.turnstile_token == 'solved-turnstile'
    anon_headers = anon_backend._conversation_headers(
        '/backend-anon/conversation', anon_req
    )
    assert anon_headers['OpenAI-Sentinel-Turnstile-Token'] == 'solved-turnstile'

    auth_backend = OpenAIBackendAPI(
        'offline-account',
        config=chatgpt_core.CoreConfig(enabled=True),
        session=RequirementsSession(),
    )
    auth_req = auth_backend._get_chat_requirements()
    assert solve_calls[1] == ('dx-value', '')
    assert auth_req.turnstile_token == 'solved-turnstile'
    auth_headers = auth_backend._conversation_headers(
        '/backend-api/conversation', auth_req
    )
    assert auth_headers['OpenAI-Sentinel-Turnstile-Token'] == 'solved-turnstile'

    monkeypatch.setattr(
        openai_backend_api, 'solve_turnstile_token', lambda _dx, _p: None
    )
    fallback_req = auth_backend._build_requirements(
        {'token': 'req-token', 'turnstile': {'required': True, 'dx': 'dx-2'}},
        'p-2',
    )
    assert fallback_req.turnstile_token == ''
    assert (
        'OpenAI-Sentinel-Turnstile-Token'
        not in auth_backend._conversation_headers(
            '/backend-api/conversation', fallback_req
        )
    )

    with pytest.raises(RiskControlError, match='arkose'):
        auth_backend._build_requirements({
            'token': 'req-token',
            'arkose': {'required': True},
        })


def test_cloudflare_challenge_header_requires_manual_verification():
    response = httpx.Response(403, headers={'CF-Mitigated': 'challenge'})
    assert is_risk_control_response(response)
