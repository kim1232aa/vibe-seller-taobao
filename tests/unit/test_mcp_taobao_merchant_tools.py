"""Unit tests for new/extended in-task Taobao merchant MCP tools."""

import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from app import mcp_server
from app.agent_mcp import tools as _ext_tools  # noqa: F401
from app.agent_mcp.registry import tool_definitions

pytestmark = pytest.mark.unit

DETAIL = 'vibe_seller_taobao_detail_studio'
LIBRARY = 'vibe_seller_taobao_image_library'
ITEM_MANAGE = 'vibe_seller_taobao_item_manage'
MARKETING = 'vibe_seller_taobao_marketing'
VIDEO = 'vibe_seller_taobao_video_studio'

ITEM = '100000000001'
DETAIL_PROJ = 'ds_000000000001'
VIDEO_PROJ = 'vs_000000000001'
PLAN_ID = 'plan_000000000001'
DRAFT_ID = 'draft_000000000001'
IMAGE_ID = 'main34:cand_000000000001'


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setitem(mcp_server._config, 'task_id', 'acme-task')
    mock = AsyncMock(return_value={'store_id': 'acme', 'status': 'running'})
    monkeypatch.setattr(mcp_server, 'call_api', mock)
    return mock


async def invoke(tool: str, action: str, **args):
    return json.loads(
        await mcp_server.handle_tool_call(tool, {'action': action, **args})
    )


def test_new_merchant_tools_discoverable_and_external_mcp_not_expanded(
    monkeypatch,
):
    monkeypatch.setattr(mcp_server.vision, 'vision_ready', lambda: False)
    in_task = {t['name'] for t in mcp_server._visible_tools()}
    assert {DETAIL, LIBRARY, ITEM_MANAGE, MARKETING, VIDEO} <= in_task
    external = {t['name'] for t in tool_definitions()}
    assert not any(name.startswith('vibe_seller_taobao_') for name in external)


