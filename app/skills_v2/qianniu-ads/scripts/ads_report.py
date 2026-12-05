#!/usr/bin/env python3
"""Parse 万相台 CSV/XLSX exports into lossless, header-keyed TSV.

Use --report-type keyword/region/creative/audience/campaign/scene/coupon/content
for a dimension check. Unmapped columns keep their original header under
source:<header>. Live export headers have not been calibrated for every type.
"""

import argparse
import csv
from pathlib import Path
import re
import sys

try:
    import openpyxl
except ImportError:
    openpyxl = None

FIELD_MAP = [
    ('date', ('日期', '统计日期', '时间')),
    ('campaign_id', ('计划ID',)),
    ('campaign', ('计划名', '计划名称', '计划')),
    ('adgroup_id', ('单元ID',)),
    ('adgroup', ('单元名称', '单元')),
    ('product_id', ('宝贝ID', '商品ID')),
    ('keyword_id', ('关键词ID', '词包ID')),
    ('keyword', ('关键词', '关键词名称', '关键词/词包', '词包', '词包名称')),
    ('region', ('地域', '地域名称', '地区', '省份', '省', '城市')),
    ('creative_id', ('创意ID',)),
    ('creative', ('创意名称', '创意标题', '创意')),
    ('audience_id', ('人群ID',)),
    ('audience', ('人群名称', '人群', '人群包名称')),
    ('scene_id', ('场景ID', '营销场景ID')),
    ('scene', ('场景名称', '场景', '营销场景')),
    ('coupon_id', ('权益ID', '优惠券ID', '券ID')),
    ('coupon', ('权益名称', '权益', '优惠券名称', '优惠券')),
    ('content_id', ('内容ID', '作品ID', '视频ID')),
    ('content', ('内容名称', '内容标题', '作品名称', '视频标题', '内容')),
    ('spend', ('花费', '消耗', '总花费')),
    ('gmv', ('总成交金额', '成交金额')),
    ('net_gmv', ('净成交金额',)),
    ('roi', ('投入产出比', '投产比', 'ROI')),
    ('orders', ('总成交笔数', '成交笔数')),
    ('clicks', ('点击量', '点击数')),
    ('ctr', ('点击率',)),
    ('impressions', ('展现量', '展现数')),
    ('cpc', ('平均点击花费', '点击花费')),
    ('cpm', ('千次展现花费',)),
    ('conversion_rate', ('点击转化率',)),
    ('direct_gmv', ('直接成交金额',)),
    ('indirect_gmv', ('间接成交金额',)),
    ('direct_orders', ('直接成交笔数',)),
    ('indirect_orders', ('间接成交笔数',)),
    ('buyers', ('成交人数',)),
    ('new_buyers', ('成交新客数',)),
    ('new_buyer_share', ('成交新客占比',)),
    ('order_cost', ('总成交成本',)),
    ('orders_per_buyer', ('人均成交笔数',)),
    ('gmv_per_buyer', ('人均成交金额',)),
    ('carts', ('总购物车数',)),
    ('direct_carts', ('直接购物车数',)),
    ('indirect_carts', ('间接购物车数',)),
    ('cart_rate', ('加购率',)),
    ('cart_cost', ('加购成本',)),
    ('favorites', ('总收藏数',)),
    ('item_favorites', ('收藏宝贝数',)),
    ('shop_favorites', ('收藏店铺数',)),
    ('direct_item_favorites', ('直接收藏宝贝数',)),
    ('indirect_item_favorites', ('间接收藏宝贝数',)),
    ('item_favorite_rate', ('宝贝收藏率',)),
    ('item_favorite_cost', ('宝贝收藏成本',)),
    ('shop_favorite_cost', ('店铺收藏成本',)),
    ('favorite_cart_count', ('总收藏加购数',)),
    ('favorite_cart_cost', ('总收藏加购成本',)),
    ('item_favorite_cart_count', ('宝贝收藏加购数',)),
    ('item_favorite_cart_cost', ('宝贝收藏加购成本',)),
    ('presale_gmv', ('总预售成交金额',)),
    ('presale_orders', ('总预售成交笔数',)),
    ('direct_presale_gmv', ('直接预售成交金额',)),
    ('direct_presale_orders', ('直接预售成交笔数',)),
    ('indirect_presale_gmv', ('间接预售成交金额',)),
    ('indirect_presale_orders', ('间接预售成交笔数',)),
    ('roi_with_presale', ('含预售投产比', '投产比（含预售）')),
    ('placed_gmv', ('拍下订单金额',)),
    ('placed_orders', ('拍下订单笔数',)),
    ('member_gmv', ('会员成交金额',)),
    ('member_orders', ('会员成交笔数',)),
    ('member_first_buyers', ('会员首购人数',)),
    ('new_members', ('入会量',)),
    ('member_rate', ('入会率',)),
    ('coupon_claims', ('优惠券领取量',)),
    ('consultations', ('旺旺咨询量',)),
    ('deep_visits', ('深度访问量',)),
    ('avg_pages', ('平均访问页面数',)),
    ('guided_visits', ('引导访问量',)),
    ('guided_visitors', ('引导访问人数',)),
    ('guided_visit_rate', ('引导访问率',)),
    ('guided_prospects', ('引导访问潜客数',)),
    ('guided_prospect_share', ('引导访问潜客占比',)),
    ('avg_position', ('平均展现排名',)),
    ('deposit_orders', ('购物金充值笔数',)),
    ('deposit_amount', ('购物金充值金额',)),
    ('subsidized_products', ('发券补贴商品个数',)),
    ('platform_subsidy', ('平台补贴金额',)),
    ('subsidized_buyers', ('补贴引导成交人数',)),
    ('subsidized_new_buyers', ('补贴引导成交新客数',)),
    ('subsidized_orders', ('补贴引导成交笔数',)),
    ('subsidized_gmv', ('补贴引导成交金额',)),
    ('organic_impressions', ('自然流量曝光量',)),
    ('organic_gmv', ('自然流量转化金额',)),
]
REPORT_TYPES = {
    'auto': (),
    'product': ('product_id',),
    'adgroup': ('adgroup', 'adgroup_id'),
    'keyword': ('keyword', 'keyword_id'),
    'region': ('region',),
    'creative': ('creative', 'creative_id'),
    'audience': ('audience', 'audience_id'),
    'campaign': ('campaign', 'campaign_id'),
    'scene': ('scene', 'scene_id'),
    'coupon': ('coupon', 'coupon_id'),
    'content': ('content', 'content_id'),
}
HEADER_TOKENS = (
    '花费',
    '消耗',
    '成交',
    '计划',
    '宝贝',
    '点击',
    '展现',
    '投产比',
    '关键词',
    '地域',
    '创意',
    '人群',
    '场景',
    '权益',
    '内容',
    '优惠券',
)


