---
name: qianniu-main-image-ops
description: "淘宝/天猫 3:4 主图补齐工作台的命令行入口：列出缺图商品、生成/重做、AI 审核、重置卡死商品、查服务端接受的模型清单。每个动作一条 HTTP 调用、一条 JSON 返回、可用于脚本分支的退出码。供 agent 在自己推理的循环里驱动主图补齐，不必手写 JSON 或记路由。English triggers: taobao 3:4 main image CLI, fill Taobao 3:4 images, main image workbench commands, batch regenerate main images."
allowed-tools: Bash(main34.py:*)
requires: [qianniu-main-image]
---

# 千牛 3:4 主图补齐 —— 工作台命令（agent 可调）

## 在软件任务里使用

从店铺下新建任务。`vibe_seller_taobao_workbench` 使用任务已经绑定的店铺，
生成和审核结果会出现在该店的「素材中心」。先用 `action='list'` 确认商品和
空位，`action='models'` 查看模型。按格生成传 `item_id` 和 `options`，例如：

```json
{
  "action": "generate",
  "item_id": "100000000001",
  "options": {
    "slot_indices": [5],
    "target_aspect": "1:1",
    "reference_slots": [1, 3, 2, 4],
    "generation_method": "ai"
  }
}
```

竖图用 `target_aspect='3:4'`。用 `action='review'` 和 `options.candidate_id`
审核选中的新图。需要重做用 `action='retry'`。`action='writeback_plan'` 可看
当前已确认清单。人工在素材中心对照图片，确认后点击「补到千牛」，查看逐格回读。

`vibe_seller_taobao_collection` 提供 `collect_item`、`list_records`、`preview_publish`。
采集传 `options.url`，发布预览传 `options.collected_item_id` 和目标表单选项。
在「采集发布」里打开同一条记录确认提交。

下面的短命令也可在本机调用。每次返回一个 JSON，退出码 `0` 表示服务端接受，
`1` 表示失败，原因见 `detail`。千牛页面手工步骤见 `qianniu-main-image`。

## 何时用哪个命令

| 用户说 | 用 |
|---|---|
| 「看看还有多少商品缺主图」 | `status` |
| 「列一下缺图的商品」 | `list --status missing_3_4` |
| 「给这几件生成 3:4 主图」 | `gen ITEM --method ai --style extend` |
| 「这一格重做一下」 | `gen ITEM --slots 2 --method ai --style extend` |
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
python3 $M34 gen 100000000001 --method ai --style extend --ai-mode outpaint
python3 $M34 gen 100000000001 --slots 2 --method ai --style extend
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

**1. 生成风格优先用它自己判断的那个。**

`--style auto` 交给视觉模型看原图、自己写编辑指令，再拿这条指令去生图。
写死的 `extend` / `white` / `scene` 是模板；模板对「白底商品图」合适，
对「布料特写+大字卖点」这种就不合适——那种图必须保住已有文案。
不确定用哪个时用 `auto`，它会先看清图里有什么。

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
生成新候选，最多两次；`--no-auto-retry` 可关闭。AI 生图默认 `outpaint`，
`--ai-mode full_image` 会重绘原图，可能改变商品或文字。

## 边界

- 不代替人工审批或回填：人工在工作台看图确认后，点「补到千牛」，后台通过 HTTP 上传、保存和回读。
- 不做登录/验证码绕过：遇到风控按 `qianniu-main-image` 的人工接管流程走。
- 不猜商品 id：`list` 给出的 `item_id` 才是能用的那个。