def test_new_merchant_skills_registered_in_manifest():
    root = Path(__file__).resolve().parents[2]
    skills = root / 'app' / 'skills_v2'
    registered = set(
        (skills / 'MANIFEST.txt').read_text(encoding='utf-8').splitlines()
    )
    expected = {
        'qianniu-detail-studio': DETAIL,
        'qianniu-image-library': LIBRARY,
        'qianniu-item-manage': ITEM_MANAGE,
        'qianniu-marketing': MARKETING,
        'qianniu-video-studio': VIDEO,
    }
    for slug, tool_name in expected.items():
        rel = f'{slug}/SKILL.md'
        assert rel in registered
        text = (skills / rel).read_text(encoding='utf-8')
        assert tool_name in text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('tool', 'action', 'args', 'method', 'route', 'body'),
    [
        (
            DETAIL,
            'models',
            {'options': {'refresh': True}},
            'GET',
            '/api/detail-studio/ai-models?refresh=true',
            None,
        ),
        (
            DETAIL,
            'store_items',
            {},
            'GET',
            '/api/detail-studio/store-items?store_id=acme',
            None,
        ),
        (
            DETAIL,
            'list',
            {},
            'GET',
            '/api/detail-studio/projects?store_id=acme',
            None,
        ),
        (
            DETAIL,
            'create',
            {'options': {'product_name': 'widget-006'}},
            'POST',
            '/api/detail-studio/projects',
            {'product_name': 'widget-006', 'store_id': 'acme'},
        ),
        (
            DETAIL,
            'get',
            {'project_id': DETAIL_PROJ},
            'GET',
            f'/api/detail-studio/projects/{DETAIL_PROJ}',
            None,
        ),
        (
            DETAIL,
            'update',
            {'project_id': DETAIL_PROJ, 'options': {'title': '新标题'}},
            'PATCH',
            f'/api/detail-studio/projects/{DETAIL_PROJ}',
            {'title': '新标题'},
        ),
        (
            DETAIL,
            'plan',
            {'project_id': DETAIL_PROJ, 'options': {'use_ai_extract': False}},
            'POST',
            f'/api/detail-studio/projects/{DETAIL_PROJ}/plan',
            {'use_ai_extract': False},
        ),
        (
            DETAIL,
            'update_slot',
            {
                'project_id': DETAIL_PROJ,
                'slot_id': 'detail_01',
                'options': {'prompt': '主视觉'},
            },
            'PUT',
            f'/api/detail-studio/projects/{DETAIL_PROJ}/slots/detail_01',
            {'prompt': '主视觉'},
        ),
        (
            DETAIL,
            'refine_slot',
            {
                'project_id': DETAIL_PROJ,
                'slot_id': 'detail_01',
                'options': {'feedback': '更简洁'},
            },
            'POST',
            f'/api/detail-studio/projects/{DETAIL_PROJ}/slots/detail_01/refine',
            {'feedback': '更简洁'},
        ),
        (
            DETAIL,
            'generate_slot',
            {
                'project_id': DETAIL_PROJ,
                'slot_id': 'detail_02',
                'options': {'auto_review': False},
            },
            'POST',
            f'/api/detail-studio/projects/{DETAIL_PROJ}/slots/detail_02/generate',
            {'auto_review': False},
        ),
        (
            DETAIL,
            'review_slot',
            {
                'project_id': DETAIL_PROJ,
                'slot_id': 'detail_02',
                'options': {'review_model': 'm1'},
            },
            'POST',
            f'/api/detail-studio/projects/{DETAIL_PROJ}/slots/detail_02/review',
            {'review_model': 'm1'},
        ),
        (
            DETAIL,
            'batch_generate',
            {'project_id': DETAIL_PROJ, 'options': {'wait': True}},
            'POST',
            f'/api/detail-studio/projects/{DETAIL_PROJ}/generate-batch',
            {'wait': True},
        ),
        (
            DETAIL,
            'batch_stop',
            {'project_id': DETAIL_PROJ},
            'POST',
            f'/api/detail-studio/projects/{DETAIL_PROJ}/stop',
            {},
        ),
        (
            LIBRARY,
            'list',
            {'options': {'source': 'main34', 'tag': ['精选'], 'limit': 10}},
            'GET',
            '/api/image-library/images?source=main34&tag=%E7%B2%BE%E9%80%89&limit=10&store_id=acme',
            None,
        ),
        (
            LIBRARY,
            'get',
            {'image_id': IMAGE_ID},
            'GET',
            '/api/image-library/images/main34%3Acand_000000000001',
            None,
        ),
        (
            LIBRARY,
            'redraw',
            {'image_id': IMAGE_ID},
            'GET',
            '/api/image-library/images/main34%3Acand_000000000001/redraw',
            None,
        ),
        (
            LIBRARY,
            'set_tags',
            {'image_id': IMAGE_ID, 'options': {'tags': ['新品']}},
            'PUT',
            '/api/image-library/images/main34%3Acand_000000000001/tags',
            {'tags': ['新品']},
        ),
        (
            ITEM_MANAGE,
            'capabilities',
            {},
            'GET',
            '/api/stores/acme/item-manage/capabilities',
            None,
        ),
        (
            ITEM_MANAGE,
            'query_items',
            {'options': {'scope': 'inventory'}},
            'POST',
            '/api/stores/acme/item-manage/items/query',
            {'scope': 'inventory'},
        ),
        (
            ITEM_MANAGE,
            'preview_action',
            {'options': {'operation': 'down', 'item_ids': [ITEM]}},
            'POST',
            '/api/stores/acme/item-manage/actions/preview',
            {'operation': 'down', 'item_ids': [ITEM]},
        ),
        (
            ITEM_MANAGE,
            'get_plan',
            {'plan_id': PLAN_ID},
            'GET',
            f'/api/stores/acme/item-manage/plans/{PLAN_ID}',
            None,
        ),
        (
            ITEM_MANAGE,
            'readback',
            {'plan_id': PLAN_ID},
            'POST',
            f'/api/stores/acme/item-manage/plans/{PLAN_ID}/readback',
            {},
        ),
        (
            ITEM_MANAGE,
            'excel_preview',
            {'options': {'workbook_id': 'wb-1', 'columns': {'price': '价格'}}},
            'POST',
            '/api/stores/acme/item-manage/excel/preview',
            {'workbook_id': 'wb-1', 'columns': {'price': '价格'}},
        ),
        (
            ITEM_MANAGE,
            'health_candidates',
            {'options': {'report': {'items': []}}},
            'POST',
            '/api/stores/acme/item-manage/health/candidates',
            {'report': {'items': []}},
        ),
        (
            MARKETING,
            'list',
            {},
            'GET',
            '/api/marketing/drafts?store_id=acme',
            None,
        ),
        (
            MARKETING,
            'create',
            {
                'options': {
                    'kind': 'item_discount',
                    'name': '折扣测试',
                    'start_at': '2026-12-10T00:00:00+08:00',
                    'end_at': '2026-12-12T00:00:00+08:00',
                    'scope': {'mode': 'include', 'item_ids': [ITEM]},
                    'discount': {'discount_rate': '8.5'},
                }
            },
            'POST',
            '/api/marketing/drafts',
            {
                'kind': 'item_discount',
                'name': '折扣测试',
                'start_at': '2026-12-10T00:00:00+08:00',
                'end_at': '2026-12-12T00:00:00+08:00',
                'scope': {'mode': 'include', 'item_ids': [ITEM]},
                'discount': {'discount_rate': '8.5'},
                'store_id': 'acme',
            },
        ),
        (
            VIDEO,
            'script_checks',
            {
                'project_id': VIDEO_PROJ,
                'options': {'enable_model_review': False},
            },
            'POST',
            f'/api/video-studio/projects/{VIDEO_PROJ}/script/checks',
            {'enable_model_review': False},
        ),
        (
            VIDEO,
            'script_export',
            {'project_id': VIDEO_PROJ},
            'GET',
            f'/api/video-studio/projects/{VIDEO_PROJ}/script/export?format=json',
            None,
        ),
        (
            VIDEO,
            'reverse_capabilities',
            {'options': {'local_model': 'tiny'}},
            'GET',
            '/api/video-studio/reverse/capabilities?local_model=tiny',
            None,
        ),
        (
            VIDEO,
            'reverse_get',
            {'project_id': VIDEO_PROJ},
            'GET',
            f'/api/video-studio/projects/{VIDEO_PROJ}/reverse',
            None,
        ),
        (
            VIDEO,
            'reverse_options',
            {'project_id': VIDEO_PROJ, 'options': {'transcribe_mode': 'local'}},
            'PUT',
            f'/api/video-studio/projects/{VIDEO_PROJ}/reverse/options',
            {'transcribe_mode': 'local'},
        ),
        (
            VIDEO,
            'reverse_transcribe',
            {'project_id': VIDEO_PROJ},
            'POST',
            f'/api/video-studio/projects/{VIDEO_PROJ}/reverse/transcribe',
            {},
        ),
        (
            VIDEO,
            'reverse_migrate',
            {'project_id': VIDEO_PROJ, 'options': {'product_facts': '纯棉'}},
            'POST',
            f'/api/video-studio/projects/{VIDEO_PROJ}/reverse/migrate',
            {'product_facts': '纯棉'},
        ),
        (
            VIDEO,
            'reverse_apply',
            {'project_id': VIDEO_PROJ, 'options': {'asset_ids': ['a1']}},
            'POST',
            f'/api/video-studio/projects/{VIDEO_PROJ}/reverse/apply',
            {'asset_ids': ['a1']},
        ),
    ],
)
async def test_merchant_tool_routes(
    api, tool, action, args, method, route, body
):
    result = await invoke(tool, action, **args)
    assert result == {'store_id': 'acme', 'status': 'running'}
    expected = (method, route) if body is None else (method, route, body)
    assert api.await_args_list[-1].args == expected


