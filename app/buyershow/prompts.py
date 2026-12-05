"""Buyer-show visual reverse engineering and triptych generation prompts."""

from __future__ import annotations

import json
import re
from typing import Any

IDENTIFY_PRODUCT_SYSTEM_PROMPT = """你是一个电商商品特征识别与视觉归类专家。
请仔细观察附带的【商家待售商品实物参考图】（结合商品分类/规格参考信息），对该商品进行准确的物理属性归类与日常使用场景定义。

【核心原则】
1. 观察的是商品本身，必须忠实于图片的物理形态、材质结构、真实比例与工艺特征。
2. 严禁输出空泛虚浮的营销促销词、爆款广告词（禁止输出如“热销推荐”、“爆款必买”、“品质保证”、“精美奢华”等废话）。
3. 输出格式要求：必须严格输出以下标准的 JSON 格式，不得包含任何多余解说文本：

```json
{
  "category": "物品归类（推荐二级大类，如：家居布艺/吸水垫、服装服饰/上衣裤装、口腔洗护/牙刷、鞋袜配饰/袜子、日用百货/收纳、3C数码配件）",
  "name": "具体商品名称与物理形态/尺寸描述（如：蒂芙尼绿松花厨房台面吸水垫（约40×50cm 扁平长方形软垫））",
  "usage": "这是用来做什么的、日常生活里正常人怎么用怎么摆（如：平铺放置于厨房台面、水槽旁或咖啡机下吸水防溅，表面可自然摆放水杯厨具）"
}
```"""

REVERSE_SYSTEM_PROMPT = """你是一个专业的电商买家秀与视觉提示词反推专家。
请仔细观察用户上传的真实买家秀图片，反推出新的生图提示词。

请严格按照以下结构输出详细拆解：

原始买家秀图片拆解报告
- 图片类型：
- 主体类型：
- 主体在画面中的位置：
- 主体占画面比例：
- 拍摄距离：
- 环境装修风格：
- 环境整洁程度：
- 背景生活物品：
- 环境整体氛围：
- 拍摄视角：
- 相机高度：
- 拍摄方向：
- 拍摄角度：
- 镜头距离：
- 是否第一人称视角：
- 构图类型：
- 产品摆放方式：
- 画面是否倾斜：
- 是否存在局部遮挡：
- 是否存在边缘裁切：
- 光线强弱：
- 光线均匀程度：
- 阴影特点：
- 整体曝光：
- 设备质感：
- 清晰度：
- 锐度：
- 噪点：
- 颗粒感：
- 局部模糊：
- 景深：
- 手机直出感：
- 主色调：
- 环境色温：
- 饱和度：
- 对比度：
- 白平衡：
- 是否存在色偏：
- 整体色彩氛围：
- 拍摄风格关键词：
- 画质风格关键词：

【反推动态生图提示词】
- 中文场景提示词：
- 英文生图Prompt："""


def clean_markdown_stars(text: str) -> str:
    """Strip markdown bold/bullet markers and leading punctuation."""
    if not text:
        return ''
    cleaned = str(text).replace('**', '').replace('__', '')
    cleaned = re.sub(r'^[\*\s:：\-•]+|[\*\s]+$', '', cleaned)
    return cleaned.strip()


