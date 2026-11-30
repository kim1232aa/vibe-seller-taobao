"""Match collected SKU trees against explicit destination choices, not IDs alone."""

from collections import Counter
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
import re
from typing import Any
import unicodedata

from app.taobao_publish.listing_options import ListingOptionError
from app.taobao_publish.models import (
    PictureType,
    SkuProp,
    SkuPropValue,
    TaoSoftPic,
)
from app.taobao_publish.payload_dto import GoodsState


def _name(value: Any) -> str:
    if not isinstance(value, str):
        return ''
    return ''.join(unicodedata.normalize('NFKC', value).casefold().split())


def _id(value: Any) -> str:
    return (
        str(value)
        if isinstance(value, (str, int)) and not isinstance(value, bool)
        else ''
    )


def _rows(value: Any) -> list[Mapping[str, Any]]:
    return (
        [row for row in value if isinstance(row, Mapping)]
        if isinstance(value, list)
        else []
    )


def _label(row: Mapping[str, Any]) -> Any:
    return row.get('name') or row.get('text')


def _options(
    rows: list[Mapping[str, Any]], id_key: str
) -> list[dict[str, str]]:
    counts = Counter(_id(row.get(id_key)) for row in rows)
    return [
        {'id': _id(row[id_key]), 'name': _label(row)}
        for row in rows
        if row.get(id_key) is not None
        and _id(row[id_key])
        and counts[_id(row[id_key])] == 1
        and isinstance(_label(row), str)
        and _label(row).strip()
    ]


def _pick(
    options: list[dict[str, str]], label: Any, override: str | None
) -> str | None:
    if override is not None:
        return (
            override if any(row['id'] == override for row in options) else None
        )
    for match in (
        [row['id'] for row in options if row['name'] == label],
        [
            row['id']
            for row in options
            if _name(label) and _name(row['name']) == _name(label)
        ],
    ):
        if match:
            return match[0] if len(match) == 1 else None
    return None


