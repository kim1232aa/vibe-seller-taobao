---
name: qianniu-store-campaign
displayName: 店铺运营活动全周期复盘
name_en: store-operations-campaign-monitor-review
version: 1.0.2
description: 大促与营销活动的实时监控和事后复盘，区分活动增量与日常自然增长。Use when 用户提到 618/双11/大促/活动复盘/预热/预售/返场，或问"这次活动的增长是活动带来的还是自然增长/目标达成了吗/哪个阶段掉速/下次活动怎么打"。按活动时间窗聚合流量、交易、商品、推广与售后数据，输出《活动时间窗复盘》HTML 页面，含增量测算与下次行动清单。
description_en: "Campaign and mega-sale retrospective for Taobao/Tmall stores: split the campaign window into warm-up, pre-sale, official and encore phases, compare targets with actuals, separate campaign increment from organic growth, and output channel/item contributions and next-campaign actions in an HTML report."
description_zh: 大促与营销活动的实时监控和事后复盘，区分活动增量与日常自然增长。Use when 用户提到 618/双11/大促/活动复盘/预热/预售/返场，或问"这次活动的增长是活动带来的还是自然增长/目标达成了吗/哪个阶段掉速/下次活动怎么打"。按活动时间窗聚合流量、交易、商品、推广与售后数据，输出《活动时间窗复盘》HTML 页面，含增量测算与下次行动清单。
user-invocable: true
argument-hint: 复盘今年618活动，对比活动前20天的日常表现
argument-hint-en: Review this year's 618 campaign vs the 20 days of daily performance before it
requires: [qianniu-shared]
allowed-tools: Bash(browser-use:*)
---

> 本项目取数：优先使用 `qianniu-sycm` 的浏览器采集，或用户上传的生意参谋/万相台报表；千问「淘宝天猫商家端」MCP 未内置，下文工具 ID 仅作字段与参数口径参考，按“无连接器时的默认行为”执行。

# 活动全周期复盘

按活动时间窗（预热/预售/正式/返场）聚合数据，比较目标与实际，识别真正增量与透支效应。

## 调用前提

由用户提供或确认：

- 活动起止时间
- 阶段划分：预热 / 预售 / 正式 / 返场
- 活动目标（GMV、新客数等）

缺少以上信息时先向用户询问，不擅自假设时间窗。

## 数据模块

取数字段清单见 [references/modules.md](references/modules.md)，工具映射、参数白名单和失败处置见 [references/data-sources.md](references/data-sources.md)，共 7 个模块：

- **首页—数据概览**：支付、复购、意向、售后与推广花费全景
- **交易—实时动态** / **交易—交易总览**：实时成交与终端口径的交易趋势及增长率
- **流量—流量看板&店铺来源**：各来源流量、意向、成交与广告/种草指标
- **商品—商品排行—全部商品 / 推广商品**：商品贡献与推广效率
- **自助分析—公共空间—取数报表**：自定义时间窗聚合（跨阶段对比优先用此模块）

## 数据获取顺序与 MCP 调用计划

总体顺序：活动口径确认 → 首页/交易周期聚合 → 逐日趋势 → 来源概览与渠道树 → 商品排行与推广排行 → 售后/店铺绩效 → 分析输出。

本项目**不内置**千问「淘宝天猫商家端」MCP；取数优先使用 `qianniu-sycm` 浏览器采集或用户上传报表，按“无连接器时的默认行为”执行。下文 Qwen 工具 ID 仅作字段与参数口径参考。**工具稳定性规则（强制）**：下列已验证工具 ID 失效（工具集升级变更）时，以描述关键词（如"首页指标""流量看板""商品排行""渠道树""实时"）**仅在该 MCP 的工具列表内**匹配同类工具后使用，不得改用其他来源；该 MCP 未连接、或仍无法确认工具时，走无连接器降级行为，不得臆造工具 ID、参数或数据。已验证的工具映射：

