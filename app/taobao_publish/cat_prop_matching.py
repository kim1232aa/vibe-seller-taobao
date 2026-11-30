"""Map collected labels to the destination page's native category fields."""

import asyncio
from collections import Counter
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
import re
from typing import Any
import unicodedata
from urllib.parse import parse_qs, urljoin, urlsplit

from app.taobao_publish import page_models
from app.taobao_publish.listing_options import ListingOptionError
from app.taobao_publish.payload_dto import GoodsState


@dataclass(frozen=True)
class FieldMatch:
    values: dict[str, Any]
    missing: tuple[str, ...] = ()
    unsupported: tuple[str, ...] = ()
    lookups: tuple[tuple[str, str, str], ...] = ()
    defaulted: tuple[str, ...] = ()
    overrides: tuple[str, ...] = ()
    missing_props: tuple[dict[str, Any], ...] = ()
    optional_default_lookups: tuple[str, ...] = ()
    retired_fields: tuple[str, ...] = ()

    def require_complete(self) -> None:
        if self.missing:
            raise FieldMatchError(self)


class FieldMatchError(ListingOptionError):
    def __init__(self, match: FieldMatch) -> None:
        self.unsupported = match.unsupported
        self.missing_props = match.missing_props
        super().__init__(
            '发布页必填项未匹配：' + '、'.join(match.missing) + '，未提交。'
        )


def _normalized(value: str) -> str:
    return ''.join(unicodedata.normalize('NFKC', value).casefold().split())


def _index(params: Sequence[Mapping[str, Any]]) -> dict[str, tuple[str, ...]]:
    result: dict[str, tuple[str, ...]] = {}
    for row in params:
        key, raw = row.get('key'), row.get('val')
        if not isinstance(key, str) or not (key := _normalized(key)):
            continue
        values = raw if isinstance(raw, list) else [raw]
        if all(
            v is None or (isinstance(v, str) and not v.strip()) for v in values
        ):
            continue
        texts = (
            tuple(dict.fromkeys(value.strip() for value in values))
            if all(isinstance(v, str) and v.strip() for v in values)
            else ()
        )
        result[key] = texts if result.get(key, texts) == texts else ()
    return result


def _option(row: Any) -> dict[str, Any] | None:
    if not isinstance(row, Mapping) or row.get('disabled'):
        return None
    text, value = row.get('text') or row.get('name'), row.get('value')
    if not isinstance(text, str) or not text.strip():
        return None
    if not re.fullmatch(r'[1-9][0-9]*', str(value)) or type(value) not in (
        int,
        str,
    ):
        return None
    return {'text': text, 'value': value}


def _choose(text: str, options: list[dict[str, Any]]) -> dict[str, Any] | None:
    wanted = _normalized(text)
    candidates = [
        item for item in options if _normalized(item['text']) == wanted
    ]
    if not candidates:
        return None
    first = candidates[0]
    return first if all(item == first for item in candidates) else None


def _native_value(
    row: Mapping[str, Any], texts: tuple[str, ...], live: Any
) -> Any:
    kind = row.get('uiType')
    multiple = row.get('multiple') is True or kind == 'checkbox'
    if not texts or (not multiple and len(texts) != 1):
        return None
    if kind in ('input', 'taoSirProp'):
        return texts[0] if len(texts) == 1 else None
    if kind not in ('select', 'combobox', 'checkbox'):
        return None
    rows = row.get('dataSource')
    options = (
        [option for item in rows if (option := _option(item)) is not None]
        if isinstance(rows, list)
        else []
    )
    if (
        (kind == 'combobox' or _is_searchable_brand(row, row.get('name')))
        and not multiple
        and (option := _option(live)) is not None
        and _normalized(option['text']) == _normalized(texts[0])
    ):
        options.append(option)
    chosen: dict[str, dict[str, Any]] = {}
    for text in texts:
        if (option := _choose(text, options)) is None:
            return None
        chosen.setdefault(str(option['value']), option)
    return list(chosen.values()) if multiple else next(iter(chosen.values()))


def _is_searchable_brand(row: Mapping[str, Any], name: Any) -> bool:
    config = row.get('async')
    search = config.get('searchUrl') if isinstance(config, Mapping) else None
    if not (
        name == 'p-20000' and row.get('uiType') == 'select'
        and row.get('showSearch') is True and row.get('multiple') is not True
        and isinstance(search, str)
    ):
        return False
    params = parse_qs(urlsplit(search).query)
    return params.get('optType') == ['taobaoBrandQuery'] and params.get('queryType') == ['query']


