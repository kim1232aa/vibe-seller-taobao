"""Workspace tools and stdio transport for direct API sessions."""

import asyncio
from collections.abc import Iterable
from dataclasses import dataclass, field
from itertools import islice
import json
import logging
import math
import os
from pathlib import Path, PurePosixPath
import re
import signal
import sys
from urllib.parse import urlsplit

from app.ai import profile_validation
from app.ai.chatgpt_pool_profiles import (
    POOL_PROFILE_PREFIX,
    get_pool_profile,
    is_pool_profile,
    is_pool_text_model,
)
from app.ai.claude_backend_utils import SIGNAL_TIMEOUT, apply_agent_venv_path
from app.ai.profiles import ProfileManager, effective_api_timeout_ms
from app.auth import create_token
from app.browser.process_utils import taskkill_tree
from app.config import AI_BOT_ROLE, AI_BOT_USER_ID, BACKEND_PORT, BASE_DIR
from app.platform import IS_WINDOWS, find_posix_bash, prepend_to_path
from app.text_utils import sanitize_text

logger = logging.getLogger(__name__)

_MAX_TEXT_BYTES = 16 * 1024 * 1024
_MAX_OUTPUT = 30_000
_MAX_MATCHES = 200
_SHARED_READS = (
    'knowledge',
    'stores',
    'store-data',
    'downloads',
    '.claude/skills',
    'CLAUDE.md',
)
_PRIVATE_PARTS = frozenset({
    '.git',
    '.venv',
    '.ssh',
    '__pycache__',
    '.mcp.json',
    '.direct-history.json',
    'id_rsa',
    'id_ed25519',
    'profiles.json',
})


class ToolError(ValueError):
    """A tool failure the model can act on."""


@dataclass(frozen=True)
class ToolOutput:
    text: str
    is_error: bool = False


def _definition(name: str, description: str, required: str, **properties):
    fields = dict.fromkeys(required.split(), 'string') | properties
    return {
        'name': name,
        'description': description,
        'input_schema': {
            'type': 'object',
            'required': required.split(),
            'properties': {
                key: {'type': value} if isinstance(value, str) else value
                for key, value in fields.items()
            },
        },
    }


_QUESTION = {
    'type': 'object',
    'required': ['question'],
    'properties': {
        'question': {'type': 'string'},
        'header': {'type': 'string'},
        'multiSelect': {'type': 'boolean'},
        'options': {
            'type': 'array',
            'items': {
                'type': 'object',
                'required': ['label'],
                'properties': {
                    'label': {'type': 'string'},
                    'description': {'type': 'string'},
                },
            },
        },
    },
}

BUILTIN_TOOLS = (
    _definition(
        'Read',
        'Read a text file, defaulting to the first 200 lines.',
        'path',
        line_offset='integer',
        n_lines='integer',
    ),
    _definition('Write', 'Write full text into a task file.', 'path content'),
    _definition(
        'Edit',
        'Replace exactly one matching string in a task file.',
        'path old_string new_string',
    ),
    _definition(
        'Glob', 'Find files matching a glob.', 'pattern', path='string'
    ),
    _definition(
        'Grep', 'Find lines matching a regex.', 'pattern', path='string'
    ),
    _definition(
        'Bash',
        'Run a shell command in the task workspace (default 120s).',
        'command',
        timeout='number',
    ),
    _definition('Skill', 'Load instructions for a workspace skill.', 'skill'),
    _definition(
        'AskUserQuestion',
        'Ask the operator and wait for answers.',
        'questions',
        questions={'type': 'array', 'items': _QUESTION},
    ),
    _definition(
        'ExitPlanMode', 'Submit the Markdown plan for approval.', 'plan'
    ),
)


def clip_output(text: str) -> str:
    return (
        text
        if len(text) <= _MAX_OUTPUT
        else (text[:_MAX_OUTPUT] + '\n[Output truncated.]')
    )


