---
name: qianniu-main-image
description: "Use when 淘宝或天猫商品在千牛素材中心有 1:1 方图或 3:4 主图空位，需要按格选择原图生成、上传本地图、审核候选，或核对补图是否写回。Qianniu material center, main image slots, 1440x1440, 1440x1920."
allowed-tools: Bash(browser-use:*)
requires: [qianniu-shared]
---

# 千牛素材中心主图补齐（Taobao / Tmall）

使用店铺记录绑定的受管浏览器，显示名称可由店主修改。手动操作千牛页面时先加载 `qianniu-shared` 与 `browser-harness`，按其流程确认账号、登录和页面状态。

素材中心支持在店铺已有商品上补指定格位的 1:1 方图或 3:4 竖图。可上传本地图，或选择同件商品的主图作参考后生成。人工确认候选后，显式点击「补到千牛」并回读保存结果。

> 上游参考（`refs/taobao-shop-growth`）只有 1:1 主图替换 SOP 与视频绑定，没有 3:4 补齐实现；本技能是自研沉淀。

## 适用入口

页面：`https://myseller.taobao.com/home.htm/SellManage/all_sucai?current=1&pageSize=20`（素材中心，容器 `#icestarkNode`）。

- 按商品名或 `ID:xxx` 定位行；分页参数 `current=N`（`pageSize=20`）。
- 未登录时页面会重定向到登录页——回到 `qianniu-shared § 2` 人工登录后重来。

## 三条硬规则（先于一切流程）

1. **落位≠生效**：「确定」只是表单态，**「发布」才持久化**。实测传 3 张只发布 1 张，刷新后只剩 1 张，另 2 张静默消失。**发布前刷新/重开页面 = 全部未发布内容丢失，且无任何提示**。所以每件商品必须「落位 → 发布 → 刷新回读」一气呵成，绝不中途刷新。
2. **两种比例各最多 5 格。** 批量补 3:4 时，默认用第 i 张 1:1 原图补第 i 个 3:4 空位，按原图实际张数处理。单格缺少对应原图时，可在工作台为这次候选图选择同件商品的其他参考图。
3. **原图有营销文字时优先扩边。** 选择整图 AI 重绘时逐字对照原图，并核对商品款式、数量和外观。实测有中文被画错和主体缩小的情况，见下方 AI 失败模式。

## 官方要求（页面原文，逐字抄录）

**「3:4主图 ⓘ」提示**：`图片要求：宽高比为3:4，推荐尺寸1440x1920；至多可上传5张。`

**「1:1主图 ⓘ」提示**：`图片要求：比例为1:1，推荐尺寸1440x1440；至多可上传5张。`

**「选择图片」弹层（跨域 iframe）**：`比例为3:4，图片大小不超过20MB`

**「上传素材」弹层**：

- `素材要求 确保主体清晰不变形，不过度P图`
- `素材格式 1440px*1440px或1440px*1920px, jpg/jpeg/png`
- `支持 JPG/BMP/GIF/HEIC/PNG/JPEG/WEBP 格式，文件大小不超过20MB，尺寸不小于200px`
- `推荐文件前缀：商品主图1_xxx；白底图2_xxx；透明图3_xxx；场景图4_xxx；种草图5_xxx`（平台按前缀自动识别素材类型，生成文件名时遵守）

## 端到端已验证流程（CDP 通道，`browser-use` heredoc）

列表行结构：`table tbody tr`，每行 5 个 td（索引 0–4）：

| 列 | 内容 | 关键选择器 |
|---|---|---|
| `td[0]` | 行首复选框 | 行选择用 |
| `td[1]` | 商品名 + `ID:xxx` | 文本定位 |
| `td[2]` | 1:1 主图缩略 | `img.image-item` |
| `td[3]` | 3:4 主图（空位/已填） | 空位 `.image-empty`，已填 `img.image-item` |
| `td[4]` | 操作列 | `发布` / `商品装修` |

步骤：