def parse_product_identification_json(text: str) -> dict[str, str]:
    """Extract {category, name, usage} from JSON, fenced JSON, or key-value text."""
    if not text:
        return {'category': '', 'name': '', 'usage': ''}

    def _from_dict(data: dict[str, Any]) -> dict[str, str]:
        return {
            'category': clean_markdown_stars(str(data.get('category', ''))),
            'name': clean_markdown_stars(str(data.get('name', ''))),
            'usage': clean_markdown_stars(str(data.get('usage', ''))),
        }

    for candidate in (
        text.strip(),
        *(
            m.group(1)
            for m in re.finditer(
                r'```(?:json)?\s*(\{.*?\})\s*```', text, re.DOTALL
            )
        ),
        *(m.group(1) for m in re.finditer(r'(\{.*\})', text, re.DOTALL)),
    ):
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return _from_dict(parsed)
        except ValueError:
            continue

    def _extract_field(keys_pat: str) -> str:
        m_q = re.search(
            rf'"?(?:{keys_pat})"?\s*[:：]\s*"((?:[^"\\]|\\.)*)"',
            text,
            re.DOTALL,
        )
        if m_q:
            return m_q.group(1).replace('\\"', '"').strip()
        m_u = re.search(rf'"?(?:{keys_pat})"?\s*[:：]\s*([^\n\r\}}]+)', text)
        if m_u:
            return m_u.group(1).strip().rstrip(',').strip()
        return ''

    return {
        'category': clean_markdown_stars(
            _extract_field(r'category|物品归类|归类')
        ),
        'name': clean_markdown_stars(
            _extract_field(r'name|商品名称与形态|商品名称|名称')
        ),
        'usage': clean_markdown_stars(
            _extract_field(r'usage|用途与摆放方式|用途与真实摆放方式|用途')
        ),
    }


def parse_all_report_fields(report_text: str) -> dict[str, str]:
    """Parse bulleted Chinese visual analysis report into a flat dict."""
    data: dict[str, str] = {}
    last_empty_key: str | None = None
    for raw_line in report_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        m_item = re.match(r'^(?:[-*•]|\d+[\.\、])\s*(.*)$', line)
        if not m_item:
            if last_empty_key and not line.startswith(('【', '#')):
                clean_v = clean_markdown_stars(line)
                if clean_v:
                    prev = data.get(last_empty_key, '')
                    data[last_empty_key] = (
                        f'{prev}；{clean_v}' if prev else clean_v
                    )
            last_empty_key = None
            continue

        content_part = m_item.group(1).strip()
        m_kv = re.match(
            r'^\*{0,2}([\u4e00-\u9fa5a-zA-Z0-9_\s]+?)\*{0,2}\s*[:：]\s*(.*)$',
            content_part,
        )
        if not m_kv:
            last_empty_key = None
            continue

        key = clean_markdown_stars(m_kv.group(1))
        val = clean_markdown_stars(m_kv.group(2))
        if not key:
            continue
        data[key] = val
        is_indented = raw_line.startswith(('  ', '\t'))
        if not val and not is_indented:
            last_empty_key = key
        elif is_indented and last_empty_key and val:
            prev = data.get(last_empty_key, '')
            sub_item = f'{key}：{val}'
            data[last_empty_key] = f'{prev}；{sub_item}' if prev else sub_item
        else:
            last_empty_key = None
    return data


def parse_reverse_result(
    full_text: str,
    *,
    conversation_id: str = '',
    message_id: str = '',
    reverse_token_id: str = '',
) -> dict[str, Any]:
    """Parse raw visual reverse-engineering text into structured fields."""
    all_fields = parse_all_report_fields(full_text)

    prompt_en = ''
    m_en = re.search(
        r'(?:英文生图Prompt|英文生图 Prompt|英文提示词)\s*[:：]?\s*'
        r'(?:<WritingBlock[^>]*>)?(.*?)(?:</WritingBlock>|\n\n-|\n##|\Z)',
        full_text,
        re.DOTALL,
    )
    if m_en:
        prompt_en = m_en.group(1).strip()
    if not prompt_en or len(prompt_en) < 30:
        en_blocks = re.findall(
            r'[A-Za-z][A-Za-z0-9\s,.\-—–\'"\(\):;%]{50,}', full_text
        )
        prompt_en = (
            max(en_blocks, key=len).strip()
            if en_blocks
            else 'Authentic candid smartphone buyer review photo'
        )
    prompt_en = re.sub(r'</?WritingBlock[^>]*>', '', prompt_en).strip()

    prompt_cn = ''
    m_cn = re.search(
        r'(?:中文场景提示词|中文提示词)\s*[:：]?\s*'
        r'(?:<WritingBlock[^>]*>)?(.*?)(?:</WritingBlock>|\n-|\n##|\n【|\n英文|\Z)',
        full_text,
        re.DOTALL,
    )
    if m_cn:
        prompt_cn = m_cn.group(1).strip()
    if not prompt_cn:
        prompt_cn = full_text.strip()[:200]
    prompt_cn = re.sub(r'</?WritingBlock[^>]*>', '', prompt_cn).strip()

    main_color = clean_markdown_stars(all_fields.get('主色调', ''))
    if not main_color or main_color in ('**', '*', ''):
        m_col = re.search(
            r'(?:主色调|颜色|色彩)\s*[:：]\s*([^\n\r]+)', full_text
        )
        if m_col:
            main_color = clean_markdown_stars(m_col.group(1))
    if main_color in ('**', '*'):
        main_color = ''

    return {
        'raw_report': full_text,
        'fields': all_fields,
        'main_color': main_color,
        'scene_prompt_cn': prompt_cn,
        'scene_prompt_en': prompt_en,
        'conversation_id': conversation_id,
        'message_id': message_id,
        'token_id': reverse_token_id,
    }


