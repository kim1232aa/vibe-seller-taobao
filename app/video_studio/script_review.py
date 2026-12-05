"""Optional model review and llm_repair orchestration for 9-point checks."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
import json
from typing import Any

import httpx

from app import vision, vision_magpie
from app.main_3_4.llm_repair import (
    FieldSpec,
    SchemaSpec,
    parse_timestamp_seconds,
    repair_output,
    run_with_repair,
)
from app.video_studio import VideoStudioError, storage
from app.video_studio.schemas import StoryboardShot, VideoProjectOut
from app.video_studio.script_checks import (
    STAGE2_CHECK_LABELS,
    AsyncModelFn,
    NineCheckItem,
    NineCheckReport,
    ScriptChecksRequest,
    evaluate_script_nine_checks,
    nine_checks_to_validation_issues,
)
from app.video_studio.script_schemas import (
    build_taobao_storyboard_schema,
    repair_attempt_to_out,
    resolve_repair_max_rounds,
)

_REVIEW_TIMEOUT_S = 90.0
ResolveGatewayFn = Callable[[str | None], tuple[str, str, list[str], str]]


def build_subjective_review_schema() -> SchemaSpec:
    """SchemaSpec for optional LLM review of subjective script checks."""
    verdict = SchemaSpec(
        root_type='object',
        allow_additional_fields=False,
        fields=(
            FieldSpec('passed', 'bool', required=True),
            FieldSpec(
                'reason', 'str', required=True, non_empty=True, max_length=300
            ),
        ),
    )
    return SchemaSpec(
        description='可选脚本主观双项复核结果 Schema',
        root_type='object',
        allow_additional_fields=False,
        fields=(
            FieldSpec(
                'naturalSpokenStyle',
                'dict',
                required=True,
                nested_schema=verdict,
            ),
            FieldSpec(
                'visualCompatibility',
                'dict',
                required=True,
                nested_schema=verdict,
            ),
        ),
    )


def build_subjective_review_prompt(
    source: Any,
    *,
    product_name: str = '',
    selling_points: Sequence[str] = (),
) -> str:
    """Build focused review prompt for naturalSpokenStyle & visualCompatibility."""
    if isinstance(source, VideoProjectOut):
        raw = source.script.model_dump(mode='json')
        has_spoken = source.has_spoken_line and source.prompt_mode != 'stage4_unified'
    elif isinstance(source, Mapping):
        raw = dict(source)
        mode = str(raw.get('prompt_mode') or 'taobao_storyboard')
        has_spoken = bool(raw.get('has_spoken_line', mode != 'stage4_unified'))
    else:
        raw = {}
        has_spoken = True

    shots_json = json.dumps(
        [
            {
                'shot_id': str(sh.get('shot_id') or f'S{idx}'),
                'duration_sec': sh.get('duration_sec'),
                'camera_move': sh.get('camera_move', ''),
                'visual_prompt': sh.get('visual_prompt', ''),
                'spoken_line': sh.get('spoken_line', ''),
            }
            for idx, sh in enumerate(raw.get('shots') or (), start=1)
            if isinstance(sh, Mapping)
        ],
        ensure_ascii=False,
    )
    voiceover = str(raw.get('voiceover_script') or '').strip()
    return (
        '请作为淘宝短视频审片专家，对以下脚本仅评估两项主观指标并给出简明中文原因：\n'
        '1. naturalSpokenStyle（真人口播风格）：台词是否像真人自然口播而非生硬 AI 套话或说明书（无口播模式且台词全空时判 true）。\n'
        '2. visualCompatibility（符合当前画面）：画面描述与对应口播、镜头运动及目标商品是否自然协调。\n'
        f'目标商品：{product_name or "未指定"}；核心卖点：{"、".join(selling_points) or "无"}\n'
        f'口播模式：{"有口播" if has_spoken else "纯动作无口播"}\n'
        f'全片口播总稿：{voiceover or "无"}\n分镜列表：{shots_json}\n'
        '只返回 1 个 JSON 对象：'
        '{"naturalSpokenStyle": {"passed": true, "reason": "中文原因"}, '
        '"visualCompatibility": {"passed": true, "reason": "中文原因"}}'
    )


async def evaluate_script_nine_checks_async(
    source: Any,
    *,
    enable_model_review: bool = False,
    model_fn: AsyncModelFn | None = None,
    valid_asset_ids: Sequence[str] = (),
    has_spoken_line: bool | None = None,
    product_name: str = '',
    selling_points: Sequence[str] = (),
    pain_points: Sequence[str] = (),
    extra_instructions: str = '',
    expected_shot_count: int | None = None,
    source_shots: Sequence[Mapping[str, Any]] = (),
) -> NineCheckReport:
    """Evaluate 9 checks, optionally refining subjective checks via model_fn."""
    base = evaluate_script_nine_checks(
        source,
        valid_asset_ids=valid_asset_ids,
        has_spoken_line=has_spoken_line,
        product_name=product_name,
        selling_points=selling_points,
        pain_points=pain_points,
        extra_instructions=extra_instructions,
        expected_shot_count=expected_shot_count,
        source_shots=source_shots,
    )
    if not enable_model_review or model_fn is None:
        return base
    if isinstance(source, VideoProjectOut):
        product_name = product_name or source.product_name or source.title
        selling_points = tuple(selling_points or source.selling_points)

    prompt = build_subjective_review_prompt(
        source, product_name=product_name, selling_points=selling_points
    )
    outcome = await run_with_repair(
        prompt, build_subjective_review_schema(), model_fn, max_rounds=2
    )
    if not outcome.ok or not isinstance(outcome.data, dict):
        return NineCheckReport(
            ok=base.ok,
            checks=base.checks,
            items=base.items,
            passed_count=base.passed_count,
            total_count=base.total_count,
            model_review_used=False,
            model_review_error=(
                outcome.error_summary or '模型主观复核失败，已保留启发式结果'
            ),
            summary=base.summary,
        )

    merged: list[NineCheckItem] = []
    for item in base.items:
        if item.key in ('naturalSpokenStyle', 'visualCompatibility'):
            rev = outcome.data[item.key]
            passed = item.passed and bool(rev['passed'])
            reason = (
                f'{item.reason}；模型复核：{rev["reason"]}'
                if not item.passed
                else str(rev['reason']).strip()
            )
            merged.append(
                NineCheckItem(
                    key=item.key,
                    label=STAGE2_CHECK_LABELS[item.key],
                    passed=passed,
                    reason=reason,
                    source='model' if item.passed else 'heuristic',
                    path=item.path,
                    rule=item.rule,
                )
            )
        else:
            merged.append(item)

    checks = {it.key: it.passed for it in merged}
    passed = sum(1 for it in merged if it.passed)
    total = len(merged)
    failed = [it.label for it in merged if not it.passed]
    summary = (
        '九项自检全部通过（含模型主观复核）'
        if passed == total
        else f'九项自检通过 {passed}/{total} 项，未通过：{"、".join(failed)}'
    )
    return NineCheckReport(
        ok=passed == total,
        checks=checks,
        items=tuple(merged),
        passed_count=passed,
        total_count=total,
        model_review_used=True,
        summary=summary,
    )


def extract_gateway_text(payload: Mapping[str, Any]) -> str:
    """Extract assistant reply text from OpenAI-compatible gateway response."""
    choices = payload.get('choices')
    if not isinstance(choices, Sequence) or not choices:
        return ''
    first = choices[0]
    if not isinstance(first, Mapping):
        return ''
    msg = first.get('message')
    if not isinstance(msg, Mapping):
        return ''
    content = msg.get('content')
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, Sequence) and not isinstance(content, str | bytes):
        return '\n'.join(
            str(p.get('text') or '') for p in content if isinstance(p, Mapping)
        ).strip()
    return ''


async def invoke_gateway_text(
    *,
    base_url: str,
    keys: Sequence[str],
    gateway_model: str,
    prompt_str: str,
    client: Any = None,
) -> str:
    """Invoke text-only chat completion with key health failover."""
    url = f'{base_url.rstrip("/")}/v1/chat/completions'

    async def _send_with_key(active_client: Any, key: str | None) -> Any:
        headers = {'User-Agent': vision.MAGPIE_USER_AGENT}
        if key:
            headers['Authorization'] = f'Bearer {key}'
        body = {
            'model': gateway_model,
            'messages': [{'role': 'user', 'content': prompt_str}],
        }
        return await asyncio.wait_for(
            active_client.post(url, headers=headers, json=body),
            timeout=_REVIEW_TIMEOUT_S,
        )

    async def _run(active_client: Any) -> str:
        try:
            resp = await vision_magpie.run_http_with_gateway_keys(
                keys=list(keys),
                base_url=base_url,
                send_once=lambda k: _send_with_key(active_client, k),
                is_success=lambda r: getattr(r, 'status_code', 0) == 200,
            )
        except vision_magpie.AllGatewayKeysInCooldown as exc:
            raise VideoStudioError(
                'ALL_KEYS_IN_COOLDOWN',
                '当前网关所有 API Key 均处于 24 小时冷却中，请更换凭据或等待冷却解除',
                status_code=429,
            ) from exc
        except (httpx.HTTPError, TimeoutError) as exc:
            raise VideoStudioError(
                'GATEWAY_REQUEST_FAILED',
                f'调用自检复核/修复网关失败：{type(exc).__name__}',
                status_code=502,
            ) from exc
        if resp.status_code != 200:
            raise VideoStudioError(
                'GATEWAY_HTTP_ERROR',
                f'网关返回错误状态 HTTP {resp.status_code}',
                status_code=502,
            )
        try:
            data = resp.json()
        except ValueError as exc:
            raise VideoStudioError(
                'INVALID_MODEL_OUTPUT', '网关返回非 JSON 响应', status_code=502
            ) from exc
        return extract_gateway_text(data)

    if client is not None:
        return await _run(client)
    async with httpx.AsyncClient(
        timeout=_REVIEW_TIMEOUT_S,
        trust_env=not vision.magpie_is_loopback(base_url),
    ) as own_client:
        return await _run(own_client)


def _normalize_seed_shots(shots: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    cursor = 0.0
    for idx, raw in enumerate(shots, start=1):
        dur = float(raw.get('duration_sec') or 3.0)
        start_val = raw.get('start_sec')
        end_val = raw.get('end_sec')
        if start_val is None or end_val is None:
            start_num = round(cursor, 3)
            end_num = round(cursor + max(0.5, dur), 3)
        else:
            start_num = round(parse_timestamp_seconds(start_val), 3)
            end_num = round(parse_timestamp_seconds(end_val), 3)
        cursor = end_num
        normalized.append({
            'shot_id': str(raw.get('shot_id') or f'S{idx}').strip(),
            'shot_index': int(raw.get('shot_index') or idx),
            'start_sec': start_num,
            'end_sec': end_num,
            'duration_sec': round(dur, 3),
            'camera_move': str(raw.get('camera_move') or '固定机位').strip(),
            'visual_prompt': str(raw.get('visual_prompt') or '').strip(),
            'spoken_line': str(raw.get('spoken_line') or '').strip(),
            'subtitle_text': str(raw.get('subtitle_text') or '').strip(),
            'image_asset_id': raw.get('image_asset_id'),
        })
    return normalized


async def run_project_script_checks(
    project: VideoProjectOut,
    req: ScriptChecksRequest,
    *,
    resolve_gateway_bundle: ResolveGatewayFn,
    gateway_client: Any = None,
) -> dict[str, Any]:
    """Run 9-point checks on project script with optional model review & repair."""
    summary = req.summary if req.summary is not None else project.script.summary
    voiceover = (
        req.voiceover_script
        if req.voiceover_script is not None
        else project.script.voiceover_script
    )
    raw_shots = (
        req.shots
        if req.shots is not None
        else [s.model_dump(mode='json') for s in project.script.shots]
    )
    effective_spoken = (
        project.has_spoken_line and project.prompt_mode != 'stage4_unified'
    )
    valid_asset_ids = [a.asset_id for a in project.assets]
    prod_name = project.product_name or project.title
    target_payload: dict[str, Any] = {
        'summary': summary,
        'voiceover_script': voiceover,
        'shots': raw_shots,
        'prompt_mode': project.prompt_mode,
        'has_spoken_line': effective_spoken,
    }

    gateway_bundle: tuple[str, str, list[str], str] | None = None

    async def _call_gateway(prompt_str: str) -> str:
        nonlocal gateway_bundle
        if gateway_bundle is None:
            gateway_bundle = await asyncio.to_thread(
                resolve_gateway_bundle, req.model
            )
        _chosen, base_url, keys, gw_model = gateway_bundle
        return await invoke_gateway_text(
            base_url=base_url,
            keys=keys,
            gateway_model=gw_model,
            prompt_str=prompt_str,
            client=gateway_client,
        )

    if req.enable_model_review:
        gateway_bundle = await asyncio.to_thread(resolve_gateway_bundle, req.model)
        report = await evaluate_script_nine_checks_async(
            target_payload,
            enable_model_review=True,
            model_fn=_call_gateway,
            valid_asset_ids=valid_asset_ids,
            has_spoken_line=effective_spoken,
            product_name=prod_name,
            selling_points=project.selling_points,
            pain_points=project.pain_points,
            expected_shot_count=req.expected_shot_count,
        )
    else:
        report = evaluate_script_nine_checks(
            target_payload,
            valid_asset_ids=valid_asset_ids,
            has_spoken_line=effective_spoken,
            product_name=prod_name,
            selling_points=project.selling_points,
            pain_points=project.pain_points,
            expected_shot_count=req.expected_shot_count,
        )

    if not req.auto_repair or report.ok:
        return {
            'project_id': project.id,
            'report': report.to_dict(),
            'issues': [i.to_dict() for i in nine_checks_to_validation_issues(report)],
            'repaired': False,
            'repair_rounds_used': 0,
            'project': None,
        }

    rounds = resolve_repair_max_rounds(req.repair_max_rounds)
    if rounds == 0:
        rounds = 1
    if gateway_bundle is None:
        gateway_bundle = await asyncio.to_thread(resolve_gateway_bundle, req.model)

    schema = build_taobao_storyboard_schema(
        valid_asset_ids,
        has_spoken_line=effective_spoken,
        product_name=prod_name,
        selling_points=project.selling_points,
        pain_points=project.pain_points,
        expected_shot_count=req.expected_shot_count,
        enable_nine_checks=True,
    )
    seed_payload = {
        'summary': summary,
        'voiceover_script': voiceover,
        'shots': _normalize_seed_shots(raw_shots),
    }
    failed_notes = '; '.join(
        f'{it.label}: {it.reason}' for it in report.items if not it.passed
    )
    extra_inst = (
        f'目标商品：{prod_name}；卖点：{"、".join(project.selling_points) or "无"}；'
        f'可用素材 ID：{valid_asset_ids}；待修复自检项：{failed_notes}'
    )
    outcome = await repair_output(
        json.dumps(seed_payload, ensure_ascii=False),
        schema,
        _call_gateway,
        max_rounds=rounds,
        extra_instruction=extra_inst,
    )
    if not outcome.ok or not isinstance(outcome.data, dict):
        raise VideoStudioError(
            'INVALID_MODEL_OUTPUT',
            f'九项自检局部修复失败（已修复 {outcome.repair_rounds_used}/{rounds} 轮）：{outcome.error_summary}',
            status_code=502,
            detail={
                'report': report.to_dict(),
                'issues': [i.to_dict() for i in outcome.issues],
            },
        )

    repaired_shots: list[StoryboardShot] = []
    for idx, raw_shot in enumerate(outcome.data['shots'], start=1):
        aid = raw_shot.get('image_asset_id')
        if valid_asset_ids and aid not in valid_asset_ids:
            aid = valid_asset_ids[(idx - 1) % len(valid_asset_ids)]
        repaired_shots.append(
            StoryboardShot(
                shot_id=str(raw_shot['shot_id']).strip(),
                shot_index=int(raw_shot['shot_index']),
                start_sec=round(parse_timestamp_seconds(raw_shot['start_sec']), 3),
                end_sec=round(parse_timestamp_seconds(raw_shot['end_sec']), 3),
                duration_sec=round(float(raw_shot['duration_sec']), 3),
                camera_move=str(raw_shot['camera_move']).strip(),
                visual_prompt=str(raw_shot['visual_prompt']).strip(),
                spoken_line=(
                    str(raw_shot['spoken_line']).strip()
                    if effective_spoken
                    else ''
                ),
                subtitle_text=str(raw_shot['subtitle_text']).strip(),
                image_asset_id=aid,
            )
        )

    attempt_outs = [repair_attempt_to_out(a) for a in outcome.attempts]

    def _apply_repair(curr: VideoProjectOut) -> VideoProjectOut:
        next_script = curr.script.model_copy(
            update={
                'summary': str(outcome.data['summary']).strip(),
                'voiceover_script': (
                    str(outcome.data['voiceover_script']).strip()
                    if effective_spoken
                    else ''
                ),
                'shots': repaired_shots,
                'repair_rounds_used': outcome.repair_rounds_used,
                'repair_error_summary': '',
                'repair_attempts': [*curr.script.repair_attempts, *attempt_outs],
                'updated_at': storage.now_iso(),
            }
        )
        next_conf = curr.confirmations.model_copy(
            update={
                'script': curr.confirmations.script.model_copy(
                    update={'confirmed': False, 'confirmed_at': None}
                ),
                'output': curr.confirmations.output.model_copy(
                    update={'confirmed': False, 'confirmed_at': None}
                ),
            }
        )
        return curr.model_copy(
            update={
                'script': next_script,
                'confirmations': next_conf,
                'last_error': None,
            }
        )

    updated = await asyncio.to_thread(
        storage.update_project_sync, project.id, _apply_repair
    )
    final_report = (
        await evaluate_script_nine_checks_async(
            updated,
            enable_model_review=True,
            model_fn=_call_gateway,
            expected_shot_count=req.expected_shot_count,
        )
        if req.enable_model_review
        else evaluate_script_nine_checks(
            updated, expected_shot_count=req.expected_shot_count
        )
    )
    return {
        'project_id': updated.id,
        'report': final_report.to_dict(),
        'issues': [
            i.to_dict() for i in nine_checks_to_validation_issues(final_report)
        ],
        'repaired': True,
        'repair_rounds_used': outcome.repair_rounds_used,
        'project': updated.model_dump(mode='json'),
    }