1. **打开列表页**，跑 `qianniu-shared § 4` 关弹窗循环，`js(...)` 确认 `#icestarkNode` 已渲染、行内含目标 `ID:xxx`。
2. **点 `td[3]` 空位 `.image-empty`** → 弹出「选择图片」弹层，弹层是**跨域 iframe**：`https://market.m.taobao.com/app/crs-qn/sucai-selector-ng/index?type=pic&...`（cdp 侧用 `iframe_target('sucai-selector-ng')` 定位）。
3. **iframe 内点「本地上传」** → 触发 file chooser（`multiple=true`）→ `set_files` / `DOM.setFileInputFiles` 挂载本地 3:4 图（文件先放每店下载目录 `~/.vibe-seller/downloads/<slug>/`；注意：**仅限 AI 助手通过 `browser-use` 手工上传时放 `downloads/`**，若走下方「产品工作台」API 编排生成，文件会落在 `~/.vibe-seller/main_3_4/<slug>/`，两条路径不要混）。
4. **等待上传结果页**（显示「N 个文件上传成功」）→ 点「完成」回到素材列表。
5. **必须点图片卡片本体**（点文件名文本无效——只有卡片本体才出勾选态）。选中后按钮从「确定」变为「确定（N）」。
6. **点「确定（N）」** → 弹层关闭，图落入 `td[3]`，回读为 `img.image-item`，`naturalWidth/naturalHeight` 应为 3:4（如 240×320）。
7. **行内 `td[4]` 点「发布」** → 弹「提交主图修改 / 提交后，前台商详页及商品发布页主图信息将同步修改」→ 点「确定」。⚠️ 弹窗文案声称前台同步，**前台实际展示未验证**，勿据此向用户承诺。
8. **提交后整页重新加载并回读。** 核对该行 `td[3] img.image-item` 的 URL、格号和 3:4 比例，确认每个本次目标格都保留。回读异常时先核对千牛当前显示和提交回执，再判断是否需要人工处理。

批量推进：每批 5~10 件，完成一件（回读通过）写回台账一件，中断后从台账续跑（跳过 `td[3]` 已满的行）。

## HTTP 直连通道（实测协议）

工作台的「补到千牛」默认走 HTTP：上传图片、提交主图修改、只读回查是独立步骤，仍须先人工审核。上传可借用受管卖家页面发同一 HTTP 请求；发布与回读不操作页面。该通道复用系统管理的店铺会话，不导出外部浏览器会话，也不会自动回退到 CDP 写入。没有有效会话时，先登录绑定的受管浏览器。

- **上传**：向 `https://stream-upload.taobao.com/api/upload.api` 发 `POST`，查询参数为 `_input_charset=utf-8`、`appkey=tu`、`folderId=0`、`picCompress=false`、`watermark=false`。multipart 的 `file` 携带候选图；JSON/JSONP 中的 `object.url`、`object.pix`、`object.fileName` 分别成为该格的 `url`、`pix`、`name`。
- **发布**：向 `https://h5api.m.taobao.com/h5/mtop.taobao.sell.pc.manage.async/1.0/` 发 `POST`。唯一表单字段 `data` 是一个 JSON 字符串，包含 `url: '/taobao/manager/fastEdit.htm?optType=sucaiEditItem&action=submit'` 和字符串 `jsonBody`。后者解码为 `{itemId, columnsData: [{itemId, images: {value: 原有1:1数组}, threeToFourImages: {value: 5格数组, isAsyncCrop: false}}]}`，空格用 `{"url":""}` 占位。
- **保留原图。** 写回前用只读 `table.htm` 读取两种比例的现有记录并保持原序。方图只能从当前最后一张后连续追加，竖图写入已核对的空位。上传前后读取的记录必须一致才提交。收到业务成功响应后，用同一接口核对保留的图片和目标格的 URL、`pix`。回读不符时锁定自动重传。

HTTP 默认通道已在一件授权仓库商品上写回单张 3:4，回读命中目标格，5 张原有方图及仓库状态均保留。新增 1:1、同格两种比例分别核对和回读异常路径由本地 HTTP 回归覆盖。新增 1:1 的真实店铺写回及前台同步仍待验证。