class WorkspaceTools:
    """Synchronous file operations; call from a worker thread."""

    def __init__(self, cwd: Path, home: Path):
        self.cwd = cwd
        self.home = home

    def _confine(self, path: Path, *, write: bool = False) -> Path:
        root, home, target = (
            self.cwd.resolve(),
            self.home.resolve(),
            path.resolve(),
        )
        shared = tuple(home / name for name in _SHARED_READS)
        in_task = root != home and target.is_relative_to(root)
        if target.is_relative_to(home / 'data'):
            raise ToolError('Application data is outside the task workspace.')
        if write:
            allowed = target.is_relative_to(root) and not any(
                target.is_relative_to(p) for p in shared
            )
            if root == home:
                allowed = False
        else:
            allowed = (
                in_task
                or target == home
                or any(target.is_relative_to(p) for p in shared)
            )
        parts = {part.casefold() for part in target.parts[1:]}
        if not allowed or any(
            part in _PRIVATE_PARTS or part.startswith('.env') for part in parts
        ):
            raise ToolError('Path is outside the allowed workspace files.')
        if write and any(p in parts for p in ('skills', 'generated_images')):
            if '.claude' in parts or 'generated_images' in parts:
                raise ToolError('Use the MCP tool to update managed files.')
        return target

    def _path(self, path: str | None, *, write: bool = False) -> Path:
        return self._confine(
            self.cwd / Path(path or '.').expanduser(), write=write
        )

    @staticmethod
    def _text(path: Path, max_bytes: int = _MAX_TEXT_BYTES) -> str:
        if not path.is_file():
            raise ToolError(f'Not a file: {path.name}')
        with path.open('rb') as file:
            raw = file.read(max_bytes + 1)
        if len(raw) > max_bytes:
            raise ToolError(f'File exceeds the {max_bytes}-byte text limit.')
        if b'\0' in raw:
            raise ToolError(f'Not a text file: {path.name}')
        return raw.decode('utf-8-sig')

    def read(self, path: str, line_offset: int = 1, n_lines: int = 200) -> str:
        if not (line_offset >= 1 and 1 <= n_lines <= 2000):
            raise ToolError(
                'Use line_offset >= 1 and n_lines between 1 and 2000.'
            )
        lines = self._text(self._path(path)).splitlines()
        selected = islice(lines, line_offset - 1, line_offset - 1 + n_lines)
        return clip_output(
            '\n'.join(
                f'{n}\t{line}' for n, line in enumerate(selected, line_offset)
            )
        )

    def write(self, path: str, content: str) -> str:
        target = self._path(path, write=True)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(sanitize_text(content), encoding='utf-8', newline='')
        return f'Wrote {len(content)} characters to {path}.'

    def edit(self, path: str, old_string: str, new_string: str) -> str:
        target = self._path(path, write=True)
        original = self._text(target)
        if not old_string or original.count(old_string) != 1:
            raise ToolError('old_string must match exactly once.')
        target.write_text(
            original.replace(old_string, sanitize_text(new_string), 1),
            encoding='utf-8',
            newline='',
        )
        return f'Updated {path}.'

    def _walk_files(self, base: Path):
        if base.is_file():
            yield base.name, base
            return
        if not base.is_dir():
            raise ToolError('Search path does not exist.')
        seen = set()
        for parent, dirs, files in os.walk(base, followlinks=True):
            parent = Path(parent)
            dirs[:] = sorted(d for d in dirs if self._walkable(parent / d))
            real = parent.resolve()
            if real in seen:
                dirs.clear()
                continue
            seen.add(real)
            for entry in sorted(files):
                path = parent / entry
                if self._walkable(path):
                    yield path.relative_to(base).as_posix(), path.resolve()

    def _walkable(self, path: Path) -> bool:
        try:
            self._confine(path)
            return True
        except (ToolError, OSError, RuntimeError):
            return False

    def glob(self, pattern: str, path: str | None = None) -> str:
        base = self._path(path)
        patterns = (pattern, pattern.removeprefix('**/'))
        matches = (
            rel
            for rel, _ in self._walk_files(base)
            if any(PurePosixPath(rel).match(p) for p in patterns if p)
        )
        return (
            clip_output('\n'.join(islice(matches, _MAX_MATCHES)))
            or 'No matches.'
        )

    def grep(self, pattern: str, path: str | None = None) -> str:
        regex = re.compile(pattern)
        hits = []
        for rel, file in self._walk_files(self._path(path)):
            try:
                text = self._text(file, 2 * 1024 * 1024)
            except (OSError, ToolError, UnicodeError):
                continue
            for n, line in enumerate(text.splitlines(), 1):
                if regex.search(line):
                    hits.append(f'{rel}:{n}:{line[:500]}')
                    if len(hits) >= _MAX_MATCHES:
                        return clip_output('\n'.join(hits))
        return clip_output('\n'.join(hits)) or 'No matches.'

    def skill(self, skill: str) -> str:
        if not re.fullmatch(r'[a-zA-Z0-9_-]+', skill):
            raise ToolError('Use a workspace skill name, not a path.')
        for root in (self.cwd, self.home):
            path = self._confine(
                root / '.claude' / 'skills' / skill / 'SKILL.md'
            )
            if path.is_file():
                return self._text(path)
        raise ToolError(f'Skill not found: {skill}')


