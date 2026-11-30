#!/usr/bin/env python3
"""店铺经营分析助手核心计算：GMV 三因子拆解、流量来源贡献排行、商品四层分层、推广异常识别、P0/P1/P2 行动生成。

用法：python3 operations_analysis.py <input.json> <output.json>
输入/输出均为 JSON；无网络访问；相同输入产生相同输出；分母为 0 或缺失时结果为 null。
输入结构见 references/analysis-rules.md 与下方 load 校验。
"""

import json
import sys

REFUND_RISK_RATIO = 0.15  # 退款金额/支付金额 超过即风险
ROI_ANOMALY_FACTOR = 0.7  # ROI 低于均值×0.7 即低效
CTR_ANOMALY_FACTOR = 0.8  # CTR 低于均值×0.8 即素材异常
CART_PAY_FACTOR = 0.8  # 加购支付比低于均值×0.8 即高加购低支付


def num(v):
    """字符串数字/None 统一转 float，非法值返回 None。"""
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


def decompose_gmv(cur, base):
    """GMV = UV × 支付转化率 × 客单价；交互项按主效应绝对值比例分摊。"""
    u0, r0, p0 = num(base['uv']), num(base['pay_rate']), num(base['aov'])
    u1, r1, p1 = num(cur['uv']), num(cur['pay_rate']), num(cur['aov'])
    if None in (u0, r0, p0, u1, r1, p1):
        return {'error': 'missing gmv factor'}
    g0, g1 = u0 * r0 * p0, u1 * r1 * p1
    main = {
        'uv': (u1 - u0) * r0 * p0,
        'pay_rate': u0 * (r1 - r0) * p0,
        'aov': u0 * r0 * (p1 - p0),
    }
    inter = (g1 - g0) - sum(main.values())
    total_abs = sum(abs(v) for v in main.values())
    if total_abs > 0:
        for k in main:
            main[k] += inter * abs(main[k]) / total_abs
        inter_left = 0.0
    else:
        inter_left = inter
    return {
        'gmv_base': r2(g0),
        'gmv_current': r2(g1),
        'delta': r2(g1 - g0),
        'contribution': {k: r2(v) for k, v in main.items()},
        'interaction_unallocated': r2(inter_left),
    }


def rank_sources(sources, pay_rate, aov):
    """来源影响 = Δ访客 × 本期全店转化率 × 本期客单价。"""
    rows = []
    for s in sources:
        uv, uvp = num(s.get('uv')), num(s.get('uv_prev'))
        impact = None
        if None not in (uv, uvp, pay_rate, aov):
            impact = (uv - uvp) * pay_rate * aov
        rows.append({
            'name': s.get('name'),
            'uv': uv,
            'uv_prev': uvp,
            'uv_delta': None if None in (uv, uvp) else r2(uv - uvp),
            'gmv_impact': r2(impact),
        })
    ranked = [x for x in rows if x['gmv_impact'] is not None]
    ranked.sort(key=lambda x: (-abs(x['gmv_impact']), x['name'] or ''))
    return ranked, [x for x in rows if x['gmv_impact'] is None]


def layer_items(items, shop_avg):
    """四层分层：风险 > 放大 > 优化 > 观察。"""
    layers = {'risk': [], 'amplify': [], 'optimize': [], 'observe': []}
    avg_cvr = num(shop_avg.get('cvr'))
    avg_cart_pay = num(shop_avg.get('cart_pay_ratio'))
    for it in items:
        pay, payp = num(it.get('pay_amt')), num(it.get('pay_amt_prev'))
        cvr, cart = num(it.get('cvr')), num(it.get('cart'))
        refund = num(it.get('refund_amt'))
        buyers = num(it.get('pay_buyers'))
        refund_ratio = safe_div(refund, pay)
        cart_pay = safe_div(buyers, cart)
        row = {
            'item_id': it.get('item_id'),
            'title': it.get('title'),
            'pay_amt': r2(pay),
            'pay_delta': None if None in (pay, payp) else r2(pay - payp),
            'refund_ratio': None
            if refund_ratio is None
            else round(refund_ratio, 4),
            'layer_reason': '',
        }
        pay_up = pay is not None and payp is not None and pay > payp
        pay_down = pay is not None and payp is not None and pay < payp
        high_cart_low_pay = (
            cart is not None
            and cart >= 10
            and cart_pay is not None
            and avg_cart_pay is not None
            and cart_pay < avg_cart_pay * CART_PAY_FACTOR
        )
        if refund_ratio is not None and refund_ratio > REFUND_RISK_RATIO:
            row['layer_reason'] = f'refund_ratio>{REFUND_RISK_RATIO:.0%}'
            layers['risk'].append(row)
        elif (
            pay_up
            and avg_cvr is not None
            and cvr is not None
            and cvr >= avg_cvr
        ):
            row['layer_reason'] = 'pay_up_and_cvr>=shop_avg'
            layers['amplify'].append(row)
        elif pay_down or high_cart_low_pay:
            row['layer_reason'] = (
                'pay_down' if pay_down else 'high_cart_low_pay'
            )
            layers['optimize'].append(row)
        else:
            row['layer_reason'] = 'no_rule_hit'
            layers['observe'].append(row)
    for key in layers:
        layers[key].sort(
            key=lambda x: (-(x['pay_delta'] or 0), str(x['item_id']))
        )
    return layers


