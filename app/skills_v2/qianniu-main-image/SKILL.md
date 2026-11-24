---
name: qianniu-main-image
description: "淘宝/天猫千牛卖家 3:4 主图补齐技能：在「素材中心」页为每件商品补齐至多 5 张 3:4 主图（推荐 1440x1920）。覆盖已实测的完整闭环：列表行结构、td[3] 空位点开跨域「选择图片」iframe（market.m.taobao.com/app/crs-qn/sucai-selector-ng/）、本地上传、必须点卡片本体、确定(N)、行内「发布」与「提交主图修改」确认、刷新回读验收。含核心规则「落位≠生效」（确定只进表单态，发布才持久化，未发布即刷新全部丢失）、两种零改动扩边法（纯色渐变 / 模糊底）、带营销文字主图禁止 AI 重绘的失败模式、第 i 张 3:4 对应第 i 张 1:1 的映射。构建在 qianniu-shared 之上。English triggers: fill Taobao 3:4 main images, Qianniu sucai main image, publish 3:4 ratio 1440x1920 main images."
allowed-tools: Bash(browser-use:*)
requires: [qianniu-shared]
---

# 千牛 3:4 主图补齐（素材中心 · Taobao / Tmall）

先加载 `qianniu-shared`（扫码/滑块人工登录、确认当前登录 `店铺名:子账号名` 与绑定店铺一致、关推广弹窗、SSO）以及 `browser-harness`（`browser-use` 0.13 heredoc 浏览器驱动接口）。

本技能解决：商品在移动端需要 **3:4 主图**，而多数老商品只有 1:1 主图，素材中心列表的 3:4 列是空的。本页闭环已在真实店铺完整跑通并回读验证（2026-11-24）。

> 上游参考（`refs/taobao-shop-growth`）只有 1:1 主图替换 SOP 与视频绑定，没有 3:4 补齐实现；本技能是自研沉淀。

## 适用入口

页面：`https://myseller.taobao.com/home.htm/SellManage/all_sucai?current=1&pageSize=20`（素材中心，容器 `#icestarkNode`）。

- 按商品名或 `ID:xxx` 定位行；分页参数 `current=N`（`pageSize=20`）。
- 未登录时页面会重定向到登录页——回到 `qianniu-shared § 2` 人工登录后重来。

## 三条硬规则（先于一切流程）

1. **落位≠生效**：「确定」只是表单态，**「发布」才持久化**。实测传 3 张只发布 1 张，刷新后只剩 1 张，另 2 张静默消失。**发布前刷新/重开页面 = 全部未发布内容丢失，且无任何提示**。所以每件商品必须「落位 → 发布 → 刷新回读」一气呵成，绝不中途刷新。
2. **每件至多 5 张，第 i 张 3:4 对应第 i 张 1:1**：从该商品第 i 张 1:1 主图派生第 i 张 3:4 主图，保持顺序与多样性；**禁止**用 1 张原图生成 5 个变体。1:1 主图不足 5 张时按实际数量补齐（上限 5）。
3. **带营销文字的主图禁止 AI 重绘**：图生图模型会把中文重绘成乱码（实测「3条装」→「了条装」、「AAA级」字形歪掉）且商品缩小。带文字主图第一版必须走零改动扩边；任何 AI 路径必须先裁掉文字带（见 § AI 失败模式）。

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
8. **整页重新加载后回读（验收，不可省）**：断言该行 `td[3]` 内 `img.image-item` 数量与已发布张数一致、空位 `.image-empty` 数量为 0，且每张 `naturalWidth/naturalHeight` 比值为 3:4（240×320 / 1440×1920 等）。回读不过 = 未生效，重新走发布。

批量推进：每批 5~10 件，完成一件（回读通过）写回台账一件，中断后从台账续跑（跳过 `td[3]` 已满的行）。

## HTTP 直连通道（实测协议）