def _shell_launch(command: str, task_id: str, store_slug: str | None):
    env = os.environ.copy()
    for key in (
        'OPENAI_API_KEY',
        'ANTHROPIC_API_KEY',
        'ANTHROPIC_AUTH_TOKEN',
        'JWT_SECRET',
    ):
        env.pop(key, None)
    env.update(VIBE_TASK_ID=task_id, PYTHONUTF8='1')
    shell = find_posix_bash(env.get('PATH'))
    if IS_WINDOWS and shell:
        prepend_to_path(env, Path(shell).parent)
    apply_agent_venv_path(env, store_slug)
    if IS_WINDOWS and not shell:
        return [env.get('COMSPEC') or 'cmd.exe', '/d', '/c', command], env
    return [shell or 'bash', '-c', command], env


async def _discard(stream: asyncio.StreamReader) -> None:
    while await stream.read(65_536):
        pass


async def _drain_bridge(proc, stderr_task=None) -> None:
    await asyncio.gather(
        _discard(proc.stdout), stderr_task or _discard(proc.stderr)
    )
    await proc.wait()


async def _drained(drain: asyncio.Task) -> bool:
    try:
        await asyncio.wait_for(asyncio.shield(drain), SIGNAL_TIMEOUT)
    except TimeoutError:
        return False
    return True


def _signal_group(
    proc: asyncio.subprocess.Process, sig: signal.Signals
) -> None:
    try:
        os.killpg(proc.pid, sig)
    except ProcessLookupError:
        pass


async def _reap(proc, drain: asyncio.Task, *, graceful=False) -> None:
    if graceful and await _drained(drain):
        return
    if IS_WINDOWS:
        if proc.returncode is None:
            await taskkill_tree(proc.pid, timeout=SIGNAL_TIMEOUT)
            try:
                proc.kill()
            except ProcessLookupError:
                pass
    else:
        _signal_group(proc, signal.SIGTERM)
        if await _drained(drain):
            return
        _signal_group(proc, signal.SIGKILL)
    if not await _drained(drain):
        drain.cancel()
        await asyncio.gather(drain, return_exceptions=True)
        logger.warning('Child PID %s did not drain after termination', proc.pid)


async def _spawn(*args, **kwargs) -> asyncio.subprocess.Process:
    pending = asyncio.create_task(
        asyncio.create_subprocess_exec(
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=not IS_WINDOWS,
            **kwargs,
        )
    )
    try:
        return await asyncio.shield(pending)
    except asyncio.CancelledError:
        result = (await asyncio.gather(pending, return_exceptions=True))[0]
        if isinstance(result, asyncio.subprocess.Process):
            await _reap(result, asyncio.create_task(result.communicate()))
        raise


