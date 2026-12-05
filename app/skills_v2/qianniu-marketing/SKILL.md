---
name: qianniu-marketing
description: "淘宝/千牛自家店营销活动、优惠券、单品折扣的草稿预览与浏览器执行技能。Use when 用户提到 创建优惠券/发券/单品折扣/打折/营销活动/店铺活动/满减，或需要读取/起草/预览店铺营销草稿（/api/marketing/drafts）并按人工确认草稿在千牛营销中心执行。草稿确认仅限 Web UI 人工操作；页面写操作走营销中心 DOM + 逐步人工确认，不直连 mtop 端点。验证码/滑块/风控一律暂停转人工。Builds on qianniu-shared for login and navigation."
allowed-tools: Bash(browser-use:*)
requires: [qianniu-shared]
---

# 千牛（淘宝/天猫）— 营销活动 / 优惠券 / 单品折扣

先加载 `qianniu-shared` 技能（Skill 工具）：登录、账号核对、弹窗关闭、
页面地图都在那里。

**背景（诚实说明）**：参考软件（一刻 `CreateActivity/UpdateActivity/
DelActivity/GetActivity/UpdateDiscount`、群英会 `Coupon/Discount` 菜单）
的营销接口端点**未被逆向确证**，本技能不猜端点、不直连 mtop，全部走
真实页面操作。下面的页面路径与 URL 除千牛工作台外均**未验证**，以页面
实际导航与 DOM 为准；找不到入口时读页面文本定位，不要硬点坐标。

## 在软件任务里管理草稿与回传结果（`vibe_seller_taobao_marketing`）

在已绑定店铺的 AI 任务里，可用 `vibe_seller_taobao_marketing` 管理**当前店铺**的营销草稿（`store_id` 由任务自动绑定，不可传其他店铺）：

| 需求 | 用哪个动作 |
|---|---|
| 「看看本店有哪些营销草稿」「查看这条草稿」 | `list` 或 `get`（传顶层 `draft_id`）。 |
| 「新建优惠券 / 单品折扣 / 活动草稿」 | `create`，`options` 传 `kind`（`coupon` / `item_discount` / `activity`）、`name`、`start_at`、`end_at`、`scope` 及对应 `coupon` / `discount` / `notes`。 |
| 「改一下草稿内容」「计算商品折后价和券成本预览」 | `update` 或 `preview` + `draft_id`（`preview` 传 `options.items` 商品价格快照，生成绑定 `draft_hash` 的预览）。 |
| 「取消未执行的草稿」 | `cancel` + `draft_id`（仅草稿/已预览/已确认状态可用）。 |
| 「取已人工确认草稿的执行指令」 | `task_prompt` + `draft_id`（仅状态为 `confirmed` / `executing` 时可用）。 |
| 「开始按已确认草稿执行并逐商品回传结果」 | `mark_execution` + `draft_id`（自动绑定当前任务 ID）→ 页面逐步执行与回读 → `record_results` + `draft_id`、`options.results` 与 `options.finished`。 |

```json
{
  "action": "create",
  "options": {
    "kind": "coupon",
    "name": "示例满减券",
    "start_at": "2026-12-10T00:00:00+08:00",
    "end_at": "2026-12-12T00:00:00+08:00",
    "scope": {"mode": "include", "item_ids": ["100000000001"]},
    "coupon": {"amount_off": "10", "threshold": "100", "total_count": 100}
  }
}
```

**人工确认硬边界**：`POST /api/marketing/drafts/{draft_id}/confirm` 由 `InteractiveOnlyMiddleware` 锁定为 Web UI 人工操作，任务内**没有** `confirm` 动作。AI 创建并预览草稿后，必须交由用户在「商家工具 → 营销活动」界面核对 `draft_hash` 并点击确认。

## 用户说什么 → 做什么