人工验收时先记下两种比例的顺序和目标空位。审核合规候选后点一次「补到千牛」，以 `readback_status=matched` 和 `per_slot` 中相应比例及格位的结果为准。若显示 `human_required` 或 `readback_failed`，先确认千牛上的实际状态。部署时显式设置 `VIBE_MAIN_3_4_WRITEBACK_CHANNEL=cdp` 可选 CDP 通道。回读锁仍须人工检查、显式解锁并重新审批。

## 生成 3:4 图：两种已验证的零改动扩边法（原图像素一个不改）

两种方法都不改商品本体像素，只做背景延展，规避 AI 重绘的乱码与变形风险（也规避货不对版）。原图不足 200px 时按官方 `尺寸不小于200px` 拒绝并回退人工。

### 法一：纯色渐变扩边（白底商品图用）

取原图上下边缘均色（对边缘条带取样均值），向上下做线性渐变填满 1440×1920，原图原尺寸居中。适合影棚白底图——背景本来就是近纯色，渐变与原背景无缝衔接。

### 法二：模糊底扩边（实拍场景图用）

原图 `cover` 到 1440×1920 后 `GaussianBlur(48)` 作为背景层，原图等比缩放至 1440 宽居中叠上。适合实拍场景图。

### 选错方法的可见后果

实拍场景图（背景有明暗/景深）用**法一**纯色扩边，会在原图边界处露出一条明显浅色带；反过来白底图用法二会把虚影噪点引入本该干净的背景。判断依据：边缘取样色方差小（近纯色）用法一，否则用法二。

### 法三：AI 生成（工作台）

工作台默认以 `generation_method='extend'` 生成 3:4 扩边候选。可按整件用 `generation_method='ai'`，或用 `generation_methods` 给指定格选 AI。单格指定 `target_aspect='1:1'` 时使用 AI 生成方图。`reference_slots` 按选定顺序提交多张原图给 Magpie，模型请求携带目标比例。方图成品为 `1440×1440`，竖图成品为 `1440×1920`。工作台默认模型为 `gptfree-pool/gpt-image-2.6`。AI 文件名带 `_ai`，方图还带 `_1x1`。重做候选时保留早期文件供对照。

- **两种送图模式（`ai_mode` 可按格配置）**：
  - `outpaint`（默认，**原图不动、AI 只向外画背景**）：原图等比缩放至宽 `1440`（1:1 缩成 `1440×1440`，非正方形缩至宽 `1440` 且高 ≤ `1440`；任一边小于 `750px` 按 `source_too_small` 拒绝），居中放入 `1440×1920` 画布；上下空带用原图上下边缘均色填充，仅在给模型看的参考图上用 `GaussianBlur(28)` 在中间外围 `60px` 环带柔化，提示词要求中间原样保留、仅向外延展连续背景且禁文字/Logo/额外商品/边框线；模型返回 3:4 图缩放至 `1440×1920` 作为底层后，把原图**原像素盖回中间**（不羽化成品接缝，编码前中间区与原图逐字节相同），并在 `generation_note` 记录 `placed_box`、`seam_y` 与实测接缝色差（超过 `12/255` 自动在 `risk` 追加 `visible_seam`）。
  - `full_image`（可选，不替用户砍掉）：整图送给模型，提示词要求逐字保留原图中文/数字/英文且不新增卖点/价格/促销语/品牌；参考项目实测仍有约 1/5 概率乱码，候选上固定标注 `risk='full_image_text_distortion'`。
- **适用条件与真实样图实测观察**：
  - 早期方案曾尝试参考项目视频管线的「上 18% / 下 22% 水平切三条 + 贴回」，在满幅+角落角标主图上实测会切穿角标并造成双主体重影，已彻底废弃替换为 `outpaint`。
  - 使用 `outpaint` 在 4 类真实服装样图上实测（`gptfree-pool/gpt-image-2.6`，均返回 `1086×1448`）：4 张成品中间 `1440×1440` 区域与原图逐像素一致（文字、角标、主体零改坏、零重影）；纯白底无字图接缝色差 `1.0/1.0`（肉眼不可见），斜纹面料图 `9.3/5.8`（基本无缝），满幅针织背景+角标图 `10.5/13.3`，亮暗不均实拍图 `25.3/15.0`（超阈值已由 `visible_seam` 诚实标出供人工复核）。
  - 4×4 边缘密度初版启发式检测结果（阈值与 16 块数值）全部写入 `generation_note` 并按需标注 `risk='text_heavy'`。**启发式只做标注告知，绝不静默把用户选的 `'ai'` 改回 `'extend'`**。