async def run_bash(
    cwd: Path,
    task_id: str,
    store_slug: str | None,
    *,
    command: str,
    timeout: float = 120,
) -> ToolOutput:
    if not math.isfinite(timeout) or timeout <= 0:
        raise ToolError('Bash timeout must be a positive number of seconds.')
    argv, env = await asyncio.to_thread(
        _shell_launch, command, task_id, store_slug
    )
    proc = await _spawn(
        *argv, stdin=asyncio.subprocess.DEVNULL, cwd=cwd, env=env
    )
    drain = asyncio.create_task(proc.communicate())
    try:
        out, err = await asyncio.wait_for(asyncio.shield(drain), timeout)
    except TimeoutError:
        await _reap(proc, drain)
        return ToolOutput(f'Bash timed out after {timeout}s.', True)
    except asyncio.CancelledError:
        await _reap(proc, drain)
        raise
    output = clip_output(
        '\n'.join(
            b.decode('utf-8', errors='replace').rstrip()
            for b in (out, err)
            if b
        )
    )
    if proc.returncode != 0:
        output = f'Bash exited with code {proc.returncode}.\n{output}'
    return ToolOutput(output or '(no output)', proc.returncode != 0)


class McpBridge:
    """One live JSON-RPC transport to the task's local MCP server."""

    def __init__(self, task_id: str, *, command=None, cwd: Path | None = None):
        self.task_id = task_id
        self.command = command
        self.cwd = cwd or BASE_DIR
        self.proc: asyncio.subprocess.Process | None = None
        self._stderr_task: asyncio.Task | None = None
        self._lock = asyncio.Lock()
        self._seq = 0

    async def start(self) -> list[dict]:
        command = self.command
        if command is None:
            command = [
                sys.executable,
                '-m',
                'app.mcp_server',
                '--token',
                create_token(AI_BOT_USER_ID, AI_BOT_ROLE),
                '--port',
                str(BACKEND_PORT),
                '--task-id',
                self.task_id,
            ]
        self.proc = await _spawn(
            *command,
            cwd=self.cwd,
            stdin=asyncio.subprocess.PIPE,
            limit=8 * 1024 * 1024,
            env={**os.environ, 'PYTHONUTF8': '1'},
        )
        self._stderr_task = asyncio.create_task(_discard(self.proc.stderr))
        async with asyncio.timeout(30):
            await self._rpc(
                'initialize',
                {
                    'protocolVersion': '2024-11-05',
                    'capabilities': {},
                    'clientInfo': {
                        'name': 'vibe-seller-direct',
                        'version': '1',
                    },
                },
            )
            await self._send({'method': 'notifications/initialized'})
            listed = await self._rpc('tools/list', {})
        if not isinstance(listed.get('tools'), list):
            raise ToolError('Invalid MCP tool list.')
        return listed['tools']

    async def _send(self, frame: dict) -> None:
        if self.proc is None or self.proc.stdin is None:
            raise ToolError('MCP bridge is closed.')
        data = json.dumps({'jsonrpc': '2.0', **frame}) + '\n'
        self.proc.stdin.write(data.encode('utf-8'))
        await self.proc.stdin.drain()

    async def _rpc(self, method: str, params: dict) -> dict:
        async with self._lock:
            if self.proc is None or self.proc.stdout is None:
                raise ToolError('MCP bridge is closed.')
            self._seq += 1
            req_id = self._seq
            await self._send({'id': req_id, 'method': method, 'params': params})
            while line := await self.proc.stdout.readline():
                try:
                    frame = json.loads(line)
                except (ValueError, UnicodeError):
                    continue
                if not isinstance(frame, dict) or frame.get('id') != req_id:
                    continue
                result = frame.get('result')
                if 'error' in frame or not isinstance(result, dict):
                    raise ToolError(f'MCP request failed: {method}.')
                return result
            raise ToolError(f'MCP server exited during {method}.')

    async def call_tool(self, name: str, arguments: dict) -> str:
        result = await self._rpc(
            'tools/call', {'name': name, 'arguments': arguments}
        )
        text = '\n'.join(
            part['text']
            for part in result.get('content', [])
            if part.get('type') == 'text' and isinstance(part.get('text'), str)
        )
        if result.get('isError'):
            raise ToolError(text or 'MCP tool failed.')
        return text

    async def close(self) -> None:
        proc, self.proc = self.proc, None
        if proc is not None:
            proc.stdin.close()
            drain = asyncio.create_task(_drain_bridge(proc, self._stderr_task))
            await _reap(proc, drain, graceful=True)
            self._stderr_task = None


