"""Prompt rules for image legal, platform, and prohibited-item review."""

from __future__ import annotations

from app.main_3_4.review import COMPLIANCE_CHECK_KEYS, VISION_CHECK_KEYS

COMPLIANCE_RULES_PROMPT = (
    '4）合规与安全审核：除一致性外，'
    '必须独立检查候选图可见内容，'
    '并在 checks 中返回对应布尔值：'
    '广告法合规（ad_law_compliant）：'
    '严禁绝对化/极限用语'
    '（如“第一/最/顶级/极品/国家级/全网销量第一/唯一/'
    '绝无仅有/100%有效/根治/包治”）、'
    '普通商品出现医疗疾病治疗宣称'
    '（如“治疗/治愈/消炎/抗炎/替代药物/药用功效”，'
    '注：“保湿/控油/温和/清洁/提亮”等正常化妆品功效描述不算违规）、'
    '夸张前后对比图或伪造/滥用 FDA/SGS 等权威检测认证标识；'
    '淘宝平台规则合规（platform_rule_compliant）：'
    '严禁微信号/QQ号/手机号/二维码/“加微信/线下交易”等站外导流信息、'
    '严重满屏贴纸牛皮癣遮挡或生硬多图拼接、'
    '明显侵权盗图/“大牌同款”混用、国旗国徽领导人不当使用或虚假赠品误导；'
    '违禁与危险品安全（no_prohibited_hazardous）：'
    '严禁仿真枪/军警用品/管制刀具与危险器具（弓弩/甩棍/飞镖等）、'
    '易燃易爆/烟花爆竹/剧毒及国家名录危险化学品或危险引导、'
    '毒品/致瘾药物/精神麻醉类或禁限用农药、'
    '涉黄涉暴/血腥/政治敏感/低俗歧视元素。'
    '即使原图已存在严重极限词、危险品、'
    '违法违规或联系方式导流，'
    '也不得用“不算新增”豁免，'
    '候选图仍须对应检查为 false、判 reject，'
    '并把具体问题逐条写入 compliance_issues。'
)

COMPLEMENTARY_DEDUPLICATION_PROMPT = (
    '互补图去重：候选图必须是真正新的互补角度或构图，'
    '不得是任一参考原图的复制、克隆'
    '或仅做轻微缩放/裁切的重复图。'
    '若姿态、布局、构图几乎完全相同，'
    '即使商品一致也判 reject，中文原因写明：'
    '“候选图与参考原图构图几乎完全雷同，'
    '未形成新的互补主图”。'
)

COMPLEMENTARY_JSON_SCHEMA_PROMPT = (
    'Reply with one JSON object only — no markdown, no code fences, no prose. '
    'Keys: verdict (pass|reject|needs_human), '
    'original_subject (the product(s) you see in the reference images: what, '
    'how many, style, colour, pattern; empty only if there is no reference '
    'image), '
    'candidate_subject (the product(s) you see in the last image), '
    'subject_same (boolean: the candidate product is the same as the '
    'reference product in kind, count, style, colour and pattern), '
    'original_text (main brand/product packaging text visible in the '
    'references), '
    'candidate_text (every readable text string in the candidate), '
    'text_same (boolean: true when product/brand packaging text and any '
    'retained text in the candidate are accurate and uncorrupted; dropping '
    'floating marketing slogans from references in a complementary shot is '
    'expected and must keep text_same=true), '
    'added_elements (string array of unprompted promotional text, prices, '
    'badges, QR codes, or items ADDED in the candidate; [] if none), '
    'corrupted_original_text (string array of rendered product/brand or '
    'retained text distorted, garbled, or misspelled in the candidate; '
    '[] if none), '
    'compliance_issues (string array of any PRC Advertising Law '
    'extreme/false/medical efficacy claims, Taobao platform rule violations, '
    'or prohibited/hazardous items visible in the candidate image; '
    '[] if compliant), reasons (string array), checks (booleans for '
    + ', '.join(VISION_CHECK_KEYS)
    + '; extra compliance booleans: '
    + ', '.join(COMPLIANCE_CHECK_KEYS)
    + '). If you cannot see the image(s), do not invent contents.'
)

COMPLEMENTARY_STRICT_QC_ADDENDUM = (
    ' 额外严格核对（互补图 AI 生成候选）：'
    '1）无乱码（对应 text_matches_original）：核对候选图中出现的产品包装文字、'
    '品牌字样及自选保留文案是否清晰完整、拼写正确、无缺笔或乱码；互补新图主动省略'
    '参考图中的悬浮营销/促销文案属于正常行为，只要未写错或产生乱码，'
    'text_matches_original 须为 true；'
    '2）货对版与无变形（对应 same_product、appearance_consistent、'
    'subject_intact、no_artifacts）：商品本体是否与参考图同款、同色、同结构、'
    '同件数，有无畸变或破损；'
    '3）无新增元素（对应 no_extra_items、no_prohibited_overlay）：是否新增了参考图'
    '不存在的价格标签、优惠角标、二维码、牛皮癣或无关物体。'
)


def build_complementary_review_lead(
    reference_count: int, target_aspect: str
) -> str:
    """Return the lead review prompt for multi-ref or 1:1 complementary shots."""
    ref_desc = (
        f'前 {reference_count} 张图是原商品的 1:1 参考主图，'
        f'最后一张（第 {reference_count + 1} 张）'
        if reference_count > 1
        else '图 1 是原图（1:1 原主图），图 2 '
    )
    if target_aspect == '1:1':
        return (
            f'{ref_desc}是待审的 1:1 互补主图。先记录两边的商品和可读文字。'
            '核对款式、件数、颜色、材质、结构和图案，商品须完整、无变形或破损。'
            '包装印字及保留的文字须清晰准确。允许不保留参考图中的悬浮营销文案或拼图文字，'
            '仅省略这些文案时，文字检查仍可通过。'
            '商品不符、文字缺损或乱码、擅自新增促销语、价格、品牌、角标、二维码'
            '或无关物体，判 reject。看不清判 needs_human，各项符合判 pass。'
            f'{COMPLEMENTARY_DEDUPLICATION_PROMPT}'
        )
    return (
        f'{ref_desc}是根据参考图新生成的 {target_aspect} 互补候选图。'
        '审核第一要务是候选图与原参考图商品的一致性，按以下顺序判断：'
        '1）商品主体一致：候选图里的商品必须还是参考图那一款商品，'
        '款式、颜色、材质、图案、核心特征与件数一致；改用互补新角度/构图属于正常，'
        '但主体缺失、被替换、件数变化、款式或颜色改变，判 reject。'
        '2）文字与品牌清晰度：互补新图允许不保留参考图中的悬浮营销文案或拼图文字，'
        '不得因省略营销文案而判 reject 或把 text_same / text_matches_original 设为 false；'
        '但产品包装本体品牌字样及候选图自身保留的任何文字必须清晰准确、'
        '无缺笔或乱码，否则判 reject。'
        '3）没有新增：候选图不得出现参考图没有的促销语、价格、品牌或无关物体；'
        '有新增判 reject。'
        '先分别写出参考图和候选图各自的商品主体与文字，再比对给结论。'
        '一致且无新增、无乱码判 pass；确实看不清判 needs_human。'
        f'{COMPLEMENTARY_DEDUPLICATION_PROMPT}'
    )
