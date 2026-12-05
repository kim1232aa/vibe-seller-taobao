---
name: qianniu-video-studio
description: "淘宝主图视频工作台：建立视频项目、导入商品图、拆解参考视频与迁移脚本、九项检查与双表导出、生成/修改口播分镜、配音、合成预览、声学分析、成片/剪映草稿导出、批量制作和查询千牛写回状态。用于店铺任务，不用于人工确认或发布。English triggers: Taobao main-image video, video studio, storyboard, voiceover, video reverse, script 9-point check, CapCut draft."
---

# 淘宝主图视频工作台

在已绑定店铺的 AI 任务里使用 `vibe_seller_taobao_video_studio`。
新项目自动绑定任务店铺；针对项目的动作要传该店的 `project_id`，不要填 `store_id`。
它是生成和制作工具，不是千牛发布工具。

| 用户说 | 用哪个动作 |
|---|---|
| 「有哪些配音、模型或预设」「给几个策略」 | `catalog` 或 `recommend_strategies`；后者可传品名、卖点、痛点。 |
| 「建一个项目」「看项目进度」 | `create` + `options.title`（可附 `item_id`、`aspect_ratio`、`selling_points`），或 `list` / `get`（`get` 要 `project_id`）；看 `status`、`current_step`、`confirmations`、`last_error`。 |
| 「把附件商品图加到项目」 | `add_local_asset` + `project_id`、`options.path`（建议使用任务附件的绝对路径，须在应用授权目录）。 |
| 「检查本地音视频尺寸和时长」 | `media_probe` + `options.path`（当前任务工作区内的音视频文件），或 `probe` + `project_id` 检查项目已合成成片。 |
| 「能不能拆解参考视频／现在拆解到哪」 | `reverse_capabilities`（可选 `options.local_model`）或 `reverse_get` + `project_id`；修改拆解配置用 `reverse_options` + `project_id`。 |
| 「上传参考视频并四表拆解／转写／迁移／导入脚本」 | `reverse_upload` + `project_id`、`source_path`（任务目录内 MP4/MOV/WebM/MKV，≤80MB）；`reverse_analyze`（可选任务目录内 `options.path` 与 `options`）；`reverse_transcribe`；`reverse_migrate`（`product_facts`、`asset_ids`）；`reverse_apply`（`asset_ids` 将迁移结果写入项目分镜）。 |
| 「下载拆解出来的第 N 帧参考图」 | `reverse_frame` + `project_id`、顶层 `frame_index`（从 `0` 开始），保存到任务工作区供 `Read` 核对。 |
| 「写／修改分镜和口播」 | `generate_script` / `update_script` + `project_id`；前者可传 `model`、`prompt_mode`、`extra_instructions`；后者传完整 `summary`、`voiceover_script`、`shots`。 |
| 「跑脚本九项自检／导出双表脚本」 | `script_checks` + `project_id`（可选 `enable_model_review`、`auto_repair`、`expected_shot_count`；不带 `auto_repair` 时只读）；`script_export` + `project_id`（`options.format` 用 `json` 或 `markdown`，`markdown` 会保存到任务工作区文件）。 |
| 「配音并合成预览」 | 已在界面确认图片和脚本后，用 `tts`（可选 `voice`、`rate`）/ `compose`（可选 `aspect_ratio`、`resolution`、`fps`、`include_audio`），传 `project_id`。 |
| 「拆解声音／导入已有 Muse 成片／打包剪映草稿」 | `analyze_acoustic`（可选 `options.source`）、`import_muse_local` + `options.video_path`（可附 `srt_path`、`group_id`），或 `draft`（可选 `options.mode`）；都传 `project_id`。草稿只能打包，不安装、不覆盖。 |
| 「导出成片／草稿／配音／字幕」 | `export` + `project_id`、顶层 `export_kind`（`video`、`draft`、`mp3`、`srt`），以返回的 `file` 交付。 |
| 「这段片能不能写回千牛」「之前写回了没有」 | `writeback_status` + `project_id`（可附 `options.muse_group_id`），看 `validation`、`block_code`、`writeback`；正式操作由人接手。 |
| 「把这几条链接批量做成主图视频」 | `add_batch_image` + `options.path` 暂存图；`batch_start` 传 `options.images`（暂存返回的 `file`/`original_name` 等，不传 `preview_url`）或 `local_asset_paths`，再传 `urls` 或 `raw_links` 与用户指定的 `output_dir`。 |
| 「视频批量现在做到了哪」 | `batch_status`，查看工作台共享的当前/最近批次（不分店铺）；核对 `id`，不要将别人的批次当自己的。停止、恢复在界面操作。 |

```json
{
  "action": "script_checks",
  "project_id": "vs_000000000001",
  "options": {"enable_model_review": false, "auto_repair": false}
}
```

单项目的图片、脚本、最终产物确认都在视频工作台界面；`reverse_apply` 只把迁移脚本写回项目草稿，不会代为确认或发布。
批处理沿用工作台的本地出片流程，会自动确认本地中间产物；不会写回、审核或发布到千牛。
只在用户明确要批量制作时启动；成片目录需为仓库外非根绝对路径。
按返回的批次/项目与产物核对，不重发超时但可能仍在跑的调用。
发现 `human_required` 或滑块时交给人，不尝试绕过或直接提交。
