"""把已确认草稿转成 AI 任务指令（浏览器执行 + 逐步人工确认）。

本模块不执行任何写操作：它只生成给店铺 AI 任务的中文指令，
任务按 ``qianniu-marketing`` 技能在店铺浏览器里操作，每一步写
动作前都要人工确认，验证码/滑块/风控一律暂停转人工。
"""

from decimal import Decimal

from app.marketing.models import MarketingDraft, MarketingKind

SKILL_NAME = 'qianniu-marketing'
SHARED_SKILL_NAME = 'qianniu-shared'


def _format_amount(value: Decimal | None) -> str:
    return format(value, 'f') if value is not None else '未提供'


def _strength_lines(draft: MarketingDraft) -> list[str]:
    if draft.kind == MarketingKind.COUPON and draft.coupon:
        coupon = draft.coupon
        threshold = (
            f'满 {_format_amount(coupon.threshold)} 元可用'
            if coupon.threshold
            else '无门槛'
        )
        return [
            f'- 券面额：{_format_amount(coupon.amount_off)} 元（{threshold}）',
            f'- 发行量：{coupon.total_count} 张，每人限领 {coupon.per_user_limit} 张',
        ]
    if draft.kind == MarketingKind.ITEM_DISCOUNT and draft.discount:
        return [f'- 折扣力度：{_format_amount(draft.discount.discount_rate)} 折']
    return ['- 活动报名类：力度与规则以平台页面为准，草稿不预设']


def _scope_line(draft: MarketingDraft) -> str:
    if draft.scope.mode == 'all':
        return '- 商品范围：全店商品'
    ids = '、'.join(draft.scope.item_ids)
    label = '指定商品' if draft.scope.mode == 'include' else '排除商品'
    return f'- 商品范围：{label} {ids}'


def build_task_prompt(draft: MarketingDraft, *, store_name: str = '') -> str:
    """生成店铺 AI 任务指令；草稿必须已人工确认。"""
    preview = draft.preview
    lines = [
        f'在店铺「{store_name or draft.store_id}」执行已确认的营销草稿。',
        f'先加载 {SHARED_SKILL_NAME} 与 {SKILL_NAME} 技能，严格按技能步骤操作。',
        '',
        '## 草稿摘要（已经人工确认，不得改动）',
        f'- 草稿 ID：{draft.id}',
        f'- 类型：{draft.kind.value}',
        f'- 名称：{draft.name}',
        f'- 时间：{draft.start_at} 至 {draft.end_at}',
        _scope_line(draft),
        *_strength_lines(draft),
    ]
    if draft.notes:
        lines.append(f'- 备注：{draft.notes}')
    if preview is not None:
        lines.append(f'- 预览哈希：{preview.draft_hash}')
        if preview.estimated_max_cost is not None:
            lines.append(
                '- 预估最大成本：'
                f'{_format_amount(preview.estimated_max_cost)} 元'
            )
    lines.extend([
        '',
        '## 执行纪律',
        '1. 先确认登录店铺与目标店铺一致；不一致立即停止并询问。',
        '2. 每一步写操作（创建/提交/报名/改折扣）前，用 AskUserQuestion',
        '   展示即将提交的内容并等待人工确认；未确认不得点击提交。',
        '3. 遇到验证码、滑块、风控拦截页：暂停并提示人工处理，不自动绕过。',
        '4. 提交后回读页面验证每件商品/每张券的实际状态，不以提示 toast 为准。',
        '5. 逐商品把结果回传：',
        f'   POST /api/marketing/drafts/{draft.id}/results',
        '   body: {"results": [{"item_id": "...", "ok": true, '
        '"message": "..."}], "finished": true}',
        '   全部成功 finished=true；有失败或中断 finished=false 并说明。',
        '6. 不猜测营销接口端点，不直连 mtop；只走页面操作。',
    ])
    return '\n'.join(lines)
