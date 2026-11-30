"""Offline coverage of the Kimi Code CLI launch and task session."""

import asyncio
import json
import os
from pathlib import Path
import signal
import subprocess
from subprocess import TimeoutExpired
import sys
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
import yaml

from app import attachment_markdown, custom_mcp, kimi_cli_install
from app.ai import claude_backend_persist, claude_backend_utils, kimi_backend
from app.ai.kimi_backend import KimiSession, build_kimi_command
from app.config import AI_BOT_USER_ID
from app.database import Base
from app.models.custom_mcp_server import CustomMcpServer
from app.models.task import Task
from app.models.task_message import TaskMessage
from app.task_states import TaskStatus

pytestmark = pytest.mark.unit


@pytest.fixture
def cli_home(monkeypatch, tmp_path):
    monkeypatch.setattr(kimi_backend, 'VIBE_SELLER_DIR', tmp_path)
    monkeypatch.setattr(kimi_backend.shutil, 'which', lambda _name: None)
    monkeypatch.delenv('KIMI_CLI_BIN', raising=False)
    return tmp_path


def _stub_binary(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()
    path.chmod(0o755)
    return path


def test_windows_prefers_native_binary_then_cmd_shim(cli_home, monkeypatch):
    monkeypatch.setattr(kimi_backend, 'IS_WINDOWS', True)
    monkeypatch.setattr(claude_backend_utils, 'IS_WINDOWS', True)
    modules = cli_home / 'node_modules'
    _stub_binary(modules / '.bin' / 'kimi')
    assert kimi_backend.resolve_kimi_binary() == 'kimi'
    assert kimi_backend.kimi_binary_available() is False

    shim = _stub_binary(modules / '.bin' / 'kimi.cmd')
    assert kimi_backend.resolve_kimi_binary() == str(shim)
    assert kimi_backend.kimi_binary_available() is True

    native = _stub_binary(
        modules / '@moonshot-ai' / 'kimi-code' / 'bin' / 'kimi.exe'
    )
    assert kimi_backend.resolve_kimi_binary() == str(native)
    assert kimi_cli_install.binary(cli_home, windows=True) == native


def test_posix_prefers_executable_shim_to_path(cli_home, monkeypatch):
    monkeypatch.setattr(kimi_backend, 'IS_WINDOWS', False)
    monkeypatch.setattr(claude_backend_utils, 'IS_WINDOWS', False)
    modules = cli_home / 'node_modules'
    _stub_binary(modules / '.bin' / 'kimi.cmd')
    _stub_binary(modules / '@moonshot-ai' / 'kimi-code' / 'bin' / 'kimi.exe')
    path_bin = _stub_binary(cli_home / 'bin' / 'kimi')
    monkeypatch.setattr(
        kimi_backend.shutil,
        'which',
        lambda name: str(path_bin) if name == 'kimi' else None,
    )
    assert kimi_backend.resolve_kimi_binary() == str(path_bin)
    assert kimi_backend.kimi_binary_available() is True

    local_bin = _stub_binary(modules / '.bin' / 'kimi')
    assert kimi_backend.resolve_kimi_binary() == str(local_bin)
    assert kimi_cli_install.binary(cli_home, windows=False) == local_bin


def test_binary_override_precedence_and_missing_fallback(cli_home, monkeypatch):
    override = _stub_binary(cli_home / 'custom' / 'kimi.exe')
    local_bin = _stub_binary(kimi_cli_install.binary(cli_home))
    monkeypatch.setenv('KIMI_CLI_BIN', str(override))
    assert kimi_backend.resolve_kimi_binary() == str(override)
    assert kimi_backend.kimi_binary_available() is True

    monkeypatch.setenv('KIMI_CLI_BIN', str(cli_home / 'missing'))
    assert kimi_backend.resolve_kimi_binary() == str(local_bin)
    local_bin.unlink()
    assert kimi_backend.resolve_kimi_binary() == 'kimi'
    assert kimi_backend.kimi_binary_available() is False


def test_posix_non_executable_file_does_not_count(cli_home, monkeypatch):
    monkeypatch.setattr(kimi_backend, 'IS_WINDOWS', False)
    monkeypatch.setattr(claude_backend_utils, 'IS_WINDOWS', False)
    shim = _stub_binary(cli_home / 'node_modules' / '.bin' / 'kimi')
    access = Mock(return_value=False)
    monkeypatch.setattr(os, 'access', access)
    assert kimi_backend.kimi_binary_available() is False
    access.assert_called_once_with(shim, os.X_OK)


def test_cli_version_probe(tmp_path, monkeypatch):
    assert kimi_cli_install.PACKAGE == ('@moonshot-ai', 'kimi-code')
    cli = tmp_path / 'kimi'
    run = Mock(return_value=Mock(returncode=0))
    monkeypatch.setattr(kimi_cli_install.subprocess, 'run', run)
    assert kimi_cli_install.runs(cli) is True
    assert run.call_args.args[0] == [str(cli), '--version']
    run.return_value.returncode = 1
    assert kimi_cli_install.runs(cli) is False
    run.side_effect = TimeoutExpired('kimi', timeout=60)
    assert kimi_cli_install.runs(cli) is False
    run.side_effect = FileNotFoundError
    assert kimi_cli_install.runs(cli) is False


@pytest.mark.parametrize('mode', ['execute', 'auto', 'plan_then_execute'])
def test_print_command_contains_only_compatible_flags(cli_home, mode):
    ws = cli_home / 'task'
    ws.mkdir()
    system_extra = 'Use $HOME and preserve $$, ${amount}, and $42.'
    cmd = build_kimi_command(
        '当前任务',
        ws,
        binary='chosen-kimi',
        mode=mode,
        system_prompt_extra=system_extra,
        env={'KIMI_MODEL': 'native-model', 'ANTHROPIC_MODEL': 'legacy-model'},
    )
    assert cmd[:5] == [
        'chosen-kimi',
        '-p',
        '当前任务',
        '--output-format',
        'stream-json',
    ]
    assert [cmd[i + 1] for i, arg in enumerate(cmd) if arg == '--add-dir'] == [
        str(ws),
        str(cli_home),
    ]
    assert {'--plan', '--yolo', '--auto', '-S'}.isdisjoint(cmd)
    assert cmd[cmd.index('--model') + 1] == 'native-model'
    agent = ws / '.kimi-agent.md'
    assert cmd[cmd.index('--agent-file') + 1] == str(agent)
    _, frontmatter, body = agent.read_text(encoding='utf-8').split('---\n', 2)
    spec = yaml.safe_load(frontmatter)
    assert spec['name'] == 'vibe-task'
    assert spec['description'] == 'Vibe Seller task runner'
    assert body.startswith('${base_prompt}\n\n' + system_extra)
    if mode == 'plan_then_execute':
        assert spec['tools'] == ['Read', 'Grep', 'Glob', 'mcp__vibe-seller__*']
        assert 'concise Markdown plan' in body
    else:
        assert 'tools' not in spec


def test_resume_omits_agent_file_and_duplicate_or_missing_directories(cli_home):
    cmd = build_kimi_command(
        'Continue',
        cli_home,
        resume_session_id='existing-id',
        system_prompt_extra='Do not rebind the agent',
        env={'ANTHROPIC_MODEL': 'legacy-model'},
    )
    assert cmd.count('--add-dir') == 1
    assert cmd[cmd.index('--add-dir') + 1] == str(cli_home)
    assert cmd[cmd.index('-S') + 1] == 'existing-id'
    assert {'--agent-file', '--plan', '--yolo', '--auto'}.isdisjoint(cmd)
    assert not (cli_home / '.kimi-agent.md').exists()
    assert cmd[cmd.index('--model') + 1] == 'legacy-model'
    cmd = build_kimi_command('Start', cli_home / 'missing', env={})
    assert cmd[-2:] == ['--add-dir', str(cli_home)]
    assert '--model' not in cmd


class _Pipe(asyncio.StreamReader):
    def __init__(self):
        super().__init__()
        self.read_started = asyncio.Event()

    async def readline(self):
        self.read_started.set()
        return await super().readline()


class _Process:
    pid = 12345

    def __init__(self):
        self.stdout = _Pipe()
        self.stderr = _Pipe()
        self.returncode = None
        self.wait = AsyncMock(side_effect=self._wait)
        self.send_signal = Mock()
        self.terminate = Mock()
        self.kill = Mock(side_effect=lambda: self.finish(9))

    def emit(self, event):
        line = json.dumps(event, ensure_ascii=False) + '\n'
        self.stdout.feed_data(line.encode('utf-8'))

    def finish(self, rc=0):
        self.returncode = rc
        self.stdout.feed_eof()
        self.stderr.feed_eof()

    async def _wait(self):
        assert self.stdout.at_eof() and self.stderr.at_eof()
        return self.returncode


@pytest.fixture
async def session_db(monkeypatch):
    engine = create_async_engine('sqlite+aiosqlite://')
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as db:
        db.add(
            Task(
                id='task-id',
                title='Task',
                status=TaskStatus.RUNNING,
                created_by=AI_BOT_USER_ID,
            )
        )
        await db.commit()
    monkeypatch.setattr(kimi_backend, 'async_session', maker)
    monkeypatch.setattr(claude_backend_persist, 'async_session', maker)
    monkeypatch.setattr(attachment_markdown, 'async_session', maker)
    yield maker
    await engine.dispose()


@pytest.fixture
async def launch(cli_home, monkeypatch):
    ws = cli_home / 'task'
    ws.mkdir()
    proc = _Process()
    spawn = AsyncMock(return_value=proc)
    monkeypatch.setattr(kimi_backend.asyncio, 'create_subprocess_exec', spawn)
    monkeypatch.setattr(
        kimi_backend.workspace_manager, 'ensure_init', AsyncMock()
    )
    monkeypatch.setattr(
        kimi_backend.ProfileManager,
        'get_env_for_profile',
        Mock(return_value={'KIMI_MODEL': 'test-model', 'PATH': 'base-path'}),
    )
    token = Mock(return_value='test-mcp-token')
    monkeypatch.setattr(kimi_backend, 'create_token', token)
    venv = Mock(side_effect=lambda env, _slug: env.update(PATH='test-venv'))
    monkeypatch.setattr(kimi_backend, 'apply_agent_venv_path', venv)
    events = AsyncMock()
    monkeypatch.setattr(kimi_backend.event_bus, 'emit', events)
    monkeypatch.setattr(kimi_backend, 'record_skill_load', Mock())
    return ws, proc, spawn, token, venv, events


async def test_print_session_persists_messages_result_and_session_id(
    launch, session_db
):
    ws, proc, spawn, token, venv, events = launch
    session = KimiSession('task-id', 'Prompt', store_slug='acme', task_dir=ws)
    persisted = asyncio.Event()
    persist = session._persist_session_id

    async def persist_hint(session_id):
        await persist(session_id)
        persisted.set()

    session._persist_session_id = AsyncMock(side_effect=persist_hint)
    await session.start()
    try:
        assert session.running
        assert session.is_process_alive()
        assert await session.send_user_message('Already running') is False
        await asyncio.wait_for(proc.stdout.read_started.wait(), timeout=2)
        await asyncio.wait_for(proc.stderr.read_started.wait(), timeout=2)
        proc.emit({'type': 'session.resume_hint', 'session_id': 'session-id'})
        await asyncio.wait_for(persisted.wait(), timeout=2)
        async with session_db() as db:
            assert (await db.get(Task, 'task-id')).session_id == 'session-id'
        assert not session.done.is_set()
        assert proc.returncode is None
        proc.stdout.feed_data(b'not json\n[]\n')
        proc.emit({
            'role': 'assistant',
            'content': 'Checking',
            'tool_calls': [
                {
                    'type': 'function',
                    'id': 'c1',
                    'function': {
                        'name': 'Skill',
                        'arguments': '{"skill":"acme-skill"}',
                    },
                },
            ],
        })
        proc.emit({
            'role': 'tool',
            'tool_call_id': 'c1',
            'content': 'Optional step failed; continuing',
            'is_error': True,
        })
        proc.emit({'role': 'assistant', 'content': '最终答复'})
        proc.emit({'type': 'session.resume_hint', 'session_id': 'session-id'})
        proc.finish()
        await asyncio.wait_for(session.done.wait(), timeout=2)
        await session._task
    finally:
        await session.stop()

    assert session._persist_session_id.await_count == 1
    cli_args = list(spawn.call_args.args)
    assert cli_args[:5] == [
        'kimi',
        '-p',
        'Prompt',
        '--output-format',
        'stream-json',
    ]
    kwargs = spawn.call_args.kwargs
    assert kwargs['cwd'] == str(ws)
    assert kwargs['stdin'] == asyncio.subprocess.DEVNULL
    assert kwargs['stdout'] == kwargs['stderr'] == asyncio.subprocess.PIPE
    assert kwargs['env']['KIMI_CODE_TRUST_WORKSPACE'] == '1'
    assert kwargs['env']['PYTHONUTF8'] == '1'
    assert kwargs['env']['VIBE_TASK_ID'] == 'task-id'
    assert kwargs['env']['PATH'] == 'test-venv'
    venv.assert_called_once()
    assert venv.call_args.args[1] == 'acme'
    token.assert_called_once_with(kimi_backend.AI_BOT_USER_ID, 'ai_bot')
    config = json.loads(
        (ws / '.kimi-code' / 'mcp.json').read_text(encoding='utf-8')
    )
    assert config == {
        'mcpServers': {
            'vibe-seller': {
                'command': sys.executable,
                'args': [
                    '-m',
                    'app.mcp_server',
                    '--token',
                    'test-mcp-token',
                    '--port',
                    str(kimi_backend.BACKEND_PORT),
                    '--task-id',
                    'task-id',
                ],
                'cwd': str(kimi_backend.BASE_DIR),
            }
        }
    }
    proc.wait.assert_awaited_once()
    assert not session.running
    assert not session.is_process_alive()
    assert session._agent_success
    assert session._had_tool_use and session._tool_use_since_answer
    assert session._loaded_skills == {'acme-skill'}
    assert not session._is_error_result
    assert await session.send_user_message('Next turn') is False
    assert await session.submit_answer('missing', {}) is False
    async with session_db() as db:
        task = await db.get(Task, 'task-id')
        assert task.transcript_tail == session._result_text == '最终答复'
        rows = (
            await db.scalars(select(TaskMessage).order_by(TaskMessage.seq))
        ).all()
    assert [(row.seq, row.role) for row in rows] == list(
        enumerate([
            'user',
            'assistant',
            'tool_use',
            'tool_result',
            'assistant',
            'result',
        ])
    )
    assert json.loads(rows[2].content) == {
        'tool': 'Skill',
        'input': {'skill': 'acme-skill'},
    }
    assert json.loads(rows[3].content)['tool_call_id'] == 'c1'
    events.assert_any_await(
        'agent_done',
        {
            'task_id': 'task-id',
            'return_code': 0,
            'mode': 'execute',
        },
    )


async def test_task_launch_loads_enabled_connectors_and_clears_them_after_exit(
    launch, session_db, monkeypatch
):
    ws, proc, spawn, *_ = launch
    monkeypatch.setattr(custom_mcp, 'async_session', session_db)
    entries = {
        'local-tools': {'type': 'stdio', 'command': 'widget', 'args': ['mcp']},
        'remote-tools': {
            'type': 'http', 'url': 'https://example.com/mcp',
            'headers': {'X-Widget': 'fixture-only'},
        },
        'legacy-tools': {'type': 'sse', 'url': 'https://example.com/events'},
    }
    async with session_db() as db:
        for name, config in entries.items():
            db.add(CustomMcpServer(
                name=name,
                config_enc=custom_mcp.seal(config),
                created_by='fixture-admin',
            ))
        db.add(CustomMcpServer(
            name='disabled-tools',
            config_enc=custom_mcp.seal(entries['local-tools']),
            enabled=False,
            created_by='fixture-admin',
        ))
        await db.commit()

    config_path = ws / '.kimi-code' / 'mcp.json'
    session = KimiSession('task-id', 'Prompt', task_dir=ws, persist_prompt=False)
    await session.start()
    try:
        assert spawn.call_args.kwargs['cwd'] == str(ws)
        servers = json.loads(config_path.read_text(encoding='utf-8'))['mcpServers']
        assert set(servers) == {'vibe-seller', *entries}
        assert servers['local-tools'] == {'command': 'widget', 'args': ['mcp']}
        assert servers['remote-tools'] == {
            'url': 'https://example.com/mcp',
            'headers': {'X-Widget': 'fixture-only'},
        }
        assert servers['legacy-tools'] == {
            'transport': 'sse', 'url': 'https://example.com/events',
        }
    finally:
        proc.finish()
        await asyncio.wait_for(session.done.wait(), timeout=5)

    remaining = json.loads(config_path.read_text(encoding='utf-8'))['mcpServers']
    assert set(remaining) == {'vibe-seller'}


async def test_real_subprocess_drains_both_pipes(
    launch, session_db, monkeypatch
):
    ws, *_ = launch
    real_spawn = asyncio.subprocess.create_subprocess_exec

    async def spawn(_binary, *args, **kwargs):
        assert args[:4] == ('-p', 'Prompt', '--output-format', 'stream-json')
        return await real_spawn(
            sys.executable,
            '-c',
            'import sys; sys.stderr.write("progress\\n" * 20000); '
            'sys.stdout.write("{}\\n" * 30000); '
            'sys.stdout.write(\'{"role":"assistant","content":"done"}\\n\')',
            **kwargs,
        )

    monkeypatch.setattr(kimi_backend.asyncio, 'create_subprocess_exec', spawn)
    session = KimiSession(
        'task-id', 'Prompt', task_dir=ws, persist_prompt=False
    )
    await session.start()
    try:
        await asyncio.wait_for(session.done.wait(), timeout=5)
    finally:
        await session.stop()
    assert session._proc.returncode == 0
    assert session._result_text == 'done'
    assert session._agent_success


async def test_windows_local_npm_entrypoint_uses_node_without_a_shell(
    launch, monkeypatch
):
    ws, proc, spawn, *_ = launch
    modules = ws.parent / 'node_modules'
    _stub_binary(modules / '.bin' / 'kimi.cmd')
    entry = _stub_binary(
        modules / '@moonshot-ai' / 'kimi-code' / 'dist' / 'main.mjs'
    )
    node = _stub_binary(ws.parent / 'bin' / 'node.exe')
    monkeypatch.setattr(kimi_backend, 'IS_WINDOWS', True)
    monkeypatch.setattr(claude_backend_utils, 'IS_WINDOWS', True)
    monkeypatch.setattr(
        subprocess, 'CREATE_NEW_PROCESS_GROUP', 512, raising=False
    )
    monkeypatch.setattr(
        kimi_backend.shutil,
        'which',
        lambda name, path=None: str(node) if name == 'node.exe' else None,
    )
    proc.finish()
    prompt = 'Read $x from "report & data".'
    session = KimiSession('task-id', prompt, task_dir=ws, persist_prompt=False)
    await session.start()
    await asyncio.wait_for(session.done.wait(), timeout=2)
    assert spawn.call_args.args[:6] == (
        str(node),
        str(entry),
        '-p',
        prompt,
        '--output-format',
        'stream-json',
    )
    assert (
        spawn.call_args.kwargs['creationflags']
        == subprocess.CREATE_NEW_PROCESS_GROUP
    )


async def test_parser_accepts_anthropic_style_messages(monkeypatch):
    session = KimiSession('task-id', 'Prompt')
    emit = AsyncMock()
    persist = AsyncMock()
    monkeypatch.setattr(session, '_emit_message', emit)
    monkeypatch.setattr(session, '_persist_session_id', persist)
    await session.parse_kimi_stream_event({
        'type': 'system',
        'subtype': 'init',
        'session_id': 'sid',
    })
    await session.parse_kimi_stream_event({
        'type': 'assistant',
        'message': {
            'content': [
                {'type': 'thinking', 'thinking': 'Reasoning'},
                {'type': 'text', 'text': 'Reading'},
                {
                    'type': 'tool_use',
                    'name': 'Read',
                    'input': {'file_path': 'stores/acme/CATALOG.md'},
                },
            ]
        },
    })
    await session.parse_kimi_stream_event({
        'type': 'tool_result',
        'tool_use_id': 'c1',
        'content': 'Catalog',
    })
    persist.assert_awaited_once_with('sid')
    assert session.session_id == 'sid'
    assert session._catalog_read
    assert [c.args[0] for c in emit.await_args_list] == [
        'thinking',
        'assistant',
        'tool_use',
        'tool_result',
    ]


@pytest.mark.parametrize('location', ['stderr', 'json'])
async def test_authentication_failure_is_fatal_and_does_not_retry(
    launch, session_db, location
):
    ws, proc, _spawn, _token, _venv, _events = launch
    session = KimiSession(
        'task-id', 'Prompt', task_dir=ws, persist_prompt=False
    )
    session.resume_session_id = 'old-id'
    if location == 'stderr':
        proc.stderr.feed_data(
            b'HTTP 401: authentication failed; run kimi login\n'
        )
    else:
        proc.emit({
            'type': 'error',
            'error': {'code': 401, 'message': 'Unauthorized'},
        })
    proc.finish(1)
    await session.start()
    await asyncio.wait_for(session.done.wait(), timeout=2)
    await session._task
    assert session._is_error_result
    assert session._error_category == 'auth_failed'
    assert 'kimi login' in session._fatal_error
    assert session._result_text == ''
    assert not session._agent_success


async def test_other_nonzero_resume_exit_is_not_an_auth_error(
    launch, session_db
):
    ws, proc, _spawn, _token, _venv, _events = launch
    session = KimiSession(
        'task-id', 'Prompt', task_dir=ws, persist_prompt=False
    )
    session.resume_session_id = 'stale-id'
    proc.emit({'type': 'error', 'message': 'Session not found'})
    proc.finish(1)
    await session.start()
    await asyncio.wait_for(session.done.wait(), timeout=2)
    await session._task
    assert session._is_error_result
    assert session._error_category != 'auth_failed'
    assert session._fatal_error is None
    assert session._result_text == ''


async def test_planner_persists_plan_without_a_live_approval_channel(
    launch, session_db
):
    ws, proc, _spawn, _token, _venv, _events = launch
    async with session_db() as db:
        task = await db.get(Task, 'task-id')
        task.plan_mode = True
        task.status = TaskStatus.DESIGNING
        await db.commit()
    session = KimiSession(
        'task-id',
        'Plan',
        task_dir=ws,
        mode='plan_then_execute',
        persist_prompt=False,
    )
    proc.emit({'role': 'assistant', 'content': '1. Inspect the catalog.'})
    proc.emit({'type': 'result', 'session_id': 'planner-id', 'is_error': False})
    proc.finish()
    await session.start()
    await asyncio.wait_for(session.plan_saved_event.wait(), timeout=2)
    await asyncio.wait_for(session.done.wait(), timeout=2)
    await session._task
    assert session.plan_text == '1. Inspect the catalog.'
    assert session.session_id == 'planner-id'
    assert not session._executing and not session.running
    assert await session.approve_plan() is False
    assert await session.reject_plan('Revise the steps') is False
    async with session_db() as db:
        task = await db.get(Task, 'task-id')
        assert task.status == TaskStatus.PLANNED
        assert task.plan == session.plan_text
        assert json.loads(task.plan_history)[0]['content'] == session.plan_text
        assert not task.transcript_tail


@pytest.mark.parametrize('windows', [True, False])
async def test_stop_escalates_to_process_tree_and_drains(
    launch, monkeypatch, windows
):
    ws, proc, _spawn, _token, _venv, _events = launch
    monkeypatch.setattr(kimi_backend, 'IS_WINDOWS', windows)
    monkeypatch.setattr(kimi_backend, 'INTERRUPT_TIMEOUT', 0.01)
    monkeypatch.setattr(
        subprocess, 'CREATE_NEW_PROCESS_GROUP', 512, raising=False
    )
    monkeypatch.setattr(signal, 'CTRL_BREAK_EVENT', 1, raising=False)
    sent = []

    def killpg(pid, sig):
        assert pid == proc.pid
        sent.append(sig)
        if sig == signal.SIGKILL:
            proc.finish(-9)

    async def taskkill(pid, *, timeout):
        assert pid == proc.pid and timeout > 0
        proc.finish(1)

    kill_tree = AsyncMock(side_effect=taskkill)
    monkeypatch.setattr(kimi_backend.os, 'killpg', killpg, raising=False)
    monkeypatch.setattr(kimi_backend, 'taskkill_tree', kill_tree)
    monkeypatch.setattr(signal, 'SIGKILL', 9, raising=False)
    session = KimiSession(
        'task-id', 'Prompt', task_dir=ws, persist_prompt=False
    )
    await session.start()
    await asyncio.wait_for(session.stop(), timeout=2)
    assert session.done.is_set()
    assert session._task.done()
    assert not session.running
    proc.wait.assert_awaited_once()
    if windows:
        proc.send_signal.assert_called_once_with(signal.CTRL_BREAK_EVENT)
        kill_tree.assert_awaited_once()
    else:
        assert sent == [signal.SIGTERM, signal.SIGKILL]
        kill_tree.assert_not_awaited()
    await session.stop()
    assert proc.returncode is not None
