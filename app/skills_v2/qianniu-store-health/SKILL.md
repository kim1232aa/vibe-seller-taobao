---
name: qianniu-store-health
displayName: 店铺运营商品健康度体检
name_en: store-operations-item-health-checkup
version: 1.0.3
description: 淘宝/天猫店铺商品健康度体检与资源分配决策。基于生意参谋商品排行（全部商品 + 推广商品）数据，按规模、效率、增长、退款、库存（活跃度）五个维度为商品打分，划分爆款、潜力款、引流款、利润款、风险款、滞销款六层，并生成《商品健康度体检》HTML 页面：规模×效率四象限散点图、商品健康度排行、推广效率与退款风险标签，以及加资源/保持/观察/降低资源四类行动清单和复查周期。Use when 用户说 商品健康度体检/商品分层/商品打分/几百个商品哪些加资源哪些观察哪些下架/爆款潜力款引流款利润款风险款滞销款/商品资源分配/商品取舍/滞销清理/商品组合优化，或要求评估店铺商品结构与投放优先级。
description_en: Score all Taobao/Tmall shop items on scale, efficiency, growth, refund, and stock-activity dimensions using Sycm item rankings, tier items into hot / potential / traffic / profit / risk / long-tail buckets, and generate an HTML item health checkup report with quadrant chart, ranking table, action lists, and review cadence.
description_zh: 淘宝/天猫店铺商品健康度体检与资源分配决策。基于生意参谋商品排行（全部商品 + 推广商品）数据，按规模、效率、增长、退款、库存（活跃度）五个维度为商品打分，划分爆款、潜力款、引流款、利润款、风险款、滞销款六层，并生成《商品健康度体检》HTML 页面：规模×效率四象限散点图、商品健康度排行、推广效率与退款风险标签，以及加资源/保持/观察/降低资源四类行动清单和复查周期。Use when 用户说 商品健康度体检/商品分层/商品打分/几百个商品哪些加资源哪些观察哪些下架/爆款潜力款引流款利润款风险款滞销款/商品资源分配/商品取舍/滞销清理/商品组合优化，或要求评估店铺商品结构与投放优先级。
user-invocable: true
argument-hint: 体检最近30天的全部在售商品，找出加资源、优化和淘汰商品
argument-hint-en: Check all on-sale items over the last 30 days; find items to boost, optimize or retire
requires: [qianniu-shared]
allowed-tools: Bash(browser-use:*)
---

> 本项目取数：优先使用 `qianniu-sycm` 的浏览器采集，或用户上传的生意参谋/万相台报表；千问「淘宝天猫商家端」MCP 未内置，下文工具 ID 仅作字段与参数口径参考，按“无连接器时的默认行为”执行。

# 商品健康度体检（Item Health Checkup）

对全店商品做五维打分与六层分层，输出资源分配决策页。典型问题："店里几百个商品，哪些加资源，哪些观察，哪些下架？"

## 工作流程

1. **取数**（见下方"数据获取"，严禁循环分页）→ 拉取全部商品排行 + 推广商品 + 店铺窗口聚合（用于覆盖率校验），合并为一张宽表。
2. **打分** → 将宽表存为 JSON，运行 `.claude/skills/qianniu-store-health/scripts/score_items.py`，得到五维得分、总分、分层和行动清单。
3. **诊断解读** → 按 `references/tiering-and-actions.md` 为每个分层写流量/库存/内容/价格动作。
4. **产出** → 用 `assets/html-template.html` 生成《商品健康度体检》页面，保存到 output 目录并展示。

## 数据获取

本项目**不内置**千问「淘宝天猫商家端」MCP；取数优先使用 `qianniu-sycm` 浏览器采集或用户上传报表，按“无连接器时的默认行为”执行。下文 Qwen 工具 ID 仅作字段与参数口径参考。下列调用组合均为该 MCP 已验证工具；工具 ID 失效时以描述关键词（如"商品排行""推广商品""首页指标"）仅在其工具列表内匹配同类工具，不得改用其他来源；该 MCP 未连接时走无连接器降级行为。

