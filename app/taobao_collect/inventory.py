from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
import re
from typing import Any
from urllib.parse import parse_qs, urlsplit

from app.taobao_collect.models import RpaError

_PRODUCT_ID = re.compile(r'\d{5,20}\Z')
_PAGE = re.compile(r'(\d+)\s*/\s*(\d+)')
_TOTAL = re.compile(r'共\s*([\d,]+)\s*(?:件|条|个)')


def inventory_context(params: Mapping[str, Any]) -> dict[str, Any]:
    scope = str(params.get('scope') or '')
    pid = str(params.get('productId') or '')
    raw_limit = str(params.get('requestedLimit', 0))
    limit = int(raw_limit) if re.fullmatch(r'\d+', raw_limit) else -1
    valid = scope in {'single', 'top', 'all'}
    valid &= bool(_PRODUCT_ID.fullmatch(pid)) if scope == 'single' else not pid
    valid &= 1 <= limit <= 100100 if scope == 'top' else limit == 0
    if not valid:
        raise RpaError(
            'Invalid inventory scope/productId/requestedLimit',
            code='INVALID_DSL',
            step_id='before:inventory_context',
        )
    return {'scope': scope, 'product_id': pid, 'requested_limit': limit}


def _fail(message: str) -> RpaError:
    return RpaError(
        message,
        code='INVENTORY_CAPTURE_FAILED',
        step_id='after:inventory_capture',
    )


def _product_id(row: Mapping[str, Any]) -> str:
    text = str(row.get('productIdText') or '')
    match = re.search(r'(?:商品)?ID\s*[:：]?\s*(\d{5,20})\b', text, re.I)
    pid = match[1] if match else text.strip()
    url_id = parse_qs(urlsplit(str(row.get('productDetailUrl') or '')).query)
    href_pid = (url_id.get('id') or [''])[0]
    if not _PRODUCT_ID.fullmatch(pid):
        pid = href_pid
    if not _PRODUCT_ID.fullmatch(pid) or (href_pid and href_pid != pid):
        raise _fail('Inventory row has missing or conflicting product ID')
    return pid


def _stock(value: Any, name: str) -> int:
    text = str(value).strip().replace(',', '')
    if not re.fullmatch(r'\d+', text):
        raise _fail(f'Inventory row has unreadable {name}: {text!r}')
    return int(text)


@dataclass
class InventoryCapture:
    context: dict[str, Any]
    rows: list[dict[str, Any]] = field(default_factory=list)
    pages: list[tuple[int, int]] = field(default_factory=list)
    total: int | None = None

    def observe(self, key: str, value: Any, outputs: Mapping[str, Any]) -> None:
        if key not in {'inventory_rows', 'inventory_rows_next'}:
            return
        if not isinstance(value, list):
            raise _fail('Inventory page rows must be an array')
        suffix = '_next' if key.endswith('_next') else ''
        page = _PAGE.search(str(outputs.get('inventory_pagination' + suffix)))
        if not page:
            raise _fail('Inventory page number is unavailable')
        current, last = int(page[1]), int(page[2])
        if current < 1 or last < current or current != len(self.pages) + 1:
            raise _fail('Inventory pagination did not advance sequentially')
        total = _TOTAL.search(str(outputs.get('inventory_total' + suffix)))
        if total:
            got = int(total[1].replace(',', ''))
            if self.total is not None and got != self.total:
                raise _fail('Inventory total changed during capture')
            self.total = got
        seen = {row['product_id'] for row in self.rows}
        page_rows = []
        for raw in value:
            if not isinstance(raw, Mapping):
                raise _fail('Inventory row must be an object')
            if not any(value not in (None, '') for value in raw.values()):
                continue
            pid = _product_id(raw)
            if pid in seen:
                raise _fail('Repeated inventory product/page; capture stopped')
            seen.add(pid)
            page_rows.append({
                'product_id': pid,
                'product_name': str(raw.get('productName') or ''),
                'product_detail_url': str(raw.get('productDetailUrl') or ''),
                'main_image_url': str(raw.get('mainImageUrl') or ''),
                'product_status': str(raw.get('productStatus') or ''),
                'inventory_mode': str(raw.get('inventoryMode') or ''),
                'available_stock': _stock(raw.get('availableStock'), 'stock'),
                'pre_deducted_stock': _stock(
                    raw.get('preDeductedStock'), 'pre-deducted stock'
                ),
            })
        self.rows.extend(page_rows)
        self.pages.append((current, last))

    def finish(self, outputs: Mapping[str, Any]) -> dict[str, Any]:
        scope = self.context['scope']
        rows = self.rows
        if not self.pages:
            total = _TOTAL.search(str(outputs.get('inventory_empty_total')))
            if not outputs.get('inventory_empty_text') or not total:
                raise _fail('No inventory rows or confirmed empty result')
            if int(total[1].replace(',', '')) != 0:
                raise _fail('Empty inventory page contradicts total')
            self.total = 0
        if scope == 'single':
            if (
                len(rows) != 1
                or rows[0]['product_id'] != self.context['product_id']
            ):
                raise _fail('Single inventory query must uniquely match ID')
        else:
            limit = self.context['requested_limit']
            complete = (not self.pages and self.total == 0) or bool(
                self.pages
                and self.pages[-1][0] == self.pages[-1][1]
                and (self.total is None or len(rows) == self.total)
            )
            if scope == 'all' and not complete:
                raise _fail('Inventory capture ended before the final page')
            if scope == 'top':
                if len(rows) < limit and not complete:
                    raise _fail('Inventory top capture ended before limit')
                rows = rows[:limit]
        return {
            'schema': 'ecommerce.inventory-capture.v1',
            'grain': 'product',
            **self.context,
            'items': rows,
            'total': self.total,
            'pages': len(self.pages),
            'complete': True,
            'store_identity': str(
                outputs.get('inventory_store_identity') or ''
            ),
        }
