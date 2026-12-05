"""Offline tests for Jev 2-round title optimization, sales ranking & 3-state gate."""

from __future__ import annotations

import json

import httpx
import pytest

from app.store_growth.errors import StoreGrowthError
from app.store_growth.llm_judge import build_profile_caller
from app.store_growth.storage import GrowthStore
from app.store_growth.title_jev import (
    TitleCandidateInput,
    TitleConfirmRequest,
    TitleEditorSnapshot,
    TitleJudgeRequest,
    TitlePrepareRequest,
    UnverifiedTitleGateway,
    confirm_title_plan,
    execute_title_plan,
    export_title_plan,
    prepare_title_batch,
    readback_title_plan,
    run_title_jev_batch,
)

pytestmark = pytest.mark.unit


class FakeTitleGateway:
    supports_write = True

    def __init__(self, editors: dict[str, str]):
        self.editors = dict(editors)
        self.writes: list[tuple[str, str]] = []
        self.fail_on: set[str] = set()

    async def read_editor(self, item_id: str) -> TitleEditorSnapshot | None:
        title = self.editors.get(item_id)
        if title is None:
            return None
        return TitleEditorSnapshot(item_id=item_id, title=title)

    async def write_and_submit(
        self,
        item_id: str,
        *,
        expected_old_title: str,
        new_title: str,
        new_guide_title: str = '',
    ) -> TitleEditorSnapshot:
        del expected_old_title, new_guide_title
        if item_id in self.fail_on:
            raise StoreGrowthError('network_error', '模拟提交异常')
        self.writes.append((item_id, new_title))
        self.editors[item_id] = new_title
        return TitleEditorSnapshot(
            item_id=item_id,
            title=new_title,
            form_errors=0,
            success_url=f'https://item.upload.taobao.com/sell/v2/success.htm?primaryId={item_id}&isEdit=true',
            has_success_text=True,
        )


def test_prepare_filters_non_physical_dedups_ranks_and_flags_unverified_facts():
    req = TitlePrepareRequest(
        recently_optimized_ids=['100000000003'],
        items=[
            TitleCandidateInput(
                item_id='100000000001',
                current_title='运费补差专拍链接请勿拍',
                total_sales=999,
            ),
            TitleCandidateInput(
                item_id='100000000003',
                current_title='四氟密封垫圈反应釜实验室耗材',
                total_sales=800,
            ),
            TitleCandidateInput(
                item_id='100000000002',
                current_title='冷凝器卡箍实验室配件',
                total_sales=150,
                sales_30d=40,
                attributes='材质=不锈钢',
                core_keyword='冷凝器卡箍',
                candidate_titles=[
                    '冷凝器卡箍304不锈钢管夹玻璃反应釜旋蒸仪实验室快装紧固配件',
                    '冷凝器卡箍' * 10,
                ],
            ),
            TitleCandidateInput(
                item_id='100000000004',
                current_title='旋转蒸发仪实验室装置',
                total_sales=300,
                sales_30d=25,
                core_keyword='旋转蒸发仪',
                candidate_titles=[
                    '旋转蒸发仪电动升降MODEL-2000高硼硅玻璃实验室减压蒸馏浓缩'
                ],
            ),
        ],
    )
    prepared = prepare_title_batch(req)
    assert [s['item_id'] for s in prepared['skipped']] == [
        '100000000001',
        '100000000003',
    ]
    assert [e['item']['item_id'] for e in prepared['queue']] == [
        '100000000004',
        '100000000002',
    ]
    assert prepared['sales_leaders'] == {
        'total_sales_top': '100000000004',
        'sales_30d_top': '100000000002',
    }
    item2 = prepared['queue'][1]
    assert item2['options'][1]['ok'] is True
    assert any('304不锈钢' in w for w in item2['options'][1]['warnings'])
    assert item2['options'][2]['ok'] is False


