"""30 marketing hook/pain/solution combinations and category recommendation.

Ported from tiktok-workbench ``prompts/marketing-strategy-library.json`` and
``internal/stage2/strategy.go``. Pure data, no I/O.
"""

from __future__ import annotations

from dataclasses import dataclass
import re


@dataclass(frozen=True)
class Combination:
    id: str
    num: int
    hook: str
    pain: str
    solution: str
    formula: str
    script_pattern: str


def _c(
    num: int, hook: str, pain: str, solution: str, formula: str, pattern: str
) -> Combination:
    return Combination(
        id=f'combo_{num:02d}',
        num=num,
        hook=hook,
        pain=pain,
        solution=solution,
        formula=formula,
        script_pattern=pattern,
    )


COMBINATIONS: tuple[Combination, ...] = (
    _c(1, '阻止钩子', '购买前痛点型', '不用换新型', '阻止→揭露问题→解决', '“Wait—don’t buy another ___ yet.” → 揭露真正问题 → 使用产品 → 展示结果'),
    _c(2, '否定钩子', '错误做法型', '顺序优化型', '问题→瞬间解决', '“Stop ___.” → 先解决问题 → 再进行常规操作 → 成品惊艳'),
    _c(3, '错误钩子', '错误归因型', '根源解决型', '错误认知→反转', '“You’re fixing the wrong problem.” → 不是常规原因 → 真正问题在此 → 产品直击痛点'),
    _c(4, '误判反转', '错误归因型', '完成收尾型', '错误认知→反转', '“I thought ___ was the problem. It wasn’t.” → 揭露隐形痛点 → 使用产品完成收尾'),
    _c(5, '隐藏问题', '隐藏原因型', '隐藏结构型', '小问题→大影响', '“There’s one thing making this look ___.” → 放大细节缺陷 → 用产品巧妙处理'),
    _c(6, '缺失钩子', '缺失感型', '完成收尾型', 'Before→过程→After', '“Something was still missing.” → 展示单调原貌 → 随手加入产品 → 完整点睛'),
    _c(7, '后果钩子', '未完成感型', '视觉统一型', '问题→瞬间解决', '“This is why your ___ still looks unfinished.” → 指出原因 → 产品视觉统一'),
    _c(8, '反常识钩子', '购买前痛点型', '不用换新型', '错误认知→反转', '“You actually don’t need a new ___.” → 保留原物品 → 仅加入产品搭配'),
    _c(9, '结果先行', '具体烦恼型', '小改动大效果型', '先结果→倒推过程', '“This tiny change completely changed my ___.” → 倒推展示简单过程'),
    _c(10, '一处改变', '未完成感型', '小改动大效果型', '一个改变→巨大结果', '“I changed ONE thing.” → 仅使用本产品 → 震撼 Before/After'),
    _c(11, '即时解决', '时间浪费型', '快速修复型', '问题→瞬间解决', '“Here’s the quickest way to fix ___.” → 简单动作 → 秒级见效'),
    _c(12, '产品演示', '直接痛点型', '一步解决型', '问题→瞬间解决', '开场第一秒直接使用产品 → “Just do this.” → 效果揭晓'),
    _c(13, '动作中开场', '反复发生型', '局部修复型', '故事中途开场', '一边操作一边说：“I got tired of ___.” → 顺手解决痛点'),
    _c(14, '怀疑钩子', '尝试失败型', '提升真实感型', '怀疑→测试→真香', '“I thought this was gonna look fake.” → 真实测试操作 → 惊喜真实感'),
    _c(15, '测试钩子', '尝试失败型', '简单替代型', '挑战→实际验证', '“Let’s see if this actually works.” → 产品实操测试 → 验证成功'),
    _c(16, '反应钩子', '具体烦恼型', '即时见效型', '怀疑→测试→真香', '“Okay… I did NOT expect that.” → 展示惊人操作 → 成果出圈'),
    _c(17, '提问钩子', '隐藏原因型', '根源解决型', '问题→瞬间解决', '“Can you tell what’s wrong here?” → 揭露根因 → 产品解决'),
    _c(18, '挑战钩子', '未完成感型', '完成收尾型', '挑战→实际验证', '“Tell me this doesn’t look better.” → 实物效果展示 → Before/After'),
    _c(19, 'POV 钩子', '尴尬瞬间型', '快速修复型', 'POV→具体场景→解决', '“POV: you’re about to ___ and notice this.” → 发现尴尬 → 快速处理'),
    _c(20, 'Before/After', '问题放大型', '小改动大效果型', 'Before→过程→After', '“From this… to THIS.” → 使用产品过程 → 最终高级效果'),
    _c(21, '精准人群', '特定人群型', '新手友好型', '问题→瞬间解决', '“If you have ___, you need to see this.” → 针对性产品演示'),
    _c(22, '身份认同', '特定人群型', '懒人解决型', '问题→瞬间解决', '“If you’re tired of ___, do this.” → 懒人一步到位搞定'),
    _c(23, '反常识钩子', '错误做法型', '减少步骤型', '错误认知→反转', '“You’re doing way too much.” → 删除繁琐步骤 → 改用本产品'),
    _c(24, '否定钩子', '花冤枉钱型', '低成本解决型', '问题→瞬间解决', '“Stop wasting money on ___.” → 揭示省钱高效替代方案'),
    _c(25, '隐藏问题', '问题放大型', '局部修复型', '小问题→大影响', '“This one little thing is ruining the whole ___.” → 精准局部修补'),
    _c(26, '故事/坦白', '忍受已久型', '不用换新型', '故事中途开场', '“I kept changing ___, but it still looked wrong.” → 发现产品救场'),
    _c(27, '评论回复', '特定场景型', '多场景解决型', '评论→回答→演示', '“Someone asked where I use this…” → 场景 1/2/3 连环展示'),
    _c(28, '社会证明', '尝试失败型', '一物多用型', '怀疑→测试→真香', '“Everyone kept talking about this ___.” → 亲测展示多个用途'),
    _c(29, '数字清单', '具体烦恼型', '多场景解决型', '问题→瞬间解决', '“3 things making your ___ look cheap.” → 逐一用产品破解'),
    _c(30, '痛点钩子', '直接痛点型', '万能收尾型', '问题→瞬间解决', '“If you struggle with ___, try this.” → 随手一放完成最终蜕变'),
)