@pytest.mark.asyncio
async def test_marketing_draft_routes_check_store_first(api):
    api.return_value = {
        'draft': {'id': DRAFT_ID, 'store_id': 'acme', 'task_id': None}
    }
    task = {'store_id': 'acme', 'status': 'running'}
    draft = {'draft': {'id': DRAFT_ID, 'store_id': 'acme', 'task_id': None}}
    api.side_effect = [
        task,
        draft,
        {'draft': {'id': DRAFT_ID}},
        task,
        draft,
        {'draft': {'id': DRAFT_ID}},
        task,
        draft,
        {'draft': {'id': DRAFT_ID}},
        task,
        draft,
        {'prompt': 'p'},
        task,
        draft,
        {'draft': {'id': DRAFT_ID}},
        task,
        draft,
        {'draft': {'id': DRAFT_ID}},
    ]
    await invoke(MARKETING, 'get', draft_id=DRAFT_ID)
    await invoke(
        MARKETING, 'update', draft_id=DRAFT_ID, options={'notes': 'ok'}
    )
    await invoke(MARKETING, 'preview', draft_id=DRAFT_ID, options={'items': []})
    await invoke(MARKETING, 'task_prompt', draft_id=DRAFT_ID)
    await invoke(MARKETING, 'mark_execution', draft_id=DRAFT_ID)
    assert api.await_args_list[-1].args == (
        'POST',
        f'/api/marketing/drafts/{DRAFT_ID}/execution',
        {'task_id': 'acme-task'},
    )
    await invoke(
        MARKETING,
        'record_results',
        draft_id=DRAFT_ID,
        options={'results': [{'item_id': ITEM, 'ok': True}], 'finished': True},
    )
    assert api.await_args_list[-1].args == (
        'POST',
        f'/api/marketing/drafts/{DRAFT_ID}/results',
        {'results': [{'item_id': ITEM, 'ok': True}], 'finished': True},
    )


