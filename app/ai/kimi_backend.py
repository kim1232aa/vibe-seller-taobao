"""Task sessions backed by one Kimi Code CLI print-mode process."""

import asyncio
from collections.abc import Mapping
from datetime import UTC, datetime
import json
import logging
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys

from app import kimi_cli_install
from app.ai import claude_backend_persist, claude_backend_utils
from app.ai.catalog_read import should_mark_catalog_read
from app.ai.claude_backend_utils import (
    AGENT_DEBUG,
    DRAIN_TIMEOUT,
    INTERRUPT_TIMEOUT,
    SIGNAL_TIMEOUT,
    apply_agent_venv_path,
    get_next_seq,
)
from app.ai.compaction import build_history_prompt, dump_history_file
from app.ai.model_pricing import provider_for_preset
from app.ai.private_mcp_config import write_private_mcp_config
from app.ai.profiles import (
    DEFAULT_PROFILE_ID,
    ProfileManager,
    model_sees_images,
    preset_id_for_env,
)
from app.ai.skill_gate_utils import find_skill_md
from app.ai.stop_gates import record_skill_load
from app.ai.task_status_reconcile import reconcile_streaming_run_status
from app.auth import create_token
from app.browser.process_utils import taskkill_tree
from app.config import AI_BOT_USER_ID, BACKEND_PORT, BASE_DIR
from app.custom_mcp import load_launch_servers
from app.database import async_session
from app.errors import categorize_error_text
from app.events.bus import event_bus
from app.models.task import Task
from app.models.task_message import TaskMessage
from app.platform import IS_WINDOWS
from app.schedule_plan_review import (
    emit_proposal_events,
    end_planner_with_proposal,
)
from app.task_states import TaskStatus, can_transition
from app.workspace.manager import VIBE_SELLER_DIR, workspace_manager

logger = logging.getLogger(__name__)

_AUTH_ERROR = re.compile(
    r'\b(?:401|authentication(?:_failed)?|unauthori[sz]ed|login|not logged in'
    r'|missing (?:provider )?credentials)\b',
    re.IGNORECASE,
)
_AUTH_NOTICE = (
    'Kimi Code CLI could not authenticate. Run `kimi login` or check the '
    'credentials configured for the selected Kimi Code model.'
)


def _find_kimi_binary() -> str | None:
    override = os.environ.get('KIMI_CLI_BIN')
    if override:
        path = Path(override).expanduser()
        if (
            not IS_WINDOWS
            or path.suffix.lower() in {'.exe', '.cmd', '.bat', '.com'}
        ) and claude_backend_utils._is_spawnable(path):
            return str(path.absolute())
    for path in kimi_cli_install.binary_candidates(
        VIBE_SELLER_DIR, windows=IS_WINDOWS
    ):
        if claude_backend_utils._is_spawnable(path):
            return str(path.absolute())
    found = shutil.which('kimi')
    return os.path.abspath(found) if found else None


def resolve_kimi_binary() -> str:
    """Return the managed Kimi executable or fall back to the CLI name."""
    return _find_kimi_binary() or 'kimi'


def kimi_binary_available() -> bool:
    """Whether a concrete Kimi executable is available on this host."""
    return _find_kimi_binary() is not None


def _model(env: Mapping[str, str]) -> str | None:
    return env.get('KIMI_MODEL') or env.get('ANTHROPIC_MODEL') or None


def _write_agent_file(
    ws_dir: Path, system_prompt: str, *, planning: bool
) -> Path:
    frontmatter = '---\nname: vibe-task\ndescription: Vibe Seller task runner\n'
    guidance = ''
    if planning:
        frontmatter += 'tools: [Read, Grep, Glob, "mcp__vibe-seller__*"]\n'
        guidance = (
            '\n\nThis is a read-only planning turn. Inspect only; do not edit '
            'files, perform the task, or call MCP tools that change state. '
            'Do not call ExitPlanMode. Output a concise Markdown plan as '
            'your final reply, then stop for review.'
        )
    path = ws_dir / '.kimi-agent.md'
    path.write_text(
        frontmatter
        + '---\n${base_prompt}\n\n'
        + system_prompt
        + guidance
        + '\n',
        encoding='utf-8',
    )
    return path


