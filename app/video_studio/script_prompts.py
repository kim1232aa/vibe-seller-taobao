"""Prompt builders for Taobao storyboard, stage4_unified, and Muse modes."""

from __future__ import annotations

from collections.abc import Sequence

from app.main_3_4.creative_prompts import load_creative_prompt
from app.main_3_4.marketing_strategies import (
    Combination,
    build_strategy_prompt_instruction,
)
from app.video_studio.schemas import (
    ProductAssetOut,
    ScriptPresetSnapshot,
    StoryboardShot,
)


def build_taobao_storyboard_prompt(
    *,
    product_name: str,
    selling_points: Sequence[str],
    pain_points: Sequence[str],
    aspect_ratio: str,
    combo: Combination,
    preset: ScriptPresetSnapshot,
    assets: Sequence[ProductAssetOut],
    extra_instructions: str,
    has_spoken_line: bool = True,
) -> str:
    """Dedicated Taobao main-image storyboard & voiceover/action prompt."""
    strategy_block = build_strategy_prompt_instruction(combo, has_spoken_line)
    asset_lines = '\n'.join(
        f'- asset_id={a.asset_id} ({a.width}x{a.height}, {a.source_name or a.filename})'
        for a in assets
    )
    sp_text = '、'.join(selling_points) if selling_points else '产品核心实用卖点'
    pp_text = '、'.join(pain_points) if pain_points else '日常选购痛点'
    extra = extra_instructions.strip()
    mode_desc = (
        f'为画幅 {aspect_ratio} 的淘宝主图短视频生成分镜脚本与中文口播文案。\n'
        if has_spoken_line
        else (
            f'为画幅 {aspect_ratio} 的淘宝主图短视频生成纯动作视觉分镜脚本'
            '（本模式无口播配音，voiceover_script 与每镜 spoken_line 必须返回空字符串 ""，'
            '仅用画面动作、运镜与可选屏幕花字 subtitle_text 传达卖点）。\n'
        )
    )
    vo_desc = (
        '完整连贯的中文口播文案（适合 Edge-TTS 朗读）'
        if has_spoken_line
        else ''
    )
    line_desc = '本镜头对应口播台词' if has_spoken_line else ''

    return (
        '【任务类型：淘宝主图短视频分镜与口播适配提示词（taobao_storyboard_adapter）】\n'
        '你是淘宝主图短视频导演与电商分镜编剧。请结合附带的商品图片、营销策略组合和视觉预设，'
        + mode_desc
        + '严禁使用“最/第一/顶级/绝对”等广告法违禁极限词。\n'
        '每个镜头的 shot_id（如 S1、S2）与 shot_index（从 1 递增）必须唯一且不重复，'
        'start_sec/end_sec 必须严格单调递增且不重叠，duration_sec 须与 end_sec - start_sec 一致。\n\n'
        f'【商品信息】\n- 商品名称：{product_name}\n- 核心卖点：{sp_text}\n- 用户痛点：{pp_text}\n'
        f'- 可用商品图片素材：\n{asset_lines}\n\n'
        f'{strategy_block}\n\n'
        f'【视觉预设完整参考（{preset.slot_id} / {preset.title}）】\n{preset.rendered_prompt}\n\n'
        + (f'【补充要求】\n{extra}\n\n' if extra else '')
        + '请严格仅返回 1 个合法 JSON 对象（不要 Markdown 代码块或额外解释），格式如下：\n'
        '{\n'
        '  "summary": "全片核心创意与卖点结构简述",\n'
        f'  "voiceover_script": "{vo_desc}",\n'
        '  "shots": [\n'
        '    {\n'
        '      "shot_id": "S1",\n'
        '      "shot_index": 1,\n'
        '      "start_sec": 0.0,\n'
        '      "end_sec": 3.0,\n'
        '      "duration_sec": 3.0,\n'
        '      "camera_move": "镜头景别与运镜",\n'
        '      "visual_prompt": "用于分镜生图/动态展示的画面描述",\n'
        f'      "spoken_line": "{line_desc}",\n'
        '      "subtitle_text": "屏幕花字/字幕文本",\n'
        '      "image_asset_id": "从上方可用素材列表中选填 asset_id"\n'
        '    }\n'
        '  ]\n'
        '}'
    )