统计周期默认**近 30 天**（用户未指定时）。实测接口字段编码与限制见 `references/data-sources.md`。

**请求节流（必须）**：这里的“批量优先”指单次聚合、趋势或批量网关请求承载多个指标/查询，**不等于并行调用**。一次只能发起 1 个「淘宝天猫商家端」MCP 请求；必须等该请求完成并完成返回值校验后，才能发起下一次。禁止两条及以上「淘宝天猫商家端」MCP 同时调用。出现 `fresh Taobao risk context is unavailable` 后停止当前批次，短暂冷却后仅可按原低频串行计划完整重跑 1 次；仍失败则阻断报告，不能以部分数据作为真实 Demo。

**分段取数原则**：
- **能一次取到就绝不拆开循环**——目标窗口若落在单次调用上限内，必须一次取回，禁止无谓拆分/逐日循环，以减少 MCP 调用次数与服务器负载（连续高频同类调用会触发网关频控，逐日循环即属此列）。
- **确需更长窗口时放行分段**——当用户要求的窗口超过单次上限（如"近 90 天 vs 前 90 天"）且无法一次取到时，允许把每个窗口按等长分段（如 90 天 = 3×30 天）**串行**累加取回（一次 1 个请求，不得并行），但必须遵守：① 金额类指标分段累加为准确值；② 买家数 / 访客数 / UV 等**去重指标分段累加是"人次"口径**（跨段重复购买或访问的同一人会被重复计入），必须在口径说明里标注、不得当作去重人数使用；③ 优先用环比字段（如 `cycleCrc`）反推对比段绝对值（对比段 = 当期 ÷ (1+环比)）以进一步减少调用次数；④ 仅支持短窗口（≤30/31 天）的趋势 / 商品排行等接口不强行凑长窗口，用最近可用窗口快照并如实标注（如商品层取近 30 天 Top 榜）。
- **红线不变**：不得把 MCP 空结果解释为"没有相关数据"、不得生成 Demo、不得臆造工具 / 参数 / 数据。

### 调用组合

| # | 调用 | 接口与参数 | 用途 |
|---|---|---|---|
| 1 | 商品排行 | `openAtpSycmOfflineItemRankingQuery`，`dateType=recent30`、`dateRange=<起>|<止>`、`orderBy=payAmt`、`order=desc`、`pageSize=100`、`page=1` | 头部商品宽表（**单页实际约 20 条**，见下） |
| 2 | 店铺窗口聚合 | `openAtpSycmShopOverviewQuery`，`dateType=compareRange`、`dateRange=<当期起>|<当期止>,<对比期起>|<对比期止>`（对比期=当期前移一天、等长） | 店铺级 payAmt/uv/payByrCnt 合计 → **覆盖率校验基准** |
| 3 | 推广商品 | `openAtpSycmPromotedItemQuery`，`dateType=recent30`、`indexCode=fCharge,alipayDirAmt,pDROI,fImpression,click`、`orderBy=fCharge`、`page=1` | 推广消耗与 ROI |
| 4(可选) | 退款排行补全 | 同 #1 但 `orderBy=sucRefundAmt` | 退款场景：第 1 页即覆盖全部非零退款商品 |

**严禁循环分页**：网关单页实际上限约 20 条（`recordCount` 为商品总数），逐页循环 300+ 商品 = 17+ 次调用，是触发频控/风控的头号原因。取 #1 一页后，用覆盖率校验判断是否足够：

> 覆盖率 = 页内 payAmt 非零合计 ÷ 店铺窗口 payAmt（调用 #2）。覆盖率 ≥95% 即以"覆盖全部有成交商品"出报告；否则在报告"口径与限制说明"中如实标注覆盖条数/总数与覆盖率，**禁止宣称完整**。

### 关键字段编码（实测，2026-09）

