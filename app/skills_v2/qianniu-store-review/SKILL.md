---
name: qianniu-store-review
displayName: 店铺运营经营复盘助手
name_en: store-operations-periodic-operations-review
version: 1.0.3
description: 淘宝/天猫经营复盘助手。基于生意参谋交易总览、流量看板与店铺来源、商品排行（全部+推广）、售后维权概况和自助分析取数报表，比较最近7天（或月/大促周期）与此前7天，拆解交易、流量、商品、推广和售后变化，识别增长贡献和损失贡献，对商品与渠道分层，输出本周期结论和下周期"继续执行/重点优化/持续观察/降低资源"四类任务清单，生成《经营复盘助手报告》HTML 页面。Use when 用户说 帮我复盘最近7天的经营情况/周报/月报/大促复盘/哪些商品和渠道做得好/下周计划。
description_en: "Periodic business review for Taobao/Tmall stores: compare recent 7/30 days or campaign cycles with the previous period across trade, traffic, items, promotion and after-sales, identify growth and loss contributions, and output next-period continue/optimize/observe/reduce task lists in an HTML report."
description_zh: 淘宝/天猫经营复盘助手。基于生意参谋交易总览、流量看板与店铺来源、商品排行（全部+推广）、售后维权概况和自助分析取数报表，比较最近7天（或月/大促周期）与此前7天，拆解交易、流量、商品、推广和售后变化，识别增长贡献和损失贡献，对商品与渠道分层，输出本周期结论和下周期"继续执行/重点优化/持续观察/降低资源"四类任务清单，生成《经营复盘助手报告》HTML 页面。Use when 用户说 帮我复盘最近7天的经营情况/周报/月报/大促复盘/哪些商品和渠道做得好/下周计划。
user-invocable: true
argument-hint: 对比最近7天和前7天的经营变化，生成下周经营计划
argument-hint-en: Compare business changes of the last 7 days vs the prior 7 days and generate next week's business plan
requires: [qianniu-shared]
allowed-tools: Bash(browser-use:*)
---

> 本项目取数：优先使用 `qianniu-sycm` 的浏览器采集，或用户上传的生意参谋/万相台报表；千问「淘宝天猫商家端」MCP 未内置，下文工具 ID 仅作字段与参数口径参考，按“无连接器时的默认行为”执行。

# 经营复盘助手

## 用户问题与触发场景
- 用户问题："帮我复盘最近7天的经营情况，哪些商品和渠道做得好，哪些问题需要进入下周计划？"
- 适用时机：周报、月报、大促复盘、预算调整、商品优化后的效果检查。

## 数据模块与字段
| 模块 | 调用目的 | 关键字段 |
| --- | --- | --- |
| 交易—销售分析—交易概况—交易总览 | 周期交易结构 | 终端、新买家数、老买家数、下单金额、下单金额增长率、下单买家数、下单买家数增长率、下单转化率、下单支付转化率、支付金额、支付金额增长率、支付买家数、支付买家数增长率、客单价、客单价增长率、支付转化率、支付转化率增长率、支付子订单数、访客数、访客数增长率 |
| 流量—流量看板与店铺来源 | 周期流量结构 | 终端、流量来源、来源明细、一级/二级/三级来源、访客数及变化/环比、新访客及变化、浏览量及变化、人均浏览量及变化、收藏商品买家数及变化、加购人数及变化、跳失率及变化、下单金额/买家数/转化率及变化、支付金额/买家数/转化率及变化、客单价及变化、UV价值及变化、直接支付买家数、收藏商品-支付买家数、粉丝支付买家数、加购商品-支付买家数、引导店铺页访客数及变化、关注店铺买家数及变化、收藏人数及变化、广告成交金额及变化、广告点击量及变化、引导短视频访客数、引导商品访客数、种草成交人数、种草成交金额 |
| 商品—商品排行—全部商品 | 周期商品贡献 | 商品ID、商品名称、商品状态、商品标签、商品访客数、支付金额、商品支付转化率、商品加购人数/件数、商品收藏人数、支付买家数、支付件数、商品浏览量、平均停留时长、商品详情页跳出率、下单买家数/件数/金额、下单转化率、支付新买家数、支付老买家数、老买家支付金额、访客平均价值、成功退款金额、竞争力评分、搜索引导支付转化率、搜索引导访客数、搜索引导支付买家数 |
| 商品—商品排行—推广商品 | 周期推广效率 | 商品ID、推广消耗、直接引导成交金额、推广直接ROI、展现量、点击量、点击率、单次点击成本、直接成交笔数、总引导成交金额、总ROI、总引导成交笔数 |
| 服务—售后服务—售后维权—维权概况 | 周期售后健康 | 退款率、退款自主完结率、纠纷退款率、介入率、投诉率、仅退款自主完结平均时长(天)、退货退款自主完结平均时长(天)、售后服务综合指标行业排名占比、品质退款率 |
| 自助分析—公共空间—取数报表 | 周期自定义指标 | 支付金额(GMV)、访客数、老访客数、浏览量、支付买家数、支付老买家数、支付件数、支付转化率、客单价、收藏人数、加购人数、平均停留时长、跳失率、成功退款金额、关键词推广消耗 |