def _rows_from_file(path):
    if path.lower().endswith(('.xlsx', '.xlsm')):
        if openpyxl is None:
            raise SystemExit('未安装 openpyxl，XLSX 解析不可用，请导出 CSV')
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            for row in wb[wb.sheetnames[0]].iter_rows(values_only=True):
                yield [('' if c is None else str(c)) for c in row]
        finally:
            wb.close()
        return
    payload = Path(path).read_bytes()
    for enc in ('utf-8-sig', 'gb18030'):
        try:
            text = payload.decode(enc)
        except UnicodeDecodeError:
            continue
        yield from csv.reader(text.splitlines())
        return
    raise SystemExit('error: could not decode CSV as GB18030 or UTF-8')


def _find_header(rows, max_scan=8):
    for i, row in enumerate(rows[:max_scan]):
        if sum(any(tok in cell for tok in HEADER_TOKENS) for cell in row) >= 2:
            return i
    raise SystemExit('error: could not locate the report header row')


def _normalized(header):
    return re.sub(r'\s+', '', header).casefold()


def _col_index(headers):
    out = {}
    claimed = set()
    normalized = [_normalized(header) for header in headers]
    for key, aliases in FIELD_MAP:
        for alias in aliases:
            found = next(
                (
                    i
                    for i, header in enumerate(normalized)
                    if i not in claimed and header == _normalized(alias)
                ),
                None,
            )
            if found is not None:
                out[key] = found
                claimed.add(found)
                break
    for index, header in enumerate(headers):
        if index not in claimed:
            name = f'source:{header or "column"}'
            if name in out:
                name += f':{index + 1}'
            out[name] = index
    return out


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8')
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('file')
    ap.add_argument('--raw', action='store_true', help='dump headers + sample')
    ap.add_argument('--report-type', choices=REPORT_TYPES, default='auto')
    args = ap.parse_args()
    rows = list(_rows_from_file(args.file))
    if not rows:
        raise SystemExit('error: empty report')
    hi = _find_header(rows)
    headers = [cell.strip() for cell in rows[hi]]
    if args.raw:
        print('header row', hi, ':', ' | '.join(h for h in headers if h))
        for row in rows[hi + 1 : hi + 4]:
            print('  ', ' | '.join(row))
        return
    idx = _col_index(headers)
    required = REPORT_TYPES[args.report_type]
    if required and not any(key in idx for key in required):
        raise SystemExit(
            f'error: {args.report_type} dimension missing; use --raw'
        )
    known = {key for key, _ in FIELD_MAP}
    if not known.intersection(idx):
        raise SystemExit('error: no known columns found; use --raw')
    keys = list(idx)
    writer = csv.writer(sys.stdout, delimiter='\t', lineterminator='\n')
    writer.writerow(keys)
    count = 0
    for row in rows[hi + 1 :]:
        if not any(cell.strip() for cell in row):
            continue
        if len(row) > len(headers) and any(row[len(headers) :]):
            raise SystemExit('error: row contains more fields than header')
        writer.writerow([
            row[idx[k]].strip() if idx[k] < len(row) else '' for k in keys
        ])
        count += 1
    print(
        f'# {count} rows, report_type={args.report_type}, '
        f'columns: {", ".join(keys)}',
        file=sys.stderr,
    )


if __name__ == '__main__':
    main()
