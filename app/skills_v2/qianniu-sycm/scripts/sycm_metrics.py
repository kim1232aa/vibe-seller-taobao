#!/usr/bin/env python3
"""SYCM overview metrics parser and trailing-window single-day anchor helper.

Ports the Taobao/Tmall 生意参谋 (``sycm.taobao.com``) overview parser:
- ``SYCM_FIELD_LABELS`` mapping for ``/portal/coreIndex/new/trend/v3.json``.
- ``parse_sycm_metrics()`` for ``content.data.self`` 30-day daily series.
- ``build_trailing_window_query()`` single-day anchor formatter
  (``YYYY-MM-DD%7CYYYY-MM-DD``) avoiding ``code: 1003``.
"""

from __future__ import annotations

import argparse
from collections.abc import Mapping
from datetime import date, datetime, timedelta, timezone
import json
import math
from pathlib import Path
import re
import sys
from typing import Any

SHANGHAI_TZ = timezone(timedelta(hours=8))

SYCM_HOME_URL = 'https://sycm.taobao.com/portal/home.htm'
SYCM_OVERVIEW_TREND_URL = (
    'https://sycm.taobao.com/portal/coreIndex/new/trend/v3.json'
)

_DAY_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
_DIGITS_TS_RE = re.compile(r'^\d{10,}$')
_SINGLE_DAY_MODES = frozenset({'trailing_window', 'per_day', 'snapshot'})
_IGNORED_SERIES_FIELDS = frozenset({'statDate', 'userId'})

# SYCM trend/v3.json field key -> Chinese metric label.
# Unlisted fields retain their raw key without guessing.
SYCM_FIELD_LABELS: dict[str, str] = {
    # 成交
    'payAmt': '成交金额',
    'payOrdCnt': '支付订单数',
    'payByrCnt': '支付买家数',
    'payItmCnt': '成交商品件数',
    'payRate': '支付转化率',
    'subPayOrdAmt': '子订单支付金额',
    'subPayOrdSubCnt': '子订单数',
    'netPaymentAmount': '净支付金额',
    'olderPayAmt': '老买家支付金额',
    'rePurchasePayAmount': '复购支付金额',
    'noBuyPayGmv': '未支付成交金额',
    'hasBuyPayGmv': '有支付成交金额',
    # 流量
    'uv': '访客数',
    'pv': '浏览量',
    'consultingUv': '咨询访客数',
    'consultRate': '咨询率',
    'stayTime': '停留时长',
    'contentStayTime': '内容停留时长',
    'followStayTime': '关注停留时长',
    'interestPortalUv': '兴趣访客数',
    'hasPurchaseNewUv': '新客访客数',
    'hasPurchaseUbyCntRate': '新客成交转化率',
    # 加购 / 收藏
    'cartCnt': '加购件数',
    'cartItemCnt': '加购商品件数',
    'cartByrCnt': '加购买家数',
    'cltItmCnt': '收藏商品件数',
    # 花费
    'feedCharge': '内容花费',
    'admCostFamtQzt': '广告花费',
    'p4pExpendAmt': '直通车花费',
    'zzExpendAmt': '钻展花费',
    'tkExpendAmt': '淘客花费',
    'adStrategyAmt': '投放策略花费',
    'livePayAmt': '直播成交金额',
    # 客户
    'shopCustomer': '店铺客户数',
    'cstUserCnt': '客服接待人数',
    'cstTransRate': '客服转化率',
    'payOldByrCnt': '老买家数',
    'noPurchaseBuyCnt': '未支付买家数',
    # 退款 / 服务
    'rfdSucAmt': '退款成功金额',
    'payShopRfdAmt': '店铺退款金额',
    'ordRfdRate': '订单退款率',
    'payAmtRfdRate': '支付金额退款率',
    'realPayrealRfdRate': '实付退款率',
    'sucRefundRate': '退款成功率',
    'rfdFinshDur': '退款完成时长',
    'disputeDutyRatio': '纠纷责任率',
    'gotInTime48hRate': '48小时揽收率',
    'postTimeLenHour': '发货时长',
    'avgSignTimeHh': '平均签收时长',
    'wwReplyManualAvgTimeLen': '旺旺人工回复时长',
    'wwGoodCstEvaRate': '好评率',
    'sign_ord_cnt_1d_001': '单日签收订单数',
    # 商品 / 内容
    'releaseItmCnt': '在架商品数',
    'postVideoCheckCnt': '发布视频数',
    'allContentSupplyScale': '内容供给量',
    'productCoverage': '商品覆盖率',
    'cubeAmt': '立方体金额',
}


