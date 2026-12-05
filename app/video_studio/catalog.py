"""Catalog queries and strategy recommendations for the video studio."""

from __future__ import annotations

import asyncio
from typing import Any

from app.main_3_4.creative_prompts import available_creative_prompts
from app.main_3_4.ecommerce_presets import (
    STYLE_PRESETS_MAP,
    STYLE_SCENE_MAP,
    TEMPLATE_VARIABLES,
    list_presets,
)
from app.main_3_4.gateway_models import refresh_gateway_catalog
from app.main_3_4.marketing_strategies import COMBINATIONS, recommend_strategies
from app.main_3_4.vision_models_export import all_model_options
from app.video import jianying_draft, tts
from app.video_studio import (
    VideoStudioError,
    character_service,
    stage7_remote,
    video_api_settings,
)
from app.video_studio.batch_models import resolve_max_batch_concurrency
from app.video_studio.media import resolve_ffmpeg_bin, resolve_ffprobe_bin
from app.video_studio.schemas import RecommendStrategiesRequest
from app.video_studio.workflow_schemas import DEFAULT_STAGE6_CONSTRAINTS

SUPPORTED_PROMPT_MODES = (
    {
        'id': 'taobao_storyboard',
        'label': '淘宝分镜与口播适配（营销组合 + 视觉预设）',
        'contract': 'storyboard_voiceover',
    },
    {
        'id': 'stage4_unified',
        'label': '参考帧视觉反推与生图迁移（源 stage4_unified 全文合同）',
        'contract': 'reverse_analysis_rewritten_prompt',
    },
    {
        'id': 'muse_9image_reverse',
        'label': 'Muse 多图反推与三段式脚本（源 muse_9image_reverse 全文合同）',
        'contract': 'muse_three_segment_plan',
    },
    {
        'id': 'muse_shot_locked_dialogue',
        'label': 'Muse 锁定分镜对白执行（源 muse_shot_locked_dialogue 全文合同）',
        'contract': 'muse_shot_locked_execution',
    },
)


def _tool_availability_sync() -> dict[str, Any]:
    ffmpeg_ok = False
    ffprobe_ok = False
    try:
        resolve_ffmpeg_bin()
        ffmpeg_ok = True
    except VideoStudioError:
        pass
    try:
        resolve_ffprobe_bin()
        ffprobe_ok = True
    except VideoStudioError:
        pass

    installed_dirs = [
        {'app': app_name, 'path': path}
        for app_name, path in jianying_draft.get_installed_draft_dirs()
    ]
    return {
        'ffmpeg_available': ffmpeg_ok,
        'ffprobe_available': ffprobe_ok,
        'edge_tts_available': True,
        'jianying_draft_available': jianying_draft._JY_DRAFT is not None,
        'installed_draft_dirs': installed_dirs,
    }


async def get_catalog(*, refresh_models: bool = False) -> dict[str, Any]:
    """Return read-only strategies, presets, voices, ratios, and live models."""
    await refresh_gateway_catalog(force=refresh_models)
    models = all_model_options()
    capabilities = await asyncio.to_thread(_tool_availability_sync)
    fragments = await asyncio.to_thread(
        character_service.load_character_fragments_sync
    )
    video_pub = await asyncio.to_thread(video_api_settings.public_settings)
    video_models: list[dict[str, Any]] = []
    try:
        video_cfg = await asyncio.to_thread(video_api_settings.resolve_config)
        origin = video_cfg.validate()
        if refresh_models:
            fetched = await stage7_remote.fetch_video_models(video_cfg)
            video_models = fetched['models']
            await asyncio.to_thread(
                video_api_settings.cache_video_models, origin, video_models
            )
        else:
            video_models = await asyncio.to_thread(
                video_api_settings.get_cached_video_models, origin
            )
    except VideoStudioError:
        if refresh_models:
            video_models = await asyncio.to_thread(
                video_api_settings.get_cached_video_models, None
            )
    return {
        'strategies': [
            {
                'id': c.id,
                'num': c.num,
                'hook': c.hook,
                'pain': c.pain,
                'solution': c.solution,
                'formula': c.formula,
                'script_pattern': c.script_pattern,
            }
            for c in COMBINATIONS
        ],
        'styles': [
            {
                'name': k,
                'description': v,
                'scene': STYLE_SCENE_MAP.get(k, ''),
            }
            for k, v in STYLE_PRESETS_MAP.items()
        ],
        'presets': list_presets(),
        'template_variables': TEMPLATE_VARIABLES,
        'prompt_modes': list(SUPPORTED_PROMPT_MODES),
        'creative_prompts': [
            'taobao_storyboard_adapter',
            *available_creative_prompts(),
        ],
        'voices': [{'key': k, 'id': v} for k, v in tts.POPULAR_VOICES.items()],
        'default_voice': tts.DEFAULT_VOICE,
        'ratios': [
            {'value': '3:4', 'label': '3:4 竖版主图视频', 'canvas': '1080×1440'},
            {'value': '1:1', 'label': '1:1 正方形主图视频', 'canvas': '1080×1080'},
            {'value': '9:16', 'label': '9:16 全屏竖版', 'canvas': '1080×1920'},
        ],
        'models': models,
        'video_api': {
            'configured': video_pub['configured'],
            'protocol': video_pub['protocol'],
            'default_model': video_pub['default_model'],
            'models': video_models,
            'fallback_models': [
                {
                    'id': m,
                    'aliases': [],
                    'duration_range': {
                        'min': 5,
                        'max': 30,
                        'step': None,
                        'default': 10,
                    },
                    'aspect_ratios': ['9:16', '16:9', '1:1'],
                    'resolutions': ['720p'],
                    'tasks': ['image_to_video'],
                    'protocol': 'seedance',
                }
                for m in stage7_remote.FALLBACK_VIDEO_MODELS
            ],
        },
        'capabilities': capabilities,
        'character_fragments': fragments,
        'stage6_default_constraints': list(DEFAULT_STAGE6_CONSTRAINTS),
        'batch_max_concurrency': resolve_max_batch_concurrency(),
        'render_mode_note': (
            '本工作台本地成片为 FFmpeg 图片轮播式短视频（静态分镜图 + Edge-TTS + SRT），'
            '并非云端 AI 图生视频 (I2V)；Stage 6 导出剪辑师/外部 I2V 出片模板与参考图包。'
        ),
    }


def recommend_strategy_list(
    req: RecommendStrategiesRequest,
) -> list[dict[str, Any]]:
    recs = recommend_strategies(
        product_name=req.product_name,
        selling_points=req.selling_points,
        pain_points=req.pain_points,
        content_type=req.content_type,
        video_style=req.video_style,
        overall_tone=req.overall_tone,
    )
    return [
        {
            'id': c.id,
            'num': c.num,
            'hook': c.hook,
            'pain': c.pain,
            'solution': c.solution,
            'formula': c.formula,
            'script_pattern': c.script_pattern,
        }
        for c in recs
    ]