async def test_two_round_jev_triggers_recheck_below_half_and_blocks_hold(tmp_path):
    store = GrowthStore(tmp_path / 'growth.sqlite3')
    prompts_seen: list[str] = []

    async def fake_caller(prompt: str) -> str:
        prompts_seen.append(prompt)
        if '100000000001' in prompt and '第 1 轮' in prompt:
            return json.dumps({
                'newTitle': 'B',
                'newTitle_confidence': 0.42,
                'execute': '执行',
                'execute_confidence': 0.80,
                'runner_up': 'A',
                'tradeoff_points': 'B 字节更满但需确认材质词',
                'reason': '首轮置信不足需对照 A/B 取舍',
            })
        if '100000000001' in prompt and '第 2 轮' in prompt:
            return json.dumps({
                'newTitle': 'B',
                'newTitle_confidence': 0.88,
                'execute': '执行',
                'execute_confidence': 0.85,
                'tradeoff_summary': '已核实属性与 B 一致，字节提升显著',
                'reason': '复判通过执行 B',
            })
        if '100000000002' in prompt and '第 1 轮' in prompt:
            return json.dumps({
                'newTitle': 'A',
                'newTitle_confidence': 0.96,
                'execute': '维持',
                'execute_confidence': 0.94,
                'runner_up': 'B',
                'tradeoff_points': '原标题已满字节且核心词前置',
                'reason': '满字节优品勿瞎改',
            })
        return json.dumps({
            'newTitle': 'B',
            'newTitle_confidence': 0.35,
            'execute': '维持',
            'execute_confidence': 0.40,
            'tradeoff_summary': '复判仍低置信，拦截维持',
            'reason': '收益不明确',
        })

    req = TitleJudgeRequest(
        items=[
            TitleCandidateInput(
                item_id='100000000001',
                current_title='冷凝器卡箍实验室配件',
                total_sales=200,
                sales_30d=20,
                attributes='材质=不锈钢, 适用=玻璃反应釜',
                core_keyword='冷凝器卡箍',
                candidate_titles=[
                    '冷凝器卡箍不锈钢管夹玻璃反应釜旋蒸仪实验室快装紧固配件'
                ],
            ),
            TitleCandidateInput(
                item_id='100000000002',
                current_title='小型旋转蒸发仪电动升降MODEL-2000/3000实验室减压蒸馏浓缩',
                total_sales=100,
                core_keyword='旋转蒸发仪',
                candidate_titles=['旋转蒸发仪电动升降款实验室减压蒸馏装置主机'],
            ),
        ]
    )
    plan = await run_title_jev_batch(
        'acme', 'operator', req, store, caller=fake_caller
    )
    assert len(prompts_seen) == 3
    by_id = {d['item_id']: d for d in plan['decisions']}
    assert by_id['100000000001']['recheck_triggered'] is True
    assert by_id['100000000001']['recheck_top2'] == ['B', 'A']
    assert by_id['100000000001']['gate'] == 'approve_candidate'
    assert by_id['100000000002']['recheck_triggered'] is False
    assert by_id['100000000002']['gate'] == 'hold'
    assert plan['approved_count'] == 1
    assert plan['hold_count'] == 1

    exported = export_title_plan(plan)
    assert exported['approved_count'] == 1
    assert '100000000001' in exported['ledger_md']
    assert exported['excel_edits'] == [
        {
            'item_id': '100000000001',
            'fields': {
                '商品标题': '冷凝器卡箍不锈钢管夹玻璃反应釜旋蒸仪实验室快装紧固配件'
            },
        }
    ]


