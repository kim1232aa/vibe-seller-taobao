"""Permission and cross-store boundary tests for Taobao merchant MCP tools.

The AI bot may preview and read, but anything that mutates the live shop
(plan execute, Excel import, marketing draft confirm) stays behind
``InteractiveOnlyMiddleware`` and is asserted to return 403 here. The
``PlanStore`` owner check and the marketing task-ownership check are
pinned too, so one task in a store cannot read or finish another's work.
"""

from __future__ import annotations

import base64
import json

import openpyxl
import pytest

from app import mcp_server
from tests.unit.merchant_asgi_support import (
    ITEM_MANAGE,
    MARKETING,
    invoke,
    merchant_env,
)
from tests.unit.test_item_manage_excel_health import workbook_bytes

pytestmark = pytest.mark.unit


@pytest.fixture(name='merchant_asgi')
async def _merchant_asgi(tmp_path, monkeypatch):
    async with merchant_env(tmp_path, monkeypatch) as env:
        yield env


async def test_item_manage_and_permission_boundaries_e2e(
    merchant_asgi, monkeypatch
):
    env = merchant_asgi

    caps = await invoke(ITEM_MANAGE, 'capabilities')
    assert caps['route'] == 'official_browser'

    listed = await invoke(
        ITEM_MANAGE, 'query_items', options={'scope': 'on_sale'}
    )
    assert [r['item_id'] for r in listed['items']] == [
        '100000000001',
        '100000000002',
    ]

    preview = await invoke(
        ITEM_MANAGE,
        'preview_action',
        options={'operation': 'down', 'item_ids': ['100000000001']},
    )
    plan_id = preview['id']
    assert preview['state'] == 'preview'
    assert (await invoke(ITEM_MANAGE, 'get_plan', plan_id=plan_id))[
        'id'
    ] == plan_id

    # AI bot is blocked by InteractiveOnlyMiddleware on execute & import
    denied_exec = await env.bot_http.post(
        f'/api/stores/acme/item-manage/plans/{plan_id}/execute',
        json={'confirmed': True, 'confirmation': preview['confirmation']},
    )
    assert denied_exec.status_code == 403

    # PlanStore isolates plans by owner_id (human UI cannot read/execute AI plan)
    human_read_ai = await env.human_ui.get(
        f'/api/stores/acme/item-manage/plans/{plan_id}'
    )
    assert human_read_ai.status_code == 404

    human_plan = (
        await env.human_ui.post(
            '/api/stores/acme/item-manage/actions/preview',
            json={'operation': 'down', 'item_ids': ['100000000001']},
        )
    ).json()
    ai_read_human = await invoke(
        ITEM_MANAGE, 'get_plan', plan_id=human_plan['id']
    )
    assert ai_read_human['detail']['code'] == 'plan_not_found'

    # Excel export -> inspect -> preview -> file -> import_results
    async def fake_export():
        return 'qianniu-export.xlsx', workbook_bytes()

    monkeypatch.setattr(
        env.fake_gateway, 'export_excel', fake_export, raising=False
    )
    exported = await invoke(ITEM_MANAGE, 'excel_export')
    wb_path = env.task_root / exported['download']['file']
    assert wb_path.is_file()

    inspected = await invoke(
        ITEM_MANAGE, 'excel_inspect', source_path=exported['download']['file']
    )
    excel_prev = await invoke(
        ITEM_MANAGE,
        'excel_preview',
        options={
            'workbook_id': inspected['workbook_id'],
            'columns': {'price': '价格'},
            'edits': [{'item_id': '100000000001', 'fields': {'价格': '12.50'}}],
        },
    )
    excel_file = await invoke(
        ITEM_MANAGE, 'excel_file', plan_id=excel_prev['id']
    )
    import_xlsx = env.task_root / excel_file['file']
    assert import_xlsx.is_file()
    loaded_wb = openpyxl.load_workbook(import_xlsx)
    assert loaded_wb.active['C2'].value == '12.50'
    loaded_wb.close()

    # InteractiveOnlyMiddleware blocks AI bot from /import
    denied_import = await env.bot_http.post(
        f'/api/stores/acme/item-manage/plans/{excel_prev["id"]}/import',
        json={'confirmed': True, 'confirmation': excel_prev['confirmation']},
    )
    assert denied_import.status_code == 403

    # Human confirms import -> AI can parse import_results and readback live value
    human_plan_x = (
        await env.human_ui.post(
            '/api/stores/acme/item-manage/excel/inspect',
            json={
                'filename': 'official.xlsx',
                'content_base64': base64.b64encode(workbook_bytes()).decode(),
            },
        )
    ).json()
    assert 'workbook_id' in human_plan_x

    res_wb = openpyxl.Workbook()
    res_wb.active.append(['商品ID', '导入结果', '失败原因'])
    res_wb.active.append(['100000000001', '成功', ''])
    res_path = env.task_root / 'import_result.xlsx'
    res_wb.save(res_path)
    res_wb.close()

    # Before official import confirmation, import_results rejects cleanly (409)
    unconfirmed_res = await invoke(
        ITEM_MANAGE,
        'import_results',
        plan_id=excel_prev['id'],
        source_path='import_result.xlsx',
    )
    assert unconfirmed_res['detail']['code'] == 'confirmation_required'

    # Human confirm on AI-owned plan returns 404 (owner_id isolation)
    human_confirm_ai = await env.human_ui.post(
        f'/api/stores/acme/item-manage/plans/{excel_prev["id"]}/import',
        json={'confirmed': True, 'confirmation': excel_prev['confirmation']},
    )
    assert human_confirm_ai.status_code == 404

    # Health candidates from workspace scored.json
    (env.task_root / 'scored.json').write_text(
        json.dumps({
            'items': [
                {
                    'itemId': '100000000001',
                    'itemName': 'widget-006',
                    'tier': '滞销款',
                    'action': '降低资源',
                    'score': {'scale': 10, 'efficiency': 20, 'growth': 15},
                }
            ]
        }),
        encoding='utf-8',
    )
    health_res = await invoke(
        ITEM_MANAGE, 'health_candidates', source_path='scored.json'
    )
    assert [i['item_id'] for i in health_res['items']] == ['100000000001']


