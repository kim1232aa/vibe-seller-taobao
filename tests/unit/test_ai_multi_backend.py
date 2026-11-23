"""Multi-backend routing: profiles, validation, readiness, manager dispatch.

Covers the integration layer that connects KimiSession / DirectApiSession
to the existing task pipeline without breaking ClaudeCodeBackend paths.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from app.ai import ai_readiness
from app.ai.ai_readiness import engine_availability
from app.ai.claude_backend_manager import (
    ClaudeCodeBackend,
    resolve_backend,
)
from app.ai.profile_validation import (
    ProfileValidationResult,
    validate_profile_env,
)
from app.ai.profiles import ProfileManager
from app.env_options import Options

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _isolated_profiles(tmp_path):
    with patch('app.ai.profiles.PROFILES_PATH', tmp_path / 'profiles.json'):
        yield


# ── ProfileManager backend / api_format persistence ──────────────


class TestProfileBackendFields:
    def test_create_with_backend_and_api_format(self):
        p = ProfileManager.create_profile(
            'direct-oai',
            'Direct OpenAI',
            {'ANTHROPIC_BASE_URL': 'https://example.com/v1'},
            backend='direct',
            api_format='openai',
        )
        assert p['backend'] == 'direct'
        assert p['api_format'] == 'openai'
        stored = ProfileManager.get_profile('direct-oai')
        assert stored['backend'] == 'direct'
        assert stored['api_format'] == 'openai'

    def test_create_without_backend_defaults_auto(self):
        ProfileManager.create_profile('bare', 'Bare', {})
        assert ProfileManager.get_backend('bare') == 'auto'
        assert ProfileManager.get_api_format('bare') == 'auto'

    def test_get_backend_missing_profile(self):
        assert ProfileManager.get_backend('no-such') == 'auto'

    def test_update_backend(self):
        ProfileManager.create_profile('upd', 'Upd', {})
        ProfileManager.update_profile('upd', {'backend': 'kimi'})
        assert ProfileManager.get_backend('upd') == 'kimi'

    def test_invalid_backend_rejected(self):
        with pytest.raises(ValueError):
            ProfileManager.create_profile('bad', 'Bad', {}, backend='invalid')

    def test_invalid_api_format_rejected(self):
        with pytest.raises(ValueError):
            ProfileManager.create_profile('bad2', 'Bad2', {}, api_format='grpc')


# ── Validation extensions ────────────────────────────────────────


class TestValidationExtensions:
    async def test_openai_format_probes_chat_completions(self):
        captured = {}

        def handler(request):
            captured['url'] = str(request.url)
            return httpx.Response(
                200,
                json={'choices': [{'message': {'content': 'pong'}}]},
            )

        env = {
            'ANTHROPIC_BASE_URL': 'https://gw.example.com/v1',
            'ANTHROPIC_AUTH_TOKEN': 'sk-test',
            'ANTHROPIC_MODEL': 'test-model',
        }
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        ) as c:
            result = await validate_profile_env(
                env, api_format='openai', client=c
            )
        assert result.ok
        assert '/v1/chat/completions' in captured['url']

    async def test_auto_falls_back_to_openai_on_404(self):
        calls = []

        def handler(request):
            calls.append(str(request.url))
            if '/messages' in str(request.url):
                return httpx.Response(404, text='not found')
            return httpx.Response(
                200,
                json={'choices': [{'message': {'content': 'ok'}}]},
            )

        env = {
            'ANTHROPIC_BASE_URL': 'https://gw.example.com',
            'ANTHROPIC_AUTH_TOKEN': 'sk-test',
            'ANTHROPIC_MODEL': 'm',
        }
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        ) as c:
            result = await validate_profile_env(
                env, api_format='auto', client=c
            )
        assert result.ok
        assert len(calls) == 2
        assert '/chat/completions' in calls[1]

    async def test_kimi_no_url_checks_binary(self):
        with patch(
            'app.ai.profile_validation.kimi_binary_available',
            return_value=True,
        ):
            result = await validate_profile_env({}, backend='kimi')
        assert result.ok

    async def test_kimi_no_url_no_binary_fails(self):
        with patch(
            'app.ai.profile_validation.kimi_binary_available',
            return_value=False,
        ):
            result = await validate_profile_env({}, backend='kimi')
        assert not result.ok
        assert result.code == 'missing_cli'

    async def test_anthropic_strict_unchanged(self):
        """Default (no api_format) still rejects OpenAI-shaped 200."""

        def handler(request):
            return httpx.Response(
                200, json={'choices': [{'message': {'content': 'hi'}}]}
            )

        env = {
            'ANTHROPIC_BASE_URL': 'https://example.com/anthropic',
            'ANTHROPIC_AUTH_TOKEN': 'tok',
            'ANTHROPIC_MODEL': 'm',
        }
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        ) as c:
            result = await validate_profile_env(env, client=c)
        assert not result.ok
        assert result.code == 'protocol'


# ── Readiness / engine availability ──────────────────────────────


class TestEngineAvailability:
    async def test_engine_availability_shape(self):
        with (
            patch(
                'app.ai.ai_readiness.claude_binary_available',
                return_value=False,
            ),
            patch(
                'app.ai.ai_readiness.kimi_binary_available',
                return_value=True,
            ),
        ):
            engines = await engine_availability()
        assert engines == {
            'claude_cli': False,
            'kimi_cli': True,
            'direct_api': True,
        }

    async def test_ai_ready_with_kimi_logged_in(self):
        ai_readiness.reset()
        try:
            with (
                patch.object(ai_readiness, '_claude_logged_in', False),
                patch.object(ai_readiness, '_kimi_logged_in', True),
                patch.object(
                    ai_readiness, '_other_ai_configured', return_value=False
                ),
            ):
                assert await ai_readiness.ai_ready() is True
        finally:
            ai_readiness.reset()


# ── Manager session dispatch ─────────────────────────────────────


class TestManagerDispatch:
    def test_resolve_backend_explicit_direct(self):
        ProfileManager.create_profile('d', 'D', {}, backend='direct')
        assert resolve_backend('d') == 'direct'

    def test_resolve_backend_explicit_kimi(self):
        ProfileManager.create_profile('k', 'K', {}, backend='kimi')
        assert resolve_backend('k') == 'kimi'

    def test_resolve_backend_auto_no_claude_with_url(self):
        ProfileManager.create_profile(
            'a',
            'A',
            {
                'ANTHROPIC_BASE_URL': 'https://gw.example.com',
                'ANTHROPIC_AUTH_TOKEN': 'sk-x',
                'ANTHROPIC_MODEL': 'm',
            },
        )
        with patch(
            'app.ai.claude_backend_manager.claude_binary_available',
            return_value=False,
        ):
            assert resolve_backend('a') == 'direct'

    def test_resolve_backend_auto_claude_present(self):
        ProfileManager.create_profile('c', 'C', {})
        with patch(
            'app.ai.claude_backend_manager.claude_binary_available',
            return_value=True,
        ):
            assert resolve_backend('c') == 'claude'

    def test_resolve_backend_mock_cli_overrides(self):
        ProfileManager.create_profile('m', 'M', {}, backend='direct')
        with patch.object(Options.MOCK_CLI, 'get', return_value='mock.py'):
            assert resolve_backend('m') == 'claude'


# ── is_process_alive for DirectApiSession ────────────────────────


class TestDirectAlive:
    def test_direct_session_alive_via_task(self):
        mgr = ClaudeCodeBackend()
        loop = asyncio.new_event_loop()
        try:
            task = loop.create_future()
            session = SimpleNamespace(
                _proc=None,
                _task=task,
                _stopping=False,
                running=True,
            )
            mgr._sessions['t1'] = session
            assert mgr.is_process_alive('t1') is True
            task.set_result(None)
            assert mgr.is_process_alive('t1') is False
        finally:
            loop.close()

    def test_direct_session_stopping_not_alive(self):
        mgr = ClaudeCodeBackend()
        loop = asyncio.new_event_loop()
        try:
            task = loop.create_future()
            session = SimpleNamespace(
                _proc=None,
                _task=task,
                _stopping=True,
                running=False,
            )
            mgr._sessions['t2'] = session
            assert mgr.is_process_alive('t2') is False
        finally:
            loop.close()


# ── approve_plan / reject_plan respect session return ────────────


class TestApproveReject:
    async def test_approve_returns_false_for_kimi(self):
        mgr = ClaudeCodeBackend()
        session = AsyncMock()
        session.running = True
        session.approve_plan = AsyncMock(return_value=False)
        mgr._sessions['t'] = session
        assert await mgr.approve_plan('t') is False

    async def test_approve_returns_true_for_agent(self):
        mgr = ClaudeCodeBackend()
        session = AsyncMock()
        session.running = True
        session.approve_plan = AsyncMock(return_value=None)
        mgr._sessions['t'] = session
        assert await mgr.approve_plan('t') is True

    async def test_reject_returns_false_for_kimi(self):
        mgr = ClaudeCodeBackend()
        session = AsyncMock()
        session.running = True
        session.reject_plan = AsyncMock(return_value=False)
        mgr._sessions['t'] = session
        assert await mgr.reject_plan('t', 'fix') is False


# ── Router: GET /api/profiles/engines ────────────────────────────


class TestEnginesEndpoint:
    @pytest.mark.asyncio
    async def test_engines_endpoint(self, authenticated_client):
        with (
            patch(
                'app.ai.ai_readiness.claude_binary_available',
                return_value=False,
            ),
            patch(
                'app.ai.ai_readiness.kimi_binary_available',
                return_value=False,
            ),
        ):
            r = await authenticated_client.get('/api/profiles/engines')
        assert r.status_code == 200
        body = r.json()
        assert body['claude_cli'] is False
        assert body['kimi_cli'] is False
        assert body['direct_api'] is True

    @pytest.mark.asyncio
    async def test_create_profile_with_backend_roundtrip(
        self, authenticated_client
    ):
        r = await authenticated_client.post(
            '/api/profiles',
            json={
                'id': 'rt-direct',
                'name': 'RT Direct',
                'env': {},
                'backend': 'direct',
                'api_format': 'openai',
            },
        )
        assert r.status_code == 200
        data = r.json()
        assert data['backend'] == 'direct'
        assert data['api_format'] == 'openai'

    @pytest.mark.asyncio
    async def test_validate_passes_backend_and_format(
        self, authenticated_client, monkeypatch
    ):
        seen = {}

        async def fake_probe(env, **kwargs):
            seen.update(kwargs)
            return ProfileValidationResult(ok=True)

        monkeypatch.setattr(
            'app.routers.profiles.validate_profile_env', fake_probe
        )
        r = await authenticated_client.post(
            '/api/profiles/validate',
            json={
                'env': {},
                'backend': 'kimi',
                'api_format': 'auto',
            },
        )
        assert r.status_code == 200
        assert seen.get('backend') == 'kimi'