@dataclass(frozen=True)
class Endpoint:
    url: str
    model: str
    headers: dict = field(repr=False)
    account_id: str | None = None


def endpoint_for(protocol: str, env: dict) -> Endpoint:
    def value(key: str) -> str:
        return (env.get(key) or '').strip()

    source = protocol.upper()
    if not value(f'{source}_BASE_URL'):
        source = 'OPENAI' if source == 'ANTHROPIC' else 'ANTHROPIC'
    base = value(f'{source}_BASE_URL').rstrip('/')
    model = profile_validation._CONTEXT_TAG_RE.sub(
        '', value(f'{source}_MODEL')
    ).strip()
    parts = urlsplit(base)
    if (
        not model
        or parts.scheme not in ('http', 'https')
        or not parts.hostname
        or '@' in parts.netloc
        or any(c in base for c in '{}?#')
    ):
        raise ValueError(
            f'Configure a valid HTTP(S) base URL and model for {protocol}.'
        )

    anthropic = protocol == 'anthropic'
    if anthropic and source == 'ANTHROPIC':
        headers = profile_validation._auth_headers(env)
    else:
        key = (
            value('OPENAI_API_KEY')
            if source == 'OPENAI'
            else (value('ANTHROPIC_AUTH_TOKEN') or value('ANTHROPIC_API_KEY'))
        )
        headers = {'Authorization': f'Bearer {key}'} if key else {}
    if parts.path.endswith('/v1'):
        base = base.removesuffix('/v1')
    if anthropic:
        headers['anthropic-version'] = profile_validation._ANTHROPIC_VERSION
        return Endpoint(profile_validation._probe_url(base), model, headers)
    return Endpoint(f'{base}/v1/chat/completions', model, headers)


def api_settings(
    profile_id: str,
    model_override: str | None = None,
) -> tuple[str, Endpoint, Endpoint | None, float]:
    env = ProfileManager.get_env_for_profile(profile_id)
    timeout = effective_api_timeout_ms(env) / 1000
    if is_pool_profile(profile_id):
        profile = get_pool_profile(profile_id)
        if profile is None:
            raise ValueError('选择的 ChatGPT 号池账号当前不可用')
        model = model_override or profile['env']['OPENAI_MODEL']
        if not is_pool_text_model(model):
            raise ValueError('请选择号池对话模型')
        account_id = profile_id.removeprefix(POOL_PROFILE_PREFIX)
        return 'openai', Endpoint('', model, {}, account_id), None, timeout
    if model_override is not None:
        env = {
            **env,
            'ANTHROPIC_MODEL': model_override,
            'OPENAI_MODEL': model_override,
        }
    profile = ProfileManager.get_profile(profile_id) or {}
    api_format = profile.get('api_format') or 'auto'
    if api_format not in ('auto', 'anthropic', 'openai'):
        raise ValueError('api_format must be auto, anthropic, or openai.')
    protocol = 'openai' if api_format == 'openai' else 'anthropic'
    endpoint = endpoint_for(protocol, env)
    alternate = endpoint_for('openai', env) if api_format == 'auto' else None
    return protocol, endpoint, alternate, timeout


def text_history(messages: Iterable[dict]) -> list[dict]:
    history = []
    for msg in messages:
        if not isinstance(msg, dict) or msg.get('role') not in (
            'user',
            'assistant',
        ):
            continue
        text = msg.get('content')
        if isinstance(text, list):
            text = '\n\n'.join(
                b['text']
                for b in text
                if isinstance(b, dict)
                and b.get('type') == 'text'
                and isinstance(b.get('text'), str)
            )
        if isinstance(text, str) and text.strip():
            history.append({'role': msg['role'], 'content': text})
    return history


def mcp_tool_definitions(discovered: list[dict]) -> dict[str, dict]:
    tools = {}
    for tool in discovered:
        if not isinstance(tool, dict):
            continue
        name = tool.get('name')
        if isinstance(name, str) and name.startswith('vibe_seller_'):
            tools[name] = {
                'name': name,
                'description': tool.get('description') or '',
                'input_schema': tool.get('inputSchema')
                or {'type': 'object', 'properties': {}},
            }
    return tools