@pytest.mark.asyncio
async def test_download_and_upload_kwargs_forwarded(api):
    await invoke(
        DETAIL,
        'export',
        project_id=DETAIL_PROJ,
        options={'approved_only': True},
    )
    assert api.await_args_list[-1].args == (
        'GET',
        f'/api/detail-studio/projects/{DETAIL_PROJ}/export.zip?approved_only=true',
    )
    assert api.await_args_list[-1].kwargs == {
        'download_name': f'detail_{DETAIL_PROJ}.zip'
    }

    await invoke(
        DETAIL,
        'upload_references',
        project_id=DETAIL_PROJ,
        source_paths=['ref.png'],
    )
    assert api.await_args_list[-1].kwargs['upload_paths'] == ['ref.png']

    await invoke(
        VIDEO,
        'reverse_upload',
        project_id=VIDEO_PROJ,
        source_path='ref.mp4',
    )
    assert api.await_args_list[-1].kwargs['upload_file_path'] == 'ref.mp4'

    await invoke(
        VIDEO,
        'reverse_frame',
        project_id=VIDEO_PROJ,
        frame_index=0,
    )
    assert api.await_args_list[-1].args == (
        'GET',
        f'/api/video-studio/projects/{VIDEO_PROJ}/reverse/frames/0',
    )
    assert api.await_args_list[-1].kwargs == {
        'download_name': f'{VIDEO_PROJ}_frame_0.jpg'
    }

    await invoke(
        VIDEO,
        'script_export',
        project_id=VIDEO_PROJ,
        options={'format': 'markdown'},
    )
    assert api.await_args_list[-1].args == (
        'GET',
        f'/api/video-studio/projects/{VIDEO_PROJ}/script/export?format=markdown',
    )
    assert api.await_args_list[-1].kwargs == {
        'download_name': f'{VIDEO_PROJ}_script.md'
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('tool', 'action', 'args'),
    [
        (
            DETAIL,
            'human_review',
            {'project_id': DETAIL_PROJ, 'slot_id': 'detail_01'},
        ),
        (DETAIL, 'delete', {'project_id': DETAIL_PROJ}),
        (DETAIL, 'delete_reference', {'project_id': DETAIL_PROJ}),
        (DETAIL, 'list', {'options': {'store_id': 'other'}}),
        (DETAIL, 'models', {'options': {'unknown': True}}),
        (LIBRARY, 'delete_tag', {'options': {'tag': 'x'}}),
        (LIBRARY, 'preview_delete_tag', {'options': {'tag': 'x'}}),
        (LIBRARY, 'list_tags', {}),
        (LIBRARY, 'list', {'options': {'store_id': '__unassigned__'}}),
        (LIBRARY, 'list', {'options': {'source': 'buyershow'}}),
        (LIBRARY, 'list', {'options': {'source': 'free_studio'}}),
        (
            LIBRARY,
            'list',
            {'options': {'start_date': '2026-12-03', 'end_date': '2026-12-01'}},
        ),
        (LIBRARY, 'get', {'image_id': '../secret'}),
        (ITEM_MANAGE, 'execute', {'plan_id': PLAN_ID}),
        (ITEM_MANAGE, 'import', {'plan_id': PLAN_ID}),
        (ITEM_MANAGE, 'begin_import', {'plan_id': PLAN_ID}),
        (ITEM_MANAGE, 'excel_inspect', {'options': {'content_base64': 'abc'}}),
        (ITEM_MANAGE, 'excel_inspect', {}),
        (ITEM_MANAGE, 'import_results', {'plan_id': PLAN_ID}),
        (
            ITEM_MANAGE,
            'health_candidates',
            {'source_path': 's.json', 'options': {'report': {}}},
        ),
        (MARKETING, 'confirm', {'draft_id': DRAFT_ID}),
        (
            MARKETING,
            'create',
            {
                'options': {
                    'store_id': 'other',
                    'kind': 'activity',
                    'name': 'x',
                    'start_at': '2026-12-10T00:00:00+08:00',
                    'end_at': '2026-12-11T00:00:00+08:00',
                }
            },
        ),
        (
            MARKETING,
            'create',
            {
                'options': {
                    'status': 'confirmed',
                    'kind': 'activity',
                    'name': 'x',
                    'start_at': '2026-12-10T00:00:00+08:00',
                    'end_at': '2026-12-11T00:00:00+08:00',
                }
            },
        ),
        (
            MARKETING,
            'mark_execution',
            {'draft_id': DRAFT_ID, 'options': {'task_id': 'other-task'}},
        ),
        (VIDEO, 'media_probe', {'options': {'path': '../outside.mp4'}}),
        (
            VIDEO,
            'reverse_analyze',
            {'project_id': VIDEO_PROJ, 'options': {'path': '../outside.mp4'}},
        ),
        (VIDEO, 'reverse_upload', {'project_id': VIDEO_PROJ}),
        (VIDEO, 'reverse_frame', {'project_id': VIDEO_PROJ}),
        (
            VIDEO,
            'script_export',
            {'project_id': VIDEO_PROJ, 'options': {'format': 'html'}},
        ),
    ],
)
async def test_refused_actions_and_options(api, tool, action, args):
    result = await invoke(tool, action, **args)
    assert 'error' in result
    api.assert_not_awaited()