def build_product_identity_section(
    product_profile: dict[str, Any] | None = None,
) -> str:
    """Build highest-priority product identity constraint (exact OneMix semantics)."""
    if not isinstance(product_profile, dict):
        return ''
    if not bool(product_profile.get('enabled', False)):
        return ''
    category = str(product_profile.get('category', '')).strip()
    name = str(product_profile.get('name', '')).strip()
    usage = str(product_profile.get('usage', '')).strip()
    if not category and not name and not usage:
        return ''

    lines = [
        '【最高优先级：商家商品真实物理身份与品类定义约束】',
        '生图模型必须100%严格遵循以下商家商品的真实品类、物理形态、材质软硬与日常正常使用逻辑，'
        '严禁画错商品品类或生成违背物理常识的不合理比例：',
    ]
    if category:
        lines.append(f'- 物品归类：{category}')
    if name:
        lines.append(f'- 商品名称与形态：{name}')
    if usage:
        lines.append(f'- 用途与真实摆放方式：{usage}')

    lines.append(
        '- 强制优先级声明：若上下文场景描述中的旧主体类型、旧材质属性或旧摆放方式与上述商品定义发生冲突，'
        '无条件以上述品类定义及附带的商家商品参考图为唯一最高准则！原买家秀仅供复用手机原相机拍摄质感、'
        '环境光线、自然角度与生活化氛围。若原买家秀中的背景载体（如桌面/地面/床铺）明显不符合本商品的日常使用常识，'
        '允许模型在保持生活化实拍质感的前提下进行符合生活常理的自然微调。'
        '严禁生成任何商品标签文字、促销标语、水印或商业广告精修感。'
    )
    return '\n' + '\n'.join(lines) + '\n'