工作台的「补到千牛」默认仍走 CDP。部署时显式设置 `VIBE_MAIN_3_4_WRITEBACK_CHANNEL=http` 才会改走 HTTP 上传、发布与发布后只读校验；仍须先人工审核，再点「补到千牛」。该通道复用系统管理的店铺会话备份，不读取 M38 外部浏览器的 Cookie，也不会自动回退到 CDP 写入。没有有效会话时，登录绑定的受管浏览器并打开素材中心，待系统保存会话后再重试。验证码或风控必须人工处理，系统不会自动重试请求。

- **上传**：向 `https://stream-upload.taobao.com/api/upload.api` 发 `POST`，查询参数为 `_input_charset=utf-8`、`appkey=tu`、`folderId=0`、`picCompress=false`、`watermark=false`。multipart 的 `file` 携带候选图；JSON/JSONP 中的 `object.url`、`object.pix`、`object.fileName` 分别成为该格的 `url`、`pix`、`name`。
- **发布**：向 `https://h5api.m.taobao.com/h5/mtop.taobao.sell.pc.manage.async/1.0/` 发 `POST`。唯一表单字段 `data` 是一个 JSON 字符串，包含 `url: '/taobao/manager/fastEdit.htm?optType=sucaiEditItem&action=submit'` 和字符串 `jsonBody`。后者解码为 `{itemId, columnsData: [{itemId, images: {value: 原有1:1数组}, threeToFourImages: {value: 5格数组, isAsyncCrop: false}}]}`，空格用 `{"url":""}` 占位。
- **1:1 保护**：发布前用只读 `table.htm` 按商品 ID 读取当前 `images.value`，按原顺序保留全部记录，不补造缺图；读取失败、数据不完整或上传期间发生变化都不发布。收到业务成功响应后再用同一接口核对原有 1:1 与全部 3:4 格的 URL、`pix`，不一致就锁定并停止，绝不自动重传。

**已验证**：页面上传、发布报文结构；HTTP 只读 `queryTabNum`、`table.htm` 可返回 `SUCCESS::调用成功`。实测签名与 `lib-mtop` 2.6.1 的 H5 源码一致，签名凭据有效期和风控触发条件仍未知。

**未验证：无授权测试商品 + 最终 HTTP 头未联机复验。** 早期独立只读成功探针与最终默认 HTTP 头不完全相同；最终代码未联机验证，不能推广为 HTTP 写入已可用。前台实际同步情况也未验证。

人工验收：在隔离服务中启用 HTTP，并使用用户授权的测试商品。记下 1:1 主图顺序和现有 3:4 URL，上传合规候选并人工审批，点一次「补到千牛」。检查工作台显示 `done` 且回读匹配，再到千牛素材中心确认目标格是新图、1:1 主图未变。若显示 `human_required` 或 `readback_failed`，停止写入，先确认千牛上的实际状态。要恢复默认 CDP 通道，移除 `VIBE_MAIN_3_4_WRITEBACK_CHANNEL` 后重启服务；有回读锁时须先人工检查、显式解锁并重新审批，不能切换通道后直接重传。

## 生成 3:4 图：两种已验证的零改动扩边法（原图像素一个不改）

两种方法都不改商品本体像素，只做背景延展，规避 AI 重绘的乱码与变形风险（也规避货不对版）。原图不足 200px 时按官方 `尺寸不小于200px` 拒绝并回退人工。

### 法一：纯色渐变扩边（白底商品图用）

取原图上下边缘均色（对边缘条带取样均值），向上下做线性渐变填满 1440×1920，原图原尺寸居中。适合影棚白底图——背景本来就是近纯色，渐变与原背景无缝衔接。

### 法二：模糊底扩边（实拍场景图用）

原图 `cover` 到 1440×1920 后 `GaussianBlur(48)` 作为背景层，原图等比缩放至 1440 宽居中叠上。适合实拍场景图。

### 选错方法的可见后果

实拍场景图（背景有明暗/景深）用**法一**纯色扩边，会在原图边界处露出一条明显浅色带；反过来白底图用法二会把虚影噪点引入本该干净的背景。判断依据：边缘取样色方差小（近纯色）用法一，否则用法二。

