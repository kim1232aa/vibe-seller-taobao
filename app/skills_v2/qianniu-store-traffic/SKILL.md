---
name: qianniu-store-traffic
displayName: 店铺运营流量优化助手
name_en: store-operations-store-traffic-analysis
version: 1.0.2
description: 淘宝/天猫流量优化助手。基于生意参谋流量看板与店铺来源（一二三级来源、访客、浏览量、收藏加购、跳失率、下单支付转化、UV价值、种草指标）和商品排行全部商品的商品级搜索引导指标，拆解流量来源增减、计算流量变化对支付金额的影响、识别搜索引导访客下降和搜索访客高但转化偏弱的商品，输出流量恢复优先级和重点商品清单，生成《流量优化助手报告》HTML 页面。Use when 用户说 最近流量为什么变化/哪些商品搜索承接有问题/流量下降怎么办/后续优化哪些方向/流量优化助手。
description_en: "Traffic decline diagnosis for Taobao/Tmall stores: attribute visitor and GMV changes to traffic sources, locate items with weak search capture, and output a traffic recovery priority list with an HTML report."
description_zh: 淘宝/天猫流量优化助手。基于生意参谋流量看板与店铺来源（一二三级来源、访客、浏览量、收藏加购、跳失率、下单支付转化、UV价值、种草指标）和商品排行全部商品的商品级搜索引导指标，拆解流量来源增减、计算流量变化对支付金额的影响、识别搜索引导访客下降和搜索访客高但转化偏弱的商品，输出流量恢复优先级和重点商品清单，生成《流量优化助手报告》HTML 页面。Use when 用户说 最近流量为什么变化/哪些商品搜索承接有问题/流量下降怎么办/后续优化哪些方向/流量优化助手。
user-invocable: true
argument-hint: 对比最近7天和前7天的全店流量，找出流量损失来源和受影响商品
argument-hint-en: Compare store-wide traffic of the last 7 days vs the prior 7 days; find traffic loss sources and affected items
requires: [qianniu-shared]
allowed-tools: Bash(browser-use:*)
---

> 本项目取数：优先使用 `qianniu-sycm` 的浏览器采集，或用户上传的生意参谋/万相台报表；千问「淘宝天猫商家端」MCP 未内置，下文工具 ID 仅作字段与参数口径参考，按“无连接器时的默认行为”执行。

# 流量优化助手

## 用户问题与触发场景
- 用户问题："最近流量为什么变化？哪些商品的搜索承接有问题？后续应该优化哪些方向？"
- 适用时机：店铺访客下降、搜索流量变化、商品搜索转化偏低、换季上新和市场机会判断时。

## 数据模块与字段
| 模块 | 调用目的 | 关键字段 |
| --- | --- | --- |
| 流量—流量看板与店铺来源 | 来源级流量与转化拆解 | 终端、流量来源、来源明细、一级/二级/三级来源、访客数及变化/环比、新访客及变化、浏览量及变化、人均浏览量及变化、收藏商品买家数及变化、加购人数及变化、跳失率及变化、下单金额/买家数/转化率及变化、支付金额/买家数/转化率及变化、客单价及变化、UV价值及变化、直接支付买家数、收藏商品-支付买家数、粉丝支付买家数、加购商品-支付买家数、引导店铺页访客数及变化、关注店铺买家数及变化、收藏人数及变化、广告成交金额及变化、广告点击量及变化、引导短视频访客数、引导商品访客数、种草成交人数、种草成交金额 |
| 商品—商品排行—全部商品 | 商品级搜索承接识别 | 商品ID、商品名称、商品访客数、支付金额、商品支付转化率、商品浏览量、平均停留时长、商品详情页跳出率、商品收藏人数、商品加购人数、商品加购件数、搜索引导支付转化率、搜索引导访客数、搜索引导支付买家数 |

## 数据获取顺序与 MCP 调用计划
顺序：流量看板概览（确定总体变化）→ 来源渠道树（一/二/三级来源拆解）→ 全部商品排行（受影响商品与搜索承接）→ 分析输出。

本项目**不内置**千问「淘宝天猫商家端」MCP；取数优先使用 `qianniu-sycm` 浏览器采集或用户上传报表，按“无连接器时的默认行为”执行。下文 Qwen 工具 ID 仅作字段与参数口径参考。**工具稳定性规则（强制）**：下列已验证工具 ID 失效（工具集升级变更）时，以描述关键词（如"首页指标""流量看板""商品排行""渠道树""实时"）**仅在该 MCP 的工具列表内**匹配同类工具后使用，不得改用其他来源；该 MCP 未连接、或仍无法确认工具时，走无连接器降级行为，不得臆造工具 ID、参数或数据。已验证的工具映射：
- 流量看板主指标概览/趋势：`openAtpSycmTrafficDashboardOverviewQuery`（概览，支持 day/week/month/recent7/recent30）、`openAtpSycmTrafficDashboardTrendQuery`（逐日趋势，一次取全周期序列）；自定义对比周期（不去重，仅无线端）`openAtpSycmCustomTrafficDashboardOverviewQuery`/`openAtpSycmCustomTrafficDashboardTrendQuery`。
- 流量来源构成概览：`openAtpSycmOfflineTrafficSourceOverviewQuery`（离线日概览）、`openAtpSycmCustomTrafficSourceOverviewQuery`（自定义区间概览）。
- 来源渠道树（含递归子渠道）：`openAtpSycmOfflinePlatformTrafficChannelTreeQuery`（离线）、`openAtpSycmCustomTrafficChannelTreeQuery`（自定义周期不去重）。
- 全部商品排行：`openAtpSycmOfflineItemRankingQuery`（itemId 可选过滤，recent7/recent30）；自定义对比 `openAtpSycmCustomDistinctItemRankingQuery`。

