"""Official Excel round trips, wrapping the existing listing_bulk helper."""

import base64
import binascii
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from functools import lru_cache
import importlib.util
from io import BytesIO
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from typing import Any
import zipfile

from app.item_manage.errors import ItemManageError

MAX_BYTES = 12 * 1024 * 1024
MAX_ROWS = 5000
SCRIPT = (
    Path(__file__).resolve().parents[1]
    / 'skills_v2'
    / 'qianniu-listing'
    / 'scripts'
    / 'listing_bulk.py'
)
ALIASES = {
    'price': ('价格', '一口价', '商品价格'),
    'stock': ('库存', '库存数量', '商品库存'),
    'title': ('商品标题', '宝贝标题', '标题'),
}


def available() -> bool:
    return importlib.util.find_spec('openpyxl') is not None and SCRIPT.is_file()


@lru_cache(maxsize=1)
def helper():
    if not available():
        raise ItemManageError(
            'excel_unavailable', '未安装 openpyxl，此功能不可用'
        )
    spec = importlib.util.spec_from_file_location(
        'item_manage_listing_bulk', SCRIPT
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def decode_upload(filename: str, content: str) -> bytes:
    if Path(filename).suffix.lower() != '.xlsx':
        raise ItemManageError(
            'invalid_workbook', '请上传千牛官方导出的 .xlsx 文件'
        )
    if len(content) > MAX_BYTES * 4 // 3 + 4:
        raise ItemManageError('workbook_too_large', 'Excel 文件超过 12 MiB')
    try:
        data = base64.b64decode(content, validate=True)
    except (ValueError, binascii.Error):
        raise ItemManageError('invalid_workbook', 'Excel 文件编码无效')
    if len(data) > MAX_BYTES:
        raise ItemManageError('workbook_too_large', 'Excel 文件超过 12 MiB')
    return data


def load_workbook(data: bytes):
    try:
        if len(data) > MAX_BYTES:
            raise ValueError('compressed size')
        with zipfile.ZipFile(BytesIO(data)) as archive:
            info = archive.infolist()
            if (
                len(info) > 2000
                or sum(i.file_size for i in info) > 64 * MAX_BYTES
            ):
                raise ValueError('expanded size')
            if any(i.filename.endswith('vbaProject.bin') for i in info):
                raise ValueError('macros')
        wb = helper().openpyxl.load_workbook(BytesIO(data), data_only=False)
        if len(wb.worksheets) > 20 or any(
            ws.max_row > MAX_ROWS + 12 or ws.max_column > 200
            for ws in wb.worksheets
        ):
            wb.close()
            raise ValueError('worksheet size')
        return wb
    except ItemManageError:
        raise
    except Exception:
        raise ItemManageError(
            'invalid_workbook', '文件损坏或超出 Excel 安全大小限制'
        )


def table(wb):
    ws = wb.worksheets[0]
    row, headers = helper()._find_header_row(ws)
    names = [h for h in headers if h]
    if len(names) != len(set(names)):
        raise ItemManageError(
            'duplicate_header', '表头重名，无法安全按列名修改'
        )
    ident = helper()._identity_col(headers)
    if not ident:
        raise ItemManageError('missing_identity', '未找到商品 ID 列')
    return ws, row, headers, ident


def cell_value(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def item_identity(value: Any) -> str:
    if isinstance(value, bool) or (
        isinstance(value, float)
        and (not value.is_integer() or abs(value) > 2**53)
    ):
        raise ItemManageError(
            'invalid_identity', '商品 ID 不是精确的文本或整数'
        )
    return str(int(value) if isinstance(value, float) else value).strip()


def inspect_workbook(data: bytes) -> dict:
    wb = load_workbook(data)
    try:
        ws, header_row, headers, id_col = table(wb)
        rows = []
        seen = set()
        for cells in ws.iter_rows(min_row=header_row + 1, values_only=True):
            raw_id = cells[id_col - 1]
            if raw_id in (None, ''):
                if any(v not in (None, '') for v in cells):
                    raise ItemManageError(
                        'missing_identity', '存在缺少商品 ID 的数据行'
                    )
                continue
            item_id = item_identity(raw_id)
            if not re.fullmatch(r'[1-9][0-9]{0,39}', item_id):
                raise ItemManageError(
                    'invalid_identity', '商品 ID 列含非数字值'
                )
            if item_id in seen:
                raise ItemManageError(
                    'duplicate_identity',
                    '商品 ID 重复，可能是 SKU 子表；请使用唯一商品 ID 模板',
                )
            seen.add(item_id)
            rows.append({
                'item_id': item_id,
                'cells': {
                    h: cell_value(cells[i]) for i, h in enumerate(headers) if h
                },
            })
        return {
            'sheet': ws.title,
            'header_row': header_row,
            'headers': [h for h in headers if h],
            'identity_column': headers[id_col - 1],
            'rows': rows,
            'columns': {
                key: next((h for h in choices if h in headers), '')
                for key, choices in ALIASES.items()
            },
            'warnings': [
                '保留原表全部未修改单元格和 SKU 工作表；'
                '请从千牛新鲜导出选定商品，再核对官方导入范围。'
            ],
            'helper_output': run_helper('inspect', data)[0],
        }
    finally:
        wb.close()


def number(value: Any, *, integer: bool = False) -> Decimal:
    try:
        if isinstance(value, bool):
            raise ValueError
        result = Decimal(str(value))
        if not result.is_finite() or result < 0:
            raise ValueError
        if integer and result != result.to_integral_value():
            raise ValueError
        return result
    except (InvalidOperation, ValueError):
        raise ItemManageError(
            'invalid_value', '价格或库存必须为非负有效数值，库存须为整数'
        )


def changed_value(kind: str, value: Any) -> Any:
    if kind == 'price':
        return str(number(value).quantize(Decimal('0.01'), ROUND_HALF_UP))
    if kind == 'stock':
        return int(number(value, integer=True))
    value = str(value)
    if not value.strip() or value.lstrip().startswith(('=', '+', '-', '@')):
        raise ItemManageError(
            'invalid_title', '标题不能为空或以 Excel 公式标记开头'
        )
    return value


def preview_changes(data: bytes, request: dict) -> dict:
    source = inspect_workbook(data)
    columns = {k: v for k, v in request.get('columns', {}).items() if v}
    if (
        not columns
        or len(set(columns.values())) != len(columns)
        or any(
            k not in ALIASES
            or v not in source['headers']
            or v == source['identity_column']
            for k, v in columns.items()
        )
    ):
        raise ItemManageError(
            'invalid_columns',
            '请选择导出文件中实际存在且不重复的价格/库存/标题列',
        )
    reverse = {v: k for k, v in columns.items()}
    rows_by_id = {r['item_id']: r for r in source['rows']}
    selected = request.get('item_ids') or []
    if len(selected) != len(set(selected)) or any(
        i not in rows_by_id for i in selected
    ):
        raise ItemManageError(
            'unknown_identity', '选定商品必须唯一且存在于导出文件'
        )
    rules = request.get('rules') or {}
    edits = request.get('edits') or []
    factor = rules.get('price_factor')
    if factor is not None:
        factor = number(factor)
        if factor == 0:
            raise ItemManageError('invalid_value', '价格系数必须大于 0')
    stock = rules.get('stock_value')
    if stock is not None:
        stock = changed_value('stock', stock)
    requires = {
        'price': factor is not None,
        'stock': stock is not None,
        'title': any(
            rules.get(k)
            for k in (
                'title_prefix',
                'title_suffix',
                'title_find',
                'title_replace',
            )
        ),
    }
    if any(enabled and key not in columns for key, enabled in requires.items()):
        raise ItemManageError('invalid_columns', '规则对应的列尚未选择')
    if any(requires.values()) and not selected:
        raise ItemManageError('empty_selection', '批量规则需要先勾选商品')
    pending: dict[str, dict] = {}
    for item_id in selected:
        fields = rows_by_id[item_id]['cells']
        target = pending.setdefault(item_id, {})
        if factor is not None:
            target[columns['price']] = changed_value(
                'price', number(fields[columns['price']]) * factor
            )
        if stock is not None:
            target[columns['stock']] = stock
        if requires['title']:
            title = str(fields[columns['title']] or '')
            if rules.get('title_find'):
                title = title.replace(
                    rules['title_find'], rules.get('title_replace', '')
                )
            target[columns['title']] = changed_value(
                'title',
                rules.get('title_prefix', '')
                + title
                + rules.get('title_suffix', ''),
            )
    seen_edits = set()
    for edit in edits:
        item_id = edit['item_id']
        if item_id in seen_edits or item_id not in rows_by_id:
            raise ItemManageError(
                'unknown_identity', '编辑商品 ID 重复或不在导出文件内'
            )
        seen_edits.add(item_id)
        for column, value in edit['fields'].items():
            if column not in reverse:
                raise ItemManageError(
                    'invalid_columns', '只能修改明确选定的价格/库存/标题列'
                )
            pending.setdefault(item_id, {})[column] = changed_value(
                reverse[column], value
            )
    rows, specs = [], []
    for item_id, fields in pending.items():
        cells = rows_by_id[item_id]['cells']
        changes = {
            column: {'before': cells[column], 'after': value}
            for column, value in fields.items()
            if str(cells[column]) != str(value)
        }
        if not changes:
            continue
        rows.append({
            'item_id': item_id,
            'changes': changes,
            'expected': {reverse[c]: v['after'] for c, v in changes.items()},
            'status': 'preview',
            'message': '',
            'after': None,
        })
        specs.append({
            '商品ID': item_id,
            'fields': {c: v['after'] for c, v in changes.items()},
        })
    if not rows:
        raise ItemManageError('no_changes', '没有可预览的差异')
    return {
        'rows': rows,
        'spec': {'rows': specs},
        'columns': columns,
        'warnings': source['warnings'],
    }


def run_helper(
    command: str, data: bytes, spec: dict | None = None
) -> tuple[str, bytes]:
    helper()
    with TemporaryDirectory(prefix='item-manage-') as temp:
        source = Path(temp) / 'source.xlsx'
        source.write_bytes(data)
        args = [sys.executable, str(SCRIPT), command, str(source)]
        output = Path(temp) / 'import.xlsx'
        if spec is not None:
            spec_path = Path(temp) / 'spec.json'
            spec_path.write_text(
                json.dumps(spec, ensure_ascii=False), encoding='utf-8'
            )
            args += ['--spec', str(spec_path), '--out', str(output)]
        try:
            result = subprocess.run(
                args,
                capture_output=True,
                text=True,
                encoding='utf-8',
                timeout=30,
                env={**os.environ, 'PYTHONUTF8': '1'},
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise ItemManageError('helper_failed', 'Excel 辅助脚本运行失败')
        allowed = (0, 1) if command == 'parse-import' else (0,)
        if result.returncode not in allowed or 'warning:' in result.stderr:
            raise ItemManageError(
                'helper_failed', '辅助脚本未完整处理预期行，请检查模板'
            )
        return result.stdout, output.read_bytes() if spec is not None else b''


def generate_workbook(data: bytes, spec: dict) -> bytes:
    load = load_workbook(data)
    load.close()
    return run_helper('fill', data, spec)[1]


def parse_import_results(data: bytes) -> dict:
    wb = load_workbook(data)
    try:
        ws, header_row, headers, id_col = table(wb)
        status_col = next(
            (
                i
                for i, h in enumerate(headers)
                if any(t in h for t in ('结果', '状态', '是否成功'))
            ),
            None,
        )
        reason_col = next(
            (
                i
                for i, h in enumerate(headers)
                if any(t in h for t in ('原因', '错误', '备注', 'message'))
            ),
            None,
        )
        if status_col is None:
            raise ItemManageError(
                'missing_status', '导入结果缺少结果/状态列，不能推定成功'
            )
        rows, seen = [], set()
        for values in ws.iter_rows(min_row=header_row + 1, values_only=True):
            raw = values[id_col - 1]
            if raw in (None, ''):
                if any(v not in (None, '') for v in values):
                    raise ItemManageError(
                        'missing_identity', '结果行缺少商品 ID'
                    )
                continue
            item_id = item_identity(raw)
            if item_id in seen:
                raise ItemManageError(
                    'duplicate_identity', '导入结果的商品 ID 重复'
                )
            seen.add(item_id)
            status = str(values[status_col] or '').strip()
            reason = (
                str(values[reason_col] or '').strip()
                if reason_col is not None
                else ''
            )
            explicit = status in (
                '成功',
                '导入成功',
                '修改成功',
                'success',
                'SUCCESS',
            )
            failed = any(
                k in status for k in ('失败', '错误', 'fail', 'FAIL')
            ) or (reason and not explicit)
            rows.append({
                'item_id': item_id,
                'status': 'failed'
                if failed
                else 'reported_success'
                if explicit
                else 'unknown',
                'reason': reason,
            })
        return {
            'rows': rows,
            'helper_output': run_helper('parse-import', data)[0],
        }
    finally:
        wb.close()
