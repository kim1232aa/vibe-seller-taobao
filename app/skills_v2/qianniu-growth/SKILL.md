---
name: qianniu-growth
description: "淘宝/天猫千牛店铺获客增长全流程技能。覆盖 Phase 0 店铺诊断与质量分全景审计、Phase 1 标题重写（60 字节六段式 + ≤15 汉字导购标题）/必填属性补全（消除流量受限根因）/免拍摄 1080x1080 商品轮播视频、Phase 2 逛逛内容运营与光合审核避坑/详情页 FAQ/站外与站内千问 AI 搜索 GEO 优化/B2B 高客单打法、Phase 3 千牛商品管家 + CDP (`browser-use`) 主通道 + bsk 扩展辅助通道 + 批量补词 SOP + TOP API 资质边界（官方限公司主体+天猫，C 店走长期降级主线）、Phase 4 每周复盘。内置跨平台校验/解析/视频生成脚本。构建在 qianniu-shared 之上。English triggers: grow my Taobao shop, rewrite Qianniu titles, fill required attributes, audit quality score / fuyou score, Taobao AI search GEO, Guanghe content, batch-edit Qianniu products, Taobao C-shop growth."
allowed-tools: Bash(browser-use:*)
requires: [qianniu-shared]
---

# 千牛店铺获客增长（Taobao / Tmall Shop Growth）

先加载 `qianniu-shared` 技能（负责扫码/滑块人工登录、确认当前登录 `店铺名:子账号名` 与绑定店铺一致、关推广弹窗、SSO 跨站导航、每店下载目录及 GB18030 CSV 解码）以及 `browser-harness` 技能（`browser-use` 0.13 heredoc 浏览器驱动接口）。

当用户要求“优化淘宝店 / 提自然流量 / 改标题 / 补必填属性 / 查质量分与扶优分 / 补商品视频 / 做逛逛与千问 GEO / 店铺诊断”时，按本技能的五阶段闭环执行。

## 六条黄金护栏（每次必守，先于一切流程）

1. **绝不修改钱袋子字段**：严禁修改价格、库存、SKU 规格表、运费模板（除非用户逐项明确授权）；非实物链接（运费补差/赠品/专拍）永不进自动化队列。
2. **眼见为实 + 重载回读**：每件商品必须确认落地 `item.upload.taobao.com/sell/v2/success.htm`（含「商品提交成功」字样）**并重载编辑页回读字段真值**才算完成；绝不轻信口头“改好了”或未提交的 60 字节计数器显示。
3. **台账驱动**：动工前先建/读商品台账（`item_id`、旧标题、新标题、导购标题、基础分、扶优分、问题标记、属性补全项、视频状态、状态、更新时间），每完成一件立刻写回，中断后从台账续跑。
4. **异常即停**：同一操作连续失败 2 次立即停手，保存 DOM 状态与截图现场向用户汇报，不盲目重试硬闯；绝不强杀浏览器进程（会清空内存态登录 Cookie）。
5. **严格优先级**：补必填属性（消除「流量受限」根因）> 改标题（60 字节六段式 + 导购标题）> 补商品视频（扶优 67 分清零）> 改详情页表格与 FAQ。
6. **止损即判人工**：无法展开的折叠属性、详情页 FAQ 粘贴失败、「问大家」与评价管理（仅千牛客户端可达）、详情页失效图模块删除——同一项试 2 次不成就判人工并写入台账，不消耗时间死磕（边界表见 `references/05-automation.md`）。

## 五阶段工作流总览

```
Phase 0 诊断与审计 ──→ Phase 1 商品提分 ──→ Phase 2 内容与 GEO ──→ Phase 3 批量自动化
 (体检 + 质量分基线)    (属性+标题+视频, 最高ROI)   (逛逛/FAQ/千问/B2B)    (管家+CDP+SOP+API边界)
                                  ↘ Phase 4 每周复盘（生意参谋三指标 + 48h 质量分 diff 回流）
```

### Phase 0 · 店铺诊断与质量分全景审计

