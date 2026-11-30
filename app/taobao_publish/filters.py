"""Editor filter switches and the thresholds described in the task UI."""

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from html.parser import HTMLParser
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.taobao_publish.payload_dto import GoodsState

_DEFAULT_PRICE_MAX = 9_999_999
_SEASON_NAMES = {
    'chun': ('春', '春季'),
    'xia': ('夏', '夏季'),
    'qiu': ('秋', '秋季'),
    'dong': ('冬', '冬季'),
}
Words = str | tuple[str, ...]
SkuRow = Mapping[str, Any]


class PriceRange(BaseModel):
    min: Decimal = Field(default=Decimal(0), ge=0)
    max: Decimal = Field(default=Decimal(_DEFAULT_PRICE_MAX), ge=0)
    enabled: bool = False

    @model_validator(mode='after')
    def _check_order(self):
        if self.min > self.max:
            raise ValueError('Price min cannot be greater than max')
        return self


class Minimum(BaseModel):
    min: int = Field(default=0, ge=0)
    enabled: bool = False


class EnglishMaximum(BaseModel):
    max: int = Field(default=999, ge=0)


class FilterConfig(BaseModel):
    """The UI defaults; the original Go titleMaxLen threshold is unverified.

    Unknown source measurements do not count as violations. SKU threshold
    defaults act as disabled edges; explicitly configured edges reject equal
    values as the UI states. Case folding, match order and ``type=all`` using
    an explicit violation flag are local policies, not recovered Go bodies.
    """

    model_config = ConfigDict(extra='forbid', populate_by_name=True)

    no_sku: bool = Field(default=False, alias='noSku')
    not_bao_you: bool = Field(default=False, alias='notBaoYou')
    type: Words = ()
    ji_jie: Words = Field(default=(), alias='jiJie')
    cat: Words = ()
    brand: Words = ''
    seller: Words = ''
    title: Words = ''
    desc: Words = ''
    sku: Words = ''
    sku_option: Literal['sku', 'goods'] = Field(
        default='sku', alias='skuOption'
    )
    price: PriceRange = Field(default_factory=PriceRange)
    ku_cun: Minimum = Field(default_factory=Minimum, alias='kuCun')
    sku_price: PriceRange = Field(default_factory=PriceRange, alias='skuPrice')
    sku_ku_cun: Minimum = Field(default_factory=Minimum, alias='skuKuCun')
    sale: Minimum = Field(default_factory=Minimum)
    detail_img: Minimum = Field(default_factory=Minimum, alias='detailImg')
    title_eng: EnglishMaximum = Field(
        default_factory=EnglishMaximum, alias='titleEng'
    )
    black: Words = ''
    title_max_len: int | None = Field(default=None, ge=0, alias='titleMaxLen')


@dataclass(frozen=True)
class FilterOutcome:
    passed: bool
    reasons: tuple[str, ...]
    filtered_state: GoodsState
    dropped_sku_paths: tuple[str, ...] = ()


def _words(value: Words) -> tuple[str, ...]:
    lines = value.splitlines() if isinstance(value, str) else value
    return tuple(line.strip() for line in lines if line.strip())


def _matching(
    value: Any, words: tuple[str, ...], *, exact: bool = False
) -> str | None:
    if value is None:
        return None
    text = str(value).casefold()
    for word in words:
        key = word.casefold()
        if text.strip() == key if exact else key in text:
            return word
    return None


def _field(state: GoodsState, key: str) -> Any:
    return getattr(state, key, None)


def _extra_values(state: GoodsState, *keys: str) -> list[Any]:
    return [value for key in keys if (value := _field(state, key)) is not None]


def _values(value: Any):
    if isinstance(value, Mapping):
        for key in ('text', 'name', 'value', 'values', 'val'):
            if key in value:
                yield from _values(value[key])
    elif isinstance(value, (list, tuple)):
        for entry in value:
            yield from _values(entry)
    elif isinstance(value, str) or type(value) is int:
        yield value


