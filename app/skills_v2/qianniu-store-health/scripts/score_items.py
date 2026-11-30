#!/usr/bin/env python3
"""商品健康度打分：五维百分位打分 + 六层分层 + 四类行动清单。

用法:
    python3 score_items.py items.json -o scored.json
    cat items.json | python3 score_items.py - > scored.json

输入 items.json: 商品对象数组。字段名支持中文指标名或英文编码（内置别名映射），
数值字段若为 {"value": x} 对象则自动取 value。

输出: {"meta": {...}, "summary": {...}, "items": [...]}
每个 item 附: score_scale/eff/growth/refund/stock（0-100）、total、tier、action、tags。
"""

import argparse
import json
import sys

# 字段别名映射（英文编码 <- 可能的键名）
KEYMAP = {
    'itemId': ['itemId', '商品ID', '商品Id', 'item_id'],
    'itemName': ['itemName', '商品名称', 'title', 'itemTitle'],
    'itemStatus': ['itemStatus', '商品状态', 'status'],
    'itemTag': ['itemTag', '商品标签', 'tag'],
    'uv': ['uv', '商品访客数', '访客数', 'itmUv'],
    'payAmt': ['payAmt', '支付金额', 'alipayAmt'],
    'payRate': ['payRate', '商品支付转化率', '支付转化率'],
    'favorCnt': ['favorCnt', '商品收藏人数', '收藏人数'],
    'cartByrCnt': ['cartByrCnt', '商品加购人数', '加购人数'],
    'cartItmCnt': ['cartItmCnt', '商品加购件数', '加购件数'],
    'orderBuyrCnt': ['orderBuyrCnt', '下单买家数'],
    'orderItmCnt': ['orderItmCnt', '下单件数'],
    'orderAmt': ['orderAmt', '下单金额'],
    'orderRate': ['orderRate', '下单转化率'],
    'payByrCnt': ['payByrCnt', '支付买家数'],
    'payItmCnt': ['payItmCnt', '支付件数'],
    'payNewByrCnt': ['payNewByrCnt', '支付新买家数'],
    'payOldByrCnt': ['payOldByrCnt', '支付老买家数'],
    'oldByrPayAmt': ['oldByrPayAmt', '老买家支付金额'],
    'uvValue': ['uvValue', '访客平均价值'],
    'refundAmt': ['refundAmt', '成功退款金额', 'refundSucAmt'],
    'competeScore': ['competeScore', '竞争力评分'],
    'yearPayAmt': ['yearPayAmt', '年累计支付金额'],
    'monthPayAmt': ['monthPayAmt', '月累计支付金额'],
    'monthPayItmCnt': ['monthPayItmCnt', '月累计支付件数'],
    'fCharge': ['fCharge', '推广消耗'],
    'pDROI': ['pDROI', '推广直接ROI', '推广直接 roi'],
    'tRoi': ['tRoi', '总ROI', 'roi'],
    'payCrc': [
        'payCrc',
        'payAmtCrc',
        '支付金额环比',
    ],  # 增长维度回退信号：payAmt 的 cycleCrc
}


def pick(item, key):
    for alias in KEYMAP[key]:
        if alias in item:
            v = item[alias]
            if isinstance(v, dict):
                for k in ('value', 'val', 'num'):
                    if k in v:
                        v = v[k]
                        break
                else:
                    return None
            return v
    return None


def num(item, key, default=0.0):
    v = pick(item, key)
    try:
        return float(v) if v is not None else default
    except (TypeError, ValueError):
        return default


def txt(item, key):
    v = pick(item, key)
    return '' if v is None else str(v)


def percentile_table(values):
    """返回每个值的池内百分位 0-100（并列取平均名次）。"""
    n = len(values)
    if n == 0:
        return []
    order = sorted(range(n), key=lambda i: values[i])
    ranks = [0.0] * n
    i = 0
    while i < n:
        j = i
        while j + 1 < n and values[order[j + 1]] == values[order[i]]:
            j += 1
        avg_rank = (i + j) / 2 + 1  # 1-based
        pct = (avg_rank - 1) / max(n - 1, 1) * 100
        for k in range(i, j + 1):
            ranks[order[k]] = pct
        i = j + 1
    return ranks


