"""Offline direct-session tests exercising requests, tools, and task state."""

import asyncio
import json
import os
import sys
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app import (
    attachment_markdown,
    platform,
    schedule_plan_review,
    telemetry_tasks,
)
from app.ai import (
    claude_backend_persist,
    claude_backend_stream,
    direct_backend,
    direct_tools,
    question_policy,
)
from app.ai.profiles import ProfileManager
from app.env_options import Options
from app.events.bus import event_bus
from app.models.task import Task
from app.models.task_message import TaskMessage
from app.task_states import TaskStatus

pytestmark = pytest.mark.unit

_ANTHROPIC_ENV = {
    'ANTHROPIC_BASE_URL': 'https://example.com/gateway/',
    'ANTHROPIC_AUTH_TOKEN': 'test-bearer',
    'ANTHROPIC_MODEL': 'test-anthropic[1M]',
}
_OPENAI_ENV = {
    'OPENAI_BASE_URL': 'http://example.com/gateway/v1/',
    'OPENAI_API_KEY': 'test-openai-key',
    'OPENAI_MODEL': 'test-openai[1m]',
}
_RESULT_TOOL = 'vibe_seller_set_task_result'
_READ_MCP_TOOL = 'vibe_seller_list_stores'


@pytest.mark.parametrize('has_git_bash', [True, False])
def test_shell_launch_ignores_wsl_aliases(tmp_path, monkeypatch, has_git_bash):
    system_bash = tmp_path / 'System32' / 'bash.exe'
    store_bash = tmp_path / 'WindowsApps' / 'bash.exe'
    git_bash = tmp_path / 'Git usr' / 'bin' / 'bash.exe'
    for bash in (system_bash, store_bash, git_bash):
        bash.parent.mkdir(parents=True)
        bash.touch(mode=0o755)
    path = [store_bash.parent, system_bash.parent]
    if has_git_bash:
        path.append(git_bash.parent)
    monkeypatch.setenv('PATH', os.pathsep.join(map(str, path)))
    monkeypatch.setattr(platform, 'IS_WINDOWS', True)
    monkeypatch.setattr(direct_tools, 'IS_WINDOWS', True)
    monkeypatch.setattr(direct_tools, 'apply_agent_venv_path', lambda *_: None)
    monkeypatch.setenv('COMSPEC', 'cmd.exe')

    argv, env = direct_tools._shell_launch('echo hello', 'task-test', None)

    if has_git_bash:
        assert argv == [str(git_bash), '-c', 'echo hello']
        assert env['PATH'].split(os.pathsep)[0] == str(git_bash.parent)
    else:
        assert argv == ['cmd.exe', '/d', '/c', 'echo hello']


def _mcp_definition(name):
    return {
        'name': name,
        'description': 'Test tool',
        'inputSchema': {'type': 'object', 'properties': {}},
    }


class FakeMcp:
    def __init__(self):
        self.start = AsyncMock(
            return_value=[
                _mcp_definition(_RESULT_TOOL),
                _mcp_definition(_READ_MCP_TOOL),
                _mcp_definition('other_tool'),
            ]
        )
        self.call_tool = AsyncMock(return_value='{"ok": true}')
        self.close = AsyncMock()


@pytest.fixture
async def harness(monkeypatch, tmp_path, async_db_session, test_task):
    maker = async_sessionmaker(async_db_session.bind, expire_on_commit=False)
    for module in (
        direct_backend,
        claude_backend_persist,
        claude_backend_stream,
        attachment_markdown,
        question_policy,
        schedule_plan_review,
        telemetry_tasks,
    ):
        monkeypatch.setattr(module, 'async_session', maker)
    bus = AsyncMock()
    monkeypatch.setattr(event_bus, 'emit', bus)
    bridge = FakeMcp()
    monkeypatch.setattr(direct_backend, '_McpBridge', lambda *a, **kw: bridge)
    work = tmp_path / 'task'
    work.mkdir()
    sessions = []

    def make(handler, *, env=None, api_format='anthropic', **kwargs):
        monkeypatch.setattr(
            ProfileManager,
            'get_env_for_profile',
            lambda _: env or _ANTHROPIC_ENV,
        )
        monkeypatch.setattr(
            ProfileManager, 'get_profile', lambda _: {'api_format': api_format}
        )
        session = direct_backend.DirectApiSession(
            test_task.id,
            'Do the task.',
            task_dir=work,
            transport=httpx.MockTransport(handler),
            **kwargs,
        )
        sessions.append(session)
        return session

    yield make, maker, work, bridge, bus
    for session in sessions:
        await session.stop()
    await telemetry_tasks.drain_terminal_emits()