def ad_anomalies(items, shop_avg):
    avg_roi, avg_ctr = num(shop_avg.get('ad_roi')), num(shop_avg.get('ad_ctr'))
    out = []
    for it in items:
        cost, roi, ctr = (
            num(it.get('ad_cost')),
            num(it.get('ad_roi')),
            num(it.get('ad_ctr')),
        )
        if not cost:
            continue
        reasons = []
        if (
            avg_roi is not None
            and roi is not None
            and roi < avg_roi * ROI_ANOMALY_FACTOR
        ):
            reasons.append('low_roi')
        if (
            avg_ctr is not None
            and ctr is not None
            and ctr < avg_ctr * CTR_ANOMALY_FACTOR
        ):
            reasons.append('low_ctr')
        if reasons:
            out.append({
                'item_id': it.get('item_id'),
                'ad_cost': r2(cost),
                'ad_roi': roi,
                'ad_ctr': ctr,
                'reasons': reasons,
            })
    out.sort(key=lambda x: (-(x['ad_cost'] or 0), str(x['item_id'])))
    return out


def build_actions(sources_ranked, layers, ad_bad):
    loss = [s for s in sources_ranked if (s['gmv_impact'] or 0) < 0]
    gain = [s for s in sources_ranked if (s['gmv_impact'] or 0) > 0]
    p0 = [
        {
            'object': s['name'],
            'action': '核查负贡献来源',
            'evidence': 'gmv_impact={}'.format(s['gmv_impact']),
        }
        for s in loss[:3]
    ]
    p0 += [
        {
            'object': r['item_id'],
            'action': '退款风险处理',
            'evidence': 'refund_ratio={}'.format(r['refund_ratio']),
        }
        for r in layers['risk'][:3]
    ]
    p1 = [
        {
            'object': r['item_id'],
            'action': '承接核查(搜索/详情/价格权益)',
            'evidence': r['layer_reason'],
        }
        for r in layers['optimize'][:3]
    ]
    p1 += [
        {
            'object': a['item_id'],
            'action': '推广低效处理(降投/换素材)',
            'evidence': ','.join(a['reasons']),
        }
        for a in ad_bad[:3]
    ]
    p2 = [
        {
            'object': r['item_id'],
            'action': '资源倾斜放大',
            'evidence': r['layer_reason'],
        }
        for r in layers['amplify'][:3]
    ]
    return {
        'top_loss_source': loss[0]['name'] if loss else None,
        'top_gain_source': gain[0]['name'] if gain else None,
        'P0': p0,
        'P1': p1,
        'P2': p2,
    }


def main():
    if len(sys.argv) != 3:
        print(
            'usage: operations_analysis.py <input.json> <output.json>',
            file=sys.stderr,
        )
        sys.exit(2)
    with open(sys.argv[1], encoding='utf-8') as f:
        data = json.load(f)
    try:
        gmv = decompose_gmv(data['current'], data['baseline'])
        pay_rate = num(data['current'].get('pay_rate'))
        aov = num(data['current'].get('aov'))
        ranked, skipped = rank_sources(data.get('sources', []), pay_rate, aov)
        layers = layer_items(data.get('items', []), data.get('shop_avg', {}))
        ad_bad = ad_anomalies(data.get('items', []), data.get('shop_avg', {}))
        result = {
            'gmv_decomposition': gmv,
            'source_ranking': ranked,
            'source_skipped_missing': len(skipped),
            'item_layers': layers,
            'ad_anomalies': ad_bad,
            'actions': build_actions(ranked, layers, ad_bad),
        }
    except KeyError as e:
        print(f'input missing key: {e}', file=sys.stderr)
        sys.exit(1)
    with open(sys.argv[2], 'w', encoding='utf-8') as f:
        json.dump(result, f, ensure_ascii=False, indent=2)


if __name__ == '__main__':
    main()