_BY_NUM = {c.num: c for c in COMBINATIONS}
_BY_ID = {c.id: c for c in COMBINATIONS}


def lookup_combination(key: str | int) -> Combination | None:
    """Look up by ``combo_07``, number, or numeric string."""
    if isinstance(key, int):
        return _BY_NUM.get(key)
    k = (key or '').strip()
    if k in _BY_ID:
        return _BY_ID[k]
    if k.isdigit():
        return _BY_NUM.get(int(k))
    return None


_RE_BEFORE_AFTER = re.compile(r'前后对比|对比|反差|before|after|transform', re.I)
_RE_DIY = re.compile(r'植物|装饰|家居|花盆|造景|摆件|diy|手工|墙面|自然|绿色|decor|plant', re.I)
_RE_TUTORIAL = re.compile(r'教程|技巧|演示|正确示范|步骤|guide|tutorial|demo', re.I)
_RE_APPAREL = re.compile(r'鞋|服|衣|穿搭|包|外套|裙|裤|sneaker|shoes|outfit|wear', re.I)
_RE_BEAUTY = re.compile(r'美妆|护肤|面霜|精华|唇|洗发|清洁|skin|beauty', re.I)


def recommend_strategies(
    product_name: str = '',
    selling_points: list[str] | None = None,
    pain_points: list[str] | None = None,
    content_type: str = '',
    video_style: str = '',
    overall_tone: str = '',
) -> list[Combination]:
    """Recommend 3-4 combos for the product category, mirroring the Go logic."""
    parts: list[str] = []
    if product_name:
        parts.append(product_name)
    parts.extend(selling_points or [])
    parts.extend(pain_points or [])
    if content_type:
        parts.append(content_type)
    if video_style:
        parts.append(video_style)
    if overall_tone:
        parts.append(overall_tone)
    text = ' '.join(parts).lower()

    if _RE_BEFORE_AFTER.search(text):
        return [_BY_NUM[n] for n in (20, 9, 6)]
    if _RE_DIY.search(text):
        return [_BY_NUM[n] for n in (6, 14, 20, 10)]
    if _RE_TUTORIAL.search(text):
        return [_BY_NUM[n] for n in (2, 12, 28)]
    if _RE_APPAREL.search(text):
        return [_BY_NUM[n] for n in (1, 9, 30)]
    if _RE_BEAUTY.search(text):
        return [_BY_NUM[n] for n in (3, 20, 11)]
    return [_BY_NUM[n] for n in (6, 1, 20)]


def build_strategy_prompt_instruction(
    strategy: Combination | None, has_spoken_line: bool
) -> str:
    """Build the injected strategy directive for a script rewrite prompt."""
    if strategy is None or not strategy.id:
        return ''
    head = (
        '【本次脚本改写指导的爆款营销策略（供心理路径与台词功能参考）】：'
        if has_spoken_line
        else '【本次脚本改写指导的爆款营销策略（纯动作与视觉转化）】：'
    )
    lines = [
        head,
        f'- 策略组合编号：#{strategy.num}（{strategy.hook} + {strategy.pain} + {strategy.solution}）',
        f'- 爆款结构公式：{strategy.formula}',
    ]
    if has_spoken_line:
        lines.append(f'- 镜头剧情链路参考：{strategy.script_pattern}')
    if has_spoken_line:
        lines.extend([
            '【最高铁律：同一视频空间 + 开头90%强跟随 + 逐镜对位改写】：',
            '1. 严禁空间混入：改写后必须严格保持在原视频的同一个真实场景空间内（原片在超市就在超市，原片在后院就在后院，严禁混入其他视频的场景或擅自瞬移到客厅/卧室！）；',
            '2. 开头 90% 强跟随：镜头 1 必须以 90% 以上的高度相似度跟随原视频镜头 1 的开场情境、人物动作、对话冲突或发现机制，严禁生搬硬套固化模板句（如严禁脱离原片强套“I changed one thing”等模板）！',
            '3. 逐镜头结构改编：严格按照原视频镜头 1 到镜头 N 的真实功能、动作节奏与情绪推进，将原产品动作自然转换为新产品的真实操作。',
        ])
    else:
        lines.extend([
            '【最高铁律：同一视频空间 + 开头90%强跟随 + 逐镜对位改写】：',
            '1. 严禁空间混入：改写后必须严格保持在原视频的同一个真实场景空间内，原片人物关系必须保持一致；',
            '2. 开头 90% 强跟随：镜头 1 必须以 90% 以上的高度相似度跟随原视频镜头 1 的开场情境与视觉动作；',
            '3. 逐镜头结构改编：严格按照原视频每一个镜头的动作节奏，将原操作转换为新产品的具象动作。',
        ])
    return '\n'.join(lines)