def _read_request(request):
    assert request.method == 'POST'
    return json.loads(request.content)


def _text(text):
    return {'type': 'text', 'text': text}


def _tool(call_id, name, args):
    return {'type': 'tool_use', 'id': call_id, 'name': name, 'input': args}


def _anthropic(*blocks):
    return httpx.Response(
        200,
        json={'type': 'message', 'role': 'assistant', 'content': list(blocks)},
    )


def _openai(**message):
    return httpx.Response(
        200, json={'choices': [{'message': {'role': 'assistant', **message}}]}
    )


def _function(call_id, name, args):
    return {
        'type': 'function',
        'id': call_id,
        'function': {'name': name, 'arguments': json.dumps(args)},
    }


async def _done(session):
    await asyncio.wait_for(session.done.wait(), 8)
    assert not session.running


async def test_anthropic_workspace_and_mcp_loop_persists_events(harness):
    make, maker, work, bridge, bus = harness
    (work / 'input.txt').write_text(
        'first\n选中这行\nthird\n', encoding='utf-8'
    )
    requests = []
    thought = {'type': 'thinking', 'thinking': 'Working', 'signature': 'test'}

    def provider(request):
        assert request.url == 'https://example.com/gateway/v1/messages'
        assert request.headers['authorization'] == 'Bearer test-bearer'
        assert request.headers['anthropic-version'] == '2023-06-01'
        body = _read_request(request)
        assert body['model'] == 'test-anthropic'
        assert body['system'] == 'Store context'
        tools = {tool['name']: tool for tool in body['tools']}
        assert tools[_RESULT_TOOL]['input_schema']['type'] == 'object'
        assert 'other_tool' not in tools
        requests.append(body)
        match len(requests):
            case 1:
                return _anthropic(
                    thought,
                    _tool(
                        'r',
                        'Read',
                        {'path': 'input.txt', 'line_offset': 2, 'n_lines': 1},
                    ),
                )
            case 2:
                assert body['messages'][-2]['content'][0] == thought
                read = body['messages'][-1]['content'][0]
                assert (
                    read['tool_use_id'] == 'r' and '选中这行' in read['content']
                )
                assert 'first' not in read['content']
                return _anthropic(
                    _tool(
                        'w', 'Write', {'path': 'report.txt', 'content': '草稿'}
                    ),
                    _tool(
                        'e',
                        'Edit',
                        {
                            'path': 'report.txt',
                            'old_string': '草稿',
                            'new_string': '交付',
                        },
                    ),
                    _tool('g', 'Glob', {'pattern': '**/*.txt'}),
                    _tool(
                        's', 'Grep', {'pattern': '交付', 'path': 'report.txt'}
                    ),
                    _tool('b', 'Bash', {'command': 'echo shell-ok'}),
                    _tool('m', _RESULT_TOOL, {'result': 'Recorded result'}),
                )
            case 3:
                results = body['messages'][-1]['content']
                assert [r['tool_use_id'] for r in results] == [
                    'w',
                    'e',
                    'g',
                    's',
                    'b',
                    'm',
                ]
                assert not any(r.get('is_error') for r in results)
                assert 'report.txt' in results[2]['content']
                assert 'report.txt:1:交付' in results[3]['content']
                assert 'shell-ok' in results[4]['content']
                assert json.loads(results[5]['content']) == {'ok': True}
                return _anthropic(_text('Final answer.'))
            case _:
                pytest.fail('Unexpected HTTP request')

    session = make(provider, system_prompt_extra='Store context')
    await session.start()
    await _done(session)
    assert session._fatal_error is None
    assert session._result_text == 'Recorded result'
    bridge.call_tool.assert_awaited_once_with(
        _RESULT_TOOL, {'result': 'Recorded result'}
    )
    bridge.close.assert_awaited_once()
    assert (work / 'report.txt').read_text(encoding='utf-8') == '交付'
    async with maker() as db:
        task = await db.get(Task, session.task_id)
        assert task.session_id == session.session_id
        assert task.session_id.startswith('direct-')
        assert task.updated_at > task.created_at
        assert task.transcript_tail == 'Final answer.'
        rows = (
            await db.scalars(select(TaskMessage).order_by(TaskMessage.seq))
        ).all()
    assert [row.seq for row in rows] == list(range(len(rows)))
    assert [row.role for row in rows] == [
        'user',
        'thinking',
        *(['tool_use', 'tool_result'] * 7),
        'assistant',
        'result',
    ]
    assert json.loads(rows[2].content) == {
        'tool': 'Read',
        'input': {'path': 'input.txt', 'line_offset': 2, 'n_lines': 1},
    }
    assert len([
        c for c in bus.await_args_list if c.args[0] == 'task_message'
    ]) == len(rows)