def build_triptych_prompt(
    reverse_info: dict[str, Any],
    *,
    custom_extra: str = '',
    product_profile: dict[str, Any] | None = None,
) -> str:
    """Assemble the 27:16 seamless 3-frame prompt restoring all ~40 OneMix fields."""
    fields = dict(reverse_info.get('fields') or {})
    if not fields and reverse_info.get('raw_report'):
        fields = parse_all_report_fields(str(reverse_info['raw_report']))

    scene_cn = str(reverse_info.get('scene_prompt_cn') or '').strip()
    extra_rule = (
        f'\n[用户附加要求]\n{custom_extra.strip()}\n'
        if custom_extra.strip()
        else ''
    )
    product_section = build_product_identity_section(product_profile)

    env_style = fields.get('环境装修风格') or '普通现代室内办公或居家环境'
    env_clean = fields.get('环境整洁程度') or '生活化随意放置，保留日常使用痕迹'
    env_items = fields.get('背景生活物品') or '桌面周围真实生活物品与设备'
    env_props = fields.get('辅助道具') or ''
    env_elements = (
        fields.get('其他自然入镜元素') or '桌面边缘、地面与自然生活细节'
    )
    env_vibe = fields.get('环境整体氛围') or '普通居家办公生活化真实氛围'

    cam_view = fields.get('拍摄视角') or '近距离斜俯拍'
    cam_height = fields.get('相机高度') or '较低俯拍高度'
    cam_dir = fields.get('拍摄方向') or '从上方朝斜下方拍摄'
    cam_angle = fields.get('拍摄角度') or '斜俯拍约35-50度'
    cam_dist = fields.get('拍摄距离') or '近距离手持拍摄'
    cam_lens = fields.get('镜头距离') or '近景特写'
    cam_fpv = fields.get('是否第一人称视角') or '是，日常手持手机随手拍摄视角'

    comp_type = fields.get('构图类型') or '自然散落式构图'
    comp_pos = fields.get('主体在画面中的位置') or '中央及主要视觉区域'
    comp_ratio = fields.get('主体占画面比例') or '约65%-75%'
    comp_place = (fields.get('产品摆放方式') or '').strip()
    if not comp_place:
        sub_parts = [
            f'{k}：{fields[k]}'
            for k in ('左侧', '中间', '右侧')
            if fields.get(k)
        ]
        comp_place = (
            '；'.join(sub_parts)
            if sub_parts
            else '自然摆放或呈现，贴合真实生活使用状态与物理材质纹理'
        )
    comp_tilt = fields.get('画面是否倾斜') or '轻微透视倾斜，非严格水平'
    comp_occl = (
        fields.get('是否存在局部遮挡') or '存在自然局部遮挡或物品前后错落'
    )
    comp_crop = fields.get('是否存在边缘裁切') or '存在边缘自然延伸裁切'

    light_power = fields.get('光线强弱') or '普通室内环境光'
    light_uniform = (
        fields.get('光线均匀程度') or '中等均匀，物体表面或边角处有自然明暗反差'
    )
    light_shadow = fields.get('阴影特点') or '自然柔和阴影，保留暗部层次'
    light_exp = fields.get('整体曝光') or '略微偏暗或自然室内曝光'

    tex_device = fields.get('设备质感') or '普通智能手机拍摄质感'
    tex_clarity = fields.get('清晰度') or '中等偏高，表面材质纹理基本清晰'
    tex_sharp = fields.get('锐度') or '中等自然锐度，无过度锐化'
    tex_noise = fields.get('噪点') or '存在轻微数字噪点'
    tex_grain = fields.get('颗粒感') or '轻微真实颗粒感'
    tex_blur = fields.get('局部模糊') or '边缘有微弱模糊'
    tex_dof = fields.get('景深') or '真实手机自然景深'
    tex_raw = (
        fields.get('手机直出感') or '非常明显，无滤镜、无磨皮、无商业后期精修'
    )

    col_main = (
        fields.get('主色调')
        or '自然室内生活色调（商品本身颜色与图案严格以附带的商品参考图为准）'
    )
    col_temp = fields.get('环境色温') or '中性略偏冷'
    col_sat = fields.get('饱和度') or '整体低饱和度'
    col_contrast = fields.get('对比度') or '中等对比度'
    col_wb = fields.get('白平衡') or '基本中性'
    col_cast = fields.get('是否存在色偏') or '无严重偏色，自然色调'
    col_vibe = fields.get('整体色彩氛围') or '朴素真实生活色彩'

    kw_shoot = (
        fields.get('拍摄风格关键词')
        or '普通消费者实拍、居家桌面、随手拍、自然铺放、近距离展示、斜俯拍、非专业摆拍、生活化记录、无滤镜'
    )
    kw_qual = (
        fields.get('画质风格关键词')
        or '手机原相机直出、轻微噪点、自然颗粒、真实材质纹理、非商业精修、轻微透视畸变'
    )

    return f"""【全局画幅规范】
超宽横向全景图，画幅比例严格锁定为 27:16（推荐分辨率 1629×965 或对应 27:16 比例）。

【核心构图约束：横向并列 3 个 9:16 竖版商家场景素材】
整张 27:16 画布必须在同一真实生活场景中，由左至右横向无缝并列呈现 3 张独立的 9:16 手机随手拍竖版照片。：

- 环境与背景：装修风格：{env_style}；整洁程度：{env_clean}；背景物品：{env_items}；道具与自然入镜元素：{env_props}，{env_elements}；环境整体氛围：{env_vibe}。
- 视角与机位：拍摄视角：{cam_view}；相机高度：{cam_height}；拍摄角度与方向：{cam_angle}，{cam_dir}；拍摄距离：{cam_dist}，{cam_lens}；第一人称视角：{cam_fpv}。
- 构图与摆放：构图类型：{comp_type}；主体位置与比例：{comp_pos}，{comp_ratio}；摆放方式：{comp_place}；生活化瑕疵：透视倾斜：{comp_tilt}，局部遮挡：{comp_occl}，边缘裁切：{comp_crop}。
- 光影与曝光：光线强弱：{light_power}；光线均匀度：{light_uniform}；阴影特征：{light_shadow}；整体曝光：{light_exp}。
- 画质与相机质感：设备质感：{tex_device}；手机直出感：{tex_raw}；锐度：{tex_sharp}；清晰度：{tex_clarity}；噪点：{tex_noise}；颗粒感：{tex_grain}；局部模糊：{tex_blur}；景深：{tex_dof}。
- 环境色彩与色调：主色调参考：{col_main}；环境色温：{col_temp}；饱和度：{col_sat}；对比度：{col_contrast}；白平衡：{col_wb}；偏色情况：{col_cast}；色彩氛围：{col_vibe}（注：仅复用环境光影色温，商品本身颜色与图案必须100%以附带的商品参考图为准，严禁沿用反推文本中的旧商品颜色）。
- 风格关键词：拍摄风格：{kw_shoot}；画质风格：{kw_qual}。

【动态场景提示词（仅提取场景环境、拍摄角度与光影氛围，忽略其中对旧商品颜色/款式的描述）】
{scene_cn}

1. 【左格画面（宽度 0 ~ 1/3）】：生成商家商品的场景素材（展示附带参考图中的商品）
2. 【中格画面（宽度 1/3 ~ 2/3）】：生成商家商品的场景素材（展示附带参考图中的商品）
3. 【右格画面（宽度 2/3 ~ 1）】：生成商家商品的场景素材（展示附带参考图中的商品）

【商品手机实拍质感强制约束】
商品必须呈现商家使用智能手机自然拍摄的质感，商品与周围环境必须处于同一摄影系统、同一光线环境中，严禁出现商品精修、背景随手拍的割裂感。
1. 商品表面质感：保留真实材料的物理纹理、材质肌理（如织物纤维/塑料陶瓷光泽/金属磨砂等）、细微凹凸、真实反光和自然使用痕迹。禁止表面过度光滑、塑料化、磨皮化和3D渲染质感。
2. 商品光影：商品必须接受现场真实环境光照，光线方向、亮度、色温与地面和背景完全一致。保留自然投影、接触阴影、局部明暗变化和轻微曝光不均。
3. 手机镜头成像：模拟普通智能手机原相机拍摄，采用真实手机镜头的成像特点，保留轻微广角透视畸变、自然锐度、适度景深、轻微数字噪点和局部细节柔化。
4. 商品细节：商品不需要每个细节都像专业微距摄影一样清晰。允许出现轻微对焦误差、边缘柔化、自然反光和局部细节损失，呈现真实手机拍摄的成像效果。
5. 商品与环境融合：商品必须真实放置在地面或生活场景中，具有合理的透视关系、接触阴影、自然厚度和真实空间比例。不得出现商品悬浮、边缘发光、抠图白边、人工拼接和不合理的光影。
6. 色彩表现：保留手机自动白平衡产生的自然色彩变化，商品颜色允许受到现场环境光轻微影响，但不得改变商品原本的颜色、图案、结构和材质。
7. 后期处理限制：禁止商业广告级精修、影棚布光、HDR过度增强、AI超清锐化、过度降噪、过度饱和、塑料质感、CG渲染和电商白底图风格。
最终效果：商品看起来是在日常环境里用手机自然拍摄，而不是将一张高清商品图后期合成到家庭背景中。

【商品颜色与外观强制一致性约束（最高优先级）】
1. 本次请求附带的商品参考图片是商品颜色、花纹图案、款式、结构、材质和纹理的唯一判断依据。
2. 必须100%严格按照附带的商品参考图片生成商品外观，严禁沿用上方场景提示词里的旧商品颜色（如深灰、墨绿、深咖等素色）。
3. 如果附带的商品参考图片只有一种花色款式，那么三个生成画面中的商品必须保持这一种花色款式。
4. 三个画面必须展示同一款、同一花色图案、同一材质的商品。
5. 允许改变商品在场景中的拍摄角度、远近距离和构图，但不允许改变商品本身的图案与颜色。
6. 禁止生成商品参考图中不存在的款式、图案或无关物品。
7. 当文字场景提示词中的商品颜色/款式描述与附带的商品参考图发生冲突时，无条件以附带的商品参考图为最高优先级。

【画面无缝与严禁白边边框】
1. 严禁在三格画面之间或四周添加任何白色、黑色线条、留白空隙、外框或相框中缝！
2. 三格画面必须紧密相邻无缝过渡，严禁出现任何垂直白色边框或切边白条。{product_section}{extra_rule}""".strip()


