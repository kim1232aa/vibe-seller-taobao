# 数据源与字段映射 — 店铺经营分析助手

## 模块 → 工具映射（「淘宝天猫商家端」MCP 已验证 ID）

| # | 模块 | 工具 ID | 关键参数 | 返回粒度 |
| --- | --- | --- | --- | --- |
| 1 | 首页指标（支付/意向/履约售后三组） | `openAtpSycmShopOverviewQuery` | dateType=day（单日，起止相同）/ week / month / compareRange（本期|对比期） | 周期聚合，含环比/同比 |
| 2 | 实时总览（5 指标及端分布） | `openAtpSycmRealtimeTrafficTradeOverviewQuery` | 无业务参数 | 实时 |
| 3 | 昨日全天流量（访客/浏览量） | `openAtpSycmYesterdayTrafficOverviewQuery` | 无业务参数 | 昨日聚合 |
| 4 | 昨日全天交易（支付金额/子订单/买家） | `openAtpSycmYesterdayTradeOverviewQuery` | 无业务参数 | 昨日聚合 |
| 5 | 流量看板主指标概览 | `openAtpSycmTrafficDashboardOverviewQuery` | dateType=day/week/month/recent7/recent30；device=0/1/2 | 周期聚合+环比 |
| 6 | 流量看板主指标趋势 | `openAtpSycmTrafficDashboardTrendQuery` | 同上 | 逐日序列（一次取全） |
| 7 | 流量来源构成日概览 | `openAtpSycmOfflineTrafficSourceOverviewQuery` | dateType=day；dateRange=单日 | 全店/商品/店铺/直播/内容五组 |
| 8 | 自定义区间来源概览 | `openAtpSycmCustomTrafficSourceOverviewQuery` | dateType=compareRange；dateRange=本期,对比期 | 五组+变化 |
| 9 | 离线来源渠道树 | `openAtpSycmOfflinePlatformTrafficChannelTreeQuery` | pageType、order/orderBy、dateType=day | 递归子渠道 |
| 10 | 自定义周期渠道树 | `openAtpSycmCustomTrafficChannelTreeQuery` | `dateType=compareRange`；`pageType=item`；`flowBizType=classic`；`orderBy=uv`；`order=desc` | 递归子渠道+变化率；禁止 `pageType=all`、`flowBizType=all/qzt` |
| 11 | 全量商品排行 | `openAtpSycmOfflineItemRankingQuery` | 单日：`dateType=day` 且起止同日；30 天：`dateType=recent30` 且真实 30 天窗口；`orderBy=payAmt/itmUv/sucRefundAmt`；`pageSize<=20` | 排行明细；禁止 `dateType=range` 或 `day` 多日范围 |
| 12 | 商品排行自定义对比 | `openAtpSycmCustomDistinctItemRankingQuery` | `dateType=compareRange`；`orderBy=itmUv`；`order=desc`；`pageSize=10` | 当期+对比期商品指标；禁止 `payAmt/alipayDirAmt/uv` 排序及 `pageSize=50/100` |
| 13 | 推广商品排行 | `openAtpSycmPromotedItemQuery` | 跨周/多日区间用 `dateType=recent7`（或对应周期），`dateType=day` 仅限同一自然日否则返回空；indexCode=fCharge,alipayDirAmt,pDROI,fImpression,click | 排行明细 |
| 14 | 推广商品自定义对比 | `openAtpSycmCustomPromotedItemQuery` | dateType=compareRange | 同上+对比 |
| 15 | 推广消耗/直接ROI 补充 | `openAtpSycmOfflineItemPromotionRankingMetricsQuery` / `openAtpSycmCustomNonDistinctItemPromotionMetricsQuery` | itemIdList=商品ID逗号串（来自 #11） | 商品级补充指标 |
| 16 | 店铺绩效汇总（访客/订单/销售量/GMV） | `openAtpSycmShopPerformanceSummaryQuery` | dateType=day；dateRange=1d/7d/30d/1m/cz；startDate/endDate=yyyyMMdd | 区间汇总+均值 |

## 关联键
- 商品层数据统一以 **商品ID（数字）** 关联；全部商品/推广商品/推广补充三表按 itemId 对齐。
- 渠道层数据以 **渠道名称+层级** 对齐（渠道树父子关系按接口返回 id/parentId）。
- 不得仅凭商品标题、店铺名等展示文本关联。

## 日期与周期参数
- 单日报告：day 类型起止必须为同一天（以结束日为准）。
- 周对比：compareRange 本期与对比期等长，对比期 end = 本期 start − 1。
- 昨日实时对照：工具 2–4 为实时/昨日固定口径，不做参数化。

## 分页与批量
- `openAtpSycmCustomDistinctItemRankingQuery` 固定 `pageSize=10`，不试探更大分页；`openAtpSycmOfflineItemRankingQuery` 单页 `pageSize<=20`。总数超过单页返回量时明确样本范围，只有工具定义明确允许才继续分页。

## 空值与口径
- 环比/变化率字段缺失时，由 compareRange 本期/对比期两值自行计算，公式见 analysis-rules.md。
- 真 0（接口返回 0）与缺失（字段不存在/空）严格区分；缺失字段在报告中标注"不可用"，不得补 0。
- 金额单位元、比率单位百分比（0-1 转百分比时统一 ×100）、时长单位秒/天以接口返回为准，报告中标注。

## 能力缺口近似覆盖与阻断（无专用工具的模块）
- **交易总览（新/老买家数、下单/支付增长率）**：当前无逐字段专用工具；以 `openAtpSycmShopOverviewQuery`（新老买家相关指标）+ `openAtpSycmShopPerformanceSummaryQuery` 近似覆盖，缺失字段如实标注"近似口径"。
- **售后维权概况（退款自主完结率、介入率、投诉率等）**：以 `openAtpSycmShopOverviewQuery` 履约售后组近似覆盖；不可得字段进入能力边界并标注。
- 上述近似不满足核心计算时，不阻断全店分析，但对应结论模块降级并明示。

## 调用顺序与预算
顺序：#1（或 #2-4）→ #7/#9（或 #8/#10）→ #11+#13（可并入 #17 批量）→ #15 → #16（按需）。
预算：总计 3–8 次；「淘宝天猫商家端」MCP 严格串行（上一条返回并校验后才发下一条）。
