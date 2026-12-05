<!-- Generated from docs/index.md by scripts/gen_readme.py — edit those, not this file. -->

<h1 align="center">Vibe Seller</h1>

<p align="center">
  <b>AI 店铺管理助手。选店铺，和助手对话，在工作台审核商品、图片和视频。</b><br/>
  支持千牛、亚马逊、Noon 等平台，以及 Chrome、紫鸟和悦互联浏览器。服务可在自己的 Windows、macOS 或 Linux 电脑上运行。
</p>

<p align="center">
  <a href="https://docs.vibe-sellers.com/en/">English</a> ·
  <a href="https://docs.vibe-sellers.com/">中文</a>
</p>

<p align="center">
  <a href="#加入社区"><img alt="微信群" src="https://img.shields.io/badge/%E5%BE%AE%E4%BF%A1%E7%BE%A4-%E6%89%AB%E7%A0%81%E5%8A%A0%E5%85%A5-07C160?logo=wechat&logoColor=white" /></a>
  <a href="https://join.slack.com/t/vibeseller/shared_invite/zt-4fjzkwkqs-L0pM6VS7~_2WsPCxTeLbew"><img alt="Slack" src="https://img.shields.io/badge/Slack-%E5%8A%A0%E5%85%A5-4A154B?logo=slack&logoColor=white" /></a>
</p>


<img alt="Vibe Seller 演示" src="docs/images/demo_zh.gif" width="100%" />

<img width="3200" height="1800" alt="1_combined" src="docs/images/1_combined_zh.png" />

<img width="1991" height="1552" alt="2_combined" src="docs/images/2_combined.png" />

🔥 *最新动态* 🔥

