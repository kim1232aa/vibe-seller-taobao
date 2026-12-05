"""
MCP (Model Context Protocol) server for vibe-seller.

Stdio JSON-RPC the agents launch. A task session runs with ``--task-id``
and the full tool set; a ``--tools`` session (the workspace assistant)
is a hard allowlist — restricted handlers live in
``app.mcp_assistant_tools``.
"""

import asyncio
import json
from pathlib import Path
import sys
from urllib.parse import quote, urlencode

import httpx
from pydantic import ValidationError

from app import vision
from app.config import BACKEND_PORT, LOCALHOST, VIBE_SELLER_DIR
from app.mcp_assistant_tools import (
    WATCH_HANDLERS,
    assistant_generate_image,
    assistant_image_library,
    assistant_workbench,
)
from app.mcp_taobao_merchant_tools import (
    taobao_detail_studio,
    taobao_image_library,
    taobao_item_manage,
    taobao_marketing,
)
from app.mcp_taobao_tool_schemas import TaobaoCollectionInput
from app.mcp_taobao_workbenches import (
    taobao_buyershow,
    taobao_competitor_watch,
    taobao_material_center,
    taobao_price_watch,
    taobao_video_studio,
    taobao_workbench,
)
from app.mcp_task_artifacts import (
    execute_task_artifact_call,
    task_workspace,
)
from app.mcp_tool_schemas import TOOLS
from app.notifiers.base import PLATFORMS
from app.skill_pack import pack_skill_dir
from app.taobao_publish import pipeline as taobao_publish
from app.taobao_publish.descriptions import DescBackfillRequest
from app.taobao_publish.models import PublishDraft
from app.text_utils import sanitize_json

# Returned with every sub-task a parent creates. The parent completes by
# itself with its sub-tasks' results once its turn ends; a parent that
# polls instead holds a run slot its own sub-tasks may be queued for.
SUBTASK_NEXT = (
    'Sub-task created; it runs on its own. Once all your sub-tasks are '
    'created, end your turn with a short note of what you delegated: '
    "this task then waits and completes by itself with every sub-task's "
    'result. Do not poll, sleep or monitor for them in this session.'
)

# ``--tools`` sets a hard allowlist for non-task sessions: the
# workspace assistant gets the skill tools plus read-only / generation
# business tools, and NOTHING task-only (see
# WorkspaceAgentSession.start and app.mcp_assistant_tools). Applied
# twice — to ``tools/list`` (the agent never sees the rest) and to
# dispatch (a call for a hidden tool is refused here, not merely
# undiscovered).
_ALLOWED_TOOLS: set[str] | None = None


def _restricted() -> bool:
    """A ``--tools`` session (the workspace assistant), never a task."""
    return _ALLOWED_TOOLS is not None


# Tools that require a configured capability and are hidden from the
# tool list until that capability is set up — so the agent never sees
# (or dead-end-calls) a tool it cannot use, and the tool list stays
# clean. Industry practice: conditionally register rather than
# advertise-then-error. When hidden, a one-line breadcrumb in the base
# system prompt tells the agent to guide the user to configure it.
def _visible_tools() -> list:
    """The tool list for this session, minus capability-gated tools
    whose prerequisite is not configured, minus anything outside the
    ``--tools`` allowlist when one is set. Read at ``tools/list`` time
    from the local config — the MCP process is per-session, so the set
    is stable within a session (no ``list_changed`` needed)."""
    tools = TOOLS
    if not vision.vision_ready():
        tools = [
            t for t in tools if t.get('name') != 'vibe_seller_generate_image'
        ]
    if _ALLOWED_TOOLS is not None:
        tools = [t for t in tools if t.get('name') in _ALLOWED_TOOLS]
    return tools


# MCP server runs as a standalone process, communicating via stdin/stdout JSON-RPC.
# This is a minimal implementation of the MCP protocol for tool serving.


# Default from config; overridden by --port CLI arg if provided
_config: dict[str, str | None] = {
    'api_base': f'http://{LOCALHOST}:{BACKEND_PORT}',
    'auth_token': None,
    'task_id': None,
}


