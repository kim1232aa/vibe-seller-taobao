"""Read and validate listing settings on the destination's publish form."""

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from copy import deepcopy
import time
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.taobao_publish import page_models, warehouse

ShelfStatus = Literal['instock', 'onsale']


class ListingChoices(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    freight_template: str | None = Field(None, min_length=1, max_length=160)
    delivery: list[str] | None = None
    ship_from: str | None = None
    shelf_time: str | None = None
    shelf_status: ShelfStatus | None = None
    shop_category: list[str] | None = None
    dispatch_time: str | None = None
    stock_rule: str | None = None


class ListingOptionError(ValueError):
    pass


# Slot paths observed in seller_listing / warehouse and the reference symbols.
_SLOTS = {
    'delivery': ('tbExtractWay', 'value'),
    'ship_from': ('shippingArea', 'value'),
    'shelf_time': ('startTime',),
    'shop_category': ('shopcat',),
    'dispatch_time': ('tmDeliveryTime',),
    'stock_rule': ('subStock',),
}

_LISTING_CONTROLS_JS = """
(slots) => Object.fromEntries(Object.entries(slots).map(([key, path]) => {
  const field = document.getElementById(`sell-field-${path[0]}`);
  const rows = [];
  for (const input of field?.querySelectorAll(
    'select option, input[type=radio], input[type=checkbox]'
  ) || []) {
    if (input.matches(':disabled') || input.getAttribute('aria-disabled') === 'true') continue;
    const value = input.getAttribute('value');
    const label = input.tagName === 'OPTION' ? input.textContent :
      (input.labels?.[0]?.textContent?.trim() ||
       input.closest('label')?.parentElement?.innerText);
    if (value && label?.trim()) rows.push({value, label: label.trim()});
  }
  return [key, rows];
}))
"""


_SHELF_LABELS = {
    '放入仓库': 'instock',
    '立刻上架': 'onsale',
    '立即上架': 'onsale',
}
_SHELF_CONTROLS_JS = """
() => {
  const box = document.getElementById('sell-field-startTime');
  return Array.from(box?.querySelectorAll('input[type=radio]') || [], input => {
    const label = input.closest('label');
    return {
      label: label?.parentElement?.innerText?.trim() || label?.innerText?.trim(),
      checked: input.checked,
      disabled: input.matches(':disabled') ||
        input.getAttribute('aria-disabled') === 'true',
    };
  });
}
"""


async def _read_shelf_options(page: Any) -> dict[str, Any]:
    rows = await page.evaluate(_SHELF_CONTROLS_JS)
    rows = (
        [row for row in rows if isinstance(row, Mapping)]
        if isinstance(rows, list)
        else []
    )
    checked = [row.get('label') for row in rows if row.get('checked') is True]
    options = {}
    for label, status in _SHELF_LABELS.items():
        if any(
            row.get('label') == label and not row.get('disabled')
            for row in rows
        ):
            options.setdefault(status, label)
    return {
        'options': [
            {'value': status, 'label': label}
            for status, label in options.items()
        ],
        'current': _SHELF_LABELS.get(checked[0]) if len(checked) == 1 else None,
    }


def _leaf(form_values: Mapping[str, Any], path: tuple[str, ...]) -> Any:
    node: Any = form_values
    for key in path:
        if not isinstance(node, Mapping) or key not in node:
            return None
        node = node[key]
    return node


def _slot_paths(form_values: Mapping[str, Any]) -> dict[str, tuple[str, ...]]:
    slots = dict(_SLOTS)
    if 'tbExtractWay' not in form_values and 'tmExtractWay' in form_values:
        slots['delivery'] = ('tmExtractWay', 'value')
    if 'startTime' not in form_values and 'shelfTime' in form_values:
        slots['shelf_time'] = ('shelfTime',)
    return slots


async def read_listing_options(
    page: Any,
    form_values: Mapping[str, Any],
    *,
    read_freight: bool = True,
    read_shelf: bool = True,
) -> dict[str, Any]:
    result: dict[str, Any] = {}
    if read_shelf:
        shelf = await _read_shelf_options(page)
        if 'startTime' not in form_values:
            shelf['options'] = []
        result['shelf_status'] = shelf
    if read_freight and isinstance(form_values.get('tbExtractWay'), Mapping):
        names = await warehouse.freight_names(page)
        combo = page.locator(warehouse.FREIGHT)
        current = await combo.get_attribute('aria-valuetext')
        result['freight_template'] = {
            'options': [{'value': name, 'label': name} for name in names],
            'current': current if current in names else None,
            'required': True,
        }
    slots = {
        key: path
        for key, path in _slot_paths(form_values).items()
        if _leaf(form_values, path) is not None
    }
    if not slots:
        return result
    controls = await page.evaluate(_LISTING_CONTROLS_JS, slots)
    if not isinstance(controls, Mapping):
        return result
    for key, path in slots.items():
        rows = controls.get(key)
        if not isinstance(rows, list):
            continue
        options = [
            {'value': row['value'], 'label': row['label']}
            for row in rows
            if isinstance(row, Mapping)
            and isinstance(row.get('value'), str)
            and isinstance(row.get('label'), str)
        ]
        if not options:
            continue
        value = _leaf(form_values, path)
        if isinstance(value, Mapping):
            value = value.get('value')
        current = (
            [str(item) for item in value]
            if isinstance(value, list)
            else str(value)
            if value is not None
            else None
        )
        result[key] = {'options': options, 'current': current}
    return result


async def _stable_live_value(
    read: Callable[[], Awaitable[Any]],
    matches: Callable[[Any], bool],
    *,
    readings: int = 3,
    interval_s: float = 0.35,
) -> Any | None:
    """Read a settled React value repeatedly; a single correct read is not proof."""
    for _ in range(readings):
        current = await read()
        if not matches(current):
            return None
        if interval_s:
            await asyncio.sleep(interval_s)
    return current


async def wait_publish_form_settled(
    page: Any, *, timeout_ms: int = 10000
) -> None:
    """Let publish-page initialization finish before mutating seller controls.

    The page's own previewDraftSubmit autosave is intentional and is not
    suppressed; only the template and shelf controls this module mutates are
    waited out. The whole wait shares one deadline, so a page that never goes
    idle still reaches the fail-closed checks below.
    """
    deadline = time.monotonic() + timeout_ms / 1000

    def remaining_ms() -> int:
        left = int((deadline - time.monotonic()) * 1000)
        return max(500, left)

    wait_idle = getattr(page, 'wait_for_load_state', None)
    if callable(wait_idle):
        try:
            await wait_idle('networkidle', timeout=remaining_ms())
        except Exception:
            pass
    wait_control = getattr(page, 'wait_for_selector', None)
    if callable(wait_control):
        try:
            await wait_control(
                '#sell-field-startTime .sell-shelf-time',
                timeout=remaining_ms(),
            )
        except Exception:
            pass


async def apply_shelf_status(
    page: Any,
    form_values: dict[str, Any],
    status: ShelfStatus,
) -> None:
    """Keep the verified native startTime in the JSON submitted to Qianniu."""
    options = await _read_shelf_options(page)
    if (
        status not in {row['value'] for row in options['options']}
        or 'startTime' not in form_values
    ):
        raise ListingOptionError('发布页未提供所选上架状态，未提交。')
    if status == 'instock':
        try:
            await warehouse.select_instock(page)
        except warehouse.CheckError as exc:
            raise ListingOptionError(str(exc)) from exc
    elif options['current'] is not None and options['current'] != 'onsale':
        raise ListingOptionError('发布页当前不是「立即上架」，未提交。')
    field = await page_models.read_live_field(page, 'startTime')
    rows = field.get('dataSource') if field.get('found') else None
    expected = (
        [
            row['value']
            for row in rows
            if isinstance(row, Mapping)
            and 'value' in row
            and _SHELF_LABELS.get(row.get('text')) == status
        ]
        if isinstance(rows, list)
        else []
    )

    async def read_value() -> Any:
        row = await page_models.read_live_field(page, 'startTime')
        return row.get('value') if row.get('found') else None

    def matches(value: Any) -> bool:
        return (
            len(expected) == 1
            and isinstance(value, Mapping)
            and 'type' in value
            and value['type'] == expected[0]
        )

    if status == 'onsale':
        value = await _stable_live_value(read_value, matches)
        if value is None:
            raise ListingOptionError('发布页当前不是「立即上架」，未提交。')
        form_values['startTime'] = deepcopy(value)
        return
    for attempt in range(3):
        value = await _stable_live_value(read_value, matches)
        if value is not None:
            form_values['startTime'] = deepcopy(value)
            return
        if attempt < 2:
            await warehouse.select_instock(page)
    raise ListingOptionError('未读到「放入仓库」对应的发布值，未提交。')


def with_shelf_status(
    payload: dict[str, Any],
    status: ShelfStatus | None,
) -> dict[str, Any]:
    return (
        {**payload, 'listing': {'shelf_status': status}} if status else payload
    )


def _typed_choice(current: Any, choice: str, key: str) -> Any:
    if isinstance(current, int) and not isinstance(current, bool):
        try:
            return int(choice)
        except ValueError as exc:
            raise ListingOptionError(f'{key} 的选项格式与发布页不符') from exc
    if current is None or isinstance(current, str):
        return choice
    raise ListingOptionError(f'{key} 的选项结构尚未验证')


async def apply_listing_choices(
    page: Any,
    form_values: Mapping[str, Any],
    selection: ListingChoices | None,
    *,
    submit_schema: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    await wait_publish_form_settled(page)
    selection = selection or ListingChoices()
    picked = selection.model_dump(exclude={'shelf_status'}, exclude_none=True)
    if selection.shelf_status is not None and selection.shelf_time is not None:
        raise ListingOptionError('请勿同时选择上架状态与上架时间，未提交。')
    merged = deepcopy(dict(form_values))
    names = picked.pop('freight_template', None)
    freight = merged.get('tbExtractWay')
    if isinstance(freight, dict) or names is not None:
        if (
            not names
            or not isinstance(freight, dict)
            or 'template' not in freight
        ):
            raise ListingOptionError('请从目标店铺选择运费模板')
        combo = page.locator(warehouse.FREIGHT)
        initial_template = freight['template']
        before_label = await combo.get_attribute('aria-valuetext')
        already_selected = (
            before_label == names
            and isinstance(initial_template, (str, int))
            and bool(initial_template)
        )
        for attempt in range(3):
            try:
                if already_selected and attempt == 0:
                    if names not in await warehouse.freight_names(page):
                        raise ListingOptionError(
                            '运费模板不在目标店铺可选列表内'
                        )
                else:
                    await warehouse.freight_names(page, choose=names)
            except warehouse.CheckError as exc:
                raise ListingOptionError(str(exc)) from exc
            selected_label = await combo.get_attribute('aria-valuetext')

            def matches(
                row: Any,
                *,
                label: Any = selected_label,
            ) -> bool:
                template = _leaf(row, ('value', 'template'))
                return (
                    label == names
                    and isinstance(template, (str, int))
                    and bool(template)
                    and (
                        already_selected
                        or str(template) != str(initial_template)
                    )
                )

            field = await _stable_live_value(
                lambda: page_models.read_live_field(page, 'tbExtractWay'),
                matches,
            )
            if field is not None:
                # Keep every key the page committed (e.g. ``value: ["2"]``
                # = 使用物流配送), not just the template ID.
                live = field.get('value')
                if isinstance(live, Mapping):
                    freight.update(deepcopy(dict(live)))
                else:
                    freight['template'] = _leaf(field, ('value', 'template'))
                break
            if attempt == 2:
                raise ListingOptionError('未读到所选运费模板的 ID，未提交')
            await warehouse.freight_names(page, choose=names)
    # The live page omits shippingArea from its initial formValues while its
    # submit schema binds it to formValues.shippingArea as a required field.
    declares_area = 'shippingArea' in merged or (
        submit_schema or {}
    ).get('shippingArea') is True
    if declares_area and 'ship_from' not in picked:
        try:
            area = await warehouse.ensure_shipping_area(page)
        except warehouse.CheckError as exc:
            raise ListingOptionError(str(exc)) from exc
        if area is not None:
            merged['shippingArea'] = deepcopy(area)
    if selection.shelf_status is not None:
        await apply_shelf_status(page, merged, selection.shelf_status)
    if not picked:
        return merged
    controls = await read_listing_options(
        page,
        merged,
        read_freight=False,
        read_shelf=False,
    )
    slots = _slot_paths(merged)
    for key, chosen in picked.items():
        options = {
            row['value']: row['label']
            for row in controls.get(key, {}).get('options', ())
        }
        values = chosen if isinstance(chosen, list) else [chosen]
        if any(value not in options for value in values) or len(
            set(values)
        ) != len(values):
            raise ListingOptionError(f'{key} 不在目标店铺可选列表内')
        path = slots[key]
        current = _leaf(merged, path)
        if (
            key == 'ship_from'
            and isinstance(current, dict)
            and {'value', 'text'} <= current.keys()
        ):
            value = {
                **current,
                'value': _typed_choice(current['value'], chosen, key),
                'text': options[chosen],
            }
        elif isinstance(current, list) and isinstance(chosen, list):
            sample = current[0] if current else None
            if not current and chosen:
                raise ListingOptionError(f'{key} 的选项元素类型尚未验证')
            value = [_typed_choice(sample, item, key) for item in chosen]
        elif not isinstance(chosen, list) and current is not None:
            value = _typed_choice(current, chosen, key)
        else:
            raise ListingOptionError(f'{key} 的选项结构尚未验证')
        node = merged
        for part in path[:-1]:
            node = node[part]
        node[path[-1]] = value
    return merged
