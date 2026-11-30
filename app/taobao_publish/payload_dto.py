"""One-click editor DTO; this is not the marketplace submit form."""

from collections.abc import Mapping
from copy import deepcopy
import json
import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator


class EditWeight(BaseModel):
    """Dimensions in millimetres and weight in kilograms, without conversion."""

    model_config = ConfigDict(extra='allow')

    long: int | float | str | None = None
    width: int | float | str | None = None
    height: int | float | str | None = None
    weight: int | float | str | None = None


class GoodsState(BaseModel):
    """Editable fields retain the JS names, with an independent source copy."""

    model_config = ConfigDict(extra='allow')

    sourceId: str | int = ''  # noqa: N815
    platform: str = 'taobao'
    title: str | None = None
    shortTitle: str | None = None  # noqa: N815
    notes: str | None = None
    huoHao: str | int | None = None  # noqa: N815
    cateId: str | int | None = None  # noqa: N815
    shopCateName: str | None = None  # noqa: N815
    editWeight: EditWeight | None = Field(default_factory=EditWeight)  # noqa: N815
    paramsArr: list[dict[str, Any]] = Field(default_factory=list)  # noqa: N815
    saleProp: list[dict[str, Any]] = Field(default_factory=list)  # noqa: N815
    sku: list[dict[str, Any]] = Field(default_factory=list)
    mainImage: list[str] = Field(default_factory=list)  # noqa: N815
    threeToFourImage: list[str] = Field(default_factory=list)  # noqa: N815
    description: Any = Field(default_factory=list)
    videoUrl: str | None = None  # noqa: N815
    videoId: str | int | None = None  # noqa: N815
    price: str | int | float | None = None
    stock: str | int | None = None
    source_detail: dict[str, Any] = Field(default_factory=dict, repr=False)

    @model_validator(mode='before')
    @classmethod
    def _source_from_id(cls, value: Any) -> Any:
        if not isinstance(value, Mapping) or 'id' not in value:
            return value
        fields = dict(value)
        item_id = fields.pop('id')
        if item_id is not None:
            source, separator, platform = str(item_id).rpartition('_')
            fields.setdefault('sourceId', source if separator else item_id)
            if separator and platform:
                fields.setdefault('platform', platform)
        return fields

    @property
    def id(self) -> str:
        return f'{self.sourceId}_{self.platform}'


