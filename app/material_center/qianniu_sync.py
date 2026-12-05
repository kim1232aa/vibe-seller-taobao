"""Targeted Qianniu Material Center queries and response parsing."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.main_3_4.qianniu_material_browser import (
    MaterialQuery,
    fetch_material_query,
)
from app.main_3_4.qianniu_materials import (
    _cover_url,
    _first,
    _image_url,
    _object,
    _page_data,
    _text,
    parse_material_slots,
    require_material_response,
)
from app.material_center.spec import (
    QIANNIU_COPY_ITEM_NAMES,
    QIANNIU_IMAGE_ITEM_NAMES,
    MaterialType,
)
from app.models.store import Store


class QianniuMaterialCenterRow(BaseModel):
    """Parsed Qianniu material-management item snapshot."""

    model_config = ConfigDict(frozen=True)

    item_id: str
    title: str = ''
    price: str | None = None
    shelf_status: str | None = None
    cover_url: str | None = None
    qianniu_assets: dict[str, Any] = Field(default_factory=dict)


class QianniuMaterialCenterPage(BaseModel):
    current_page: int
    page_size: int
    total: int
    items: list[QianniuMaterialCenterRow]


def _normalize_shelf_status(raw: str | None) -> str | None:
    text = (raw or '').strip()
    if not text:
        return None
    if '出售' in text or text == 'on_sale':
        return 'on_sale'
    if '仓库' in text or text == 'in_stock':
        return 'in_stock'
    if '下架' in text or text == 'delisted':
        return 'delisted'
    return text


def _collect_items_from_group(group: dict[str, Any]) -> list[dict[str, Any]]:
    collected: list[dict[str, Any]] = []

    def walk(node: object) -> None:
        if isinstance(node, list):
            for entry in node:
                walk(entry)
            return
        if not isinstance(node, dict):
            return
        form = node.get('form')
        if isinstance(form, dict) and isinstance(form.get('items'), list):
            for item in form['items']:
                if isinstance(item, dict):
                    collected.append(item)
                    walk(item.get('items'))
        if isinstance(node.get('items'), list):
            for item in node['items']:
                if isinstance(item, dict):
                    collected.append(item)
        for key in ('formVOList', 'children'):
            if isinstance(node.get(key), list):
                walk(node[key])

    walk(group)
    return collected


def _extract_first_url(node: object) -> str | None:
    if node is None:
        return None
    if isinstance(node, str):
        return _image_url(node)
    if isinstance(node, list):
        for entry in node:
            found = _extract_first_url(entry)
            if found:
                return found
        return None
    if isinstance(node, Mapping):
        for key in ('url', 'src', 'imgUrl', 'picUrl', 'cover'):
            if key in node:
                found = _extract_first_url(node[key])
                if found:
                    return found
        for val in node.values():
            found = _extract_first_url(val)
            if found:
                return found
    return None


def _parse_row(raw_row: object) -> QianniuMaterialCenterRow:
    row = _object(raw_row)
    domain_raw = row.get('domainInfo')
    if domain_raw is not None:
        domain = _object(domain_raw)
        info = _object(domain.get('info')) if domain.get('info') else {}
        item_id = _text(_first(info, 'itemId')) or _text(domain.get('domainId'))
        title = _text(_first(info, 'itemName', 'title', 'itemTitle')) or ''
        shelf_raw = _text(_first(info, 'itemStatusName', 'statusName'))
        cover_url = _cover_url(info.get('itemPic'))
        price = _text(_first(info, 'price', 'itemPrice'))
    else:
        item_id = _text(row.get('itemId'))
        title = _text(_first(row, 'title', 'itemTitle', 'itemName')) or ''
        shelf_raw = _text(_first(row, 'itemStatusName', 'statusName', 'status'))
        cover_url = _cover_url(row.get('itemPic'))
        price = _text(_first(row, 'price', 'itemPrice'))

    if not item_id:
        raise ValueError('Material Center row missing item_id')

    assets: dict[str, Any] = {
        'main_count': None,
        'white_bg': {'url': None, 'status': None, 'issue': None},
        'transparent': {'url': None, 'status': None, 'issue': None},
        'scene': {'url': None, 'status': None, 'issue': None},
        'video': {'count': None, 'status': None, 'observed': False},
        'activity': {'count': 0, 'status': None},
        'copy_fields': {
            'sell_point_1': '',
            'sell_point_2': '',
            'short_title': '',
            'item_title_8': '',
            'recommend_reason': '',
        },
        'quality_issues': [],
    }

    for group_raw in row.get('material') or ():
        group = _object(group_raw)
        for item in _collect_items_from_group(group):
            name = _text(item.get('name')) or ''
            cp = item.get('componentProps')
            cp_map = cp if isinstance(cp, Mapping) else {}
            mat_status = _text(
                _first(cp_map, 'materialStatusName', 'statusName', 'status')
            ) or _text(_first(item, 'materialStatusName', 'statusName'))
            issue = _text(
                _first(cp_map, 'urgeAuditInfo', 'auditFailReason', 'reason')
            )
            val = (
                item['defaultValue']
                if 'defaultValue' in item
                else item.get('value')
            )

            if name == 'itemPic' and isinstance(val, Mapping):
                cnt = val.get('count')
                if isinstance(cnt, int):
                    assets['main_count'] = cnt
                if not cover_url:
                    cover_url = _cover_url(val.get('cover'))
            elif name in QIANNIU_IMAGE_ITEM_NAMES:
                mt: MaterialType = QIANNIU_IMAGE_ITEM_NAMES[name]
                img_url = _extract_first_url(val)
                assets[mt.value] = {
                    'url': img_url,
                    'status': mat_status,
                    'issue': issue,
                }
                if issue:
                    assets['quality_issues'].append(
                        f'{item.get("title") or mt.value}: {issue}'
                    )
            elif name in QIANNIU_COPY_ITEM_NAMES:
                local_key = QIANNIU_COPY_ITEM_NAMES[name]
                assets['copy_fields'][local_key] = _text(val) or ''
            elif name == 'itemVideo':
                observed = False
                count = None
                if isinstance(val, Mapping) and isinstance(
                    val.get('materialGroup'), list
                ):
                    groups = val['materialGroup']
                    if groups and isinstance(groups[0], Mapping):
                        entries = groups[0].get('list')
                        if isinstance(entries, list):
                            observed = True
                            count = len(entries)
                assets['video'] = {
                    'count': count,
                    'status': mat_status,
                    'observed': observed,
                }
            elif name == 'activityPics':
                assets['activity'] = {
                    'count': len(val) if isinstance(val, (list, dict)) else 0,
                    'status': mat_status,
                }

    return QianniuMaterialCenterRow(
        item_id=item_id,
        title=title,
        price=price,
        shelf_status=_normalize_shelf_status(shelf_raw),
        cover_url=cover_url,
        qianniu_assets=assets,
    )


def extract_material_form_meta(raw_row: object) -> dict[str, dict[str, Any]]:
    """Extract per-field Yinhe ``/dpss/yinhe/form/save.do`` metadata."""
    row = _object(raw_row)
    domain_raw = row.get('domainInfo')
    domain = _object(domain_raw) if domain_raw is not None else {}
    info = _object(domain.get('info')) if domain.get('info') else {}
    fallback_domain_id = (
        domain.get('domainId')
        if domain.get('domainId') is not None
        else info.get('itemId') or row.get('itemId')
    )
    fallback_domain_type = domain.get('domainType')

    meta_by_key: dict[str, dict[str, Any]] = {}

    def _walk_items(node: object, form_vo: Mapping[str, Any]) -> None:
        if isinstance(node, list):
            for entry in node:
                _walk_items(entry, form_vo)
            return
        if not isinstance(node, Mapping):
            return
        name = _text(node.get('name')) or ''
        local_key: str | None = None
        if name in QIANNIU_IMAGE_ITEM_NAMES:
            local_key = QIANNIU_IMAGE_ITEM_NAMES[name].value
        elif name in QIANNIU_COPY_ITEM_NAMES:
            local_key = QIANNIU_COPY_ITEM_NAMES[name]

        if local_key:
            cp = node.get('componentProps')
            cp_map = cp if isinstance(cp, Mapping) else {}
            biz_id = (
                cp_map['bizId']
                if cp_map.get('bizId') is not None
                else form_vo.get('bizId')
            )
            biz_type = (
                cp_map['bizType']
                if cp_map.get('bizType') is not None
                else form_vo.get('bizType')
            )
            domain_id = (
                cp_map['domainId']
                if cp_map.get('domainId') is not None
                else (
                    form_vo.get('domainId')
                    if form_vo.get('domainId') is not None
                    else fallback_domain_id
                )
            )
            domain_type = (
                cp_map['domainType']
                if cp_map.get('domainType') is not None
                else (
                    form_vo.get('domainType')
                    if form_vo.get('domainType') is not None
                    else fallback_domain_type
                )
            )
            template_id = (
                form_vo['templateId']
                if form_vo.get('templateId') is not None
                else cp_map.get('templateId')
            )
            meta_by_key[local_key] = {
                'material_key': _text(cp_map.get('materialKey')) or name,
                'biz_id': biz_id,
                'biz_type': biz_type,
                'domain_id': domain_id,
                'domain_type': domain_type,
                'template_id': template_id,
                'version_info': form_vo.get('versionInfo'),
                'making_context': form_vo.get('makingContext'),
                'upload_action': _text(cp_map.get('action')) or None,
            }

        nested = node.get('items')
        if isinstance(nested, list):
            _walk_items(nested, form_vo)

    for group_raw in row.get('material') or ():
        group = _object(group_raw)
        form_vos = group.get('formVOList')
        if not isinstance(form_vos, list):
            continue
        for vo_raw in form_vos:
            if not isinstance(vo_raw, Mapping):
                continue
            form = vo_raw.get('form')
            if isinstance(form, Mapping) and isinstance(
                form.get('items'), list
            ):
                _walk_items(form['items'], vo_raw)
            if isinstance(vo_raw.get('items'), list):
                _walk_items(vo_raw['items'], vo_raw)

    return meta_by_key


def parse_material_center_page(
    payload: dict[str, Any], page: int
) -> QianniuMaterialCenterPage:
    """Parse ``sellerMaterialDataListV2`` payload into structured rows."""
    root = (
        payload.get('data')
        if isinstance(payload.get('data'), dict)
        else payload
    )
    size, total, rows = _page_data(
        root, page, rows_keys=('dataSource', 'list', 'rows', 'data')
    )
    items = [_parse_row(raw) for raw in rows]
    return QianniuMaterialCenterPage(
        current_page=page, page_size=size, total=total, items=items
    )


async def fetch_material_center_item_with_meta(
    store: Store,
    manager: Any,
    item_id: str,
) -> tuple[QianniuMaterialCenterRow, dict[str, dict[str, Any]]] | None:
    """Fetch one item snapshot plus Yinhe form writeback metadata."""
    params: dict[str, Any] = {
        'code': 'sellerMaterialDataListV2',
        'useNewForm': 'true',
        'sceneId': 24,
        'productionConfigId': 46,
        'RESERVED_SCENE_SELECT': 24,
        'currentPage': 1,
        'pageSize': 10,
        'itemIdOrName': item_id.strip(),
    }
    raw = await fetch_material_query(
        store, manager, MaterialQuery.MATERIALS, params
    )
    data = require_material_response(raw, mtop=False)
    root = data.get('data') if isinstance(data.get('data'), dict) else data
    _size, _total, rows = _page_data(
        root, 1, rows_keys=('dataSource', 'list', 'rows', 'data')
    )
    for raw_row in rows:
        parsed = _parse_row(raw_row)
        if parsed.item_id == item_id.strip():
            return parsed, extract_material_form_meta(raw_row)
    return None


async def fetch_material_center_page(
    store: Store,
    manager: Any,
    *,
    query: str = '',
    page: int = 1,
    page_size: int = 10,
) -> QianniuMaterialCenterPage:
    """Fetch a targeted page (or single item via itemIdOrName) from Qianniu."""
    params: dict[str, Any] = {
        'code': 'sellerMaterialDataListV2',
        'useNewForm': 'true',
        'sceneId': 24,
        'productionConfigId': 46,
        'RESERVED_SCENE_SELECT': 24,
        'currentPage': page,
        'pageSize': page_size,
    }
    if query.strip():
        params['itemIdOrName'] = query.strip()
    raw = await fetch_material_query(
        store, manager, MaterialQuery.MATERIALS, params
    )
    data = require_material_response(raw, mtop=False)
    return parse_material_center_page(data, page)


async def fetch_item_square_references(
    store: Store, manager: Any, item_id: str
) -> list[dict[str, Any]]:
    """Fetch 1:1 main slots (#1..#5) for *item_id* as reference candidates."""
    payload_id: int | str = (
        int(item_id) if item_id.isdigit() and len(item_id) <= 15 else item_id
    )
    raw = await fetch_material_query(
        store, manager, MaterialQuery.SLOTS, {'itemId': payload_id}
    )
    data = require_material_response(raw, mtop=True)
    slots = parse_material_slots(data, item_id)
    refs: list[dict[str, Any]] = []
    for idx, url in enumerate(slots.square, start=1):
        if url:
            refs.append({'slot': idx, 'url': url, 'kind': '1:1主图'})
    return refs