async def test_openai_http_tool_round_trip(harness):
    make, _, work, _, _ = harness
    (work / 'input.txt').write_text('value', encoding='utf-8')
    requests = []

    def provider(request):
        assert request.url == 'http://example.com/gateway/v1/chat/completions'
        assert request.headers['authorization'] == 'Bearer test-openai-key'
        assert 'anthropic-version' not in request.headers
        body = _read_request(request)
        assert body['model'] == 'test-openai'
        assert body['messages'][0] == {
            'role': 'system',
            'content': 'Instructions',
        }
        schemas = {tool['function']['name']: tool for tool in body['tools']}
        assert schemas['Read']['function']['parameters']['required'] == ['path']
        requests.append(body)
        if len(requests) == 1:
            return _openai(
                content=None,
                reasoning_content='Read first',
                tool_calls=[_function('read-1', 'Read', {'path': 'input.txt'})],
            )
        assistant, result = body['messages'][-2:]
        assert assistant['role'] == 'assistant'
        assert assistant['reasoning_content'] == 'Read first'
        assert assistant['tool_calls'][0]['id'] == 'read-1'
        assert result['role'] == 'tool' and result['tool_call_id'] == 'read-1'
        assert 'value' in result['content']
        return _openai(content='Done in OpenAI format.')

    session = make(
        provider,
        env=_OPENAI_ENV,
        api_format='openai',
        system_prompt_extra='Instructions',
    )
    await session.start()
    await _done(session)
    assert session._fatal_error is None
    assert len(requests) == 2
    assert session._result_text == 'Done in OpenAI format.'


@pytest.mark.parametrize('first_reply', ['404', 'choices'])
async def test_auto_reissues_first_turn_and_pins_openai(harness, first_reply):
    make, _, work, bridge, _ = harness
    (work / 'input.txt').write_text('data', encoding='utf-8')
    paths = []

    def provider(request):
        body = _read_request(request)
        paths.append(request.url.path)
        if len(paths) == 1:
            assert request.headers['authorization'] == 'Bearer test-bearer'
            assert body['model'] == 'test-anthropic'
            if first_reply == '404':
                return httpx.Response(404, text='not found')
            return _openai(
                tool_calls=[
                    _function('ignored', _RESULT_TOOL, {'result': 'ignore'})
                ]
            )
        assert request.headers['authorization'] == 'Bearer test-openai-key'
        assert body['model'] == 'test-openai'
        if len(paths) == 2:
            assert body['messages'] == [
                {'role': 'user', 'content': 'Do the task.'}
            ]
            return _openai(
                tool_calls=[_function('read', 'Read', {'path': 'input.txt'})]
            )
        assert body['messages'][-1]['tool_call_id'] == 'read'
        return _openai(content='Switched successfully.')

    session = make(
        provider, env={**_ANTHROPIC_ENV, **_OPENAI_ENV}, api_format='auto'
    )
    await session.start()
    await _done(session)
    assert paths == [
        '/gateway/v1/messages',
        '/gateway/v1/chat/completions',
        '/gateway/v1/chat/completions',
    ]
    assert session._result_text == 'Switched successfully.'
    bridge.call_tool.assert_not_awaited()


