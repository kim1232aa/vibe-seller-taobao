"""营销草稿的数据模型与字段校验（纯本地，不触网）。"""

from datetime import datetime
from decimal import Decimal
from enum import StrEnum
import hashlib
import json
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)


class MarketingKind(StrEnum):
    ACTIVITY = 'activity'
    COUPON = 'coupon'
    ITEM_DISCOUNT = 'item_discount'


class DraftStatus(StrEnum):
    DRAFT = 'draft'
    PREVIEWED = 'previewed'
    CONFIRMED = 'confirmed'
    EXECUTING = 'executing'
    COMPLETED = 'completed'
    FAILED = 'failed'
    CANCELLED = 'cancelled'


class ItemScope(BaseModel):
    """商品范围：全部 / 指定清单 / 排除清单。"""

    model_config = ConfigDict(extra='forbid')

    mode: Literal['all', 'include', 'exclude'] = 'include'
    item_ids: list[str] = Field(default_factory=list)

    @field_validator('item_ids')
    @classmethod
    def _check_ids(cls, value: list[str]) -> list[str]:
        cleaned = []
        for raw in value:
            text = str(raw).strip()
            if not text.isdigit():
                raise ValueError(f'商品 ID 必须是数字：{raw!r}')
            cleaned.append(text)
        return list(dict.fromkeys(cleaned))

    @model_validator(mode='after')
    def _check_mode(self) -> 'ItemScope':
        if self.mode in ('include', 'exclude') and not self.item_ids:
            raise ValueError('指定/排除商品范围时商品清单不能为空')
        if self.mode == 'all' and self.item_ids:
            raise ValueError('全部商品范围不需要商品清单')
        return self


class CouponTerms(BaseModel):
    """优惠券力度：面额、门槛、发行量、每人限领。"""

    model_config = ConfigDict(extra='forbid')

    amount_off: Decimal = Field(gt=0)
    threshold: Decimal = Field(default=Decimal(0), ge=0)
    total_count: int = Field(gt=0, le=1000000)
    per_user_limit: int = Field(default=1, ge=1, le=100)

    @model_validator(mode='after')
    def _check_threshold(self) -> 'CouponTerms':
        if self.threshold and self.threshold < self.amount_off:
            raise ValueError('使用门槛不能低于券面额')
        return self


class DiscountTerms(BaseModel):
    """单品折扣力度：按「折」计，8.5 表示 8.5 折。"""

    model_config = ConfigDict(extra='forbid')

    discount_rate: Decimal = Field(gt=0, lt=10)


class MarketingItem(BaseModel):
    """预览用商品快照；执行时以店铺页面实时价为准。"""

    model_config = ConfigDict(extra='forbid')

    item_id: str
    title: str = ''
    price: Decimal | None = Field(default=None, ge=0)

    @field_validator('item_id')
    @classmethod
    def _check_id(cls, value: str) -> str:
        text = str(value).strip()
        if not text.isdigit():
            raise ValueError(f'商品 ID 必须是数字：{value!r}')
        return text


class ItemPreview(BaseModel):
    model_config = ConfigDict(extra='forbid')

    item_id: str
    title: str = ''
    current_price: Decimal | None = None
    new_price: Decimal | None = None
    change: str = ''
    warnings: list[str] = Field(default_factory=list)


class MarketingPreview(BaseModel):
    """一次预览的冻结快照；确认必须绑定 draft_hash。"""

    model_config = ConfigDict(extra='forbid')

    draft_hash: str
    generated_at: str
    items: list[ItemPreview] = Field(default_factory=list)
    estimated_max_cost: Decimal | None = None
    warnings: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class ItemResult(BaseModel):
    """执行后逐商品回读结果（AI 任务回传）。"""

    model_config = ConfigDict(extra='forbid')

    item_id: str
    ok: bool | None = None
    message: str = ''
    checked_at: str = ''


class MarketingDraft(BaseModel):
    model_config = ConfigDict(extra='forbid')

    id: str = ''
    store_id: str
    kind: MarketingKind
    name: str = Field(min_length=1, max_length=60)
    start_at: str
    end_at: str
    scope: ItemScope = Field(default_factory=ItemScope)
    coupon: CouponTerms | None = None
    discount: DiscountTerms | None = None
    notes: str = Field(default='', max_length=2000)
    status: DraftStatus = DraftStatus.DRAFT
    preview: MarketingPreview | None = None
    results: list[ItemResult] = Field(default_factory=list)
    task_id: str | None = None
    created_at: str = ''
    updated_at: str = ''
    confirmed_at: str | None = None
    confirmed_by: str | None = None

    @field_validator('name')
    @classmethod
    def _check_name(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError('活动名称不能为空')
        return text

    @field_validator('start_at', 'end_at')
    @classmethod
    def _check_time(cls, value: str) -> str:
        try:
            datetime.fromisoformat(value)
        except ValueError as exc:
            raise ValueError(f'时间必须是 ISO 格式：{value!r}') from exc
        return value

    @model_validator(mode='after')
    def _check_kind(self) -> 'MarketingDraft':
        if datetime.fromisoformat(self.end_at) <= datetime.fromisoformat(
            self.start_at
        ):
            raise ValueError('结束时间必须晚于开始时间')
        if self.kind == MarketingKind.COUPON and self.coupon is None:
            raise ValueError('优惠券草稿必须填写券面额/门槛/发行量')
        if self.kind == MarketingKind.ITEM_DISCOUNT and self.discount is None:
            raise ValueError('单品折扣草稿必须填写折扣力度')
        if self.kind == MarketingKind.ACTIVITY and (
            self.coupon is not None or self.discount is not None
        ):
            raise ValueError('活动草稿不携带券/折扣力度，力度以平台页面为准')
        return self


_HASH_FIELDS = (
    'store_id', 'kind', 'name', 'start_at', 'end_at', 'scope', 'coupon',
    'discount', 'notes',
)


def draft_content_hash(draft: MarketingDraft | dict[str, Any]) -> str:
    """业务字段的内容哈希；确认与执行都绑定它，防止确认过期预览。"""
    data = (
        draft.model_dump(mode='json')
        if isinstance(draft, MarketingDraft)
        else dict(draft)
    )
    payload = {key: data.get(key) for key in _HASH_FIELDS}
    blob = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(',', ':')
    )
    return hashlib.sha256(blob.encode('utf-8')).hexdigest()