- 首页支付、意向、履约售后周期聚合：`openAtpSycmShopOverviewQuery`。
- 自定义周期流量趋势：`openAtpSycmCustomTrafficDashboardTrendQuery`；来源概览：`openAtpSycmCustomTrafficSourceOverviewQuery`；来源渠道树：`openAtpSycmCustomTrafficChannelTreeQuery`。
- 商品排行自定义对比：`openAtpSycmCustomDistinctItemRankingQuery`；推广商品自定义对比：`openAtpSycmCustomPromotedItemQuery`。
- 万相台账户按日报表：`openAtpUniversalBpAccountMarketingReportQuery`；店铺绩效汇总：`openAtpSycmShopPerformanceSummaryQuery`。
- 日粒度来源渠道树 `openAtpSycmOfflinePlatformTrafficChannelTreeQuery` 仅作口径明确的单日补充，不得静默替代自定义周期渠道树。

MCP 调用纪律（强制）：

- 「淘宝天猫商家端」MCP 必须逐条串行：任意时刻最多 1 条请求，上一条返回并完成状态、核心字段、记录数和分页校验后才能发下一条；“批量取数”只表示单请求承载多个指标，不等于并行调用。
- 每次调用记录工具、完整参数、日期范围、状态/错误码、实际记录数、total/分页状态和重试原因。默认总预算 6–10 次；不得用并发、探测性参数或逐日循环规避预算。
- `openAtpSycmCustomTrafficChannelTreeQuery` 固定 `dateType=compareRange, pageType=item, flowBizType=classic, orderBy=uv, order=desc`；禁止 `pageType=all` 或 `flowBizType=all/qzt`。
- `openAtpSycmCustomDistinctItemRankingQuery` 固定 `dateType=compareRange, orderBy=itmUv, order=desc, pageSize=10`；禁止 `orderBy=payAmt/alipayDirAmt/uv`，分页大小只允许 10，不试探 15/50/100 等其他值。
- `openAtpSycmCustomTrafficDashboardTrendQuery` 不得把活动期、基线期和活动后观察期拼成一个超长查询。先按活动期与用户确认的日常基线取数；活动后观察窗另取。两段天数不同时只比较日均值并标注口径。若已验证参数仍返回空，先以完全相同参数串行重试 1 次；仍为空时才按预热/预售/正式/返场拆分，并为各阶段选择等长对比窗口，且一次只改变日期范围。
- 返回 4200 时按参数错误处理，不得用其他未验证排序键或分页大小继续试探；`success=true` 但空数组时依次核对工具匹配、日期范围、`pageType/flowBizType`、排序与分页。一次诊断只改变一个变量，避免把参数错误误判为 MCP 瞬时故障。
- 首页、趋势、渠道树或商品排行任一核心模块在使用已验证参数后仍失败/为空时，阻断 HTML 并报告；不得用单日快照或推广展现排行冒充跨周期渠道/商品贡献。只有非核心模块允许降级，且必须在报告中注明缺失模块、替代口径和结论影响。

**分段取数原则**：
- **能一次取到就绝不拆开循环**——目标窗口若落在单次调用上限内，必须一次取回，禁止无谓拆分/逐日循环，以减少 MCP 调用次数与服务器负载（连续高频同类调用会触发网关频控，逐日循环即属此列）。
- **确需更长窗口时放行分段**——当用户要求的窗口超过单次上限（如"近 90 天 vs 前 90 天"）且无法一次取到时，允许把每个窗口按等长分段（如 90 天 = 3×30 天）**串行**累加取回（一次 1 个请求，不得并行），但必须遵守：① 金额类指标分段累加为准确值；② 买家数 / 访客数 / UV 等**去重指标分段累加是"人次"口径**（跨段重复购买或访问的同一人会被重复计入），必须在口径说明里标注、不得当作去重人数使用；③ 优先用环比字段（如 `cycleCrc`）反推对比段绝对值（对比段 = 当期 ÷ (1+环比)）以进一步减少调用次数；④ 仅支持短窗口（≤30/31 天）的趋势 / 商品排行等接口不强行凑长窗口，用最近可用窗口快照并如实标注（如商品层取近 30 天 Top 榜）。
- **红线不变**：不得把 MCP 空结果解释为"没有相关数据"、不得生成 Demo、不得臆造工具 / 参数 / 数据。