## 数据获取顺序与 MCP 调用计划
顺序：交易总览（本期 vs 上期）→ 流量来源对比 → 商品排行（全部+推广，本期 vs 上期）→ 售后指标 → 分层与计划输出。

本项目**不内置**千问「淘宝天猫商家端」MCP；取数优先使用 `qianniu-sycm` 浏览器采集或用户上传报表，按“无连接器时的默认行为”执行。下文 Qwen 工具 ID 仅作字段与参数口径参考。**工具稳定性规则（强制）**：下列已验证工具 ID 失效（工具集升级变更）时，以描述关键词（如"首页指标""流量看板""商品排行""渠道树""实时"）**仅在该 MCP 的工具列表内**匹配同类工具后使用，不得改用其他来源；该 MCP 未连接、或仍无法确认工具时，走无连接器降级行为，不得臆造工具 ID、参数或数据。已验证的工具映射：
- 首页指标/交易指标（支持 compareRange 一次取本期+对比期）：`openAtpSycmShopOverviewQuery`。
- 店铺绩效汇总（访客、订单、GMV 等）：`openAtpSycmShopPerformanceSummaryQuery`（dateRange=cz 自定义、7d/30d/1m）。
- 流量看板概览/趋势：`openAtpSycmTrafficDashboardOverviewQuery`、`openAtpSycmTrafficDashboardTrendQuery`；自定义对比 `openAtpSycmCustomTrafficDashboardOverviewQuery`/`openAtpSycmCustomTrafficDashboardTrendQuery`。
- 流量来源概览与渠道树：`openAtpSycmCustomTrafficSourceOverviewQuery`（自定义区间）、`openAtpSycmCustomTrafficChannelTreeQuery`（自定义渠道树）。
- 全部商品排行：`openAtpSycmOfflineItemRankingQuery`、自定义对比 `openAtpSycmCustomDistinctItemRankingQuery`。
- 推广商品排行：`openAtpSycmPromotedItemQuery`、自定义对比 `openAtpSycmCustomPromotedItemQuery`、推广补充 `openAtpSycmCustomNonDistinctItemPromotionMetricsQuery`。
- 自助分析取数报表：该 MCP 尚未确认覆盖（无已验证工具）；以描述关键词在其工具列表内匹配，无匹配时进入能力边界并如实标注，不得伪造该模块数据。

MCP 调用纪律（强制）：
- 「淘宝天猫商家端」MCP 串行执行：任意时刻最多 1 条请求，上一条返回并校验后才能发下一条。
- 7 天/30 天窗口必须用周期聚合（compareRange/recent7/recent30）或一次趋势序列取全，复杂度 O(1)，禁止按天循环；商品排行按最大合理 pageSize 单页取完，超过才分页。
- MCP 失败、空结果、零记录或核心字段缺失：先诊断（工具匹配→日期→过滤→分页→字段映射），证实为调用设计错误才修复后串行完整重跑 1 次；否则阻断并报告。禁止伪造数据。

**分段取数原则**：
- **能一次取到就绝不拆开循环**——目标窗口若落在单次调用上限内，必须一次取回，禁止无谓拆分/逐日循环，以减少 MCP 调用次数与服务器负载（连续高频同类调用会触发网关频控，逐日循环即属此列）。
- **确需更长窗口时放行分段**——当用户要求的窗口超过单次上限（如"近 90 天 vs 前 90 天"）且无法一次取到时，允许把每个窗口按等长分段（如 90 天 = 3×30 天）**串行**累加取回（一次 1 个请求，不得并行），但必须遵守：① 金额类指标分段累加为准确值；② 买家数 / 访客数 / UV 等**去重指标分段累加是"人次"口径**（跨段重复购买或访问的同一人会被重复计入），必须在口径说明里标注、不得当作去重人数使用；③ 优先用环比字段（如 `cycleCrc`）反推对比段绝对值（对比段 = 当期 ÷ (1+环比)）以进一步减少调用次数；④ 仅支持短窗口（≤30/31 天）的趋势 / 商品排行等接口不强行凑长窗口，用最近可用窗口快照并如实标注（如商品层取近 30 天 Top 榜）。
- **红线不变**：不得把 MCP 空结果解释为"没有相关数据"、不得生成 Demo、不得臆造工具 / 参数 / 数据。