def _platform_limit(platform: str | None) -> int:
    """The message size limit for a chat platform.

    Read from the same registry the API uses, so the agent's idea of
    the limit can never drift from the server's.
    """
    plat = PLATFORMS.get(platform or '')
    return plat.max_message if plat else 4096


async def call_api(
    method: str,
    path: str,
    body: dict | None = None,
    timeout: float | None = 60,
    *,
    content: bytes | None = None,
    content_type: str = 'application/octet-stream',
    download_name: str | None = None,
    download_method: str = 'GET',
    download_body: dict | None = None,
    upload_paths: list[str] | None = None,
    upload_file_path: str | None = None,
    upload_excel_path: str | None = None,
    load_json_path: str | None = None,
    load_json_field: str | None = None,
    check_task_path: str | None = None,
    save_b64_field: str | None = None,
) -> dict | list | None:
    """Call the vibe-seller API.

    ``timeout`` defaults to 60s; image generation passes ``None`` (no
    timeout) because that endpoint blocks awaiting a human confirmation
    before it calls out to the image model. ``content`` sends RAW
    BYTES as the body instead of JSON (the packed skill archive) —
    the whole point of that path is that file bytes reach the server
    without ever being serialized into a tool argument. Workbench uploads
    and downloads likewise move bytes directly to or from the task workspace.
    """
    url = f'{_config["api_base"]}{path}'
    # Sanitize BEFORE httpx serializes: it dumps with
    # ``ensure_ascii=False`` and encodes UTF-8, so a lone surrogate in
    # agent text raises HERE, in this process, and the server-side
    # SafeStr fields never see the request. See app.text_utils.
    body = sanitize_json(body) if body else body
    headers: dict[str, str] = {}
    if content is not None:
        headers['Content-Type'] = content_type
    cookies: dict[str, str] = {}
    if _config['auth_token']:
        cookies['auth_token'] = _config['auth_token']
    # ``trust_env=False`` is load-bearing: this client ONLY ever talks to
    # the local backend over loopback (``api_base`` is 127.0.0.1:<port>).
    # httpx honours ``HTTP_PROXY``/``ALL_PROXY`` by default, and a machine
    # running a proxy (e.g. clash) typically exports those with an EMPTY
    # ``NO_PROXY`` — so without this, every internal call is routed through
    # the proxy. When the proxy is down or can't serve loopback, the call
    # dies with "All connection attempts failed" even though the backend
    # is up (agents then misread it and fall back to local tools). Internal
    # traffic must never depend on the user's proxy.
    needs_root = any((
        download_name is not None,
        upload_paths is not None,
        upload_file_path is not None,
        upload_excel_path is not None,
        load_json_path is not None,
        check_task_path is not None,
        save_b64_field is not None,
    ))
    async with httpx.AsyncClient(
        timeout=timeout, trust_env=False, cookies=cookies
    ) as client:
        if needs_root:
            root = await asyncio.to_thread(
                task_workspace, VIBE_SELLER_DIR, _config['task_id']
            )
            return await execute_task_artifact_call(
                client,
                method,
                url,
                body,
                headers,
                root,
                content=content,
                download_name=download_name,
                download_method=download_method,
                download_body=download_body,
                upload_paths=upload_paths,
                upload_file_path=upload_file_path,
                upload_excel_path=upload_excel_path,
                load_json_path=load_json_path,
                load_json_field=load_json_field,
                check_task_path=check_task_path,
                save_b64_field=save_b64_field,
            )
        if method == 'GET':
            resp = await client.get(url, headers=headers)
        elif method == 'POST':
            if content is not None:
                resp = await client.post(url, content=content, headers=headers)
            else:
                resp = await client.post(url, json=body or {}, headers=headers)
        elif method == 'PUT':
            resp = await client.put(url, json=body or {}, headers=headers)
        elif method == 'PATCH':
            resp = await client.patch(url, json=body or {}, headers=headers)
        elif method == 'DELETE':
            resp = await client.delete(url, headers=headers)
        else:
            raise ValueError(f'Unknown method: {method}')
        return resp.json()


