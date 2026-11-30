"""Response contracts for Qianniu material center and image-test queries."""

from collections.abc import Mapping
import re
from typing import Any, Generic, TypeVar
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, Field

from app.main_3_4.http_mtop import (
    MtopErrorKind,
    classify_mtop_response,
    parse_jsonp_or_json,
    response_block,
)
from app.main_3_4.qianniu_material_browser import MaterialReadError
from app.main_3_4.qianniu_spec import MAX_MAIN_3_4_SLOTS


class MaterialImage(BaseModel):
    url: str
    kind: str | None = None
    status: str | None = None


class MaterialSummary(BaseModel):
    group: str = ''
    name: str = ''
    label: str = ''
    status: str | None = None
    text: str | None = None
    count: int | None = None
    image_url: str | None = None


class MaterialItem(BaseModel):
    item_id: str
    title: str = ''
    status: str | None = None
    cover_url: str | None = None
    price: str | None = None
    materials: list[MaterialImage] = Field(default_factory=list)
    summaries: list[MaterialSummary] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)


class MaterialExperiment(BaseModel):
    task_id: str | None = None
    source: str | None = None
    status: str | None = None
    images_1_1: list[str] = Field(default_factory=list)
    images_3_4: list[str] = Field(default_factory=list)


class MaterialTest(BaseModel):
    task_id: str | None = None
    item_id: str | None = None
    title: str = ''
    item_status: str | None = None
    status: str | None = None
    origin_1_1_url: str | None = None
    origin_3_4_url: str | None = None
    materials: list[MaterialImage] = Field(default_factory=list)
    experiments: list[MaterialExperiment] = Field(default_factory=list)


_Row = TypeVar('_Row', MaterialItem, MaterialTest)


class MaterialPage(BaseModel, Generic[_Row]):
    current_page: int
    page_size: int
    total: int
    items: list[_Row]


class MaterialSlots(BaseModel):
    item_id: str
    square: list[str | None]
    portrait: list[str | None]


_SESSION_ERRORS = frozenset({
    MtopErrorKind.SESSION_EXPIRED,
    MtopErrorKind.TOKEN_EXPIRED,
    MtopErrorKind.MISSING_SESSION_COOKIE,
})
_IMAGE_KEYS = ('url', 'imageUrl', 'picUrl', 'imgUrl', 'cover', 'src')
_TEXT_KEYS = ('text', 'label', 'value', 'content')
_CONTAINER_KEYS = (
    'items',
    'list',
    'images',
    'pictures',
    'children',
    'defaultValue',
    'value',
)
_RELATIVE_COVER_RE = re.compile(r'(?:[A-Za-z0-9_-]+/)+[A-Za-z0-9_.-]+')
_MAX_EXTRACT_DEPTH = 6


def _error(kind: MtopErrorKind, detail: str = '') -> MaterialReadError:
    code = 'session_unavailable' if kind in _SESSION_ERRORS else kind.value
    return MaterialReadError(code, detail)


