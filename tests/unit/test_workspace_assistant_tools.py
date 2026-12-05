"""Workspace-assistant MCP allowlist: read-only business + generation.

The assistant used to manage skills only. It now also answers store /
task / cron lookups, price-watch and competitor-watch queries, the
same-store image library, and generates images into the workspace
``generated_images/`` (no task confirm card). Publishing, writeback,
shelf/price/coupon/delete tools stay out; write operations are left to
the task Agent and to humans.
"""

import io
import json
from pathlib import Path
import sys
from unittest.mock import AsyncMock, call

import pytest

from app import mcp_assistant_tools as assistant_tools, mcp_server
from app.ai.workspace_assistant import (
    ASSISTANT_READONLY_WORKBENCH_ACTIONS,
    ASSISTANT_SKILL_TOOLS,
)

pytestmark = pytest.mark.unit

PRICE = 'vibe_seller_taobao_price_watch'
PEER = 'vibe_seller_taobao_competitor_watch'
LIBRARY = 'vibe_seller_taobao_image_library'
IMAGE = 'vibe_seller_generate_image'

# Real names from the tool catalogs — the write set this allowlist
# must never admit.
WRITE_TOOLS = (
    'vibe_seller_create_task',
    'vibe_seller_add_cron_job',
    'vibe_seller_write_workspace_file',
    'vibe_seller_delete_workspace_lines',
    'vibe_seller_send_email',
    'vibe_seller_send_chat_message',
    'vibe_seller_send_chat_file',
    'vibe_seller_set_task_result',
    'vibe_seller_set_task_error',
    'vibe_seller_set_schedule_state',
    'vibe_seller_register_finalize',
    'vibe_seller_taobao_workbench',
    'vibe_seller_taobao_material_center',
    'vibe_seller_taobao_buyershow',
    'vibe_seller_taobao_video_studio',
    'vibe_seller_taobao_detail_studio',
    'vibe_seller_taobao_item_manage',
    'vibe_seller_taobao_marketing',
    'vibe_seller_taobao_collection',
    'vibe_seller_taobao_validate_publish',
    'vibe_seller_taobao_plan_desc_backfill',
)


def _all_tool_names() -> set[str]:
    return {t['name'] for t in mcp_server.TOOLS}


def _allowlist() -> set[str]:
    return set(ASSISTANT_SKILL_TOOLS.split(','))


def test_allowlist_keeps_the_three_skill_tools():
    assert {
        'vibe_seller_list_skills',
        'vibe_seller_save_skill',
        'vibe_seller_import_skill',
    } <= _allowlist()


def test_allowlist_has_image_and_both_watches():
    assert {IMAGE, PRICE, PEER} <= _allowlist()
    assert LIBRARY in _allowlist()
    assert 'vibe_seller_list_stores' in _allowlist()
    assert 'vibe_seller_list_tasks' in _allowlist()
    assert 'vibe_seller_list_cron_jobs' in _allowlist()


def test_allowlist_names_only_real_tools():
    unknown = _allowlist() - _all_tool_names()
    assert unknown == set()


def test_allowlist_excludes_write_tools():
    assert not _allowlist() & set(WRITE_TOOLS)
    assert set(WRITE_TOOLS) <= _all_tool_names()


def test_readonly_workbench_actions_exclude_mutations():
    assert ASSISTANT_READONLY_WORKBENCH_ACTIONS[PRICE] == frozenset((
        'list',
        'alerts',
        'history',
    ))
    assert ASSISTANT_READONLY_WORKBENCH_ACTIONS[PEER] == frozenset((
        'list',
        'snapshots',
        'snapshot',
        'diff',
    ))
    assert ASSISTANT_READONLY_WORKBENCH_ACTIONS[LIBRARY] == frozenset((
        'list',
        'get',
    ))


def _stdio(monkeypatch, *, tools: str | None, vision_ready: bool = True):
    """Run main() with a tools/list request; return the listed names."""
    requests = [{'id': 1, 'method': 'tools/list'}]
    argv = ['mcp_server']
    if tools is not None:
        argv += ['--tools', tools]
    else:
        argv += ['--task-id', 'acme-task']
    stdout = io.StringIO()
    monkeypatch.setattr(mcp_server, '_ALLOWED_TOOLS', None)
    monkeypatch.setitem(mcp_server._config, 'task_id', None)
    monkeypatch.setattr(mcp_server.vision, 'vision_ready', lambda: vision_ready)
    monkeypatch.setattr(sys, 'argv', argv)
    monkeypatch.setattr(
        sys,
        'stdin',
        io.StringIO(''.join(json.dumps(r) + '\n' for r in requests)),
    )
    monkeypatch.setattr(sys, 'stdout', stdout)
    mcp_server.main()
    listed = json.loads(stdout.getvalue().splitlines()[0])
    return {t['name'] for t in listed['result']['tools']}