def build_kimi_command(
    prompt: str,
    ws_dir: Path,
    *,
    resume_session_id: str | None = None,
    system_prompt_extra: str = '',
    mode: str = 'execute',
    env: Mapping[str, str] | None = None,
    binary: str | None = None,
) -> list[str]:
    """Build a print-mode command and, on fresh starts, its agent file."""
    cmd = [
        binary or resolve_kimi_binary(),
        '-p',
        prompt,
        '--output-format',
        'stream-json',
    ]
    if resume_session_id:
        cmd.extend(['-S', resume_session_id])
    for directory in dict.fromkeys((ws_dir, VIBE_SELLER_DIR)):
        if directory.exists():
            cmd.extend(['--add-dir', str(directory)])
    model = _model(os.environ if env is None else env)
    if model:
        cmd.extend(['--model', model])
    planning = mode == 'plan_then_execute'
    if not resume_session_id and (system_prompt_extra.strip() or planning):
        agent_file = _write_agent_file(
            ws_dir, system_prompt_extra, planning=planning
        )
        cmd.extend(['--agent-file', str(agent_file)])
    return cmd


def _spawn_command(cmd: list[str], env: dict[str, str]) -> list[str]:
    """Run npm's entry point directly rather than passing prompt text to cmd.exe."""
    shim = Path(cmd[0])
    if not IS_WINDOWS or shim.suffix.lower() not in {'.cmd', '.bat'}:
        return cmd
    modules = (
        shim.parent.parent
        if shim.parent.name == '.bin'
        else shim.parent / 'node_modules'
    )
    entry = modules.joinpath(*kimi_cli_install.PACKAGE, 'dist', 'main.mjs')
    node = shutil.which('node.exe', path=env.get('PATH'))
    if not node or not entry.is_file():
        raise FileNotFoundError(
            'Cannot run the Kimi Code npm shim without Node.js and its npm '
            'entry point. Repair the npm install or set KIMI_CLI_BIN to '
            'the native kimi.exe.'
        )
    return [node, str(entry), *cmd[1:]]


def _tool_arguments(raw: object) -> dict:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            return {}
    return raw if isinstance(raw, dict) else {}