### 法三：AI 生成（工作台）

工作台默认仍走零改动扩边（`generation_method='extend'`），支持在请求体中按整件（`generation_method='ai'`）或按格（`generation_methods={'1': 'ai', ...}`）显式启用 AI 生成，底层复用 `app.vision.generate_image`（Magpie 通道、`aspect_ratio='3:4'`，工作台默认模型 `gptfree-pool/gpt-image-2.6`，实测 `auto/MiniMax-Image` 当前返回 HTTP 502），输出规范为 `1440×1920` 3:4 JPEG，文件名加 `_ai` 后缀（`1_<itemId>_<n>_ai.jpg`），与扩边候选 `1_<itemId>_<n>.jpg` 并存供人工对照、互不覆盖。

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
  - Magpie 未配置、超时、HTTP 报错（如网关返回 502）、返回图非 3:4、分辨率低于 `750×1000` 或文件损坏时，该格如实报告类型化 `SlotFailure` 且不产候选，**绝不拿扩边图冒充 AI 图**，其余格不受影响。

## AI 失败模式（为什么第一版不许 AI 重绘）

实测把带营销中文的主图整图喂给图生图模型：

- 中文被重绘成乱码：「3条装」→「了条装」，「AAA级」字形歪掉。
- 商品在画面里**缩小**（模型重绘整体构图，主体占比下降）。

