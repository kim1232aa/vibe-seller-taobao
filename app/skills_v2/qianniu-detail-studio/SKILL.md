---
name: qianniu-detail-studio
description: "淘宝详情七图工作台（7段式详情切片）：查可用模型与定宽规格、读取本店已同步商品、新建与更新同店详情套图项目、上传任务工作区参考图或导入本店商品参考图、AI 规划七图提示词、逐槽精修/生图/AI审核、批量生成与停止、导出详情七图 ZIP。用于任务内详情页准备，不用于人工审核、删除项目或自动发布千牛。English triggers: Taobao detail studio, 7-slot detail page, detail images, detail page plan, export detail zip."
---

# 淘宝详情七图工作台

在已绑定店铺的 AI 任务中使用 `vibe_seller_taobao_detail_studio`。
新建项目自动绑定任务店铺；针对项目的动作传该店的 `project_id`，不要填 `store_id`。
7 个固定槽位为 `detail_01`（首屏海报）、`detail_02`（机能实测）、`detail_03`（3D 结构）、`detail_04`（防污演示）、`detail_05`（场景融入）、`detail_06`（规格指南）、`detail_07`（质检售后）。

| 用户说 | 用哪个动作 |
|---|---|
| 「详情工作台有哪些生图模型／定宽规格」 | `models`（可选 `options.refresh=true`），查看 `spec.allowed_widths`、`spec.unverified_notes` 与 `template_variables`。 |
| 「查一下本店已经同步了哪些商品」 | `store_items`，只读返回当前店铺素材中心与 3:4 主图工作台的商品及参考图链接。 |
| 「列出详情套图项目／建一个七图项目／看进度」 | `list`、`create`（`options` 可传 `product_name`、`item_id`、`selling_points`、`target_width_px`、`default_aspect_ratio` 等）、`get` + `project_id`、`update` + `project_id`。 |
| 「把任务附件或同店图库图片传作参考图」 | `upload_references` + `project_id`、顶层 `source_paths`（当前任务工作区内的 JPG/PNG/WebP）；若图片在同店图库，可先用 `vibe_seller_taobao_image_library` 的 `download` 下载到任务目录后再上传。 |
| 「直接导入本店同步商品的参考图」 | `import_store_references` + `project_id`、`options.urls`（仅接受 `store_items` 返回的本店商品图片 URL，拒绝任意外部链接）。 |
| 「自动拆解卖点并规划 7 张详情图提示词」 | `plan` + `project_id`（`options` 可传 `use_ai_extract`、`product_name`、`selling_points`、`preset_style`、`user_hints`、`preserve_edited_prompts`）。 |
| 「改一下第 N 张的提示词／让 AI 精修／单张生成／单张 AI 审核」 | `update_slot`、`refine_slot`、`generate_slot`、`review_slot`，均需传 `project_id` 与顶层 `slot_id`（`detail_01`..`detail_07`）。 |
| 「批量生成这 7 张详情图／先停掉批量生成」 | `batch_generate` + `project_id`（`options` 支持 `slot_ids`、`only_pending`、`only_failed`、`concurrency`、`wait`）；停止用 `batch_stop` + `project_id`。 |
| 「把详情七图和清单打包导出」 | `export` + `project_id`（可选 `options.approved_only=true`），返回任务工作区内的 `file`。 |

```json
{
  "action": "create",
  "options": {
    "item_id": "100000000001",
    "product_name": "示例陶瓷保温杯",
    "selling_points": ["双层真空隔热", "316不锈钢内胆"],
    "target_width_px": 750
  }
}
```

**边界与规格说明**：
- 人工审核（`human-review`）、删除项目、删除参考图与千牛详情回填均留在详情七图界面操作，任务工具不代人确认或提交线上商品。
- `750px` / `790px` 详情宽与 3MB 上限属于工作台可配置预设，未在接口逆向报告中获得硬证据；`detail_manifest.txt` 会如实附带 `unverified_notes`。
