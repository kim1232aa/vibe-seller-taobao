"""Response contracts for Qianniu material center and image-test queries."""

from collections.abc import Mapping
from typing import Any

from app.main_3_4.qianniu_material_browser import MaterialReadError
from app.main_3_4.qianniu_materials_models import (
    MaterialExperiment as MaterialExperiment,
    MaterialImage as MaterialImage,
    MaterialItem as MaterialItem,
    MaterialPage as MaterialPage,
    MaterialSlots as MaterialSlots,
    MaterialSummary as MaterialSummary,
    MaterialTest as MaterialTest,
    _Row as _Row,
)
from app.main_3_4.qianniu_materials_parsers import (
    _CONTAINER_KEYS as _CONTAINER_KEYS,
    _IMAGE_KEYS as _IMAGE_KEYS,
    _MAX_EXTRACT_DEPTH as _MAX_EXTRACT_DEPTH,
    _RELATIVE_COVER_RE as _RELATIVE_COVER_RE,
    _SESSION_ERRORS as _SESSION_ERRORS,
    _TEXT_KEYS as _TEXT_KEYS,
    _bad_url as _bad_url,
    _cover_url as _cover_url,
    _decode_dict as _decode_dict,
    _decode_json as _decode_json,
    _error as _error,
    _first as _first,
    _image_url as _image_url,
    _looks_like_url as _looks_like_url,
    _object as _object,
    _page_data as _page_data,
    _row_error as _row_error,
    _row_item_id as _row_item_id,
    _text as _text,
    _unsigned as _unsigned,
    require_material_response as require_material_response,
)
from app.main_3_4.qianniu_spec import MAX_MAIN_3_4_SLOTS


def _extract_value_tree(
    node: object,
    *,
    urls: list[str],
    texts: list[str],
    counts: list[int],
    depth: int = 0,
) -> None:
    if node is None or depth > _MAX_EXTRACT_DEPTH:
        return
    if isinstance(node, str):
        stripped = node.strip()
        if not stripped:
            return
        if _looks_like_url(stripped):
            url = _image_url(stripped)
            if url and url not in urls:
                urls.append(url)
        else:
            clipped = stripped[:512]
            if clipped not in texts:
                texts.append(clipped)
        return
    if isinstance(node, list):
        for elem in node:
            _extract_value_tree(
                elem, urls=urls, texts=texts, counts=counts, depth=depth + 1
            )
        return
    if not isinstance(node, Mapping):
        return
    if type(node.get('count')) is int and node['count'] >= 0:
        counts.append(node['count'])
    for key in _IMAGE_KEYS:
        if key not in node or node[key] in (None, ''):
            continue
        raw_val = node[key]
        if isinstance(raw_val, (Mapping, list)):
            _extract_value_tree(
                raw_val,
                urls=urls,
                texts=texts,
                counts=counts,
                depth=depth + 1,
            )
        else:
            url = _image_url(raw_val)
            if url and url not in urls:
                urls.append(url)
    for key in _TEXT_KEYS:
        if key not in node or node[key] is None:
            continue
        raw_val = node[key]
        if isinstance(raw_val, (Mapping, list)):
            _extract_value_tree(
                raw_val,
                urls=urls,
                texts=texts,
                counts=counts,
                depth=depth + 1,
            )
        elif isinstance(raw_val, str):
            _extract_value_tree(
                raw_val,
                urls=urls,
                texts=texts,
                counts=counts,
                depth=depth + 1,
            )
    for key in _CONTAINER_KEYS:
        if key in node and key not in _TEXT_KEYS and key not in _IMAGE_KEYS:
            _extract_value_tree(
                node[key],
                urls=urls,
                texts=texts,
                counts=counts,
                depth=depth + 1,
            )


def _collect_form_items(
    node: object, *, group_name: str, default_label: str, depth: int = 0
) -> list[tuple[str, str, dict[str, Any]]]:
    if depth > _MAX_EXTRACT_DEPTH:
        return []
    collected: list[tuple[str, str, dict[str, Any]]] = []
    if isinstance(node, list):
        for entry in node:
            collected.extend(
                _collect_form_items(
                    entry,
                    group_name=group_name,
                    default_label=default_label,
                    depth=depth + 1,
                )
            )
        return collected
    if not isinstance(node, dict):
        return []
    vo_label = _text(node.get('title')) or default_label
    form = node.get('form')
    if isinstance(form, dict) and isinstance(form.get('items'), list):
        for item in form['items']:
            item_obj = _object(item)
            collected.append((group_name, vo_label, item_obj))
            if isinstance(item_obj.get('items'), list):
                collected.extend(
                    _collect_form_items(
                        item_obj['items'],
                        group_name=group_name,
                        default_label=_text(item_obj.get('title')) or vo_label,
                        depth=depth + 1,
                    )
                )
    if isinstance(node.get('items'), list):
        for item in node['items']:
            item_obj = _object(item)
            collected.append((group_name, vo_label, item_obj))
    if isinstance(node.get('formVOList'), list):
        collected.extend(
            _collect_form_items(
                node['formVOList'],
                group_name=group_name,
                default_label=vo_label,
                depth=depth + 1,
            )
        )
    if isinstance(node.get('children'), list):
        collected.extend(
            _collect_form_items(
                node['children'],
                group_name=group_name,
                default_label=vo_label,
                depth=depth + 1,
            )
        )
    return collected


