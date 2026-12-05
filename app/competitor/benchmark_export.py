"""Sample CSV generation and formula-safe benchmark CSV export."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import csv
import io
from typing import Any

from app.competitor.benchmark import (
    BenchmarkValidationError,
    normalize_platform,
)
from app.taobao_collect.ledger_records import CSV_ENCODINGS

_FORMULA_PREFIXES = ('=', '+', '-', '@', '\t', '\r')


def _csv_safe_cell(value: Any) -> Any:
    if value is None:
        return ''
    if isinstance(value, int | float) and not isinstance(value, bool):
        return value
    text = str(value)
    if text and text[0] in _FORMULA_PREFIXES:
        try:
            float(text)
            return text
        except ValueError:
            return "'" + text
    return text


def build_sample_csv(
    platform: str,
    *,
    layout: str = 'long',
    encoding: str = 'utf-8-sig',
) -> bytes:
    """Generate an honest, ready-to-import sample CSV for *platform*."""
    plat = normalize_platform(platform)
    enc = str(encoding or 'utf-8-sig').strip().lower()
    if enc not in CSV_ENCODINGS:
        raise BenchmarkValidationError(f'不支持的导出编码 {enc!r}')
    lay = str(layout or 'long').strip().lower()
    if lay not in ('long', 'wide'):
        raise BenchmarkValidationError("layout 只能是 'long' 或 'wide'")

    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator='\n')

    if plat == 'pdd':
        if lay == 'wide':
            writer.writerow([
                '日期',
                '店铺成交金额[元]_本店',
                '店铺成交金额[元]_同行均值',
                '店铺支付转化率_本店',
                '店铺支付转化率_同行优秀值',
                '店铺退款率_本店',
                '店铺退款率_同行均值',
                '口径说明',
            ])
            writer.writerows([
                [
                    '2026-12-01',
                    '12500.00',
                    '10000.00',
                    '4.20%',
                    '5.00%',
                    '2.10%',
                    '0%',
                    '样例：含正常对标与零分母示例（PDD无78项目录，仅商家同口径列）',
                ],
                [
                    '2026-12-02',
                    '11800.00',
                    '-',
                    '3.90%',
                    '4.80%',
                    '-',
                    '2.50%',
                    '样例：含同行缺值与本店缺值示例',
                ],
                [
                    '2026-12-03',
                    '13200.00',
                    '11000.00',
                    '4.60%',
                    '5.10%',
                    '1.90%',
                    '2.30%',
                    '样例：连续多日同口径对比示例',
                ],
            ])
        else:
            writer.writerow([
                '日期',
                '指标名称',
                '本店值',
                '同行基准值',
                '同行来源',
                '单位',
                '口径说明',
            ])
            writer.writerows([
                [
                    '2026-12-01',
                    '店铺成交金额',
                    '12500.00',
                    '10000.00',
                    '同行均值',
                    '元',
                    '样例数据：正常可对标',
                ],
                [
                    '2026-12-01',
                    '店铺支付转化率',
                    '4.20%',
                    '5.00%',
                    '同行优秀值',
                    '%',
                    '样例数据：优秀值对标',
                ],
                [
                    '2026-12-01',
                    '店铺推广成交额',
                    '800.00',
                    '0',
                    '同行均值',
                    '元',
                    '样例数据：零分母示例',
                ],
                [
                    '2026-12-02',
                    '店铺退款率',
                    '',
                    '2.40%',
                    '同行均值',
                    '%',
                    '样例数据：本店缺值示例',
                ],
            ])
        return buf.getvalue().encode(enc, errors='replace')

    prefix = 'tb' if plat == 'taobao' else 'tm'
    if lay == 'wide':
        writer.writerow([
            '日期',
            '店铺支付金额[元]_本店',
            '店铺支付金额[元]_同行均值',
            '店铺支付转化率_本店',
            '店铺支付转化率_同行优秀值',
            '店铺客单价[元]_本店',
            '店铺客单价[元]_同行均值',
        ])
        writer.writerows([
            [
                '2026-12-01',
                '18600.00',
                '15000.00',
                '3.60%',
                '4.50%',
                '128.00',
                '0',
            ],
            [
                '2026-12-02',
                '19200.00',
                '-',
                '3.80%',
                '4.60%',
                '-',
                '115.00',
            ],
            [
                '2026-12-03',
                '21500.00',
                '16000.00',
                '4.10%',
                '4.70%',
                '135.00',
                '120.00',
            ],
        ])
    else:
        writer.writerow([
            '日期',
            '指标ID',
            '指标名称',
            '本店值',
            '同行基准值',
            '同行来源',
            '单位',
            '口径说明',
        ])
        writer.writerows([
            [
                '2026-12-01',
                f'{prefix}_store_概览_支付金额',
                '店铺支付金额（本店与同行对标）',
                '18600.00',
                '15000.00',
                '同行均值',
                '元',
                '样例数据：61项概览对标',
            ],
            [
                '2026-12-01',
                f'{prefix}_store_概览_支付转化率',
                '店铺支付转化率（本店与同行对标）',
                '3.60%',
                '4.50%',
                '同行优秀值',
                '%',
                '样例数据：优秀值对标',
            ],
            [
                '2026-12-01',
                f'{prefix}_store_概览_客单价',
                '店铺客单价（本店与同行对标）',
                '128.00',
                '0',
                '同行均值',
                '元',
                '样例数据：零分母示例',
            ],
            [
                '2026-12-02',
                f'{prefix}_traffic_店铺_访客数环比',
                '店铺流量来源访客数环比',
                '8.50%',
                '-',
                '同行均值',
                '%',
                '样例数据：17项流量环比（缺同行值示例）',
            ],
        ])
    return buf.getvalue().encode(enc, errors='replace')


def export_benchmark_csv_bytes(
    records: Sequence[Mapping[str, Any]],
    *,
    encoding: str = 'utf-8-sig',
) -> bytes:
    """Export computed benchmark records as formula-safe CSV bytes."""
    enc = str(encoding or 'utf-8-sig').strip().lower()
    if enc not in CSV_ENCODINGS:
        raise BenchmarkValidationError(f'不支持的导出编码 {enc!r}')
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator='\n')

    writer.writerow([
        '日期',
        '平台',
        '指标ID',
        '指标名称',
        '目录口径',
        '单位',
        '本店值',
        '本店来源',
        '同行基准值',
        '同行基准来源',
        '绝对差异',
        '百分比差异(%)',
        '差异状态',
        '口径说明',
    ])
    for rec in records:
        writer.writerow([
            _csv_safe_cell(rec.get('biz_date', '')),
            _csv_safe_cell(rec.get('platform', '')),
            _csv_safe_cell(rec.get('metric_id', '')),
            _csv_safe_cell(rec.get('metric_name', '')),
            _csv_safe_cell(
                '78项目录' if rec.get('catalog_matched') else '自定义同口径'
            ),
            _csv_safe_cell(rec.get('unit', '')),
            _csv_safe_cell(
                rec.get('own_value') if rec.get('own_value') is not None else ''
            ),
            _csv_safe_cell(rec.get('own_source_label', '')),
            _csv_safe_cell(
                rec.get('peer_value')
                if rec.get('peer_value') is not None
                else ''
            ),
            _csv_safe_cell(rec.get('peer_source_label', '')),
            _csv_safe_cell(
                rec.get('abs_diff') if rec.get('abs_diff') is not None else ''
            ),
            _csv_safe_cell(
                rec.get('pct_diff') if rec.get('pct_diff') is not None else ''
            ),
            _csv_safe_cell(rec.get('status_label', '')),
            _csv_safe_cell(rec.get('caliber_note', '')),
        ])
    return buf.getvalue().encode(enc, errors='replace')