@pytest.mark.asyncio
async def test_plan_vs_execution_phase_rules(api):
    api.return_value = {'store_id': 'acme', 'status': 'designing'}
    for tool, action, args in (
        (DETAIL, 'create', {'options': {'product_name': 'x'}}),
        (
            LIBRARY,
            'set_tags',
            {'image_id': IMAGE_ID, 'options': {'tags': ['a']}},
        ),
        (
            ITEM_MANAGE,
            'preview_action',
            {'options': {'operation': 'down', 'item_ids': [ITEM]}},
        ),
        (
            MARKETING,
            'create',
            {
                'options': {
                    'kind': 'activity',
                    'name': 'n',
                    'start_at': '2026-12-10T00:00:00+08:00',
                    'end_at': '2026-12-12T00:00:00+08:00',
                }
            },
        ),
        (
            VIDEO,
            'reverse_options',
            {'project_id': VIDEO_PROJ, 'options': {'transcribe_mode': 'local'}},
        ),
        (
            VIDEO,
            'script_checks',
            {'project_id': VIDEO_PROJ, 'options': {'auto_repair': True}},
        ),
    ):
        res = await invoke(tool, action, **args)
        assert 'error' in res

    assert await invoke(DETAIL, 'list') == api.return_value
    assert await invoke(LIBRARY, 'list') == api.return_value
    assert await invoke(ITEM_MANAGE, 'capabilities') == api.return_value
    assert (
        await invoke(
            ITEM_MANAGE, 'health_candidates', options={'report': {'items': []}}
        )
        == api.return_value
    )
    assert await invoke(MARKETING, 'list') == api.return_value
    assert await invoke(VIDEO, 'reverse_capabilities') == api.return_value
    assert (
        await invoke(
            VIDEO,
            'script_checks',
            project_id=VIDEO_PROJ,
            options={'enable_model_review': False},
        )
        == api.return_value
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('tool', 'action', 'args'),
    [
        (DETAIL, 'list', {}),
        (LIBRARY, 'list', {}),
        (ITEM_MANAGE, 'capabilities', {}),
        (MARKETING, 'list', {}),
    ],
)
async def test_bound_store_required_for_new_tools(api, tool, action, args):
    api.return_value = {'store_id': None, 'status': 'running'}
    assert 'error' in await invoke(tool, action, **args)
    api.assert_awaited_once_with('GET', '/api/tasks/acme-task')
