"""营销活动 / 优惠券 / 单品折扣草稿（自家店，预览 + 人工确认）。

参考源只有方法名与菜单名，没有端点：一刻 ``CreateActivity /
UpdateActivity / DelActivity / GetActivity / UpdateDiscount``
（`参考软件/_逆向笔记/接口总表.md:416`），群英会 ``Coupon / Discount``
菜单与 ``coupon.baml / discount.baml``（`群英会-去混淆.md:464,478`）。
因此本模块只做草稿、预览与确认状态机；真正的写操作由 AI 任务按
``app/skills_v2/qianniu-marketing`` 技能在店铺浏览器里逐步人工确认
执行，不直连任何未验证的营销端点。
"""

from app.marketing.models import (
    CouponTerms,
    DiscountTerms,
    DraftStatus,
    ItemPreview,
    ItemResult,
    ItemScope,
    MarketingDraft,
    MarketingItem,
    MarketingKind,
    MarketingPreview,
)
from app.marketing.preview import build_preview, validate_draft
from app.marketing.store import MarketingStateError, MarketingStore

__all__ = [
    'CouponTerms',
    'DiscountTerms',
    'DraftStatus',
    'ItemPreview',
    'ItemResult',
    'ItemScope',
    'MarketingDraft',
    'MarketingItem',
    'MarketingKind',
    'MarketingPreview',
    'MarketingStateError',
    'MarketingStore',
    'build_preview',
    'validate_draft',
]