- 按 [references/01-diagnosis.md](references/01-diagnosis.md) 检查体验分四维、店铺基建、商品结构与联系方式，产出《店铺体检报告》与初始《商品台账》。
- 按 [references/13-quality-score-audit.md](references/13-quality-score-audit.md) 扫描 `SellManage/on_sale` 全店基础分/扶优分，调用 `.claude/skills/qianniu-growth/scripts/quality_score_parser.py` 自动分类：`base_score < 100`（必填字段/主图）、`fuyou_score == 67`（高概率缺少商品视频）、`nc`（新品未覆盖，暂不修），直接生成台账与基线 JSON。

### Phase 1 · 商品提分（最高 ROI，先做高价值/低分商品）

- **1A 标题重写**：按 [references/02-title-optimization.md](references/02-title-optimization.md) 执行 60 字节六段式公式（汉字=2、ASCII=1，目标 55~58 字节，核心词在前 16 汉字内）并补齐导购标题（≤15 汉字 / 30 字节）。提交前必须跑 `.claude/skills/qianniu-growth/scripts/title_validator.py`。
- **1B 必填属性补全**：按 [references/03-attributes.md](references/03-attributes.md) 清零编辑页左侧「优化建议」红色 `错误(N)`，采纳「商品属性信息更新确定」AI 推荐弹窗，消除「流量受限」。
- **1C 免拍摄商品视频**：对扶优 67 分或成功页挂「缺少商品视频」的商品，按 [references/07-product-video.md](references/07-product-video.md) 与 [references/10-bsk-channel.md](references/10-bsk-channel.md) §9 执行：用 `.claude/skills/qianniu-growth/scripts/video_carousel.py` 生成 **1080×1080 + CRF 17 + 2.5M 码率、头帧为完整白底产品图** 的无声轮播 MP4，再通过 **CDP 通道**上传素材库并**绑定后同脚本无缝点击提交**。

单件闭环：

```
商品质量分页（按商品ID/品名筛选，点行内"编辑商品/立即优化"进 v2 编辑页）
→ 校验真实标题/类目/SKU（防台账串行）→ Esc 关提示浮层 → 切"基本信息"
→ 用 title_validator.py 校验新标题与导购标题 → 补必填属性（有 AI 推荐弹窗直接采纳）
→ 缺视频的走 1080x1080 轮播生成 + CDP 绑定 → 提交并确认 success.htm
→ 重载编辑页回读真值 → 用 quality_score_parser.py ledger-upsert 写回台账
```

### Phase 2 · 内容获客与站内外 GEO

- 按 [references/04-content-traffic.md](references/04-content-traffic.md) 推进四条线：逛逛科普（4:3:2:1 轮换）→ 详情页参数表与 FAQ（每条 134~167 字独立成块）→ 站外 GEO 长文（知乎/百家号）→ 问大家/评价（人工维护）。
- 站内千问 AI 购物助手优化见 [references/08-geo-qianwen.md](references/08-geo-qianwen.md)（⛔ 红线：跨一级类目修改会导致近 30 天销量清零，老链接不动、另发新链）。
- 逛逛图文被秒拒或提示「营销信息过重 / 基础美观不达标」时，按 [references/09-guanghe-review-lessons.md](references/09-guanghe-review-lessons.md) 清理营销话术、改程序渲染无水印知识图表；全干净仍秒拒先查账号异常状态，不浪费有限编辑机会。
- B2B 高客单类目打法见 [references/06-b2b-playbook.md](references/06-b2b-playbook.md)，通用文案与日历模板见 [references/templates.md](references/templates.md)。

### Phase 3 · 批量自动化与通道边界

- 通道优先级：**千牛商品管家（官方批量）> CDP 直连（`browser-use` heredoc / Playwright `connectOverCDP`）> `bsk` 扩展通道（只读巡检/跨 iframe 快照/导购标题兜底）> 浏览器 Agent + 视觉复核 > 定时任务**，详见 [references/05-automation.md](references/05-automation.md) 与 [references/10-bsk-channel.md](references/10-bsk-channel.md)。
- 批量标题补词采用两轮结构化评审 + PRE/FILL/POST 三态安全闸，详见 [references/11-batch-title-jev-sop.md](references/11-batch-title-jev-sop.md)。
- 订单筛查、竞品只读监控、运营日报、客服知识库与 TOP API 资质核查见 [references/12-top-api-channel.md](references/12-top-api-channel.md)：⚠️ 官方现行标准限**公司主体 + 天猫卖家**，淘宝 C 店不支持自研 TOP API 接入，C 店直接采用该篇的「C 店长期打法」。

