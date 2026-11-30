# 数据源实测记录（「淘宝天猫商家端」MCP）

> 2026-09 实测，适用于商品健康度体检 Skill。字段编码、参数限制、错误行为均经真实调用验证。
> 通用调用原则见《生意参谋MCP调用优化指南》。

## 商品排行（全部商品）`openAtpSycmOfflineItemRankingQuery`

- 网关：`com.alibaba.sycm.cc.item.View.top`
- 有效参数：`dateType=recent30`（dateRange 传任意窗口但仅 recent30 类型生效）、`orderBy`、`order=desc`、`pageSize`、`page`
- **单页实际返回上限约 20 条**，`pageSize=100` 无效；`recordCount` 为店铺商品总数（实测店铺 363）
- **`range` 类型会触发风控**；`compareRange` 属 `openAtpSycmCustomDistinctItemRankingQuery`（该接口实测 `internal service error (4200)`，不可依赖）
- 有效排序键：`payAmt`（默认）、`itmUv`、`sucRefundAmt`；**无效排序键**：`rfdSucAmt`（店铺级字段名，返回空数据）
- 每行自带 `cycleCrc`（对比期环比）、`syncCrc`（同比）：`对比期值 = value/(1+cycleCrc)`

### 字段编码对照

| 指标 | 编码 | 备注 |
|---|---|---|
| 商品ID | `itemId` | `mainProductId` 为主商品 |
| 名称 | `item.title` | |
| 状态 | `itemStatus` | "当前在线"/"已下架"，已下架直接归降低资源 |
| 访客/浏览 | `itmUv` / `itmPv` | |
| 收藏人数 | `itemCltByrCnt` | |
| 加购人数/件数 | `crtByrCnt` / `itemCartCnt`、`crtItmQty` | |
| 支付金额 | `payAmt` | |
| 支付买家/件数 | `payByrCnt` / `payItmCnt` | |
| 新/老支付买家 | `payNewByrCnt` / `payOldByrCnt` | |
| 下单金额 | `subPayOrdAmt` | |
| 支付转化率 | `payRate` | **0-1 小数，展示 ×100** |
| 访客平均价值 | `uvAvgValue` | |
| 成功退款金额 | `sucRefundAmt` | 商品级；店铺级为 `rfdSucAmt` |
| 搜索引导访客/支付买家 | `seGuideUv` / `seGuidePayByrCnt` | |
| 平均停留/跳出率 | `stayTimeAvg` / `itmBounceRate` | 跳出率为小数 |

### 该接口不返回（打分需回退）

- 月累计支付金额、年累计支付金额（增长维度）→ 用 `payAmt.cycleCrc` 回退（score_items.py `payCrc` 别名）
- 竞争力评分（效率维度 10% 权重）→ 脚本自动重分配权重
- 商品标签、下单转化率、老买家支付金额

## 推广商品 `openAtpSycmPromotedItemQuery`

- 有效参数：`dateType=recent30`、`indexCode=fCharge,alipayDirAmt,pDROI,fImpression,click`、`orderBy=fCharge`
- 单页上限同样约 20 条；支持 `itemId` 参数精确过滤单品
- 实测店铺推广关联商品 36 条（去重 28 个），fCharge 均为 0（仅有展现），CTR/CPC 需脚本派生
- 补齐接口：`openAtpSycmOfflineItemPromotionRankingMetricsQuery`（dmp.Newproduct，按 `itemIdList` 批量补 fCharge/pDROI）

## 店铺窗口聚合 `openAtpSycmShopOverviewQuery`

- 有效参数：`dateType=compareRange`、`dateRange=<当期起>|<当期止>,<对比期起>|<对比期止>`（对比期=当期前移一天、等长）
- 返回当期聚合值 + `cycleCrc`（环比）+ `syncCrc`（同比）；本 Skill 用于覆盖率校验：页内 payAmt 合计 ÷ 店铺 payAmt
- 可用字段：`uv`、`pv`、`payAmt`、`payByrCnt`、`payOrdCnt`、`cartByrCnt`、`rfdSucAmt`、`rfdSucCnt` 等
- `day` 口径（`dateRange=<单日>|<同一日>`）返回字段更多，适合单日快照补漏，但逐日循环会触发频控

## 错误行为（实测）

| 错误 | 表现 | 处置 |
|---|---|---|
| 风控上下文失效 | `fresh Taobao risk context is unavailable` | **立即停止**；禁止并行重试或换参数。短暂冷却后仅可按原低频串行计划完整重跑 1 次；仍失败即阻断 |
| 服务端错误 | `internal service error (4200)`（openAtpSycmCustomDistinctItemRankingQuery） | 弃用该接口，改 recent30 + cycleCrc 承载 |
| 无效排序键 | `success:true` 但 data 为空 | 改正确排序键 |

- 单次聚合、趋势或批量网关请求可承载多个指标/查询，但「淘宝天猫商家端」MCP 请求必须串行：等当前请求返回并完成校验后再发下一条；禁止同消息内并发调用
- 严禁循环分页取全量（17+ 次调用必触风控），改用覆盖率校验 + 报告标注覆盖范围