- `itemId`、`item.title`、`itemStatus`（"当前在线"/"已下架"）、`itmUv`（访客）、`itmPv`
- 收藏 = `itemCltByrCnt`；加购人数 = `crtByrCnt`；加购件数 = `itemCartCnt`/`crtItmQty`
- `payAmt`、`payByrCnt`、`payItmCnt`、`payNewByrCnt`、`payOldByrCnt`、`subPayOrdAmt`（下单金额）
- `payRate` 为 **0-1 小数，展示需 ×100**；`uvAvgValue`（访客平均价值）
- 商品级退款 = `sucRefundAmt`（**`rfdSucAmt` 是店铺级字段名，作 orderBy 无效**）
- 每行自带 `cycleCrc` → 商品级对比期环比，`对比期值 = value/(1+cycleCrc)`，可省一次对比期调用
- 月累计/年累计支付金额（增长维度原始输入）该接口**通常不返回**：改用 `payAmt` 的 `cycleCrc` 作为增长信号（score_items.py 已内置 `payCrc` 别名回退）
- 竞争力评分该接口不返回 → 效率维度自动按实际可得指标重分配权重（脚本处理），页面标注"接口未返回"

### 推广数据合并

以商品ID 为 key 左连接；未推广商品 fCharge/pDROI 置 0。若 #3 遗失部分商品，用 `openAtpSycmOfflineItemPromotionRankingMetricsQuery`（dmp.Newproduct）按 `itemIdList` 批量补齐 fCharge/pDROI。字段可能是对象（如 `{value: 123}`），取 `.value`。

### 失败即停（错误处置表）

| 错误 | 表现 | 处置 |
|---|---|---|
| 风控上下文失效 | `fresh Taobao risk context is unavailable` | **立即停止**；禁止并行重试/换参数重试/换接口。短暂冷却后仅可按原低频串行计划完整重跑 1 次；仍失败则阻断报告，不能用已取回的部分数据作为真实 Demo |
| Sentinel 频控 | `SentinelBlockException`，错误码 `DATA_EMPTY` | 同上，立即停止 |
| 网关故障 | 全部连接器 HTTP 404 | 停止并报告，等待恢复 |
| 服务端错误 | `internal service error (4200)`（如 openAtpSycmCustomDistinctItemRankingQuery compareRange 商品排行） | 记录，按既定回退方案（改用 recent30 + cycleCrc），无回退则报告 |
| 无效排序键 | `success:true` 但 data 为空 | 改正确排序键（见 data-sources.md），仅此一种错误可换参数 |

「淘宝天猫商家端」MCP 请求必须串行；单次聚合、趋势或批量网关请求可承载多个指标/查询，但不得在同一消息内并发调用。

## 打分（.claude/skills/qianniu-store-health/scripts/score_items.py）

用法：

```bash
python3 .claude/skills/qianniu-store-health/scripts/score_items.py items.json -o scored.json
```

`items.json` 为商品数组，字段名支持中文指标名或英文编码（uv/payAmt/payRate/fCharge/pDROI/...），脚本内置别名映射。输出 `scored.json` 含：每商品的规模/效率/增长/退款/库存活跃五维得分（0-100，池内百分位）、总分、分层 tier、行动清单 action、标签 tags，以及 summary。

打分口径（百分位归一，避免类目阈值差异）：

- **规模(30%)**：支付金额 60% + 访客数 30% + 支付件数 10%
- **效率(30%)**：支付转化率 40% + 访客平均价值 30% + 推广直接ROI 20% + 竞争力评分 10%（竞争力评分接口未返回时，脚本按实际可得指标自动重分配权重，并在 meta 中记录）
- **增长(15%)**：优先 月累计支付金额 ÷（年累计支付金额/12）；月/年累计未返回时回退为商品行 `payAmt.cycleCrc` 环比信号（crc>0 上升、<0 下降）
- **退款(15%)**：成功退款金额 ÷ 支付金额，退款率越低得分越高
- **库存/活跃(10%)**：（加购人数+收藏人数）÷ 访客数 近似周转信号；若商家能提供真实库存，以其周转天数覆盖此维度