def _authored_in_this_task(path: str) -> bool:
    """True when *path* lies inside this task's own workspace.

    An agent that builds a skill directory in its cwd and installs it
    with ``import_skill`` (to keep a script's executable bit) has
    AUTHORED that skill; ``imported`` is for one the user already had
    (a directory elsewhere on the machine, or a URL). A relative path
    resolves against the cwd, which is the task workspace.
    """
    task_id = _config['task_id']
    if not task_id:
        return False
    workspace = (VIBE_SELLER_DIR / 'tasks' / task_id).resolve()
    return Path(path).expanduser().resolve().is_relative_to(workspace)


async def _import_skill(arguments: dict) -> dict:
    """``vibe_seller_import_skill``: one install, two sources.

    ``path`` — this process (it runs on the agent's machine) reads
    and packs the directory, and POSTs the archive: the file bytes
    never pass through the LLM, and the SERVER never reads a
    caller-named path (the route receives an archive exactly like a
    presigned upload, guarded the same way). ``url`` — the SERVER
    fetches it (guards in app.skill_fetch). Both land on the same
    staged extraction + install path as the external archive import.
    """
    path = arguments.get('path')
    url = arguments.get('url')
    if bool(path) == bool(url):
        raise ValueError(
            'exactly one of path / url is required — path names a '
            "skill directory on this machine, url is the skill's URL"
        )
    params: dict[str, str] = {
        'overwrite': 'true' if arguments.get('overwrite') else 'false',
    }
    if arguments.get('slug'):
        params['slug'] = str(arguments['slug'])
    if path:
        data = await asyncio.to_thread(pack_skill_dir, str(path))
        # Provenance is decided from the path, not from what the agent
        # claims: a directory inside this task's own workspace was
        # written in this task — it is the user's (custom) skill, not
        # one installed from elsewhere, whatever origin_url says.
        authored = await asyncio.to_thread(_authored_in_this_task, str(path))
        params['origin_url'] = (
            '' if authored else str(arguments.get('origin_url') or path)
        )
        return await call_api(
            'POST',
            f'/api/workspace/skills/import-local?{urlencode(params)}',
            content=data,
            content_type='application/gzip',
        )
    body: dict = {
        'url': str(url),
        'overwrite': bool(arguments.get('overwrite')),
    }
    if arguments.get('slug'):
        body['slug'] = str(arguments['slug'])
    # A server-side fetch is bounded by its own timeouts; this only
    # waits for it.
    return await call_api(
        'POST', '/api/workspace/skills/import-url', body, timeout=180
    )


async def _taobao_task_store(*, executing: bool) -> str:
    task_id = _config['task_id']
    if not task_id:
        raise ValueError('请从软件中新建已绑定店铺的任务。')
    task = await call_api('GET', f'/api/tasks/{quote(task_id, safe="")}')
    store_id = task.get('store_id') if isinstance(task, dict) else None
    if not isinstance(store_id, str) or not store_id:
        raise ValueError('此任务没有绑定可用的店铺。')
    if executing and task.get('status') != 'running':
        raise ValueError('任务进入执行阶段后才可发起此操作。')
    return store_id


async def _taobao_workbench(arguments: dict) -> dict | None:
    return await taobao_workbench(
        arguments, call_api=call_api, task_store=_taobao_task_store
    )


async def _taobao_collection(arguments: dict) -> dict:
    args = TaobaoCollectionInput.model_validate(arguments)
    action, options = args.action, args.options
    if 'recipes_dir' in options or 'store_id' in options:
        raise ValueError('此工具使用任务绑定的店铺和应用自带配方。')
    store_id = await _taobao_task_store(
        executing=action in ('collect_item', 'run_recipe')
    )
    if action == 'list_records':
        query = urlencode({**options, 'store_id': store_id})
        return await call_api('GET', f'/api/collect/records?{query}')
    if action == 'list_recipes':
        query = urlencode(options)
        return await call_api('GET', f'/api/collect/recipes?{query}')
    body = {**options, 'store_id': store_id}
    if action == 'preview_publish':
        return await call_api('POST', '/api/publish/preview', body)
    if action == 'collect_item':
        return await call_api('POST', '/api/collect/item', body, timeout=180)
    body['dry_run'] = action == 'preview_recipe'
    return await call_api('POST', '/api/collect/recipes/run', body, timeout=600)