async def test_auto_keeps_successful_anthropic_protocol(harness):
    make, _, work, _, _ = harness
    (work / 'input.txt').write_text('data', encoding='utf-8')
    paths = []

    def provider(request):
        paths.append(request.url.path)
        assert request.headers['x-api-key'] == 'test-anthropic-key'
        assert 'authorization' not in request.headers
        if len(paths) == 1:
            return _anthropic(_tool('read', 'Read', {'path': 'input.txt'}))
        return httpx.Response(404)

    env = {
        'ANTHROPIC_BASE_URL': 'http://example.com/gateway/',
        'ANTHROPIC_API_KEY': 'test-anthropic-key',
        'ANTHROPIC_MODEL': 'test-anthropic',
    }
    session = make(provider, env=env, api_format='auto')
    await session.start()
    await _done(session)
    assert paths == ['/gateway/v1/messages'] * 2
    assert session._fatal_error and '404' in session._fatal_error


async def test_plan_rejection_then_approval_isolates_writes(harness):
    make, maker, work, bridge, _ = harness
    requests = []

    def provider(request):
        body = _read_request(request)
        requests.append(body)
        names = {tool['name'] for tool in body['tools']}
        if len(requests) <= 2:
            assert {
                'Read',
                'Glob',
                'Grep',
                'ExitPlanMode',
                _READ_MCP_TOOL,
            } <= names
            assert not {'Write', 'Bash', 'Edit', _RESULT_TOOL} & names
            if len(requests) == 1:
                return _anthropic(
                    _tool('p1', 'ExitPlanMode', {'plan': 'First plan'})
                )
            assert 'fix x' in body['messages'][-1]['content'][0]['content']
            return _anthropic(
                _tool('p2', 'ExitPlanMode', {'plan': 'Revised plan'}),
                _tool(
                    'early', 'Write', {'path': 'early.txt', 'content': 'wrong'}
                ),
            )
        assert {'Write', 'Bash', 'Edit', _RESULT_TOOL} <= names
        if len(requests) == 3:
            results = body['messages'][-1]['content']
            assert 'approved' in results[0]['content'].lower()
            assert (
                results[1]['tool_use_id'] == 'early' and results[1]['is_error']
            )
            return _anthropic(
                _tool('w', 'Write', {'path': 'ok.txt', 'content': 'approved'})
            )
        return _anthropic(_text('Executed revised plan.'))

    session = make(provider, mode='plan_then_execute')
    async with maker() as db:
        task = await db.get(Task, session.task_id)
        task.status = TaskStatus.DESIGNING
        task.plan_mode = True
        await db.commit()
    await session.start()
    await asyncio.wait_for(session.plan_saved_event.wait(), 5)
    assert len(requests) == 1 and not session.done.is_set()
    assert session.running and not session._executing
    await session.reject_plan('fix x')
    assert not session.plan_saved_event.is_set()
    await asyncio.wait_for(session.plan_saved_event.wait(), 5)
    assert len(requests) == 2 and not session._executing
    await session.approve_plan()
    await _done(session)
    assert session._executing and not session.plan_saved_event.is_set()
    assert session._result_text == 'Executed revised plan.'
    assert not (work / 'early.txt').exists()
    assert (work / 'ok.txt').read_text(encoding='utf-8') == 'approved'
    bridge.call_tool.assert_not_awaited()
    async with maker() as db:
        task = await db.get(Task, session.task_id)
        assert task.status == TaskStatus.RUNNING
        assert task.plan == 'Revised plan'
        assert [p['content'] for p in json.loads(task.plan_history)] == [
            'First plan',
            'Revised plan',
        ]