def _attribute_values(state: GoodsState, *names: str):
    for entry in state.paramsArr:
        if entry.get('key') in names:
            yield from _values(entry.get('val'))
    for collection in _extra_values(state, 'props', 'group_props'):
        if isinstance(collection, Mapping):
            for name in names:
                yield from _values(collection.get(name))
        elif isinstance(collection, (list, tuple)):
            for entry in collection:
                if isinstance(entry, Mapping) and entry.get('name') in names:
                    yield from _values(entry.get('values', entry.get('value')))


def _numeric(value: Any) -> Decimal | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        value = value.strip().removeprefix('￥').removeprefix('¥')
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def _sku_texts(state: GoodsState, row: SkuRow):
    for key in ('path', 'skuType', 'propPath', 'name', 'text', 'props'):
        yield from _values(row.get(key))
    path = row.get('propPath')
    if not isinstance(path, str):
        return
    codes = set(path.split(';'))
    for prop in state.saleProp:
        for value in prop.get('value') or ():
            if f'{prop.get("pid")}:{value.get("vid")}' in codes:
                yield from _values(value)
                yield from _values(value.get('remark'))


def filter_black(state: GoodsState, config: FilterConfig) -> str | None:
    words = _words(config.black)
    if _matching(state.title, words):
        return '标题在黑名单中'
    for row in state.sku:
        for text in _sku_texts(state, row):
            if word := _matching(text, words):
                return f'sku含有关键字:{word}'
    return None


def filter_brand(state: GoodsState, config: FilterConfig) -> str | None:
    words = _words(config.brand)
    values = _extra_values(state, 'brand', 'brand_name', 'brandName')
    for brand in (*_values(values), *_attribute_values(state, '品牌', 'brand')):
        if _matching(brand, words, exact=True):
            return f'因为品牌[{brand}]被过滤'
    return None


def _categories(config: FilterConfig) -> tuple[str, ...]:
    values = _words(config.cat)
    if isinstance(config.cat, str) and len(values) == 1:
        full = values[0]
        return (full, *full.split())
    return values


def filter_cat(state: GoodsState, config: FilterConfig) -> str | None:
    words = _categories(config)
    for value in (
        state.cateId,
        *_extra_values(state, 'category_id', 'root_category_id'),
    ):
        if _matching(value, words, exact=True):
            return f'因为类目[{value}]被过滤'
    return None


def filter_cat_name(state: GoodsState, config: FilterConfig) -> str | None:
    words = _categories(config)
    for name in _values(
        _extra_values(
            state, 'category_name', 'category_path', 'catName', 'catPath'
        )
    ):
        if isinstance(name, str):
            for part in (name, *re.split(r'\s*(?:>|/|＞)\s*', name)):
                if _matching(part, words, exact=True):
                    return f'因为类目[{part}]被过滤'
    return None


def filter_eng(state: GoodsState, config: FilterConfig) -> str | None:
    count = len(re.findall(r'[A-Za-z]', state.title or ''))
    upper = config.title_eng.max
    return f'标题英文({count})大于({upper})' if count > upper else None


def filter_ji_jie(state: GoodsState, config: FilterConfig) -> str | None:
    words = _words(config.ji_jie)
    options = (
        *words,
        *(name for word in words for name in _SEASON_NAMES.get(word, ())),
    )
    values = _extra_values(state, 'season', 'jiJie', 'listing_season')
    for value in (
        *_values(values),
        *_attribute_values(state, '上市季节', '上市年份季节'),
    ):
        if _matching(value, options, exact=False):
            return f'因为季节[{value}]被过滤'
    return None


def filter_no_sku(state: GoodsState, config: FilterConfig) -> str | None:
    return '因为[没有sku]被过滤' if config.no_sku and not state.sku else None