- **审核重点、重试原则与诚实失败**：
  - 候选 `generation_method='ai'` 时自动开启严格文字核对（`strict_text_check=True`），对照原图重点查三项 QC（**货对版** `same_product` / **无乱码** `text_matches_original` / **无变形** `subject_intact` + `no_artifacts`）、**无新增元素**（`no_extra_items` / `no_prohibited_overlay`）以及上下延展背景接缝色差/伪影。
  - **绝不静默改回扩边**：AI 候选审核驳回后的自动重试沿用该格原生成方式（仍受 2 次自动重试上限约束，第 3 次不通过停在 `ai_rejected` 等人）；`POST /retry` 未显式传生成参数时沿用该格上一次的 `generation_method` / `ai_mode` / `ai_model`，仅当用户显式切回 `'extend'` 才走扩边。
  - Magpie 未配置、超时、HTTP 报错、图像损坏、比例与目标不符或低于最低分辨率时，该格返回 `SlotFailure`。方图最低 `750×750`，竖图最低 `750×1000`。

## AI 失败模式

实测整图重绘曾将「3条装」画成「了条装」，也曾缩小商品主体。有文字的候选要核对文字、数量和主体是否与参考图一致。驳回后可沿用原生成方式重做，或显式切到扩边。

## 验收清单（单件）

- [ ] `td[3]` 空位数 0，`img.image-item` 张数 = 预期（≤5）
- [ ] 每张 `naturalWidth/naturalHeight` 比值 3:4
- [ ] 已点行内「发布」并确认「提交主图修改」弹窗
- [ ] **整页刷新后**以上三条仍然成立（落位≠生效的兜底验收）
- [ ] 台账已写回（`item_id`、3:4 张数、发布时间、状态）

## 产品工作台（API 路由与状态机）

除使用 `browser-use` 手动操作页面外，系统提供淘宝/天猫 3:4 主图工作台路由，前缀为 `/api/stores/{store_id}/main-3-4`（非淘宝/天猫店铺一律返回 400）。

### 两条路径的存放目录区别（重要，切勿混淆）

- **路径一（AI 助手用 `browser-use` 手工流程）**：图片放在每店下载目录 `~/.vibe-seller/downloads/<slug>/`，由浏览器文件选择器直接读取。
- **路径二（产品工作台 `/api/stores/{store_id}/main-3-4/...` 流程）**：编排器 `generate_candidates_for_item` 默认将 3:4 候选图写入 `~/.vibe-seller/main_3_4/<slug>/`（若传入 `task_id` 则写入 `~/.vibe-seller/tasks/<task_id>/main_3_4/`）。候选图下载接口 `GET /candidates/{candidate_id}/download` 通过 `contain_candidate_path` 做路径白名单隔离，**只允许读取 `tasks/`、`stores/`、`main_3_4/` 三个目录**——放在 `downloads/` 下的图片会被工作台下载接口返回 HTTP 400 拒绝。

### 工作台接口清单

