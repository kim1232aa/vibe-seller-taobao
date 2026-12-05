"""Read scored.json without reimplementing or altering store-health scoring."""

from datetime import date
import math
import re
from typing import Any

from app.item_manage.errors import ItemManageError


def numeric(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def report_items(report: dict) -> list[dict]:
    items = report.get('items')
    if (
        not isinstance(items, list)
        or len(items) > 5000
        or any(not isinstance(item, dict) for item in items)
    ):
        raise ItemManageError(
            'invalid_report', '请上传 store-health 的 scored.json'
        )
    ids = [str(i.get('itemId', '')) for i in items]
    if len(ids) != len(set(ids)):
        raise ItemManageError('invalid_report', '体检结果存在重复商品 ID')
    return items


def candidates(
    report: dict,
    previous_report: dict | None = None,
    *,
    report_date: str | None = None,
    previous_date: str | None = None,
) -> list[dict]:
    items = report_items(report)
    previous = (
        {str(i.get('itemId', '')): i for i in report_items(previous_report)}
        if previous_report
        else {}
    )
    days = None
    if report_date and previous_date:
        try:
            days = (
                date.fromisoformat(report_date)
                - date.fromisoformat(previous_date)
            ).days
        except ValueError:
            raise ItemManageError('invalid_date', '复查日期须为 YYYY-MM-DD')
        if days <= 0:
            raise ItemManageError(
                'invalid_date', '本次报告日期必须晚于上次报告'
            )
    output = []
    for item in items:
        if item.get('tier') != '滞销款':
            continue
        item_id = str(item.get('itemId', ''))
        if not re.fullmatch(r'[1-9][0-9]{0,39}', item_id):
            raise ItemManageError(
                'invalid_report', '滞销候选缺少有效数字商品 ID'
            )
        score = item.get('score') if isinstance(item.get('score'), dict) else {}
        reasons = ['体检分层：滞销款；分层不等于自动批准下架。']
        for key, label in [
            ('scale', '规模'),
            ('efficiency', '效率'),
            ('growth', '增长'),
        ]:
            value = numeric(score.get(key))
            if value is not None:
                reasons.append(f'{label}得分 {value:g}')
        selectable = True
        if item.get('action') != '降低资源':
            selectable = False
            reasons.append('原体检建议观察或保持，请按原建议先复查。')
        status = str(item.get('itemStatus') or '')
        tags = item.get('tags') if isinstance(item.get('tags'), list) else []
        if (
            any(k in status for k in ('下架', '仓库', '失效', '冻结', '不合格'))
            or '状态异常' in tags
        ):
            selectable = False
            reasons.append('商品已非在售或状态异常，不重复下架。')
        if not status:
            reasons.append('体检未记录在售状态，预览时必须在店铺页面核实。')
        old = previous.get(item_id)
        if old and days is not None:
            old_amt, new_amt = (
                numeric(old.get('payAmt')),
                numeric(item.get('payAmt')),
            )
            old_rate, new_rate = (
                numeric(old.get('payRate')),
                numeric(item.get('payRate')),
            )
            if None not in (old_amt, new_amt, old_rate, new_rate):
                no_growth = (
                    new_amt == 0
                    if old_amt == 0
                    else (new_amt - old_amt) / old_amt < 0.2
                )
                stagnant = no_growth and new_rate <= old_rate
                reasons.append(
                    f'两报告间隔 {days} 天，支付金额与转化率'
                    f'{"未改善" if stagnant else "有改善信号"}。'
                )
                if stagnant and days >= 14:
                    reasons.append(
                        '达到一次 14 天复查的候选条件，请人工核对清仓/内容测试。'
                    )
                else:
                    selectable = False
                    reasons.append('尚未满足 14 天无改善条件，继续观察。')
            else:
                reasons.append('历史指标不完整，不能证明无改善。')
            reasons.append('只有一次对比，不能证明连续两期（28 天）均无改善。')
        else:
            reasons.append(
                '未提供历史复查或日期，不能证明 14 天/连续两期无改善；仅列候选供人工核对。'
            )
        output.append({
            'item_id': item_id,
            'title': str(item.get('itemName') or ''),
            'selectable': selectable,
            'reasons': reasons,
            'score': score,
            'tags': [str(t) for t in tags],
            'review_cycle': str(item.get('reviewCycle') or ''),
        })
    return output