async def handle_tool_call(name: str, arguments: dict) -> str:
    """Execute a tool and return the result as a string."""
    if _ALLOWED_TOOLS is not None and name not in _ALLOWED_TOOLS:
        # The session was started with a tool allowlist (the workspace
        # assistant gets skills + the read-only business set). Refuse
        # on dispatch too, not just in tools/list — defense in depth,
        # and the message says so instead of pretending the tool does
        # not exist.
        return json.dumps({
            'error': f'tool {name!r} is not available in this session'
        })
    try:
        if name == 'vibe_seller_list_stores':
            result = await call_api('GET', '/api/stores')
        elif name == 'vibe_seller_ads_call':
            result = await call_api(
                'POST',
                '/api/ads/call',
                {
                    'path': arguments['path'],
                    'method': arguments.get('method', 'GET'),
                    'params': arguments.get('params'),
                    'body': arguments.get('body'),
                    'store': arguments.get('store'),
                    'marketplace': arguments.get('marketplace'),
                    'task_id': _config['task_id'],
                },
            )
        elif name == 'vibe_seller_list_tasks':
            params = []
            if arguments.get('store_id'):
                params.append(f'store_id={arguments["store_id"]}')
            if arguments.get('parent_task_id'):
                params.append(f'parent_task_id={arguments["parent_task_id"]}')
            qs = '&'.join(params)
            path = f'/api/tasks?{qs}' if qs else '/api/tasks'
            result = await call_api('GET', path)
        elif name == 'vibe_seller_create_task':
            result = await call_api(
                'POST',
                '/api/tasks',
                {
                    'title': arguments['title'],
                    'store_id': arguments.get('store_id'),
                    'parent_task_id': arguments.get('parent_task_id'),
                    'description': arguments.get('description'),
                },
            )
            if arguments.get('parent_task_id') and 'id' in result:
                result = {**result, 'next': SUBTASK_NEXT}
        elif name == 'vibe_seller_list_cron_jobs':
            result = await call_api('GET', '/api/cron/jobs')
        elif name == 'vibe_seller_add_cron_job':
            result = await call_api(
                'POST',
                '/api/cron/jobs',
                {
                    'job_id': arguments['job_id'],
                    'task_title': arguments['task_title'],
                    'cron_expression': arguments['cron_expression'],
                    'store_id': arguments.get('store_id'),
                },
            )
        elif name == 'vibe_seller_email_info':
            # The task's own mailboxes, scoped on the server; store_id
            # only narrows a no-store task (app/routers/task_mailboxes.py).
            store = arguments.get('store_id')
            result = await call_api(
                'GET',
                f'/api/tasks/{_config["task_id"]}/mailboxes'
                + (f'?{urlencode({"store_id": store})}' if store else ''),
            )
        elif name == 'vibe_seller_get_new_emails':
            qs = ''
            if arguments.get('lookback_hours') is not None:
                qs = f'?lookback_hours={int(arguments["lookback_hours"])}'
            result = await call_api(
                'GET',
                f'/api/tasks/{_config["task_id"]}/new-emails{qs}',
            )
        elif name == 'vibe_seller_send_email':
            send_body: dict[str, str] = {
                'account_email': arguments['account_email'],
                'to': arguments['to'],
                'subject': arguments['subject'],
                'body': arguments['body'],
            }
            if arguments.get('body_html'):
                send_body['body_html'] = arguments['body_html']
            result = await call_api(
                'POST',
                f'/api/tasks/{_config["task_id"]}/mailboxes/send',
                send_body,
            )
        elif name == 'vibe_seller_sync_email_now':
            result = await call_api(
                'POST',
                f'/api/tasks/{_config["task_id"]}/mailboxes/sync',
                {'account_email': arguments['account_email']},
            )
        elif name == 'vibe_seller_write_workspace_file':
            # The task id lets the server hold a knowledge-cleanup run
            # to deletion-only edits (app/knowledge_contract.py).
            tid = _config['task_id']
            result = await call_api(
                'PUT',
                f'/api/workspace/file?path={quote(arguments["path"], safe="/")}'
                + (f'&task_id={tid}' if tid else ''),
                {'content': arguments['content']},
            )
        elif name == 'vibe_seller_delete_workspace_lines':
            tid = _config['task_id']
            result = await call_api(
                'POST',
                f'/api/workspace/file/delete-lines?path={quote(arguments["path"], safe="/")}'
                + (f'&task_id={tid}' if tid else ''),
                {
                    'line_count': arguments.get('line_count'),
                    'ranges': arguments.get('ranges') or [],
                },
            )
        elif name == 'vibe_seller_set_task_error':
            # Annotate-only. Saves error + category, does NOT
            # transition task status — status is managed by
            # auto_run_task cleanup after the agent session
            # ends. See app/routers/tasks.py:set_task_error.
            result = await call_api(
                'POST',
                f'/api/tasks/{_config["task_id"]}/error',
                {'error': arguments['error']},
            )
        elif name == 'vibe_seller_declare_ad_task':
            result = await call_api(
                'POST',
                f'/api/tasks/{_config["task_id"]}/ad-declaration',
                {
                    'kind': arguments.get('kind'),
                    'scope': arguments.get('scope') or {},
                },
            )
        elif name == 'vibe_seller_declare_report_run':
            result = await call_api(
                'POST',
                f'/api/tasks/{_config["task_id"]}/report-declaration',
                {'month': arguments.get('month')},
            )
        elif name == 'vibe_seller_taobao_workbench':
            result = await _taobao_workbench(arguments)
        elif name == 'vibe_seller_taobao_material_center':
            result = await taobao_material_center(
                arguments, call_api=call_api, task_store=_taobao_task_store
            )
        elif name == 'vibe_seller_taobao_buyershow':
            result = await taobao_buyershow(
                arguments, call_api=call_api, task_store=_taobao_task_store
            )
        elif name == 'vibe_seller_taobao_video_studio':
            result = await taobao_video_studio(
                arguments, call_api=call_api, task_store=_taobao_task_store
            )
        elif name == 'vibe_seller_taobao_detail_studio':
            result = await taobao_detail_studio(
                arguments, call_api=call_api, task_store=_taobao_task_store
            )
        elif name == 'vibe_seller_taobao_image_library':
            if _restricted():
                result = await assistant_image_library(call_api, arguments)
            else:
                result = await taobao_image_library(
                    arguments, call_api=call_api, task_store=_taobao_task_store
                )
        elif name == 'vibe_seller_taobao_item_manage':
            result = await taobao_item_manage(
                arguments, call_api=call_api, task_store=_taobao_task_store
            )
        elif name == 'vibe_seller_taobao_marketing':
            result = await taobao_marketing(
                arguments,
                call_api=call_api,
                task_store=_taobao_task_store,
                task_id=_config['task_id'],
            )
        elif name == 'vibe_seller_taobao_collection':
            result = await _taobao_collection(arguments)
        elif name == 'vibe_seller_taobao_price_watch':
            if _restricted():
                result = await assistant_workbench(
                    call_api, WATCH_HANDLERS[name], name, arguments
                )
            else:
                result = await taobao_price_watch(
                    arguments, call_api=call_api, task_store=_taobao_task_store
                )
        elif name == 'vibe_seller_taobao_competitor_watch':
            if _restricted():
                result = await assistant_workbench(
                    call_api, WATCH_HANDLERS[name], name, arguments
                )
            else:
                result = await taobao_competitor_watch(
                    arguments, call_api=call_api, task_store=_taobao_task_store
                )
        elif name == 'vibe_seller_taobao_validate_publish':
            draft = PublishDraft.model_validate(arguments)
            result = taobao_publish.validate_publish(draft).model_dump(
                mode='json'
            )
        elif name == 'vibe_seller_taobao_plan_desc_backfill':
            request = DescBackfillRequest.model_validate(arguments)
            result = taobao_publish.plan_desc_backfill(request).model_dump(
                mode='json'
            )
        elif name == 'vibe_seller_get_schedule_state':
            key = quote(arguments['key'], safe='')
            result = await call_api(
                'GET',
                f'/api/tasks/{_config["task_id"]}/schedule-state/{key}',
            )
        elif name == 'vibe_seller_set_schedule_state':
            key = quote(arguments['key'], safe='')
            result = await call_api(
                'PUT',
                f'/api/tasks/{_config["task_id"]}/schedule-state/{key}',
                {'value': arguments.get('value')},
            )
        elif name == 'vibe_seller_register_finalize':
            result = await call_api(
                'POST',
                f'/api/tasks/{_config["task_id"]}/register-finalize',
                {'description': arguments['description']},
            )
        elif name == 'vibe_seller_list_chat_bots':
            # API returns masked URLs and no secrets; keep it that way
            # and add the platform's size limit, which the agent needs
            # to know before it writes a long report.
            bots = await call_api('GET', '/api/chat-bots')
            result = [
                {
                    'id': b['id'],
                    'name': b['name'],
                    'platform': b.get('platform', 'wecom'),
                    'can_send_file': b.get('can_send_file', False),
                    'max_message': _platform_limit(b.get('platform')),
                }
                for b in (bots if isinstance(bots, list) else [])
            ]
        elif name == 'vibe_seller_send_chat_message':
            send_body = {
                'content': arguments['content'],
                'msgtype': arguments.get('msgtype', 'text'),
            }
            result = await call_api(
                'POST',
                f'/api/chat-bots/{arguments["bot_id"]}/send',
                send_body,
            )
        elif name == 'vibe_seller_send_chat_file':
            result = await call_api(
                'POST',
                f'/api/chat-bots/{arguments["bot_id"]}/send-file',
                {'path': arguments['path']},
            )
        elif name == 'vibe_seller_set_task_result':
            # Save-result-only. Does NOT transition task status —
            # status is managed by auto_run_task cleanup after the
            # agent session ends. See app/routers/tasks.py:set_task_result.
            result = await call_api(
                'POST',
                f'/api/tasks/{_config["task_id"]}/result',
                {
                    # Pass both through as the agent sent them: exactly
                    # one must be non-null, and the ROUTE enforces that.
                    # An absent key is None, not a KeyError, so the
                    # agent gets the readable 422 instead of a crash in
                    # this process.
                    'result': arguments.get('result'),
                    'result_file': arguments.get('result_file'),
                    'incomplete': arguments.get('incomplete') or [],
                },
            )
        elif name == 'vibe_seller_generate_image':
            if _restricted():
                result = await assistant_generate_image(arguments)
            else:
                # Blocks server-side awaiting the user's confirm/edit, then
                # generates. NO timeout — like AskUserQuestion, it waits for
                # the user however long they take.
                result = await call_api(
                    'POST',
                    f'/api/tasks/{_config["task_id"]}/image/generate',
                    {
                        'prompt': arguments['prompt'],
                        'model': arguments.get('model'),
                        'reference_images': arguments.get(
                            'reference_images', []
                        ),
                        'output_name': arguments.get('output_name'),
                        'kind': arguments.get('kind'),
                        'aspect_ratio': arguments.get('aspect_ratio'),
                        'provider': arguments.get('provider'),
                    },
                    timeout=None,
                )
        elif name == 'vibe_seller_list_skills':
            # task_id scopes the list (ads routing); a session without
            # one (the workspace assistant) gets the full list.
            task = _config['task_id']
            path = (
                f'/api/workspace/skills?task_id={quote(task, safe="")}'
                if task
                else '/api/workspace/skills'
            )
            result = await call_api('GET', path)
        elif name == 'vibe_seller_save_skill':
            # Upsert a user-space skill in the SHARED workspace. The
            # backend hard-rejects built-in (maintainer-synced) slugs.
            slug = quote(arguments['slug'], safe='')
            save_body: dict = {'skill_md': arguments['skill_md']}
            if arguments.get('files'):
                save_body['files'] = arguments['files']
            result = await call_api(
                'PUT',
                f'/api/workspace/skills/{slug}',
                save_body,
            )
        elif name == 'vibe_seller_import_skill':
            result = await _import_skill(arguments)
        else:
            return json.dumps({'error': f'Unknown tool: {name}'})

        return json.dumps(result, ensure_ascii=False, indent=2)
    except ValidationError as e:
        return json.dumps({
            'error': 'Invalid tool arguments',
            'issues': [
                {
                    'path': issue['loc'],
                    'type': issue['type'],
                    'message': issue['msg'],
                }
                for issue in e.errors(
                    include_input=False,
                    include_context=False,
                    include_url=False,
                )
            ],
        })
    except KeyError as e:
        # ``arguments['path']`` on a call without it: say what is missing
        # (a bare ``"'path'"`` named nothing the model could act on).
        return json.dumps({'error': f'missing required argument {e}'})
    except Exception as e:
        return json.dumps({'error': str(e)})