| 路由 | 作用 | 返回与失败语义 |
|---|---|---|
| `GET /items` | 分页与筛选列表（参数 `status`、`q`、`limit`、`offset`） | 返回 `WorkbenchListResponse`（门店支持性、平台、`counts` 统计、`items`）。每个 `WorkbenchItemOut` 含 `slot_occupancy_known`（是否已按格盘点）、`candidates`（按 `slot_index` 1..5 升序的每格当前活跃候选，含 `slot_index` / `generation_method` / `generation_note` / `risk` / `retry_count`）、`slot_states`（固定 5 格：`filled_on_qianniu` / `candidate` / `empty` / `no_source`）、`latest_candidate`（按 `slot_index` 升序的第 1 张未确认候选，无则取第 1 张，不再随机按时间取）及最新回写 |
| `POST /scan` | 盘点千牛 `all_sucai` 列表并入库 | 注入 CDP 驱动时调用 `QianniuScanTransport` 抓取并入库；`ALL_SUCAI_SCAN_JS` 按 `td[3]` DOM 顺序输出 5 格 `td3_slots` 写入 `slot_occupancy`（格位唯一事实来源，`None` 表示未知而非全空），同步写入 `current_3_4_images[].slot_index`，并保留 `td3_images` 与 `td3_empty_count` 兼容；状态仍按「已填满 5 格才 `done`」；重新盘点不覆盖处理中商品的状态和格级台账。未注入驱动且无 `items` 时返回 HTTP 200 `ScanResponse(ok=False, gate_resolution='human_required', detail='SCANNER_UNAVAILABLE: ...')`。遇到登录墙或页面结构不符时同样返回 HTTP 200、`ok=False`、`gate_resolution='human_required'`，且 `detail` 以 `LOGIN_REQUIRED:` 或 `PAGE_SHAPE_UNEXPECTED:` 开头，绝不伪装为空成功盘点 |
| `POST /items/{item_id}/generate` | 生成空位候选或续跑 | 默认用同格原图补 3:4 空位。指定 `slot_indices` 后可传 `target_aspect` 和有序的 `reference_slots`，支持为 1:1 与 3:4 分别生成。同格两种比例各自保存候选，已填位置拒绝覆盖。结果逐格落库，失败理由见 `last_error`，并行生成请求返回 `409`。 |
| `POST /items/{item_id}/ai-review` | 对候选做尺寸校验和视觉审核 | 可用 `candidate_id` 指定一张，或用 `slot_indices` 指定格位。按候选比例检查格式、最低分辨率、非空白和 20MB 上限。视觉审核按记录顺序使用参考图和候选图，材料不足时返回 `NEEDS_HUMAN`。结果记录在 `reviews`。`auto_retry` 默认开启，最多重做两次。AI 图沿用生成方式，扩边图切换扩边策略。 |
| `POST /items/{item_id}/retry` | 手动或自动重做候选 | 通过 `slot_indices` 或 `candidate_ids` 选择候选，可另传比例、参考图和生成选项。省略选项时沿用候选的生成设置。`automatic=True` 受自动重试次数限制。 |
| `POST /items/{item_id}/human-review` | 人工确认或退回候选 | 仅 Web UI 真实用户可调用。`candidate_ids` 或 `candidate_id` 指定当前活跃候选。人工可确认 AI 审核 `pass` 或 `needs_human` 的生成图，驳回图需重做。当前需审核的候选均确认后进入 `pending_writeback`，无需补齐无候选的空位。此调用只记录审核。 |
| `GET /items/{item_id}/writeback-plan` | 读取人工确认后的写回清单 | 返回 `store_id`、`item_id`、`status`、`ready`、`missing_slots`、`slots`。每张含格号、目标比例、候选 ID、文件名、下载地址和参考原图信息。 |
| `POST /items/{item_id}/writeback` | 提交人工确认后的候选 | 可用 `candidate_id` 或 `candidate_ids` 指定当前已确认候选。默认 HTTP 通道先核对实时空位，写入后立即回读。需要人工时返回 `gate_resolution='human_required'` 和人工上传所需的数据。CDP 只完成落位时显示 `pending_publish`。 |
| `POST /items/{item_id}/readback` | 只读核验已提交的图片 | 按当前写回通道重新读取，`per_slot` 含 `slot_index` 和 `target_aspect`。匹配后记录 `readback_status=matched`。不匹配返回 `readback_failed`，保留锁和现有写入记录。 |
| `POST /items/{item_id}/slots/{slot_index}/upload` | 按格上传本地图片。请求用 multipart `file`，查询参数 `target_aspect` 选 `1:1` 或 `3:4`，默认 `3:4`。可用 `reference_slots=1,2,3` 按顺序选原图。 | Web UI 用户操作。校验 JPG/PNG、容差内的目标比例、非空白和 20MB 上限。方图最低 750×750，竖图最低 750×1000。校验通过后按原始字节保存，重名时另存。返回候选的 `target_aspect`、`reference_images`、宽高和大小，等待人工确认。`auto_review=true` 会对照所选原图进行 AI 审核。 |
| `DELETE /items/{item_id}/slots/{slot_index}/candidate` | 撤掉工作台中指定格位、指定比例的候选图。`target_aspect` 默认 `3:4`。 | Web UI 用户操作。返回更新后的 `WorkbenchItemOut`。 |
| `GET /candidates/{candidate_id}/download` | 下载或预览候选图（`?attachment=false` 预览） | 受 `contain_candidate_path` 约束，仅放行 `tasks/`、`stores/`、`main_3_4/` 目录内文件 |

