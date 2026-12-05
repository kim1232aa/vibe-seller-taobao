"""One-click fix hooks, with observed fields kept apart from local strategies.

The notes confirm the title options, editor DTO/weight, 3:4 key aliases,
Taobao no-brand flag, r_cat_id mapping and existence of price conversion and
outer-ID hooks. They do not establish Go execution order, price adjustment
arithmetic, title randomization, shop options or the actual wire field names.
The binary has 25 named Response.Fix methods plus model.fixSubmitData.
"""

from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from random import Random, SystemRandom
import re
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field

from app.taobao_collect.detail import strip_cdn_suffix
from app.taobao_publish.category_fallback import (
    CategoryFallbackConfig,
    apply_category_fallback,
)
from app.taobao_publish.payload_dto import (
    GoodsState,
    serialize_goods_payload,
    with_dual_3_4_keys,
)
from app.taobao_publish.upload import ImageRoute

PriceUnit = Literal['yuan', 'fen']


class TitleReplacement(BaseModel):
    old: str = ''
    new: str = ''


class FormatTitle(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    prefix: str = ''
    suffix: str = ''
    replace: tuple[TitleReplacement, ...] = ()
    delete: str | tuple[str, ...] = ''
    delete_type: tuple[
        Literal['brand', 'space', 'number', 'abc', '【】'], ...
    ] = Field(default=(), alias='deleteType')
    rand: int = Field(default=0, ge=0, le=999)
    rand_chars: str = ''


class PriceAdjustment(BaseModel):
    """Explicit local rule: multiply, add, subtract cut, and round half up."""

    model_config = ConfigDict(extra='forbid')

    multiply: Decimal = Decimal(1)
    add: Decimal = Decimal(0)
    cut: Decimal = Decimal(0)


class ReleaseImages(BaseModel):
    model_config = ConfigDict(extra='forbid', populate_by_name=True)

    no_pc_pic: bool = Field(False, alias='NoPcPic')
    no_app_pic: bool = Field(False, alias='NoAppPic')
    auto_clear_description: bool = Field(False, alias='AutoClearDescription')
    header_remove: int = Field(0, ge=0, alias='ReleaseHeaderImgRemove')
    footer_remove: int = Field(0, ge=0, alias='ReleaseFooterImgRemove')
    download_count: int = Field(0, ge=0, alias='ReleaseDownloadImgCount')
    sku_main: bool = Field(False, alias='IsSkuMainPic')
    random_main_positions: bool = Field(False, alias='IsRandomMainImgPos')
    custom_main: bool = Field(False, alias='IsCustomMainImage')
    custom_main_images: list[str] = Field(
        default_factory=list, alias='CustomMainImages'
    )
    delete_main: bool = Field(False, alias='DeleteMImages')
    is_three_four_image: bool | None = Field(None, alias='IsThreeFourImage')
    pic_upload_path: int | None = Field(None, ge=0, alias='PicUploadPath')
    upload_route: ImageRoute = ImageRoute.RANDOM


class FixConfig(BaseModel):
    """Unknown Go logic is an opt-in local policy, not a default wire guess."""

    model_config = ConfigDict(extra='forbid', populate_by_name=True)

    format_title: FormatTitle = Field(
        default_factory=FormatTitle, alias='formatTitle'
    )
    taobao_no_brand: Literal[0, 1] = Field(default=0, alias='taobaoNoBrand')
    brand_name: str | None = Field(default=None, alias='brandName')
    target_category: str | int | None = None
    category_map: dict[str | int, str | int | dict[str, Any]] = Field(
        default_factory=dict
    )
    taobao_category_map: dict[str | int, str | int | dict[str, Any]] = Field(
        default_factory=dict
    )
    category_fallback: CategoryFallbackConfig | None = Field(
        default=None, alias='categoryFallback'
    )
    outer_id: str | int | None = None
    strip_cdn_suffix: bool = False
    image_replacements: dict[str, str] = Field(default_factory=dict)
    price_unit: PriceUnit = 'yuan'
    sku_price_unit: PriceUnit = 'yuan'
    edit_price: PriceAdjustment | None = Field(default=None, alias='editPrice')
    yun_fei: dict[str, Any] | None = Field(default=None, alias='yunFei')
    dual_3_4_keys: bool = True
    response_values: dict[str, dict[str, Any]] = Field(default_factory=dict)
    release_images: ReleaseImages = Field(default_factory=ReleaseImages)


FixStrategy = Callable[[GoodsState], GoodsState]


@dataclass(frozen=True)
class FixContext:
    target_platform: str | None = None
    rng: Random = field(default_factory=SystemRandom)
    strategies: Mapping[str, FixStrategy] = field(default_factory=dict)


@dataclass(frozen=True)
class FixChainResult:
    state: GoodsState
    payload: dict[str, Any]
    applied: tuple[str, ...]
    unverified: tuple[str, ...]


def _patch(state: GoodsState, **fields: Any) -> GoodsState:
    return state.model_copy(update=deepcopy(fields)) if fields else state


def _platform(state: GoodsState, context: FixContext | None) -> str:
    return (context.target_platform if context else None) or state.platform


def _brand_names(state: GoodsState) -> tuple[str, ...]:
    values: list[Any] = [
        getattr(state, key, None)
        for key in ('brand', 'brand_name', 'brandName')
    ]
    values.extend(
        row.get('val')
        for row in state.paramsArr
        if row.get('key') in ('品牌', 'brand')
    )
    for collection in (
        getattr(state, 'group_props', None),
        getattr(state, 'props', None),
    ):
        if isinstance(collection, (list, tuple)):
            for row in collection:
                if isinstance(row, Mapping) and row.get('name') in (
                    '品牌',
                    'brand',
                ):
                    values.append(row.get('values', row.get('value')))
    return tuple(
        dict.fromkeys(
            name
            for value in values
            for name in (
                value if isinstance(value, (list, tuple)) else (value,)
            )
            if isinstance(name, str) and name
        )
    )


def fixTitle(state: GoodsState, config: FixConfig, context=None) -> GoodsState:
    """Observed formatTitle options; the order and random alphabet are local."""
    fmt = config.format_title
    if state.title is None:
        return state
    title = state.title
    delete = (
        fmt.delete.splitlines() if isinstance(fmt.delete, str) else fmt.delete
    )
    for word in delete:
        if word.strip():
            title = title.replace(word.strip(), '')
    if 'brand' in fmt.delete_type:
        for brand in sorted(_brand_names(state), key=len, reverse=True):
            title = re.sub(re.escape(brand), '', title, flags=re.IGNORECASE)
    for kind, pattern in (
        ('【】', r'【[^】]*】'),
        ('space', r'\s+'),
        ('number', r'[0-9]'),
        ('abc', r'[a-zA-Z]'),
    ):
        if kind in fmt.delete_type:
            title = re.sub(pattern, '', title)
    for replacement in fmt.replace:
        if replacement.old:
            title = title.replace(replacement.old, replacement.new)
    if fmt.rand and fmt.rand_chars:
        rng = context.rng if context else SystemRandom()
        for _ in range(fmt.rand):
            index = rng.randrange(len(title) + 1)
            title = title[:index] + rng.choice(fmt.rand_chars) + title[index:]
    return _patch(state, title=fmt.prefix + title + fmt.suffix)


def fixCat(state: GoodsState, config: FixConfig, context=None) -> GoodsState:
    """Use only the caller's explicit destination category (local policy)."""
    if config.target_category is None:
        return state
    return _patch(state, cateId=config.target_category)


def _mapped_category(state: GoodsState, mapping: Mapping) -> GoodsState:
    entry = mapping.get(state.cateId, mapping.get(str(state.cateId)))
    value = entry.get('r_cat_id') if isinstance(entry, Mapping) else entry
    if value is not None and value != '':
        return _patch(state, cateId=value)
    return state


def fixRCat(state: GoodsState, config: FixConfig, context=None) -> GoodsState:
    """Use an explicit r_cat_id mapping only."""
    return _mapped_category(state, config.category_map)


def fixRCatTaobao(
    state: GoodsState, config: FixConfig, context=None
) -> GoodsState:
    """Apply a separately configured Taobao category mapping."""
    if _platform(state, context) == 'taobao':
        return _mapped_category(state, config.taobao_category_map)
    return state


def _image_url(value: Any, config: FixConfig) -> Any:
    if not isinstance(value, str) or not value:
        return value
    if value in config.image_replacements:
        return config.image_replacements[value]
    if not config.strip_cdn_suffix:
        return value
    try:
        host = urlsplit(
            value if '://' in value or value.startswith('//') else f'//{value}'
        ).hostname
    except ValueError:
        return value
    if host and (
        host == 'alicdn.com'
        or host.endswith('.alicdn.com')
        or 'taobaocdn' in host
    ):
        return strip_cdn_suffix(value)
    if re.match(r'^(?:imgextra|bao|tps|i[0-9]/[0-9]+)/', value):
        return strip_cdn_suffix(value)
    return value


def fixDescImage(
    state: GoodsState, config: FixConfig, context=None
) -> GoodsState:
    """Rewrite known description image slots, not the unknown mobile schema."""
    if not isinstance(state.description, list):
        return state
    description = deepcopy(state.description)
    for index, row in enumerate(description):
        if isinstance(row, dict):
            if row.get('type', 'image') == 'image':
                for key in ('image', 'url', 'src'):
                    if key in row:
                        row[key] = _image_url(row[key], config)
        else:
            description[index] = _image_url(row, config)
    return _patch(state, description=description)


def fixImage(state: GoodsState, config: FixConfig, context=None) -> GoodsState:
    """Rewrite color and SKU images without changing PID/VID associations."""
    props = deepcopy(state.saleProp)
    sku = deepcopy(state.sku)
    for prop in props:
        for value in prop.get('value') or ():
            if isinstance(value, dict) and 'image' in value:
                value['image'] = _image_url(value['image'], config)
    for row in sku:
        if 'image' in row:
            row['image'] = _image_url(row['image'], config)
    return _patch(state, saleProp=props, sku=sku)


def fixMaiImg(state: GoodsState, config: FixConfig, context=None) -> GoodsState:
    """Select and rewrite each ordered main-image slot independently."""
    rules = config.release_images
    if rules.custom_main:
        square = list(rules.custom_main_images)
    elif rules.sku_main:
        square = list(
            dict.fromkeys(
                value['image']
                for prop in state.saleProp
                for value in prop.get('value') or ()
                if isinstance(value, Mapping)
                and isinstance(value.get('image'), str)
                and value['image']
            )
        )
    else:
        square = list(state.mainImage)
    vertical = [] if rules.delete_main else list(state.threeToFourImage)
    if rules.is_three_four_image is False:
        vertical = []
    if rules.random_main_positions:
        rng = context.rng if context else SystemRandom()
        rng.shuffle(square)
        rng.shuffle(vertical)
    values = {
        'mainImage': [_image_url(img, config) for img in square],
        'threeToFourImage': [_image_url(img, config) for img in vertical],
    }
    if rules.is_three_four_image is not None:
        values['is_three_four_image'] = rules.is_three_four_image
    return _patch(state, **values)


def fixOuterId(
    state: GoodsState, config: FixConfig, context=None
) -> GoodsState:
    """Use an explicit outer ID; Go formatting is unverified."""
    if config.outer_id is None:
        return state
    return _patch(state, huoHao=config.outer_id)


def FixPrice(
    value: str | int | float | Decimal,
    *,
    source_unit: PriceUnit = 'yuan',
    target_unit: PriceUnit = 'yuan',
    adjustment: PriceAdjustment | None = None,
) -> str | int:
    """Convert yuan/fen; rounding and optional pricing formula are local."""
    try:
        if isinstance(value, str):
            value = value.strip().removeprefix('￥').removeprefix('¥').strip()
        amount = Decimal(str(value))
        if not amount.is_finite():
            raise ValueError('Price must be finite')
        if source_unit == 'fen':
            amount /= 100
        if adjustment is not None:
            amount = (
                amount * adjustment.multiply + adjustment.add - adjustment.cut
            )
        amount = amount.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    except InvalidOperation as exc:
        raise ValueError('Price is not a decimal amount') from exc
    return int(amount * 100) if target_unit == 'fen' else format(amount, '.2f')


def fixPrice(state: GoodsState, config: FixConfig, context=None) -> GoodsState:
    """Normalize item price only on explicit conversion or adjustment."""
    if state.price is None or (
        config.edit_price is None and config.price_unit == 'yuan'
    ):
        return state
    return _patch(
        state,
        price=FixPrice(
            state.price,
            source_unit=config.price_unit,
            adjustment=config.edit_price,
        ),
    )


def fixSkuPrice(
    state: GoodsState, config: FixConfig, context=None
) -> GoodsState:
    """Apply the explicit input unit and adjustment to each priced SKU."""
    if config.edit_price is None and config.sku_price_unit == 'yuan':
        return state
    sku = deepcopy(state.sku)
    for row in sku:
        if row.get('price') is not None:
            row['price'] = FixPrice(
                row['price'],
                source_unit=config.sku_price_unit,
                adjustment=config.edit_price,
            )
    return _patch(state, sku=sku)


def fixYunFei(state: GoodsState, config: FixConfig, context=None) -> GoodsState:
    """Apply supplied freight fields without inventing a template."""
    return (
        state
        if config.yun_fei is None
        else _patch(state, yunFei=config.yun_fei)
    )


def _response(state, config, context, name):
    values = config.response_values.get(name)
    if values:
        state = GoodsState.model_validate({
            **state.model_dump(),
            **deepcopy(values),
        })
    if context and (strategy := context.strategies.get(name)):
        state = strategy(state.model_copy(deep=True))
        if not isinstance(state, GoodsState):
            raise TypeError(f'{name} must return GoodsState')
    return state


def FixBrand(state: GoodsState, config: FixConfig, context=None) -> GoodsState:
    """Apply the observed no-brand intent to local brand and params."""
    name = config.brand_name
    if _platform(state, context) == 'taobao' and (
        config.taobao_no_brand or name == '强制设置为无品牌'
    ):
        name = '无品牌'
    if name is not None:
        params = [
            {**entry, 'val': name}
            if entry.get('key') in ('品牌', 'brand')
            else entry
            for entry in state.paramsArr
        ]
        if not any(entry.get('key') in ('品牌', 'brand') for entry in params):
            params.append({'key': '品牌', 'val': name})
        state = _patch(state, brand=name, paramsArr=params)
    return _response(state, config, context, 'FixBrand')


def FixBindProp(
    state: GoodsState, config: FixConfig, context=None
) -> GoodsState:
    """Opt-in binding rules; original Go method body unverified."""
    return _response(state, config, context, 'FixBindProp')


def FixCccCertify(
    state: GoodsState, config: FixConfig, context=None
) -> GoodsState:
    """Use only supplied CCC fields; original Go method body unverified."""
    return _response(state, config, context, 'FixCccCertify')


def FixDescForShenbiMobile(
    state: GoodsState, config: FixConfig, context=None
) -> GoodsState:
    """Opt-in mobile description strategy; the Shenbi wire schema is unknown."""
    return _response(state, config, context, 'FixDescForShenbiMobile')


def FixImageVideoType(
    state: GoodsState, config: FixConfig, context=None
) -> GoodsState:
    """Opt-in media strategy; original Go body and type codes unverified."""
    return _response(state, config, context, 'FixImageVideoType')


def FixImages(state: GoodsState, config: FixConfig, context=None) -> GoodsState:
    """Opt-in post-normalization image strategy; Go body unverified."""
    return _response(state, config, context, 'FixImages')


def FixItemProp(
    state: GoodsState, config: FixConfig, context=None
) -> GoodsState:
    """Opt-in item property strategy; original Go method body unverified."""
    return _response(state, config, context, 'FixItemProp')


def FixItemQualification(
    state: GoodsState, config: FixConfig, context=None
) -> GoodsState:
    """Use supplied qualification values; original Go method body unverified."""
    return _response(state, config, context, 'FixItemQualification')


def FixKeyProp(
    state: GoodsState, config: FixConfig, context=None
) -> GoodsState:
    """Opt-in key property strategy; original Go method body unverified."""
    return _response(state, config, context, 'FixKeyProp')


def FixLocation(
    state: GoodsState, config: FixConfig, context=None
) -> GoodsState:
    """Opt-in location strategy; original Go method body unverified."""
    return _response(state, config, context, 'FixLocation')


def FixOuterId(
    state: GoodsState, config: FixConfig, context=None
) -> GoodsState:
    """Response hook after worker outer-ID hook; original Go body unverified."""
    return _response(state, config, context, 'FixOuterId')


def FixPriceAndQuantity(
    state: GoodsState, config: FixConfig, context=None
) -> GoodsState:
    """Opt-in adjustment after worker pricing; quantity logic is unverified."""
    return _response(state, config, context, 'FixPriceAndQuantity')


def FixSaleProp(
    state: GoodsState, config: FixConfig, context=None
) -> GoodsState:
    """Opt-in sale property strategy; original Go body unverified."""
    return _response(state, config, context, 'FixSaleProp')


def FixShelfTime(
    state: GoodsState, config: FixConfig, context=None
) -> GoodsState:
    """Opt-in listing time strategy; original Go units and body unverified."""
    return _response(state, config, context, 'FixShelfTime')


def FixShopcat(
    state: GoodsState, config: FixConfig, context=None
) -> GoodsState:
    """Opt-in shop category strategy; original Go method body unverified."""
    return _response(state, config, context, 'FixShopcat')


def FixShoppingTitle(
    state: GoodsState, config: FixConfig, context=None
) -> GoodsState:
    """Opt-in short title strategy; original Go method body unverified."""
    return _response(state, config, context, 'FixShoppingTitle')


def FixShouHou(
    state: GoodsState, config: FixConfig, context=None
) -> GoodsState:
    """Opt-in after-sales strategy; original Go method body unverified."""
    return _response(state, config, context, 'FixShouHou')


def FixSku(state: GoodsState, config: FixConfig, context=None) -> GoodsState:
    """Opt-in SKU remapping strategy; original Go method body unverified."""
    return _response(state, config, context, 'FixSku')


def FixThreeToFourImages(
    state: GoodsState, config: FixConfig, context=None
) -> GoodsState:
    """Accept both observed spellings; image generation inputs unverified."""
    alternate = getattr(state, 'threeToFourImages', None)
    if (
        alternate
        and not state.threeToFourImage
        and config.release_images.is_three_four_image is not False
        and not config.release_images.delete_main
    ):
        state = GoodsState.model_validate({
            **state.model_dump(),
            'threeToFourImage': [_image_url(url, config) for url in alternate],
        })
    return _response(state, config, context, 'FixThreeToFourImages')


def FixTitle(state: GoodsState, config: FixConfig, context=None) -> GoodsState:
    """Response hook after worker title editing; the Go body is unverified."""
    return _response(state, config, context, 'FixTitle')


def FixTmDeliveryTime(
    state: GoodsState, config: FixConfig, context=None
) -> GoodsState:
    """Opt-in Tmall delivery time strategy; original Go body unverified."""
    return _response(state, config, context, 'FixTmDeliveryTime')


def FixTmDescription(
    state: GoodsState, config: FixConfig, context=None
) -> GoodsState:
    """Opt-in Tmall description strategy; original Go body unverified."""
    return _response(state, config, context, 'FixTmDescription')


def FixTmExtractWay(
    state: GoodsState, config: FixConfig, context=None
) -> GoodsState:
    """Opt-in Tmall fulfillment strategy; original Go body unverified."""
    return _response(state, config, context, 'FixTmExtractWay')


def FixTmWirelessImages(
    state: GoodsState, config: FixConfig, context=None
) -> GoodsState:
    """Opt-in Tmall mobile image strategy; original Go body unverified."""
    return _response(state, config, context, 'FixTmWirelessImages')


WORKER_FIXES = (
    fixTitle,
    fixCat,
    fixRCat,
    fixRCatTaobao,
    fixDescImage,
    fixImage,
    fixMaiImg,
    fixOuterId,
    fixPrice,
    fixSkuPrice,
    fixYunFei,
)
RESPONSE_FIXES = (
    FixBindProp,
    FixBrand,
    FixCccCertify,
    FixDescForShenbiMobile,
    FixImageVideoType,
    FixImages,
    FixItemProp,
    FixItemQualification,
    FixKeyProp,
    FixLocation,
    FixOuterId,
    FixPrice,
    FixPriceAndQuantity,
    FixSaleProp,
    FixShelfTime,
    FixShopcat,
    FixShoppingTitle,
    FixShouHou,
    FixSku,
    FixThreeToFourImages,
    FixTitle,
    FixTmDeliveryTime,
    FixTmDescription,
    FixTmExtractWay,
    FixTmWirelessImages,
)


def fixSubmitData(
    state: GoodsState, config: FixConfig | None = None
) -> dict[str, Any]:
    """Serialize fixed editor state, not the unverified marketplace form."""
    payload = serialize_goods_payload(state)
    return (
        with_dual_3_4_keys(payload)
        if config is None or config.dual_3_4_keys
        else payload
    )


def FixSubmitData(
    state: GoodsState, config: FixConfig | None = None
) -> dict[str, Any]:
    """Local public alias, not a separately observed Response.Fix symbol."""
    return fixSubmitData(state, config)


def apply_fix_chain(
    state: GoodsState | Mapping[str, Any],
    config: FixConfig | Mapping[str, Any] | None = None,
    *,
    context: FixContext | None = None,
) -> FixChainResult:
    """Run hooks in local order without mutating the input."""
    config = (
        config
        if isinstance(config, FixConfig)
        else FixConfig.model_validate(config or {})
    )
    state = (
        state
        if isinstance(state, GoodsState)
        else GoodsState.model_validate(state)
    )
    current = state.model_copy(deep=True)
    applied, unverified = [], []
    if config.format_title.rand and not config.format_title.rand_chars:
        unverified.append(
            'fixTitle: rand_chars required; Go alphabet unverified'
        )
    for fix in (*WORKER_FIXES, *RESPONSE_FIXES):
        name = fix.__name__
        if name.startswith('FixTm') and _platform(current, context) != 'tmall':
            continue
        if fix in WORKER_FIXES:
            updated = fix(current, config, context)
            updated = _response(updated, config, context, name)
        elif fix is FixPrice:
            updated = _response(current, config, context, name)
        else:
            updated = fix(current, config, context)
        if config.response_values.get(name) or (
            context and name in context.strategies
        ):
            unverified.append(
                f'{name}: caller strategy; original Go body unverified'
            )
        elif fix in RESPONSE_FIXES and fix not in (
            FixBrand,
            FixThreeToFourImages,
        ):
            unverified.append(f'{name}: original Go behavior unverified')
        if updated != current:
            applied.append(name)
        current = updated
    if config.category_fallback is not None:
        updated = apply_category_fallback(current, config.category_fallback)
        if updated != current:
            applied.append('fixCatFallback')
            current = updated
    return FixChainResult(
        current,
        fixSubmitData(current, config),
        tuple(applied),
        tuple(unverified),
    )


def iter_goods_image_urls(state: GoodsState):
    yield from state.mainImage
    yield from state.threeToFourImage
    if isinstance(state.description, list):
        for row in state.description:
            if isinstance(row, str):
                yield row
            elif (
                isinstance(row, Mapping) and row.get('type', 'image') == 'image'
            ):
                yield from (row.get(key) for key in ('image', 'url', 'src'))
    for prop in state.saleProp:
        for value in prop.get('value') or ():
            if isinstance(value, Mapping):
                yield value.get('image')
    yield from (row.get('image') for row in state.sku)
