import asyncio
import json
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from app import custom_mcp, task_runner, task_runner_context, telemetry_tasks
from app.ai import (
    claude_backend,
    claude_backend_manager,
    claude_backend_persist,
    claude_backend_stream,
    direct_backend,
    kimi_backend,
    launch_artifacts,
    profiles,
)
from app.models.task import Task
from app.routers import tasks_conversation
from app.task_states import TaskStatus
from app.telemetry_tasks import drain_terminal_emits
from app.workspace.manager import workspace_manager

pytestmark = pytest.mark.unit


@pytest.fixture
def configured_profiles(monkeypatch, tmp_path):
    monkeypatch.setattr(profiles, 'PROFILES_PATH', tmp_path / 'profiles.json')
    manager = profiles.ProfileManager
    manager.create_profile(
        'example-direct',
        'Example Direct',
        {
            'OPENAI_BASE_URL': 'https://example.com/gateway/v1',
            'OPENAI_MODEL': 'example-default',
        },
        backend='direct',
        api_format='openai',
    )
    manager.create_profile('example-other', 'Example Other', {})


@pytest.fixture
def isolated_runner(monkeypatch, async_db_session):
    maker = async_sessionmaker(async_db_session.bind, expire_on_commit=False)
    for module in (
        task_runner,
        task_runner_context,
        custom_mcp,
        direct_backend,
        claude_backend_persist,
        claude_backend_stream,
        telemetry_tasks,
    ):
        monkeypatch.setattr(module, 'async_session', maker)
    monkeypatch.setattr(
        tasks_conversation.workspace_manager,
        'prepare_task_workspace',
        AsyncMock(),
    )
    monkeypatch.setattr(
        tasks_conversation, 'refresh_token_if_needed', AsyncMock()
    )
    return maker


async def _create(client, **selection):
    response = await client.post(
        '/api/tasks',
        json={'title': 'Example task', 'defer_start': True, **selection},
    )
    assert response.status_code == 200, response.text
    return response.json()


async def test_create_persists_its_own_model_not_profile_default(
    authenticated_client,
    configured_profiles,
):
    one = await _create(
        authenticated_client,
        profile_id='example-direct',
        model='example/large',
    )
    two = await _create(authenticated_client, profile_id='example-direct')
    response = await authenticated_client.get(f'/api/tasks/{one["id"]}')
    assert response.json()['ai_profile_id'] == 'example-direct'
    assert response.json().get('ai_model') == 'example/large'
    assert two.get('ai_model') is None
    env = profiles.ProfileManager.get_env_for_profile('example-direct')
    assert env['OPENAI_MODEL'] == 'example-default'


@pytest.mark.parametrize('method', ['create', 'message', 'retry'])
async def test_bad_model_is_rejected_before_mutating_the_task(
    authenticated_client,
    configured_profiles,
    isolated_runner,
    monkeypatch,
    method,
):
    launch = AsyncMock()
    monkeypatch.setattr(tasks_conversation, '_spawn_followup_agent', launch)
    monkeypatch.setattr(tasks_conversation, 'schedule_or_run', launch)
    model = {'profile_id': 'example-direct', 'model': '--other=value'}
    create = {'title': 'Example task', 'defer_start': True, **model}
    if method == 'create':
        result = await authenticated_client.post('/api/tasks', json=create)
    else:
        task_id = (await _create(authenticated_client))['id']
        path = 'messages' if method == 'message' else 'retry'
        result = await authenticated_client.post(
            f'/api/tasks/{task_id}/{path}',
            json={'content': 'Follow-up', **model},
        )
        assert not (
            await authenticated_client.get(f'/api/tasks/{task_id}/messages')
        ).json()
    assert result.status_code == 422
    assert launch.await_count == 0


async def test_model_override_requires_a_configured_profile(
    authenticated_client,
    configured_profiles,
):
    response = await authenticated_client.post(
        '/api/tasks',
        json={
            'title': 'Example task',
            'defer_start': True,
            'profile_id': 'not-configured',
            'model': 'example-other',
        },
    )
    assert response.status_code == 422