def request_body(
    protocol: str,
    model: str,
    system: str,
    messages: list[dict],
    tools: list[dict],
) -> dict:
    if protocol == 'anthropic':
        joined = []
        for item in messages:
            blocks = item['content']
            if isinstance(blocks, str):
                blocks = [{'type': 'text', 'text': blocks}]
            if joined and joined[-1]['role'] == item['role']:
                joined[-1]['content'].extend(blocks)
            else:
                joined.append({'role': item['role'], 'content': list(blocks)})
        body = {
            'model': model,
            'messages': joined,
            'tools': tools,
            'max_tokens': 8192,
        }
        if system:
            body['system'] = system
        return body
    return {
        'model': model,
        'messages': ([{'role': 'system', 'content': system}] if system else [])
        + messages,
        'tools': [
            {
                'type': 'function',
                'function': {
                    'name': t['name'],
                    'description': t['description'],
                    'parameters': t['input_schema'],
                },
            }
            for t in tools
        ],
    }


@dataclass(frozen=True)
class ToolCall:
    call_id: str
    name: str
    args: dict | None


@dataclass(frozen=True)
class AssistantReply:
    message: dict
    text: str
    thinking: str
    calls: list[ToolCall]
    stop_reason: str | None


def _arguments(raw) -> dict | None:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (ValueError, RecursionError):
            return None
    return raw if isinstance(raw, dict) else None


def _call(call_id, name, args) -> ToolCall:
    if (
        not isinstance(call_id, str)
        or not call_id
        or not isinstance(name, str)
        or not name
    ):
        raise ValueError('Provider returned a tool call without an id or name.')
    return ToolCall(call_id, name, args)


def parse_reply(protocol: str, data: dict) -> AssistantReply:
    if not isinstance(data, dict):
        raise ValueError('Expected a JSON object from the provider.')
    if protocol == 'anthropic':
        blocks = data['content']
        if not isinstance(blocks, list) or not all(
            isinstance(b, dict) for b in blocks
        ):
            raise ValueError('Invalid Anthropic message content.')
        return AssistantReply(
            {'role': 'assistant', 'content': blocks},
            '\n\n'.join(b['text'] for b in blocks if b.get('type') == 'text'),
            '\n\n'.join(
                b['thinking'] for b in blocks if b.get('type') == 'thinking'
            ),
            [
                _call(b.get('id'), b.get('name'), _arguments(b.get('input')))
                for b in blocks
                if b.get('type') == 'tool_use'
            ],
            data.get('stop_reason'),
        )
    choice = data['choices'][0]
    msg = choice['message']
    message = {'role': 'assistant', 'content': msg.get('content')}
    text = msg.get('content') or msg.get('refusal') or ''
    thinking = msg.get('reasoning_content') or msg.get('reasoning') or ''
    for key in ('reasoning_content', 'reasoning', 'refusal', 'tool_calls'):
        if msg.get(key) is not None:
            message[key] = msg[key]
    calls = []
    for tc in message.get('tool_calls') or []:
        fn = tc['function']
        calls.append(
            _call(tc.get('id'), fn.get('name'), _arguments(fn.get('arguments')))
        )
    if not isinstance(text, str) or not isinstance(thinking, str):
        raise ValueError('Invalid OpenAI message content.')
    return AssistantReply(
        message, text, thinking, calls, choice.get('finish_reason')
    )


def tool_replies(
    protocol: str, results: list[tuple[ToolCall, ToolOutput]]
) -> list[dict]:
    if protocol == 'anthropic':
        return [
            {
                'role': 'user',
                'content': [
                    {
                        'type': 'tool_result',
                        'tool_use_id': call.call_id,
                        'content': out.text,
                        'is_error': out.is_error,
                    }
                    for call, out in results
                ],
            }
        ]
    return [
        {'role': 'tool', 'tool_call_id': call.call_id, 'content': out.text}
        for call, out in results
    ]