async def test_marketing_e2e_human_confirm_gate_and_cross_store_guards(
    merchant_asgi, monkeypatch
):
    env = merchant_asgi

    # Seed another store's draft
    other_draft = (
        await env.human_ui.post(
            '/api/marketing/drafts',
            json={
                'store_id': 'other',
                'kind': 'activity',
                'name': '他店活动',
                'start_at': '2026-12-10T00:00:00+08:00',
                'end_at': '2026-12-12T00:00:00+08:00',
                'scope': {'mode': 'all', 'item_ids': []},
            },
        )
    ).json()['draft']

    created = await invoke(
        MARKETING,
        'create',
        options={
            'kind': 'coupon',
            'name': 'Acme 满100减10',
            'start_at': '2026-12-10T00:00:00+08:00',
            'end_at': '2026-12-12T00:00:00+08:00',
            'scope': {'mode': 'include', 'item_ids': ['100000000001']},
            'coupon': {
                'amount_off': '10',
                'threshold': '100',
                'total_count': 50,
            },
        },
    )
    draft_id = created['draft']['id']

    listed = await invoke(MARKETING, 'list')
    assert [d['id'] for d in listed['drafts']] == [draft_id]

    # Cross-store draft access refused
    assert 'error' in await invoke(MARKETING, 'get', draft_id=other_draft['id'])
    assert 'error' in await invoke(
        MARKETING, 'preview', draft_id=other_draft['id'], options={'items': []}
    )

    previewed = await invoke(
        MARKETING,
        'preview',
        draft_id=draft_id,
        options={
            'items': [
                {
                    'item_id': '100000000001',
                    'title': 'Acme 陶瓷杯',
                    'price': '120',
                }
            ]
        },
    )
    draft_hash = previewed['preview']['draft_hash']

    # Bot cannot confirm via HTTP
    bot_confirm = await env.bot_http.post(
        f'/api/marketing/drafts/{draft_id}/confirm',
        json={'preview_hash': draft_hash},
    )
    assert bot_confirm.status_code == 403

    # Human confirms in UI -> bot executes and records results
    ui_confirm = await env.human_ui.post(
        f'/api/marketing/drafts/{draft_id}/confirm',
        json={'preview_hash': draft_hash},
    )
    assert ui_confirm.status_code == 200

    prompt_res = await invoke(MARKETING, 'task_prompt', draft_id=draft_id)
    assert 'qianniu-marketing' in prompt_res['prompt']
    executing = await invoke(MARKETING, 'mark_execution', draft_id=draft_id)
    assert executing['draft']['task_id'] == 'acme-task'

    # Second task in the same store cannot hijack results
    monkeypatch.setitem(mcp_server._config, 'task_id', 'acme-task-2')
    assert 'error' in await invoke(
        MARKETING,
        'record_results',
        draft_id=draft_id,
        options={'results': [{'item_id': '100000000001', 'ok': True}]},
    )

    monkeypatch.setitem(mcp_server._config, 'task_id', 'acme-task')
    done = await invoke(
        MARKETING,
        'record_results',
        draft_id=draft_id,
        options={
            'results': [
                {'item_id': '100000000001', 'ok': True, 'message': '已创建'}
            ],
            'finished': True,
        },
    )
    assert done['draft']['status'] == 'completed'