def build_stage4_unified_prompt(
    *,
    product_name: str,
    selling_points: Sequence[str],
    pain_points: Sequence[str],
    aspect_ratio: str,
    combo: Combination,
    preset: ScriptPresetSnapshot,
    extra_instructions: str,
    has_spoken_line: bool = True,
) -> str:
    """Faithful full injection of ``ecommerce_stage4_prompt_unified.md``."""
    full_stage4 = load_creative_prompt('stage4_unified')
    strategy_block = build_strategy_prompt_instruction(combo, has_spoken_line)
    sp_text = '、'.join(selling_points) if selling_points else '产品核心卖点'
    pp_text = '、'.join(pain_points) if pain_points else '产品痛点'
    extra = extra_instructions.strip()
    context_block = (
        f'【目标商品与新画面迁移剧情（画幅 {aspect_ratio}）】\n'
        f'- 商品名称：{product_name}\n'
        f'- 核心卖点：{sp_text}\n'
        f'- 痛点与场景：{pp_text}\n'
        f'- 视觉预设参考：{preset.rendered_prompt}\n'
        f'{strategy_block}\n'
        + (f'- 补充要求：{extra}\n' if extra else '')
    )
    return f'{full_stage4}\n\n{context_block}'


def build_muse_prompt(
    *,
    mode: str,
    product_name: str,
    selling_points: Sequence[str],
    pain_points: Sequence[str],
    aspect_ratio: str,
    combo: Combination,
    preset: ScriptPresetSnapshot,
    assets: Sequence[ProductAssetOut],
    extra_instructions: str,
    has_spoken_line: bool = True,
    existing_shots: Sequence[StoryboardShot] = (),
    existing_voiceover: str = '',
) -> str:
    """Inject full Muse prompt asset + single-turn 3-segment JSON contract."""
    full_muse = load_creative_prompt(mode)
    strategy_block = build_strategy_prompt_instruction(combo, has_spoken_line)
    sp_text = '、'.join(selling_points) if selling_points else '产品核心卖点'
    pp_text = '、'.join(pain_points) if pain_points else '产品痛点'
    asset_lines = '\n'.join(
        f'- 图{idx}: asset_id={a.asset_id} ({a.source_name or a.filename})'
        for idx, a in enumerate(assets[:9], start=1)
    )
    locked_block = ''
    if mode == 'muse_shot_locked_dialogue':
        lines = []
        if existing_voiceover.strip():
            lines.append(f'- 锁定完整口播：{existing_voiceover.strip()}')
        for sh in existing_shots[:12]:
            lines.append(
                f'  - {sh.shot_id or f"S{sh.shot_index}"} ({sh.duration_sec}s): '
                f'台词={sh.spoken_line or "无"} | 画面={sh.visual_prompt}'
            )
        if lines:
            locked_block = '\n【已锁定分镜与口播台词（禁止擅自删改原文）】\n' + '\n'.join(lines) + '\n'
    spoken_rule = (
        '有口播模式：每段须给出连贯的中文口播 spokenTextZh 与分镜 spoken_line。'
        if has_spoken_line
        else '纯动作无口播模式：voiceLock 注明无配音仅环境声，spokenTextZh 与 spoken_line 必须留空 ""。'
    )
    extra = extra_instructions.strip()
    return (
        f'{full_muse}\n\n'
        f'【目标商品与单次执行适配（画幅 {aspect_ratio}）】\n'
        f'- 商品名称：{product_name}\n- 核心卖点：{sp_text}\n- 用户痛点：{pp_text}\n'
        f'- 视觉预设参考：{preset.rendered_prompt}\n'
        f'- 口播开关：{spoken_rule}\n'
        f'- 附图列表：\n{asset_lines}\n\n'
        f'{strategy_block}\n'
        f'{locked_block}'
        + (f'\n【补充要求】\n{extra}\n' if extra else '')
        + '\n请严格仅返回 1 个合法 JSON 对象（不要 Markdown 代码块）：\n'
        '{\n'
        '  "storyline": "三段式完整故事线（简体中文）",\n'
        '  "voiceLock": "全片统一声线/音色/语速锁定标准（简体中文）",\n'
        '  "imageAnalyses": [{"index": 1, "description": "第1张参考图画面与商品分析"}],\n'
        '  "segments": [\n'
        '    {\n'
        '      "segment_index": 1,\n'
        '      "visualAnchors": "150-320字本段人物、场景光线与产品状态锚定",\n'
        '      "spokenTextZh": "本段中文口播（纯动作模式为空）",\n'
        '      "spokenTextEn": "",\n'
        '      "shots": [\n'
        '        {\n'
        '          "shot_id": "S1",\n'
        '          "shot_index": 1,\n'
        '          "start_sec": 0.0,\n'
        '          "end_sec": 3.5,\n'
        '          "duration_sec": 3.5,\n'
        '          "camera_move": "运镜",\n'
        '          "visual_prompt": "画面动态描述",\n'
        '          "spoken_line": "本镜台词（纯动作模式为空）",\n'
        '          "subtitle_text": "屏幕花字",\n'
        '          "image_asset_id": "可选 asset_id"\n'
        '        }\n'
        '      ]\n'
        '    }\n'
        '  ]\n'
        '}'
    )