_QUESTIONS = [
    {
        'question': 'Which store?',
        'header': 'Scope',
        'options': [{'label': 'Sample store', 'description': 'For testing'}],
    }
]


@pytest.mark.parametrize('action', ['answer', 'stop', 'timeout'])
async def test_question_routes_to_answer_card_and_unblocks(
    harness, monkeypatch, action
):
    make, _, _, bridge, bus = harness
    asked = asyncio.Event()
    seen = {}
    requests = []
    if action == 'timeout':
        monkeypatch.setenv(Options.QUESTION_ANSWER_TIMEOUT_S.env_var, '0.01')

    async def observe(name, payload):
        if name == 'task_questions':
            seen.update(payload)
            asked.set()

    bus.side_effect = observe

    def provider(request):
        body = _read_request(request)
        requests.append(body)
        if len(requests) == 1:
            return _anthropic(
                _tool('q-1', 'AskUserQuestion', {'questions': _QUESTIONS})
            )
        assert action == 'answer'
        result = body['messages'][-1]['content'][0]
        assert result['tool_use_id'] == 'q-1'
        assert json.loads(result['content']) == {
            'answers': {'Which store?': 'Sample store'}
        }
        return _anthropic(_text('Answer received.'))

    session = make(provider)
    await session.start()
    await asyncio.wait_for(asked.wait(), 5)
    req_id = seen['request_id']
    assert seen['questions'] == _QUESTIONS
    assert session._asked_user_question
    if action == 'answer':
        assert not await session.submit_answer('wrong-id', {})
        assert await session.submit_answer(
            req_id, {'_free_text': 'Sample store'}
        )
    elif action == 'stop':
        assert session._pending_questions[req_id]['questions'] == _QUESTIONS
        await asyncio.wait_for(session.stop(), 6)
    await _done(session)
    assert not await session.submit_answer(req_id, {})
    assert not session._answer_events and not session._pending_questions
    bridge.close.assert_awaited_once()
    if action == 'answer':
        assert session._result_text == 'Answer received.'
    else:
        assert len(requests) == 1
        assert session._fatal_error is None
        assert (
            session._last_pending_questions[req_id]['questions'] == _QUESTIONS
        )
        if action == 'timeout':
            assert session._question_park.request_id == req_id


@pytest.mark.parametrize('status', [401, 403])
async def test_auth_rejection_stops_after_two_attempts(harness, status):
    make, _, _, bridge, _ = harness
    paths = []

    def provider(request):
        paths.append(request.url.path)
        return httpx.Response(
            status, json={'error': {'message': 'test-bearer'}}
        )

    session = make(provider, api_format='auto')
    await session.start()
    await _done(session)
    assert paths == ['/gateway/v1/messages'] * 2
    assert session._error_category == 'auth_failed'
    assert session._fatal_error and str(status) in session._fatal_error
    assert 'test-bearer' not in session._fatal_error
    bridge.close.assert_awaited_once()


async def test_stop_cancels_pending_http_even_without_reply(harness):
    make, _, _, bridge, _ = harness
    entered = asyncio.Event()
    cancelled = asyncio.Event()

    async def provider(_request):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    session = make(provider)
    await session.start()
    await asyncio.wait_for(entered.wait(), 5)
    await asyncio.wait_for(session.stop(), 6)
    await _done(session)
    assert cancelled.is_set()
    bridge.close.assert_awaited_once()
    assert not await session.send_user_message('too late')