class KimiSession(claude_backend_persist._PersistMixin):
    """A single prompt with streamed output and no live input channel."""

    def __init__(
        self,
        task_id: str,
        prompt: str,
        store_slug: str | None = None,
        system_prompt_extra: str = '',
        mode: str = 'execute',
        profile_id: str = DEFAULT_PROFILE_ID,
        message_history: list[dict] | None = None,
        no_store: bool = False,
        auto_approve_plan: bool = False,
        task_dir: Path | None = None,
        persist_prompt: bool = True,
        model_override: str | None = None,
    ):
        self.task_id = task_id
        self.prompt = prompt
        self.store_slug = store_slug
        self.system_prompt_extra = system_prompt_extra
        self.mode = mode
        self.profile_id = profile_id
        self.model_override = model_override
        self.message_history = message_history or []
        self.no_store = no_store
        self.auto_approve_plan = auto_approve_plan
        self.task_dir = task_dir
        self.persist_prompt = persist_prompt
        self.resume_session_id: str | None = None
        self._model_id: str | None = None
        self._usage_provider: str | None = None
        self._proc: asyncio.subprocess.Process | None = None
        self._task: asyncio.Task | None = None
        self._result_text = ''
        self._last_result_event = ''
        self._agent_success = False
        self._reported_success = False
        self._is_error_result = False
        self._error_category: str | None = None
        self._fatal_error: str | None = None
        self.session_id: str | None = None
        self.done = asyncio.Event()
        self.plan_saved_event = asyncio.Event()
        self.plan_text = ''
        self._executing = mode != 'plan_then_execute'
        self._pending_questions: dict[str, dict] = {}
        self._last_pending_questions: dict[str, dict] = {}
        self._had_tool_use = False
        self._asked_user_question = False
        self._tool_use_since_answer = False
        self._status_reconciled = False
        self._stopping = False
        self._loaded_skills: set[str] = set()
        self._catalog_read = False
        self._emit_lock = asyncio.Lock()
        self._stop_lock = asyncio.Lock()
        self._assistant_parts: list[str] = []
        self._exec_phase_text_parts: list[str] = []
        self._unstructured_auth = False
        self._mcp_restore: tuple[Path, os.stat_result, dict] | None = None

    def _register_vibe_seller_mcp(
        self, ws_dir: Path, custom_mcp: Mapping[str, dict],
    ) -> None:
        builtin = {
            'vibe-seller': {
                'command': sys.executable,
                'args': [
                    '-m', 'app.mcp_server',
                    '--token', create_token(AI_BOT_USER_ID, 'ai_bot'),
                    '--port', str(BACKEND_PORT),
                    '--task-id', self.task_id,
                ],
                'cwd': str(BASE_DIR),
            }
        }
        servers = dict(builtin)
        for name, config in custom_mcp.items():
            entry = dict(config)
            if entry.pop('type') == 'sse':
                entry['transport'] = 'sse'
            servers[name] = entry
        path = ws_dir / '.kimi-code' / 'mcp.json'
        write_private_mcp_config(path, {'mcpServers': servers})
        if custom_mcp:
            self._mcp_restore = (path, path.stat(), {'mcpServers': builtin})

    async def _restore_builtin_mcp(self) -> None:
        pending, self._mcp_restore = self._mcp_restore, None
        if pending is None:
            return
        path, original, config = pending

        def restore() -> None:
            try:
                current = path.stat()
                if (current.st_ino, current.st_mtime_ns) == (
                    original.st_ino, original.st_mtime_ns,
                ):
                    write_private_mcp_config(path, config)
            except FileNotFoundError:
                pass
            except OSError:
                logger.warning('Could not clear custom MCP for %s', self.task_id)

        await asyncio.to_thread(restore)

    def _prepare_launch(
        self, ws_dir: Path, custom_mcp: Mapping[str, dict] | None = None,
    ) -> tuple[list[str], dict[str, str]]:
        ws_dir.mkdir(parents=True, exist_ok=True)
        env = ProfileManager.get_env_for_profile(self.profile_id).copy()
        if self.model_override is not None:
            env['KIMI_MODEL'] = self.model_override
        self._model_id = _model(env)
        preset = preset_id_for_env(env)
        self._usage_provider = provider_for_preset(
            preset if preset != 'default' else None
        )
        env.update(
            KIMI_CODE_TRUST_WORKSPACE='1',
            PYTHONUTF8='1',
            VIBE_TASK_ID=self.task_id,
        )
        apply_agent_venv_path(env, self.store_slug)
        self._register_vibe_seller_mcp(ws_dir, custom_mcp or {})

        prompt = self.prompt
        if self.message_history and not self.resume_session_id:
            history_file = dump_history_file(self.task_id, self.message_history)
            history = build_history_prompt(self.message_history, history_file)
            if history:
                prompt = history + '\n\n---\n\n' + prompt
        cmd = build_kimi_command(
            prompt,
            ws_dir,
            resume_session_id=self.resume_session_id,
            system_prompt_extra=self.system_prompt_extra,
            mode=self.mode,
            env=env,
        )
        skills_dir = ws_dir / '.claude' / 'skills'
        if skills_dir.is_dir():
            cmd.extend(['--skills-dir', str(skills_dir)])
        return _spawn_command(cmd, env), env

    def _model_capabilities(self) -> tuple[str | None, bool | None]:
        return self._model_id, model_sees_images(self._model_id)

    async def start(self) -> None:
        """Spawn the CLI and start its sole turn's stream readers."""
        try:
            if self.task_dir is None:
                self.task_dir = await workspace_manager.prepare_task_workspace(
                    self.task_id
                )
            else:
                await workspace_manager.ensure_init()
            ws_dir = self.task_dir.absolute()
            custom_mcp = await load_launch_servers()
            cmd, env = await asyncio.to_thread(
                self._prepare_launch, ws_dir, custom_mcp
            )
            if not self._stopping and self.persist_prompt and not self.message_history:
                await self._persist_opening_prompt()
            if self._stopping:
                await self._restore_builtin_mcp()
                return
            process_group = (
                {'creationflags': subprocess.CREATE_NEW_PROCESS_GROUP}
                if IS_WINDOWS
                else {'start_new_session': True}
            )
            self._proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=100 * 1024 * 1024,
                cwd=str(ws_dir),
                env=env,
                **process_group,
            )
            self._task = asyncio.create_task(self._stream_output(self._proc))
            if self._stopping:
                await self.stop()
        except BaseException:
            try:
                await self._restore_builtin_mcp()
            finally:
                self.done.set()
            raise

    def is_process_alive(self) -> bool:
        return self._proc is not None and self._proc.returncode is None

    @property
    def running(self) -> bool:
        return self.is_process_alive() and not self._stopping

    async def send_user_message(self, message: str) -> bool:
        """Print mode cannot accept more input; use a new process with -S."""
        return False

    async def submit_answer(self, request_id: str, answers: dict) -> bool:
        """There is no live question channel in print mode."""
        return False

    async def approve_plan(self) -> bool:
        """A saved plan is handled by the caller in a separate launch."""
        return False

    async def reject_plan(self, feedback: str = '') -> bool:
        """A revision needs a new print-mode turn."""
        return False

    async def _force_kill(self, proc: asyncio.subprocess.Process) -> None:
        try:
            if IS_WINDOWS:
                await taskkill_tree(proc.pid, timeout=SIGNAL_TIMEOUT)
                if proc.returncode is None:
                    proc.kill()
            else:
                os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except OSError:
            logger.warning(
                'Could not kill Kimi process for %s',
                self.task_id[:8],
                exc_info=True,
            )

    async def stop(self) -> None:
        """Signal the isolated process group, then force-kill it if needed."""
        async with self._stop_lock:
            self._stopping = True
            proc, reader = self._proc, self._task
            if proc is not None and proc.returncode is None:
                try:
                    if IS_WINDOWS:
                        proc.send_signal(signal.CTRL_BREAK_EVENT)
                    else:
                        os.killpg(proc.pid, signal.SIGTERM)
                except (OSError, ValueError):
                    pass
                if reader is not None:
                    await asyncio.wait({reader}, timeout=INTERRUPT_TIMEOUT)
                if proc.returncode is None or (
                    not IS_WINDOWS and reader and not reader.done()
                ):
                    await self._force_kill(proc)
            if reader is not None and not reader.done():
                await asyncio.wait({reader}, timeout=DRAIN_TIMEOUT)
                if not reader.done():
                    reader.cancel()
                    await asyncio.gather(reader, return_exceptions=True)
            self.done.set()

    async def _read_stdout(self, stream: asyncio.StreamReader) -> None:
        while line := await stream.readline():
            text = line.decode('utf-8', errors='replace')
            try:
                event = json.loads(text)
            except json.JSONDecodeError:
                if _AUTH_ERROR.search(text):
                    self._unstructured_auth = True
                continue
            if isinstance(event, dict):
                await self.parse_kimi_stream_event(event)

    async def _read_stderr(self, stream: asyncio.StreamReader) -> None:
        while line := await stream.readline():
            if _AUTH_ERROR.search(line.decode('utf-8', errors='replace')):
                self._unstructured_auth = True
            if AGENT_DEBUG:
                logger.debug(
                    'Kimi stderr [%s]: %d bytes', self.task_id[:8], len(line)
                )

    async def _stream_output(self, proc: asyncio.subprocess.Process) -> None:
        return_code = -1
        try:
            async with asyncio.TaskGroup() as readers:
                readers.create_task(self._read_stdout(proc.stdout))
                readers.create_task(self._read_stderr(proc.stderr))
            return_code = await asyncio.wait_for(
                proc.wait(), timeout=INTERRUPT_TIMEOUT
            )
            await self._finish_turn(return_code)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception('Kimi CLI stream failed for %s', self.task_id[:8])
            self._is_error_result = True
            self._fatal_error = (
                self._fatal_error or 'Kimi Code CLI stream failed.'
            )
            if proc.returncode is None:
                await self._force_kill(proc)
        finally:
            self._last_pending_questions = dict(self._pending_questions)
            try:
                await self._restore_builtin_mcp()
                await event_bus.emit(
                    'agent_done',
                    {
                        'task_id': self.task_id,
                        'return_code': return_code,
                        'mode': self.mode,
                    },
                )
            finally:
                self.done.set()

    async def parse_kimi_stream_event(self, event: dict) -> None:
        """Translate one Kimi JSONL record into task conversation state."""
        kind, role = event.get('type'), event.get('role')
        if kind in ('session.resume_hint', 'init', 'system', 'result'):
            sid = event.get('session_id')
            if isinstance(sid, str) and sid and sid != self.session_id:
                self.session_id = sid
                if sid != self.resume_session_id:
                    await self._persist_session_id(sid)

        message = event.get('message')
        if not isinstance(message, dict):
            message = event
        if role == 'tool' or kind == 'tool_result':
            await self._emit_tool_result(message)
            return
        error = event.get('error') or message.get('error')
        if (
            kind == 'error'
            or (kind == 'result' and (event.get('is_error') or error))
            or (error and (kind == 'assistant' or role == 'assistant'))
        ):
            detail = json.dumps(error or event, ensure_ascii=False)
            self._is_error_result = True
            if _AUTH_ERROR.search(detail):
                self._error_category = 'auth_failed'
                self._fatal_error = _AUTH_NOTICE
                self._last_result_event = _AUTH_NOTICE
            elif not self._error_category:
                self._error_category = categorize_error_text(detail)
            return
        if role == 'assistant' or kind == 'assistant':
            await self._read_assistant(message)
        elif kind == 'user' and isinstance(message.get('content'), list):
            for block in message['content']:
                if (
                    isinstance(block, dict)
                    and block.get('type') == 'tool_result'
                ):
                    await self._emit_tool_result(block)
        elif kind == 'result':
            text = event.get('result')
            if isinstance(text, str) and text.strip():
                self._last_result_event = text
            self._reported_success = event.get('subtype') == 'success'

    async def _read_assistant(self, message: dict) -> None:
        content = message.get('content')
        if isinstance(content, str):
            await self._emit_assistant(content)
        elif isinstance(content, list):
            for block in content:
                if not isinstance(block, dict):
                    continue
                kind = block.get('type')
                if kind == 'text':
                    await self._emit_assistant(block.get('text'))
                elif kind == 'thinking' and isinstance(
                    block.get('thinking'), str
                ):
                    await self._emit_message('thinking', block['thinking'])
                elif kind == 'tool_use':
                    await self._emit_tool_use(
                        block.get('name'), block.get('input')
                    )
        calls = message.get('tool_calls')
        if isinstance(calls, list):
            for call in calls:
                if not isinstance(call, dict):
                    continue
                function = call.get('function')
                if isinstance(function, dict):
                    await self._emit_tool_use(
                        function.get('name'), function.get('arguments')
                    )

    async def _emit_assistant(self, text: object) -> None:
        if not isinstance(text, str) or not text.strip():
            return
        self._assistant_parts.append(text)
        if self._executing:
            self._exec_phase_text_parts.append(text)
        await self._emit_message('assistant', text)

    async def _emit_tool_result(self, event: dict) -> None:
        self._assistant_parts.clear()
        await self._emit_message(
            'tool_result', json.dumps(event, ensure_ascii=False)
        )

    async def _emit_tool_use(self, name: object, raw_args: object) -> None:
        if not isinstance(name, str) or not name:
            return
        args = _tool_arguments(raw_args)
        self._assistant_parts.clear()
        self._had_tool_use = True
        if name == 'AskUserQuestion':
            self._asked_user_question = True
            self._tool_use_since_answer = False
        else:
            self._tool_use_since_answer = True
        if name == 'Skill':
            skill = args.get('skill')
            if (
                isinstance(skill, str)
                and skill.strip()
                and skill not in self._loaded_skills
            ):
                self._loaded_skills.add(skill)
                await asyncio.to_thread(self._bind_known_skill, skill)
        if not self._catalog_read:
            path = args.get('file_path', args.get('path', ''))
            normalized = {
                **args,
                'file_path': str(path or '').replace('\\', '/'),
            }
            self._catalog_read = should_mark_catalog_read(name, normalized)
        await self._emit_message(
            'tool_use',
            json.dumps({'tool': name, 'input': args}, ensure_ascii=False),
        )

    def _bind_known_skill(self, skill: str) -> None:
        if Path(skill).name == skill and find_skill_md(
            self.task_dir or VIBE_SELLER_DIR, skill
        ):
            record_skill_load(self.task_id, skill)

    async def _finish_turn(self, return_code: int) -> None:
        if self._stopping:
            self._is_error_result = True
            self._fatal_error = (
                self._fatal_error or 'Kimi Code CLI was stopped.'
            )
            return
        if return_code != 0 or self._is_error_result:
            self._is_error_result = True
            if return_code != 0 and self._unstructured_auth:
                self._error_category = 'auth_failed'
                self._fatal_error = _AUTH_NOTICE
            detail = (
                self._fatal_error
                or f'Kimi Code CLI exited with code {return_code}.'
            )
            if return_code == 0 and not self._fatal_error:
                detail = 'Kimi Code CLI reported an execution error.'
            if self._had_tool_use:
                self._fatal_error = self._fatal_error or detail
            self._last_result_event = detail
            await self._emit_message('system', detail)
            return
        text = (
            self._last_result_event
            or '\n\n'.join(self._assistant_parts).strip()
        )
        if not self._executing:
            if text:
                await self._save_design_plan(text)
            else:
                self._is_error_result = True
                self._error_category = 'plan_not_delivered'
                self._fatal_error = (
                    'Kimi Code CLI finished planning without a plan.'
                )
            return
        self._agent_success = bool(text or self._reported_success)
        self._result_text = text
        await self._emit_message('result', text)
        if text:
            await self._save_result(text)

    async def _save_design_plan(self, plan_text: str) -> None:
        try:
            async with async_session() as db:
                task = await db.get(Task, self.task_id)
                if task is None or not can_transition(
                    task.status, TaskStatus.PLANNED
                ):
                    return
                now = datetime.now(UTC).isoformat()
                try:
                    history = json.loads(task.plan_history or '[]')
                except (json.JSONDecodeError, TypeError):
                    history = []
                if not isinstance(history, list):
                    history = []
                history.append({
                    'version': len(history) + 1,
                    'content': plan_text,
                    'created_at': now,
                })
                task.plan_history = json.dumps(history, ensure_ascii=False)
                task.plan = plan_text
                task.status = TaskStatus.PLANNED
                task.updated_at = now
                if (
                    self.session_id
                    and claude_backend_persist.session_matches_task(
                        task, self.profile_id, self.model_override
                    )
                ):
                    task.session_id = self.session_id
                if task.is_plan_only and task.schedule_id:
                    proposed = await end_planner_with_proposal(
                        db, task, task.schedule_id, plan_text
                    )
                    await db.commit()
                    await emit_proposal_events(
                        db, task, task.schedule_id, proposed
                    )
                else:
                    await db.commit()
                    await event_bus.emit(
                        'task_update',
                        {
                            'task_id': self.task_id,
                            'status': TaskStatus.PLANNED,
                            'plan': plan_text,
                            'error': None,
                        },
                    )
            self.plan_text = plan_text
            self.plan_saved_event.set()
        except Exception:
            logger.exception(
                'Could not save Kimi plan for %s', self.task_id[:8]
            )
            self._is_error_result = True
            self._fatal_error = 'Could not save the Kimi Code CLI plan.'

    async def _emit_message(self, role: str, content: str) -> None:
        """Broadcast a task message and store it in transcript order."""
        await event_bus.emit(
            'task_message',
            {'task_id': self.task_id, 'role': role, 'content': content},
        )
        reconciled = None
        try:
            async with self._emit_lock, async_session() as db:
                task = await db.get(Task, self.task_id)
                if task is None:
                    return
                seq = await get_next_seq(db, self.task_id)
                db.add(
                    TaskMessage(
                        task_id=self.task_id,
                        role=role,
                        content=content,
                        seq=seq,
                    )
                )
                task.updated_at = datetime.now(UTC).isoformat()
                if not self._status_reconciled:
                    reconciled = reconcile_streaming_run_status(task)
                    self._status_reconciled = True
                await db.commit()
            if reconciled:
                await event_bus.emit(
                    'task_update',
                    {'task_id': self.task_id, 'status': reconciled},
                )
        except Exception:
            logger.warning(
                'Could not persist Kimi message for %s',
                self.task_id[:8],
                exc_info=True,
            )