def test_tools_filter_passes_only_the_allowlist(monkeypatch):
    listed = _stdio(monkeypatch, tools=ASSISTANT_SKILL_TOOLS)
    assert listed == _allowlist()


def test_tools_filter_still_lists_image_without_vision(monkeypatch):
    """A configured allowlist entry stays listed even if vision is off?

    No: the capability gate still hides it — the assistant session
    then never sees a tool it cannot use. The allowlist itself is
    static; visibility follows vision_ready as for any session.
    """
    listed = _stdio(
        monkeypatch, tools=ASSISTANT_SKILL_TOOLS, vision_ready=False
    )
    assert IMAGE not in listed
    assert {PRICE, PEER, LIBRARY} <= listed
    assert listed - {IMAGE} == _allowlist() - {IMAGE}


def test_full_task_session_still_lists_write_tools(monkeypatch):
    listed = _stdio(monkeypatch, tools=None)
    assert set(WRITE_TOOLS) <= listed
    assert _allowlist() <= listed


def _call(monkeypatch, name, arguments, *, allowed=None, task_id=None):
    stdout = io.StringIO()
    monkeypatch.setattr(
        mcp_server,
        '_ALLOWED_TOOLS',
        None if allowed is None else set(allowed.split(',')),
    )
    monkeypatch.setitem(mcp_server._config, 'task_id', task_id)
    monkeypatch.setattr(
        sys,
        'stdin',
        io.StringIO(
            json.dumps({
                'id': 1,
                'method': 'tools/call',
                'params': {'name': name, 'arguments': arguments},
            })
            + '\n'
        ),
    )
    monkeypatch.setattr(sys, 'stdout', stdout)
    mcp_server.main()
    response = json.loads(stdout.getvalue().splitlines()[0])
    return json.loads(response['result']['content'][0]['text'])


def test_dispatch_refuses_a_tool_outside_the_allowlist(monkeypatch):
    result = _call(
        monkeypatch,
        'vibe_seller_taobao_marketing',
        {'action': 'list'},
        allowed=ASSISTANT_SKILL_TOOLS,
    )
    assert 'not available in this session' in result['error']


def test_dispatch_still_allows_skill_tools(monkeypatch):
    mock = AsyncMock(return_value=[])
    monkeypatch.setattr(mcp_server, 'call_api', mock)
    result = _call(
        monkeypatch,
        'vibe_seller_list_skills',
        {},
        allowed=ASSISTANT_SKILL_TOOLS,
    )
    assert result == []
    mock.assert_awaited_once_with('GET', '/api/workspace/skills')


def test_price_watch_list_is_user_scoped_in_assistant(monkeypatch):
    mock = AsyncMock(return_value={'items': []})
    monkeypatch.setattr(mcp_server, 'call_api', mock)
    result = _call(
        monkeypatch,
        PRICE,
        {'action': 'list'},
        allowed=ASSISTANT_SKILL_TOOLS,
    )
    assert result == {'items': []}
    # No task lookup, no store bind: the REST route is user-scoped.
    mock.assert_awaited_once_with('GET', '/api/price-watch')


@pytest.mark.parametrize(
    ('tool', 'action', 'args'),
    [
        (PRICE, 'create', {'options': {'url': 'https://item.taobao.com'}}),
        (PRICE, 'check', {'watch_id': 'acme-watch'}),
        (PEER, 'scan', {'shop_key': 'acme.tmall.com'}),
        (LIBRARY, 'set_tags', {'image_id': 'img', 'options': {'tags': ['x']}}),
        (LIBRARY, 'batch_download', {'options': {'image_ids': ['img']}}),
    ],
)
def test_assistant_refuses_write_and_scan_actions(
    monkeypatch, tool, action, args
):
    mock = AsyncMock()
    monkeypatch.setattr(mcp_server, 'call_api', mock)
    result = _call(
        monkeypatch,
        tool,
        {'action': action, **args},
        allowed=ASSISTANT_SKILL_TOOLS,
    )
    assert '任务' in result['error']
    mock.assert_not_awaited()


def test_competitor_list_is_user_scoped_in_assistant(monkeypatch):
    mock = AsyncMock(return_value={'items': []})
    monkeypatch.setattr(mcp_server, 'call_api', mock)
    result = _call(
        monkeypatch,
        PEER,
        {'action': 'list'},
        allowed=ASSISTANT_SKILL_TOOLS,
    )
    assert result == {'items': []}
    mock.assert_awaited_once_with('GET', '/api/competitor/shops')