因此：**带文字的主图第一版必须走零改动扩边，不能重绘**。若后续确需 AI 增强画面，必须先裁掉文字带再送模型，且裁剪比例与送图策略未验证，输出必须过视觉 QC，不合格直接退零改动扩边，不反复返工。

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
| `POST /items/{item_id}/generate` | 触发按格出图（允许 `unscanned` / `missing_3_4`，或在中断后存在未生成空位时续跑） | 依据 `slot_occupancy` 仅对「千牛为空位且有对应第 i 张 1:1 原图」的格生成，不覆盖千牛已填格（`slot_occupancy` 未知时退回按原图 1..N）；逐格生成并逐格落库（中断续跑跳过已完成格，保留前序候选与审核结论），每格记录 `slot_index`、`generation_method='extend'`、`generation_note`、`risk='none'`、`retry_count`，成功后进入 `ai_reviewing`；类型化失败（如 `no_source_images` / `no_usable_images`）时退回并记录 `last_error`，返回 HTTP 200 `WorkbenchItemOut`；已在 `generating` 或无可补空位时返回 `409` |
| `POST /items/{item_id}/ai-review` | 逐格两层 AI 审核（带原图对照，可选 `auto_retry`） | 对该商品每个未审活跃候选逐格审核并逐格落库：先做确定性检验（存在性、格式、≥750×1000、3:4 比例、非空白、≤20MB），通过后再调用视觉审核器（配置 Magpie 时为 `MagpieVisionReviewer`，未配置则为 `None` 并输出 `NEEDS_HUMAN`），`messages` 固定按「图 1 为第 i 张 1:1 原图、图 2 为 3:4 候选」顺序发送，原图原有文字不算违规，仅候选新增文字/元素或改坏原有文字才算问题（沿用原有 7 个 `VISION_CHECK_KEYS`）。响应新增 `reviews` 数组（每格一条）。商品级汇总：全格 `pass`/`needs_human` 转 `pending_human_review`，任意格 `reject` 且重试耗尽停在 `ai_rejected`（绝不因部分通过而标完成）。`auto_retry=True` 时仅重做被驳回格并在 `flat_gradient <-> blurred_cover` 间切换扩边方式；**默认最多自动重试 2 次，第 3 次仍不通过停在 `ai_rejected` 并返回 `parked=True` 等人处理** |
| `POST /items/{item_id}/retry` | 手动或带上限按格重试出图 | 请求体支持 `slot_indices`（数组）或 `candidate_ids` 仅重做指定格（不动已通过/已确认格），未指定时默认只重做被驳回/退回的格，重试自动切换扩边方式。支持从 `ai_rejected`、`human_rejected`、`pending_human_review`（指定格或存在退回格）、`skipped` 进入 `generating`（`automatic=True` 受 2 次上限约束，超限返回 `409`） |
| `POST /items/{item_id}/human-review` | 逐格人工审核确认或退回 | 仅 Web UI 真人用户可调用（`ai_bot` 返回 `403`）。请求体支持 `candidate_ids`（多张）与 `candidate_id`（单张兼容）：`approve` 仅确认所选格，其余格保持原状，只有全部需补空位均已有确认候选时才转 `pending_writeback`，否则停在 `pending_human_review` 并在 `last_error` 写明还差哪几格；`reject` 仅退回所选格（部分退回留在 `pending_human_review` 便于继续审核或单格 `/retry`，全部活跃格退回则转 `human_rejected`）。**只记录确认，绝不自动写入千牛** |
| `GET /items/{item_id}/writeback-plan` | 获取本次待补图清单（按格号升序） | 返回 `WritebackPlanResponse`（`store_id`、`item_id`、`status`、`ready`、`missing_slots`、`slots`），其中 `slots` 列出全部已人工确认候选的 `slot_index`、`candidate_id`、`image_path`、`filename`、`download_url`、`source_index`、`source_image_url`，供多图写入与人工兜底复用 |
| `POST /items/{item_id}/writeback` | 人工确认后显式点击「补到千牛」 | **类型化闸门**：人工确认后必须再点一次才触发写入；未传 `candidate_id` 时配合仓储 `approved_candidates_for_item` 取全部已确认候选；未注入已验证路由 + 已登录店铺会话 + 传输层时，默认返回 `gate_resolution='human_required'`、`gate.code='unverified_writeback_route'`，并给出 `download_url` 与 `manual_upload_url` 供人工上传（不得向用户承诺未验证的自动写回一定可用）。若仅落位未点击行内「发布」确认，则停在 `pending_publish` |
| `POST /items/{item_id}/readback` | 刷新后只读回读验收 | 重新读取千牛 `td[3] img.image-item` 且绝不自动重传。核对一致转 `done`；**回读不一致默认停止在 `readback_failed`（`auto_reupload_allowed=False`），绝不自动重传** |
| `POST /items/{item_id}/slots/{slot_index}/upload` | 按格上传本地 3:4 主图（multipart `file`，上限 20MB，可选 `auto_review=true`） | 仅 Web UI 真人用户可调用（`ai_bot` 返回 `403`，非淘宝/天猫店铺返回 `400`）。先做确定性校验（能解码、JPG/PNG、3:4 比例容差内、宽高 ≥ 750×1000、≤ 20MB、非空白/纯色图，不静默压缩/裁切/改比例），任一项不达标返回 `400` 并给出具体实测值。通过后原子落盘至 `~/.vibe-seller/main_3_4/<store_slug>/1_<itemId>_<slot_index>.<ext>`（同名自动加时间戳后缀防覆盖，路径经 `contain_candidate_path` 白名单校验，拒绝路径穿越）。返回该格新的 `CandidateOut`（`generation_method='upload'`、`model=''`、`generation_note` 含「用户上传」、`risk='none'`、`width`/`height`/`size_bytes`），商品推进至 `pending_human_review`（不绕过人工确认与补到千牛）。默认不做 AI 审核；显式传 `auto_review=true` 时走逐格双图对照审核（原图 + 新上传图），驳回则转 `ai_rejected` |
| `DELETE /items/{item_id}/slots/{slot_index}/candidate` | 撤掉指定格位的工作台候选图 | 仅 Web UI 真人用户可调用（`ai_bot` 返回 `403`）。只撤掉该格未发布的工作台候选图，不修改千牛线上图片；返回更新后的 `WorkbenchItemOut` |
| `GET /candidates/{candidate_id}/download` | 下载或预览候选图（`?attachment=false` 预览） | 受 `contain_candidate_path` 约束，仅放行 `tasks/`、`stores/`、`main_3_4/` 目录内文件 |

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