def _is_finite_number(value: Any) -> bool:
    return (
        isinstance(value, int | float)
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _to_finite_number(value: Any) -> int | float | None:
    if _is_finite_number(value):
        return value
    if isinstance(value, str) and (text := value.strip()):
        try:
            num = float(text)
        except ValueError:
            return None
        return num if math.isfinite(num) else None
    return None


def _parse_day(value: date | str) -> date:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    text = str(value).strip()
    if not _DAY_RE.match(text):
        raise ValueError(f'date must be YYYY-MM-DD: {text!r}')
    return date.fromisoformat(text)


def date_label(value: Any, *, tz: timezone = SHANGHAI_TZ) -> str:
    """Convert a SYCM statDate (ms timestamp or YYYY-MM-DD) to YYYY-MM-DD."""
    if value is None or value == '' or isinstance(value, bool):
        return ''
    if isinstance(value, int | float) or (
        isinstance(value, str) and _DIGITS_TS_RE.match(value.strip())
    ):
        try:
            num = float(value)
        except (TypeError, ValueError):
            return ''
        if not math.isfinite(num):
            return ''
        sec = num / 1000.0 if abs(num) >= 100_000_000_000 else num
        try:
            return datetime.fromtimestamp(sec, tz=tz).date().isoformat()
        except (OSError, OverflowError, ValueError):
            return ''
    try:
        return _parse_day(value).isoformat()
    except ValueError:
        return ''


def label_of(field: str) -> str:
    """Return Chinese metric label for a SYCM key, or the key verbatim."""
    return SYCM_FIELD_LABELS.get(field, str(field))


def header_for(as_of: str = '', prev_date: str = '') -> list[str]:
    """Column headers for summary tables (today / yesterday values)."""
    return [
        '指标',
        f'{as_of} 值' if as_of else '今日值',
        f'{prev_date} 值' if prev_date else '昨日值',
    ]


def _tail_value(value: Any, back: int = 0) -> Any:
    if isinstance(value, list):
        idx = len(value) - 1 - back
        return value[idx] if 0 <= idx < len(value) else None
    return None if back else value


def parse_sycm_metrics(
    payload: str | Mapping[str, Any], *, tz: timezone = SHANGHAI_TZ
) -> dict[str, Any] | None:
    """Parse SYCM ``content.data.self`` trend JSON into daily & summary metrics.

    Returns ``None`` when the JSON is invalid or lacks numeric ``self`` fields.
    """
    root: Any = payload
    if isinstance(root, str):
        try:
            root = json.loads(root)
        except json.JSONDecodeError:
            return None
    if not isinstance(root, Mapping):
        return None
    if root.get('hasError') or root.get('code', 0) not in (0, '0'):
        return None
    content = root.get('content')
    if isinstance(content, Mapping) and content.get('code', 0) not in (0, '0'):
        return None
    data = (
        content.get('data')
        if isinstance(content, Mapping) and content.get('data') is not None
        else root.get('data')
    )
    if not isinstance(data, Mapping) or not isinstance(
        self_obj := data.get('self'), Mapping
    ):
        return None

    raw_dates = self_obj.get('statDate')
    dates = (
        [date_label(x, tz=tz) for x in raw_dates]
        if isinstance(raw_dates, list)
        else []
    )
    if any(not day for day in dates) or dates != sorted(set(dates)):
        return None
    values: dict[str, int | float] = {}
    yesterday: dict[str, int | float] = {}
    field_count = 0
    for field, raw_val in self_obj.items():
        if field in _IGNORED_SERIES_FIELDS:
            continue
        today = _tail_value(raw_val, 0)
        if not _is_finite_number(today):
            continue
        label = label_of(field)
        values[label] = today
        if _is_finite_number(prev := _tail_value(raw_val, 1)):
            yesterday[label] = prev
        field_count += 1
    if not field_count:
        return None

    series_dates: list[str] = []
    series_columns: dict[str, list[int | float | None]] = {}
    if len(dates) > 1:
        series_dates = list(dates)
        for field, raw_val in self_obj.items():
            if field in _IGNORED_SERIES_FIELDS or not isinstance(raw_val, list):
                continue
            if len(raw_val) != len(dates):
                continue
            nums = [_to_finite_number(v) for v in raw_val]
            if any(n is not None for n in nums):
                series_columns[label_of(field)] = nums

    return {
        'values': values,
        'yesterday': yesterday,
        'dates': dates,
        'series': {'dates': series_dates, 'columns': series_columns},
        'as_of': dates[-1] if dates else '',
        'prev_date': dates[-2] if len(dates) > 1 else '',
    }


def extract_daily_items(parsed: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Convert ``parse_sycm_metrics()`` output into ledger-ready daily items."""
    series = parsed.get('series') or {}
    dates = series.get('dates') or []
    columns = series.get('columns') or {}
    if dates and columns:
        items: list[dict[str, Any]] = []
        for idx, day in enumerate(dates):
            day_values = {
                metric: vals[idx]
                for metric, vals in columns.items()
                if idx < len(vals) and vals[idx] is not None
            }
            if day_values:
                items.append({'bizDate': day, 'values': day_values})
        return items

    items = []
    as_of = str(parsed.get('as_of') or '').strip()
    if as_of and (values := parsed.get('values')):
        items.append({'bizDate': as_of, 'values': dict(values)})
    prev_date = str(parsed.get('prev_date') or '').strip()
    if prev_date and (yesterday := parsed.get('yesterday')):
        items.append({'bizDate': prev_date, 'values': dict(yesterday)})
    return items


def trailing_window(
    as_of: date | str | None = None, days: int = 30
) -> dict[str, Any]:
    """Compute the trailing N complete calendar days ending yesterday."""
    if days <= 0:
        raise ValueError(f'days must be positive, got {days}')
    ref_day = (
        _parse_day(as_of)
        if as_of is not None
        else datetime.now(tz=SHANGHAI_TZ).date()
    )
    return {
        'start': (ref_day - timedelta(days=days)).isoformat(),
        'end': (ref_day - timedelta(days=1)).isoformat(),
        'days': days,
    }


def build_trailing_window_query(
    days: int = 30,
    *,
    start: date | str | None = None,
    end: date | str | None = None,
    as_of: date | str | None = None,
    query_anchor: str = 'end',
    mode: str = 'trailing_window',
) -> dict[str, Any]:
    """Format SYCM trend query parameters using a single-day anchor.

    SYCM ``trend/v3.json`` requires ``dateRange=YYYY-MM-DD%7CYYYY-MM-DD`` with
    the same anchor day on both sides for ``trailing_window`` / ``per_day`` /
    ``snapshot`` schedules; passing a 30-day span triggers ``code: 1003``.
    """
    if (start is None) ^ (end is None):
        raise ValueError('start and end must be provided together')
    if start is not None and end is not None:
        s_day, e_day = _parse_day(start), _parse_day(end)
        if s_day > e_day:
            raise ValueError(
                f'start date {s_day} cannot follow end date {e_day}'
            )
        win_start, win_end = s_day.isoformat(), e_day.isoformat()
        span_days = (e_day - s_day).days + 1
    else:
        win = trailing_window(as_of=as_of, days=days)
        win_start, win_end, span_days = win['start'], win['end'], win['days']

    anchor = str(query_anchor or 'end').strip().lower()
    if anchor not in {'start', 'end'}:
        raise ValueError(f"query_anchor must be 'start' or 'end': {anchor!r}")

    norm_mode = str(mode or 'trailing_window').strip().lower()
    single_day = norm_mode in _SINGLE_DAY_MODES
    anchor_day = win_start if anchor == 'start' else win_end
    q_start = anchor_day if single_day else win_start
    q_end = anchor_day if single_day else win_end
    date_range = f'{q_start}|{q_end}'
    encoded = f'{q_start}%7C{q_end}'
    return {
        'mode': norm_mode,
        'days': span_days,
        'window_start': win_start,
        'window_end': win_end,
        'query_anchor': anchor,
        'single_day': single_day,
        'query_start': q_start,
        'query_end': q_end,
        'date_range': date_range,
        'date_range_encoded': encoded,
        'url': (f'{SYCM_OVERVIEW_TREND_URL}?dateType=day&dateRange={encoded}'),
    }


def _read_json_input(file_arg: str) -> str:
    if file_arg == '-':
        return sys.stdin.read()
    return Path(file_arg).read_text(encoding='utf-8')


def _cmd_parse(args: argparse.Namespace) -> None:
    parsed = parse_sycm_metrics(_read_json_input(args.file))
    if parsed is None:
        raise SystemExit('error: unrecognized SYCM payload (no self metrics)')
    out: Any = extract_daily_items(parsed) if args.daily else parsed
    print(json.dumps(out, indent=2, allow_nan=False))


def _cmd_query(args: argparse.Namespace) -> None:
    result = build_trailing_window_query(
        days=args.days,
        start=args.start,
        end=args.end,
        as_of=args.today,
        query_anchor=args.anchor,
        mode=args.mode,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> None:
    """CLI entrypoint for SYCM metrics parsing and trailing-window queries."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest='cmd', required=True)

    p_parse = sub.add_parser(
        'parse', help='parse SYCM trend/v3.json response JSON'
    )
    p_parse.add_argument('file', help="JSON file path or '-' for stdin")
    p_parse.add_argument(
        '--daily',
        action='store_true',
        help='emit ledger-ready [{bizDate, values}] daily items',
    )
    p_parse.set_defaults(func=_cmd_parse)

    p_query = sub.add_parser(
        'query', help='compute trailing_window single-day anchor query'
    )
    p_query.add_argument('--days', type=int, default=30)
    p_query.add_argument('--start', help='explicit window start YYYY-MM-DD')
    p_query.add_argument('--end', help='explicit window end YYYY-MM-DD')
    p_query.add_argument('--today', help='reference date YYYY-MM-DD')
    p_query.add_argument('--anchor', choices=('end', 'start'), default='end')
    p_query.add_argument('--mode', default='trailing_window')
    p_query.set_defaults(func=_cmd_query)

    args = ap.parse_args(argv)
    args.func(args)


if __name__ == '__main__':
    main()