async def test_model_switch_with_same_profile_drops_previous_session(
    authenticated_client,
    configured_profiles,
    isolated_runner,
    async_db_session,
    monkeypatch,
):
    spawn = AsyncMock()
    monkeypatch.setattr(tasks_conversation, '_spawn_followup_agent', spawn)
    task_id = (
        await _create(
            authenticated_client,
            profile_id='example-direct',
            model='example/a',
        )
    )['id']
    task = await async_db_session.get(Task, task_id)
    task.status = TaskStatus.COMPLETED
    task.session_id = 'example-session'
    await async_db_session.commit()

    response = await authenticated_client.post(
        f'/api/tasks/{task_id}/messages',
        json={'content': 'Follow-up', 'model': 'example/b'},
    )
    assert response.status_code == 200, response.text
    assert response.json().get('model') == 'example/b'
    stored = (await authenticated_client.get(f'/api/tasks/{task_id}')).json()
    assert stored['ai_profile_id'] == 'example-direct'
    assert stored.get('ai_model') == 'example/b'
    assert stored['session_id'] is None
    assert spawn.call_args.kwargs['resume'] is False


@pytest.mark.parametrize(
    ('selection', 'expected_profile', 'expected_model'),
    [
        ({}, 'example-direct', 'example/a'),
        ({'model': None}, 'example-direct', None),
        ({'profile_id': 'example-other'}, 'example-other', None),
    ],
)
async def test_retry_resolves_selection_against_this_task(
    authenticated_client,
    configured_profiles,
    monkeypatch,
    selection,
    expected_profile,
    expected_model,
):
    monkeypatch.setattr(
        tasks_conversation.workspace_manager,
        'prepare_task_workspace',
        AsyncMock(),
    )
    monkeypatch.setattr(tasks_conversation, 'schedule_or_run', AsyncMock())
    task_id = (
        await _create(
            authenticated_client,
            profile_id='example-direct',
            model='example/a',
        )
    )['id']
    response = await authenticated_client.post(
        f'/api/tasks/{task_id}/retry',
        json=selection,
    )
    assert response.status_code == 200, response.text
    stored = (await authenticated_client.get(f'/api/tasks/{task_id}')).json()
    assert stored['ai_profile_id'] == expected_profile
    assert stored['ai_model'] == expected_model


async def test_direct_backend_sends_task_model_to_selected_endpoint(
    configured_profiles,
    isolated_runner,
    monkeypatch,
    tmp_path,
    test_task,
):
    requests = []

    def provider(request):
        requests.append((
            str(request.url),
            json.loads(request.content)['model'],
        ))
        return httpx.Response(
            200, json={'choices': [{'message': {'content': 'Example reply'}}]}
        )

    bridge = AsyncMock()
    bridge.start.return_value = []
    monkeypatch.setattr(direct_backend, '_McpBridge', lambda *_a, **_k: bridge)
    session = direct_backend.DirectApiSession(
        test_task.id,
        'Example prompt',
        profile_id='example-direct',
        model_override='example/alternative[1m]',
        task_dir=tmp_path,
        transport=httpx.MockTransport(provider),
    )
    await session.start()
    await session.done.wait()
    await drain_terminal_emits()
    assert requests == [
        (
            'https://example.com/gateway/v1/chat/completions',
            'example/alternative',
        )
    ]
    assert session._result_text == 'Example reply'


async def test_task_row_model_reaches_the_provider_end_to_end(
    authenticated_client,
    configured_profiles,
    isolated_runner,
    monkeypatch,
    tmp_path,
):
    """Create via the real route, then run the real direct session.

    The task row's ``ai_model`` — not the profile default — is what
    the provider is asked for.
    """
    created = await _create(
        authenticated_client, profile_id='example-direct', model='task/chosen'
    )
    assert created['ai_model'] == 'task/chosen'
    requests = []

    def provider(request):
        requests.append(json.loads(request.content)['model'])
        return httpx.Response(
            200,
            json={'choices': [{'message': {'content': 'Example reply'}}]},
        )

    bridge = AsyncMock()
    bridge.start.return_value = []
    monkeypatch.setattr(direct_backend, '_McpBridge', lambda *_a, **_k: bridge)
    async with isolated_runner() as db:
        task = await db.get(Task, created['id'])
        session = direct_backend.DirectApiSession(
            task.id,
            'Example prompt',
            profile_id=task.ai_profile_id,
            model_override=task.ai_model,
            task_dir=tmp_path,
            transport=httpx.MockTransport(provider),
        )
    await session.start()
    await asyncio.wait_for(session.done.wait(), 30)
    await drain_terminal_emits()
    assert requests == ['task/chosen']
    assert session._result_text == 'Example reply'


