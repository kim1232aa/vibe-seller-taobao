"""Profile model discovery for OpenAI/Anthropic-compatible endpoints."""

import httpx
import pytest

from app.ai.profile_models import list_profile_models


def _profile(base_key: str, url: str, key: str, **extra):
    return {
        'backend': 'direct',
        'api_format': 'openai',
        'env': {base_key: url, 'OPENAI_API_KEY': key},
        **extra,
    }


@pytest.mark.asyncio
async def test_lists_openai_compatible_models_without_leaking_key():
    seen = {}

    async def handler(request):
        seen['url'] = str(request.url)
        seen['authorization'] = request.headers.get('authorization')
        return httpx.Response(
            200,
            json={
                'data': [
                    {'id': 'auto/kimi-k3.1-pro', 'name': 'Kimi K3.1 Pro'},
                    {'id': 'auto/glm-5.3'},
                ]
            },
        )

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        result = await list_profile_models(
            _profile(
                'OPENAI_BASE_URL',
                'https://magpie.example/v1',
                'sk-secret',
            ),
            client=client,
        )

    assert seen['url'] == 'https://magpie.example/v1/models'
    assert seen['authorization'] == 'Bearer sk-secret'
    assert result['models'] == [
        {'id': 'auto/kimi-k3.1-pro', 'label': 'Kimi K3.1 Pro'},
        {'id': 'auto/glm-5.3', 'label': 'auto/glm-5.3'},
    ]
    assert result['error'] is None
    assert 'sk-secret' not in str(result)


@pytest.mark.asyncio
async def test_uses_anthropic_headers_and_v1_path():
    seen = {}

    async def handler(request):
        seen['url'] = str(request.url)
        seen['x_api_key'] = request.headers.get('x-api-key')
        return httpx.Response(200, json={'data': [{'id': 'claude-example'}]})

    transport = httpx.MockTransport(handler)
    profile = {
        'backend': 'direct',
        'api_format': 'anthropic',
        'env': {
            'ANTHROPIC_BASE_URL': 'https://api.anthropic.example',
            'ANTHROPIC_AUTH_TOKEN': 'anthropic-secret',
        },
    }
    async with httpx.AsyncClient(transport=transport) as client:
        result = await list_profile_models(profile, client=client)

    assert seen['url'] == 'https://api.anthropic.example/v1/models'
    assert seen['x_api_key'] == 'anthropic-secret'
    assert result['models'] == [
        {'id': 'claude-example', 'label': 'claude-example'}
    ]


@pytest.mark.asyncio
async def test_returns_an_error_without_base_url_or_key():
    profile = {'backend': 'kimi', 'api_format': 'auto', 'env': {}}

    result = await list_profile_models(profile)

    assert result['models'] == []
    assert result['error'] == 'no_base_url'


@pytest.mark.asyncio
async def test_surfaces_endpoint_failure_as_error():
    async def handler(request):
        return httpx.Response(401, json={'error': 'bad key'})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        result = await list_profile_models(
            _profile(
                'OPENAI_BASE_URL',
                'https://magpie.example',
                'sk-secret',
            ),
            client=client,
        )

    assert result['models'] == []
    assert result['error'] == 'http_401'