def _extract_yinhe_materials(
    material_raw: object,
) -> tuple[list[MaterialImage], list[MaterialSummary]]:
    if material_raw is None:
        return [], []
    if not isinstance(material_raw, list):
        raise MaterialReadError('parse_error')
    images: list[MaterialImage] = []
    summaries: list[MaterialSummary] = []
    seen_urls: set[str] = set()

    for group_raw in material_raw:
        group = _object(group_raw)
        group_name = _text(_first(group, 'groupName', 'title', 'name')) or ''
        form_items = _collect_form_items(
            group, group_name=group_name, default_label=group_name
        )
        for grp, vo_label, item in form_items:
            name = _text(item.get('name')) or ''
            label = _text(item.get('title')) or vo_label or grp or name
            comp = item.get('componentProps')
            comp_map = comp if isinstance(comp, Mapping) else {}
            mat_status = _text(
                _first(comp_map, 'materialStatusName', 'statusName', 'status')
            ) or _text(
                _first(item, 'materialStatusName', 'statusName', 'status')
            )
            value_node = (
                item['defaultValue']
                if 'defaultValue' in item
                else item.get('value')
            )
            urls: list[str] = []
            texts: list[str] = []
            counts: list[int] = []
            _extract_value_tree(
                value_node, urls=urls, texts=texts, counts=counts
            )
            for url in urls:
                if url not in seen_urls:
                    seen_urls.add(url)
                    images.append(
                        MaterialImage(
                            url=url,
                            kind=label or grp or name or None,
                            status=mat_status,
                        )
                    )
            if (
                urls
                or texts
                or counts
                or mat_status
                or ('defaultValue' in item and value_node is not None)
            ):
                summaries.append(
                    MaterialSummary(
                        group=grp,
                        name=name,
                        label=label,
                        status=mat_status,
                        text=' / '.join(texts) if texts else None,
                        count=counts[0] if counts else None,
                        image_url=urls[0] if urls else None,
                    )
                )
    return images, summaries


def parse_material_page(
    data: dict[str, Any],
    page: int,
) -> MaterialPage[MaterialItem]:
    size, total, rows = _page_data(data, page)
    items: list[MaterialItem] = []
    for index, value in enumerate(rows, start=1):
        try:
            item = _parse_material_row(value)
        except MaterialReadError as exc:
            raise _row_error(index, _row_item_id(value), exc) from exc
        items.append(item)
    return MaterialPage[MaterialItem](
        current_page=page, page_size=size, total=total, items=items
    )


def _parse_material_row(value: object) -> MaterialItem:
    row = _object(value)
    domain_raw = row.get('domainInfo')
    if domain_raw is not None:
        domain_info = _object(domain_raw)
        info_raw = domain_info.get('info')
        info = _object(info_raw) if info_raw is not None else {}
        item_id = _text(_first(info, 'itemId')) or _text(
            domain_info.get('domainId')
        )
        title = _text(_first(info, 'itemName', 'title', 'itemTitle')) or ''
        status = _text(
            _first(info, 'itemStatusName', 'statusName', 'itemStatus')
        )
        cover_url = _cover_url(info.get('itemPic'))
    else:
        item_id = _text(row.get('itemId'))
        title = _text(_first(row, 'title', 'itemTitle', 'itemName')) or ''
        status = _text(_first(row, 'itemStatusName', 'statusName', 'status'))
        cover_url = _cover_url(row.get('itemPic'))
    if not item_id:
        raise MaterialReadError('parse_error')
    images, summaries = _extract_yinhe_materials(row.get('material'))
    return MaterialItem(
        item_id=item_id,
        title=title,
        status=status,
        cover_url=cover_url,
        materials=images,
        summaries=summaries,
    )