_FREIGHT_CHAR_MAP = str.maketrans({
    '：': ':',
    '￥': '¥',
    '～': '~',
    '－': '-',
    '（': '(',
    '）': ')',
    '，': ',',
})
_FREIGHT_NUM = r'(-?\d+(?:,\d{3})*(?:\.\d+)?)'
_RANGE_SEP = r'\s*[-~至到]\s*'
_NON_MONEY_UNIT = (
    r'(?!\s*(?:小时|分钟|秒|天|日|周|月|年'
    r'|(?:hr|hrs|hours?|day|days|kg|km|h|g)(?![A-Za-z0-9])'
    r'|[件个双盒瓶袋套箱支克斤%折]))'
)
_BARE_FREIGHT_RE = re.compile(
    rf'^\s*{_FREIGHT_NUM}(?:{_RANGE_SEP}{_FREIGHT_NUM})?\s*$'
)
_CURRENCY_PREFIX_RE = re.compile(
    rf'(?:[¥$]|rmb\s*){_FREIGHT_NUM}'
    rf'(?:{_RANGE_SEP}(?:[¥$]|rmb\s*)?{_FREIGHT_NUM})?',
    re.IGNORECASE,
)
_CURRENCY_SUFFIX_RE = re.compile(
    rf'{_FREIGHT_NUM}(?:{_RANGE_SEP}{_FREIGHT_NUM})?\s*[元块]'
)
_LABELED_FREIGHT_RE = re.compile(
    r'(?:(?:快递|平邮|顺丰|邮政|宅急送|运费|邮费)\s*:?\s*'
    r'|(?:ems|物流|货运|express|freight|shipping|postage)\s*(?::|\s)\s*)'
    rf'{_FREIGHT_NUM}(?:{_RANGE_SEP}{_FREIGHT_NUM})?{_NON_MONEY_UNIT}',
    re.IGNORECASE,
)
_CONDITIONAL_FREIGHT_RE = re.compile(
    r'满\s*[^,;。\n]*(?:包邮|免邮|免运费|免快递|减运费|减免)'
    r'|(?:拍|购|买|任选|凑单)\s*\d+\s*(?:[件个盒瓶袋套箱双支斤克]|kg)?\s*'
    r'起?\s*(?:包邮|免邮|免运费)'
    r'|\d+\s*(?:[件个盒瓶袋套箱双支元块斤克]|kg)\s*起?\s*'
    r'(?:包邮|免邮|免运费)'
    r'|(?:有条件|按条件|达到条件|满足条件|限时|会员|新客|首单|拼团|凑单|活动)'
    r'.{0,8}(?:包邮|免邮|免运费|免快递)'
    r'|(?:包邮|免邮|免运费).{0,8}(?:条件|门槛|限购)'
    r'|不满.{0,12}(?:运费|邮费|不包邮|收取|另计|\d)'
    r'|(?:部分|指定|偏远|个别|少数|特定|其他|其余|另外|以下|以上|非包邮|'
    r'包邮|不包邮|不同|各)\s*(?:地区|区域|省份|省市|城市)'
    r'|(?:按|分|依|视|看|根据)\s*(?:地区|区域|省份|省市|地址|收货地|'
    r'收货地址|距离|重量|体积|件数|阶梯)'
    r'|(?:地区|区域|省份|收货地|收货地址).{0,8}'
    r'(?:计费|收费|另计|不同|为准|免邮|包邮|不包邮|除外)'
    r'|(?:除|不含).{1,24}(?:外|包邮|免邮|免运费|不包邮)'
    r'|除外'
    r'|(?:仅限|只限|(?<![无不有])限)\s*[\u4e00-\u9fffA-Za-z0-9、,/]+?'
    r'(?:地区|区域|省|市|江浙沪|京津冀|珠三角|包邮|免邮|免运费)'
    r'|(?:江浙沪皖?|京津冀|珠三角|东三省|港澳台|新疆|西藏|青海|宁夏|'
    r'内蒙古|甘肃|海南).{0,12}'
    r'(?:包邮|免邮|免运费|不包邮|加收|另计|补运费|补差价|运费|\d)'
    r'|(?:(?<!没)有包邮|部分包邮|半包邮)'
    r'|free\s+(?:shipping\s+)?(?:over|above|on\s+orders|for\s+orders|'
    r'if|when|in\s+select|certain\s+regions|some\s+areas)'
    r'|(?:by|per|depends\s+on)\s+'
    r'(?:region|area|location|address|weight|distance)'
    r'|except\s+(?:remote|certain|some)',
    re.IGNORECASE,
)
_CHARGED_FREIGHT_RE = re.compile(
    r'(?:不包邮|不免运费|不免邮|非包邮|没有包邮|未包邮|无包邮'
    r'|没有免运费|未免运费|运费到付|邮费到付|快递到付'
    r'|(?<!不)(?:^|[\s,:])到付(?:$|[\s,])'
    r'|买家承担运费|运费买家承担|邮费买家承担'
    r'|运费自理|邮费自理|运费自付|邮费自付'
    r'|运费另计|邮费另计|另付运费|需付运费|需另付邮费'
    r'|not\s+free\s+shipping|buyer\s+pays\s+shipping|freight\s+collect)',
    re.IGNORECASE,
)
_FREE_FREIGHT_RE = re.compile(
    r'(?:(?<![不非未无莫没])(?:免运费|免邮费|免快递费|免邮|包邮)'
    r'|零运费|卖家承担运费|商家承担运费|运费全免'
    r'|(?<!not\s)free\s+shipping|(?<![a-z-])free(?![a-z-]))',
    re.IGNORECASE,
)


