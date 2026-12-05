---
name: qianniu-material-center
description: "淘宝/天猫千牛素材中心：查缺白底图、透明图、场景图或文案，拉取商品素材，生成和 AI 审核候选素材，打包预览。用于任务内开素材中心，不用于主图格位补齐、人工审核或写回千牛。English triggers: Qianniu Material Center, white background, transparent product image, scene image, material copy."
---

# 千牛素材中心

在绑定淘宝/天猫店铺的 AI 任务中使用 `vibe_seller_taobao_material_center`。
店铺来自任务，不传 `store_id`。商品 ID 和候选 ID 用工具返回的值，不猜。
这里维护独立的素材和文案；整组商品主图格位补齐用 `qianniu-main-image-ops`。

| 用户说 | 用哪个动作 |
|---|---|
| 「看哪些商品缺白底图／文案」 | `list`，`options.missing_type` 用 `white_bg`、`transparent`、`scene` 或 `copy`；支持 `q`、`shelf_status`、`limit`、`offset`。 |
| 「先从千牛刷新这批商品」 | `sync`，`options` 可传 `query`、`page`、`page_size`、`fetch_slots`；响应有 `synced_count`、`total_remote`。 |
| 「有哪些生图或审核模型／场景预设」 | `models` 或 `presets`。 |
| 「给这件补场景图／白底图／透明图」 | `generate`，顶层 `item_id`；`options.material_type` 用 `scene`、`white_bg` 或 `transparent`。可选 `reference_slots`、`target_aspect`、`preset_slot_id`、`custom_prompt`、`ai_model`、`review_model`。 |
| 「用已有白底图抠透明底」「这个底还不够白」 | `cutout_transparent` + `options.source_candidate_id`，或 `purify_white` + `options.candidate_id`；都传 `item_id`。 |
| 「起一份素材文案」「改一下文案草稿」 | `generate_copy` 或 `update_copy`，传 `item_id`。手动改草稿先读 `copy_draft`，传完整的 `sell_point_1`、`sell_point_2`、`short_title`、`item_title_8`、`recommend_reason`，否则漏传的字段会被置空。 |
| 「再让 AI 审一下这一张」 | `review`，传 `item_id`、`candidate_id`，可传 `options.review_model`。 |
| 「查看/刷新投放素材或测图数据」 | `read_only` 读缓存，`refresh_read_only` 从千牛刷新；顶层 `entry` 为 `feeds` 或 `tests`，可传 `options.page`。 |
| 「把当前候选和文案打个包」 | `export` + `item_id`。返回任务工作区内的 `file`，按预览包交付。 |

```json
{
  "action": "generate",
  "item_id": "100000000001",
  "options": {
    "material_type": "scene",
    "target_aspect": "3:4",
    "reference_slots": [1, 2]
  }
}
```

生成请求等待本次结果；`list` 可回读候选、`ai_review`、`human_review` 和最近错误。
AI 审核不是人工通过。写回、人工审核及改全局预设都留在素材中心界面。
如遇 `human_required`、登录到期或滑块，提示用户在已绑定浏览器接管，
不要用脚本尝试绕过。上游超时先回查候选，别立即再发一次生图。