def test_image_library_list_unions_the_caller_stores(monkeypatch):
    mock = AsyncMock(
        side_effect=[
            [{'id': 'store-a', 'name': 'A'}, {'id': 'store-b', 'name': 'B'}],
            {
                'items': [{'id': 'img-a'}],
                'total': 1,
                'stores': [
                    {'id': 'store-a', 'name': 'A', 'count': 1},
                ],
            },
            {
                'items': [{'id': 'img-b'}],
                'total': 1,
                'stores': [
                    {'id': 'store-b', 'name': 'B', 'count': 1},
                ],
            },
        ]
    )
    monkeypatch.setattr(mcp_server, 'call_api', mock)
    seen = []

    async def library(arguments, *, call_api, task_store):
        store_id = await task_store(executing=False)
        seen.append(store_id)
        return await call_api('GET', f'/api/image-library?store_id={store_id}')

    monkeypatch.setattr(assistant_tools, 'taobao_image_library', library)
    result = _call(
        monkeypatch,
        LIBRARY,
        {'action': 'list', 'options': {'limit': 24}},
        allowed=ASSISTANT_SKILL_TOOLS,
    )
    assert seen == ['store-a', 'store-b']
    assert [item['id'] for item in result['items']] == ['img-a', 'img-b']
    assert result['total'] == 2
    assert {s['id'] for s in result['stores']} == {'store-a', 'store-b'}


def test_generate_image_writes_workspace_generated_images(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(
        assistant_tools, 'VIBE_SELLER_DIR', tmp_path, raising=False
    )
    monkeypatch.setattr(assistant_tools.vision, 'is_fake', lambda: True)
    monkeypatch.setattr(
        assistant_tools.vision,
        'generate_image',
        AsyncMock(return_value=b'png-bytes'),
    )
    result = _call(
        monkeypatch,
        IMAGE,
        {'prompt': 'a red cube', 'output_name': 'cube.png'},
        allowed=ASSISTANT_SKILL_TOOLS,
    )
    assert result['status'] == 'ok'
    rel = Path(result['path'])
    assert rel.parts[0] == 'generated_images'
    assert rel.name == 'cube.png'
    assert (tmp_path / rel).read_bytes() == b'png-bytes'
    assert result['url'].startswith('/api/workspace/file/raw?path=')


def test_generate_image_refuses_without_a_backend(monkeypatch, tmp_path):
    monkeypatch.setattr(
        assistant_tools, 'VIBE_SELLER_DIR', tmp_path, raising=False
    )
    monkeypatch.setattr(assistant_tools.vision, 'is_fake', lambda: False)
    monkeypatch.setattr(
        assistant_tools.vision, 'backend_configured', lambda p: False
    )
    result = _call(
        monkeypatch,
        IMAGE,
        {'prompt': 'a red cube'},
        allowed=ASSISTANT_SKILL_TOOLS,
    )
    assert 'Vision' in result['error']
    assert not (tmp_path / 'generated_images').exists()


def test_generate_image_ignores_a_path_in_output_name(monkeypatch, tmp_path):
    monkeypatch.setattr(
        assistant_tools, 'VIBE_SELLER_DIR', tmp_path, raising=False
    )
    monkeypatch.setattr(assistant_tools.vision, 'is_fake', lambda: True)
    monkeypatch.setattr(
        assistant_tools.vision,
        'generate_image',
        AsyncMock(return_value=b'png'),
    )
    result = _call(
        monkeypatch,
        IMAGE,
        {'prompt': 'x', 'output_name': '../../evil.png'},
        allowed=ASSISTANT_SKILL_TOOLS,
    )
    written = list((tmp_path / 'generated_images').iterdir())
    assert len(written) == 1
    assert written[0].parent == tmp_path / 'generated_images'
    assert result['path'] == f'generated_images/{written[0].name}'


def test_task_session_generate_image_still_uses_the_confirm_route(
    monkeypatch,
):
    mock = AsyncMock(
        return_value={'status': 'ok', 'path': 'generated_images/a.png'}
    )
    monkeypatch.setattr(mcp_server, 'call_api', mock)
    result = _call(
        monkeypatch,
        IMAGE,
        {'prompt': 'a red cube'},
        allowed=None,
        task_id='acme-task',
    )
    assert result['status'] == 'ok'
    mock.assert_awaited_once_with(
        'POST',
        '/api/tasks/acme-task/image/generate',
        {
            'prompt': 'a red cube',
            'model': None,
            'reference_images': [],
            'output_name': None,
            'kind': None,
            'aspect_ratio': None,
            'provider': None,
        },
        timeout=None,
    )


def test_task_session_image_library_still_binds_the_task_store(monkeypatch):
    mock = AsyncMock(
        side_effect=[{'store_id': 'acme', 'status': 'running'}, {'items': []}]
    )
    monkeypatch.setattr(mcp_server, 'call_api', mock)
    result = _call(
        monkeypatch,
        LIBRARY,
        {'action': 'list'},
        allowed=None,
        task_id='acme-task',
    )
    assert result == {'items': []}
    # Task lookup, then the store-scoped library list.
    assert mock.await_args_list[0] == call('GET', '/api/tasks/acme-task')
    assert mock.await_count == 2