def _object(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise MaterialReadError(
            'parse_error',
            f'expected an object, got {type(value).__name__}',
        )
    return value


def _decode_dict(value: object) -> dict[str, Any]:
    try:
        if isinstance(value, str):
            value = parse_jsonp_or_json(value)
    except ValueError as exc:
        raise MaterialReadError('parse_error') from exc
    return _object(value)


def _decode_json(value: object) -> Any:
    if isinstance(value, str):
        try:
            return parse_jsonp_or_json(value)
        except ValueError as exc:
            raise MaterialReadError('parse_error') from exc
    return value


def require_material_response(raw: object, *, mtop: bool) -> dict[str, Any]:
    response = _object(raw)
    if response.get('error') in (
        'session_unavailable',
        'human_required',
        'network_error',
        'sdk_unavailable',
    ):
        raise MaterialReadError(response['error'])
    status, body = response.get('status'), response.get('body')
    if type(status) is not int:
        raise MaterialReadError('parse_error')
    if isinstance(body, str):
        try:
            body = parse_jsonp_or_json(body)
        except ValueError:
            body = None
    kind = response_block(status, '', body)
    if kind is not None:
        raise _error(kind)
    if 300 <= status < 400:
        raise MaterialReadError('session_unavailable')
    if not status or status >= 500:
        raise MaterialReadError('network_error')
    if mtop:
        result = classify_mtop_response(httpx.Response(status, json=body))
        if result.error_kind is not None:
            raise _error(result.error_kind, result.error)
        if result.data.get('success') is False:
            raise MaterialReadError(
                'api_error', result.error or 'mtop data.success is false'
            )
        return result.data
    if not 200 <= status < 300:
        raise MaterialReadError(
            'api_error', f'http status {status} outside 2xx'
        )
    payload = _decode_dict(body)
    if payload.get('success') is False:
        raise MaterialReadError('api_error', 'payload.success is false')
    if 'data' in payload and payload['data'] is not None:
        inner = _decode_dict(payload['data'])
        if inner.get('success') is False:
            raise MaterialReadError('api_error', 'data.success is false')
        return inner
    return payload


def _unsigned(value: object) -> int:
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        value = int(value) if len(value) <= 16 else None
    if type(value) is not int or value < 0:
        raise MaterialReadError('parse_error')
    return value


def _text(value: object) -> str | None:
    if isinstance(value, str):
        return value.strip()[:512] or None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    return None


def _first(data: Mapping[str, Any], *keys: str) -> Any:
    return next((data[key] for key in keys if data.get(key) is not None), None)


def _bad_url(value: object, where: str) -> MaterialReadError:
    """A ``parse_error`` whose evidence is the URL's host, never its path."""
    if isinstance(value, Mapping):
        value = next(
            (value[key] for key in _IMAGE_KEYS if value.get(key) is not None),
            None,
        )
    host = '?'
    if isinstance(value, str):
        try:
            host = (urlsplit(value).hostname or '(none)').lower()
        except ValueError:
            host = '(malformed)'
    return MaterialReadError(
        'parse_error', f'{where}: untrusted image host={host!r}'
    )


def _image_url(value: object) -> str | None:
    if isinstance(value, Mapping):
        value = _first(value, *_IMAGE_KEYS)
    if value is None or value == '':
        return None
    if not isinstance(value, str) or any(
        ch.isspace() or ord(ch) < 32 for ch in value
    ):
        raise MaterialReadError('parse_error', 'image url: not a plain string')
    normalized = 'https:' + value if value.startswith('//') else value
    # Alibaba's CDN answers over TLS; the material pages still emit plain
    # http:// links for video covers. Upgrade before the host check, so the
    # allow-list below still decides.
    if normalized.startswith('http://'):
        normalized = 'https://' + normalized[len('http://') :]
    try:
        parts = urlsplit(normalized)
        host = (parts.hostname or '').lower()
    except ValueError as exc:
        # urlsplit raises before a host exists (e.g. 'http://[::1/x').
        # Never read a bare IPv6/bracket fragment back into the log.
        raise MaterialReadError(
            'parse_error', 'image url: malformed, unparseable authority'
        ) from exc
    if (
        parts.scheme != 'https'
        or parts.netloc.lower() != host
        or not host.endswith('.alicdn.com')
        or not parts.path
        or '\\' in normalized
    ):
        raise _bad_url(value, 'image url')
    return normalized


def _cover_url(value: object) -> str | None:
    if isinstance(value, Mapping):
        value = _first(value, *_IMAGE_KEYS)
    if value is None or value == '':
        return None
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    if not stripped:
        return None
    if stripped.startswith(('https://', 'http://', '//')) or '://' in stripped:
        return _image_url(stripped)
    rel = stripped.lstrip('/')
    if (
        '..' in rel
        or '\\' in rel
        or any(ch in rel for ch in ('?', '#', '@'))
        or any(ch.isspace() or ord(ch) < 32 for ch in rel)
        or not _RELATIVE_COVER_RE.fullmatch(rel)
    ):
        return None
    prefix = (
        'https://img.alicdn.com/'
        if rel.startswith(('bao/upload/', 'bao/uploaded/'))
        else 'https://img.alicdn.com/bao/upload/'
    )
    return _image_url(prefix + rel)


def _row_error(
    index: int, item_id: str | None, exc: Exception
) -> MaterialReadError:
    """A parse failure naming WHICH row broke, for the server log only."""
    if isinstance(exc, MaterialReadError):
        evidence = f'row {index} (item_id={item_id or "unknown"}): {exc.evidence or exc.code}'
        return MaterialReadError(exc.code, evidence)
    return MaterialReadError(
        'parse_error',
        f'row {index} (item_id={item_id or "unknown"}): not an object',
    )


def _page_data(
    data: dict[str, Any],
    page: int,
    *,
    page_keys: tuple[str, ...] = ('currentPage', 'current'),
    total_keys: tuple[str, ...] = ('total',),
    rows_keys: tuple[str, ...] = ('list', 'dataSource', 'rows'),
    echo_offset: int = 0,
) -> tuple[int, int, list[Any]]:
    """Return ``(page_size, total, rows)`` for *page*, or raise.

    The response's page number must equal *page* plus ``echo_offset``: a page
    that is merely non-empty proves nothing, since the server falls back to
    its defaults for an out-of-range request.
    """
    pagination = _object(data.get('pagination', data))
    current = _unsigned(_first(pagination, *page_keys))
    size = _unsigned(pagination.get('pageSize'))
    total = _unsigned(_first(pagination, *total_keys))
    rows = _first(data, *rows_keys)
    shape = (
        f'page: requested={page} echoed={current} size={size} '
        f'total={total} '
        f'rows={len(rows) if isinstance(rows, list) else type(rows).__name__}'
    )
    if size <= 0 or not isinstance(rows, list):
        raise MaterialReadError('parse_error', shape)
    if current - echo_offset != page:
        raise MaterialReadError('parse_error', shape)
    if len(rows) > size or (not rows and (page - 1) * size < total):
        raise MaterialReadError('parse_error', shape)
    if rows and (page - 1) * size + len(rows) > total:
        raise MaterialReadError('parse_error', shape)
    return size, total, rows


def _looks_like_url(value: str) -> bool:
    return value.startswith(('https://', 'http://', '//')) or '://' in value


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


def _row_item_id(value: object) -> str | None:
    """Best-effort item id for error evidence, before full parsing."""
    if not isinstance(value, Mapping):
        return None
    domain = value.get('domainInfo')
    if isinstance(domain, Mapping):
        info = domain.get('info')
        if isinstance(info, Mapping):
            found = _text(_first(info, 'itemId'))
            if found:
                return found
        found = _text(domain.get('domainId'))
        if found:
            return found
    return _text(value.get('itemId')) or _text(value.get('domainId'))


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