class FreightClue(StrEnum):
    """Buyer-facing freight hint parsed from raw ``delivery.freight``."""

    CHARGED = 'charged'
    FREE = 'free'
    UNKNOWN = 'unknown'


def _extract_freight_amounts(text: str) -> list[Decimal] | None:
    """Return non-negative monetary values, or None when an invalid negative."""
    if match := _BARE_FREIGHT_RE.fullmatch(text):
        patterns = ((match,),)
    else:
        patterns = (
            _CURRENCY_PREFIX_RE.finditer(text),
            _CURRENCY_SUFFIX_RE.finditer(text),
            _LABELED_FREIGHT_RE.finditer(text),
        )
    amounts: list[Decimal] = []
    seen_spans: set[tuple[int, int]] = set()
    for matches in patterns:
        for item in matches:
            for group_index in (1, 2):
                raw = item.group(group_index)
                if raw is None:
                    continue
                span = item.span(group_index)
                if span in seen_spans:
                    continue
                seen_spans.add(span)
                number = _numeric(raw.replace(',', ''))
                if number is None or number < 0:
                    return None
                amounts.append(number)
    return amounts


def parse_delivery_freight(freight: Any) -> FreightClue:
    """Classify raw ``delivery.freight`` into a buyer-facing precheck clue.

    Buyer-page text is only a precheck clue: conditional/regional rules and
    unknown text resolve to ``FreightClue.UNKNOWN`` rather than being treated
    as charged or unconditional free shipping.
    """
    if isinstance(freight, bool) or freight is None:
        return FreightClue.UNKNOWN
    if isinstance(freight, (int, float, Decimal)):
        number = _numeric(freight)
        if number is None or number < 0:
            return FreightClue.UNKNOWN
        return FreightClue.FREE if number == 0 else FreightClue.CHARGED
    if not isinstance(freight, str):
        return FreightClue.UNKNOWN
    text = freight.translate(_FREIGHT_CHAR_MAP).strip()
    if not text or _CONDITIONAL_FREIGHT_RE.search(text):
        return FreightClue.UNKNOWN
    amounts = _extract_freight_amounts(text)
    if amounts is None:
        return FreightClue.UNKNOWN
    has_positive = any(amount > 0 for amount in amounts)
    has_zero = bool(amounts) and all(amount == 0 for amount in amounts)
    if amounts and not has_zero and any(amount == 0 for amount in amounts):
        return FreightClue.UNKNOWN
    has_charged_kw = bool(_CHARGED_FREIGHT_RE.search(text))
    has_free_kw = bool(_FREE_FREIGHT_RE.search(text))
    if (has_charged_kw and (has_free_kw or has_zero)) or (
        has_free_kw and has_positive
    ):
        return FreightClue.UNKNOWN
    if has_charged_kw or has_positive:
        return FreightClue.CHARGED
    if has_free_kw or has_zero:
        return FreightClue.FREE
    return FreightClue.UNKNOWN


