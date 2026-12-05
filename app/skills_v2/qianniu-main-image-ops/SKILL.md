---
name: qianniu-main-image-ops
description: "淘宝/天猫 3:4 主图补齐工作台的命令行入口：列出缺图商品、生成/重做、AI 审核、重置卡死商品、查服务端接受的模型清单。每个动作一条 HTTP 调用、一条 JSON 返回、可用于脚本分支的退出码。供 agent 在自己推理的循环里驱动主图补齐，不必手写 JSON 或记路由。English triggers: taobao 3:4 main image CLI, fill Taobao 3:4 images, main image workbench commands, batch regenerate main images."
allowed-tools: Bash(main34.py:*)
requires: [qianniu-main-image]
---

# 千牛 3:4 主图补齐 —— 工作台命令（agent 可调）

## 在软件任务里使用

从店铺下新建任务。`vibe_seller_taobao_workbench` 使用任务已经绑定的店铺，
不传 `store_id`。这里补商品主图格位；白底、透明、场景图和文案用 `qianniu-material-center`。

| 用户说 | 用哪个 MCP 动作 |
|---|---|
| 「列一下缺主图的商品」「有哪些模型」 | `list`（可传 `options.status`、`q`、`limit`、`offset`）或 `models`。 |
| 「从千牛扫描库存」 | `scan_start`，固定走 CDP；可传 `options.start_page`，有断点时可传 `options.resume: true`。 |
| 「看看扫描到哪了／停掉这次扫描」 | `scan_latest` / `scan_status`；需要停止时用 `scan_cancel`。后两个动作传顶层 `job_id`。 |
| 「生成／重做／审核这一件」 | `generate` / `retry` / `review`，传顶层 `item_id`。 |
| 「批量补几件主图」 | `batch_start`，传 `options.item_ids`（列表里已有的商品），可带批次生图和审核选项。 |
| 「查批次进度／停掉／续跑中断批次」 | `batch_latest` 或传 `job_id` 用 `batch_status`；停止用 `batch_cancel`，仅最新中断批次可 `batch_resume`，不要新开同一批。 |
| 「这件卡住了」 | 核对批次和商品状态后传 `item_id` 用 `reset_stuck`；服务会检查超时，也可能同时恢复同店其他已超时的商品。 |
| 「看看已由人工确认的写回计划」 | `writeback_plan` + `item_id`，只读。 |

扫描若返回已有 `job_id`，先查那条任务，不要反复启动。碰到登录或安全验证时
交给人工接管，不调用滑块脚本；确认人已完成后才续扫。
按格生成传 `item_id` 和 `options`，例如：

```json
{
  "action": "generate",
  "item_id": "100000000001",
  "options": {
    "slot_indices": [5],
    "target_aspect": "1:1",
    "reference_slots": [1, 3, 2, 4]
  }
}
```

竖图用 `target_aspect='3:4'`。用 `action='review'` 和 `options.candidate_id`
审核选中的新图。需要重做用 `action='retry'`。`action='writeback_plan'` 可看
当前已确认清单。人工在主图补齐工作台对照图片，确认后点击「补到千牛」，查看逐格回读。

`vibe_seller_taobao_collection` 提供 `collect_item`、`list_records`、`preview_publish`。
采集传 `options.url`，发布预览传 `options.collected_item_id` 和目标表单选项。
在「采集发布」里打开同一条记录确认提交。

AI 任务优先使用上述 MCP。下面是供本机操作者使用的短命令，不是 agent 的审批、
写回或发布备选入口。每次返回一个 JSON，退出码 `0` 表示服务端接受，`1` 表示失败，
原因见 `detail`。千牛页面手工步骤见 `qianniu-main-image`。

## 何时用哪个命令

| 用户说 | 用 |
|---|---|
| 「看看还有多少商品缺主图」 | `status` |
| 「列一下缺图的商品」 | `list --status missing_3_4` |
| 「给这几件生成 3:4 主图」 | `gen ITEM` |
| 「这一格重做一下」 | `gen ITEM --slots 2` |
| 「审核一下」 | `review ITEM` |
| 「审核这一格，用 Grok」 | `review ITEM --slots 1 --model auto/grok-4.7` |
| 「这件卡住了」 | 先 `status` 看 `stuck`，再 `reset ITEM` |
| 「有哪些模型可选」 | `models --kind review` / `models --kind gen` |
| 「采集这个商品链接」 | `collect --url "https://item.taobao.com/item.htm?id=..."` |
| 「看以前采过哪些商品」 | `collect-list` |
| 「查这个链接发到哪家店了」 | `collect-show RECORD_ID_OR_URL` |
| 「预检并预览发布载荷」 | `publish-preview RECORD_ID --store 店铺` |
| 「把这条采集记录发布到店铺」 | `publish RECORD_ID --stores 店铺1,店铺2 [--channel local|duotao|cloud]` |
| 「用指定运费模板，先放入仓库」 | `publish RECORD_ID --stores 店铺 --shelf-status instock --freight-template NAME` |
| 「源商品缺的类目属性，由我来定」 | `publish RECORD_ID --stores 店铺 --cat-prop "是否一次性=一次性,适用场景=日常通勤"` |
| 「看发布日志」 | `publish-list` |

## 命令