async def test_title_confirm_unverified_and_verified_three_state_execution(
    tmp_path,
):
    store = GrowthStore(tmp_path / 'growth.sqlite3')

    async def always_approve(_prompt: str) -> str:
        return json.dumps({
            'newTitle': 'B',
            'newTitle_confidence': 0.9,
            'execute': '执行',
            'execute_confidence': 0.9,
            'reason': '字节从 20B 提升到 56B',
        })

    req = TitleJudgeRequest(
        items=[
            TitleCandidateInput(
                item_id='100000000001',
                current_title='冷凝器卡箍',
                core_keyword='冷凝器卡箍',
                candidate_titles=[
                    '冷凝器卡箍不锈钢管夹玻璃反应釜旋蒸仪实验室快装紧固配件'
                ],
            ),
            TitleCandidateInput(
                item_id='100000000002',
                current_title='四氟密封垫',
                core_keyword='四氟密封垫',
                candidate_titles=[
                    '四氟密封垫圈玻璃反应釜釜口冷凝器法兰口密封实验室耐腐蚀耗材'
                ],
            ),
        ]
    )
    plan = await run_title_jev_batch(
        'acme', 'operator', req, store, caller=always_approve
    )
    with pytest.raises(StoreGrowthError, match='confirmation_required'):
        await confirm_title_plan(
            'acme',
            'operator',
            plan['id'],
            TitleConfirmRequest(confirmed=True, confirmation='wrong'),
            store,
        )
    confirmed = await confirm_title_plan(
        'acme',
        'operator',
        plan['id'],
        TitleConfirmRequest(confirmed=True, confirmation=plan['confirmation']),
        store,
    )
    assert confirmed['state'] == 'confirmed'

    # Unverified default gateway stops honestly instead of faking submission.
    with pytest.raises(StoreGrowthError, match='adapter_unverified'):
        await execute_title_plan(
            'acme',
            'operator',
            plan['id'],
            UnverifiedTitleGateway(object()),
            store,
        )

    # Re-confirm a fresh plan and run verified PRE/FILL/POST gateway.
    plan2 = await run_title_jev_batch(
        'acme', 'operator', req, store, caller=always_approve
    )
    await confirm_title_plan(
        'acme',
        'operator',
        plan2['id'],
        TitleConfirmRequest(confirmed=True, confirmation=plan2['confirmation']),
        store,
    )
    gw = FakeTitleGateway({
        '100000000001': '冷凝器卡箍',
        '100000000002': '他人已提前改过的标题',
    })
    done = await execute_title_plan('acme', 'operator', plan2['id'], gw, store)
    by_id = {r['item_id']: r for r in done['execution_rows']}
    assert by_id['100000000001']['status'] == 'verified'
    assert by_id['100000000002']['status'] == 'pre_mismatch'
    assert len(gw.writes) == 1

    # Readback works independently.
    rb = await readback_title_plan('acme', 'operator', plan2['id'], gw, store)
    assert rb['execution_rows'][0]['status'] == 'verified'


async def test_llm_judge_fails_closed_when_unconfigured_and_parses_mock_http(
    monkeypatch,
):
    from app.ai import direct_tools  # noqa: PLC0415

    monkeypatch.setattr(
        direct_tools,
        'api_settings',
        lambda *_args, **_kwargs: (_ for _ in ()).throw(ValueError('no config')),
    )
    with pytest.raises(StoreGrowthError, match='ai_unconfigured'):
        build_profile_caller(profile_id='missing')

    monkeypatch.setattr(
        direct_tools,
        'api_settings',
        lambda *_args, **_kwargs: (
            'openai',
            direct_tools.Endpoint(
                url='http://127.0.0.1:9999/v1/chat/completions',
                model='test-model',
                headers={'Authorization': 'Bearer test-key'},
            ),
            None,
            10.0,
        ),
    )
    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            json={
                'choices': [
                    {
                        'message': {
                            'content': json.dumps({'ok': True, 'choice': 'A'})
                        }
                    }
                ]
            },
        )
    )
    async with httpx.AsyncClient(transport=transport) as client:
        caller, label = build_profile_caller(profile_id='demo', client=client)
        assert label == 'demo:test-model'
        reply = await caller('hello')
        assert json.loads(reply) == {'ok': True, 'choice': 'A'}