async def test_stale_session_cannot_write_its_id_after_a_model_switch(
    authenticated_client,
    configured_profiles,
    isolated_runner,
    async_db_session,
    monkeypatch,
):
    """A process of the PREVIOUS model that finishes late must not
    re-attach its session id to a task that has since switched models.

    Drives the real ``ClaudeCodeBackend.run()`` with a held session,
    switches the task's model while it is still running, then lets the
    old session finish and reads the task row back.
    """
    task_id = (
        await _create(
            authenticated_client, profile_id='example-direct', model='example/a'
        )
    )['id']

    class _HeldSession:
        """Minimal stand-in for an agent session (start/stop/done),
        shaped like ``test_claude_backend_resume_retry._FakeSession``."""

        def __init__(self, task_id, prompt, **kwargs):
            self.task_id = task_id
            self.prompt = prompt
            self.profile_id = kwargs['profile_id']
            self.model_override = kwargs.get('model_override')
            self.running = True
            self.session_id: str | None = None
            self.resume_session_id: str | None = None
            self.done = asyncio.Event()
            self.release = asyncio.Event()
            self._task: asyncio.Task | None = None
            self._catalog_read = False
            self._loaded_skills: set[str] = set()

        async def start(self):
            self._task = asyncio.create_task(self._body())

        async def _body(self):
            await self.release.wait()
            self.session_id = 'old-model-session'
            self.running = False
            self.done.set()

        async def stop(self):
            self.running = False

    async def _none(*_a, **_k):
        return None

    async def _no_exclusions(*_a):
        return set()

    backend = tasks_conversation.agent_manager
    mgr = claude_backend_manager
    released = asyncio.Event()
    orig_release = backend._slots.release

    def _on_release():
        orig_release()
        released.set()

    monkeypatch.setattr(backend._slots, 'release', _on_release)
    monkeypatch.setattr(
        tasks_conversation, '_spawn_followup_agent', AsyncMock()
    )
    monkeypatch.setattr(mgr, '_session_class', lambda _p: _HeldSession)
    monkeypatch.setattr(mgr.skills_sync, 'wait_deps_ready', _none)
    monkeypatch.setattr(mgr, '_ads_skill_exclusions', _no_exclusions)
    monkeypatch.setattr(mgr.workspace_manager, 'prepare_task_workspace', _none)
    monkeypatch.setattr(mgr, 'async_session', isolated_runner)

    try:
        assert await backend.run(
            task_id,
            'Example prompt',
            profile_id='example-direct',
            model_override='example/a',
        )
        held = backend._sessions[task_id]

        async with isolated_runner() as db:
            task = await db.get(Task, task_id)
            task.session_id = 'old-model-session'
            await db.commit()
        switched = await authenticated_client.post(
            f'/api/tasks/{task_id}/messages',
            json={'content': 'Follow-up', 'model': 'example/b'},
        )
        assert switched.status_code == 200, switched.text

        # Let the old (previous-model) session finish normally so its
        # _release_on_done callback runs with a non-empty session_id.
        held.release.set()
        await asyncio.wait_for(held.done.wait(), 5)
        await asyncio.wait_for(released.wait(), 5)
        assert backend._in_flight == 0
    finally:
        held = backend._sessions.pop(task_id, None)
        if held is not None:
            held.release.set()
            if held._task and not held._task.done():
                held._task.cancel()

    stored = (await authenticated_client.get(f'/api/tasks/{task_id}')).json()
    assert stored['ai_model'] == 'example/b'
    assert stored['session_id'] is None


async def test_persist_session_id_ignores_stale_model_session(
    authenticated_client,
    configured_profiles,
    isolated_runner,
    tmp_path,
):
    """Even an early init _persist_session_id from an old model must not
    attach a session id once the task switched to another model."""
    task_id = (
        await _create(
            authenticated_client, profile_id='example-direct', model='example/b'
        )
    )['id']
    stale = claude_backend.AgentSession(
        task_id,
        'Example prompt',
        profile_id='example-direct',
        model_override='example/a',
        task_dir=tmp_path,
    )
    await stale._persist_session_id('stale-init-session')

    stored = (await authenticated_client.get(f'/api/tasks/{task_id}')).json()
    assert stored['ai_model'] == 'example/b'
    assert stored['session_id'] is None