async def test_immediate_stop_still_signals_done(harness):
    make, _, _, bridge, _ = harness
    session = make(lambda request: pytest.fail('Unexpected request'))
    await session.start()
    await session.stop()
    await _done(session)
    bridge.start.assert_not_awaited()


async def test_live_followup_and_durable_resume_preserve_context(harness):
    make, _, work, _, _ = harness
    entered = asyncio.Event()
    release = asyncio.Event()
    messages = []

    async def provider(request):
        items = _read_request(request)['messages']
        messages.append(items)
        if len(messages) == 1:
            entered.set()
            await release.wait()
            return _anthropic(_text('First reply'))
        assert items[-2]['content'] == [_text('First reply')]
        assert 'Follow-up' in str(items[-1]['content'])
        return _anthropic(_text('Second reply'))

    session = make(
        provider, message_history=[{'role': 'user', 'content': 'Prior context'}]
    )
    await session.start()
    await asyncio.wait_for(entered.wait(), 5)
    assert 'Prior context' in str(messages[0])
    assert await session.send_user_message('Follow-up')
    release.set()
    await _done(session)
    assert session._result_text == 'Second reply'
    assert (work / '.direct-history.json').is_file()

    def resumed_provider(request):
        items = _read_request(request)['messages']
        assert items[:-1] == [
            *messages[1],
            {'role': 'assistant', 'content': [_text('Second reply')]},
        ]
        return _anthropic(_text('Resumed reply'))

    resumed = make(resumed_provider, persist_prompt=False)
    resumed.resume_session_id = session.session_id
    await resumed.start()
    await _done(resumed)
    assert resumed.session_id == session.session_id
    assert resumed._result_text == 'Resumed reply'


async def test_refused_mcp_result_is_not_used_as_deliverable(harness):
    make, _, _, bridge, _ = harness
    bridge.call_tool.return_value = '{"detail": "Try again"}'

    def provider(request):
        messages = _read_request(request)['messages']
        if len(messages) == 1:
            return _anthropic(_tool('bad', _RESULT_TOOL, {'result': 'Refused'}))
        assert messages[-1]['content'][0]['is_error']
        return _anthropic(_text('Prose fallback'))

    session = make(provider)
    await session.start()
    await _done(session)
    assert session._result_text == 'Prose fallback'


async def test_turn_limit_prevents_runaway_calls(harness, monkeypatch):
    make, _, _, bridge, _ = harness
    monkeypatch.setattr(direct_backend, 'MAX_TURNS', 3)
    count = 0

    def provider(_request):
        nonlocal count
        count += 1
        return _anthropic(_tool(f'list-{count}', _READ_MCP_TOOL, {}))

    session = make(provider)
    await session.start()
    await _done(session)
    assert count == 3
    assert session._error_category == 'agent_loop'
    assert session._is_error_result
    bridge.close.assert_awaited_once()


async def test_stdio_bridge_initializes_calls_and_reaps(tmp_path):
    fake_server = """
import json
import sys

sys.stderr.write('x' * 150_000)
sys.stderr.flush()
names = []
for line in sys.stdin:
    request = json.loads(line)
    method = request['method']
    names.append(method)
    if method == 'initialize':
        assert request['params']['protocolVersion'] == '2024-11-05'
        result = {'protocolVersion': '2024-11-05'}
    elif method == 'notifications/initialized':
        continue
    elif method == 'tools/list':
        assert names == ['initialize', 'notifications/initialized', 'tools/list']
        result = {'tools': [{'name': 'vibe_seller_list_stores'}]}
    else:
        assert method == 'tools/call'
        assert request['params'] == {'name': 'vibe_seller_list_stores', 'arguments': {'sample': 1}}
        result = {'content': [{'type': 'text', 'text': '桥接正常'}]}
    sys.stdout.write(json.dumps({'jsonrpc': '2.0', 'id': request['id'], 'result': result}) + '\\n')
    sys.stdout.flush()
"""
    bridge = direct_tools.McpBridge(
        'test-task',
        command=[sys.executable, '-c', fake_server],
        cwd=tmp_path,
    )
    try:
        tools = await asyncio.wait_for(bridge.start(), 8)
        assert [tool['name'] for tool in tools] == [_READ_MCP_TOOL]
        assert (
            await asyncio.wait_for(
                bridge.call_tool(_READ_MCP_TOOL, {'sample': 1}), 5
            )
            == '桥接正常'
        )
        proc = bridge.proc
    finally:
        await asyncio.wait_for(bridge.close(), 8)
    assert proc.returncode == 0
    assert bridge.proc is None