def blend(weights):
    """weights: {分值表: 权重}，返回加权合成 0-100。"""
    total_w = sum(w for _, w in weights)
    if total_w <= 0:
        return [0.0] * len(next(iter(weights))[0]) if weights else []
    return [
        sum(tbl[i] * w for tbl, w in weights) / total_w
        for i in range(len(next(iter(weights))[0]))
    ]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument(
        'input', nargs='?', help='输入 JSON 文件（商品数组），缺省读 stdin'
    )
    ap.add_argument('-o', '--output', help='输出 JSON 文件，缺省写 stdout')
    ap.add_argument(
        '--meta', help='可选：附加上下文 meta JSON 文件（周期、店铺等）'
    )
    args = ap.parse_args()

    if args.input:
        with open(args.input, encoding='utf-8') as f:
            data = json.load(f)
    else:
        data = json.load(sys.stdin)
    items = (
        data
        if isinstance(data, list)
        else data.get('items', data.get('data', []))
    )
    meta = {}
    if args.meta:
        with open(args.meta, encoding='utf-8') as f:
            meta = json.load(f)
    n = len(items)
    if n == 0:
        empty = json.dumps(
            {'meta': meta, 'summary': {'count': 0}, 'items': []},
            ensure_ascii=False,
            indent=2,
        )
        if args.output:
            with open(args.output, 'w', encoding='utf-8') as f:
                f.write(empty + '\n')
            print(f'OK: scored 0 items -> {args.output}')
        else:
            print(empty)
        return

    # 基础数值
    uv = [num(it, 'uv') for it in items]
    pay_amt = [num(it, 'payAmt') for it in items]
    pay_itm = [num(it, 'payItmCnt') for it in items]
    pay_rate = [num(it, 'payRate') for it in items]
    uv_value = [num(it, 'uvValue') for it in items]
    pdroi = [num(it, 'pDROI') for it in items]
    compete = [num(it, 'competeScore') for it in items]
    compete_present = any(pick(it, 'competeScore') is not None for it in items)
    refund_amt = [num(it, 'refundAmt') for it in items]
    year_amt = [num(it, 'yearPayAmt') for it in items]
    month_amt = [num(it, 'monthPayAmt') for it in items]
    cart_byr = [num(it, 'cartByrCnt') for it in items]
    favor_cnt = [num(it, 'favorCnt') for it in items]
    charge = [num(it, 'fCharge') for it in items]
    pay_crc = [num(it, 'payCrc') for it in items]
    crc_present = any(pick(it, 'payCrc') is not None for it in items)

    # 派生指标
    refund_rate = [
        refund_amt[i] / pay_amt[i] if pay_amt[i] > 0 else 0.0 for i in range(n)
    ]
    uv_pct = percentile_table(uv)
    pay_amt_pct = percentile_table(pay_amt)
    charge_pct = percentile_table(charge)
    # 增长: 优先 月累计/(年累计/12)；月/年累计均缺失或为0时回退为 payCrc 环比信号（1+crc）
    growth_ratio = []
    for i in range(n):
        baseline = year_amt[i] / 12.0
        if baseline > 0:
            growth_ratio.append(month_amt[i] / baseline)
        elif month_amt[i] > 0:
            growth_ratio.append(2.0)
        elif crc_present:
            growth_ratio.append(1.0 + pay_crc[i])  # crc>0 上升、<0 下降
        else:
            growth_ratio.append(1.0 if pay_amt[i] > 0 else 0.0)
    growth_mode = (
        'month/year'
        if any(year_amt) or any(month_amt)
        else ('payCrc' if crc_present else 'none')
    )
    growth_pct = percentile_table(growth_ratio)
    # 库存/活跃: (加购人数+收藏人数)/访客数，作为周转与需求信号
    activity = [
        (cart_byr[i] + favor_cnt[i]) / uv[i] * 100 if uv[i] > 0 else 0.0
        for i in range(n)
    ]
    activity_pct = percentile_table(activity)
    cart_rate = [
        cart_byr[i] / uv[i] * 100 if uv[i] > 0 else 0.0 for i in range(n)
    ]

    # 五维得分
    scale = blend([
        (percentile_table(pay_amt), 60),
        (uv_pct, 30),
        (percentile_table(pay_itm), 10),
    ])
    # 效率: 竞争力评分缺失时其 10% 权重按比例重分配给其余指标
    eff_weights = [
        (percentile_table(pay_rate), 40),
        (percentile_table(uv_value), 30),
        (percentile_table(pdroi), 20),
    ]
    if compete_present:
        eff_weights.append((percentile_table(compete), 10))
    eff = blend(eff_weights)
    refund_score = blend([
        (percentile_table([-r for r in refund_rate]), 100)
    ])  # 退款率越低分越高
    stock_score = activity_pct
    total = [
        scale[i] * 0.30
        + eff[i] * 0.30
        + growth_pct[i] * 0.15
        + refund_score[i] * 0.15
        + stock_score[i] * 0.10
        for i in range(n)
    ]

    out_items = []
    tier_count = {}
    action_count = {}
    for i, it in enumerate(items):
        refund_rate_i = refund_rate[i]
        scale_i, eff_i, growth_i = scale[i], eff[i], growth_pct[i]
        tags = []
        # 标签
        if pdroi[i] >= 3:
            tags.append('高ROI')
        if charge_pct[i] >= 60 and pdroi[i] < 1 and charge[i] > 0:
            tags.append('烧钱无转化')
        if refund_rate_i >= 0.15:
            tags.append('退款高危')
        elif refund_rate_i >= 0.10:
            tags.append('退款风险')
        if growth_i >= 75:
            tags.append('上升期')
        elif growth_i <= 25:
            tags.append('衰退')
        if uv_pct[i] < 30 and cart_rate[i] < 2:
            tags.append('零动销风险')
        status = txt(it, 'itemStatus')
        status_bad = bool(status) and any(
            k in status for k in ('下架', '失效', '不合格', '冻结')
        )
        if status_bad:
            tags.append('状态异常')

        # 分层（优先级判定）
        if status_bad:
            tier = '滞销款'
        elif refund_rate_i >= 0.15 or (
            refund_rate_i >= 0.10 and pay_amt_pct[i] >= 50
        ):
            tier = '风险款'
        elif scale_i >= 75 and eff_i >= 60:
            tier = '爆款'
        elif eff_i >= 70 and scale_i < 75 and growth_i >= 60:
            tier = '潜力款'
        elif uv_pct[i] >= 70 and eff_i < 60:
            tier = '引流款'
        elif eff_i >= 50:
            tier = '利润款'
        else:
            tier = '滞销款'

        # 行动清单
        if status_bad:
            action = '降低资源'
        elif tier in ('爆款', '潜力款'):
            action = '加资源'
        elif tier in ('利润款', '引流款'):
            action = '保持'
        elif tier == '风险款':
            action = '观察'  # 首轮先整改观察
        elif 45 <= eff_i < 50 and growth_i >= 50:
            action = '观察'
        elif growth_i >= 40 or uv_pct[i] >= 40:
            action = '观察'
        else:
            action = '降低资源'

        review = {
            '加资源': '3-7天',
            '保持': '14天',
            '观察': '14天',
            '降低资源': '14天，无改善则下架候选',
        }[action]

        tier_count[tier] = tier_count.get(tier, 0) + 1
        action_count[action] = action_count.get(action, 0) + 1

        out_items.append({
            'itemId': txt(it, 'itemId'),
            'itemName': txt(it, 'itemName'),
            'itemStatus': status,
            'itemTag': txt(it, 'itemTag'),
            'uv': uv[i],
            'payAmt': pay_amt[i],
            'payRate': pay_rate[i],
            'payByrCnt': num(it, 'payByrCnt'),
            'payItmCnt': pay_itm[i],
            'cartByrCnt': cart_byr[i],
            'favorCnt': favor_cnt[i],
            'uvValue': uv_value[i],
            'refundAmt': refund_amt[i],
            'refundRate': round(refund_rate_i, 4),
            'monthPayAmt': month_amt[i],
            'yearPayAmt': year_amt[i],
            'fCharge': charge[i],
            'pDROI': pdroi[i],
            'score': {
                'scale': round(scale_i, 1),
                'efficiency': round(eff_i, 1),
                'growth': round(growth_i, 1),
                'refund': round(refund_score[i], 1),
                'stock': round(stock_score[i], 1),
            },
            'total': round(total[i], 1),
            'tier': tier,
            'action': action,
            'reviewCycle': review,
            'tags': tags,
        })

    out_items.sort(key=lambda x: -x['total'])
    result = {
        'meta': {
            'dimensionWeights': {
                'scale': 0.30,
                'efficiency': 0.30,
                'growth': 0.15,
                'refund': 0.15,
                'stock': 0.10,
            },
            'growthMode': growth_mode,
            'competeScoreSource': 'sycm'
            if compete_present
            else '接口未返回，效率维度权重已重分配',
            **meta,
        },
        'summary': {'count': n, 'tiers': tier_count, 'actions': action_count},
        'items': out_items,
    }
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output:
        with open(args.output, 'w', encoding='utf-8') as f:
            f.write(text)
        print(f'OK: scored {n} items -> {args.output}', file=sys.stderr)
    else:
        print(text)


if __name__ == '__main__':
    main()