分层判定与动作建议规则详见 `references/tiering-and-actions.md`（判定优先级：风险款 > 爆款 > 潜力款 > 引流款 > 利润款 > 滞销款）。

## 产出：HTML 页面《商品健康度体检》

1. 复制 `assets/html-template.html`，将文件中 `__DATA__` 占位符替换为 `scored.json` 的 JSON 内容（连同 meta 信息一起注入，见模板内注释）。
2. 页面必须包含：规模×效率四象限散点图（ECharts，按分层着色，x=规模得分，y=效率得分，气泡大小=支付金额）、商品健康度排行表（总分+五维得分+分层+标签）、推广效率标签（ROI 高/烧钱无转化）与退款风险标签（退款率>10% 标红）、四类行动清单（加资源/保持/观察/降低资源，每类含商品与理由）、复查周期、口径与限制说明区块。
3. 默认保存为 `output/qianniu-store-health.html`；只有目标文件已经存在且必须保留旧报告，或用户明确要求区分多次运行时，才追加 `-YYYYMMDD` 日期标识。禁止首次运行预先追加日期，也禁止 `index.html`、`*-demo.html` 等不符合专家套件约定的命名。用 show 工具展示给用户。
4. 除页面外，在对话中用简短文字给出核心结论：各层商品数、Top 加资源商品、下架候选数。

## 注意事项

- 商品池不足 20 个时百分位失真，改用绝对阈值（支付转化率、退款率的行业常识值）并在报告中说明。
- **真 0 与缺失严格区分**：`payAmt=0`（有访客无成交）是真 0；接口未返回字段是缺失，页面"口径与限制说明"区块逐项标注，禁止估算或构造。
- 报告必须包含"口径与限制说明"区块：覆盖条数/总商品数、覆盖率、未返回字段清单及原因（该口径不返回 / 店铺无数据 / 该 MCP 未覆盖）。
- 下架建议只对"降低资源"清单中连续两个复查周期无改善的商品提出；首轮报告表述为"下架候选"。
- 商品状态字段若显示已下架/体检不合格，直接归入降低资源清单并在标签注明。
- 复用本店铺同窗口其他 Skill 已取的窗口聚合/趋势/商品层数据，可省调用（会话级缓存）。

## 无连接器时的默认行为

- 「淘宝天猫商家端」MCP 不可用（未连接、无匹配工具或调用明确失败）时，本 Skill 仍可执行：请用户上传对应日期的生意参谋、万相台导出 Excel/CSV 报表，按 [references/data-sources.md](references/data-sources.md) 中的字段映射解析后走同一分析 SOP。
- 既无连接器也无报表时，基于用户口述数据完成拆解与结论输出，明确标注"数据来源：用户口述"，不得虚构数值。
- 缺少实时数据时，降级为昨日经营分析，并在报告口径说明中标注"实时数据不可用，已降级为昨日口径"。

## 风险动作确认门

- 生成报告、输出清单与结论：不需要用户确认。
- 涉及修改商品（上下架、改价、改标题详情）、调整投放预算或出价、报名或退出营销活动、对外发送任务或消息：必须先列出具体动作与影响范围，经用户明确确认后才能继续；未确认时仅输出建议清单。

## 如果将来接入 Qwen 连接器（当前未内置）

- 「淘宝天猫商家端」MCP 启用后：自动读取首页数据概览、交易实时动态/总览、流量看板与店铺来源、商品排行（全部+推广商品）、售后维权与自助分析取数报表，替代手工上传报表。
- 「淘宝天猫商家端」MCP 启用后：自动读取计划报表、商品报表、营销场景报表，用于推广效率与花费结构分析。
- 「淘宝天猫商家端」MCP 启用后：可读取活动报名与已报管理数据用于活动复盘；任何报名/退出操作仍受风险动作确认门约束。
- 数据按商家账号与店铺隔离，仅申请数据读取权限；不读取、不保存任何凭证。