def filter_not_bao_you(state: GoodsState, config: FilterConfig) -> str | None:
    if not config.not_bao_you:
        return None
    delivery = _field(state, 'delivery')
    if delivery is None and isinstance(state.source_detail, Mapping):
        delivery = state.source_detail.get('delivery')
    known = ('free_shipping', 'freeShipping', 'isBaoYou', 'baoYou')
    flags = _extra_values(state, *known)
    if isinstance(delivery, Mapping):
        flags.extend(delivery.get(key) for key in known)
    if any(flag is False for flag in flags):
        return '因为[不包邮]被过滤'
    if any(flag is True for flag in flags):
        return None
    if isinstance(delivery, Mapping):
        if (
            parse_delivery_freight(delivery.get('freight'))
            is FreightClue.CHARGED
        ):
            return '因为[不包邮]被过滤'
    return None


def filter_price(
    state: GoodsState,
    config: FilterConfig,
    row: SkuRow | None = None,
    *,
    index: int = 0,
) -> str | None:
    if row is None:
        price = _numeric(state.price)
        bounds = config.price
        if price is not None and not bounds.min <= price <= bounds.max:
            return f'价格￥{price:.2f}命中条件'
    else:
        price = _numeric(row.get('price'))
        bounds = config.sku_price
        too_low = bounds.min > 0 or bounds.enabled
        too_high = bounds.max < _DEFAULT_PRICE_MAX or bounds.enabled
        if price is not None and (
            (too_low and price <= bounds.min)
            or (too_high and price >= bounds.max)
        ):
            return (
                f'sku[{index}]因价格({price:.2f})不满足'
                f'({bounds.min:.2f})-({bounds.max:.2f})被过滤'
            )
    return None


def filter_seller(state: GoodsState, config: FilterConfig) -> str | None:
    words = _words(config.seller)
    raw_seller = _field(state, 'seller')
    extra_seller = (
        [raw_seller.get('shopName'), raw_seller.get('sellerNick')]
        if isinstance(raw_seller, Mapping)
        else []
    )
    for name in _values([
        *_extra_values(state, 'shop_name', 'seller_nick', 'seller'),
        *extra_seller,
    ]):
        if _matching(name, words, exact=True):
            return f'因为店铺[{name}]被过滤'
    return None


def filter_sku(
    state: GoodsState, config: FilterConfig, row: SkuRow | None = None
) -> str | None:
    words = _words(config.sku)
    for sku in state.sku if row is None else (row,):
        for text in _sku_texts(state, sku):
            if word := _matching(text, words):
                return f'sku含有关键字:{word}'
    return None


def filter_title(state: GoodsState, config: FilterConfig) -> str | None:
    title = state.title or ''
    if word := _matching(title, _words(config.title)):
        return f'标题含有[{word}]被过滤'
    if config.title_max_len is not None and len(title) > config.title_max_len:
        return '标题过长'
    return None


def _description_texts(value: Any):
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for key in ('text', 'html', 'content', 'description', 'detail'):
            yield from _description_texts(value.get(key))
    elif isinstance(value, (tuple, list)):
        for item in value:
            yield from _description_texts(item)


def filter_desc(state: GoodsState, config: FilterConfig) -> str | None:
    words = _words(config.desc)
    for text in _description_texts((state.description, _field(state, 'desc'))):
        if word := _matching(text, words):
            return f'描述含有[{word}]被过滤'
    return None


def filter_ku_cun(state: GoodsState, config: FilterConfig) -> str | None:
    value = _numeric(state.stock)
    lower = config.ku_cun.min
    return (
        f'总库存({value})少于({lower})'
        if value is not None and value < lower
        else None
    )


