# 数据源与调用契约 — 活动全周期复盘

本文件约束「淘宝天猫商家端」MCP（taobao-open-platform）取数方式；字段全集见 [modules.md](modules.md)。下列工具 ID 为该 MCP 已验证 ID；ID 失效时以描述关键词仅在其工具列表内匹配同类工具，不得改用其他来源，且不得绕过下列已验证参数白名单。

## 模块 → 工具映射

| # | 模块 | 工具 ID | 关键参数与口径 | 用途 |
| --- | --- | --- | --- | --- |
| 1 | 首页支付/意向/履约售后聚合 | `openAtpSycmShopOverviewQuery` | `dateType=compareRange`；活动期与用户确认的日常基线分开表达 | 活动结果、意向与售后基线 |
| 2 | 自定义周期逐日流量趋势 | `openAtpSycmCustomTrafficDashboardTrendQuery` | 活动期与用户确认的基线一组；活动后观察窗另取 | 阶段走势、峰值与透支效应 |
| 3 | 自定义区间来源概览 | `openAtpSycmCustomTrafficSourceOverviewQuery` | `dateType=compareRange` | 全店/商品/店铺/直播/内容来源概览 |
| 4 | 自定义周期来源渠道树 | `openAtpSycmCustomTrafficChannelTreeQuery` | `dateType=compareRange`；`pageType=item`；`flowBizType=classic`；`orderBy=uv`；`order=desc` | 一至三级渠道贡献与变化 |
| 5 | 商品排行自定义对比 | `openAtpSycmCustomDistinctItemRankingQuery` | `dateType=compareRange`；`orderBy=itmUv`；`order=desc`；`pageSize=10` | 商品当期/基线贡献 |
| 6 | 推广商品自定义对比 | `openAtpSycmCustomPromotedItemQuery` | `dateType=compareRange` | 推广商品消耗、展现与成交对比 |
| 7 | 万相台账户按日报表 | `openAtpUniversalBpAccountMarketingReportQuery` | `startTime/endTime` 覆盖目标阶段 | 广告展现、点击、消耗与成交 |
| 8 | 店铺绩效汇总 | `openAtpSycmShopPerformanceSummaryQuery` | `dateType=day`；自定义范围用 `dateRange=cz`；日期格式 `yyyyMMdd` | 访客、订单、销售量与 GMV 校验 |
| 9 | 单日渠道树（补充） | `openAtpSycmOfflinePlatformTrafficChannelTreeQuery` | `dateType=day`；仅一个自然日 | 单日峰值快照；不得替代 #4 的跨周期结论 |

## 固定调用顺序与预算

1. 先用 #1 获取活动期与用户确认的日常基线的支付、意向和售后聚合；两段天数不同时只比较日均值并标注口径。
2. 用 #2 获取活动期与基线逐日序列；活动后观察窗需要时单独调用，不与前两段拼成一个超长请求。
3. 用 #3、#4 获取来源概览和完整渠道树。
4. 用 #5、#6 获取商品与推广商品贡献。
5. 按需调用 #7、#8 做投放与店铺绩效校验；#9 只允许作为单日快照补充。

- 默认总预算 6–10 次；「淘宝天猫商家端」MCP 全程严格串行，任意时刻最多 1 条请求。
- 上一条返回后必须检查状态/错误码、核心字段、实际记录数、total 和分页状态，再发下一条。
- 单次趋势或聚合请求可以承载多个指标；“批量取数”不等于并行调用。禁止逐日循环抓取可由趋势工具一次返回的数据。

## 已验证参数白名单

### `openAtpSycmCustomTrafficChannelTreeQuery` 渠道树

```text
dateType=compareRange
pageType=item
flowBizType=classic
orderBy=uv
order=desc
```

- 禁止 `pageType=all`。
- 禁止 `flowBizType=all/qzt`。
- 上述禁用组合已验证会返回空数组，不能当作“店铺无渠道数据”。

### `openAtpSycmCustomDistinctItemRankingQuery` 商品排行

```text
dateType=compareRange
orderBy=itmUv
order=desc
pageSize=10
```

- 禁止 `orderBy=payAmt/alipayDirAmt/uv`。
- 分页大小只允许 10，不试探 15/50/100 等其他值。已验证 50/100 会触发 4200 或空结果；本次 15 与错误排序键同时出现，无法单独归因，因此也不得作为合法值复用。
- 总记录数超过 10 时只使用当前返回页并在报告中标注样本范围，不得为“取全量”试探更大分页。

## 长周期趋势拆分

- #2 首次只查询“活动期 vs 用户确认的日常基线”；活动后观察窗使用独立请求。两段天数不同时保留原始区间，只比较日均值。
- 不得把活动期、基线期、活动后观察期拼成一个超长查询。
- 已验证参数返回空时，先以完全相同参数串行重试 1 次；仍为空才按预热/预售/正式/返场拆分，每个阶段匹配一个等长基线窗口。
- 拆分诊断时一次只改变日期范围，不能同时更换工具、指标或终端口径；否则无法区分区间问题与 MCP 瞬时异常。

## 失败诊断、阻断与降级

每次调用必须记录：工具 ID、完整参数、日期范围、状态/错误码、实际记录数、total/分页、重试次数和最终处置。

| 现象 | 判定与处置 |
| --- | --- |
| 4200 | 参数/服务端拒绝；先对照本文件白名单。禁止换未验证排序键或分页值连续试探 |
| `success=true` 但空数组 | 依次核对工具匹配 → 日期范围 → `pageType/flowBizType` → 排序 → 分页；一次只改一个变量 |
| 已验证参数首次空返回 | 完全相同参数串行重试 1 次，用于区分瞬时抖动；仍为空再执行明确的日期拆分方案 |
| `fresh Taobao risk context is unavailable` / `SentinelBlockException` | 立即停止，禁止换参数或并行重试；冷却后只允许按原低频串行计划完整重跑 1 次 |
| 全部连接器 HTTP 404 / 网关不可用 | 连接器整体故障，停止并等待恢复 |

- #1 首页聚合、#2 趋势、#4 渠道树、#5 商品排行属于核心模块。任一核心模块在已验证参数和允许的单次重试后仍失败或为空，必须阻断 HTML。
- #9 单日渠道快照与推广展现排行不能冒充跨周期渠道树或商品贡献。非核心模块允许降级时，报告必须注明缺失模块、替代口径和对结论的影响。
- “某个查询失败但同连接器其他查询成功”只能称为 query-level/模块级降级，不能称为连接器整体降级。

## 关联键与口径

- 商品表统一按商品 ID 关联；不得仅凭商品标题对齐。
- 渠道树按接口返回的节点 ID、父子关系和路径对齐；不得把单日渠道占比直接当作活动全周期贡献。
- 真 0 与缺失严格区分：接口明确返回 0 才是业务真 0；字段不存在、空数组或请求失败均标注“不可用”，不得补 0。
- 自定义趋势为不去重/终端限定口径时，不得与全终端去重概览直接混算；报告需逐表标注口径。