def _extract_feed_images(row: dict[str, Any]) -> list[MaterialImage]:
    contents = row.get('defaultContents')
    if contents is None:
        return []
    if not isinstance(contents, list):
        raise MaterialReadError('parse_error')
    images: list[MaterialImage] = []
    seen: set[str] = set()

    def add_url(raw: object, kind: str) -> None:
        url = _image_url(raw)
        if url and url not in seen:
            seen.add(url)
            images.append(MaterialImage(url=url, kind=kind))

    for content_raw in contents:
        content = _object(content_raw)
        base = content.get('baseInfo')
        if base is None:
            continue
        base_obj = _object(base)
        if 'cover' in base_obj and base_obj['cover'] is not None:
            add_url(base_obj['cover'], '封面')
        pics = base_obj.get('pictures')
        if pics is not None:
            if not isinstance(pics, list):
                raise MaterialReadError('parse_error')
            for pic in pics:
                add_url(pic, '搜推图')
    return images


def _extract_feed_tags(raw_tags: object) -> list[str]:
    if raw_tags is None:
        return []
    if not isinstance(raw_tags, list):
        raise MaterialReadError('parse_error')
    tags: list[str] = []
    for entry in raw_tags:
        if isinstance(entry, Mapping):
            label = _text(_first(entry, 'flagName', 'tagName', 'name', 'title'))
        else:
            label = _text(entry)
        if label and label not in tags:
            tags.append(label)
    return tags


def parse_feed_materials(
    data: dict[str, Any],
    page: int,
) -> MaterialPage[MaterialItem]:
    model = _decode_dict(data['model']) if 'model' in data else data
    if model.get('success') is False:
        raise MaterialReadError('api_error')
    err_code = model.get('errorCode')
    if err_code is not None and str(err_code) != '0':
        raise MaterialReadError('api_error')
    size, total, rows = _page_data(
        model,
        page,
        page_keys=('pageIndex', 'currentPage', 'current'),
        total_keys=('totalCount', 'total'),
        rows_keys=('data', 'list', 'rows'),
        # The feed API numbers its rows by pageNo (1-based) but echoes
        # pageIndex as pageNo + 1, as a string. Measured live.
        echo_offset=1,
    )
    items: list[MaterialItem] = []

    def _parse_feed_row(value: object) -> MaterialItem:
        row = _object(value)
        item_id = _text(row.get('itemId'))
        if not item_id:
            raise MaterialReadError('parse_error')
        up_shelf = row.get('upShelf')
        if isinstance(up_shelf, bool):
            status = '上架' if up_shelf else '下架'
        else:
            status = _text(_first(row, 'statusName', 'status'))
        cover_url = _cover_url(row.get('mainImg'))
        return MaterialItem(
            item_id=item_id,
            title=_text(_first(row, 'title', 'itemTitle')) or '',
            status=status,
            cover_url=cover_url,
            price=_text(row.get('itemPrice')),
            materials=_extract_feed_images(row),
            tags=_extract_feed_tags(row.get('itemTags')),
        )

    for index, value in enumerate(rows, start=1):
        try:
            items.append(_parse_feed_row(value))
        except MaterialReadError as exc:
            raise _row_error(index, _row_item_id(value), exc) from exc
    return MaterialPage[MaterialItem](
        current_page=page, page_size=size, total=total, items=items
    )


def _extract_metric_urls(raw_list: object) -> list[str]:
    if raw_list is None:
        return []
    if not isinstance(raw_list, list):
        raise MaterialReadError('parse_error', 'metrics: not a list')
    urls: list[str] = []
    for entry in raw_list:
        # originImageMetrics mixes image entries with plain numbers (CTR,
        # impressions). A number is not a broken URL — there is no URL to
        # read — so it is skipped. A malformed *string* still fails loudly.
        if not isinstance(entry, (str, Mapping)):
            continue
        url = _image_url(entry)
        if url:
            urls.append(url)
    return urls


