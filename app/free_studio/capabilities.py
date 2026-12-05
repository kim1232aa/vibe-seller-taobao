"""Capability honesty registry and built-in e-commerce studio snippets."""

from __future__ import annotations

from typing import Any

from app import vision, vision_gateways
from app.free_studio.gateway import gateway_readiness
from app.main_3_4 import gateway_health, gateway_models
from app.main_3_4.vision_models_export import all_model_options

BUILTIN_PROMPT_TEMPLATES: list[dict[str, str]] = [
    {
        'id': 'tpl_hero_studio',
        'category': '主图棚拍',
        'title': '极简纯白商业棚拍',
        'prompt': (
            '极简商业摄影，产品居中构图占比约 75%，柔和漫反射棚拍主光，'
            '浅白高级大理石微影台面，干净无杂物无促销贴纸，高清微距质感。'
        ),
    },
    {
        'id': 'tpl_lifestyle_sun',
        'category': '场景融入',
        'title': '自然暖阳居家生活景',
        'prompt': (
            '真实居家生活实拍，温暖午后斜阳穿过百叶窗洒在原木桌面，'
            '绿植虚化前景烘托氛围，保持商品外观与商标细节不变，电影感浅景深。'
        ),
    },
    {
        'id': 'tpl_model_lookbook',
        'category': '模特穿搭',
        'title': '同款模特街拍上身',
        'prompt': (
            '参考人物五官与发型，保留道具服装版型、面料肌理与颜色细节，'
            '在现代城市精品街角自然漫步抓拍，柔和自然光，时尚杂志人像质感。'
        ),
    },
    {
        'id': 'tpl_macro_detail',
        'category': '卖点细节',
        'title': '工艺材质微距特写',
        'prompt': (
            '微距特写镜头聚焦商品核心材质纹理与边缘做工，侧逆光勾勒立体轮廓，'
            '凸显防水抗污与耐用工艺细节，8K 商业级清晰度。'
        ),
    },
    {
        'id': 'tpl_multi_prop',
        'category': '道具组合',
        'title': '多道具陈列搭配图',
        'prompt': (
            '按照画布中连线输入的角色、场景与道具关系自然摆拍，主体突出、'
            '光影方向统一、各物体比例真实自然，色调和谐高级。'
        ),
    },
]


def resolve_chat_gateway() -> tuple[bool, str, str]:
    """Return ``(ready, model_id, reason)`` for optional text/vision Ask."""
    if vision.is_fake():
        return True, 'fake-ask-offline', ''

    opts = all_model_options()
    review_models: list[str] = list(opts.get('review_models') or [])
    default_review = str(opts.get('default_review_model') or '')
    chosen = default_review or (review_models[0] if review_models else '')
    if not chosen:
        return (
            False,
            '',
            '未发现可用的文本/多模态对话模型（仅生图网关或未在设置配置兼容中转站）',
        )

    pid, inner = vision_gateways.split_gateway_model(chosen)
    if pid:
        row = next(
            (p for p in vision.get_image_providers() if p.get('id') == pid),
            None,
        )
        base = str((row or {}).get('base_url') or '').strip()
        keys = vision_gateways.split_gateway_keys((row or {}).get('api_key'))
    else:
        base = vision.get_magpie_base_url() or ''
        keys = vision_gateways.split_gateway_keys(vision.get_magpie_api_key())

    if not base or not inner:
        return (
            False,
            chosen,
            '未配置支持 /v1/chat/completions 的网关地址，当前仅支持手动编辑提示词',
        )
    if not keys and not vision.magpie_is_loopback(base):
        return (
            False,
            chosen,
            '对话助手网关尚未配置 API Key，请先在设置中配置后再试',
        )
    if keys:
        cfg = vision.load_vision_config()
        hmap = vision_gateways.resolve_gateway_key_health(
            cfg, base_url=base, keys=keys, mask=vision.mask_key
        )
        if not gateway_health.get_default_coordinator().order_keys(
            keys, health_by_key=hmap
        ):
            return (
                False,
                chosen,
                '对话助手网关密钥均处于 24h 冷却中，请稍后再试或手动编辑',
            )
    return True, chosen, ''


