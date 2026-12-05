---
name: qianniu-image-library
description: "同店图库查询与复用：按当前任务绑定店铺查询主图 3:4 工作台（main34）与素材中心（material）的生成图与提示词记录、读取重绘载荷、下载原图或溯源 ZIP 到任务目录、同店批量打包下载、单图打标。严格隔离店铺，不访问未绑定店铺的买家秀与自由生图，不删除全局标签。English triggers: store image library, query generated images, download image trace, tag store image."
---

# 同店图库查询与复用

在已绑定店铺的 AI 任务中使用 `vibe_seller_taobao_image_library`。
图库后端虽按全局汇总四类来源，但任务工具强制把 `store_id` 锁定为**当前任务绑定的店铺**，且仅允许访问具备明确 `store_id` 归属的 `main34`（主图工作台）和 `material`（素材中心）图片。

| 用户说 | 用哪个动作 |
|---|---|
| 「查一下本店之前生成过哪些图」「按审核状态/标签/日期筛选」 | `list`，`options` 可传 `source`（仅空或 `main34`/`material`）、`review_status`、`tag`、`q`、`start_date`、`end_date`、`limit`、`offset`；响应里的 `stores` 也只保留本店计数。 |
| 「看这张图的详情、提示词与审核信息」 | `get` + 顶层 `image_id`（如 `main34:<id>` 或 `material:<id>`）。 |
| 「取这张图的同款重绘参数」 | `redraw` + 顶层 `image_id`，返回模型、提示词与原参考图信息。 |
| 「把这张图下到当前任务目录（方便检查或喂给详情七图）」 | `download` + 顶层 `image_id`，返回任务工作区 `file`；可直接用于 `Read` 或 `vibe_seller_taobao_detail_studio` 的 `upload_references`。 |
| 「导出单张图及 prompt.txt 溯源包」 | `trace_archive` + 顶层 `image_id`，返回任务工作区 ZIP `file`。 |
| 「把这几张同店图打包下载」 | `batch_download` + `options.image_ids`（逐一校验全部属于本店后打包返回 ZIP `file`）。 |
| 「给这张同店图加/改标签」 | `set_tags` + 顶层 `image_id`、`options.tags`（全量替换该图标签列表）。 |

```json
{
  "action": "list",
  "options": {
    "source": "main34",
    "review_status": "approved",
    "limit": 20
  }
}
```

**全局资源归属与权限边界（硬规则）**：
- `buyershow`（AI 买家秀）与 `free_studio`（自由生图）在图库记录里 `store_id` 为空（`__unassigned__`），无法验证所属店铺或创建用户权限，店铺任务工具一律拒绝查询与下载；需在「图库」界面人工筛选使用。
- `DELETE /api/image-library/tags` 与全局标签统计会跨所有店铺删改共享标签库，因此工具不开放全局标签删除与全库标签统计；任务内仅允许对已校验属于本店的单张图片调用 `set_tags`。
