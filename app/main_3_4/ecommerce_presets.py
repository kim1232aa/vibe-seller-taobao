"""E-commerce main/detail/SKU image preset templates (ported from OneMix_Fusion).

23 preset slots (15 main + 7 detail + 1 SKU), 4 visual styles, safe variable
interpolation. Pure data + regex helpers, no I/O.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import re
import threading
from typing import Any
import uuid

from app.config import VIBE_SELLER_DIR

STYLE_PRESETS_MAP: dict[str, str] = {
    '现代极简商业风': '纯净通透、白光微影、大师级单反质感',
    '暖阳轻奢侘寂风': '温暖斜阳、原木大理石台面、温馨居家',
    '生活场景实拍风': '真实居家、厨房操作台、绿植点缀',
    '高阶科技功能风': '侧逆光、微距微雕、突出吸水隔热科技',
}

STYLE_SCENE_MAP: dict[str, str] = {
    '现代极简商业风': '纯净通透极简商业台面',
    '暖阳轻奢侘寂风': '温暖斜阳原木大理石台面',
    '生活场景实拍风': '真实居家厨房操作台面（绿植点缀）',
    '高阶科技功能风': '侧逆光科技微雕商业台面',
}

TEMPLATE_VARIABLES: list[dict[str, str]] = [
    {'name': '{prod_name}', 'desc': '商品名称/识别提炼出的商品品类名'},
    {'name': '{style}', 'desc': '视觉风格设定'},
    {'name': '{selling_str}', 'desc': '核心卖点提炼与陈列字符串'},
    {'name': '{pain_test}', 'desc': '痛点与核心功能实测抓拍动作'},
    {'name': '{layers}', 'desc': '3D科技分层与内部材质结构解构'},
    {'name': '{props_str}', 'desc': '生活化比例参照物道具清单'},
    {'name': '{primary_scene}', 'desc': '核心主应用场景'},
    {'name': '{scenes_str}', 'desc': '次要延展场景列表'},
]


def _slot(
    slot_id: str, kind: str, index: int, title: str, desc: str, template: str
) -> dict[str, Any]:
    return {
        'slot_id': slot_id,
        'kind': kind,
        'index': index,
        'title': title,
        'desc': desc,
        'template': template,
    }


DEFAULT_PRESET_TEMPLATES: list[dict[str, Any]] = [
    _slot(
        'main_01', 'main', 1, '主图01_营销爆款首图',
        '极简纯净纯白高光商业台面，主体居中黄金分割微俯视，极具视觉冲击与品质感',
        '商业爆款轮播主图首图，产品主体居中占比75%-80%，纯净极简高光台面，{style}，'
        '{prod_name}立体通透，极致清爽干净，高点击率大片。'
        'Commercial e-commerce hero packshot, product occupying 75%-80% of frame, '
        'ultra-clean studio backdrop, centered golden ratio composition, soft diffused lighting, crystal clear details, premium flagship look.',
    ),
    _slot(
        'main_02', 'main', 2, '主图02_核心机能与细节特写',
        '微距特写展示核心功能与表面精工纹理，展现强大实用性能',
        '电影级微距质感特写镜头，对准{prod_name}表面特写，突出{selling_str}与精工细节纹理，'
        '晶莹微小水滴或生活化光泽点缀，高清晰微距摄影，凸显顶级实用工艺细节。'
        'Macro close-up commercial photography, sharp focus on product surface texture and {selling_str}, '
        'cinematic studio lighting, crisp micro-details, tactile appeal.',
    ),
    _slot(
        'main_03', 'main', 3, '主图03_精工品质与轮廓光',
        '工业设计匠心品质展示，侧逆光优雅勾勒轮廓线，立体层次分明',
        '工业设计匠心品质展示，商业高级光影，侧逆光优雅勾勒{prod_name}的轮廓线条与加厚边沿，'
        '{style}，立体层次分明，呈现结实耐用与精湛工艺。'
        'Industrial design craftsmanship showcase, subtle rim lighting outlining {prod_name} silhouette, '
        'dramatic side key light highlighting durability and build quality, 8k resolution.',
    ),
    _slot(
        'main_04', 'main', 4, '主图04_真实核心生活场景图',
        '真实高级居家生活实拍场景，自然生活化氛围烘托，突出百搭实用性',
        '真实高级生活实拍场景，{prod_name}自然融入{primary_scene}中，周围搭配{props_str}点缀，'
        '温暖阳光透过窗户倾泻，温馨高级生活氛围，展现百搭适用性。'
        'Authentic lifestyle photography, product naturally integrated in modern {primary_scene}, '
        'surrounded by tasteful props ({props_str}), warm natural daylight through window, cozy high-end atmosphere.',
    ),
    _slot(
        'main_05', 'main', 5, '主图05_多款规格与花色指南',
        '艺术商业陈列构图，展示多款花色/款式层叠自然陈列，呈现丰富视觉选择',
        '艺术商业陈列构图，展示{prod_name}多款不同色系与花纹款式优雅层叠陈列展示，'
        '色彩层次丰富典雅，高级柔光箱光效，展现全套款式魅力。'
        'Artistic commercial lineup arrangement, displaying {prod_name} variants and textures, '
        'professional catalog layout, studio softbox lighting.',
    ),
    _slot(
        'main_06', 'main', 6, '主图06_强力抗污易洁实测',
        '日常油污酱汁泼洒一擦即净，免洗打理优势，展现高耐污机能',
        '商业实测演示特写，{prod_name}表面污渍一擦即净实验瞬间，抹布轻拭即恢复如新，'
        '直观突出防油防污、免手洗省心耐打理特点，清晰微距实拍。'
        'Commercial wipe-clean stain resistance test demo, product surface effortlessly cleaned with cloth, '
        'crisp dynamic splash and wipe action, highlighting stain repellent and easy-care utility.',
    ),
    _slot(
        'main_07', 'main', 7, '主图07_防滑耐磨抓地测试',
        '底部精工防滑纹理与倾斜台面稳固展示，安全不移位，稳固抓地',
        '产品底部高密度防滑底纹特写展示，置于微倾斜的光滑台面上依然稳固抓地不滑移，'
        '展现严密贴合台面、安全防滑耐磨特性，特写细节分明。'
        'Commercial anti-slip grip test showcase, close-up of textured non-slip bottom layer, '
        'product securely staying on tilted smooth surface, rock solid stability.',
    ),
    _slot(
        'main_08', 'main', 8, '主图08_材质环保健康保障',
        '母婴级安全材质认证视觉，环保无异味，开袋即平，守护家人健康',
        '健康环保品质特写，纯净明亮自然光，{prod_name}材质天然安全环保无异味，'
        '绿植与纯净光影点缀，传递母婴级放心使用与高品质环保承诺。'
        'Eco-friendly non-toxic material showcase, clean bright aesthetic, green botanical leaf accent, '
        'conveying pure odorless safe material quality, soft daylight.',
    ),
    _slot(
        'main_09', 'main', 9, '主图09_厨房料理台场景实拍',
        '置于厨房操作台、水槽旁，吸水防溅实拍代入，洁净舒心',
        '现代极简开放式厨房实拍场景，{prod_name}平铺于水槽旁料理台面，'
        '摆放精致餐具与洗涤用具，防溅吸水，整洁有序的生活场景。'
        'Modern kitchen countertop lifestyle scene, product placed next to sink and prep station, '
        'kitchenware accents, clean and organized home aesthetic.',
    ),
    _slot(
        'main_10', 'main', 10, '主图10_餐桌茶台优雅应用',
        '茶歇、咖啡机台面搭配，提升居家轻奢仪式感，隔热防烫',
        '优雅咖啡吧台与下午茶餐桌实拍，{prod_name}上放置手冲咖啡壶与雅致咖啡杯，'
        '温暖侧逆光营造慢生活格调，突出隔热防烫与装饰美学。'
        'Elegant coffee bar and tea table lifestyle shot, artisanal coffee dripper and porcelain mug on {prod_name}, '
        'warm ambient lighting, cozy morning mood, heat-resistant and stylish.',
    ),
    _slot(
        'main_11', 'main', 11, '主图11_浴室洗漱台防滑速干',
        '卫生间洗手台面洗漱积水速干场景，告别潮湿异味',
        '高级现代浴室洗手池台面场景，{prod_name}放置于洗漱盆旁，'
        '摆放洗手液与护肤品，台面清爽干爽无积水残留，明亮通透轻奢风。'
        'Luxury bathroom vanity countertop setting, product placed beside washbasin with skincare bottles, '
        'dry clean surface without water stains, airy spa atmosphere.',
    ),
    _slot(
        'main_12', 'main', 12, '主图12_多尺寸全规格比例参考',
        '多款常用尺寸与真实生活道具对比，空间尺寸选购指南',
        '全尺寸规格视觉参考图，俯视角度展示{prod_name}不同常规与加长尺寸对比，'
        '搭配日常常见物品直观呈现长宽比例，布局清晰整齐有序。'
        'Product size and dimension scale guide, flat lay overhead view showing different size options of {prod_name}, '
        'with clear spatial proportions and neat graphic arrangement.',
    ),
    _slot(
        'main_13', 'main', 13, '主图13_正品防伪与工匠细节',
        '包边缝线、切边微距特写，无毛刺高密质感，匠心精工',
        '极致精工边缘细节特写镜头，微距展示{prod_name}的平整圆弧边角与防毛边工艺，'
        '超清质感呈现工匠级品质与真材实料。'
        'Precision craftsmanship edge detail close-up, sharp macro of smooth rounded corner and neat seam edge, '
        'flawless finishing, high-end build quality.',
    ),
    _slot(
        'main_14', 'main', 14, '主图14_全屋多场景矩阵合集',
        '多空间多角度合成陈列，一垫多用超高性价比',
        '全屋多功能场景矩阵视觉展示，呈现{prod_name}在厨房、餐桌、浴室、茶台各空间中的全能适用性，'
        '构图和谐大气，突出高性价比与一物多用。'
        'Multi-scene home lifestyle montage, showcasing versatility of {prod_name} across multiple living spaces, '
        'harmonious multi-angle composition, comprehensive utility appeal.',
    ),
    _slot(
        'main_15', 'main', 15, '主图15_活动大促与售后保障',
        '官方正品保障视觉，破损包赔、急速发货，打消购物顾虑',
        '高品质电商售后与信赖保障视觉，{prod_name}主体搭配精美加厚环保礼盒包装，'
        '纯净高级背景，突出正品保障、极速发货与无忧退换承诺。'
        'Premium quality assurance and packaging presentation, {prod_name} with elegant eco-friendly box packaging, '
        'clean studio backdrop, conveying reliability and top-tier customer satisfaction.',
    ),
    _slot(
        'detail_01', 'detail', 1, '详情01_海报头图震撼大片',
        '详情页第一屏视觉海报，预留35%顶部文案安全区，奠定高端爆款基调',
        '电商详情页首屏视觉海报，专业商业广告排版构图，顶部预留35%纯净留白空间方便文字排版，'
        '{primary_scene}环境中，{prod_name}主体大气陈列居中微俯视，质感极其细腻通透。'
        'Professional e-commerce product detail page header infographic poster, '
        'clean solid negative space at the top 35% for typography placement, bold product-centric composition in {primary_scene}, '
        'commercial advertising photography, studio lighting, hyper-realistic 8k.',
    ),
    _slot(
        'detail_02', 'detail', 2, '详情02_核心机能实测与对比',
        '商业级产品实测与痛点对比海报，微距抓拍瞬间，直击买家焦虑',
        '商业级产品实测与痛点对比演示海报：{pain_test}。'
        '微距高速商业摄影抓拍动态瞬间，左右对比或实验测评视觉质感，凸显远超普通竞品的顶级性能。'
        'Commercial action-test demonstration infographic poster, split comparison visual layout, '
        'macro high-speed commercial shot showing dynamic performance test ({pain_test}), '
        'clear visual contrast of superior performance, lab-test proof aesthetic, ultra-sharp detail.',
    ),
    _slot(
        'detail_03', 'detail', 3, '详情03_科技结构与材质3D解构',
        '高科技3D立体爆炸图与材质剖面解构，45度轴测透视，悬浮多层结构清晰拆解',
        '高科技3D立体爆炸图与材质剖面解构，45度轴测透视，悬浮多层结构清晰拆解：{layers}。'
        '商业科技影棚光影，微观细节与精湛工艺完美展现。'
        'High-tech 3D exploded diagram and cross-section material breakdown, '
        'floating multi-layer structure showing {layers}, isometric 45-degree cutaway view, '
        'microscopic technical detail, sleek commercial studio lighting.',
    ),
    _slot(
        'detail_04', 'detail', 4, '详情04_一擦即净防污清洁演示',
        '商业级防污抗油实测切片，泼洒酱汁水渍轻擦即净对比，打理极度省心',
        '商业级防污清洁展示海报切片，上方预留排版空间，高清抓拍{prod_name}表面污渍被湿抹布轻松擦除的对比效果，'
        '纳米抗污层不渗水不留痕，一擦即干，质感清爽利落。'
        'Commercial infographic slice demonstrating stain resistance and effortless cleaning, '
        'before-and-after split or wiping action on {prod_name}, impervious surface, ultra-crisp studio lighting.',
    ),
    _slot(
        'detail_05', 'detail', 5, '详情05_全屋多场景融入体验',
        '现代轻奢居家实拍大片，全屋各处自然融入，百搭日常格调',
        '现代轻奢全屋居家场景切片大片，电影级质感，{prod_name}自然融入{primary_scene}及{scenes_str}等不同家庭角落，'
        '自然斜阳漫射光，营造温馨舒适的生活方式代入感。'
        'Lifestyle experiential detail poster, {prod_name} seamlessly styled in {primary_scene} and {scenes_str}, '
        'soft architectural sunlight, aesthetic interior design ambiance, warm cozy home feeling.',
    ),
    _slot(
        'detail_06', 'detail', 6, '详情06_全场景矩阵与规格指南',
        '商业产品规格指南与真实生活空间搭配海报，正交俯视排版，带真实比例参照物',
        '商业产品规格指南与真实生活空间搭配海报，正交俯视平面排版，'
        '清晰展示{prod_name}与常见参照物（{props_str}）的比例关系，并在{scenes_str}等多场景中自然融入展示。'
        'Commercial product dimension and lifestyle scale guide poster, top-down isometric flat lay, '
        'showcasing {prod_name} alongside realistic scale reference items ({props_str}), '
        'authentic home environment in {primary_scene}, clean geometric spatial layout.',
    ),
    _slot(
        'detail_07', 'detail', 7, '详情07_权威质检与无忧售后保障',
        '环保质检认证报告、加厚抗震包装、无忧退换贴心保障',
        '电商详情页尾部信赖与品质背书切片，{prod_name}精美包装开盒展示，'
        '搭配环保安全认证印章视觉，纯净高端极简白光背景，传递品质保证与贴心售后保障。'
        'Commercial product trust and customer satisfaction closing poster, '
        'premium packaging presentation with quality badge accents, pristine studio lighting, reassuring and professional.',
    ),
    _slot(
        'sku_01', 'sku', 1, 'SKU_01_经典花色规格图',
        '1:1 正方形纯净平铺白底SKU图，正面无遮挡，真实还原花色材质与尺寸比例',
        '电商平台官方标准SKU规格图，1:1正方形构图，纯净极简纯白无杂物背景，'
        '{prod_name}完整正面平铺展示，真实还原花色纹理与{selling_str}细节，'
        '均匀无死角柔光照明，无透视畸变，真实质感，完美适配SKU属性图展示。'
        'Commercial e-commerce SKU product variant packshot, 1:1 square ratio, pure solid white background, '
        'product completely visible and centered, flat front-facing display, accurate color and texture reproduction of {prod_name}, '
        'soft studio daylight, high contrast, clean cut-out aesthetic.',
    ),
]


logger = logging.getLogger(__name__)
_preset_file_lock = threading.RLock()
PRESET_PROMPTS_FILE = (
    Path(VIBE_SELLER_DIR) / 'data' / 'studio' / 'studio_preset_prompts.json'
)


def _read_custom_overrides() -> dict[str, Any]:
    with _preset_file_lock:
        if not PRESET_PROMPTS_FILE.is_file():
            return {}
        try:
            data = json.loads(PRESET_PROMPTS_FILE.read_text(encoding='utf-8'))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError) as exc:
            logger.warning('读取自定义提示词覆盖文件失败: %s', exc)
            return {}


def _write_custom_overrides(data: dict[str, Any]) -> None:
    with _preset_file_lock:
        PRESET_PROMPTS_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp_file = PRESET_PROMPTS_FILE.with_suffix(
            f'.tmp.{os.getpid()}.{uuid.uuid4().hex[:6]}'
        )
        try:
            with tmp_file.open('w', encoding='utf-8') as handle:
                json.dump(data, handle, ensure_ascii=False, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_file, PRESET_PROMPTS_FILE)
        except Exception:
            if tmp_file.exists():
                tmp_file.unlink(missing_ok=True)
            raise


def load_preset_templates() -> list[dict[str, Any]]:
    custom_map = _read_custom_overrides()
    res: list[dict[str, Any]] = []
    builtin_ids = set()
    for item in DEFAULT_PRESET_TEMPLATES:
        slot_id = item['slot_id']
        builtin_ids.add(slot_id)
        copied = dict(item)
        copied['default_template'] = item['template']
        override_val = custom_map.get(slot_id)
        if isinstance(override_val, dict) and 'template' in override_val:
            copied['template'] = override_val['template']
            copied['is_custom'] = True
            for key in ('title', 'desc'):
                if key in override_val:
                    copied[key] = override_val[key]
        elif isinstance(override_val, str):
            copied['template'] = override_val
            copied['is_custom'] = True
        else:
            copied['is_custom'] = False
        res.append(copied)

    for slot_id, override_val in custom_map.items():
        if slot_id in builtin_ids:
            continue
        if isinstance(override_val, dict):
            tmpl = override_val.get('template', '')
            res.append({
                'slot_id': slot_id,
                'kind': override_val.get('kind', 'main'),
                'index': override_val.get('index', len(res) + 1),
                'title': override_val.get('title', slot_id),
                'desc': override_val.get('desc', '自定义卡位'),
                'template': tmpl,
                'default_template': tmpl,
                'is_custom': True,
            })
        elif isinstance(override_val, str):
            res.append({
                'slot_id': slot_id,
                'kind': 'main',
                'index': len(res) + 1,
                'title': slot_id,
                'desc': '自定义卡位',
                'template': override_val,
                'default_template': override_val,
                'is_custom': True,
            })
    return res


def save_preset_prompt(
    slot_id: str,
    new_template: str,
    kind: str = 'main',
    index: int | None = None,
    title: str | None = None,
    desc: str | None = None,
) -> dict[str, Any]:
    custom_map = _read_custom_overrides()
    existing_entry = custom_map.get(slot_id, {})
    if not isinstance(existing_entry, dict):
        existing_entry = (
            {'template': existing_entry} if isinstance(existing_entry, str) else {}
        )
    entry: dict[str, Any] = {
        **existing_entry,
        'template': new_template.strip(),
        'kind': kind or existing_entry.get('kind', 'main'),
    }
    if index is not None:
        entry['index'] = index
    if title:
        entry['title'] = title
    if desc:
        entry['desc'] = desc
    custom_map[slot_id] = entry
    _write_custom_overrides(custom_map)
    for item in load_preset_templates():
        if item['slot_id'] == slot_id:
            return item
    return {
        'slot_id': slot_id,
        'kind': entry.get('kind', 'main'),
        'index': entry.get('index', 1),
        'title': entry.get('title', slot_id),
        'desc': entry.get('desc', ''),
        'template': new_template.strip(),
        'default_template': new_template.strip(),
        'is_custom': True,
    }


def save_preset_prompts_batch(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    custom_map = _read_custom_overrides()
    for item in items:
        sid = (item.get('slot_id') or '').strip()
        tmpl = (item.get('template') or '').strip()
        if not sid or not tmpl:
            continue
        existing_entry = custom_map.get(sid, {})
        if not isinstance(existing_entry, dict):
            existing_entry = (
                {'template': existing_entry} if isinstance(existing_entry, str) else {}
            )
        entry: dict[str, Any] = {**existing_entry, 'template': tmpl}
        for key in ('kind', 'index', 'title', 'desc'):
            if item.get(key):
                entry[key] = item[key]
        custom_map[sid] = entry
    _write_custom_overrides(custom_map)
    return load_preset_templates()


def reset_preset_prompt(slot_id: str | None = None) -> str | None:
    custom_map = _read_custom_overrides()
    if slot_id and slot_id != 'all':
        if slot_id in custom_map:
            del custom_map[slot_id]
            _write_custom_overrides(custom_map)
        for item in DEFAULT_PRESET_TEMPLATES:
            if item['slot_id'] == slot_id:
                return item['template']
        return None
    with _preset_file_lock:
        PRESET_PROMPTS_FILE.unlink(missing_ok=True)
    return None


def list_presets(kind: str | None = None) -> list[dict[str, Any]]:
    """Return preset slots, optionally filtered by kind (main/detail/sku)."""
    presets = load_preset_templates()
    if not kind:
        return presets
    return [item for item in presets if item['kind'] == kind]


def get_preset(slot_id: str) -> dict[str, Any] | None:
    for item in load_preset_templates():
        if item['slot_id'] == slot_id:
            return item
    return None


def build_style_directive(style: str) -> str:
    s = (style or '').strip()
    if not s:
        return ''
    desc = STYLE_PRESETS_MAP.get(s, '')
    desc_str = f'：{desc}' if desc else ''
    return (
        f'【拍摄风格最高优先约束：画面光线、色调、台面材质与环境氛围必须优先严格使用「{s}{desc_str}」，'
        '如与其它描述存在风格冲突，一律以该拍摄风格为准】'
    )


def strip_style_directive(text: str) -> str:
    if not text:
        return ''
    cleaned = re.sub(r'【拍摄风格最高优先约束：[^】]*】', '', text)
    cleaned = re.sub(r'[，,]\s*[，,]+', '，', cleaned)
    cleaned = re.sub(r'[。.]\s*[，,]+', '。', cleaned)
    cleaned = re.sub(r'[，,]\s*[。.]+', '。', cleaned)
    cleaned = re.sub(r'^[，,\s]+', '', cleaned)
    cleaned = re.sub(r'[，,\s]+$', '', cleaned)
    return cleaned.strip()


def apply_style_to_prompt(prompt: str, style: str, kind: str = 'main') -> str:
    cleaned = strip_style_directive(prompt)
    s = (style or '').strip()
    if not s or kind == 'sku':
        return cleaned
    directive = build_style_directive(s)
    if not directive or directive in cleaned:
        return cleaned
    return f'{cleaned} {directive}'


def render_template(tmpl: str, ctx: dict[str, Any]) -> str:
    rendered = tmpl
    for k, v in ctx.items():
        rendered = rendered.replace('{' + k + '}', '' if v is None else str(v))
    return rendered


def clean_and_render_placeholders(
    tmpl: str, ctx: dict[str, Any] | None = None, **kwargs: Any
) -> str:
    """Render ``{var}`` placeholders, then strip leftovers and stray commas."""
    merged_input: dict[str, Any] = {}
    if ctx:
        merged_input.update({k: v for k, v in ctx.items() if v is not None})
    merged_input.update({k: v for k, v in kwargs.items() if v is not None})

    raw_style = merged_input.get('style', merged_input.get('preset_style', ''))
    style_str = str(raw_style).strip() if raw_style is not None else ''
    if style_str and style_str in STYLE_PRESETS_MAP:
        style_val = f'{style_str}（{STYLE_PRESETS_MAP[style_str]}）'
        primary_scene_default = STYLE_SCENE_MAP.get(style_str, '商业静物台面')
    elif style_str:
        style_val = style_str
        primary_scene_default = STYLE_SCENE_MAP.get(style_str, '商业静物台面')
    else:
        style_val = ''
        primary_scene_default = '商业静物台面'

    full_ctx: dict[str, str] = {
        'prod_name': '商品',
        'style': style_val,
        'selling_str': '精工品质、实用耐磨、防滑降噪',
        'pain_test': '生活实测抓拍，耐用抗污一擦即净',
        'layers': '多层高密度加厚复合微孔结构',
        'props_str': '生活水杯、精致咖啡器具',
        'primary_scene': primary_scene_default,
        'scenes_str': '茶水吧台、生活操作台',
    }
    if merged_input.get('product_name'):
        full_ctx['prod_name'] = str(merged_input['product_name'])
    if merged_input.get('selling_points'):
        sp = merged_input['selling_points']
        full_ctx['selling_str'] = (
            '、'.join(str(x) for x in sp) if isinstance(sp, list) else str(sp)
        )
    for k, v in merged_input.items():
        if k not in ('style', 'preset_style') and v is not None:
            full_ctx[k] = str(v)

    rendered = render_template(tmpl, full_ctx)
    rendered = re.sub(r'\{[a-zA-Z0-9_]+\}', '', rendered)
    rendered = re.sub(r'[，,]\s*[，,]+', '，', rendered)
    rendered = re.sub(r'[。.]\s*[，,]+', '。', rendered)
    rendered = re.sub(r'[，,]\s*[。.]+', '。', rendered)
    rendered = re.sub(r'^[，,\s]+', '', rendered)
    rendered = re.sub(r'[，,\s]+$', '', rendered)
    return rendered.strip()


def render_preset(
    slot_id: str, ctx: dict[str, Any] | None = None, **kwargs: Any
) -> str:
    """Render one preset by id; raise ``KeyError`` for unknown slots."""
    preset = get_preset(slot_id)
    if preset is None:
        raise KeyError(f'unknown preset slot: {slot_id}')
    return clean_and_render_placeholders(preset['template'], ctx, **kwargs)