def _configure(args: list[str]) -> None:
    """Apply the launching server's CLI args (and enforce them).

    Split from ``main()`` so the rules — an unknown ``--tools`` name
    kills the session, ``--task-id`` is required unless the session is
    a restricted one — are unit-testable without running the stdio
    loop.
    """
    global _ALLOWED_TOOLS
    for i, arg in enumerate(args):
        if arg == '--token' and i + 1 < len(args):
            _config['auth_token'] = args[i + 1]
        elif arg == '--port' and i + 1 < len(args):
            _config['api_base'] = f'http://{LOCALHOST}:{args[i + 1]}'
        elif arg == '--task-id' and i + 1 < len(args):
            _config['task_id'] = args[i + 1]
        elif arg == '--tools' and i + 1 < len(args):
            names = {n.strip() for n in args[i + 1].split(',') if n.strip()}
            unknown = names - {t['name'] for t in TOOLS}
            if unknown:
                # A typo'd allowlist would silently strip every tool;
                # fail at launch, loudly, naming the bad entries.
                sys.stderr.write(
                    f'ERROR: --tools names unknown tools: {sorted(unknown)}\n'
                )
                sys.exit(1)
            _ALLOWED_TOOLS = names

    if not _config['task_id'] and _ALLOWED_TOOLS is None:
        # Task-id keyed: the default full tool set. A restricted
        # session (the workspace assistant's allowlist) needs none —
        # its tools work without task context, and image generation
        # writes the workspace generated_images/ instead of a task.
        sys.stderr.write('ERROR: --task-id is required\n')
        sys.exit(1)