@pytest.mark.parametrize('api_format', ['auto', 'openai'])
async def test_openai_can_use_legacy_gateway_fields(harness, api_format):
    make, _, _, _, _ = harness
    env = {
        **_ANTHROPIC_ENV,
        'ANTHROPIC_BASE_URL': 'http://example.com/gateway/v1/',
    }
    paths = []

    def provider(request):
        paths.append(request.url.path)
        assert request.headers['authorization'] == 'Bearer test-bearer'
        assert _read_request(request)['model'] == 'test-anthropic'
        if request.url.path.endswith('/messages'):
            return httpx.Response(404)
        return _openai(content='Legacy config worked')

    session = make(provider, env=env, api_format=api_format)
    await session.start()
    await _done(session)
    expected = ['/gateway/v1/chat/completions']
    if api_format == 'auto':
        expected.insert(0, '/gateway/v1/messages')
    assert paths == expected
    assert session._result_text == 'Legacy config worked'


@pytest.mark.parametrize('cancel', [False, True])
async def test_bash_reaps_piped_child_on_timeout_and_cancel(
    tmp_path, monkeypatch, cancel
):
    child = asyncio.Event()
    processes = []
    command = [
        sys.executable,
        '-c',
        (
            'import sys, time; sys.stdout.write("x" * 150_000); '
            'sys.stderr.write("y" * 150_000); sys.stdout.flush(); '
            'sys.stderr.flush(); time.sleep(60)'
        ),
    ]
    monkeypatch.setattr(
        direct_tools, '_shell_launch', lambda *_: (command, None)
    )
    real_spawn = asyncio.create_subprocess_exec

    async def spawn(*args, **kwargs):
        proc = await real_spawn(*args, **kwargs)
        processes.append(proc)
        child.set()
        return proc

    monkeypatch.setattr(asyncio, 'create_subprocess_exec', spawn)
    run = asyncio.create_task(
        direct_tools.run_bash(
            tmp_path,
            'task-test',
            None,
            command='test',
            timeout=60 if cancel else 0.2,
        )
    )
    await asyncio.wait_for(child.wait(), 5)
    if cancel:
        run.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(run, 8)
    else:
        output = await asyncio.wait_for(run, 8)
        assert output.is_error and 'timed out' in output.text
    assert processes[0].returncode is not None


def test_workspace_reads_shared_knowledge_but_denies_escape(tmp_path):
    home, work = tmp_path / 'home', tmp_path / 'work'
    knowledge = home / 'knowledge'
    knowledge.mkdir(parents=True)
    work.mkdir()
    (knowledge / 'notes.txt').write_text('Sample notes', encoding='utf-8')
    outside = tmp_path / 'unrelated.txt'
    outside.write_text('Outside workspace', encoding='utf-8')
    workspace = direct_tools.WorkspaceTools(work, home)
    assert 'Sample notes' in workspace.read(str(knowledge / 'notes.txt'))
    with pytest.raises(direct_tools.ToolError):
        workspace.read('../unrelated.txt')
    with pytest.raises(direct_tools.ToolError):
        workspace.write(str(knowledge / 'notes.txt'), 'untouched')
    (work / '.direct-history.json').write_text(
        'local history', encoding='utf-8'
    )
    assert workspace.glob('**/*') == 'No matches.'
    assert workspace.grep('local history') == 'No matches.'
