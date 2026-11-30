# 数据源与字段映射 — 经营复盘助手

## 模块 → 工具映射（「淘宝天猫商家端」MCP 已验证 ID）

| # | 模块 | 工具 ID | 关键参数 | 覆盖说明 |
| --- | --- | --- | --- | --- |
| 1 | 首页指标（compareRange 一次取本期+对比期） | `openAtpSycmShopOverviewQuery` | dateType=compareRange；dateRange=本期,对比期 | 支付/意向/新老买家/履约售后多组指标与变化率 |
| 2 | 店铺绩效汇总 | `openAtpSycmShopPerformanceSummaryQuery` | dateType=day；dateRange=cz（自定义）/7d/30d/1m；startDate/endDate=yyyyMMdd | 访客、订单、销售量、GMV 区间汇总与均值 |
| 3 | 流量看板自定义对比概览/趋势 | `openAtpSycmCustomTrafficDashboardOverviewQuery` / `openAtpSycmCustomTrafficDashboardTrendQuery` | dateRange=当期,对比期 | 不去重、无线端；逐日序列一次取全 |
| 4 | 自定义区间来源概览 | `openAtpSycmCustomTrafficSourceOverviewQuery` | dateType=compareRange | 全店/商品/店铺/直播/内容五组 |
| 5 | 自定义周期来源渠道树 | `openAtpSycmCustomTrafficChannelTreeQuery` | `dateType=compareRange`；`pageType=item`；`flowBizType=classic`；`orderBy=uv`；`order=desc` | 递归子渠道+变化率；禁止 `pageType=all`、`flowBizType=all/qzt` |
| 6 | 全量商品排行（当期+对比期） | `openAtpSycmCustomDistinctItemRankingQuery` | `dateType=compareRange`；`orderBy=itmUv`；`order=desc`；`pageSize=10` | 商品级当期与对比期指标；禁止 `payAmt/alipayDirAmt/uv` 排序及 `pageSize=50/100` |
| 7 | 推广商品自定义对比 | `openAtpSycmCustomPromotedItemQuery` | dateType=compareRange | 推广消耗/ROI 及对比 |
| 8 | 推广消耗/直接ROI 补充 | `openAtpSycmCustomNonDistinctItemPromotionMetricsQuery` | dateType=compareRange；itemIdList | 商品级补充 |

## 关联键
- 商品贡献排行：`openAtpSycmCustomDistinctItemRankingQuery` 商品ID 为主键，与 #7/#8 按 **商品ID** 关联。
- 渠道贡献：以渠道树节点 path 对齐本期/对比期。

## 日期与周期参数
- 默认"最近 7 天 vs 此前 7 天"；月报为自然月 vs 上一自然月；大促为活动期 vs 日常期（等长）。
- compareRange 两段等长，对比期 end = 本期 start − 1。
- `openAtpSycmShopPerformanceSummaryQuery` 用 8 位整数日期（yyyyMMdd），与网关类 yyyy-MM-dd 格式不同，勿混用。

## 分页与批量
- `openAtpSycmCustomDistinctItemRankingQuery` 商品排行对比固定 `pageSize=10`；只使用当前返回页并明确样本范围，不为取全量试探更大分页值。
- 若改用 `openAtpSycmOfflineItemRankingQuery recent30`，必须传真实 30 天 `dateRange`、`orderBy=itmUv`、`pageSize<=20`；禁止 `dateType=range` 或用 `day` 传多日区间。
- #1/#4/#6 等独立查询优先并入批量网关（≤10/批），批次间串行。

## 空值与口径
- 变化率优先使用接口返回；缺失时用两期值自算（公式见 analysis-rules.md）。
- 真 0 与缺失严格区分：对比期无数据的商品/渠道列入"新增"，本期无数据列入"流失"。
- 金额单位元；退款率类百分比；处理时长单位天。

## 能力缺口近似覆盖与阻断
- **自助分析—公共空间—取数报表**：当前无确认工具；不可得时该模块指标以 `openAtpSycmShopOverviewQuery`+`openAtpSycmShopPerformanceSummaryQuery` 近似覆盖并标注，不阻断复盘。
- **售后维权概况**：以 `openAtpSycmShopOverviewQuery` 履约售后组近似；缺失字段列入边界。
- 经营动作记录/标题版本记录/商品360/市场竞争字段均未接入，对应结论不做（见能力边界）。

## 调用顺序与预算
默认 7 天复盘顺序：#1 → #5 → #6 → #7 → 输出；售后复用 #1，#2/#4/#8 仅在必要且已确认参数时使用。
预算：默认 4 次、总计不超过 3–8 次；「淘宝天猫商家端」MCP 严格串行。