def get_free_studio_capabilities() -> dict[str, Any]:
    """Explicit inventory separating genuine capabilities from missing ones."""
    gen_ready, gen_reason = gateway_readiness(None)
    ask_ready, ask_model, ask_reason = resolve_chat_gateway()
    cached = gateway_models.cached_gateway_catalog()

    operations = [
        {
            'id': 'text2image',
            'label': '文生图',
            'available': gen_ready,
            'kind': 'gateway',
            'status': 'available' if gen_ready else 'needs_config',
            'note': '' if gen_ready else gen_reason,
        },
        {
            'id': 'image2image',
            'label': '多参考图生图 / 蒙版重绘',
            'available': gen_ready,
            'kind': 'gateway',
            'status': 'available' if gen_ready else 'needs_config',
            'note': (
                '通过已授权生图网关执行，支持 6 类参考用途与 0-100 强度控制；'
                '蒙版重绘以原图+蒙版图参考形式提交，需确认出图。'
                if gen_ready
                else gen_reason
            ),
        },
        {
            'id': 'crop',
            'label': '局部裁剪',
            'available': True,
            'kind': 'local_pillow',
            'status': 'available',
            'note': '本地 Pillow 像素裁剪，不消耗网关额度。',
        },
        {
            'id': 'rotate',
            'label': '旋转与镜像翻转',
            'available': True,
            'kind': 'local_pillow',
            'status': 'available',
            'note': '本地 Pillow 任意角度旋转及水平/垂直翻转。',
        },
        {
            'id': 'split',
            'label': '网格切分 / 三联分割',
            'available': True,
            'kind': 'local_pillow',
            'status': 'available',
            'note': '本地切分 2×2、3×3、1×3、2×1 或三联图自动白缝切分。',
        },
        {
            'id': 'resize',
            'label': '基础尺寸缩放',
            'available': True,
            'kind': 'local_pillow',
            'status': 'available',
            'note': '仅常规 Lanczos 重采样，未接入 AI 超分模型。',
        },
        {
            'id': 'white_bg',
            'label': '白底净化 / 浅白底泛洪透明抠图',
            'available': True,
            'kind': 'local_pillow',
            'status': 'available',
            'note': '纯白色边缘连通泛洪处理，非 AI 语义抠图（复杂背景请改用图生图换底）。',
        },
        {
            'id': 'adjust',
            'label': '亮度/对比度/饱和度调整',
            'available': True,
            'kind': 'local_pillow',
            'status': 'available',
            'note': '本地 Pillow 调色预览与无损输出。',
        },
        {
            'id': 'composite_layers',
            'label': '图层叠合 / 画笔蒙版保存',
            'available': True,
            'kind': 'local_pillow',
            'status': 'available',
            'note': '支持在原图上涂抹选区蒙版或叠加前景图层并导出新参考资产。',
        },
        {
            'id': 'psd',
            'label': 'PSD 导入与单层 RGBA 导出',
            'available': True,
            'kind': 'local_pillow',
            'status': 'available',
            'note': '手写纯 Pillow + struct 读写单层 RGBA PSD，不依赖 psd-tools。',
        },
        {
            'id': 'assistant_ask',
            'label': 'AI 提示词润色 / Ask 助手',
            'available': ask_ready,
            'kind': 'gateway_chat',
            'status': 'available' if ask_ready else 'needs_config',
            'note': (
                f'已接入对话模型 {ask_model}；生图模式仅生成参数草案，须经人工确认出图。'
                if ask_ready
                else ask_reason
            ),
        },
        {
            'id': 'ai_upscale',
            'label': 'AI 高清超分放大',
            'available': False,
            'kind': 'unsupported',
            'status': 'unavailable',
            'note': '未接入独立 AI 超分模型（如 Real-ESRGAN）；请使用「基础尺寸缩放」或选择 2K/4K 档位重新生图。',
        },
        {
            'id': 'ai_segment',
            'label': 'AI 语义主体分割',
            'available': False,
            'kind': 'unsupported',
            'status': 'unavailable',
            'note': '未接入 SAM 语义分割模型；可用「画笔蒙版」「九宫格切分」或「浅白底泛洪抠图」替代。',
        },
        {
            'id': 'video_audio',
            'label': '云端视频 / 音频节点生成',
            'available': False,
            'kind': 'unsupported',
            'status': 'unavailable',
            'note': '自由生图画布不包含云端 i2v 或音频接口；短视频合成请前往视频工作台。',
        },
    ]

    return {
        'fake': vision.is_fake(),
        'gateway_ready': gen_ready,
        'gateway_reason': gen_reason,
        'assistant_ready': ask_ready,
        'assistant_model': ask_model,
        'assistant_reason': ask_reason,
        'online_gateways': sorted(cached.online_gateways) if cached else [],
        'operations': operations,
        'prompt_templates': BUILTIN_PROMPT_TEMPLATES,
    }
