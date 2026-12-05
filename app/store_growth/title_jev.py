"""Jev 2-round structured title judgment, low-confidence recheck & 3-state gate."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
import json
from typing import Any
from uuid import uuid4

from app.main_3_4.llm_repair import FieldSpec, SchemaSpec
from app.store_growth.errors import StoreGrowthError
from app.store_growth.llm_judge import JudgeCaller, run_structured_judge
from app.store_growth.storage import GrowthStore, now_iso
from app.store_growth.title_prep import (
    TITLE_CDP_ADAPTER_VERIFIED,
    TitleCandidateInput as TitleCandidateInput,
    TitleConfirmRequest,
    TitleEditorSnapshot as TitleEditorSnapshot,
    TitleJudgeRequest,
    TitlePrepareRequest as TitlePrepareRequest,
    TitleWriteGateway,
    UnverifiedTitleGateway as UnverifiedTitleGateway,
    build_jev_request_payload,
    export_title_plan as export_title_plan,
    load_title_validator,
    prepare_title_batch as prepare_title_batch,
)

_NAMESPACE = 'title_plans'
_CONFIDENCE_THRESHOLD = 0.5


def _round_schema(option_keys: Sequence[str], *, is_recheck: bool) -> SchemaSpec:
    keys = tuple(option_keys)
    fields = [
        FieldSpec('newTitle', 'str', required=True, enum=keys),
        FieldSpec(
            'newTitle_confidence',
            'number',
            required=True,
            min_value=0.0,
            max_value=1.0,
        ),
        FieldSpec('execute', 'str', required=True, enum=('执行', '维持')),
        FieldSpec(
            'execute_confidence',
            'number',
            required=True,
            min_value=0.0,
            max_value=1.0,
        ),
        FieldSpec('reason', 'str', required=True, non_empty=True),
        FieldSpec('runner_up', 'str', required=False, nullable=True, enum=keys),
        FieldSpec('tradeoff_points', 'str', required=False, nullable=True),
    ]
    if is_recheck:
        fields.append(
            FieldSpec('tradeoff_summary', 'str', required=True, non_empty=True)
        )
    return SchemaSpec(
        root_type='object',
        fields=tuple(fields),
        allow_additional_fields=True,
        description='Jev 两轮结构化标题决策输出',
    )


def _format_round1_prompt(
    payload: dict[str, Any], options: list[dict[str, Any]]
) -> str:
    opt_lines = '\n'.join(
        f'- {o["key"]}: {o["title"]} | bytes={o["byte_len"]}/60 | ok={o["ok"]} '
        f'| mobile={o["mobile_preview"]} | warnings={o["warnings"]}'
        for o in options
    )
    return (
        '你是淘宝/千牛商品标题优化的 Jev 结构化决策器（第 1 轮评审）。\n'
        '请基于以下商品现状、搜索现实与候选校验结果，严格输出 1 个 JSON 对象（不要 Markdown 围栏或额外说明）。\n'
        '字段要求：\n'
        '- newTitle: 候选代号之一\n'
        '- newTitle_confidence: 0~1 置信度小数\n'
        '- execute: "执行" 或 "维持"\n'
        '- execute_confidence: 0~1 置信度小数\n'
        '- runner_up: 第二名候选代号（可选）\n'
        '- tradeoff_points: 前两名候选的主要取舍点\n'
        '- reason: 判定依据\n\n'
        f'【结构化请求】\n{json.dumps(payload, ensure_ascii=False, indent=2)}\n\n'
        f'【script 机检校验明细】\n{opt_lines}'
    )


def _pick_top2(
    round1: dict[str, Any], options: list[dict[str, Any]]
) -> tuple[dict[str, Any], dict[str, Any]]:
    by_key = {o['key']: o for o in options}
    first_key = str(round1.get('newTitle') or 'A')
    first = by_key.get(first_key, options[0])
    runner_key = str(round1.get('runner_up') or '').strip()
    if runner_key in by_key and runner_key != first['key']:
        second = by_key[runner_key]
    elif first['key'] != 'A':
        second = by_key['A']
    else:
        second = next((o for o in options if o['key'] != first['key']), first)
    return first, second


def _format_recheck_prompt(
    payload: dict[str, Any],
    round1: dict[str, Any],
    top1: dict[str, Any],
    top2: dict[str, Any],
) -> str:
    return (
        '你是淘宝/千牛商品标题优化的 Jev 结构化决策器（第 2 轮低置信定向复判）。\n'
        '首轮投票存在置信度 < 0.5 的选项，现在聚焦前两名候选的取舍点进行复判，'
        '必须避免把已经满字节且结构健康的标题改坏。\n'
        '严格输出 1 个 JSON 对象，包含：newTitle, newTitle_confidence, execute, '
        'execute_confidence, tradeoff_summary, reason。\n\n'
        f'【首轮投票与取舍点】\n{json.dumps(round1, ensure_ascii=False, indent=2)}\n\n'
        f'【前两名候选对照】\n'
        f'1) {top1["key"]}: {top1["title"]} (bytes={top1["byte_len"]}/60, ok={top1["ok"]}, '
        f'core_in_mobile={top1["core_in_mobile"]}, warnings={top1["warnings"]})\n'
        f'2) {top2["key"]}: {top2["title"]} (bytes={top2["byte_len"]}/60, ok={top2["ok"]}, '
        f'core_in_mobile={top2["core_in_mobile"]}, warnings={top2["warnings"]})\n\n'
        f'【商品上下文】\n{json.dumps(payload["state"], ensure_ascii=False, indent=2)}'
    )


async def evaluate_item_two_round(
    entry: dict[str, Any],
    *,
    index: int,
    total: int,
    task_label: str,
    caller: JudgeCaller | None = None,
    profile_id: str | None = None,
    model_override: str | None = None,
) -> dict[str, Any]:
    """Run Round 1 + conditional Round 2 low-confidence re-evaluation."""
    options = entry['options']
    option_keys = [o['key'] for o in options]
    by_key = {o['key']: o for o in options}
    payload = build_jev_request_payload(
        entry, index=index, total=total, task_label=task_label
    )

    if len(options) <= 1:
        return {
            'item_id': entry['item']['item_id'],
            'old_title': entry['item']['current_title'],
            'old_bytes': entry['current_bytes'],
            'sales_label': entry['sales_label'],
            'jev_request': payload,
            'round1': None,
            'recheck_triggered': False,
            'recheck_top2': [],
            'round2': None,
            'chosen_key': 'A',
            'chosen_title': entry['item']['current_title'],
            'chosen_bytes': entry['current_bytes'],
            'chosen_warnings': [],
            'execute_vote': '维持',
            'final_title_confidence': 1.0,
            'final_execute_confidence': 1.0,
            'gate': 'hold',
            'gate_reason': '未提供额外候选标题，维持现标题',
            'model_used': 'deterministic',
            'options': options,
            'guide_checks': entry['guide_checks'],
            'notes': entry['notes'],
        }

    r1_data, model_used, _ = await run_structured_judge(
        _format_round1_prompt(payload, options),
        _round_schema(option_keys, is_recheck=False),
        caller=caller,
        profile_id=profile_id,
        model_override=model_override,
    )

    r1_t_conf = float(r1_data['newTitle_confidence'])
    r1_e_conf = float(r1_data['execute_confidence'])
    needs_recheck = (
        r1_t_conf < _CONFIDENCE_THRESHOLD or r1_e_conf < _CONFIDENCE_THRESHOLD
    )

    r2_data: dict[str, Any] | None = None
    top1, top2 = _pick_top2(r1_data, options)
    if needs_recheck:
        r2_data, model_used, _ = await run_structured_judge(
            _format_recheck_prompt(payload, r1_data, top1, top2),
            _round_schema(option_keys, is_recheck=True),
            caller=caller,
            profile_id=profile_id,
            model_override=model_override,
        )

    final = r2_data or r1_data
    chosen_key = str(final['newTitle'])
    chosen_opt = by_key[chosen_key]
    execute_vote = str(final['execute'])
    t_conf = float(final['newTitle_confidence'])
    e_conf = float(final['execute_confidence'])

    gate = 'hold'
    if execute_vote != '执行':
        gate_reason = '评审结论为「维持」，保持现标题不动（满字节优品勿瞎改）'
    elif chosen_key == 'A':
        gate_reason = '终选结果仍为对照组 A（现标题），无需改写'
    elif t_conf < _CONFIDENCE_THRESHOLD or e_conf < _CONFIDENCE_THRESHOLD:
        gate_reason = (
            f'低置信拦截：title_conf={t_conf:.2f}, exec_conf={e_conf:.2f} '
            f'(均须 >= {_CONFIDENCE_THRESHOLD})'
        )
    elif not chosen_opt['ok']:
        gate_reason = (
            '选中候选未通过 60 字节/核心词校验：'
            + '；'.join(chosen_opt['errors'])
        )
    else:
        gate = 'approve_candidate'
        gate_reason = '两轮结构化评审通过且字节校验合格，进入待确认队列'

    return {
        'item_id': entry['item']['item_id'],
        'old_title': entry['item']['current_title'],
        'old_bytes': entry['current_bytes'],
        'sales_label': entry['sales_label'],
        'total_sales': entry['item'].get('total_sales'),
        'sales_30d': entry['item'].get('sales_30d'),
        'guide_title': entry['item'].get('guide_title') or '',
        'jev_request': payload,
        'round1': r1_data,
        'recheck_triggered': needs_recheck,
        'recheck_top2': [top1['key'], top2['key']] if needs_recheck else [],
        'round2': r2_data,
        'chosen_key': chosen_key,
        'chosen_title': chosen_opt['title'],
        'chosen_bytes': chosen_opt['byte_len'],
        'chosen_warnings': chosen_opt['warnings'],
        'execute_vote': execute_vote,
        'final_title_confidence': t_conf,
        'final_execute_confidence': e_conf,
        'gate': gate,
        'gate_reason': gate_reason,
        'model_used': model_used,
        'options': options,
        'guide_checks': entry['guide_checks'],
        'notes': entry['notes'],
    }


async def run_title_jev_batch(
    store_id: str,
    owner_id: str,
    req: TitleJudgeRequest,
    growth_store: GrowthStore,
    *,
    caller: JudgeCaller | None = None,
) -> dict[str, Any]:
    """Run two-round Jev decisions on a prioritized batch and persist a plan."""
    prepared = await asyncio.to_thread(prepare_title_batch, req)
    queue = prepared['queue']
    total = len(queue)
    decisions: list[dict[str, Any]] = []
    for idx, entry in enumerate(queue, start=1):
        decisions.append(
            await evaluate_item_two_round(
                entry,
                index=idx,
                total=total,
                task_label=req.task_label,
                caller=caller,
                profile_id=req.profile_id,
                model_override=req.model_override,
            )
        )

    approved = [d for d in decisions if d['gate'] == 'approve_candidate']
    now = datetime.now(UTC)
    plan = {
        'id': str(uuid4()),
        'store_id': store_id,
        'owner_id': owner_id,
        'state': 'preview',
        'created_at': now.isoformat(),
        'updated_at': now.isoformat(),
        'expires_at': (now + timedelta(minutes=15)).isoformat(),
        'confirmation': f'确认标题计划 {len(approved)} 件',
        'approved_count': len(approved),
        'hold_count': len(decisions) - len(approved),
        'skipped': prepared['skipped'],
        'sales_leaders': prepared['sales_leaders'],
        'decisions': decisions,
        'execution_rows': [],
        'cdp_adapter_verified': TITLE_CDP_ADAPTER_VERIFIED,
        'warnings': [
            '仅将两轮置信度均 >= 0.5 且「执行」胜出的商品列入待改标题清单；',
            '千牛 v2 编辑页直写适配器尚未在真实店铺核实，默认导出台账/Excel 差异包，不盲目写线上。',
        ],
    }
    await asyncio.to_thread(
        growth_store.save, _NAMESPACE, plan, owner_id=owner_id
    )
    return public_title_plan(plan)


def public_title_plan(plan: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in plan.items() if k != 'owner_id'}


async def get_title_plan(
    store_id: str, owner_id: str, plan_id: str, growth_store: GrowthStore
) -> dict[str, Any]:
    plan = await asyncio.to_thread(
        growth_store.get, _NAMESPACE, store_id, plan_id, owner_id=owner_id
    )
    if plan is None:
        raise StoreGrowthError(
            'plan_not_found', '找不到此店铺的标题评审计划', status_code=404
        )
    return plan


async def confirm_title_plan(
    store_id: str,
    owner_id: str,
    plan_id: str,
    body: TitleConfirmRequest,
    growth_store: GrowthStore,
) -> dict[str, Any]:
    plan = await get_title_plan(store_id, owner_id, plan_id, growth_store)
    if plan['state'] != 'preview':
        return public_title_plan(plan)
    if not body.confirmed or body.confirmation != plan['confirmation']:
        raise StoreGrowthError(
            'confirmation_required', '请核对两轮评审结果并输入准确的确认文字'
        )
    if datetime.now(UTC) >= datetime.fromisoformat(plan['expires_at']):
        raise StoreGrowthError('preview_expired', '标题预览已过期，请重新生成')
    if int(plan.get('approved_count') or 0) == 0:
        raise StoreGrowthError(
            'no_approved_titles', '本次全部商品被闸门拦截维持，无可确认的标题修改'
        )
    plan['state'] = 'confirmed'
    plan['confirmed_at'] = now_iso()
    plan['updated_at'] = plan['confirmed_at']
    await asyncio.to_thread(
        growth_store.save, _NAMESPACE, plan, owner_id=owner_id
    )
    return public_title_plan(plan)


async def execute_title_plan(
    store_id: str,
    owner_id: str,
    plan_id: str,
    gateway: TitleWriteGateway,
    growth_store: GrowthStore,
) -> dict[str, Any]:
    """Run PRE/FILL/POST 3-state execution through a verified gateway."""
    plan = await get_title_plan(store_id, owner_id, plan_id, growth_store)
    if plan['state'] in ('completed', 'needs_review', 'manual_export_ready'):
        return public_title_plan(plan)
    if plan['state'] != 'confirmed':
        raise StoreGrowthError(
            'confirmation_required', '请先完成人工确认后再执行标题修改'
        )
    if not getattr(gateway, 'supports_write', False):
        plan['state'] = 'manual_export_ready'
        plan['updated_at'] = now_iso()
        await asyncio.to_thread(
            growth_store.save, _NAMESPACE, plan, owner_id=owner_id
        )
        raise StoreGrowthError(
            'adapter_unverified',
            '千牛 v2 编辑页标题写入控件尚未在真实店铺核实，已改为导出可用草稿/台账及 Excel 修改清单；'
            '请通过「Excel 批量修改」或人工在千牛页面核对后提交，再点击回读验证。',
            status_code=409,
        )

    claimed = await asyncio.to_thread(
        growth_store.claim,
        _NAMESPACE,
        plan,
        expected_states=('confirmed',),
        target_state='executing',
        owner_id=owner_id,
    )
    if not claimed:
        return public_title_plan(
            await get_title_plan(store_id, owner_id, plan_id, growth_store)
        )

    tv = await asyncio.to_thread(load_title_validator)
    approved = [
        d for d in plan.get('decisions', []) if d['gate'] == 'approve_candidate'
    ]
    rows: list[dict[str, Any]] = []
    consecutive_failures = 0

    for item in approved:
        item_id = item['item_id']
        expected_old = item['old_title']
        new_title = item['chosen_title']
        if consecutive_failures >= 2:
            rows.append({
                'item_id': item_id,
                'status': 'skipped_circuit_breaker',
                'message': '连续 2 件失败，按 SOP 止损规则跳过其余商品',
            })
            continue
        try:
            pre = await gateway.read_editor(item_id)
            if pre is None or pre.title != expected_old:
                rows.append({
                    'item_id': item_id,
                    'status': 'pre_mismatch',
                    'observed_before': pre.title if pre else None,
                    'message': 'PRE 状态闸拦截：编辑页当前标题与预期旧标题不一致，已 SKIP',
                })
                continue
            if tv.taobao_byte_len(new_title) > tv.MAX_TITLE_BYTES:
                rows.append({
                    'item_id': item_id,
                    'status': 'fill_blocked',
                    'message': 'FILL 状态闸拦截：新标题超过 60 字节',
                })
                continue

            submit_res = await gateway.write_and_submit(
                item_id,
                expected_old_title=expected_old,
                new_title=new_title,
                new_guide_title=item.get('guide_title', ''),
            )
            post = await gateway.read_editor(item_id)
            success_ok = (
                'success.htm' in submit_res.success_url
                and f'primaryId={item_id}' in submit_res.success_url
                and submit_res.form_errors == 0
            )
            readback_ok = post is not None and post.title == new_title
            if success_ok and readback_ok:
                consecutive_failures = 0
                rows.append({
                    'item_id': item_id,
                    'status': 'verified',
                    'observed_after': post.title,
                    'message': 'PRE/FILL/POST 三态闸通过，重载回读一致',
                })
            else:
                consecutive_failures += 1
                rows.append({
                    'item_id': item_id,
                    'status': 'unverified',
                    'observed_after': post.title if post else None,
                    'message': 'POST 回读未确认与目标标题一致，请人工核对',
                })
        except StoreGrowthError as exc:
            consecutive_failures += 1
            rows.append({
                'item_id': item_id,
                'status': exc.code,
                'message': exc.message,
            })
        except Exception as exc:
            consecutive_failures += 1
            rows.append({
                'item_id': item_id,
                'status': 'unverified',
                'message': f'执行异常，请只读核对：{type(exc).__name__}',
            })

    plan['execution_rows'] = rows
    plan['state'] = (
        'completed'
        if rows and all(r['status'] == 'verified' for r in rows)
        else 'needs_review'
    )
    plan['updated_at'] = now_iso()
    await asyncio.to_thread(
        growth_store.save, _NAMESPACE, plan, owner_id=owner_id
    )
    return public_title_plan(plan)


async def readback_title_plan(
    store_id: str,
    owner_id: str,
    plan_id: str,
    gateway: TitleWriteGateway,
    growth_store: GrowthStore,
) -> dict[str, Any]:
    """Read back live store titles for approved items without writing."""
    plan = await get_title_plan(store_id, owner_id, plan_id, growth_store)
    approved = [
        d for d in plan.get('decisions', []) if d['gate'] == 'approve_candidate'
    ]
    rows: list[dict[str, Any]] = []
    for item in approved:
        snap = await gateway.read_editor(item['item_id'])
        matched = snap is not None and snap.title == item['chosen_title']
        rows.append({
            'item_id': item['item_id'],
            'expected_title': item['chosen_title'],
            'observed_title': snap.title if snap else None,
            'status': 'verified' if matched else 'unverified',
            'message': '回读一致' if matched else '当前页面标题与目标不一致或未读取到',
        })
    plan['execution_rows'] = rows
    if rows and all(r['status'] == 'verified' for r in rows):
        plan['state'] = 'completed'
    plan['updated_at'] = now_iso()
    await asyncio.to_thread(
        growth_store.save, _NAMESPACE, plan, owner_id=owner_id
    )
    return public_title_plan(plan)
