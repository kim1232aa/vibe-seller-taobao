---
name: qianniu-item-manage
description: "淘宝/天猫商品读取与管理计划预览：查看商品管理能力、读取本店在售/仓库/回收站首页商品、生成上下架/删除/恢复预检计划（仅预览）、导出官方 Excel 并校验导入差异、生成 import.xlsx、解析官方导入结果并回读核验、解析商品健康度体检滞销候选。真实执行与导入确认仅限 Web UI 人工操作，并遵守 PlanStore 账号隔离交接。English triggers: Taobao item manage, query store items, preview item action, excel bulk preview, slow-moving candidates."
---

# 千牛商品管理（读取与计划预览）

在已绑定淘宝/天猫店铺的 AI 任务中使用 `vibe_seller_taobao_item_manage`。
店铺由任务自动绑定，不可传 `store_id`。

| 用户说 | 用哪个动作 |
|---|---|
| 「查看商品管理能力与规则提示」 | `capabilities`（只读）。 |
| 「读取本店出售中／仓库中／回收站的商品列表」 | `query_items` + `options.scope`（`on_sale`、`inventory` 或 `recycle`；每次新开店铺标签页读取所选列表首页）。 |
| 「预览把这几件下架／上架／删除／恢复的影响」 | `preview_action` + `options.operation`（`up`/`down`/`delete`/`restore`）、`options.item_ids`、可选 `source_scope` 与 `options.item_id_key`。 |
| 「查看之前生成的管理计划／回读执行后页面状态」 | `get_plan` + 顶层 `plan_id`；`readback` + `plan_id`（从店铺页面重新核对状态）。 |
| 「从千牛导出商品 Excel 表格」 | `excel_export`，导出后自动把 `.xlsx` 保存到任务工作区 `download.file`，并返回 `workbook_id` 与表头。 |
| 「检查任务目录里的官方导出 Excel」 | `excel_inspect` + 顶层 `source_path`（任务工作区内的 `.xlsx`），返回 `workbook_id`、列映射与行数据。 |
| 「预览 Excel 批量改价／改库存／改标题差异」 | `excel_preview` + `options`（`workbook_id`、`columns`、`item_ids`、`rules`、`edits`）。 |
| 「把预览好的 Excel 计划生成 import.xlsx」 | `excel_file` + 顶层 `plan_id`，自动将 `import.xlsx` 保存到任务工作区 `file` 返回。 |
| 「核对千牛官方导入结果文件并回读真值」 | `import_results` + 顶层 `plan_id` 与 `source_path`（官方导出的导入结果 `.xlsx`）。 |
| 「从 store-health 的 scored.json 筛出滞销下架候选」 | `health_candidates`，传顶层 `source_path`（任务目录内 `scored.json`）或直接在 `options` 传 `report`（可附 `previous_report`、`report_date`、`previous_date`）。 |

```json
{
  "action": "query_items",
  "options": {"scope": "on_sale"}
}
```

**权限与交接硬规则（务必如实告知用户）**：
1. **永不替人执行或导入**：`POST /plans/{plan_id}/execute` 与 `POST /plans/{plan_id}/import` 受到后端 `InteractiveOnlyMiddleware` 与 `human_user` 双重拦截，所有机器凭据一律返回 403；任务工具不提供 `execute` 或 `import` 动作。
2. **PlanStore 账号隔离（`owner_id`）**：商品管理计划存储按 `(store_id, owner_id)` 隔离。AI 任务运行时持有 `ai_bot` 身份，因此 AI 调用 `preview_action` / `excel_preview` 生成的 `plan_id` 归属 `ai_bot`，Web UI 中的人工操作员账号无法直接看到或点击执行该 `plan_id`（会收到 404）；反之亦然。
3. **标准交接方式**：AI 应把核对过的商品列表、差异摘要、滞销候选理由或生成的 `.xlsx` 文件路径完整交付给用户，请操作员在「商家工具 → 商品管理」界面发起正式预览、确认文本并执行/导入。
4. 若遇到验证码、滑块或登录过期，立即停下请用户在绑定浏览器窗口手工处理，不尝试绕过。
