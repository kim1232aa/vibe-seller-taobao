#!/usr/bin/env python3
"""经营复盘助手核心计算：两期对比、渠道/商品贡献分层、下周期四类任务清单生成。

用法：python3 periodic_review.py <input.json> <output.json>
无网络访问；确定性输出；分母为 0/缺失返回 null。
输入：{"current":{...},"previous":{...},
       "channels":[{"name":..,"pay_amt":..,"pay_amt_prev":..,"uv":..,"uv_prev":..}],
       "items":[{"item_id":..,"title":..,"pay_amt":..,"pay_amt_prev":..,"refund_amt":..,
                 "ad_cost":..,"ad_roi":..,"ad_roi_prev":..}],
       "shop_ad_roi_avg":..}
"""

import json
import sys

SIGNIFICANT = 0.05  # 变化率显著性阈值
REFUND_RISK = 0.15  # 退款风险比
ROI_REDUCE = 0.5  # ROI 低于均值×0.5 进入降低资源候选
TOP_N = 10


def num(v):
    if v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def safe_div(a, b):
    a, b = num(a), num(b)
    if a is None or b is None or b == 0:
        return None
    return a / b


def r2(v):
    return None if v is None else round(v, 2)


def layer(entries, cur_key, prev_key, name_key):
    """通用分层：增长/损失/新增/流失/平稳。"""
    rows = []
    for e in entries:
        cur, prev = num(e.get(cur_key)), num(e.get(prev_key))
        if cur is None and prev is None:
            continue
        delta = None if None in (cur, prev) else cur - prev
        rate = safe_div(delta, prev) if delta is not None and prev else None
        if prev is None:
            layer_name = 'new'
        elif cur is None:
            layer_name = 'lost'
        elif (
            delta is not None
            and delta > 0
            and (rate is None or abs(rate) >= SIGNIFICANT)
        ):
            layer_name = 'growth'
        elif (
            delta is not None
            and delta < 0
            and (rate is None or abs(rate) >= SIGNIFICANT)
        ):
            layer_name = 'loss'
        else:
            layer_name = 'flat'
        rows.append({
            'name': e.get(name_key),
            'current': r2(cur),
            'previous': r2(prev),
            'delta': r2(delta),
            'change_rate': None if rate is None else round(rate, 4),
            'layer': layer_name,
            'ad_cost': e.get('ad_cost'),
            'ad_roi': e.get('ad_roi'),
            'refund_amt': e.get('refund_amt'),
        })
    rows.sort(
        key=lambda x: (
            -(abs(x['delta']) if x['delta'] is not None else 0),
            str(x['name']),
        )
    )
    return rows


def build_tasks(channel_rows, item_rows, ad_roi_avg):
    growth_ch = [c for c in channel_rows if c['layer'] == 'growth'][:TOP_N]
    loss_ch = [c for c in channel_rows if c['layer'] == 'loss'][:TOP_N]
    loss_it = [i for i in item_rows if i['layer'] == 'loss'][:TOP_N]
    refund_risk = []
    roi_reduce = []
    for i in item_rows:
        refund_ratio = safe_div(
            num(i.get('refund_amt')),
            num(i.get('current'))
            if i.get('current') is not None
            else num(i.get('pay_amt')),
        )
        roi = num(i.get('ad_roi'))
        if (
            refund_ratio is not None
            and refund_ratio > REFUND_RISK
            and i['layer'] != 'lost'
        ):
            refund_risk.append({
                'name': i['name'],
                'refund_ratio': round(refund_ratio, 4),
            })
        if (
            num(i.get('ad_cost'))
            and roi is not None
            and ad_roi_avg is not None
            and roi < ad_roi_avg * ROI_REDUCE
            and i['layer'] == 'loss'
        ):
            roi_reduce.append({'name': i['name'], 'ad_roi': roi})
    return {
        'continue': [
            {'object': c['name'], 'evidence': 'delta={}'.format(c['delta'])}
            for c in growth_ch
        ],
        'optimize': (
            [
                {
                    'object': c['name'],
                    'evidence': 'loss delta={}'.format(c['delta']),
                }
                for c in loss_ch
            ]
            + [
                {
                    'object': i['name'],
                    'evidence': 'loss delta={}'.format(i['delta']),
                }
                for i in loss_it
            ]
            + [
                {
                    'object': r['name'],
                    'evidence': 'refund_ratio={}'.format(r['refund_ratio']),
                }
                for r in refund_risk
            ]
        ),
        'observe': [
            {'object': i['name'], 'evidence': 'flat'}
            for i in item_rows
            if i['layer'] == 'flat'
        ][:TOP_N],
        'reduce': [
            {
                'object': r['name'],
                'evidence': 'roi {}<avg*{}'.format(r['ad_roi'], ROI_REDUCE),
            }
            for r in roi_reduce
        ],
    }


def main():
    if len(sys.argv) != 3:
        print(
            'usage: periodic_review.py <input.json> <output.json>',
            file=sys.stderr,
        )
        sys.exit(2)
    with open(sys.argv[1], encoding='utf-8') as f:
        data = json.load(f)
    cur, prev = data.get('current', {}), data.get('previous', {})
    channel_rows = layer(
        data.get('channels', []), 'pay_amt', 'pay_amt_prev', 'name'
    )
    item_rows = layer(
        data.get('items', []), 'pay_amt', 'pay_amt_prev', 'item_id'
    )
    pay_cur, pay_prev = num(cur.get('pay_amt')), num(prev.get('pay_amt'))
    buyers_cur = num(cur.get('pay_buyers'))
    new_ratio = safe_div(num(cur.get('new_buyers')), buyers_cur)
    summary = {
        'pay_amt_current': r2(pay_cur),
        'pay_amt_previous': r2(pay_prev),
        'pay_delta': None
        if None in (pay_cur, pay_prev)
        else r2(pay_cur - pay_prev),
        'buyer_struct_current_new_ratio': None
        if new_ratio is None
        else round(new_ratio, 4),
        'top_growth_channel': next(
            (c['name'] for c in channel_rows if c['layer'] == 'growth'), None
        ),
        'top_loss_channel': next(
            (c['name'] for c in channel_rows if c['layer'] == 'loss'), None
        ),
    }
    result = {
        'summary': summary,
        'channel_layers': {
            'growth': [c for c in channel_rows if c['layer'] == 'growth'][
                :TOP_N
            ],
            'loss': [c for c in channel_rows if c['layer'] == 'loss'][:TOP_N],
            'new': [c for c in channel_rows if c['layer'] == 'new'],
            'lost': [c for c in channel_rows if c['layer'] == 'lost'],
        },
        'item_layers': {
            'growth': [i for i in item_rows if i['layer'] == 'growth'][:TOP_N],
            'loss': [i for i in item_rows if i['layer'] == 'loss'][:TOP_N],
            'new': [i for i in item_rows if i['layer'] == 'new'],
            'lost': [i for i in item_rows if i['layer'] == 'lost'],
            'flat_count': sum(1 for i in item_rows if i['layer'] == 'flat'),
        },
        'next_period_tasks': build_tasks(
            channel_rows, item_rows, num(data.get('shop_ad_roi_avg'))
        ),
    }
    with open(sys.argv[2], 'w', encoding='utf-8') as f:
        json.dump(result, f, ensure_ascii=False, indent=2)


if __name__ == '__main__':
    main()
