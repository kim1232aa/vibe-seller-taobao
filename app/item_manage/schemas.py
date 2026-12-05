"""Store-bound product-management requests and observed item snapshots."""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Scope = Literal['on_sale', 'inventory', 'recycle']
Operation = Literal['up', 'down', 'delete', 'restore']


class StrictModel(BaseModel):
    model_config = ConfigDict(extra='forbid')


class ItemSnapshot(StrictModel):
    item_id: str = Field(pattern=r'^[1-9][0-9]{0,39}$')
    title: str
    scope: Scope
    price: str | None = None
    stock: int | None = None


class QueryItems(StrictModel):
    scope: Scope = 'on_sale'


class BatchOptions(StrictModel):
    channel: Literal['page', 'mtop'] = 'page'
    item_id_key: Literal['itemIds', 'auctionids'] = 'itemIds'


class ActionPreview(StrictModel):
    operation: Operation
    item_ids: list[str] = Field(min_length=1, max_length=50)
    source_scope: Scope = 'on_sale'
    options: BatchOptions = Field(default_factory=BatchOptions)

    @field_validator('item_ids')
    @classmethod
    def validate_ids(cls, value: list[str]) -> list[str]:
        import re  # noqa: PLC0415

        if len(set(value)) != len(value):
            raise ValueError('商品 ID 不得重复')
        if any(not re.fullmatch(r'[1-9][0-9]{0,39}', i) for i in value):
            raise ValueError('商品 ID 必须为数字字符串')
        return value


class ConfirmRequest(StrictModel):
    confirmed: bool = False
    confirmation: str = ''


class ExcelUpload(StrictModel):
    filename: str = Field(max_length=240)
    content_base64: str = Field(max_length=17_000_000)


class ExcelEdit(StrictModel):
    item_id: str
    fields: dict[str, str | int | float]


class ExcelRules(StrictModel):
    price_factor: str | None = None
    stock_value: int | None = Field(default=None, ge=0, strict=True)
    title_prefix: str = ''
    title_suffix: str = ''
    title_find: str = ''
    title_replace: str = ''


class ExcelPreview(StrictModel):
    workbook_id: str
    item_ids: list[str] = Field(default_factory=list, max_length=5000)
    columns: dict[Literal['price', 'stock', 'title'], str] = Field(
        default_factory=dict
    )
    rules: ExcelRules = Field(default_factory=ExcelRules)
    edits: list[ExcelEdit] = Field(default_factory=list, max_length=5000)


class HealthRequest(StrictModel):
    report: dict[str, Any]
    previous_report: dict[str, Any] | None = None
    report_date: str | None = None
    previous_date: str | None = None