| 用户说 | 做什么 |
|---|---|
| 「给 widget-006 发一张满 100 减 10 的券」 | `create` 优惠券草稿 → `preview` → 交用户界面确认 → 确认后在营销中心创建优惠券 |
| 「这 3 个商品打 8.5 折」 | `create` 单品折扣草稿 → `preview`（逐商品折后价）→ 交用户界面确认 → 单品优惠/折扣页设置 |
| 「给全店挂个店铺活动」 | `create` 活动草稿 → `preview` → 交用户界面确认 → 营销中心活动页按页面规则报名/创建 |
| 「看看我店里现在有哪些券/活动」 | 只读：营销中心列表页读取并汇报，不做任何写操作 |
| 「把那张券停了 / 活动取消」 | 先在列表页定位到 exact 券/活动 → 展示给用户确认 → 停止/取消 → 回读验证 |
| 「直接帮我创建，不用问我」 | 拒绝跳过确认：草稿确认和页面写操作都必须经过人工确认，这是硬规则 |

## 前置条件（浏览器执行阶段）

1. 任务来自营销面板**已人工确认**的草稿（`status=confirmed`），先用 `get` / `task_prompt` 核对草稿 ID、预览哈希与摘要，必要时调用 `mark_execution` 认领。摘要之外不得自行加力度、扩商品范围。
2. 按 `qianniu-shared` §2.1 核对登录店铺名与目标店铺一致；不一致停止并询问。
3. 每次页面加载后跑 `qianniu-shared` §4 弹窗关闭循环；**绝不点**「立即开通 / 报名 / 领取」这类营销弹窗 CTA。

## 页面操作步骤（入口未验证，以 DOM 为准）

1. 打开千牛工作台 `https://myseller.taobao.com/`，确认已登录。
2. 进入营销中心：优先在工作台左侧导航找「营销」→「营销中心」入口；直达地址 `https://mkt.taobao.com/`（**未验证**，跳转登录或 404 就回工作台走导航）。进入后读页面文本确认当前在营销中心首页。
3. 按草稿类型找对应功能页（名称以页面实际为准）：
   - 优惠券：「优惠券」→「创建优惠券」；
   - 单品折扣：「单品优惠 / 单品折扣 / 商品折扣」；
   - 店铺活动：「店铺活动 / 活动管理」。
   用 `js(...)` 读导航与按钮文本定位，截图确认所在页面后再操作。
4. **填写前展示**：把将要填写的每一项（名称、起止时间、商品范围、面额/门槛/发行量或折扣力度）用 `AskUserQuestion` 展示给用户，得到明确同意后才开始填表。
5. 填表：时间控件、商品选择器多为弹窗组件，按 `browser-harness` 的 DOM 定位方式操作；商品逐个核对 ID 与标题，选错立即清空重来。每填完一个关键区块，读回页面值与草稿摘要比对。
6. **提交前再确认**：截图 + 列出页面最终值，`AskUserQuestion` 二次确认「确认提交？」。未确认绝不点「提交 / 创建 / 发布 / 报名」。
7. 提交后**回读验证**：回到列表页找到刚创建的券/活动/折扣，核对名称、时间、力度、商品范围与草稿一致；不以成功 toast 为准。
8. 通过 `vibe_seller_taobao_marketing` 的 `record_results`（`draft_id` + `options.results` + `options.finished`）逐商品回传结果；全部成功 `finished=true`，有失败或中断 `finished=false` 并写明原因。

## 风控 / 验证码 → 转人工（硬规则）

- 遇到滑块、拼图、点选验证码、短信验证、风控拦截页：**立即暂停**，提示用户在可见浏览器窗口里人工处理，处理完再继续；不自动绕过。
- 页面提示「操作过于频繁」「权限不足」「账号异常」：停止写操作，如实汇报，不重试轰炸。
- 平台拒绝（如折扣力度超限、券面额不合规、商品不在可营销范围）：记录平台原文，回传 `ok=false`，不要改力度硬试。

## 本技能不做

- 不直连任何营销 mtop/HTTP 端点（端点未验证）。
- 不绕过人工确认或替用户调用 `confirm`。
- 不创建草稿之外的券/活动，不扩大商品范围，不改已确认的力度。
- 不碰直通车/万相台投放（那是 `qianniu-ads`）。
- 不做跨店营销、不操作他人店铺。