MCP 调用纪律（强制）：
- 「淘宝天猫商家端」MCP 串行执行：任意时刻最多 1 条请求，上一条返回并校验后才能发下一条。
- 趋势数据必须用趋势工具一次取全，禁止逐日循环；来源树用一次渠道树调用递归取全，禁止逐级循环；商品数小于最大 pageSize 时单页取完。
- MCP 失败、空结果、零记录或核心字段缺失：先诊断（工具匹配→日期类型→终端/过滤→分页→字段映射），证实为调用设计错误才修复后串行完整重跑 1 次；否则阻断并报告。真 0 与缺失严格区分，禁止伪造数据。
- 已验证参数约束：`openAtpSycmCustomTrafficChannelTreeQuery` 自定义周期渠道树固定使用 `pageType=item, flowBizType=classic, orderBy=uv, order=desc`；禁止 `pageType=all`，该值会返回空数组。
- 已验证参数约束：商品排行使用字段名 `itmUv`，不得使用 `uv`。`openAtpSycmCustomDistinctItemRankingQuery compareRange` 固定 `orderBy=itmUv, pageSize=10`；禁止 `orderBy=uv` 或 `pageSize=100`。`openAtpSycmOfflineItemRankingQuery recent7/recent30` 使用 `orderBy=itmUv`，单页 `pageSize` 不超过 20。

**分段取数原则**：
- **能一次取到就绝不拆开循环**——目标窗口若落在单次调用上限内，必须一次取回，禁止无谓拆分/逐日循环，以减少 MCP 调用次数与服务器负载（连续高频同类调用会触发网关频控，逐日循环即属此列）。
- **确需更长窗口时放行分段**——当用户要求的窗口超过单次上限（如"近 90 天 vs 前 90 天"）且无法一次取到时，允许把每个窗口按等长分段（如 90 天 = 3×30 天）**串行**累加取回（一次 1 个请求，不得并行），但必须遵守：① 金额类指标分段累加为准确值；② 买家数 / 访客数 / UV 等**去重指标分段累加是"人次"口径**（跨段重复购买或访问的同一人会被重复计入），必须在口径说明里标注、不得当作去重人数使用；③ 优先用环比字段（如 `cycleCrc`）反推对比段绝对值（对比段 = 当期 ÷ (1+环比)）以进一步减少调用次数；④ 仅支持短窗口（≤30/31 天）的趋势 / 商品排行等接口不强行凑长窗口，用最近可用窗口快照并如实标注（如商品层取近 30 天 Top 榜）。
- **红线不变**：不得把 MCP 空结果解释为"没有相关数据"、不得生成 Demo、不得臆造工具 / 参数 / 数据。

## 分析 SOP
1. 拆解一级、二级和三级来源，计算各来源的访客、支付金额和支付转化变化。
2. 定位流量损失来源，量化流量变化对支付金额的影响（ΔGMV ≈ Δ访客 × 支付转化率 × 客单价，按来源分别计算）。
3. 查看受影响商品（访客下降明显的商品）。
4. 使用商品级搜索引导指标识别搜索承接偏弱商品：搜索引导访客数高但搜索引导支付转化率偏低的商品。
5. 输出流量恢复优先级和重点商品清单。

## 输出要求
仅当必要数据非空且本次运行 MCP 报错为 0 时生成 `output/qianniu-store-traffic.html`《流量优化助手报告》；只有目标文件已经存在且必须保留旧报告，或用户明确要求区分多次运行时，才追加 `-YYYYMMDD` 日期标识。禁止首次运行预先追加日期，也禁止 `index.html`、`*-demo.html` 等不符合专家套件约定的命名。报告包含：流量来源树、流量损失贡献、受影响商品、商品搜索承接排行和流量恢复动作。页面须标注数据来源、数据周期、调用模块、记录数、实际 MCP 调用次数和报错次数；阻断时不得生成 HTML。

## 能力边界（必须如实告知用户）
- 不能回答"具体优化哪个词"。
- 不能输出标题增加词、删除词和词序调整方案。
- 不能判断某个关键词是否来自市场趋势或竞品动作。
- 不能比较竞品商品和竞店的流量、支付及入店词变化。

## 需补齐字段（补齐后支持追加）
市场—搜索排行（当前接入清单标记"暂不开放"，运行时须确认开放状态，未开放则保持阻断口径）、市场—市场排行、市场—竞争监控（竞品商品/竞店）、市场—竞品分析—来源渠道—入店搜索词、市场—竞店分析、商品标题版本记录。字段补齐后完整链路：店铺流量来源变化 → 商品搜索承接 → 市场趋势词与核心词 → 竞品入店搜索词 → 本店商品标题匹配 → 输出机会词、标题补充词、标题删除词、目标商品和复盘指标。

## 资源使用说明
- **取数前**：读取 [references/data-sources.md](references/data-sources.md)，按"数据需求→工具"映射选择概览/趋势/渠道树工具，核对终端与去重口径、compareRange 参数与批量网关分组。
- **分析前**：读取 [references/analysis-rules.md](references/analysis-rules.md)，按来源 GMV 影响近似公式、逐层下钻规则、搜索承接判断规则与恢复优先级规则执行。
- **计算执行**：运行 `python3 .claude/skills/qianniu-store-traffic/scripts/traffic_attribution.py <input.json> <output.json>`（无网络访问、确定性输出；输入结构见脚本头部说明），输出来源排行、下钻层级、搜索承接清单与恢复优先级。
- **页面生成**：复制 [assets/template.html](assets/template.html)，注入脚本输出与真实数据，生成《流量优化助手报告》；数据来源与口径说明区块不得删除。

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