async def test_message_can_clear_model_or_drop_it_on_provider_switch(
    authenticated_client,
    configured_profiles,
    isolated_runner,
    async_db_session,
    monkeypatch,
):
    spawn = AsyncMock()
    monkeypatch.setattr(tasks_conversation, '_spawn_followup_agent', spawn)
    task_id = (
        await _create(
            authenticated_client, profile_id='example-direct', model='example/a'
        )
    )['id']
    task = await async_db_session.get(Task, task_id)
    task.status = TaskStatus.COMPLETED
    await async_db_session.commit()

    cleared = await authenticated_client.post(
        f'/api/tasks/{task_id}/messages',
        json={'content': 'Use default', 'model': None},
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()['model'] is None
    assert (await authenticated_client.get(f'/api/tasks/{task_id}')).json()[
        'ai_model'
    ] is None

    # Set a model again, then switch provider without passing model:
    # the previous provider's model must not leak onto the new provider.
    await authenticated_client.post(
        f'/api/tasks/{task_id}/messages',
        json={'content': 'Pin model', 'model': 'example/c'},
    )
    switched = await authenticated_client.post(
        f'/api/tasks/{task_id}/messages',
        json={'content': 'Switch provider', 'profile_id': 'example-other'},
    )
    assert switched.status_code == 200, switched.text
    stored = (await authenticated_client.get(f'/api/tasks/{task_id}')).json()
    assert stored['ai_profile_id'] == 'example-other'
    assert stored['ai_model'] is None


def test_claude_session_applies_model_override_to_env_and_settings(
    configured_profiles,
    monkeypatch,
    tmp_path,
):
    class _Spawned(Exception):
        pass

    captured = []

    async def fake_exec(*cmd, **kw):
        captured.append((list(cmd), kw))
        raise _Spawned

    async def _noop(*_a, **_kw):
        return None

    profiles.ProfileManager.create_profile(
        'example-claude',
        'Example Claude',
        {'ANTHROPIC_MODEL': 'profile-claude-default'},
    )
    monkeypatch.setattr(asyncio, 'create_subprocess_exec', fake_exec)
    monkeypatch.setenv('MOCK_CLI', '')
    monkeypatch.setattr('app.ai.claude_backend_utils.VIBE_SELLER_DIR', tmp_path)
    monkeypatch.setattr(workspace_manager, 'ensure_init', _noop, raising=False)
    monkeypatch.setattr(
        launch_artifacts, 'apply_agent_venv_path', lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        claude_backend, 'load_launch_servers', AsyncMock(return_value={})
    )
    task_dir = tmp_path / 'task'
    task_dir.mkdir()
    session = claude_backend.AgentSession(
        'task-claude-1',
        'Example prompt',
        profile_id='example-claude',
        model_override='claude-override-id',
        task_dir=task_dir,
    )
    session._register_vibe_seller_mcp = _noop
    with pytest.raises(_Spawned):
        asyncio.run(session.start())
    (cmd, kw) = captured[0]
    assert kw['env']['ANTHROPIC_MODEL'] == 'claude-override-id'
    settings_path = cmd[cmd.index('--settings') + 1]
    with open(settings_path, encoding='utf-8') as f:
        settings = json.loads(f.read())
    assert settings['env']['ANTHROPIC_MODEL'] == 'claude-override-id'
    assert (
        profiles.ProfileManager.get_env_for_profile('example-claude')[
            'ANTHROPIC_MODEL'
        ]
        == 'profile-claude-default'
    )


def test_kimi_session_passes_model_override_flag_and_env(
    configured_profiles,
    monkeypatch,
    tmp_path,
):
    profiles.ProfileManager.create_profile(
        'example-kimi',
        'Example Kimi',
        {'KIMI_MODEL': 'kimi-profile-default'},
        backend='kimi',
    )
    monkeypatch.setattr(
        kimi_backend, 'apply_agent_venv_path', lambda *_a, **_k: None
    )
    monkeypatch.setattr(kimi_backend, 'create_token', lambda *_a, **_k: 'tok')
    monkeypatch.setattr(kimi_backend, 'resolve_kimi_binary', lambda: 'kimi')
    ws = tmp_path / 'kimi-task'
    session = kimi_backend.KimiSession(
        'task-kimi-1',
        'Example prompt',
        profile_id='example-kimi',
        model_override='kimi-override-id',
        task_dir=ws,
    )
    cmd, env = session._prepare_launch(ws)
    assert cmd[cmd.index('--model') + 1] == 'kimi-override-id'
    assert env['KIMI_MODEL'] == 'kimi-override-id'
    assert (
        profiles.ProfileManager.get_env_for_profile('example-kimi')[
            'KIMI_MODEL'
        ]
        == 'kimi-profile-default'
    )
