"""Task agent backed by HTTP model requests instead of an agent CLI."""

import asyncio
from datetime import UTC, datetime
import json
import logging
from pathlib import Path
import uuid

import httpx
from sqlalchemy.exc import SQLAlchemyError

from app import ads_routing
from app.ai import claude_backend_persist, claude_backend_stream, direct_tools
from app.ai.bash_safety import check_skill_file_write, first_bash_deny
from app.ai.catalog_read import should_mark_catalog_read
from app.ai.chatgpt_pool_profiles import complete_pool_chat
from app.ai.direct_tools import Endpoint, ToolCall, ToolError, ToolOutput
from app.ai.image_guards import check_generated_image_write
from app.ai.profiles import DEFAULT_PROFILE_ID
from app.ai.question_policy import UNATTENDED_QUESTION_DENY, question_policy
from app.ai.question_wait import QuestionPark, answer_timeout_s, wait_for_answer
from app.ai.stop_gates import record_skill_load
from app.ai.tool_call_guards import tool_call_deny
from app.browser.bh_daemons import kill_bh_daemons
from app.browser.manager import atomic_write_json
from app.chatgpt_core.errors import ChatGPTCoreError
from app.config import VIBE_SELLER_DIR
from app.database import async_session
from app.events.bus import event_bus
from app.models.task import Task
from app.question_answers import expand_free_text_answers
from app.schedule_plan_review import record_plan_proposal
from app.task_states import TaskStatus, can_transition
from app.text_utils import sanitize_json, sanitize_text

logger = logging.getLogger(__name__)
_McpBridge = direct_tools.McpBridge

MAX_TURNS = 60
_HEARTBEAT_S = 60
_AUTH_REJECTIONS_BEFORE_STOP = 2
_HISTORY_FILE = '.direct-history.json'
_RESULT_TOOL = 'vibe_seller_set_task_result'
_FILE_TOOLS = frozenset({'Read', 'Write', 'Edit', 'Glob', 'Grep', 'Skill'})
_PLAN_TOOLS = frozenset({
    'Read',
    'Glob',
    'Grep',
    'Skill',
    'AskUserQuestion',
    'ExitPlanMode',
    'vibe_seller_list_stores',
    'vibe_seller_list_tasks',
    'vibe_seller_list_cron_jobs',
    'vibe_seller_list_skills',
    'vibe_seller_list_chat_bots',
    'vibe_seller_email_info',
    'vibe_seller_get_new_emails',
    'vibe_seller_get_schedule_state',
    'vibe_seller_taobao_validate_publish',
    'vibe_seller_taobao_plan_desc_backfill',
    'vibe_seller_register_finalize',
    'vibe_seller_set_task_error',
})


class _RunError(Exception):
    def __init__(self, category: str, message: str):
        super().__init__(message)
        self.category = category


