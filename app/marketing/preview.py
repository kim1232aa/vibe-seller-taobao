"""草稿校验与预览计算（纯函数，离线可测）。

预览只基于调用方提供的商品价格快照；真实营销中心端点未验证，
执行阶段以店铺浏览器页面实时价格为准，预览里如实标注。
"""

from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal

from app.marketing.models import (
    DraftStatus,
    ItemPreview,
    MarketingDraft,
    MarketingItem,
    MarketingKind,
    MarketingPreview,
    draft_content_hash,
)

SNAPSHOT_NOTE = (
    '价格为预览时的快照，执行时以店铺页面实时价格为准；'
    '营销中心端点未验证，执行走浏览器自动化 + 逐步人工确认。'
)
LOW_DISCOUNT_NOTE = '折扣低于 5 折，可能触发平台低价管控（阈值为保守提示，未验证）'
LONG_WINDOW_NOTE = '活动窗口超过 30 天，请确认是否有意为之'


def validate_draft(draft: MarketingDraft) -> list[str]:
    """模型校验之外的业务检查，返回中文问题清单。"""
    issues: list[str] = []
    start = datetime.fromisoformat(draft.start_at)
    end = datetime.fromisoformat(draft.end_at)
    if end <= start:
        issues.append('结束时间必须晚于开始时间')
    if draft.kind == MarketingKind.COUPON and draft.coupon is not None:
        if draft.coupon.threshold and draft.coupon.threshold < (
            draft.coupon.amount_off
        ):
            issues.append('使用门槛不能低于券面额')
    if draft.kind == MarketingKind.ITEM_DISCOUNT and draft.discount is not None:
        rate = draft.discount.discount_rate
        if not Decimal('0.1') <= rate <= Decimal('9.9'):
            issues.append('折扣力度需在 0.1 折到 9.9 折之间')
    return issues


def _scoped_items(
    draft: MarketingDraft, items: Sequence[MarketingItem]
) -> tuple[list[MarketingItem], list[str]]:
    warnings: list[str] = []
    if draft.scope.mode == 'all':
        return list(items), warnings
    wanted = set(draft.scope.item_ids)
    if draft.scope.mode == 'include':
        picked = [item for item in items if item.item_id in wanted]
        missing = wanted - {item.item_id for item in picked}
        warnings.extend(
            f'商品 {item_id} 不在价格快照里，预览未覆盖' for item_id in sorted(missing)
        )
        return picked, warnings
    return [item for item in items if item.item_id not in wanted], warnings


def _money(value: Decimal) -> Decimal:
    return value.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)


def build_preview(
    draft: MarketingDraft, items: Sequence[MarketingItem]
) -> MarketingPreview:
    """生成冻结预览：逐商品现价 → 新价、券成本上限、风险提示。"""
    issues = validate_draft(draft)
    if issues:
        raise ValueError('；'.join(issues))
    scoped, warnings = _scoped_items(draft, items)
    rows: list[ItemPreview] = []
    for item in scoped:
        row = ItemPreview(
            item_id=item.item_id,
            title=item.title,
            current_price=item.price,
        )
        if draft.kind == MarketingKind.ITEM_DISCOUNT and draft.discount:
            if item.price is None:
                row.warnings.append('缺少价格快照，无法计算折后价')
            else:
                rate = draft.discount.discount_rate
                row.new_price = _money(item.price * rate / Decimal(10))
                row.change = f'{rate} 折'
                if rate < Decimal(5):
                    row.warnings.append(LOW_DISCOUNT_NOTE)
                if row.new_price <= 0:
                    row.warnings.append('折后价为 0，请检查力度')
        elif draft.kind == MarketingKind.COUPON and draft.coupon:
            row.change = f'减 {draft.coupon.amount_off} 元'
            if item.price is not None and draft.coupon.amount_off >= item.price:
                row.warnings.append('券面额不低于商品价，可能出现 0 元单')
        else:
            row.change = '活动报名，力度以平台页面为准'
        rows.append(row)
    cost = None
    if draft.kind == MarketingKind.COUPON and draft.coupon:
        cost = _money(draft.coupon.amount_off * draft.coupon.total_count)
    start = datetime.fromisoformat(draft.start_at)
    end = datetime.fromisoformat(draft.end_at)
    if (end - start).days > 30:
        warnings.append(LONG_WINDOW_NOTE)
    now = datetime.now(UTC)
    if start.tzinfo is None:
        warnings.append('开始时间未带时区，按服务器本地时间理解')
    elif start < now:
        warnings.append('开始时间早于当前时间，平台可能拒绝或立即生效')
    if not rows:
        warnings.append('商品范围为空，预览没有覆盖任何商品')
    return MarketingPreview(
        draft_hash=draft_content_hash(draft),
        generated_at=now.isoformat(),
        items=rows,
        estimated_max_cost=cost,
        warnings=warnings,
        notes=[SNAPSHOT_NOTE],
    )


def preview_is_current(draft: MarketingDraft) -> bool:
    """预览是否仍对应当前草稿内容（改动后必须重新预览）。"""
    return (
        draft.status
        in (DraftStatus.PREVIEWED, DraftStatus.CONFIRMED, DraftStatus.EXECUTING)
        and draft.preview is not None
        and draft.preview.draft_hash == draft_content_hash(draft)
    )