工作台 `generate` 可指定 `slot_indices`、`target_aspect` 和有序的 `reference_slots`。方图补图使用 AI 生成。AI 审核核对候选与记录的参考图，材料不足时交给人工看图。只补单格时可以确认该格候选。写回和回读按比例与格位核对，`per_slot` 返回 `target_aspect`。

### 工作台 14 个状态与业务硬规则

- **14 个状态**：`unscanned` → `missing_3_4` → `generating` → `ai_reviewing` → `ai_rejected` / `pending_human_review` → `human_rejected` / `pending_writeback` → `writing` → `pending_publish` → `readback_checking` → `readback_failed` / `done` / `skipped`。
- **AI 驳回自动重试规则**：默认自动重试 **2** 次，第 3 次还不通过就停在 `ai_rejected` 等人决策。
- **人工确认与补图分离**：人工确认（`human-review`）后必须再点击一次「补到千牛」（`writeback`）才写入，且无已验证写回契约时一律返回 `human_required`。
- **回读不一致规则**：回读发现不一致默认停止在 `readback_failed`，绝不自动重传。

### AI 审核诚实规则与网关接入要点

- **审核模型与禁用清单**：`MagpieVisionReviewer` 默认使用 `auto/gemini-4-hydrogen`。网关实测 `auto/glm-5.3` 和 `auto/deepseek-v4.1-flash` **看不到图**（前者会在文本里承认无法看图，后者会返回结构合法但 `text_seen=[]`、`product=""` 的全空 JSON），两者已在代码 `KNOWN_NON_VISION_MODELS` 中禁用；`auto/grok-4.6` 也能真读图但会把 JSON 包在 ```` ```json ```` 代码围栏里（解析器仅剥离合法围栏，并拒绝从拒绝散文里提取示例 JSON）。
- **诚实兜底原则**：只要无审核器（`get_vision_reviewer()` 为 `None`）、网关未真正摄入图片（`prompt_tokens < 500`）、模型看不到图、观察字段全空或返回无法解析，结论**必须是 `NEEDS_HUMAN`**，永远不得判为 `PASS`。
- **网关接入硬要求**：Magpie `base_url` 必须使用 **`https://`**（使用 `http://` 会触发 301 重定向使 `POST` 变成 `GET` 进而 404）；发起请求时必须携带浏览器 `User-Agent`，否则会被边缘防护拦截返回 HTTP 403（error code 1010）。

## 未验证事项（诚实边界）

- 前台商详页 / 商品发布页是否随发布同步（弹窗文案如此声称，未实测）。
- 已填 3:4 主图的再次编辑/替换路径（已绑定视频槽的替换经验不适用于本页，未实测）。
- 超过 5 张的溢出行为、非 3:4 比例图上传后的拦截表现。
- 跨多店铺/多账号并发操作本页的行为。

## See also

- `qianniu-shared` — 登录、账号校验、弹窗清理、每店下载目录。
- `qianniu-growth` — 质量分审计（发现缺主图商品）、1:1 主图修复 SOP（`references/10-bsk-channel.md` §10）。