def parse_material_tests(
    data: dict[str, Any],
    page: int,
) -> MaterialPage[MaterialTest]:
    payload = _decode_dict(data['result']) if 'result' in data else data
    if payload.get('success') is False:
        raise MaterialReadError('api_error', 'result.success is false')
    # Same business-error shape the slots and feeds APIs use; without this
    # check a server-side failure surfaced as an anonymous parse_error.
    err_code = payload.get('errorCode')
    if err_code is not None and str(err_code) != '0':
        raise MaterialReadError('api_error', f'errorCode={err_code}')
    size, total, rows = _page_data(payload, page)
    items: list[MaterialTest] = []

    def _parse_test_row(value: object) -> MaterialTest:
        row = _object(value)
        item_id = _text(_first(row, 'domainId', 'itemId'))
        if not item_id:
            raise MaterialReadError('parse_error')
        head_raw = row.get('head')
        head = _object(head_raw) if head_raw is not None else {}
        title = _text(_first(head, 'itemTitle', 'title', 'itemName')) or ''
        item_status = _text(_first(head, 'itemStatusName', 'statusName'))
        origin_1_1 = _cover_url(head.get('originSourcePic11'))
        origin_3_4 = _cover_url(head.get('originSourcePic34'))

        columns_raw = row.get('columns')
        columns = _object(columns_raw) if columns_raw is not None else {}
        test_data_raw = columns.get('test_data')
        test_data = _object(test_data_raw) if test_data_raw is not None else {}
        data_list = test_data.get('dataList')
        if data_list is not None and not isinstance(data_list, list):
            raise MaterialReadError(
                'parse_error',
                f'dataList: expected a list, got {type(data_list).__name__}',
            )

        experiments: list[MaterialExperiment] = []
        materials: list[MaterialImage] = []
        for exp_raw in data_list or ():
            exp = _object(exp_raw)
            exp_task_id = _text(_first(exp, 'experimentTaskId', 'taskId'))
            source = _text(exp.get('imageTestSource'))
            exp_status = _text(_first(exp, 'testStatus', 'status'))
            metrics_raw = exp.get('originImageMetrics')
            metrics = _object(metrics_raw) if metrics_raw is not None else {}
            imgs_1_1 = _extract_metric_urls(metrics.get('1:1'))
            imgs_3_4 = _extract_metric_urls(metrics.get('3:4'))
            experiments.append(
                MaterialExperiment(
                    task_id=exp_task_id,
                    source=source,
                    status=exp_status,
                    images_1_1=imgs_1_1,
                    images_3_4=imgs_3_4,
                )
            )
            for url in imgs_1_1:
                materials.append(
                    MaterialImage(url=url, kind='1:1', status=exp_status)
                )
            for url in imgs_3_4:
                materials.append(
                    MaterialImage(url=url, kind='3:4', status=exp_status)
                )

        first_exp = experiments[0] if experiments else None
        return MaterialTest(
            task_id=first_exp.task_id if first_exp else None,
            item_id=item_id,
            title=title,
            item_status=item_status,
            status=first_exp.status if first_exp else None,
            origin_1_1_url=origin_1_1,
            origin_3_4_url=origin_3_4,
            materials=materials,
            experiments=experiments,
        )

    for index, value in enumerate(rows, start=1):
        try:
            items.append(_parse_test_row(value))
        except MaterialReadError as exc:
            raise _row_error(index, _row_item_id(value), exc) from exc
    return MaterialPage[MaterialTest](
        current_page=page, page_size=size, total=total, items=items
    )


def _pad_slots(value: object) -> list[str | None]:
    if value is None:
        return [None] * MAX_MAIN_3_4_SLOTS
    if isinstance(value, Mapping):
        value = value.get('value')
        if value is None:
            return [None] * MAX_MAIN_3_4_SLOTS
    if not isinstance(value, list) or len(value) > MAX_MAIN_3_4_SLOTS:
        raise MaterialReadError('parse_error')
    slots = [_image_url(entry) for entry in value]
    return slots + [None] * (MAX_MAIN_3_4_SLOTS - len(slots))


def parse_material_slots(
    data: dict[str, Any],
    item_id: str,
) -> MaterialSlots:
    err_code = data.get('errorCode')
    if err_code is not None and str(err_code) != '0':
        raise MaterialReadError('api_error')
    if 'value' in data and data['value'] is not None:
        raw_fields = _decode_json(data['value'])
        if not isinstance(raw_fields, list):
            raise MaterialReadError('parse_error')
        fields: dict[str, dict[str, Any]] = {}
        for entry in raw_fields:
            obj = _object(entry)
            name = obj.get('name')
            if isinstance(name, str) and name:
                fields[name] = obj
        id_entry = _first(fields, 'id', 'itemId')
        if (
            isinstance(id_entry, Mapping)
            and id_entry.get('value') is not None
            and _text(id_entry.get('value')) != item_id
        ):
            raise MaterialReadError('parse_error')
        square_entry = _first(fields, 'images', 'squareImages')
        if square_entry is None:
            raise MaterialReadError('parse_error')
        portrait_entry = _first(fields, 'threeToFourImages', 'portraitImages')
        return MaterialSlots(
            item_id=item_id,
            square=_pad_slots(square_entry),
            portrait=_pad_slots(portrait_entry),
        )
    observed_id = data.get('itemId')
    if observed_id is not None and _text(observed_id) != item_id:
        raise MaterialReadError('parse_error')
    square_raw = _first(data, 'images', 'squareImages')
    if square_raw is None:
        raise MaterialReadError('parse_error')
    return MaterialSlots(
        item_id=item_id,
        square=_pad_slots(square_raw),
        portrait=_pad_slots(
            _first(data, 'threeToFourImages', 'portraitImages')
        ),
    )