def main():
    """Run MCP server using stdio transport."""
    _configure(sys.argv[1:])

    async def run():
        while True:
            line = sys.stdin.readline()
            if not line:
                break

            try:
                request = json.loads(line.strip())
            except json.JSONDecodeError:
                continue

            method = request.get('method', '')
            req_id = request.get('id')

            if method == 'initialize':
                response = {
                    'jsonrpc': '2.0',
                    'id': req_id,
                    'result': {
                        'protocolVersion': '2024-11-05',
                        'capabilities': {'tools': {}},
                        'serverInfo': {
                            'name': 'vibe-seller',
                            'version': '0.1.0',
                        },
                    },
                }
            elif method == 'tools/list':
                response = {
                    'jsonrpc': '2.0',
                    'id': req_id,
                    'result': {'tools': _visible_tools()},
                }
            elif method == 'tools/call':
                tool_name = request.get('params', {}).get('name', '')
                arguments = request.get('params', {}).get('arguments', {})
                result_text = await handle_tool_call(tool_name, arguments)
                response = {
                    'jsonrpc': '2.0',
                    'id': req_id,
                    'result': {
                        'content': [{'type': 'text', 'text': result_text}],
                    },
                }
            elif method == 'notifications/initialized':
                continue  # No response needed
            else:
                response = {
                    'jsonrpc': '2.0',
                    'id': req_id,
                    'error': {
                        'code': -32601,
                        'message': f'Method not found: {method}',
                    },
                }

            sys.stdout.write(json.dumps(response) + '\n')
            sys.stdout.flush()

    asyncio.run(run())


if __name__ == '__main__':
    main()