def _can_lookup(row: Mapping[str, Any], name: str) -> bool:
    if _is_searchable_brand(row, name):
        return True
    config = row.get('async')
    action = config.get('childrenUrl') if isinstance(config, Mapping) else None
    return (
        row.get('uiType') == 'combobox'
        and row.get('multiple') is not True
        and re.fullmatch(r'p-[0-9]+(?:~[0-9]+)*', name) is not None
        and isinstance(action, str)
        and parse_qs(urlsplit(action).query).get('optType') == ['taobaoCatProp']
    )


def _page_options(row: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Every enabled option the page offers for one category field."""
    source = row.get('dataSource')
    return (
        [option for item in source if (option := _option(item)) is not None]
        if isinstance(source, list)
        else []
    )


def _locked_value_labels(row: Mapping[str, Any], live: Any) -> set[str]:
    kind = row.get('uiType')
    if kind in ('input', 'taoSirProp'):
        if type(live) in (str, int, float) and (text := _normalized(str(live))):
            return {text}
        return set()
    values = live if isinstance(live, list) else [live]
    options = [_option(value) for value in values]
    if not all(options):
        return set()
    return {
        _normalized(option['text']) for option in options if option is not None
    }


def _missing_prop(
    row: Mapping[str, Any],
    label: str,
    name: str,
    reason: str,
) -> dict[str, Any]:
    """Structured form of one missing required category field."""
    field = f'{label} ({name})' if name and label != name else label
    return {
        'name': name or label,
        'label': label,
        'field': field,
        'reason': reason,
        'multiple': row.get('multiple') is True
        or row.get('uiType') == 'checkbox',
        'options': [] if reason == 'platform_locked' else _page_options(row),
    }


def _parse_overrides(
    raw: Mapping[str, Any] | None,
) -> dict[str, tuple[str, ...]]:
    result: dict[str, tuple[str, ...]] = {}
    for key, value in (raw or {}).items():
        if not isinstance(key, str) or not (key := _normalized(key)):
            raise ListingOptionError('类目属性覆盖的属性名无效。')
        values = value if isinstance(value, list) else [value]
        if not values or not all(
            isinstance(item, str) and item.strip() for item in values
        ):
            raise ListingOptionError(f'类目属性覆盖 {key} 的选项名为空。')
        result[key] = tuple(dict.fromkeys(item.strip() for item in values))
    return result


def match_cat_prop(
    params_arr: Sequence[Mapping[str, Any]],
    catprop_data_source: Sequence[Mapping[str, Any]],
    *,
    verified_values: Mapping[str, Any] | None = None,
    strict: bool = True,
    overrides: Mapping[str, Any] | None = None,
    defaults: Mapping[str, Any] | None = None,
) -> FieldMatch:
    """Match explicit edits, collected values, then saved defaults for blanks."""
    params = _index(params_arr)
    pinned = _parse_overrides(overrides)
    fallback = _parse_overrides(defaults)
    rows = [row for row in catprop_data_source if isinstance(row, Mapping)]
    names = Counter(
        row['name'] for row in rows if isinstance(row.get('name'), str)
    )
    current = verified_values or {}
    values: dict[str, Any] = {}
    missing, unsupported, lookups = [], [], []
    missing_props: list[dict[str, Any]] = []
    optional_default_lookups: list[str] = []
    defaulted, applied_overrides = [], []
    known: set[str] = set()
    for row in rows:
        raw_name, raw_label = row.get('name'), row.get('label')
        name = raw_name if isinstance(raw_name, str) else ''
        label = raw_label.strip() if isinstance(raw_label, str) else ''
        label = label or name or '未知类目属性'
        field = f'{label} ({name})' if name and label != name else label
        keys = (_normalized(label), _normalized(name))
        known.update(key for key in keys if key)
        collected = [params[key] for key in keys if key in params]
        has_collected = bool(collected)
        texts = collected[0] if collected else ()
        if any(set(other) != set(texts) for other in collected[1:]):
            texts = ()
        pinned_key = next((key for key in keys if key and key in pinned), None)
        source = 'collected'
        locked = row.get('disabled') or row.get('readonly')
        if name and names[name] == 1 and locked:
            live = current.get(name)
            live_labels = _locked_value_labels(row, live)
            requested = pinned[pinned_key] if pinned_key is not None else texts
            if live_labels and (
                (pinned_key is None and not has_collected)
                or live_labels == {_normalized(text) for text in requested}
            ):
                values[name] = live
            elif row.get('required') is True or pinned_key is not None:
                missing.append(f'{field}（平台锁定，请在目标店铺核对）')
                missing_props.append(
                    _missing_prop(row, label, name, 'platform_locked')
                )
            else:
                if live_labels:
                    values[name] = live
                if has_collected:
                    unsupported.append('catProp.' + field)
            continue
        if name and names[name] == 1:
            if pinned_key is not None:
                texts, source = pinned[pinned_key], 'override'
                applied_overrides.append(f'{field}={"+".join(texts)}')
            elif not has_collected:
                texts = next(
                    (fallback[k] for k in reversed(keys) if k in fallback), ()
                )
                if texts:
                    source = 'default'
            value = _native_value(row, texts, current.get(name))
            if (
                value is None
                and source == 'collected'
                and _normalized(label) == '适用场景'
            ):
                aliases = tuple(
                    '家用' if _normalized(text) == '家庭家用' else text
                    for text in texts
                )
                if aliases != texts:
                    value = _native_value(row, aliases, current.get(name))
            if value is not None:
                values[name] = value
                if source == 'default':
                    defaulted.append(f'{field}={"+".join(texts)}')
                continue
            if len(texts) == 1 and _can_lookup(row, name):
                lookups.append((name, texts[0], field))
                if source == 'default' and row.get('required') is not True:
                    optional_default_lookups.append(name)
                continue
            if source == 'override':
                missing.append(f'{field}（覆盖的选项不在页面可选项内）')
                missing_props.append(
                    _missing_prop(row, label, name, 'override_not_in_options')
                )
                continue
            if source == 'default':
                if row.get('required') is not True:
                    unsupported.append('catProp.' + field)
                    continue
                missing.append(f'{field}（店铺默认值不在页面可选项内）')
                missing_props.append(
                    _missing_prop(row, label, name, 'default_not_in_options')
                )
                continue
            multiple = (
                row.get('multiple') is True or row.get('uiType') == 'checkbox'
            )
            if (
                not has_collected
                and row.get('required') is True
                and not _can_lookup(row, name)
            ):
                options = _page_options(row)
                if len(options) == 1 and not multiple:
                    values[name] = options[0]
                    defaulted.append(f'{label}={options[0]["text"]}')
                    continue
                if options:
                    missing.append(
                        f'{field}（页面可选 {len(options)} 项，请人工选择）'
                    )
                    missing_props.append(
                        _missing_prop(row, label, name, 'choose_required')
                    )
                    continue
        if row.get('required') is True:
            reason = (
                'collected_unmatched' if has_collected else 'required_empty'
            )
            missing.append(
                f'{field}（采集值未匹配）' if has_collected else field
            )
            missing_props.append(_missing_prop(row, label, name, reason))
        else:
            unsupported.append('catProp.' + field)
    for key in pinned.keys() - known:
        missing.append(f'覆盖属性 {key} 不在目标页类目属性内')
        missing_props.append({
            'name': key,
            'label': key,
            'field': key,
            'reason': 'override_unknown_field',
            'options': [],
            'multiple': False,
        })
    result = FieldMatch(
        values,
        tuple(missing),
        tuple(unsupported),
        tuple(lookups),
        tuple(defaulted),
        tuple(applied_overrides),
        tuple(missing_props),
        tuple(optional_default_lookups),
    )
    if strict:
        result.require_complete()
    return result


def match_copy_category_defaults(
    rows: Sequence[Mapping[str, Any]],
    current: Mapping[str, Any],
    source: Mapping[str, Any],
    defaults: Mapping[str, Any],
) -> dict[str, Any]:
    configured = _parse_overrides(defaults)
    names = Counter(
        row['name'] for row in rows
        if isinstance(row, Mapping) and isinstance(row.get('name'), str)
    )
    blank = (None, '', [], {})
    values: dict[str, Any] = {}
    for row in rows:
        if not isinstance(row, Mapping) or row.get('required') is not True:
            continue
        name, label = row.get('name'), row.get('label')
        if (
            not isinstance(name, str) or not name or names[name] != 1
            or row.get('disabled') or row.get('readonly')
            or current.get(name) not in blank or source.get(name) not in blank
        ):
            continue
        texts = configured.get(_normalized(name))
        if not texts and isinstance(label, str):
            texts = configured.get(_normalized(label))
        if texts and (value := _native_value(row, texts, None)) is not None:
            values[name] = value
    return values


async def _read_category_field(
    page: Any,
) -> tuple[list[Mapping[str, Any]], Mapping[str, Any]]:
    field = await page_models.read_live_field(page, 'catProp')
    rows, current = field.get('dataSource'), field.get('value')
    if not isinstance(rows, list) or not isinstance(current, Mapping):
        raise ListingOptionError('发布页类目属性结构不可读，未提交。')
    return rows, current


def _category_children_url(row: Mapping[str, Any], name: str) -> str | None:
    if (
        row.get('uiType') not in ('select', 'combobox')
        or row.get('multiple') is True
        or not re.fullmatch(r'p-\d+(?:~\d+)*', name)
    ):
        return None
    config = row.get('async')
    url = config.get('childrenUrl') if isinstance(config, Mapping) else None
    if not isinstance(url, str):
        return None
    query = parse_qs(urlsplit(url).query)
    if query.get('optType') == ['taobaoCatProp'] and (
        query.get('id') == [name] or _is_searchable_brand(row, name)
    ):
        return url
    return None


def _children_by_name(rows: Sequence[Any], parent: str) -> dict[str, Any]:
    return {
        row['name']: row for row in rows
        if isinstance(row, Mapping) and row.get('parent') == parent
        and isinstance(row.get('name'), str)
    }


async def _apply_category_choice(
    page: Any,
    apply_choice: Callable[[], Awaitable[None]],
    row: Mapping[str, Any],
    name: str,
) -> None:
    children_url = _category_children_url(row, name)
    if children_url is None:
        await apply_choice()
        return
    expected = urlsplit(urljoin(page.url, children_url))
    origin = urlsplit(page.url)
    if (expected.scheme, expected.netloc) != (origin.scheme, origin.netloc):
        raise ListingOptionError('关联属性地址与发布页来源不一致，未提交。')
    query = parse_qs(expected.query)

    def is_children_response(response):
        target = urlsplit(response.url)
        actual = parse_qs(target.query)
        return (
            response.request.method == 'POST'
            and (target.scheme, target.netloc, target.path)
            == (expected.scheme, expected.netloc, expected.path)
            and all(actual.get(key) == query.get(key) for key in ('optType', 'catId', 'id'))
        )

    try:
        async with asyncio.timeout(8):
            async with page.expect_response(is_children_response, timeout=6000) as waiting:
                await apply_choice()
            response = await waiting.value
            if not response.ok:
                raise ValueError('category children request failed')
            data = await response.json()
            rows = data['icmp']['components']['catProp']['props']['dataSource']
            if not isinstance(rows, list):
                raise ValueError('category children are not an array')
            children = _children_by_name(rows, name)
            while True:
                current, _ = await _read_category_field(page)
                rendered = _children_by_name(current, name)
                if rendered.keys() == children.keys() and all(
                    all(
                        rendered[key].get(attr) == child[attr]
                        for attr in ('label', 'uiType', 'required', 'dataSource')
                        if attr in child
                    )
                    for key, child in children.items()
                ):
                    break
                await asyncio.sleep(0.1)
    except Exception as exc:
        label = row.get('label') or name
        raise ListingOptionError(f'千牛尚未加载所选{label}的关联属性，未提交。') from exc


async def _lookup_option(
    page: Any, row: Mapping[str, Any], name: str, text: str,
    *, selected: Mapping[str, Any] | None = None,
) -> bool:
    escaped = name.replace('~', r'\~')
    control = page.locator(
        f'#sell-field-catProp #struct-{escaped} input[role=combobox]'
    )
    if await control.count() != 1:
        return False
    if row.get('uiType') == 'select':
        await control.click(timeout=2500)
        popup = page.locator('.sell-o-select-popup-overlay:visible')
        if _is_searchable_brand(row, name):
            search = popup.locator('.options-search input')
            query = text.partition('/')[0].strip() or text
            await search.press_sequentially(query, delay=35, timeout=2500)
        option = popup.get_by_text(text, exact=True)
        await option.wait_for(timeout=3000)
        await _apply_category_choice(
            page, lambda: option.click(timeout=3000), row, name
        )
    else:
        await _apply_category_choice(
            page, lambda: control.fill(text, timeout=2500), row, name
        )
    async with asyncio.timeout(4):
        while True:
            _, current = await _read_category_field(page)
            if (
                (option := _option(current.get(name)))
                and _normalized(option['text']) == _normalized(text)
                and (selected is None or option == selected)
            ):
                return True
            await asyncio.sleep(0.15)


async def read_cat_prop_matches(
    page: Any,
    state: GoodsState,
    *,
    overrides: Mapping[str, Any] | None = None,
    defaults: Mapping[str, Any] | None = None,
) -> FieldMatch:
    attempted: set[tuple[str, str]] = set()
    observed_children: set[str] = set()
    while True:
        rows, current = await _read_category_field(page)
        match = match_cat_prop(
            state.paramsArr,
            rows,
            verified_values=current,
            strict=False,
            overrides=overrides,
            defaults=defaults,
        )
        by_name = {
            row['name']: row for row in rows
            if isinstance(row, Mapping) and isinstance(row.get('name'), str)
        }
        observed_children.update(
            name for name, row in by_name.items()
            if isinstance(row.get('parent'), str) and row['parent']
        )
        pending: dict[str, tuple[str, dict[str, Any] | None]] = {
            name: (text, None)
            for name, text, _ in match.lookups
            if (name, text) not in attempted
        }
        for name, value in match.values.items():
            row = by_name[name]
            if (
                not (row.get('disabled') or row.get('readonly'))
                and _category_children_url(row, name) is not None
                and (option := _option(value)) is not None
                and option != _option(current.get(name))
            ):
                pending[name] = (option['text'], option)
        if not pending:
            break
        ready = [name for name in pending if by_name[name].get('parent') not in pending]
        if not ready:
            raise ListingOptionError('发布页类目属性的级联依赖存在循环，未提交。')
        name = 'p-20000' if 'p-20000' in ready else ready[0]
        text, selected = pending[name]
        row = by_name[name]
        label = row.get('label') or name
        if (name, text) in attempted:
            raise ListingOptionError(f'千牛已更改所选{label}，未提交。')
        attempted.add((name, text))
        try:
            found = await _lookup_option(page, row, name, text, selected=selected)
        except ListingOptionError:
            raise
        except Exception:
            found = False
        if selected is not None and not found:
            raise ListingOptionError(f'千牛未确认所选{label}，未提交。')

    match = replace(
        match, retired_fields=tuple(sorted(observed_children - by_name.keys()))
    )
    if not match.lookups:
        return match
    messages, props = list(match.missing), list(match.missing_props)
    unsupported = list(match.unsupported)
    for name, text, field in match.lookups:
        if name in match.optional_default_lookups:
            unsupported.append('catProp.' + field)
            continue
        row = by_name[name]
        label = row.get('label') or name
        messages.append(f'{label}选项未在页面返回，未提交：{field}={text}')
        props.append(_missing_prop(row, label, name, 'lookup_unresolved'))
    return replace(
        match,
        missing=tuple(messages),
        missing_props=tuple(props),
        unsupported=tuple(unsupported),
    )


async def prepare_create_fields(
    page: Any,
    state: GoodsState,
    form_values: Mapping[str, Any],
    schema: Mapping[str, Any],
    *,
    strict: bool = True,
    cat_prop_overrides: Mapping[str, Any] | None = None,
    cat_prop_defaults: Mapping[str, Any] | None = None,
) -> FieldMatch:
    values, missing = page_models.native_price_quantity(
        state.price, state.stock, form_values, schema
    )
    cat_props = FieldMatch({})
    if 'catProp' in form_values or schema.get('catProp') is True:
        cat_props = await read_cat_prop_matches(
            page,
            state,
            overrides=cat_prop_overrides,
            defaults=cat_prop_defaults,
        )
        page_defaults = form_values.get('catProp')
        initial = page_defaults if isinstance(page_defaults, Mapping) else {}
        values['catProp'] = {
            **{
                name: value for name, value in initial.items()
                if name not in cat_props.retired_fields
            },
            **cat_props.values,
        }
        missing.extend(cat_props.missing)
    if 'price' not in values and '一口价 (price)' not in missing:
        live_price = await page_models.read_live_field(page, 'price')
        if live_price.get('found'):
            missing.insert(0, '一口价 (price)：未验证出站绑定')
    result = replace(cat_props, values=values, missing=tuple(missing))
    if strict:
        result.require_complete()
    return result