def build_same_conv_triptych_prompt(
    reverse_info: dict[str, Any],
    *,
    custom_extra: str = '',
    product_profile: dict[str, Any] | None = None,
) -> str:
    """Same-conversation continuation prompt for 27:16 triptych generation."""
    base_prompt = build_triptych_prompt(
        reverse_info,
        custom_extra=custom_extra,
        product_profile=product_profile,
    )
    prefix = (
        '【同会话生图指令：延续上一轮场景反推 + 替换为本轮新附带商品图】\n'
        '请直接复用你上一轮对用户上传原买家秀的完整场景环境、拍摄角度、光线质感与摆放构图分析，'
        '但必须把画面中的商品【100% 替换为本条消息新附带的商家商品参考图】（严禁沿用上一轮原买家秀图中的旧商品）。'
        '若参考图中包含文字、图案或颜色细节，请忠实保留。\n\n'
    )
    return prefix + base_prompt


def build_single_buyer_prompt(
    reverse_info: dict[str, Any],
    *,
    aspect_ratio: str = '9:16',
    custom_extra: str = '',
    product_profile: dict[str, Any] | None = None,
) -> str:
    """Assemble a single 9:16 / 16:9 candid buyer-show prompt."""
    scene_cn = str(reverse_info.get('scene_prompt_cn') or '').strip()
    extra = (
        f'\n[用户附加要求]\n{custom_extra.strip()}'
        if custom_extra.strip()
        else ''
    )
    product_section = build_product_identity_section(product_profile)
    return f"""商家自制商品场景摄影（手机自然拍摄风格；画幅严格锁定 {aspect_ratio}，无白边无黑边无文字水印）。
请复用以下真实场景氛围、光线色温与手机直出质感，将画面中的商品 100% 替换为附带的商家商品参考图（严格保持参考图颜色、花纹与物理形态）：
{scene_cn}
{product_section}{extra}""".strip()


def build_same_conv_single_prompt(
    *,
    aspect_ratio: str = '9:16',
    custom_extra: str = '',
    product_profile: dict[str, Any] | None = None,
) -> str:
    """Same-conversation continuation prompt for single buyer-show generation."""
    extra = (
        f'\n[用户附加要求]\n{custom_extra.strip()}'
        if custom_extra and custom_extra.strip()
        else ''
    )
    product_section = build_product_identity_section(product_profile)
    return (
        '【同会话生图指令：延续上一轮场景反推 + 替换为本轮新附带商品图】\n'
        '请结合你上一轮对原买家秀的场景环境、光线色温、拍摄视角与手机实拍质感拆解，'
        f'将画面中的商品完全替换为【本条消息新附带的商家商品参考图】（严禁沿用上一轮原图中的旧商品），'
        f'生成 1 张画幅比例为 {aspect_ratio} 的商家商品场景素材，呈现自然手机拍摄风格。'
        f'禁止出现任何白边、黑边或商业精修影棚感。{product_section}{extra}'
    ).strip()