已验证的参数约束（不得再试探）：
- 默认 7 天复盘固定采用 4 次串行调用：首页/交易 `compareRange` 聚合 → 渠道树 → 全部商品排行 → 推广商品排行；售后字段优先复用首页聚合结果，不为未确认的自助分析工具追加试探调用。
- `openAtpSycmCustomTrafficChannelTreeQuery` 固定使用 `dateType=compareRange, pageType=item, flowBizType=classic, orderBy=uv, order=desc`；禁止 `pageType=all` 或 `flowBizType=all/qzt`，这些组合已验证返回空数组。
- `openAtpSycmCustomDistinctItemRankingQuery` 固定使用 `dateType=compareRange, orderBy=itmUv, pageSize=10`；禁止 `orderBy=payAmt/alipayDirAmt/uv` 和 `pageSize=50/100`，这些组合会触发 4200 或空结果。
- `openAtpSycmOfflineItemRankingQuery` 仅在需要 recent30 口径时使用，`dateRange` 必须覆盖真实 30 天，`orderBy=itmUv`，`pageSize<=20`；禁止 `dateType=range`，也禁止以 `day` 承载多日区间。

## 分析 SOP
1. 比较最近 7 天与此前 7 天（月报/大促按对应区间），拆解交易、流量、商品、推广和售后变化。
2. 识别增长贡献和损失贡献（渠道、商品、指标三层）。
3. 对商品与渠道进行分层：增长贡献榜、损失贡献榜、重点商品、风险商品。
4. 分析新老买家结构、收藏加购、下单支付和退款变化。
5. 输出本周期结论和下周期"继续执行、重点优化、持续观察、降低资源"四类任务清单。

## 输出要求
仅当必要数据非空且本次运行 MCP 报错为 0 时生成 `output/qianniu-store-review.html`《经营复盘助手报告》；只有目标文件已经存在且必须保留旧报告，或用户明确要求区分多次运行时，才追加 `-YYYYMMDD` 日期标识。禁止首次运行预先追加日期，也禁止 `index.html`、`*-demo.html` 等不符合专家套件约定的命名。报告包含：目标结果、核心指标、渠道贡献、商品贡献、推广效率、售后风险和下周期计划。页面须标注数据来源、数据周期、调用模块、记录数、实际 MCP 调用次数和报错次数；阻断时不得生成 HTML。

报告必须复制 [assets/template.html](assets/template.html) 骨架生成，只替换 `{{占位符}}`，禁止改 CSS/章节壳，禁止自由生成 HTML。版式硬性契约：
- **目标结果**：必须落成模板的三块色区（`.goal-lead` 一句话结论 + `.factor-grid` 三因子色块 + `.goal-panels` 增长/损失/结构三色面板），禁止塞进单个 `<p>` 用 `<br>`/`<br><br>` 堆叠、禁止内联 `style` 改字号或颜色；涨跌数值统一用 `<span class="pos">`（正/绿）或 `<span class="neg">`（负/红）包裹。
- **商品名副行**：商品/推广/计划表内的商品名一律用 `<span class="sub">…</span>`，禁止内联 `style` 写 `font-size`/`color`。
- **表格防超长与并列失衡**：推广效率按消耗降序（超过 20 行取 Top20）、商品贡献每侧最多 10 行；推广效率与下周期计划外层容器保留 `class="tbl-wrap tall"`（固定高度内滚 + 表头吸顶）；渠道/商品贡献的并列 `.cols` 已设 `align-items:start` 且内含固定高度滚动，两侧行数不等时不得拉伸留白，也不得移除滚动容器。

## 能力边界（必须如实告知用户）
- 没有操作记录时，只能判断指标变化，不能证明变化由某次标题、主图或详情调整造成。
- 没有市场和竞品数据时，不能区分店铺动作与行业共同变化。
- 没有商品360数据时，不能解释单品内部哪个模块导致变化。

## 需补齐字段（补齐后可增加动作效果、市场对照、竞品对照和单品问题解释）
经营动作记录、商品标题版本记录、商品主图与详情版本记录、商品360诊断字段（趋势/SKU/四级流量/详情/退款）、市场与竞争字段。补齐后完整链路：读取上周期行动 → 建立优化前基线 → 对比优化后结果 → 对照市场与竞品 → 下钻商品360 → 判断动作有效性 → 输出继续、扩大、调整和停止四类决策 → 生成下一周期计划。

## 资源使用说明
- **取数前**：读取 [references/data-sources.md](references/data-sources.md)，按 compareRange 一次取本期+对比期的映射选择工具，核对日期格式差异（yyyyMMdd vs yyyy-MM-dd）与近似覆盖模块。
- **分析前**：读取 [references/analysis-rules.md](references/analysis-rules.md)，按两期分层规则（增长/损失/新增/流失/平稳）与下周期四类任务清单规则执行。
- **计算执行**：运行 `python3 .claude/skills/qianniu-store-review/scripts/periodic_review.py <input.json> <output.json>`（无网络访问、确定性输出；输入结构见脚本头部说明），输出分层结果、汇总结论与任务清单。
- **页面生成**：复制 [assets/template.html](assets/template.html)，注入脚本输出与真实数据，生成《经营复盘助手报告》；数据来源与口径说明区块不得删除。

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
