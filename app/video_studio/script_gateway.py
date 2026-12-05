"""Fail-closed gateway invocation with health scoring, 24h cooldown & repair."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import httpx

from app import vision, vision_gateways, vision_magpie
from app.main_3_4 import gateway_health
from app.main_3_4.auto_brief import image_data_url
from app.main_3_4.ecommerce_presets import (
    STYLE_PRESETS_MAP,
    apply_style_to_prompt,
    get_preset,
    render_preset,
)
from app.main_3_4.llm_repair import (
    AttemptHook,
    parse_timestamp_seconds,
    run_with_repair,
)
from app.main_3_4.marketing_strategies import (
    Combination,
    lookup_combination,
    recommend_strategies,
)
from app.main_3_4.model_registry import default_review
from app.main_3_4.vision_reviewer import KNOWN_NON_VISION_MODELS
from app.video_studio import VideoStudioError
from app.video_studio.schemas import (
    MuseScriptResult,
    ProductAssetOut,
    PromptModeLiteral,
    ScriptDraftState,
    ScriptPresetSnapshot,
    ScriptStrategySnapshot,
    Stage4ReverseResult,
    StoryboardShot,
)
from app.video_studio.script_prompts import (
    build_muse_prompt,
    build_stage4_unified_prompt,
    build_taobao_storyboard_prompt,
)
from app.video_studio.script_schemas import (
    build_muse_prompt_schema,
    build_stage4_unified_schema,
    build_taobao_storyboard_schema,
    repair_attempt_to_out,
    resolve_repair_max_rounds,
)

_GATEWAY_TIMEOUT_S = 120.0
_MUSE_MODES = ('muse_9image_reverse', 'muse_shot_locked_dialogue')
_SUPPORTED_MODES = ('taobao_storyboard', 'stage4_unified', *_MUSE_MODES)


def resolve_prompt_mode(
    prompt_mode: str | None, creative_prompt_key: str | None
) -> tuple[PromptModeLiteral, str]:
    """Validate and resolve supported script/prompt mode + creative prompt key."""
    raw_mode = (prompt_mode or '').strip()
    raw_key = (creative_prompt_key or '').strip()
    if raw_mode == 'stage4_unified' or (
        not raw_mode and raw_key == 'stage4_unified'
    ):
        if raw_key in ('', 'stage4_unified'):
            return 'stage4_unified', 'stage4_unified'
    for muse_mode in _MUSE_MODES:
        if raw_mode == muse_mode or (not raw_mode and raw_key == muse_mode):
            if raw_key in ('', muse_mode):
                return muse_mode, muse_mode  # type: ignore[return-value]
    if raw_mode in ('', 'taobao_storyboard') and raw_key in (
        '',
        'taobao_storyboard_adapter',
        'taobao_storyboard',
    ):
        return 'taobao_storyboard', 'taobao_storyboard_adapter'
    raise VideoStudioError(
        'INVALID_PROMPT_MODE',
        (
            f'不支持的提示词模式或模板组合（mode={raw_mode or "auto"}, '
            f'key={raw_key}）；仅支持 {", ".join(_SUPPORTED_MODES)}'
        ),
        status_code=400,
    )


def resolve_script_gateway_bundle(
    requested_model: str | None = None,
) -> tuple[str, str, list[str], str]:
    """Resolve ``(full_model, base_url, api_keys, gateway_model)`` fail-closed."""
    chosen = (requested_model or '').strip() or default_review()
    if not chosen:
        raise VideoStudioError(
            'MISSING_MODEL',
            '未配置可用的脚本生成模型，请先在设置中配置网关与模型列表',
            status_code=400,
        )

    provider_id, inner_model = vision_gateways.split_gateway_model(chosen)
    if (
        chosen in KNOWN_NON_VISION_MODELS
        or inner_model in KNOWN_NON_VISION_MODELS
    ):
        raise VideoStudioError(
            'INVALID_MODEL',
            f'模型 {chosen} 不支持多模态看图，请改用支持视觉理解的模型',
            status_code=400,
        )

    if provider_id:
        providers = vision.get_image_providers()
        provider = next(
            (p for p in providers if p.get('id') == provider_id), None
        )
        if provider is None or not inner_model:
            raise VideoStudioError(
                'GATEWAY_NOT_CONFIGURED',
                f'未找到已配置的网关 {provider_id!r}，请先在设置中配置',
                status_code=400,
            )
        raw_base = provider.get('base_url') or ''
        keys = vision_gateways.split_gateway_keys(provider.get('api_key'))
        gateway_model = inner_model
    else:
        raw_base = vision.get_magpie_base_url() or ''
        keys = vision_gateways.split_gateway_keys(vision.get_magpie_api_key())
        gateway_model = chosen

    try:
        base_url = vision.validate_magpie_base_url(raw_base, allow_empty=True)
    except vision.VisionConfigError as exc:
        raise VideoStudioError(
            'GATEWAY_NOT_CONFIGURED', str(exc), status_code=400
        ) from exc

    if not base_url:
        raise VideoStudioError(
            'GATEWAY_NOT_CONFIGURED',
            '未配置 AI 网关地址，无法生成分镜与口播草稿（已阻断，不伪造结果）',
            status_code=400,
        )

    if not keys and not vision.magpie_is_loopback(base_url):
        raise VideoStudioError(
            'MISSING_CREDENTIALS',
            '未配置 AI 网关 API Key 凭据，无法生成分镜与口播草稿（已阻断）',
            status_code=400,
        )

    return chosen, base_url, keys, gateway_model


def resolve_script_gateway(
    requested_model: str | None = None,
    *,
    coordinator: gateway_health.GatewayKeyCoordinator | None = None,
) -> tuple[str, str, str, str]:
    """Resolve ``(full_model, base_url, best_healthy_key, gateway_model)``."""
    chosen, base_url, keys, gateway_model = resolve_script_gateway_bundle(
        requested_model
    )
    if not keys:
        return chosen, base_url, '', gateway_model
    cfg = vision.load_vision_config()
    health_map = vision_gateways.resolve_gateway_key_health(
        cfg, base_url=base_url, keys=keys, mask=vision.mask_key
    )
    coord = coordinator or gateway_health.get_default_coordinator()
    ordered = coord.order_keys(keys, health_by_key=health_map)
    if not ordered:
        raise VideoStudioError(
            'ALL_KEYS_IN_COOLDOWN',
            '当前网关所有 API Key 均处于 24 小时冷却中，请更换凭据或等待冷却解除',
            status_code=429,
        )
    return chosen, base_url, ordered[0], gateway_model


def resolve_strategy_and_preset(
    *,
    product_name: str,
    selling_points: Sequence[str],
    pain_points: Sequence[str],
    strategy_id: str,
    preset_slot_id: str,
    style: str,
) -> tuple[Combination, ScriptPresetSnapshot]:
    """Validate and assemble marketing strategy & e-commerce visual preset."""
    clean_strat = (strategy_id or 'auto').strip()
    if not clean_strat or clean_strat.lower() == 'auto':
        recs = recommend_strategies(
            product_name=product_name,
            selling_points=list(selling_points),
            pain_points=list(pain_points),
            video_style=style,
        )
        combo = recs[0]
    else:
        found = lookup_combination(clean_strat)
        if found is None:
            raise VideoStudioError(
                'INVALID_STRATEGY',
                f'未知的营销策略组合：{clean_strat}',
                status_code=400,
            )
        combo = found

    clean_preset_id = (preset_slot_id or 'main_01').strip()
    preset = get_preset(clean_preset_id)
    if preset is None:
        raise VideoStudioError(
            'INVALID_PRESET',
            f'未知的视觉预设模板：{clean_preset_id}',
            status_code=400,
        )

    clean_style = (style or '').strip()
    if clean_style and clean_style not in STYLE_PRESETS_MAP:
        raise VideoStudioError(
            'INVALID_STYLE',
            f'未知的拍摄风格预设：{clean_style}',
            status_code=400,
        )

    rendered = render_preset(
        clean_preset_id,
        {
            'product_name': product_name,
            'selling_points': list(selling_points),
            'style': clean_style,
        },
    )
    rendered = apply_style_to_prompt(
        rendered, clean_style, kind=str(preset.get('kind') or 'main')
    )
    preset_snap = ScriptPresetSnapshot(
        slot_id=clean_preset_id,
        title=str(preset.get('title') or clean_preset_id),
        style=clean_style,
        rendered_prompt=rendered,
    )
    return combo, preset_snap


def _extract_message_text(payload: Mapping[str, Any]) -> str:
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
        chunks = [
            str(part.get('text') or '')
            for part in content
            if isinstance(part, Mapping)
        ]
        return '\n'.join(c for c in chunks if c).strip()
    return ''


def _flatten_muse_shots(
    segments: Sequence[Mapping[str, Any]],
    valid_asset_ids: Sequence[str],
    *,
    has_spoken_line: bool,
) -> tuple[list[StoryboardShot], str]:
    shots: list[StoryboardShot] = []
    spoken_parts: list[str] = []
    idx = 0
    cursor_sec = 0.0
    for seg in segments:
        seg_zh = str(seg.get('spokenTextZh') or '').strip()
        if has_spoken_line and seg_zh:
            spoken_parts.append(seg_zh)
        for raw_shot in seg.get('shots') or ():
            if not isinstance(raw_shot, Mapping):
                continue
            idx += 1
            asset_id = raw_shot.get('image_asset_id')
            if asset_id not in valid_asset_ids:
                asset_id = valid_asset_ids[(idx - 1) % len(valid_asset_ids)]
            dur = max(0.5, round(float(raw_shot.get('duration_sec') or 3.0), 3))
            start_val = round(cursor_sec, 3)
            end_val = round(cursor_sec + dur, 3)
            cursor_sec = end_val
            line = (
                str(raw_shot.get('spoken_line') or '').strip()
                if has_spoken_line
                else ''
            )
            shots.append(
                StoryboardShot(
                    shot_id=str(raw_shot.get('shot_id') or f'S{idx}').strip(),
                    shot_index=idx,
                    start_sec=start_val,
                    end_sec=end_val,
                    duration_sec=dur,
                    camera_move=str(raw_shot.get('camera_move') or '固定机位').strip(),
                    visual_prompt=str(raw_shot.get('visual_prompt') or '').strip(),
                    spoken_line=line,
                    subtitle_text=str(raw_shot.get('subtitle_text') or '').strip(),
                    image_asset_id=asset_id,
                )
            )
    if not spoken_parts and has_spoken_line:
        spoken_parts = [s.spoken_line for s in shots if s.spoken_line]
    return shots, ' '.join(spoken_parts).strip() if has_spoken_line else ''


async def generate_storyboard_via_gateway(
    *,
    product_name: str,
    selling_points: Sequence[str],
    pain_points: Sequence[str],
    aspect_ratio: str,
    strategy_id: str,
    preset_slot_id: str,
    style: str,
    prompt_mode: str | None = 'taobao_storyboard',
    creative_prompt_key: str | None = None,
    has_spoken_line: bool = True,
    assets: Sequence[ProductAssetOut],
    asset_paths: Sequence[Path],
    existing_shots: Sequence[StoryboardShot] = (),
    existing_voiceover: str = '',
    requested_model: str | None = None,
    extra_instructions: str = '',
    repair_max_rounds: int | None = None,
    on_attempt: AttemptHook | None = None,
    input_hash: str = '',
    client: Any = None,
    coordinator: gateway_health.GatewayKeyCoordinator | None = None,
) -> ScriptDraftState:
    """Invoke multimodal gateway with key health scoring, cooldown & llm_repair."""
    if not assets or not asset_paths:
        raise VideoStudioError(
            'ASSETS_REQUIRED',
            '请先上传或导入至少 1 张商品图片后再生成脚本/提示词',
            status_code=400,
        )

    rounds = resolve_repair_max_rounds(repair_max_rounds)
    mode, cp_key = resolve_prompt_mode(prompt_mode, creative_prompt_key)
    chosen_model, base_url, keys_list, gw_model = resolve_script_gateway_bundle(
        requested_model
    )
    combo, preset_snap = resolve_strategy_and_preset(
        product_name=product_name,
        selling_points=selling_points,
        pain_points=pain_points,
        strategy_id=strategy_id,
        preset_slot_id=preset_slot_id,
        style=style,
    )

    valid_asset_ids = [a.asset_id for a in assets]
    if mode == 'stage4_unified':
        prompt_text = build_stage4_unified_prompt(
            product_name=product_name,
            selling_points=selling_points,
            pain_points=pain_points,
            aspect_ratio=aspect_ratio,
            combo=combo,
            preset=preset_snap,
            extra_instructions=extra_instructions,
            has_spoken_line=has_spoken_line,
        )
        schema = build_stage4_unified_schema()
        repair_extra = (
            '严格遵守 stage4_unified 全文合同：只返回 {reverse_analysis, rewritten_prompt}，'
            '不得包含额外顶层字段，final_prompt_en 不得使用 Replace... 或 Preserve from original 句式。'
        )
    elif mode in _MUSE_MODES:
        prompt_text = build_muse_prompt(
            mode=mode,
            product_name=product_name,
            selling_points=selling_points,
            pain_points=pain_points,
            aspect_ratio=aspect_ratio,
            combo=combo,
            preset=preset_snap,
            assets=assets,
            extra_instructions=extra_instructions,
            has_spoken_line=has_spoken_line,
            existing_shots=existing_shots,
            existing_voiceover=existing_voiceover,
        )
        schema = build_muse_prompt_schema(
            valid_asset_ids, has_spoken_line=has_spoken_line
        )
        repair_extra = (
            f'严格遵守 {mode} 合同：返回 storyline、voiceLock、imageAnalyses 与 segments[1..3]；'
            f'可用 image_asset_id：{valid_asset_ids}。'
        )
    else:
        prompt_text = build_taobao_storyboard_prompt(
            product_name=product_name,
            selling_points=selling_points,
            pain_points=pain_points,
            aspect_ratio=aspect_ratio,
            combo=combo,
            preset=preset_snap,
            assets=assets,
            extra_instructions=extra_instructions,
            has_spoken_line=has_spoken_line,
        )
        schema = build_taobao_storyboard_schema(
            valid_asset_ids, has_spoken_line=has_spoken_line
        )
        repair_extra = (
            f'目标商品：{product_name}；可用 image_asset_id 列表：{valid_asset_ids}；'
            '必须保持 shot_id 唯一、shot_index 从 1 递增、start_sec < end_sec 且不倒退重叠。'
        )

    max_imgs = 9 if mode in _MUSE_MODES else 4
    encoded_images: list[dict[str, Any]] = []
    for path in list(asset_paths)[:max_imgs]:
        raw_bytes = await asyncio.to_thread(path.read_bytes)
        encoded_images.append({
            'type': 'image_url',
            'image_url': {'url': image_data_url(raw_bytes, path)},
        })

    url = f'{base_url.rstrip("/")}/v1/chat/completions'
    last_transport_err: VideoStudioError | None = None

    async def _send_with_key(
        active_client: Any, prompt_str: str, active_key: str | None
    ) -> Any:
        req_headers = {'User-Agent': vision.MAGPIE_USER_AGENT}
        if active_key:
            req_headers['Authorization'] = f'Bearer {active_key}'
        body = {
            'model': gw_model,
            'messages': [
                {
                    'role': 'user',
                    'content': [{'type': 'text', 'text': prompt_str}, *encoded_images],
                }
            ],
        }
        return await asyncio.wait_for(
            active_client.post(url, headers=req_headers, json=body),
            timeout=_GATEWAY_TIMEOUT_S,
        )

    async def _post_once(active_client: Any, prompt_str: str) -> str:
        nonlocal last_transport_err
        try:
            resp = await vision_magpie.run_http_with_gateway_keys(
                keys=keys_list,
                base_url=base_url,
                send_once=lambda key: _send_with_key(active_client, prompt_str, key),
                is_success=lambda r: getattr(r, 'status_code', 0) == 200,
                coordinator=coordinator,
            )
        except vision_magpie.AllGatewayKeysInCooldown as exc:
            last_transport_err = VideoStudioError(
                'ALL_KEYS_IN_COOLDOWN',
                '当前网关所有 API Key 均处于 24 小时冷却中，请更换凭据或等待冷却解除',
                status_code=429,
            )
            raise last_transport_err from exc
        except (httpx.HTTPError, TimeoutError) as exc:
            last_transport_err = VideoStudioError(
                'GATEWAY_REQUEST_FAILED',
                f'调用分镜生成网关失败：{type(exc).__name__}',
                status_code=502,
            )
            raise last_transport_err from exc

        if resp.status_code != 200:
            last_transport_err = VideoStudioError(
                'GATEWAY_HTTP_ERROR',
                f'网关返回错误状态 HTTP {resp.status_code}',
                status_code=502,
            )
            raise last_transport_err

        try:
            payload = resp.json()
        except ValueError as exc:
            last_transport_err = VideoStudioError(
                'INVALID_MODEL_OUTPUT',
                '网关返回非 JSON 响应',
                status_code=502,
            )
            raise last_transport_err from exc

        last_transport_err = None
        return _extract_message_text(payload)

    if client is not None:
        outcome = await run_with_repair(
            prompt_text,
            schema,
            lambda p: _post_once(client, p),
            max_rounds=1 + rounds,
            extra_instruction=repair_extra,
            retry_on_model_error=False,
            on_attempt=on_attempt,
        )
    else:
        async with httpx.AsyncClient(
            timeout=_GATEWAY_TIMEOUT_S,
            trust_env=not vision.magpie_is_loopback(base_url),
        ) as own_client:
            outcome = await run_with_repair(
                prompt_text,
                schema,
                lambda p: _post_once(own_client, p),
                max_rounds=1 + rounds,
                extra_instruction=repair_extra,
                retry_on_model_error=False,
                on_attempt=on_attempt,
            )

    if not outcome.ok or not isinstance(outcome.data, dict):
        if (
            outcome.attempts
            and outcome.attempts[-1].model_error is not None
            and last_transport_err is not None
        ):
            raise last_transport_err
        raise VideoStudioError(
            'INVALID_MODEL_OUTPUT',
            f'结构化校验与定向修复失败（已修复 {outcome.repair_rounds_used}/{rounds} 轮）：{outcome.error_summary}',
            status_code=502,
            detail={
                'repair_rounds_used': outcome.repair_rounds_used,
                'repair_max_rounds': rounds,
                'issues': [i.to_dict() for i in outcome.issues],
            },
        )

    attempt_outs = [repair_attempt_to_out(a) for a in outcome.attempts]
    strat_snap = ScriptStrategySnapshot(
        id=combo.id,
        num=combo.num,
        hook=combo.hook,
        pain=combo.pain,
        solution=combo.solution,
        formula=combo.formula,
        script_pattern=combo.script_pattern,
    )

    if mode == 'stage4_unified':
        rev = outcome.data['reverse_analysis']
        rew = outcome.data['rewritten_prompt']
        stage4_out = Stage4ReverseResult(
            reverse_analysis=rev, rewritten_prompt=rew
        )
        shot = StoryboardShot(
            shot_id='S1',
            shot_index=1,
            start_sec=0.0,
            end_sec=3.0,
            duration_sec=3.0,
            camera_move=str(rev.get('camera_move') or '固定机位'),
            visual_prompt=str(rew.get('final_prompt_en') or '').strip(),
            spoken_line='',
            subtitle_text='',
            image_asset_id=assets[0].asset_id,
        )
        return ScriptDraftState(
            model_used=chosen_model,
            prompt_mode='stage4_unified',
            has_spoken_line=has_spoken_line,
            summary=str(rew.get('final_prompt_zh') or '').strip(),
            voiceover_script='',
            strategy=strat_snap,
            preset=preset_snap,
            creative_prompt_key='stage4_unified',
            stage4_result=stage4_out,
            shots=[shot],
            repair_max_rounds=rounds,
            repair_rounds_used=outcome.repair_rounds_used,
            repair_error_summary='',
            repair_attempts=attempt_outs,
            input_hash=input_hash,
        )

    if mode in _MUSE_MODES:
        segs = outcome.data.get('segments') or []
        muse_shots, muse_vo = _flatten_muse_shots(
            segs, valid_asset_ids, has_spoken_line=has_spoken_line
        )
        muse_res = MuseScriptResult(
            storyline=str(outcome.data.get('storyline') or '').strip(),
            voice_lock=str(outcome.data.get('voiceLock') or '').strip(),
            image_analyses=list(outcome.data.get('imageAnalyses') or []),
            segments=list(segs),
        )
        return ScriptDraftState(
            model_used=chosen_model,
            prompt_mode=mode,
            has_spoken_line=has_spoken_line,
            summary=muse_res.storyline,
            voiceover_script=muse_vo,
            strategy=strat_snap,
            preset=preset_snap,
            creative_prompt_key=cp_key,
            muse_result=muse_res,
            shots=muse_shots,
            repair_max_rounds=rounds,
            repair_rounds_used=outcome.repair_rounds_used,
            repair_error_summary='',
            repair_attempts=attempt_outs,
            input_hash=input_hash,
        )

    shots: list[StoryboardShot] = []
    for idx, raw_shot in enumerate(outcome.data['shots'], start=1):
        asset_id = raw_shot.get('image_asset_id')
        if asset_id not in valid_asset_ids:
            asset_id = valid_asset_ids[(idx - 1) % len(valid_asset_ids)]
        start_val = round(parse_timestamp_seconds(raw_shot['start_sec']), 3)
        end_val = round(parse_timestamp_seconds(raw_shot['end_sec']), 3)
        dur = round(float(raw_shot['duration_sec']), 3)
        spoken = (
            str(raw_shot['spoken_line']).strip() if has_spoken_line else ''
        )
        shots.append(
            StoryboardShot(
                shot_id=str(raw_shot['shot_id']).strip(),
                shot_index=int(raw_shot['shot_index']),
                start_sec=start_val,
                end_sec=end_val,
                duration_sec=dur,
                camera_move=str(raw_shot['camera_move']).strip(),
                visual_prompt=str(raw_shot['visual_prompt']).strip(),
                spoken_line=spoken,
                subtitle_text=str(raw_shot['subtitle_text']).strip(),
                image_asset_id=asset_id,
            )
        )

    vo_script = (
        str(outcome.data['voiceover_script']).strip() if has_spoken_line else ''
    )
    return ScriptDraftState(
        model_used=chosen_model,
        prompt_mode='taobao_storyboard',
        has_spoken_line=has_spoken_line,
        summary=str(outcome.data['summary']).strip(),
        voiceover_script=vo_script,
        strategy=strat_snap,
        preset=preset_snap,
        creative_prompt_key=cp_key,
        stage4_result=None,
        shots=shots,
        repair_max_rounds=rounds,
        repair_rounds_used=outcome.repair_rounds_used,
        repair_error_summary='',
        repair_attempts=attempt_outs,
        input_hash=input_hash,
    )