class DirectApiSession(
    claude_backend_persist._PersistMixin, claude_backend_stream._StreamMixin
):
    """Run a task's tool loop with an Anthropic or OpenAI-compatible API."""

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
        *,
        model_override: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        mcp_command: list[str] | None = None,
        mcp_cwd: Path | None = None,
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
        self.task_dir = task_dir or VIBE_SELLER_DIR / 'tasks' / task_id
        self.persist_prompt = persist_prompt
        self.resume_session_id: str | None = None
        self.session_id = f'direct-{uuid.uuid4()}'
        self.done = asyncio.Event()
        self.plan_saved_event = asyncio.Event()
        self._plan_approval_event = asyncio.Event()
        self._pending_plan_request_id: str | None = None
        self._plan_saved = False
        self._plan_approved = False
        self._rejection_feedback = ''
        self._question_park: QuestionPark | None = None
        self._pending_questions: dict[str, dict] = {}
        self._last_pending_questions: dict[str, dict] = {}
        self._answer_events: dict[str, asyncio.Event] = {}
        self._answers: dict[str, dict] = {}
        self._exec_phase_text_parts: list[str] = []
        self._result_text = ''
        self._submitted_text = ''
        self._last_result_event = ''
        self._fatal_error: str | None = None
        self._error_category: str | None = None
        self._is_error_result = False
        self._agent_success = False
        self._had_tool_use = False
        self._asked_user_question = False
        self._tool_use_since_answer = False
        self._status_reconciled = False
        self._executing = mode != 'plan_then_execute'
        self._input_closed = False
        self._stopping = False
        self._closing = False
        self._emit_lock = asyncio.Lock()
        self._task: asyncio.Task | None = None
        self._proc = None
        self._user_messages: asyncio.Queue[str] = asyncio.Queue()
        self._tools = {t['name']: t for t in direct_tools.BUILTIN_TOOLS}
        self._workspace = direct_tools.WorkspaceTools(
            self.task_dir, VIBE_SELLER_DIR
        )
        self._loaded_skills: set[str] = set()
        self._catalog_read = False
        self._transport = transport
        self._mcp = _McpBridge(task_id, command=mcp_command, cwd=mcp_cwd)
        self._used_bash = False
        self._protocol: str
        self._endpoint: Endpoint
        self._alternate: Endpoint | None
        self._api_timeout: float
        self._messages = direct_tools.text_history(self.message_history)
        self._history_protocol: str | None = None

    @property
    def running(self) -> bool:
        return bool(
            self._task is not None
            and not self._task.done()
            and not self._stopping
            and not self._input_closed
        )

    async def start(self) -> None:
        """Start a single background run."""
        if self._task is None and not self.done.is_set():
            self._task = asyncio.create_task(self._run())
            self._task.add_done_callback(lambda _: self.done.set())

    async def stop(self) -> None:
        """Cancel the active operation and wait for resource cleanup."""
        if not self._stopping:
            self._stopping = True
            self._last_pending_questions.update(self._pending_questions)
            if self._task is not None and not self._closing:
                self._task.cancel()
        if self._task is not None:
            await asyncio.shield(
                asyncio.gather(self._task, return_exceptions=True)
            )
        for event in self._answer_events.values():
            event.set()
        self._plan_approval_event.set()
        self.done.set()

    async def send_user_message(self, message: str) -> bool:
        """Queue a follow-up; the conversation router persists its bubble."""
        if not self.running:
            return False
        self._user_messages.put_nowait(message)
        return True

    async def submit_answer(self, request_id: str, answers: dict) -> bool:
        event = self._answer_events.get(request_id)
        if event is None or event.is_set() or not self.running:
            return False
        self._answers[request_id] = answers
        event.set()
        return True

    async def approve_plan(self) -> None:
        self._decide_plan(True)

    async def reject_plan(self, feedback: str = '') -> None:
        self._decide_plan(False, feedback)

    def _decide_plan(self, approved: bool, feedback: str = '') -> None:
        if (
            self._pending_plan_request_id is None
            or self._plan_approval_event.is_set()
        ):
            return
        self._plan_approved = approved
        self._rejection_feedback = feedback
        self.plan_saved_event.clear()
        self._plan_approval_event.set()

    def _restore_history(self) -> None:
        if not (self.resume_session_id or '').startswith('direct-'):
            return
        try:
            entry = json.loads(
                (self.task_dir / _HISTORY_FILE).read_text(encoding='utf-8')
            )
            if entry['session_id'] != self.resume_session_id:
                return
            messages = entry['messages']
            protocol = entry['protocol']
            if not isinstance(messages, list) or protocol not in (
                'anthropic',
                'openai',
            ):
                return
            self.session_id = self.resume_session_id
            if entry.get('profile_id') == self.profile_id:
                self._messages = messages
                self._history_protocol = protocol
            else:
                self._messages = direct_tools.text_history(messages)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            logger.debug(
                'Direct session history unavailable for %s', self.task_id[:8]
            )

    async def _checkpoint(self) -> None:
        history = {
            'session_id': self.session_id,
            'profile_id': self.profile_id,
            'protocol': self._protocol,
            'messages': self._messages,
        }
        try:
            await asyncio.to_thread(
                atomic_write_json, self.task_dir / _HISTORY_FILE, history
            )
        except OSError:
            logger.warning(
                'Could not save direct session history for %s', self.task_id[:8]
            )

    def _model_capabilities(self) -> tuple[str, bool]:
        return self._endpoint.model, False

    async def _heartbeat(self) -> None:
        while True:
            await asyncio.sleep(_HEARTBEAT_S)
            await self._maybe_bump_updated_at()

    async def _run(self) -> None:
        heartbeat = asyncio.create_task(self._heartbeat())
        return_code = 0
        try:
            try:
                settings = await asyncio.to_thread(
                    direct_tools.api_settings,
                    self.profile_id,
                    self.model_override,
                )
                (
                    self._protocol,
                    self._endpoint,
                    self._alternate,
                    self._api_timeout,
                ) = settings
            except (OSError, ValueError, TypeError) as exc:
                raise _RunError(
                    'invalid_request',
                    'Check the AI profile API format, base URL and model.',
                ) from exc
            await asyncio.to_thread(
                self.task_dir.mkdir, parents=True, exist_ok=True
            )
            await asyncio.to_thread(self._restore_history)
            await self._persist_session_id(self.session_id)
            if self.persist_prompt and not self._messages:
                await self._persist_opening_prompt()
            self._messages.append({'role': 'user', 'content': self.prompt})
            try:
                self._tools.update(
                    direct_tools.mcp_tool_definitions(await self._mcp.start())
                )
            except (ToolError, OSError, TimeoutError) as exc:
                raise _RunError(
                    'mcp_failed', 'Could not start the task MCP bridge.'
                ) from exc
            async with httpx.AsyncClient(
                transport=self._transport, follow_redirects=False
            ) as client:
                await self._loop(client)
        except asyncio.CancelledError:
            return_code = -1
        except _RunError as exc:
            return_code = 1
            await self._fail(exc.category, str(exc))
        except Exception as exc:
            return_code = 1
            logger.error(
                'Direct API [%s] failed: %s',
                self.task_id[:8],
                type(exc).__name__,
            )
            await self._fail(
                'unknown', 'The direct API session could not continue.'
            )
        finally:
            self._input_closed = self._closing = True
            heartbeat.cancel()
            try:
                await asyncio.gather(heartbeat, return_exceptions=True)
                await self._mcp.close()
            finally:
                try:
                    if self._used_bash:
                        suffix = f'-{self.task_id[:8]}'
                        await kill_bh_daemons(
                            lambda name: name.endswith(suffix)
                        )
                    await event_bus.emit(
                        'agent_done',
                        {
                            'task_id': self.task_id,
                            'mode': self.mode,
                            'return_code': return_code,
                            'interrupted': return_code == -1,
                        },
                    )
                finally:
                    self.done.set()

    async def _fail(self, category: str, message: str) -> None:
        self._input_closed = True
        self._is_error_result = True
        self._error_category = category
        self._fatal_error = self._last_result_event = message
        await self._emit_message('system', message)

    async def _post(
        self, client: httpx.AsyncClient, endpoint: Endpoint, body: dict
    ) -> httpx.Response:
        timeout = self._api_timeout
        for _ in range(_AUTH_REJECTIONS_BEFORE_STOP):
            try:
                async with asyncio.timeout(timeout):
                    response = await client.post(
                        endpoint.url,
                        headers=endpoint.headers,
                        json=sanitize_json(body),
                        timeout=timeout,
                    )
            except (httpx.HTTPError, TimeoutError) as exc:
                raise _RunError(
                    'connection_error',
                    'Could not reach the AI provider or the request timed out.',
                ) from exc
            if response.status_code not in (401, 403):
                return response
        raise _RunError(
            'auth_failed',
            f'AI provider rejected the credentials (HTTP {response.status_code}). '
            'Update the API key in Settings → AI.',
        )

    async def _request(
        self, client: httpx.AsyncClient, tools: list[dict]
    ) -> direct_tools.AssistantReply:
        protocol, endpoint = self._protocol, self._endpoint
        history = (
            self._messages
            if self._history_protocol in (None, protocol)
            else direct_tools.text_history(self._messages)
        )
        body = direct_tools.request_body(
            protocol, endpoint.model, self.system_prompt_extra, history, tools
        )
        status = 200
        try:
            if endpoint.account_id is not None:
                data = await complete_pool_chat(
                    body, endpoint.account_id, self._api_timeout
                )
            else:
                response = await self._post(client, endpoint, body)
                status = response.status_code
                data = sanitize_json(response.json()) if response.is_success else {}
            if self._alternate is not None and (
                status == 404
                or (
                    status == 200
                    and isinstance(data, dict)
                    and isinstance(data.get('choices'), list)
                )
            ):
                self._protocol, self._endpoint, self._alternate = (
                    'openai',
                    self._alternate,
                    None,
                )
                return await self._request(client, tools)
            if not 200 <= status < 300:
                category = {429: 'rate_limit'}.get(
                    status,
                    'server_error' if status >= 500 else 'invalid_request',
                )
                raise _RunError(
                    category,
                    f'AI provider returned HTTP {status} for {protocol}. '
                    'Check the profile endpoint and model.',
                )
            reply = direct_tools.parse_reply(protocol, data)
        except ChatGPTCoreError as exc:
            raise _RunError('invalid_request', str(exc)) from exc
        except TimeoutError as exc:
            raise _RunError('connection_error', 'ChatGPT 号池请求超时') from exc
        except (ValueError, LookupError, TypeError, AttributeError) as exc:
            raise _RunError(
                'invalid_request',
                f'AI provider returned an invalid {protocol} response.',
            ) from exc
        self._alternate = None
        self._messages, self._history_protocol = history, protocol
        return reply

    def _available_tools(self) -> dict[str, dict]:
        if not self._executing:
            return {
                name: tool
                for name, tool in self._tools.items()
                if name in _PLAN_TOOLS
            }
        return {
            name: tool
            for name, tool in self._tools.items()
            if name != 'ExitPlanMode'
        }

    async def _loop(self, client: httpx.AsyncClient) -> None:
        for _ in range(MAX_TURNS):
            tools = self._available_tools()
            reply = await self._request(client, list(tools.values()))
            if reply.thinking:
                await self._emit_message('thinking', reply.thinking)
            if reply.text:
                await self._emit_message('assistant', reply.text)
                if self._executing:
                    self._exec_phase_text_parts.append(reply.text)
            if reply.stop_reason in ('length', 'max_tokens'):
                raise _RunError(
                    'max_tokens',
                    'The model hit its output token limit before finishing.',
                )
            self._messages.append(reply.message)
            if reply.calls:
                await self._dispatch_batch(reply.calls, tools)
                if not self._input_closed:
                    self._add_followups()
                await self._checkpoint()
                if self._input_closed:
                    return
                continue
            self._input_closed = self._user_messages.empty()
            await self._checkpoint()
            if self._executing:
                await self._finish_turn(reply.text)
            if self._add_followups():
                self._exec_phase_text_parts.clear()
                self._submitted_text = ''
                continue
            if not self._executing:
                raise _RunError(
                    'plan_not_delivered',
                    'Agent ended planning without an approved plan.',
                )
            return
        raise _RunError(
            'agent_loop',
            f'Direct API session reached its {MAX_TURNS}-turn limit.',
        )

    def _add_followups(self) -> bool:
        queued = not self._user_messages.empty()
        while not self._user_messages.empty():
            self._messages.append({
                'role': 'user',
                'content': self._user_messages.get_nowait(),
            })
        return queued

    async def _finish_turn(self, text: str) -> None:
        prose = text.strip() or '\n\n'.join(self._exec_phase_text_parts).strip()
        self._result_text = self._submitted_text or prose or self._result_text
        self._last_result_event = prose
        self._agent_success = True
        if prose or self._result_text:
            await self._save_result(prose or self._result_text)
        await self._emit_message('result', self._result_text)

    async def _dispatch_batch(
        self, calls: list[ToolCall], tools: dict[str, dict]
    ) -> None:
        ids = [call.call_id for call in calls]
        if len(ids) != len(set(ids)):
            raise _RunError(
                'invalid_request',
                'AI provider returned duplicate tool call IDs.',
            )
        results = []
        for call in calls:
            if self._input_closed:
                out = ToolOutput(
                    'Tool skipped because the session is ending.', True
                )
            else:
                out = await self._dispatch(call, tools.get(call.name))
            out = ToolOutput(sanitize_text(out.text), out.is_error)
            results.append((call, out))
            await self._emit_message(
                'tool_result',
                json.dumps(
                    {
                        'tool': call.name,
                        'tool_use_id': call.call_id,
                        'output': out.text,
                        'is_error': out.is_error,
                    },
                    ensure_ascii=False,
                ),
            )
        self._messages.extend(
            direct_tools.tool_replies(self._protocol, results)
        )

    async def _dispatch(self, call: ToolCall, tool: dict | None) -> ToolOutput:
        name, args = call.name, call.args
        self._had_tool_use = True
        await self._emit_message(
            'tool_use',
            json.dumps({'tool': name, 'input': args or {}}, ensure_ascii=False),
        )
        try:
            if tool is None:
                raise ToolError(f'{name} is not available in this phase.')
            if args is None:
                raise ToolError('Tool arguments must be a JSON object.')
            missing = (
                set(tool['input_schema'].get('required') or ()) - args.keys()
            )
            if missing:
                raise ToolError(
                    f'Missing arguments: {", ".join(sorted(missing))}.'
                )
            await self._guard_tool(call)
            if name == 'AskUserQuestion':
                return await self._ask_question(args['questions'])
            self._tool_use_since_answer = True
            if name == 'ExitPlanMode':
                return await self._exit_plan_mode(call.call_id, args['plan'])
            if name == 'Bash':
                self._used_bash = True
                return await direct_tools.run_bash(
                    self.task_dir, self.task_id, self.store_slug, **args
                )
            if name in _FILE_TOOLS:
                output = await asyncio.to_thread(
                    getattr(self._workspace, name.lower()), **args
                )
                if name == 'Skill':
                    skill = args['skill']
                    self._loaded_skills.add(skill)
                    await asyncio.to_thread(
                        record_skill_load, self.task_id, skill
                    )
                return ToolOutput(direct_tools.clip_output(output))
            return await self._call_mcp(name, args)
        except (
            ValueError,
            TypeError,
            OSError,
            RuntimeError,
            OverflowError,
        ) as exc:
            return ToolOutput(f'Error: {exc}', True)

    async def _guard_tool(self, call: ToolCall) -> None:
        name, args = call.name, dict(call.args)
        if name in _FILE_TOOLS and 'path' in args:
            args['file_path'] = str(args['path']).replace('\\', '/')
        if name == 'Bash' and not isinstance(args.get('command'), str):
            raise ToolError('Bash requires a command string.')
        if name == 'Skill' and not isinstance(args.get('skill'), str):
            raise ToolError('Skill requires a skill name.')
        hook_name = (
            f'mcp__vibe-seller__{name}'
            if name.startswith('vibe_seller_')
            else name
        )
        denied = (
            check_skill_file_write(name, args)
            or check_generated_image_write(name, args)
            or ads_routing.refusal_for(self.task_id, name, args)
            or await asyncio.to_thread(
                tool_call_deny,
                self,
                {
                    'tool_name': hook_name,
                    'tool_input': args,
                    'tool_use_id': call.call_id,
                },
            )
        )
        if denied:
            raise ToolError(denied)
        if name == 'Bash':
            denial = await asyncio.to_thread(
                first_bash_deny,
                args['command'],
                self.task_dir,
                self._catalog_read,
            )
            if denial:
                raise ToolError(denial[1])
        if should_mark_catalog_read(name, args):
            self._catalog_read = True

    async def _call_mcp(self, name: str, args: dict) -> ToolOutput:
        text = await self._mcp.call_tool(name, args)
        try:
            payload = json.loads(text)
        except ValueError:
            payload = None
        failed = isinstance(payload, dict) and (
            'error' in payload
            or 'detail' in payload
            or payload.get('ok') is False
        )
        if (
            name == _RESULT_TOOL
            and isinstance(payload, dict)
            and payload.get('ok') is True
            and not failed
        ):
            self._submitted_text = await self._accepted_result(args)
            self._result_text = self._submitted_text or self._result_text
        return ToolOutput(direct_tools.clip_output(text), failed)

    async def _accepted_result(self, args: dict) -> str:
        try:
            async with async_session() as db:
                task = await db.get(Task, self.task_id)
                if task is not None and task.accepted_result:
                    return task.accepted_result
        except SQLAlchemyError:
            logger.warning(
                'Could not retrieve accepted result for %s', self.task_id[:8]
            )
        text = args.get('result')
        return text if isinstance(text, str) else ''

    async def _exit_plan_mode(self, request_id: str, plan: str) -> ToolOutput:
        if not isinstance(plan, str) or not plan.strip():
            raise ToolError('Provide a non-empty Markdown plan.')
        self._plan_saved = self._plan_approved = False
        self._rejection_feedback = ''
        self._plan_approval_event.clear()
        self._pending_plan_request_id = request_id
        try:
            await self._save_design_plan(plan)
            if not self._plan_saved:
                raise ToolError('The plan could not be saved.')
            if self.auto_approve_plan:
                self._decide_plan(True)
            await self._plan_approval_event.wait()
            return await self._apply_plan_decision(plan)
        finally:
            self._pending_plan_request_id = None
            self.plan_saved_event.clear()

    async def _apply_plan_decision(self, plan: str) -> ToolOutput:
        status = (
            TaskStatus.RUNNING if self._plan_approved else TaskStatus.DESIGNING
        )
        changed = False
        schedule_id = None
        async with async_session() as db:
            task = await db.get(Task, self.task_id)
            if task is None:
                raise ToolError('Task no longer exists.')
            if self._plan_approved and task.is_plan_only:
                schedule_id = task.schedule_id
                if not schedule_id:
                    raise ToolError('The plan-only task has no schedule.')
                plan = task.plan or plan
            elif task.status != status:
                if not can_transition(task.status, status):
                    raise ToolError(
                        f'Task is no longer reviewable ({task.status}).'
                    )
                now = datetime.now(UTC).isoformat()
                task.status = status
                task.updated_at = now
                if self._plan_approved:
                    task.started_at = task.started_at or now
                await db.commit()
                changed = True
        if schedule_id:
            accepted = await record_plan_proposal(
                self.task_id, schedule_id, plan
            )
            self._input_closed = True
            if not accepted:
                return ToolOutput('Schedule plan is no longer current.', True)
            return ToolOutput('Plan saved for schedule review.')
        if changed:
            await event_bus.emit(
                'task_update', {'task_id': self.task_id, 'status': status}
            )
        if self._plan_approved:
            self._executing = True
            return ToolOutput('Plan approved. Execute it now.')
        feedback = self._rejection_feedback or 'Please revise the plan.'
        return ToolOutput(f'Plan rejected. User feedback: {feedback}', True)

    async def _ask_question(self, questions: list[dict]) -> ToolOutput:
        if (
            not isinstance(questions, list)
            or not questions
            or not all(
                isinstance(q, dict)
                and isinstance(q.get('question'), str)
                and q['question'].strip()
                for q in questions
            )
        ):
            raise ToolError(
                'Provide at least one question with non-empty text.'
            )
        if await question_policy(self.task_id) == 'decline':
            return ToolOutput(UNATTENDED_QUESTION_DENY, True)
        req_id = str(uuid.uuid4())
        self._asked_user_question = True
        pending = {'request_id': req_id, 'questions': questions}
        self._pending_questions[req_id] = pending
        event = self._answer_events[req_id] = asyncio.Event()
        asked_at = datetime.now(UTC)
        try:
            await event_bus.emit(
                'task_questions', {'task_id': self.task_id, **pending}
            )
            answered = await wait_for_answer(event, answer_timeout_s())
            if req_id in self._answers:
                self._tool_use_since_answer = False
                answers = expand_free_text_answers(
                    self._answers[req_id], questions
                )
                return ToolOutput(
                    json.dumps({'answers': answers}, ensure_ascii=False)
                )
            if not answered:
                self._input_closed = True
                self._last_pending_questions[req_id] = pending
                self._question_park = QuestionPark(
                    req_id,
                    questions,
                    asked_at,
                    (datetime.now(UTC) - asked_at).total_seconds(),
                )
            return ToolOutput('No answer was received.', True)
        finally:
            self._answers.pop(req_id, None)
            self._answer_events.pop(req_id, None)
            self._pending_questions.pop(req_id, None)