```bash
M34=.claude/skills/qianniu-main-image-ops/scripts/main34.py
python3 $M34 status
python3 $M34 list --status missing_3_4 --limit 20
python3 $M34 gen 100000000001
python3 $M34 gen 100000000001 --slots 2
python3 $M34 review 100000000001 --slots 1 --model auto/grok-4.7
python3 $M34 reset 100000000001
python3 $M34 models --kind review
python3 $M34 materials feeds --page 2
python3 $M34 materials-refresh tests --page 1
python3 $M34 batch-resume JOB_ID
# 仅人工核对千牛后执行；解锁不等于重新审批。
python3 $M34 unlock 100000000001 --checked-qianniu
python3 $M34 collect --url "https://item.taobao.com/item.htm?id=100000000001"
python3 $M34 collect-list --limit 20
python3 $M34 collect-show "https://item.taobao.com/item.htm?id=100000000001"
python3 $M34 publish-preview <record_id> --store acme
python3 $M34 publish <record_id> --stores acme
python3 $M34 publish <record_id> --stores acme --dry-run --channel local --shelf-status instock --freight-template "示例模板"
python3 $M34 publish <record_id> --stores acme --channel duotao
python3 $M34 publish <record_id> --stores acme --channel cloud --relay-base https://relay.example.com --relay-session <session>
python3 $M34 publish-list --record <record_id>
```

`--store` 省略时自动取第一家有 taobao/tmall 的店铺（输出里带 `store`，
可回填）。也可传店铺 uuid 或显示名。

本地和店淘通道可传 `--shelf-status instock`（放入仓库）或 `onsale`
（立刻上架），以及 `--freight-template NAME`（目标店铺实际可选的模板名）。
短命令对每家目标店铺发送所选设置；各店模板名不同则分开执行。

**类目属性**（本地/店淘通道）：目标页必填属性先按源商品采集值匹配。
源商品没有该值时，只有页面恰好只有一个可选项才会自动填入，并在发布记录
`fix_log` 里记「默认值：属性=选项」；有多个选项则拒绝并列出数量，不要替用户
挑。源商品缺值或要改选时用 `--cat-prop "属性=选项[,属性=选项]"`
（逗号分隔多属性，`=` 后写目标页上的选项名；多选属性用 `+` 连接多个选项）。
属性名和选项名都必须与目标页一致，覆盖只作用于指定店铺。

服务地址默认 `http://127.0.0.1:7777`，用 `VIBE_BASE_URL` 覆盖；服务开了
鉴权时用 `VIBE_TOKEN`。

## 三条必须知道的规矩

**1. 生成提示词全部由视觉模型看图自拟（auto）。**

工作台一律走纯 AI 全图重绘，不提供扩边拼接或写死提示词模板。视觉模型先看原图、写编辑指令（保留商品特征与已有卖点文字），再交给生图模型按目标比例出图（推荐 `1440×1920` 3:4 / `1440×1440` 1:1，最低 `750×1000` / `750×750`）：仅当原图大于推荐目标时在本地等比无裁切缩放到推荐尺寸，小于推荐目标且高于最低规格时保留原始像素不放大。

**2. 文字是卖点，不是杂物。**

生图提示词必须点名保留原图已有的文字/标签/角标。历史 bug：一句
「No text」让模型把商品自己的卖点（例如「AAA级抗菌+透气舒适」）删光。
任何要求「不要文字」的想法都会丢掉卖点，不要这么写。

**3. 卡住不要硬等，也不要重复点。**

`status` 的 `stuck` 列出还在 `generating`/`ai_reviewing` 的商品。服务重启
会自动回收这些；仍在跑的不该动。`reset` 只接受**卡够 25 分钟**的商品
——这个年龄来自服务端的超时预算（单格 240 秒 × 5 格 + 余量），比它年轻
的一定还有活任务在跑，所以被拒绝是正确行为，不是坏了。

## 审核结果怎么读

`review` 的返回里每格一个 `verdict`：

- `pass` —— 商品主体与原图一致、原有文字完整、无新增，可以进人工确认
- `reject` —— 主体变了 / 原图文字缺失或被改坏 / 新增了元素，`reasons` 写明哪一条
- `needs_human` —— 模型看不清、超时、或根本没拿到原图（`reasons` 里有
  `no_reference_image` / `reference_image_unavailable` / `timeout`）

`needs_human` 不是通过，也不该被当成失败重试到底：它意味着「这格需要人看」。

审核模型只接受 `models --kind review` 列出的 id；其它 id 服务端直接 400，
避免用一个看不见图的模型给出假结论。

## 批量与审核

批量生成和审核由工作台后台执行，不要在 agent 脚本里循环代跑。服务中断后，
在工作台点击「继续未完成」或用 `batch-resume JOB_ID`。`review` 默认在拒绝后
生成新候选，最多两次；`--no-auto-retry` 可关闭。生成一律走纯 AI 整图重绘。

## 边界

- 不代替人工审批或回填：人工在工作台看图确认后，点「补到千牛」，后台通过 HTTP 上传、保存和回读。
- 不做登录/验证码绕过：遇到风控按 `qianniu-main-image` 的人工接管流程走。
- 不猜商品 id：`list` 给出的 `item_id` 才是能用的那个。