def filter_sku_ku_cun(
    state: GoodsState, config: FilterConfig, row: SkuRow, *, index: int = 0
) -> str | None:
    value = _numeric(row.get('store', row.get('quantity')))
    bounds = config.sku_ku_cun
    if (bounds.min > 0 or bounds.enabled) and (
        value is not None and value <= bounds.min
    ):
        return f'sku[{index}]因库存({value})不高于({bounds.min})被过滤'
    return None


def filter_sale(state: GoodsState, config: FilterConfig) -> str | None:
    value = _numeric(_field(state, 'sold'))
    lower = config.sale.min
    return (
        f'销量({value})少于({lower})'
        if value is not None and value < lower
        else None
    )


class _DescriptionImages(HTMLParser):
    count = 0

    def handle_starttag(self, tag, attrs):
        if tag == 'img' and any(
            value for name, value in attrs if name == 'src'
        ):
            self.count += 1


def _description_image_count(state: GoodsState) -> int:
    if isinstance(state.description, (list, tuple)) and state.description:
        return sum(
            bool(row)
            if isinstance(row, str)
            else (
                isinstance(row, Mapping)
                and row.get('type', 'image') == 'image'
                and any(row.get(key) for key in ('url', 'image', 'src'))
            )
            for row in state.description
        )
    desc = _field(state, 'desc')
    html = desc.get('html') if isinstance(desc, Mapping) else desc
    if isinstance(html, str):
        parser = _DescriptionImages()
        parser.feed(html)
        parser.close()
        return parser.count
    return 0


def filter_detail_img(state: GoodsState, config: FilterConfig) -> str | None:
    lower = config.detail_img.min
    if not lower:
        return None
    count = _description_image_count(state)
    return f'详情图数量({count})少于({lower})' if count < lower else None


def filter_type(state: GoodsState, config: FilterConfig) -> str | None:
    if 'all' in _words(config.type) and any(
        flag is True
        for flag in _extra_values(state, 'violation', 'is_violation')
    ):
        return '因为[违规]被过滤'
    return None


_GOODS_RULES = (
    filter_black,
    filter_brand,
    filter_cat,
    filter_cat_name,
    filter_eng,
    filter_ji_jie,
    filter_no_sku,
    filter_not_bao_you,
    filter_price,
    filter_seller,
    filter_title,
    filter_desc,
    filter_ku_cun,
    filter_sale,
    filter_detail_img,
    filter_type,
)


def run_filters(
    state: GoodsState | Mapping[str, Any],
    config: FilterConfig | Mapping[str, Any] | None = None,
) -> FilterOutcome:
    """Reject goods or retain surviving SKU rows in their original order."""
    state = (
        state
        if isinstance(state, GoodsState)
        else GoodsState.model_validate(state)
    )
    config = (
        config
        if isinstance(config, FilterConfig)
        else FilterConfig.model_validate(config or {})
    )
    copy = state.model_copy(deep=True)
    reasons = [
        reason for rule in _GOODS_RULES if (reason := rule(copy, config))
    ]
    if config.sku_option == 'goods' and (reason := filter_sku(copy, config)):
        reasons.append(reason)
    if reasons:
        return FilterOutcome(False, tuple(reasons), copy)
    kept, dropped = [], []
    for index, row in enumerate(copy.sku):
        reason = (
            (
                filter_sku(copy, config, row)
                if config.sku_option == 'sku'
                else None
            )
            or filter_price(copy, config, row, index=index)
            or filter_sku_ku_cun(copy, config, row, index=index)
        )
        if reason:
            path = row.get('path') or row.get('propPath') or row.get('skuId')
            dropped.append(str(index if path is None else path))
            reasons.append(reason)
        else:
            kept.append(row)
    copy.sku = kept
    if dropped and not kept:
        reasons.append('因为[没有sku]被过滤')
    return FilterOutcome(
        not dropped or bool(kept), tuple(reasons), copy, tuple(dropped)
    )
