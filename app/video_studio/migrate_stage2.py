"""Stage 2: migrate all four tables onto the project's own product evidence."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import re
from typing import Any

from app.main_3_4.llm_repair import (
    AttemptHook,
    parse_timestamp_seconds,
    validate_parsed_payload,
)
from app.video_studio import VideoStudioError, storage
from app.video_studio.reverse_contracts import stage2_schema, tables_markdown
from app.video_studio.reverse_gateway import (
    attempt_summaries,
    image_parts,
    structured_call,
)
from app.video_studio.reverse_models import ReverseResult
from app.video_studio.schemas import (
    StoryboardShot,
    UpdateScriptRequest,
    VideoProjectOut,
)

_PROMPT = (
    Path(__file__).resolve().parents[1]
    / 'prompts'
    / ('ecommerce_stage2_rewrite.md')
)
LANGUAGE_INSTRUCTION = (
    '目标语言为中文淘宝口播。本次执行以此外层指令为最高语言要求：'
    '英文参考句式库保留原文，仅参考节奏与句式功能；'
    '「改写后英文口播」字段名称保留以兼容原表，但内容必须是自然中文口播，'
    '「中文翻译」填写同一中文台词。非产品台词也按中文表达保留语言功能。'
    '不得编造商品价格、优惠、赠品、规格、功能或身份背书；'
    '没有事实支持时填无。只输出工作台结构化合同中的视轨和听轨，逐镜1:1对齐。'
)


def select_assets(project: VideoProjectOut, asset_ids: list[str]):
    chosen = (
        asset_ids
        or (
            project.confirmations.images.asset_ids
            if project.confirmations.images.confirmed
            else []
        )
        or [asset.asset_id for asset in project.assets]
    )
    by_id = {asset.asset_id: asset for asset in project.assets}
    if not chosen:
        raise VideoStudioError(
            'ASSETS_REQUIRED',
            '请先在商品素材面板选择至少一张自家商品图',
            status_code=400,
        )
    if len(chosen) > 9 or len(set(chosen)) != len(chosen):
        raise VideoStudioError(
            'INVALID_ASSETS',
            '迁移商品图须为1~9张且不能重复',
            status_code=400,
        )
    if any(asset_id not in by_id for asset_id in chosen):
        raise VideoStudioError(
            'ASSET_NOT_FOUND',
            '迁移引用了不存在的商品素材',
            status_code=400,
        )
    return [by_id[asset_id] for asset_id in chosen]


async def migrate_product(
    original: dict,
    project: VideoProjectOut,
    *,
    product_facts: str = '',
    asset_ids: list[str] | None = None,
    requested_model: str | None = None,
    repair_max_rounds: int = 2,
    client: Any = None,
    on_attempt: AttemptHook | None = None,
) -> ReverseResult:
    assets = select_assets(project, asset_ids or [])
    paths = [
        await asyncio.to_thread(
            storage.resolve_project_file_sync,
            project.id,
            asset.rel_path,
        )
        for asset in assets
    ]
    original_prompt = await asyncio.to_thread(
        _PROMPT.read_text,
        encoding='utf-8',
    )
    prompt = (
        original_prompt
        + '\n\n【输入A：原视频四张完整表】\n'
        + json.dumps(
            original,
            ensure_ascii=False,
        )
        + '\n\n【输入B：当前项目已提供的商品资料】\n'
        + json.dumps(
            {
                '产品名称': project.product_name,
                '核心卖点': project.selling_points,
                '用户痛点': project.pain_points,
                '已确认补充资料': product_facts,
                '商品参考图': [asset.asset_id for asset in assets],
                'rewriteStyle': {'mode': 'auto', 'resolvedText': project.style},
            },
            ensure_ascii=False,
        )
    )
    model, outcome = await structured_call(
        prompt,
        stage2_schema(original),
        parts=await image_parts(paths),
        requested_model=requested_model,
        repair_max_rounds=repair_max_rounds,
        language_instruction=LANGUAGE_INSTRUCTION,
        client=client,
        on_attempt=on_attempt,
    )
    return ReverseResult(
        tables=outcome.data,
        markdown=tables_markdown(outcome.data, stage=2),
        model_used=model,
        asset_ids=[asset.asset_id for asset in assets],
        repair_rounds_used=outcome.repair_rounds_used,
        attempts=attempt_summaries(outcome),
        created_at=storage.now_iso(),
    )


def _spoken(value: str) -> str:
    if value.strip() == '无':
        return ''
    text = re.sub(r'<br\s*/?>', '\n', value)
    return '\n'.join(
        re.sub(r'^\[[^]]+\]\s*[:：]\s*', '', line).strip()
        for line in text.splitlines()
    ).strip()


def native_script_request(
    original: dict,
    migration: ReverseResult,
    project: VideoProjectOut,
    asset_ids: list[str],
) -> UpdateScriptRequest:
    validation = validate_parsed_payload(
        migration.tables,
        stage2_schema(original),
    )
    if not validation.ok:
        raise VideoStudioError(
            'INVALID_MIGRATION',
            '迁移双表未通过校验，不能导入脚本',
            status_code=409,
            detail={'issues': [item.to_dict() for item in validation.issues]},
        )
    assets = select_assets(project, asset_ids or migration.asset_ids)
    visuals, audio = migration.tables['视轨'], migration.tables['听轨']
    shots = []
    for idx, (visual, sound) in enumerate(zip(visuals, audio, strict=True)):
        duration = parse_timestamp_seconds(visual['持续时间'])
        if not 0.5 <= duration <= 30:
            raise VideoStudioError(
                'SCRIPT_DURATION_UNSUPPORTED',
                f'{visual["镜头编号"]}时长超出现有分镜0.5~30秒限制，请先在编辑器调整',
                status_code=409,
            )
        line = _spoken(sound['改写后英文口播'])
        description = '；'.join(
            f'{key}：{visual[key]}'
            for key in (
                '改写后镜头功能',
                '场景与环境',
                '人物',
                '改写后动作',
                '产品状态',
                '情绪变化',
                '景别与角度',
                '画面构图',
                '光线与色彩',
                '转场方式',
                '前后衔接',
            )
        )
        shots.append(
            StoryboardShot(
                shot_id=f'S{idx + 1}',
                shot_index=idx + 1,
                start_sec=parse_timestamp_seconds(visual['开始时间']),
                end_sec=parse_timestamp_seconds(visual['结束时间']),
                duration_sec=duration,
                camera_move=visual['运镜'],
                visual_prompt=description,
                spoken_line=line,
                subtitle_text=line,
                image_asset_id=assets[idx % len(assets)].asset_id,
            )
        )
    return UpdateScriptRequest(
        summary=migration.tables['迁移策略'][:1000],
        voiceover_script='\n'.join(
            shot.spoken_line for shot in shots if shot.spoken_line
        ),
        shots=shots,
    )