def compact_weight(
    weight: EditWeight | Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    """The editor's I(): omit only null fields; return null if none remain."""
    if weight is None:
        return None
    fields = weight.model_dump() if isinstance(weight, EditWeight) else weight
    return {key: v for key, v in fields.items() if v is not None} or None


def _json(value: Any) -> str:
    return json.dumps(
        value, ensure_ascii=False, separators=(',', ':'), allow_nan=False
    )


def _object_entries(value: Any) -> list[tuple[str, Any]]:
    if value is None:
        raise TypeError('Object.entries does not accept null params')
    if isinstance(value, dict):
        indices = [
            k
            for k in value
            if re.fullmatch(r'0|[1-9][0-9]{0,9}', k) and int(k) < 2**32 - 1
        ]
        indexed = set(indices)
        ordered = (
            *sorted(indices, key=int),
            *(k for k in value if k not in indexed),
        )
        return [(key, value[key]) for key in ordered]
    if isinstance(value, (list, str)):
        return [(str(i), entry) for i, entry in enumerate(value)]
    return []


def serialize_goods_payload(
    state: GoodsState | Mapping[str, Any],
) -> dict[str, Any]:
    """The editor's f(): clone and encode only params and description twice."""
    s = (
        state
        if isinstance(state, GoodsState)
        else GoodsState.model_validate(state)
    )
    params = {
        str(entry['key']): entry.get('val')
        for entry in s.paramsArr
        if entry.get('key') is not None
    }
    return deepcopy({
        'id': s.id,
        'baseInfo': {
            'title': s.title,
            'shortTitle': s.shortTitle,
            'keywords': s.notes,
            'huoHao': s.huoHao,
            'cateId': s.cateId,
            'shopCateName': s.shopCateName,
            'editWeight': compact_weight(s.editWeight),
            'params': _json(dict(_object_entries(params))),
        },
        'skuInfo': {'saleProp': s.saleProp, 'sku': s.sku},
        'imageInfo': {
            'mainImage': s.mainImage,
            'threeToFourImage': s.threeToFourImage,
        },
        'descInfo': {'image': _json(s.description)},
        'videoInfo': s.videoUrl,
    })


def with_dual_3_4_keys(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Copy a DTO or imageInfo and expose both observed 3:4 spellings."""
    cloned = deepcopy(dict(payload))
    raw_images = cloned.get('imageInfo')
    images = raw_images if isinstance(raw_images, dict) else cloned
    singular, plural = 'threeToFourImage', 'threeToFourImages'
    if (
        singular in images
        and plural in images
        and images[singular] != images[plural]
    ):
        raise ValueError('Conflicting 3:4 image lists')
    value = images.get(singular, images.get(plural, []))
    images[singular], images[plural] = deepcopy(value), deepcopy(value)
    return cloned


def _reject_json_constant(value: str) -> None:
    raise ValueError(f'Invalid JSON constant: {value}')


def _parse_json(value: Any, default: Any) -> Any:
    try:
        return json.loads(value, parse_constant=_reject_json_constant)
    except (TypeError, ValueError):
        return default


def deserialize_goods_detail(
    raw: Mapping[str, Any] | None = None,
) -> GoodsState:
    """The editor's i()/w(): read a flat detail object, not a saved DTO."""
    data = deepcopy(dict(raw or {}))
    params = _parse_json(data.get('params'), {})
    data['description'] = _parse_json(data.get('description'), [])
    data['paramsArr'] = [
        {'key': key, 'val': value} for key, value in _object_entries(params)
    ]
    video = _mapping(data.get('video'))
    data['videoUrl'], data['videoId'] = video.get('url'), video.get('videoId')
    if data.get('editWeight') is None:
        data['editWeight'] = EditWeight()
    return GoodsState.model_validate(data)


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _first(data: Mapping[str, Any], *keys: str, default: Any = None) -> Any:
    return next((data[k] for k in keys if data.get(k) is not None), default)


def _price_alias(data: dict[str, Any]) -> None:
    if data.get('origin_price') is None and data.get('orign_price') is not None:
        data['origin_price'] = data['orign_price']


def _sale_props(detail: Mapping[str, Any]) -> list[dict[str, Any]]:
    groups = (
        detail.get('saleProp')
        or detail.get('sku_props')
        or detail.get('sale_props')
        or []
    )
    props = []
    for raw in groups:
        group = dict(_mapping(raw))
        values = []
        for entry in _first(group, 'value', 'values', default=[]):
            value = (
                dict(entry) if isinstance(entry, Mapping) else {'text': entry}
            )
            value.setdefault('text', value.get('name'))
            value.setdefault('image', '')
            value.setdefault('remark', '')
            values.append(value)
        group['value'] = values
        props.append(group)
    return props


def _sku_rows(
    detail: Mapping[str, Any], props: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    labels = {
        f'{group["pid"]}:{value["vid"]}': value['text']
        for group in props
        for value in group['value']
        if group.get('pid') is not None
        and value.get('vid') is not None
        and isinstance(value.get('text'), str)
    }
    rows = []
    for raw in _first(detail, 'sku', 'skus', default=[]):
        row = dict(_mapping(raw))
        sku_id = _first(row, 'skuId', 'sku_id')
        if sku_id is not None:
            row.setdefault('skuId', sku_id)
        prop_path = _first(row, 'propPath', 'prop_path')
        if prop_path is not None:
            row.setdefault('propPath', prop_path)
        segments = str(prop_path).split(';') if prop_path else []
        if segments and all(segment in labels for segment in segments):
            path = ';'.join(labels[segment] for segment in segments)
        else:
            path = prop_path
        row.setdefault('path', path)
        row.setdefault('price', None)
        row.setdefault('store', row.get('quantity'))
        row.setdefault('skuType', _first(row, 'outerId', 'outer_id'))
        _price_alias(row)
        rows.append(row)
    return rows


def _editable_params(detail: Mapping[str, Any]) -> list[dict[str, Any]]:
    if detail.get('paramsArr') is not None:
        return detail['paramsArr']
    sale_names = {
        str(entry.get('name'))
        for entry in (
            detail.get('sale_props')
            or detail.get('sku_props')
            or detail.get('saleProp')
            or ()
        )
        if isinstance(entry, Mapping) and entry.get('name') is not None
    }
    groups = detail.get('group_props')
    sources = (
        (groups, False),
        (detail.get('props'), bool(groups)),
        (_mapping(detail.get('desc')).get('item_properties'), True),
    )
    ordered: dict[Any, Any] = {}
    for props, skip_sale in sources:
        if isinstance(props, Mapping):
            entries = props.items()
        else:
            entries = (
                (name, _first(entry, 'values', 'value', 'val'))
                for entry in props or ()
                if isinstance(entry, Mapping)
                if (name := _first(entry, 'name', 'key')) is not None
            )
        for key, value in entries:
            if skip_sale and str(key) in sale_names:
                continue
            if ordered.get(key) in (None, '', [], {}):
                ordered[key] = value
    return [{'key': key, 'val': value} for key, value in ordered.items()]


def collected_detail_to_goods_state(
    detail: Mapping[str, Any],
    *,
    platform: str = 'taobao',
    source_item_id: str | int | None = None,
) -> GoodsState:
    """Keep every collector field; derive editable aliases without unit changes.

    A fully resolved pid:vid path gets display labels. The delimiter for the
    editor's own paths is unverified; unresolved paths stay exactly as read.
    """
    data = deepcopy(dict(detail))
    props = _sale_props(data)
    videos = data.get('videos') or ()
    video_url = _first(data, 'videoUrl', 'video_url')
    video = next(
        (
            v
            for v in videos
            if _mapping(v).get('url') == video_url and video_url
        ),
        _mapping(data.get('video')),
    )
    data.update({
        'sourceId': source_item_id
        if source_item_id is not None
        else _first(data, 'sourceId', 'item_id', 'itemId', 'id', default=''),
        'platform': platform,
        'shortTitle': _first(data, 'shortTitle', 'sub_title'),
        'notes': _first(data, 'notes', 'keywords'),
        'cateId': _first(data, 'cateId', 'category_id'),
        'huoHao': _first(data, 'huoHao', 'outerId', 'outer_id'),
        'stock': _first(
            data,
            'stock',
            'quantity',
            default=_mapping(data.get('seller_listing')).get('quantity'),
        ),
        'shopCateName': _first(data, 'shopCateName', 'shop_cate_name'),
        'editWeight': _first(data, 'editWeight', 'edit_weight', default={}),
        'mainImage': _first(data, 'mainImage', 'images', default=[]),
        'threeToFourImage': _first(
            data,
            'threeToFourImage',
            'threeToFourImages',
            'images_3_4',
            default=[],
        ),
        'description': _first(
            data,
            'description',
            default=_mapping(data.get('desc')).get('images', []),
        ),
        'paramsArr': _editable_params(data),
        'saleProp': props,
        'sku': _sku_rows(data, props),
        'videoUrl': video_url if video_url is not None else video.get('url'),
        'videoId': _first(
            data, 'videoId', 'video_id', default=video.get('videoId')
        ),
        'source_detail': deepcopy(dict(detail)),
    })
    _price_alias(data)
    return GoodsState.model_validate(data)


_TASK_COPY_FIELDS = (
    'addSku',
    'brandName',
    'caiGou',
    'cat',
    'cateRand',
    'chongFu',
    'code',
    'tbI',
    'colorImg',
    'desc',
    'editParams',
    'editPrice',
    'faHuo',
    'formatTitle',
    'imgConf',
    'is1688',
    'is1688Stop',
    'isBiMianWeiGui',
    'isNew',
    'isShangJia',
    'store',
    'mainImg',
    'shouHou',
    'speed',
    'update',
    'useReplace',
    'tfxSwitch',
)


def serialize_task_config(
    cfg: Mapping[str, Any], *, platform: str | None = None
) -> dict[str, Any]:
    """The task editor's ie(); already-enumerated configs pass through."""
    data = deepcopy(dict(cfg))
    sync = data.get('syncCloud')
    filters = dict(_mapping(data.get('filter')))
    if (
        type(sync) is int
        and sync in (1, 2)
        and isinstance(filters.get('cat'), str)
        and isinstance(data.get('sellerCat'), str)
    ):
        return data
    watermark = dict(_mapping(data.get('watermark')))
    freight = dict(_mapping(data.get('yunFei')))
    create = dict(_mapping(freight.get('create')))
    categories = filters.get('cat') or []
    filters['cat'] = (
        categories if isinstance(categories, str) else ' '.join(categories)
    )
    watermark['content'] = (watermark.get('content') or '').strip()
    freight['name'] = _first(freight, 'name', default='')
    create['faHuo'] = _first(create, 'faHuo', default='')
    freight['create'] = create
    picked_platform = (
        platform if platform is not None else data.get('platform', 'taobao')
    )
    no_brand = (
        picked_platform == 'taobao'
        and data.get('brandName') == '强制设置为无品牌'
    )
    return {
        **{key: data[key] for key in _TASK_COPY_FIELDS if key in data},
        'syncCloud': 1 if sync is True or sync == 1 else 2,
        'black': [],
        'taobaoNoBrand': int(no_brand),
        'maxSucNum': _first(data, 'maxSucNum', default=0),
        'timeInterval': _first(data, 'timeInterval', default=0),
        'catV2': data.get('catV2') or '',
        'tbCuoFang': [
            {
                key: row[key]
                for key in ('id', 'catPath', 'rootCatName')
                if key in row
            }
            for row in data.get('tbCuoFang') or []
        ],
        'tbCuoFangMod': _first(data, 'tbCuoFangMod', default=0),
        'multiplePoint': 1,
        'filter': filters,
        'sellerCat': 'use{' + ','.join(data.get('sellerCat') or []) + '}'
        if data.get('siteCatRadio') == 'use'
        else '',
        'watermark': watermark,
        'yunFei': freight,
    }
