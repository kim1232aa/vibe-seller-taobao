#!/usr/bin/env python3
"""流量优化助手核心计算：来源 GMV 影响排行、逐层下钻定位、商品搜索承接识别、恢复优先级。

用法：python3 traffic_attribution.py <input.json> <output.json>
无网络访问；确定性输出；分母为 0/缺失返回 null。
输入：{"shop":{"pay_rate":..,"aov":..},
       "sources":[{"path":"一级/二级/三级","uv":..,"uv_prev":..}],
       "items":[{"item_id":..,"title":..,"search_uv":..,"search_uv_prev":..,"search_cvr":..}],
       "item_search_cvr_median":..,"item_search_uv_median":..}
"""

import json
import sys

CHANGE_SIGNIFICANT = 0.10  # 访客变化率显著阈值
SEARCH_UV_DROP = 0.10  # 搜索引导访客降幅阈值
SEARCH_CVR_LOW = 0.8  # 搜索转化低于中位数×0.8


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


def source_impacts(sources, pay_rate, aov):
    rows = []
    for s in sources:
        uv, uvp = num(s.get('uv')), num(s.get('uv_prev'))
        change_rate = safe_div((uv or 0) - (uvp or 0), uvp) if uvp else None
        impact = None
        if None not in (uv, uvp, pay_rate, aov):
            impact = (uv - uvp) * pay_rate * aov
        rows.append({
            'path': s.get('path'),
            'uv': uv,
            'uv_prev': uvp,
            'uv_change_rate': None
            if change_rate is None
            else round(change_rate, 4),
            'gmv_impact': r2(impact),
            'significant': change_rate is not None
            and abs(change_rate) >= CHANGE_SIGNIFICANT,
        })
    done = [x for x in rows if x['gmv_impact'] is not None]
    missing = [x['path'] for x in rows if x['gmv_impact'] is None]
    done.sort(key=lambda x: (-abs(x['gmv_impact']), x['path'] or ''))
    return done, missing


def drill_level(rows, level):
    """level: 1/2/3，按路径段数筛选。"""
    out = [r for r in rows if r['path'] and len(r['path'].split('/')) == level]
    return sorted(out, key=lambda x: (-abs(x['gmv_impact'] or 0), x['path']))[
        :5
    ]


def search_items(items, uv_med, cvr_med):
    weak, dropped, both = [], [], []
    for it in items:
        suv, suvp = num(it.get('search_uv')), num(it.get('search_uv_prev'))
        scvr = num(it.get('search_cvr'))
        drop = safe_div((suvp or 0) - (suv or 0), suvp) if suvp else None
        row = {
            'item_id': it.get('item_id'),
            'title': it.get('title'),
            'search_uv': suv,
            'search_cvr': scvr,
            'search_uv_drop': None if drop is None else round(drop, 4),
        }
        is_drop = drop is not None and drop > SEARCH_UV_DROP
        is_weak = (
            suv is not None
            and uv_med is not None
            and suv >= uv_med
            and scvr is not None
            and cvr_med is not None
            and scvr < cvr_med * SEARCH_CVR_LOW
        )
        if is_drop and is_weak:
            both.append(dict(row, flag='double'))
        elif is_drop:
            dropped.append(dict(row, flag='uv_drop'))
        elif is_weak:
            weak.append(dict(row, flag='weak_cvr'))

    def key(x):
        return (-(x['search_uv'] or 0), str(x['item_id']))

    return (
        sorted(both, key=key),
        sorted(dropped, key=key),
        sorted(weak, key=key),
    )


def main():
    if len(sys.argv) != 3:
        print(
            'usage: traffic_attribution.py <input.json> <output.json>',
            file=sys.stderr,
        )
        sys.exit(2)
    with open(sys.argv[1], encoding='utf-8') as f:
        data = json.load(f)
    shop = data.get('shop', {})
    pay_rate, aov = num(shop.get('pay_rate')), num(shop.get('aov'))
    ranked, missing = source_impacts(data.get('sources', []), pay_rate, aov)
    losses = [s for s in ranked if (s['gmv_impact'] or 0) < 0]
    gains = [s for s in ranked if (s['gmv_impact'] or 0) > 0]
    neg_total = sum(-s['gmv_impact'] for s in losses)
    for s in losses:
        s['loss_share'] = (
            round(-s['gmv_impact'] / neg_total, 4) if neg_total else None
        )
    both, dropped, weak = search_items(
        data.get('items', []),
        num(data.get('item_search_uv_median')),
        num(data.get('item_search_cvr_median')),
    )
    result = {
        'source_ranking': ranked,
        'source_missing_prev': missing,
        'top_loss_sources': losses[:5],
        'top_gain_sources': gains[:5],
        'drill_down_l1': drill_level(ranked, 1),
        'drill_down_l2': drill_level(ranked, 2),
        'drill_down_l3': drill_level(ranked, 3),
        'search_items_double': both,
        'search_items_uv_drop': dropped[:10],
        'search_items_weak_cvr': weak[:10],
        'recovery_priority': [
            {
                'rank': 1,
                'object': losses[0]['path'] if losses else None,
                'evidence': 'loss_share={}'.format(losses[0].get('loss_share'))
                if losses
                else 'no loss source',
                'action': '核查渠道侧坑位/活动/内容发布节奏',
            },
            {
                'rank': 2,
                'object': [i['item_id'] for i in both[:3]],
                'evidence': '搜索访客下降且转化偏弱',
                'action': '优先处理双重问题商品承接',
            },
            {
                'rank': 3,
                'object': [s['path'] for s in gains[:2]],
                'evidence': 'GMV影响为正',
                'action': '评估放大增长来源',
            },
        ],
    }
    with open(sys.argv[2], 'w', encoding='utf-8') as f:
        json.dump(result, f, ensure_ascii=False, indent=2)


if __name__ == '__main__':
    main()