## 复盘 SOP

1. 按时间窗拆分阶段：预热、预售、正式、返场分别聚合。
2. 比较目标与实际：各阶段 GMV、买家数、转化率达成率。
3. 分析流量、商品、新客和退款各自对增长的贡献。
4. 与历史活动（及日常基线）横向比较：剔除日常自然增长，估算活动增量。
5. 识别透支效应：预售/正式期爆发但返场后回落幅度、老客复购前置程度。
6. 输出下一次活动策略与行动清单。

## 增量测算口径

- 增量 = 活动期实际 − 同长度日常基线（取活动前正常周期日均 × 天数）。
- 明确区分三类数字：**实际结果**（平台数据）、**历史对比**（同类活动）、**增量估算**（按上述口径推算），页面须标注计算方法。

## HTML 输出

版式硬性约束（禁止“轮播式”报告）：
- 静态单页平铺：禁止全屏 hero 首屏（min-height:100vh/88vh 等大标题占屏区）、滚动进度条、滚动触发显现动画（.reveal 类）、分页轮播/滑动切换；全部内容一次性平铺，仅靠页面原生滚动浏览。
- 依赖白名单：图表仅允许 ECharts CDN；禁止 Tailwind/Bootstrap 等 CSS 框架 CDN，禁止 GSAP/ScrollTrigger/Swiper 等动效轮播库，禁止引入在线字体。
- 字体阶梯：h1 24px、章节标题 17px、正文 14px、表格 13px、辅助说明 12px；全文禁止使用超过 28px 的字号。
- 亮色浅底 + 每报告一个主色系；禁止暗色（深底浅字）主题。
- 统计周期置于开头大标题正下方；页脚固定为「生成时间 + 数据来源 + 统计周期」。
- 表格防溢出：所有表格包裹在带滚动的容器内（如 .tbl-wrap{max-height:420px;overflow:auto}，表头 sticky）；white-space:nowrap 仅用于表头与数值短列，长文本列必须允许换行，禁止对 td 全局 nowrap；长文本单元格 vertical-align:top。

生成《活动时间窗复盘》单文件 HTML：必须复制 [assets/template.html](assets/template.html) 骨架模板后填充 {{占位符}} 生成（CSS、章节结构与图表脚手架已锁定，禁止修改样式与布局；图表容器内预置的静态降级内容不得删除，ECharts CDN 失败时保持可见；某图数据全 0 时删除对应 mk() 行），默认保存为 `output/qianniu-store-campaign.html`；只有目标文件已经存在且必须保留旧报告，或用户明确要求区分多次运行时，才追加 `-YYYYMMDD` 日期标识。禁止首次运行预先追加日期，也禁止 `index.html`、`*-demo.html` 等不符合专家套件约定的命名。报告包含：

1. 预热/预售/正式/返场阶段趋势
2. 目标达成情况
3. 支付与意向指标（流量、加购收藏、转化）
4. 推广花费结构（关键词推广、精准人群、智能场景、全站推广、淘宝客）
5. 商品与渠道贡献排行
6. 售后风险（退款率、纠纷、物流时效）
7. 下一次活动行动清单

所有增量测算结果须明确标注计算方法；数据缺失的模块标注"数据待接入"，不虚构数值。

## 无连接器时的默认行为

- 「淘宝天猫商家端」MCP 不可用（未连接、无匹配工具或调用明确失败）时，本 Skill 仍可执行：请用户上传对应日期的生意参谋、万相台导出 Excel/CSV 报表，按 [references/modules.md](references/modules.md) 的字段清单与 [references/data-sources.md](references/data-sources.md) 的口径解析后走同一分析 SOP。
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