### Phase 4 · 每周复盘与 48h 质量分回归

- 在生意参谋（`sycm.taobao.com`）追踪三个核心指标：**自然搜索访客、商品质量分/扶优分均值、询盘转化率**。
- 批量改动 48 小时后重抓 `SellManage/on_sale`，用 `.claude/skills/qianniu-growth/scripts/quality_score_parser.py diff` 对比基线 JSON，将回退或掉分商品重新回填 Phase 1 队列。

## 跨平台辅助脚本（macOS / Linux / Windows 通用）

所有脚本均在共享 venv 中运行，命令**必须**使用同步后的完整相对路径 `.claude/skills/qianniu-growth/scripts/<file>.py`：

```bash
# 1. 校验 60 字节标题 + 六段覆盖 + ≤15 汉字导购标题
python3 .claude/skills/qianniu-growth/scripts/title_validator.py check \
  "小型旋转蒸发仪电动升降MODEL-2000/3000实验室减压蒸馏浓缩" \
  --core "旋转蒸发仪" --guide "旋转蒸发仪MODEL系列 电动升降"

# 2. 组合六段式标题并校验
python3 .claude/skills/qianniu-growth/scripts/title_validator.py compose \
  --core "不锈钢卡箍" --model "DN50" --material "304不锈钢" \
  --scene "实验室" --category "玻璃反应釜" --accessory "快装紧固配件"

# 3. 解析 SellManage on_sale 文本、标记扶优67缺视频并导出台账
python3 .claude/skills/qianniu-growth/scripts/quality_score_parser.py parse \
  on_sale_dump.txt --out-json scores_baseline.json --out-md ledger.md

# 4. 48 小时复查对比基线（有回退时返回非零退出码）
python3 .claude/skills/qianniu-growth/scripts/quality_score_parser.py diff \
  scores_baseline.json scores_after.json

# 5. 更新单件商品台账记录（支持 .md 与 .csv）
python3 .claude/skills/qianniu-growth/scripts/quality_score_parser.py ledger-upsert \
  ledger.md --item-id 100000000001 --status done --video-status uploaded

# 6. 生成 1080x1080 CRF17 2.5M 免拍摄商品轮播视频（自动发现跨平台 CJK 字体与 ffmpeg）
python3 .claude/skills/qianniu-growth/scripts/video_carousel.py --check-env
python3 .claude/skills/qianniu-growth/scripts/video_carousel.py \
  main_01.jpg main_02.jpg -o 100000000001.mp4
```

## 症状 → 动作速查表

| 症状 | 第一动作 | 详见 |
|---|---|---|
| 成功页提示「流量受限」或编辑页红色 `错误(N)` | 逐条补齐必填商品属性与 SKU 属性；采纳 AI 推荐属性弹窗 | [03-attributes.md](references/03-attributes.md) |
| 搜索访客低、标题过短或含空格标点 | 按 60 字节六段式重写，用 `title_validator.py` 验字节与前 16 字 | [02-title-optimization.md](references/02-title-optimization.md) |
| 手机推荐流不展示 | 补齐导购标题（≤15 汉字 / 30 字节） | [02-title-optimization.md](references/02-title-optimization.md) |
| 扶优分 67 或成功页挂「缺少商品视频」 | `video_carousel.py` 生成 1080×1080 CRF17 2.5M 轮播 + CDP 绑定并立即提交 | [07-product-video.md](references/07-product-video.md) / [10-bsk-channel.md](references/10-bsk-channel.md) / [13-quality-score-audit.md](references/13-quality-score-audit.md) |
| 巡检报「第一张主图无商品主体/文案遮挡」 | 下载原图裁剪产品主体白底 800×800 重传主图 | [10-bsk-channel.md](references/10-bsk-channel.md) |
| 逛逛图文被秒拒（营销过重/牛皮癣/低质 AI） | 正文清至纯知识、改 PIL 渲染知识图；全干净仍秒拒先查账号状态 | [09-guanghe-review-lessons.md](references/09-guanghe-review-lessons.md) |
| 千问 AI 搜索推荐里没你 / 想被摘引 | 标题吃需求词 chips + 可摘引短语独立成行 + FAQ 每条 134~167 字 | [08-geo-qianwen.md](references/08-geo-qianwen.md) |
| 商品挂错类目想修改 | ⛔ 停：跨一级类目=近 30 天销量清零；老链不动、另发新链挂正确类目 | [08-geo-qianwen.md](references/08-geo-qianwen.md) |
| 高客单商品无询盘 | 升级 B2B 技术文档式详情页 + 客服 3 分钟首响 + 站外型号长文 | [04-content-traffic.md](references/04-content-traffic.md) / [06-b2b-playbook.md](references/06-b2b-playbook.md) / [templates.md](references/templates.md) |
| 全店手动改不过来 / 需全店质量分盘点 | `quality_score_parser.py` 建基线 + 商品管家 / CDP 批量 + 两轮安全闸 | [05-automation.md](references/05-automation.md) / [11-batch-title-jev-sop.md](references/11-batch-title-jev-sop.md) / [13-quality-score-audit.md](references/13-quality-score-audit.md) |
| 要订单筛查/竞品监控/日报/7×24 客服 | ⚠️ C 店不可走自研 TOP API（限公司主体+天猫），用 C 店长期打法；天猫店只开只读接口 | [12-top-api-channel.md](references/12-top-api-channel.md) |
| 服务保障分偏低 | 人工提升旺旺首响速度（目标 3 分钟内）与售后处理 | [01-diagnosis.md](references/01-diagnosis.md) |

