---
name: qianniu-buyershow
description: "淘宝 AI 买家秀：上传参考图、检查色系和商品档案、反推拍摄场景、生成单图或三联图、查看进度、人工通过后导出。用于任务内买家秀工作台，不用于发布或改商品。English triggers: AI buyer show, reverse buyer photo scene, buyer show triptych."
---

# 淘宝买家秀工作台

在已绑定店铺的 AI 任务中使用 `vibe_seller_taobao_buyershow`。
买家秀后台是本机共享工作台，不按店铺分区；只对本次新建或用户明确指定的记录操作，
不要把 `list` 返回的全部记录都当成本店商品。下文的 `task_id` 指买家秀工作台 ID，
不是当前 AI 任务的 ID。

| 用户说 | 用哪个动作 |
|---|---|
| 「能生图吗」「有哪些模型」 | `status` 看网关可用性，`models` 查看模型。 |
| 「现在的商品档案／色系是什么」 | `profile` 或 `colors`。 |
| 「这颜色会匹配到哪组」 | `match_color_preview`，传 `options.detected_text`，可选 `options.count`（1 或 2）。 |
| 「识别这张参考图并更新买家秀商品档案」 | `identify_product`，可传 `options.source_image_id`、`color_id`、`review_model`。此动作会更新共享商品档案，只在用户明确要求时调用。 |
| 「用任务附件新建买家秀」 | `upload`，传顶层 `source_paths`（任务工作区内的 JPG、PNG 或 WebP），返回买家秀 ID；不会立即生图。 |
| 「看看之前的任务／这条进度」 | `list` 或 `get`（顶层 `task_id`），看 `status`、`error_message`、效果图链接和 `export_allowed`。 |
| 「反推这张图的场景和拍摄方式」 | `reverse` + `task_id`，可传 `options.review_model`。 |
| 「生成／重做这条」「给这几条一起生成」 | `generate` / `regenerate` + `task_id`；批量用 `batch_generate` + `options.task_ids`。 |
| 「把已人工通过的成品打包」 | `export` + `task_id`；返回任务工作区 `file`。未审核会被服务端拒绝。 |

```json
{
  "action": "generate",
  "task_id": "bs_000000000001",
  "options": {"mode": "triptych", "aspect_ratio": "9:16", "draw_count": "1"}
}
```

生成可选 `mode`（`single` / `triptych`）、`aspect_ratio`（`9:16` / `16:9`）、
`draw_count`（`1` / `2` / `random`）、`custom_prompt`、`ai_model`、`review_model`、
`color_id`、`force_reverse`、`product_profile`。生成前确认共享商品档案和色系就是本次要用的；
必要时给本次调用传 `product_profile`、`color_id`。只通过 `gateway`，不走同对话号池。
单条或批量调用会等结果；若超时先 `get` 核对是否在跑或已有产物，避免重复生图。
`upload` 只读任务内的普通图片，每张最多 20 MB、每次最多 40 MB。

人工在买家秀界面确认图与商品一致；agent 不提交人审记录，不发布，不全局停工、
改队列或直接覆写档案。只把 AI 产物作为候选素材，不用作真实消费者评价。