def _target_props(model: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    values = model.get('formValues', {})
    if not isinstance(values, Mapping):
        return []
    return _rows(model.get('saleProps')) or _rows(values.get('saleProp'))


def has_target_sku_schema(model: Mapping[str, Any]) -> bool:
    values = model.get('formValues', {})
    return bool(model.get('saleProps')) or (
        isinstance(values, Mapping)
        and isinstance(values.get('saleProp'), Mapping)
        and bool(values['saleProp'])
    )


def has_custom_sku_schema(model: Mapping[str, Any]) -> bool:
    fields = model.get('formValues')
    return (
        isinstance(fields, Mapping)
        and not has_target_sku_schema(model)
        and not fields.get('saleProp')
        and bool(fields.get('customSaleProp'))
    )


def _custom_sku_template(model: Mapping[str, Any]) -> Mapping[str, Any]:
    fields = model['formValues']
    raw = fields.get('customSaleProp')
    groups = _rows(raw)
    if not (
        isinstance(raw, list)
        and len(raw) == len(groups) == 1
        and isinstance(fields.get('sku'), list)
    ):
        raise ListingOptionError('目标页自定义规格模板结构未验证，未提交。')
    template = groups[0]
    name = template.get('name')
    if not (
        template.get('uiType') == 'skuUniqueTitle'
        and template.get('maxPropItems') == 1
        and isinstance(name, str)
        and name.startswith('custom_')
        and template.get('value') == name
        and template.get('items') == []
    ):
        raise ListingOptionError('目标页不是空白单层自定义规格，未提交。')
    return template


def _sku_source_path(row: Mapping[str, Any]) -> Any:
    path = row.get('propPath') or row.get('prop_path')
    if not path and (props := _rows(row.get('props'))):
        return ';'.join(
            f'{part.get("id")}:{part.get("value")}' for part in props
        )
    return path


def _custom_names(
    group: Mapping[str, Any],
    template: Mapping[str, Any],
) -> list[tuple[str, str, str]]:
    pid = _id(group.get('pid'))
    if not pid:
        raise ListingOptionError('来源商品缺少自定义规格 ID，未提交。')
    raw = group.get('value')
    values = _rows(raw)
    if not isinstance(raw, list) or not values or len(raw) != len(values):
        raise ListingOptionError('来源商品缺少可用的自定义规格值，未提交。')
    limits = [
        template.get(name) for name in ('maxValueItems', 'maxValueLength')
    ]
    if any(type(limit) is not int or limit <= 0 for limit in limits):
        raise ListingOptionError('目标页未提供自定义规格限制，未提交。')
    max_items, max_length = limits
    if len(values) > max_items:
        raise ListingOptionError('自定义规格数量超过目标页限制，未提交。')
    items = []
    source_vids, names = set(), set()
    for value in values:
        raw_text = value.get('text') or value.get('name')
        vid = _id(value.get('vid'))
        if not isinstance(raw_text, str) or not raw_text.strip() or not vid:
            raise ListingOptionError(
                '自定义规格 SKU 缺少名称或来源 ID，未提交。'
            )
        name = raw_text.strip()
        length = sum(
            1 if ord(c) < 128 else 4 if ord(c) > 0xFFFF else 2 for c in name
        )
        if length > max_length:
            raise ListingOptionError('自定义规格名称超过长度限制，未提交。')
        if vid in source_vids or _name(name) in names:
            raise ListingOptionError('自定义规格名称或来源 ID 重复，未提交。')
        source_vids.add(vid)
        names.add(_name(name))
        items.append((f'{pid}:{vid}', name, value.get('image') or ''))
    return items


def _custom_price_stock(row: Mapping[str, Any]) -> tuple[str, str]:
    price = row.get('price')
    if price is None:
        price = row.get('skuPrice')
    stock = row.get('store')
    if stock is None:
        stock = row.get('quantity', row.get('skuStock'))
    price_text, stock_text = str(price).strip(), str(stock).strip()
    if not re.fullmatch(
        r'[0-9]+(?:\.[0-9]{1,2})?', price_text
    ) or not re.fullmatch(
        r'[0-9]+',
        stock_text,
    ):
        raise ListingOptionError('自定义规格 SKU 的价格或库存无效，未提交。')
    return price_text, stock_text


def _new_custom_value(used: set[int]) -> int:
    """Negative unique value IDs in the magnitude the live page assigns."""
    value = -len(used) - 0x2E5C3A10
    while value in used:
        value -= 1
    used.add(value)
    return value


def _match_sku_param(
    params: list[dict[str, Any]],
    definition: Mapping[str, Any],
) -> dict[str, Any] | None:
    """Match one collected param against a page SKU-param option list."""
    label = definition.get('label') or definition.get('name') or ''
    wanted = _name(label)
    texts = [
        str(row.get('val') if not isinstance(row.get('val'), list) else row['val'][0])
        for row in params
        if isinstance(row, Mapping)
        and isinstance(row.get('key'), str)
        and _name(row['key']) == wanted
    ]
    if not texts:
        return None
    options = [
        item for item in definition.get('options') or ()
        if isinstance(item, Mapping) and item.get('text') and item.get('value') is not None
    ]
    for text in texts:
        exact = [item for item in options if _name(item['text']) == _name(text)]
        if len(exact) == 1:
            return {'text': exact[0]['text'], 'value': exact[0]['value']}
    return None


def _sku_params_for_row(
    defs: list[dict[str, Any]],
    params: list[dict[str, Any]],
) -> tuple[dict[str, Any], list[str]]:
    """Return ``(row fields, missing labels)`` for required native SKU params."""
    fields: dict[str, Any] = {}
    missing: list[str] = []
    for definition in defs:
        key = definition.get('key')
        if not isinstance(key, str):
            continue
        matched = _match_sku_param(params, definition)
        if matched is not None:
            fields[key] = matched
        elif definition.get('required') is True:
            missing.append(definition.get('label') or key)
    return fields, missing


@dataclass(frozen=True)
class _NativeSkuGroup:
    key: str
    label: str
    options: list[dict[str, str]]
    values: dict[str, dict[str, Any]]


def _native_group(
    group: Mapping[str, Any],
    definition: Mapping[str, Any],
    overrides: Mapping[str, str],
) -> _NativeSkuGroup | None:
    enabled = [
        row for row in _rows(definition.get('options'))
        if not row.get('disabled')
    ]
    options = _options(enabled, 'value')
    by_id = {_id(row['value']): row for row in enabled if 'value' in row}
    raw_values = group.get('value')
    values = _rows(raw_values)
    if not values or len(values) != len(raw_values):
        return None
    mapped: dict[str, dict[str, Any]] = {}
    chosen_ids: set[str] = set()
    for value in values:
        vid = _id(value.get('vid'))
        dst = _pick(options, _label(value), overrides.get(f'vid:{vid}'))
        if not vid or not dst or vid in mapped or dst in chosen_ids or value.get('image'):
            return None
        target = by_id[dst]
        mapped[vid] = {'text': _label(target), 'value': target['value']}
        chosen_ids.add(dst)
    if overrides.keys() - {'pid', *(f'vid:{vid}' for vid in mapped)}:
        return None
    return _NativeSkuGroup(
        definition['key'], definition.get('label') or _label(group),
        options, mapped,
    )


def _custom_group_layout(
    groups: list[dict[str, Any]],
    definitions: list[dict[str, Any]],
    overrides: Mapping[str, Mapping[str, str]],
    custom_target: str,
) -> tuple[dict[str, Any], dict[str, _NativeSkuGroup]]:
    native: dict[str, _NativeSkuGroup] = {}
    custom = []
    seen: set[str] = set()
    for group in groups:
        pid = _id(group.get('pid'))
        if not pid or pid in seen:
            raise ListingOptionError('来源商品缺少规格 ID 或规格 ID 重复，未提交。')
        seen.add(pid)
        mapping = overrides.get(pid, {})
        requested = mapping.get('pid')
        if requested == custom_target or (len(groups) == 1 and not requested):
            custom.append(group)
            continue
        candidates = [
            definition for definition in definitions
            if isinstance(definition.get('key'), str)
            and definition['key'].startswith('skuParam_')
            and definition.get('multiple') is not True
            and (
                definition['key'] == requested if requested
                else definition.get('name') in (pid, f'p-{pid}')
            )
        ]
        match = _native_group(group, candidates[0], mapping) if len(candidates) == 1 else None
        if match is not None:
            native[pid] = match
        elif requested:
            raise ListingOptionError(
                f'SKU 属性「{_label(group) or pid}」不能保留在指定字段，未提交。'
            )
        else:
            custom.append(group)
    if overrides.keys() - seen:
        raise ListingOptionError('自定义规格包含未知映射，未提交。')
    if len(custom) != 1 or len({group.key for group in native.values()}) != len(native):
        raise ListingOptionError('目标页仅支持一组自定义商品规格，未提交。')
    return custom[0], native


def _custom_sku_paths(
    rows: list[dict[str, Any]],
    custom_pid: str,
    native: Mapping[str, _NativeSkuGroup],
) -> dict[str, tuple[dict[str, Any], dict[str, Any]]]:
    mapped_paths = {
        f'{pid}:{vid}': (group.key, value)
        for pid, group in native.items()
        for vid, value in group.values.items()
    }
    by_path = {}
    for row in rows:
        path = _sku_source_path(row)
        if not isinstance(path, str):
            raise ListingOptionError('来源商品规格与 SKU 组合不一致，未提交。')
        parts = path.split(';')
        custom = [part for part in parts if part.startswith(f'{custom_pid}:')]
        extra = [part for part in parts if part not in custom]
        if len(custom) != 1 or any(part not in mapped_paths for part in extra):
            raise ListingOptionError('SKU 组合含未匹配的属性值，未提交。')
        fields = dict(mapped_paths[part] for part in extra)
        if len(fields) != len(extra) or len(fields) != len(native):
            raise ListingOptionError('SKU 组合缺少或重复原生属性，未提交。')
        if custom[0] in by_path:
            raise ListingOptionError('目标页不能保留同一自定义规格下的多条 SKU，未提交。')
        by_path[custom[0]] = (row, fields)
    return by_path


def _prepare_custom_sku(
    state: GoodsState,
    model: Mapping[str, Any],
    overrides: Mapping[str, Mapping[str, str]],
    definitions: list[dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, _NativeSkuGroup]]:
    template = _custom_sku_template(model)
    target = template['name']
    group, native = _custom_group_layout(
        state.saleProp, definitions, overrides, target
    )
    names = _custom_names(group, template)
    pid = _id(group['pid'])
    manual = overrides.get(pid, {})
    if manual.keys() - {'pid', *(f'vid:{path.split(":", 1)[1]}' for path, *_ in names)}:
        raise ListingOptionError('自定义规格映射不符合目标页，未提交。')
    by_path = _custom_sku_paths(state.sku, pid, native)
    if set(by_path) != {path for path, *_ in names}:
        raise ListingOptionError('来源商品规格与 SKU 组合不一致，未提交。')

    items, sku = [], []
    used_values: set[int] = set()
    mapped_fields = {group.key for group in native.values()}
    param_fields, param_missing = _sku_params_for_row(
        [row for row in definitions if row.get('key') not in mapped_fields],
        state.paramsArr,
    )
    if param_missing:
        raise ListingOptionError(
            'SKU 必填类目属性未匹配：' + '、'.join(param_missing) + '，未提交。'
        )
    for path, name, image in names:
        source, row_fields = by_path[path]
        price, stock = _custom_price_stock(source)
        value = _new_custom_value(used_values)
        item = {'text': name, 'value': value}
        if image:
            if (
                not isinstance(image, str)
                or template.get('showUploadImage') is not True
            ):
                raise ListingOptionError(
                    '目标页自定义规格未提供规格图槽，未提交。'
                )
            # The live page exposes an ``img`` slot on spec items, but its
            # exact submitted shape has never been captured from a real
            # publish, so it is not sent yet; the value image still travels
            # on the SKU row and the main gallery.
        items.append(item)
        row = {
            'cspuId': None,
            'skuPrice': price,
            'action': {'selected': True},
            'skuId': None,
            'skuStatus': 1,
            'skuStock': stock,
            'skuMaterialParamControl': None,
            'disabled': None,
            'props': [
                {'name': target, 'text': name, 'value': value}
            ],
            'salePropKey': f'{target}--{-value}',
            'errorInfo': {},
            'suggestionInfo': {},
            'readonlyFields': [],
        }
        row.update(param_fields)
        row.update(row_fields)
        if outer_id := source.get('skuType') or source.get('skuOuterId'):
            row['skuOuterId'] = str(outer_id)
        if sku_image := source.get('image'):
            row['skuPicture'] = [{'url': sku_image}]
        sku.append(row)
    return {
        'customSaleProp': [
            {
                **deepcopy(dict(template)),
                'items': items,
                'itemMessage': {
                    str(i): {'message': []} for i in range(len(items))
                },
            }
        ],
        'sku': sku,
    }, native


def custom_sku_form(
    state: GoodsState,
    model: Mapping[str, Any],
    overrides: Mapping[str, Mapping[str, str]] | None = None,
    *,
    sku_param_defs: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Build native custom specifications and per-SKU attributes."""
    if not has_custom_sku_schema(model):
        return None
    form, _ = _prepare_custom_sku(state, model, overrides or {}, sku_param_defs or [])
    return form


def _custom_sku_report(
    state: GoodsState, form: dict[str, Any], native: dict[str, _NativeSkuGroup]
) -> dict[str, Any]:
    template, = form['customSaleProp']
    target = template['name']
    custom_values = [
        {'id': str(item['value']), 'name': item['text']}
        for item in template['items']
    ]
    prop_options = [{'id': target, 'name': template.get('text') or '商品规格'}]
    values_by_pid = {target: custom_values}
    groups = []
    for source in state.saleProp:
        pid = _id(source['pid'])
        values = source['value']
        match = native.get(pid)
        if match is None:
            dst_pid, choices = target, custom_values
            dst_vids = [row['id'] for row in choices]
        else:
            dst_pid, choices = match.key, match.options
            prop_options.append({'id': dst_pid, 'name': match.label})
            values_by_pid[dst_pid] = choices
            dst_vids = [_id(match.values[_id(value['vid'])]['value']) for value in values]
        groups.append({
            'pid': pid,
            'name': _label(source),
            'dst_pid': dst_pid,
            'value_options': choices,
            'values': [
                {'vid': _id(value['vid']), 'name': _label(value), 'dst_vid': dst_vid}
                for value, dst_vid in zip(values, dst_vids, strict=True)
            ],
        })
    return {
        'custom': True,
        'groups': groups,
        'prop_options': prop_options,
        'values_by_pid': values_by_pid,
    }


def match_sku(
    state: GoodsState,
    model: Mapping[str, Any],
    overrides: Mapping[str, Mapping[str, str]] | None = None,
    *,
    sku_param_defs: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    overrides = overrides or {}
    if has_custom_sku_schema(model):
        try:
            form, native = _prepare_custom_sku(
                state, model, overrides, sku_param_defs or []
            )
        except ListingOptionError as exc:
            return {
                'custom': True,
                'error': str(exc),
                'groups': [],
                'prop_options': [],
                'values_by_pid': {},
            }
        return _custom_sku_report(state, form, native)
    target = _target_props(model)
    prop_options = _options(target, 'pid')
    target_by_pid = {_id(row.get('pid')): row for row in target}
    groups = []
    for source in state.saleProp:
        pid = _id(source.get('pid'))
        prop_name = _label(source)
        manual = overrides.get(pid, {})
        dst_pid = _pick(prop_options, prop_name, manual.get('pid'))
        target_prop = target_by_pid.get(dst_pid, {})
        value_options = _options(
            _rows(target_prop.get('value') or target_prop.get('values')),
            'vid',
        )
        values = []
        for value in _rows(source.get('value')):
            vid = _id(value.get('vid'))
            name = _label(value)
            dst_vid = _pick(value_options, name, manual.get(f'vid:{vid}'))
            values.append({'vid': vid, 'name': name, 'dst_vid': dst_vid})
        groups.append({
            'pid': pid,
            'name': prop_name,
            'dst_pid': dst_pid,
            'values': values,
            'value_options': value_options,
        })
    return {
        'groups': groups,
        'prop_options': prop_options,
        'values_by_pid': {
            pid: _options(_rows(row.get('value') or row.get('values')), 'vid')
            for pid, row in target_by_pid.items()
        },
    }


def build_sku_props(
    state: GoodsState,
    model: Mapping[str, Any],
    overrides: Mapping[str, Mapping[str, str]] | None = None,
    *,
    sku_param_defs: list[dict[str, Any]] | None = None,
) -> tuple[SkuProp, ...]:
    """Build ``models.SkuProp`` with ``dst_pid``/``dst_vid``/``is_match``."""
    matched = match_sku(state, model, overrides, sku_param_defs=sku_param_defs)
    if 'error' in matched:
        return ()
    prop_labels = {row['id']: row['name'] for row in matched['prop_options']}
    out: list[SkuProp] = []
    for source, group in zip(state.saleProp, matched['groups'], strict=True):
        dst_pid = group['dst_pid']
        val_labels = {row['id']: row['name'] for row in group['value_options']}
        raw_values = _rows(source.get('value'))
        items: list[SkuPropValue] = []
        any_img = False
        for raw_val, val_match in zip(raw_values, group['values'], strict=True):
            vid = val_match['vid'] or 'unknown'
            dst_vid = val_match['dst_vid']
            img_url = raw_val.get('image')
            pic = None
            if isinstance(img_url, str) and img_url.strip():
                any_img = True
                pic = TaoSoftPic(
                    picture_type=PictureType.COLOR,
                    picture_path=img_url.strip(),
                )
            items.append(
                SkuPropValue(
                    vid=vid,
                    dst_vid=dst_vid,
                    name=(val_match['name'] or None),
                    dst_name=val_labels.get(dst_vid) if dst_vid else None,
                    is_match=dst_vid is not None,
                    image=pic,
                )
            )
        if not items:
            continue
        has_img = bool(source.get('hasImage')) or any_img
        if any_img and not has_img:
            has_img = True
        out.append(
            SkuProp(
                pid=group['pid'] or 'unknown',
                dst_pid=dst_pid,
                name=(group['name'] or None),
                dst_name=prop_labels.get(dst_pid) if dst_pid else None,
                is_match=dst_pid is not None,
                has_image=has_img,
                values=tuple(items),
            )
        )
    return tuple(out)


def apply_sku_mapping(
    state: GoodsState,
    model: Mapping[str, Any],
    overrides: Mapping[str, Mapping[str, str]] | None,
) -> GoodsState:
    matches = match_sku(state, model, overrides)
    groups = matches['groups']
    if not groups:
        return state
    dst_pids = [group['dst_pid'] for group in groups]
    if any(not pid for pid in dst_pids) or len(set(dst_pids)) != len(dst_pids):
        raise ListingOptionError('存在未匹配或重复的目标销售属性，请先映射 SKU')
    props = deepcopy(state.saleProp)
    paths = {}
    for prop, group in zip(props, groups, strict=True):
        values = group['values']
        dst_vids = [row['dst_vid'] for row in values]
        if (
            not values
            or any(not vid for vid in dst_vids)
            or len(set(dst_vids)) != len(dst_vids)
            or any(not row['vid'] for row in values)
        ):
            raise ListingOptionError(f'SKU 属性值尚未匹配：{group["name"]}')
        dst_pid = group['dst_pid']
        prop['pid'] = dst_pid
        prop['name'] = next(
            row['name']
            for row in matches['prop_options']
            if row['id'] == dst_pid
        )
        value_labels = {
            row['id']: row['name'] for row in group['value_options']
        }
        for raw, value in zip(prop['value'], values, strict=True):
            raw['vid'] = value['dst_vid']
            raw['text'] = value_labels[value['dst_vid']]
            if 'name' in raw:
                raw['name'] = raw['text']
            paths[f'{group["pid"]}:{value["vid"]}'] = (
                dst_pid,
                raw['vid'],
                prop['name'],
                raw['text'],
            )
        if 'values' in prop:
            prop['values'] = deepcopy(prop['value'])

    sku = []
    for source in state.sku:
        row = deepcopy(source)
        path = _sku_source_path(row)
        if not isinstance(path, str) or not path:
            raise ListingOptionError('SKU 组合缺少源属性路径')
        try:
            mapped = [paths[segment] for segment in path.split(';')]
        except KeyError as exc:
            raise ListingOptionError('SKU 组合含未匹配的属性值') from exc
        if len({pid for pid, *_ in mapped}) != len(groups) or len(
            mapped
        ) != len(groups):
            raise ListingOptionError('SKU 组合缺少或重复目标销售属性')
        row['propPath'] = ';'.join(f'{pid}:{vid}' for pid, vid, *_ in mapped)
        row['props'] = [
            {'id': pid, 'value': vid, 'name': name, 'text': text}
            for pid, vid, name, text in mapped
        ]
        if 'prop_path' in row:
            row['prop_path'] = row['propPath']
        sku.append(row)
    return state.model_copy(update={'saleProp': props, 'sku': sku})