## 参考文档索引

| 文件 | 覆盖主题 |
|---|---|
| [references/01-diagnosis.md](references/01-diagnosis.md) | Phase 0：体验分四维、店铺基建、商品结构体检、台账模板 |
| [references/02-title-optimization.md](references/02-title-optimization.md) | Phase 1A：60 字节六段式标题公式、导购标题、错词双写、校验脚本 |
| [references/03-attributes.md](references/03-attributes.md) | Phase 1B：必填属性补全、AI 推荐属性弹窗、消除「流量受限」 |
| [references/04-content-traffic.md](references/04-content-traffic.md) | Phase 2：逛逛 4:3:2:1 选题、详情 FAQ、站外 GEO、问大家人工边界 |
| [references/05-automation.md](references/05-automation.md) | Phase 3：商品管家 / CDP / Agent / 定时任务通道、React 四铁律、判人工清单 |
| [references/06-b2b-playbook.md](references/06-b2b-playbook.md) | B2B 高客单类目打法：型号词矩阵、客服销售化、技术文档详情页、耗材复购 |
| [references/07-product-video.md](references/07-product-video.md) | Phase 1C：免拍摄商品视频管线（1080×1080 CRF17 2.5M 轮播 + AI QC + CDP 上传） |
| [references/08-geo-qianwen.md](references/08-geo-qianwen.md) | 站内千问 AI 搜索 GEO 逆向机制、六大落点、跨类目销量清零红线 |
| [references/09-guanghe-review-lessons.md](references/09-guanghe-review-lessons.md) | 光合/逛逛图文秒拒诊断、正文与图片红线、跨平台 PIL 知识图表渲染 |
| [references/10-bsk-channel.md](references/10-bsk-channel.md) | `bsk` 扩展与 CDP 能力边界矩阵、三态安全闸、视频绑定与主图主体修复定案 |
| [references/11-batch-title-jev-sop.md](references/11-batch-title-jev-sop.md) | 批量标题补词 SOP：销量顺位选品、两轮结构化评审、三态校验、搜索定位基线 |
| [references/12-top-api-channel.md](references/12-top-api-channel.md) | 开放平台 TOP API 通道、C 店 vs 天猫资质红线、C 店长期主线打法 |
| [references/13-quality-score-audit.md](references/13-quality-score-audit.md) | 质量分全景审计：基础分/扶优分语义、SellManage 抓取、扶优 67 视频修复、48h 复查 |
| [references/templates.md](references/templates.md) | 可直接套用的标题/属性/FAQ/可摘引短语/逛逛日历/客服与评论回复模板 |

## 技能职责边界（What this skill is NOT）

- 不做商品批量改价、改库存或 Excel 批量导入发布 —— 请用 `qianniu-listing`。
- 不做万相台无界付费推广报表分析与计划调优 —— 请用 `qianniu-ads`。
- 不在未经用户明确授权下触碰价格、库存、SKU 规格或运费模板。
