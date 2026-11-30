# 数据源与字段映射 — 流量优化助手

## 模块 → 工具映射（「淘宝天猫商家端」MCP 已验证 ID）

| # | 数据需求 | 工具 ID | 关键参数 | 返回粒度 |
| --- | --- | --- | --- | --- |
| 1 | 流量看板主指标概览 | `openAtpSycmTrafficDashboardOverviewQuery` | dateType=day/week/month/recent7/recent30；device=0/1/2 | 周期聚合+环比 |
| 2 | 主指标逐日趋势 | `openAtpSycmTrafficDashboardTrendQuery` | 同上 | 一次返回完整序列 |
| 3 | 自定义对比概览（不去重、无线端） | `openAtpSycmCustomTrafficDashboardOverviewQuery` | dateRange=当期,对比期 | 当期+对比期+变化率 |
| 4 | 自定义对比趋势（不去重、无线端） | `openAtpSycmCustomTrafficDashboardTrendQuery` | 同上 | 当期逐日序列 |
| 5 | 来源构成日概览（五组） | `openAtpSycmOfflineTrafficSourceOverviewQuery` | dateType=day | 全店/商品/店铺/直播/内容 |
| 6 | 自定义区间来源概览 | `openAtpSycmCustomTrafficSourceOverviewQuery` | dateType=compareRange | 五组+变化 |
| 7 | 离线来源渠道树（递归子渠道） | `openAtpSycmOfflinePlatformTrafficChannelTreeQuery` | pageType=all/item/shop/live/content；order/orderBy；dateType=day | 渠道树 |
| 8 | 自定义周期渠道树 | `openAtpSycmCustomTrafficChannelTreeQuery` | `dateType=compareRange`；`pageType=item`；`flowBizType=classic`；`orderBy=uv`；`order=desc` | 渠道树+变化率；禁止 `pageType=all`，该值已验证会返回空数组 |
| 9 | 全量商品排行（搜索承接字段） | `openAtpSycmOfflineItemRankingQuery` | `dateType=recent7/recent30`；`orderBy=itmUv`；`pageSize<=20` | 商品排行；字段名是 `itmUv`，不是 `uv` |
| 10 | 商品排行自定义对比 | `openAtpSycmCustomDistinctItemRankingQuery` | `dateType=compareRange`；`orderBy=itmUv`；`pageSize=10` | 商品当期+对比期；禁止 `orderBy=uv`、`pageSize=100` |

## 关联键
- 渠道树以 接口返回的渠道 id/parentId 层级关系对齐；一/二/三级来源按树层级展开。
- 商品层数据以 **商品ID** 关联渠道级受影响判断（仅同店铺内）。

## 日期与周期参数
- "最近流量变化"默认按用户给定区间；未给定时使用 recent7（本期）vs 前 7 天（对比期）。
- openAtpSycmCustomTrafficDashboardOverviewQuery/openAtpSycmCustomTrafficDashboardTrendQuery 为不去重、仅无线端口径，与 openAtpSycmTrafficDashboardOverviewQuery 全终端去重口径不可混算；报告中注明所用口径。
- 趋势序列必须一次取全周期（#2/#4），禁止逐日循环拼接。

## 分页与批量
- 渠道树使用已验证的 `pageType=item` 一次调用递归取全（不逐级循环）；商品对比使用已验证的 `pageSize=10` 单页读取并记录总数，禁止试探更大分页。
- #1/#5/#9 等独立查询优先并入 #11 批量网关。

## 空值与口径
- 渠道树节点缺失对比值时该节点不参与损失贡献排行，单列"缺失对照"清单。
- 真 0 与缺失严格区分；访客数变化率分母为 0 时返回 null。
- 种草字段（引导短视频访客数、引导商品访客数、种草成交人数、种草成交金额）仅在店铺来源模块可得，商品级无此字段。

## 能力缺口近似覆盖与阻断
- **市场—搜索排行**：接入清单标记"暂不开放"；执行时检索确认，未开放则不做机会词输出（保持边界）。
- 市场/竞争/标题版本模块均未接入：相关下钻结论一律不做。

## 调用顺序与预算
顺序：#1（总览定方向）→ #7 或 #8（来源树）→ #9 或 #10（商品搜索承接）→ 分析输出。
预算：总计 3–8 次；「淘宝天猫商家端」MCP 严格串行。