- [2026 年 11 月] **让 AI 使用企业微信 / 飞书 / 钉钉**：点<kbd>开通</kbd>扫码或授权，AI 就能写文档和表格、发消息、排日程：[**详情**](https://docs.vibe-sellers.com/workplace-cli/)
- [2026 年 11 月] **MCP 接入**：在 Claude、Codex、WorkBuddy、Qoder 这些 AI 工具里，一句话让 Vibe Seller 干活：[**详情**](https://docs.vibe-sellers.com/mcp/)
- [2026 年 11 月] **亚马逊广告直连 Ads API**：同一个广告优化任务从 147 分钟缩短到 11 分钟，人工介入更少：[**详情**](https://docs.vibe-sellers.com/ads-api/)

---

## 这是什么

Vibe Seller 是运行在自己电脑上的 **AI 店铺管理助手**。左边选店铺，右边就能发起对话、添加商品图或表格。点<kbd>最近对话</kbd>继续上次的工作。左侧的<kbd>主图补齐</kbd><kbd>商品素材中心</kbd><kbd>主图视频</kbd>直接打开对应工作台；<kbd>更多工具</kbd>里可以找到七图详情、营销活动、价格监控等。

淘宝、天猫店可以先让助手列出缺少 3:4 主图的商品，再从<kbd>主图补齐</kbd>查看候选图和审核意见。拼多多店可以上传脱敏的售后表，点<kbd>复盘退款原因</kbd>，按商品查看退款笔数、金额和原因。该预设不需要千牛登录，也不代办退款。原有 Amazon、Noon 店仍显示适合本站点的建议。

每个店铺相互独立，**就像你请了几位各自负责的运营**：店铺 A 的 AI 只使用店铺 A 的紫鸟档案，有自己的记忆和工作区，与店铺 B、店铺 C 互不干扰，数据相互隔离。

```mermaid
flowchart LR
    U1[你] -.内网.-> S
    U2[同事] -.内网.-> S
    subgraph OfficeHost["办公电脑（Mac、Linux 或 Windows，常开）"]
        S[Vibe Seller 服务<br/>网页后台 :7777]
        S --> A1[店铺A 的 Agent]
        S --> A2[店铺B 的 Agent]
        S --> A3[店铺C 的 Agent]
        A1 -->|CDP| Z1[紫鸟店铺A]
        A2 -->|CDP| Z2[紫鸟店铺B]
        A3 -->|CDP| C1[普通 Chrome]
    end
```

部署方式二选一：

- 一台**常开的办公电脑**运行 Vibe Seller 服务；
- 或者直接在自己的电脑上使用。

部署完成后，你和同事在内网用任意设备打开网页后台即可。

## 为什么用 Vibe Seller

你可以用自己的电脑管理多家店，商品操作、素材审核与知识资料按店铺区分。需要访问店铺后台的任务使用这家店绑定的浏览器；只分析本地表格的任务不需要借用其他店铺的登录。

- **按平台推荐**。淘宝和天猫优先展示千牛工作台，拼多多推荐售后与库存报表分析，跨境店保留对应站点的广告、商品和报表技能。
- **原生紫鸟支持**——通过 CDP 直接控制紫鸟，不是用 Playwright 驱动裸 Chrome，也不是按界面坐标点击，因此风控风险低、运行稳定。
- **不挑浏览器**——紫鸟、悦互联、普通 Chrome 都是一等公民，可以按店铺分别选择，各自的下载、配置与选型见 [浏览器](https://docs.vibe-sellers.com/browsers/)。
- **模型可自由切换**。在<kbd>设置 › AI</kbd>中选择直连 API、Claude Code CLI 或 Kimi Code CLI，也可以管理多组网关。对话和作图各自使用所选模型。
- **没有 SaaS 绑定**——代码在你机器上，数据在你硬盘里，不需要注册账号。
- **可审计**——每一步操作、每条 Prompt、每张截图都有日志，可以回放，出了问题能追溯原因。
- **天然多店隔离**——每个店铺有自己的平台、数据、SOP 和经验积累。店铺 A 运营 Amazon US，店铺 B 运营 Noon EG，店铺 C 运营 Shopify 独立站，三者可以同时执行，数据互不连通。

## 安装

**🪟 Windows**：下载 [VibeSeller-Setup.exe](https://github.com/zpoint/vibe-seller/releases/latest)，双击安装，装完会自动用默认浏览器打开 <http://localhost:7777>。以后点开始菜单里的 Vibe Seller，或者自己在浏览器访问这个网址都可以。

**🍎 macOS / 🐧 Linux**：打开终端，执行下面两行，然后在浏览器打开 <http://localhost:7777>：

```bash
curl -sSL https://raw.githubusercontent.com/zpoint/vibe-seller/main/install.sh | bash
vibe-seller start
```

图文步骤、升级和卸载、WSL2 与源码安装，见 [安装](https://docs.vibe-sellers.com/install/)。

## 快速开始

装好之后三步跑通第一个任务，图文步骤见 [快速开始](https://docs.vibe-sellers.com/quickstart/)：

1. **配置 AI**：进入<kbd>设置 › AI</kbd>，点<kbd>添加模型</kbd>，选服务商、粘贴 API 密钥，点<kbd>创建</kbd>。还没有 Key？第一次用推荐 DeepSeek，各家怎么申请见 [配置 AI 模型](https://docs.vibe-sellers.com/llm-keys/)；
2. **新建店铺**：点<kbd>+ 新建店铺</kbd>，店铺用的是紫鸟或悦互联，就选对应的浏览器；都没有就选 Chrome。用紫鸟的话，先让主账号开通权限，见 [紫鸟：开通前提](https://docs.vibe-sellers.com/ziniao/#开通前提开发者模式与-webdriver-登录)；
3. **开始对话**。选中店铺，点左侧<kbd>新对话</kbd>，在底部输入框写下<kbd>列出本店待审核的主图</kbd>并发送。以后从左边的<kbd>对话记录</kbd>继续。

## 能干什么

Vibe Seller 是一个 **AI 自动化框架**，浏览器只是它的工具之一。AI 能浏览页面、读你的邮件、发企业微信、写滴答清单、改 Google 文档——只要一件事符合 **看了 → 判断 → 操作**，能用浏览器就走浏览器，有接口就直接调用接口。

跨境场景里常见的几类任务：

| 任务 | AI 负责的操作 | 示例 |
|---|---|---|
| **广告调优** | 在 Campaign Manager 中找出花费过高或不足的活动，给出调价、调预算建议，审批后一键应用。| [分析广告 ACOS 并执行优化](https://docs.vibe-sellers.com/example-ads-acos/) |
| **Listing 巡检** | 遍历所有店铺，标出下架、断货、异常的 SKU。| [每周巡检 Listing](https://docs.vibe-sellers.com/example-listing-check/) |
| **税票 & 报表** | 下载税票库、Business Reports 和广告报表，完成后自动归档到 Google Drive。| [每月导出销售报表](https://docs.vibe-sellers.com/example-daily-report/) |
| **邮件处理** | 给买家邮件分类，重要邮件转到企业微信，并起草回复。| [每天把重要邮件发到企业微信](https://docs.vibe-sellers.com/example-email-wecom/) |
| **在其他 AI 工具里调用** | 在 Codex、Claude 等工具里说一句，Vibe Seller 进后台取数据，那边的 AI 接着分析。| [用 Codex 导出紫鸟店铺财务数据进行分析](https://docs.vibe-sellers.com/example-mcp/) |
| **上架 Listing** | 按模板创建新 Listing：标题、卖点、图片、A+、变体一次完成。| |
| **千牛主图与商品发布** | 3:4 主图补齐按格生成 / 重做 / AI 审核，人工确认后写回千牛并回读核对；素材中心做白底 / 透明 / 场景图和卖点文案；买家秀用同场景连拍出图；主图视频做分镜、配音、剪映草稿；采集发布按源商品生成发布内容，预览后提交到目标店铺。生图走统一聚合网关池（Magpie / 9Router / Birdsun 等），买家秀另可走 ChatGPT 号池同会话通道。| |
| **库存检查** | 读取实时库存，低库存 SKU 自动推送到企业微信提醒。| |
| **建仓 / 入库** | 创建入库单，分配 FBA / FBN，打印箱唛。| |
| **物流数据查询** | 跟踪在途、查询头程到货和清关进度，异常单自动写入滴答清单待办。| |
| **你想到的** | 写一个 Skill（markdown 步骤说明），或带着 AI 完整做一遍——它会自己记笔记，下次按你的习惯来。| |

一次广告调优通常 3–5 分钟完成，模型费用约 1 元人民币（DeepSeek，10 组广告以内；广告组数越多费用越高）。每个示例都有可直接复制的描述、配置截图和跑完的结果，见[全部示例](https://docs.vibe-sellers.com/examples/)。

## 文档导航

| | |
|---|---|
| **入门** | [安装](https://docs.vibe-sellers.com/install/) · [快速开始](https://docs.vibe-sellers.com/quickstart/) · [配置 AI 模型](https://docs.vibe-sellers.com/llm-keys/) · [核心概念](https://docs.vibe-sellers.com/concepts/) |
| **浏览器** | [浏览器总览](https://docs.vibe-sellers.com/browsers/) · [店铺浏览器与辅助浏览器](https://docs.vibe-sellers.com/store-and-aux-browser/) · [紫鸟：开通与常见报错](https://docs.vibe-sellers.com/ziniao/) · [悦互联：配置指南](https://docs.vibe-sellers.com/yuehulian/) |
| **集成** | [集成总览](https://docs.vibe-sellers.com/integrations/) · [MCP 接入](https://docs.vibe-sellers.com/mcp/) · [广告 API 绑定](https://docs.vibe-sellers.com/ads-api/) · [邮件](https://docs.vibe-sellers.com/email/) · [群机器人](https://docs.vibe-sellers.com/chat-bots/) · [企业微信 / 飞书 / 钉钉](https://docs.vibe-sellers.com/workplace-cli/) · [滴答清单 / TickTick](https://docs.vibe-sellers.com/ticktick/) · [Google Workspace](https://docs.vibe-sellers.com/google-workspace/) |
| **使用示例** | [全部示例](https://docs.vibe-sellers.com/examples/) · [每天把重要邮件发到企业微信](https://docs.vibe-sellers.com/example-email-wecom/) · [分析广告 ACOS 并执行优化](https://docs.vibe-sellers.com/example-ads-acos/) · [每周巡检 Listing](https://docs.vibe-sellers.com/example-listing-check/) · [每月导出销售报表](https://docs.vibe-sellers.com/example-daily-report/) · [用 Codex 导出紫鸟店铺财务数据进行分析](https://docs.vibe-sellers.com/example-mcp/) |
| **使用指南** | [店铺与浏览器](https://docs.vibe-sellers.com/stores/) · [任务](https://docs.vibe-sellers.com/using-tasks/) · [定时任务](https://docs.vibe-sellers.com/schedules/) · [知识库与 Skill](https://docs.vibe-sellers.com/knowledge/) |
| **常见问题** | [费用与模型选择](https://docs.vibe-sellers.com/faq-cost/) · [登录与账号](https://docs.vibe-sellers.com/faq-login/) · [部署与数据](https://docs.vibe-sellers.com/faq-data/) · [全部问题](https://docs.vibe-sellers.com/faq/) |
| **加入社区** | [加入社区与问题反馈](https://docs.vibe-sellers.com/community/)：微信群、Slack，以及怎么反馈问题、提建议 |
| **开发者文档（英文）** | [开发者指南](https://docs.vibe-sellers.com/dev-guide/) · [任务内核](https://docs.vibe-sellers.com/tasks/) · [浏览器内核](https://docs.vibe-sellers.com/browser/) · [子系统](https://docs.vibe-sellers.com/subsystems/) · [外部 Agent（MCP API）](https://docs.vibe-sellers.com/agents/) · [Windows + WSL2 部署](https://docs.vibe-sellers.com/windows-setup/) · [macOS 常驻服务](https://docs.vibe-sellers.com/macos-setup/) |

架构设计见 [`DESIGN.md`](https://github.com/zpoint/vibe-seller/blob/main/DESIGN.md)，各子系统的深入说明都在 [`docs/`](https://github.com/zpoint/vibe-seller/tree/main/docs) 里。

## 集成

除了浏览器，AI 还能直接调用这些外部服务，全部在<kbd>设置 › 集成</kbd>里配置，不需要写代码：

- **MCP 接入**——在 Claude、Codex、WorkBuddy、Qoder、Hermes Agent、Pi 等 AI 工具里直接指挥 Vibe Seller，[接入步骤](https://docs.vibe-sellers.com/mcp/)
    - 反过来也行：把西柚洞察这类外部 MCP 服务接进 Vibe Seller，任务里的 AI 直接用它的工具，[添加自定义 MCP](https://docs.vibe-sellers.com/mcp-custom/)
- **Amazon Ads API**——广告任务直连接口，不再逐页操作卖家后台；实测同一个任务从 147 分钟缩短到 11 分钟，[绑定步骤和实测对比](https://docs.vibe-sellers.com/ads-api/)
- **邮件**（IMAP/SMTP）——读取绑定的店铺邮箱，分类、整理、起草并发送回复，支持 163、QQ、Gmail 等，[接入步骤](https://docs.vibe-sellers.com/email/)
- **群机器人**（企业微信、钉钉、飞书、Slack）——让 AI 把结果、报表、提醒直接发到群里，企业微信还支持发送文件，[接入步骤](https://docs.vibe-sellers.com/chat-bots/)
- **企业微信 / 飞书 / 钉钉**——用三家的官方程序，AI 直接写文档和表格、发消息、排日程、建待办，扫码或授权就能开通，[开通步骤](https://docs.vibe-sellers.com/workplace-cli/)
- **滴答清单 / TickTick**——自动创建待办（追单、跟进、定期检查），[接入步骤](https://docs.vibe-sellers.com/ticktick/)
- **Google Workspace**——用 Google 官方程序，AI 收发 Gmail、读写表格和文档、上传到云端硬盘、安排日历，点<kbd>开通</kbd>按步骤登录 Google 即可，[开通步骤](https://docs.vibe-sellers.com/google-workspace/)

一个任务可以同时使用浏览器和这些服务。例如“找出所有店铺滞销的 SKU”可以这样安排：浏览器读取库存 → 生成 Google Sheet 报表 → 把摘要发到企业微信 → 在滴答清单里创建<kbd>下周降价</kbd>待办。全部集成见 [集成总览](https://docs.vibe-sellers.com/integrations/)。

## 支持的平台

- **淘宝 / 天猫**：用千牛工作台做 3:4 主图、商品素材和主图视频。商品、图片与发布结果各有审核或核对步骤。店铺经营技能覆盖报表、流量和广告分析。
- **拼多多国内店**：使用脱敏报表做退款原因复盘、库存盘点，用商品资料起草中文卖点；有应用授权时可在开放平台设置里查询类目与规格。这里不提供千牛式补图发布或自动退款。
- **Amazon**：保留广告、报表、Listing、FBA、发票等技能，以及[亚马逊广告 API](https://docs.vibe-sellers.com/ads-api/)。
- **Noon**：保留广告、报表导出、Listing 和 FBN 技能。

其他平台没有专门的 Skill，AI 照样通过紫鸟或普通浏览器完成店铺后台和前台的操作。第一次可能要多试
几步；走通的路径它会记进这家店的知识库，下次直接照着做，几轮之后就稳定了。你也可以把自己的操作
步骤写成 Skill 装进来（见[导入已有的 Skill](https://docs.vibe-sellers.com/knowledge/#导入已有的-skill)），或者整理好提交给
项目（见下文 [贡献代码](#贡献代码)）。

## 贡献代码

欢迎提交 PR——自己写代码，或用 Claude Code / Cursor 等你常用的编程 AI 工具来写都可以。Python 侧遵循 Google 风格（ruff 强制），前端 TypeScript 严格模式 + ESLint。[`CLAUDE.md`](https://github.com/zpoint/vibe-seller/blob/main/CLAUDE.md) 是项目规范文档——主要写给 AI 看，人读起来也清楚。

## License

[Apache License 2.0](https://github.com/zpoint/vibe-seller/blob/main/LICENSE)。

## 加入社区

用微信扫码加入用户交流群：

<img alt="Vibe Seller 微信用户群" src="docs/images/wecom_group_qr.png" width="200" />

海外用户也可以加入 [Slack](https://join.slack.com/t/vibeseller/shared_invite/zt-4fjzkwkqs-L0pM6VS7~_2WsPCxTeLbew)。遇到问题或有建议，见 [加入社区与问题反馈](https://docs.vibe-sellers.com/community/)。
