# Phase 3 · AI 批量自动化与通道架构

> 目标：将单件耗时 10 分钟的人工改标题/补属性压到可批处理、可续跑、可回读验证的半自动/全自动流水线。通道按可靠度排序：**千牛商品管家（官方批量）> CDP 直连（`browser-use` heredoc / Playwright）> `bsk` 扩展通道（辅助/只读快照）> 浏览器 Agent + 视觉复核 > 定时任务 > 人工**。

- `bsk` 扩展通道与 CDP 能力边界矩阵见 [10-bsk-channel.md](10-bsk-channel.md)。
- 批量标题补词两轮决策与三态安全闸 SOP 见 [11-batch-title-jev-sop.md](11-batch-title-jev-sop.md)。
- 订单/监控/日报/客服与 TOP API 资质边界（C 店不可走自研 TOP API）见 [12-top-api-channel.md](12-top-api-channel.md)。

## 通道一：千牛「商品管家」（官方批量，优先考虑）

商品列表页右侧的 AI「商品管家」面板支持对话式批量操作，常见能力包括：

`修改商品标题 / 修改商品导购标题 / 定时上架 / 修改发货时间 / 商品上下架 / 商品ID查询 / 商品巡检 / 商品搜索`

- 官方接口直连，不存在错行点歪或前端状态丢失。
- ⚠️ 面板能力随千牛版本演进，以当前页面实际提供的能力列表为准。
- ⚠️ 批量完成后仍须抽检 2~3 件的前台与编辑页展示，遵守「眼见为实」护栏。

「商品管家」无法覆盖的细粒度操作（必填属性逐项补全、自定义下拉选择、素材库上传并绑定视频、详情源码 FAQ 导入）一律走 **通道二（CDP 直连）**。

## 通道二：CDP 直连（千牛 React 后台的主力写通道）

### 在 Vibe Seller 中的标准入口（推荐，跨平台免配置）

通过 `qianniu-shared` + `browser-harness` 提供的每店 `browser-use` 包装器即可直接走 CDP（macOS / Linux / Windows 统一工作，由后台托管独立 Chrome 配置与多客户端 CDP 代理）：

- 导航用 `new_tab(url)` + `wait_for_load()`
- 读 DOM 真值用 `js(...)`（绝不靠看截图猜表格数据）
- 真实输入与点击用 `fill_input(selector, text)`、`click_at_xy(x, y)`、`press_key(...)`
- 跨域 iframe（如素材库 `market.m.taobao.com/app/crs-qn/sucai-selector-ng/`）用 `iframe_target(url_substr)` + `cdp(...)`
  > 历史注记：旧素材库域名为 `sucai.wangpu.taobao.com`，2026-11-24 实测已过期（实际页面为上述 `market.m.taobao.com/app/crs-qn/sucai-selector-ng/`），仅作历史参考，勿再用于当前操作。
- 文件上传将文件暂存至 `~/.vibe-seller/downloads/<slug>/`，通过 `upload_file(...)` 或 `Page.setInterceptFileChooserDialog` + `DOM.setFileInputFiles` 挂载（见 `browser-harness` 上传章节）

### 独立运行 Playwright `connectOverCDP`（非包装器环境参考）

若在 Vibe Seller 外部的独立脚本中连接已登录 Chrome（Chrome 136+ 限制默认用户数据目录直接开启远程调试端口），可用符号链接 / 目录联接复用现有登录态后再附加调试端口（在 Vibe Seller 内请直接用上节的 `browser-use` 包装器，勿手写端口/目录）：

- **macOS**：`ln -s "$HOME/Library/Application Support/Google/Chrome" "$HOME/.cache/chrome-cdp-profile"`，然后 `open -na "Google Chrome" --args --user-data-dir="$HOME/.cache/chrome-cdp-profile" --remote-debugging-port=9222`
- **Linux**：`ln -s "$HOME/.config/google-chrome" "$HOME/.cache/chrome-cdp-profile"`，然后 `google-chrome --user-data-dir="$HOME/.cache/chrome-cdp-profile" --remote-debugging-port=9222`
- **Windows**：用目录联接保留原配置：`mklink /J "%LOCALAPPDATA%\Google\Chrome\UDLink" "%LOCALAPPDATA%\Google\Chrome\User Data"`，然后 `chrome.exe --user-data-dir="%LOCALAPPDATA%\Google\Chrome\UDLink" --remote-debugging-port=9222`
- 连接：`chromium.connectOverCDP('http://127.0.0.1:9222')`，使用原生 `page.locator / fill / click / keyboard.insertText`（截屏优先用页面/CDP 截图，Windows 桌面兜底可用 `PrintWindow` 带 `PW_RENDERFULLCONTENT` 离屏截图）。

### ⛔ 铁律：绝不强杀浏览器进程

淘宝登录态依赖浏览器内存中的 session Cookie，强杀进程（Windows 的 `taskkill /F` 或 macOS/Linux 的 `kill -9`）会导致登录态瞬间清空、必须重新扫码。需要重启时应先提醒用户正常退出，或明确接受重新登录成本。

### React 后台四条铁律（千牛 v2 编辑页 & 光合发布器通用）

1. **禁止仅做 DOM 原生赋值 + 派发 `input`/`change` 事件**：输入框表面和 60 字节计数器看似变化，提交后 React 表单 state 未同步、重载即回退旧值。正解：走真实输入管线（`browser-use` 的 `fill_input` 或 Playwright `locator.fill()` / `keyboard.insertText()`）。
2. **禁止用 `el.click()` 代替真实指针事件**：React 根事件委托常忽略合成 `.click()`（弹窗确定钮、素材卡片、下拉 trigger 均会静默无效）。正解：使用 `click_at_xy(x, y)` 或 Playwright `locator.click()`；仅在确认覆盖层拦截且经过实测的按钮（如提交按钮兜底）才使用原生 `btn.click()`。
3. **长中文文本输入**：聚焦输入框 → 全选（macOS `Meta+A` / Linux & Windows `Control+A`，或先清空）→ `type_text` / `keyboard.insertText(text)`，避开逐字 IME 干扰。
4. **覆盖层与跨域 iframe 拦截**：悬浮提示面板、手机预览 iframe、`browser-skill-overlay` 高亮层会吞掉点击且按 `Esc` 无效 → 先通过 `js(...)` 将干扰覆盖层设为 `display:none` 或移除，再做坐标点击；嵌套 iframe 内元素按宿主 iframe 的 `getBoundingClientRect()` 叠加帧内坐标换算视口坐标点击。

### 千牛 v2 编辑页实战坑（CDP 通道）

- **「恢复上次编辑会话」重定向陷阱**：直接改地址栏 `itemId` 可能被跳回上一次编辑的商品。换商品务必关闭旧标签页，从商品列表/质量分页的行内链接或新标签进入，并**在编辑页复核当前标题与 `itemId`**。
- **SKU 表格虚拟滚动 + 固定列跨子树**：行内输入框与表头常不在同一 DOM 子树，定位时按「列头中心 `x` ↔ 输入框中心 `x`（±50px）」对齐匹配。
- **SKU 搜索标题长度口径**：按 1 汉字 = 2 字符计算（20~30 字符 = 最多 15 汉字），错误提示一次只展示第一条。
- **详情页 FAQ「源码导入」法**：点编辑器「源码」→ 写入隐藏 `textarea` → 切回富文本 → 点「导入」。首次导入可能未落库，**必须确认画布已渲染出导入文案后再提交**。
- **自定义下拉属性（CDP 可自动化）**：点 trigger 展开（检查 `aria-expanded`）→ 等待异步选项浮层加载约 2~2.5 秒 → 用真实鼠标点击目标选项。
- **批量按 ID 筛选**：商品列表与质量分页搜索框支持「多个 ID 以逗号或空格分隔」，批量定位最稳妥。

### 结构化判定辅助与跨平台编码纪律

- 批量任务中的重复微决策（字段匹配、填后 diff 复核、评论分类与合规预检）可交给低成本结构化分类/判定调用，只输出枚举选项与置信度；**置信度 < 0.5 一律弃用并回退确定性 DOM 规则或人工**。
- **跨平台 UTF-8 纪律**：传递中文参数、标题或 JSON spec 时，一律通过 Python UTF-8 文件读写或标准输入传递，避免不同系统终端默认编码（例如旧版 Windows 终端的 GBK）引发中文乱码。

### 截屏与本地 OCR 兜底

- 优先使用浏览器内置截屏（`capture_screenshot()` / `page.screenshot()`），不依赖桌面窗口是否置顶，也不受锁屏或远程桌面断开影响。
- 每次截图使用唯一文件名或在读图前确认时间戳，防止工具缓存旧帧。
- 若多模态视觉能力暂时不可用，可将截屏交给本地 OCR（如 RapidOCR ONNX Runtime）提取行级坐标与文字做只读复核，但一切结构化数据仍以 DOM 真值为准。

## 通道三：浏览器 Agent + 视觉复核（双通道兜底）

使用通用浏览器 Agent 扩展或坐标操作工具时，必须将「动作」与「复核」拆分：

| 通道 | 职责 | 原则 |
|---|---|---|
| **动作通道** | 点击、输入、按键、开标签 | 单次只派**单一原子动作**；口头“完成”不可信 |
| **复核通道** | DOM 读取 + 新拍截屏确认 | 每次写操作后**必复核**；DOM 与新截图为准 |

**可靠打字指令三句话**（写操作必带）：

1. 「设置完成后再读取一次实际值做自我校验；若读回值不等于目标文字，重试一次后再读。」
2. 「整体赋值输入框，不要依赖平台快捷键组合。」
3. 「按步骤完成当前字段操作，中途不要停下来反复询问确认。」

> 无论 Agent 如何回报成功，提交前必须重新读取 DOM 字段值与字数计数器，提交后必须确认 `success.htm` 并重载回读。

### 提交被拦的特殊场景：详情页失效图

若提交报「商品描述内容保存失败 / 引用图片失败」（提示某历史图片已被删除）且「优化建议」出现详情错误：

- 反复重试提交或「高级编辑 → 保存并退出」均无法清除失效引用。
- 唯一解法：先保留已编辑的新标题草稿，**转人工**进入智能详情 hover 删除失效图模块，再点提交。

### 判人工项清单（批量任务止损红线）

| 任务项 | 通道判定 |
|---|---|
| 文本框属性（如 SKU 材质列、型号框） | 可自动化（CDP 真实输入 + 重载回读） |
| 自定义下拉属性（combobox + 异步浮层） | **CDP 通道可自动化**（展开 → 等 2.5s → 真实点击）；纯桥接/坐标通道判人工 |
| 折叠在「展开补充更多信息」内且无法唤出的字段 | 判人工并在台账标注 |
| 详情页 FAQ 粘贴（源码导入验证仍不落库时） | 判人工 |
| 「问大家」与评价管理 | 判人工（Web 不可达，入口仅在千牛客户端） |
| 详情页失效图模块删除 | 判人工 |

**统一止损规则**：同一操作尝试 **2 次** 仍失败或错位，立刻判人工、写入台账、继续下一件，绝不原地死磕。

### 多会话共享浏览器与后台渲染注意

- 多任务共享同一浏览器实例时，应使用 `browser-use --worker N` 分配独立 tab 槽位（见 `browser-harness`），切勿混用同一活动标签导致互相切页。
- 窗口在后台时截图可能冻结为旧帧，但 CDP DOM 读取与元素操作照常工作；凡依赖视觉坐标的确认都必须基于最新截取的画面。

### 故障速查表

| 症状 | 处理 |
|---|---|
| 编辑页报「类目为空」 | 从质量分页或出售中列表的行内「编辑」链接进入，勿手拼无上下文 URL |
| 改了字段、计数器也变了，但重载回退旧值 | React state 未同步；改用 CDP 真实输入管线（铁律 1）并检查是否混用了 `bsk fill` |
| 点击提交没反应 | 检查 `elementFromPoint` 是否被悬浮预览 iframe 或 `browser-skill-overlay` 挡住，先隐藏覆盖层再点 |
| 搜索商品结果 0 件但确认在售 | 清空标题栏残留词，改用「商品 ID」输入框精确检索；或检查台账关键词是否与真实品类串行 |
| 提交报「引用图片失败」 | 详情页含失效图片模块，转人工删除该模块后再提交 |
| 用户正在手动操作同一浏览器 | 立即暂停写操作或退回只读模式，避免人机抢焦点 |
| 锁屏/后台后坐标点击落空 | 坐标注入依赖桌面焦点，切换至 CDP 协议直连（通道二） |

## 通道四：定时任务（轻读轻写评论巡检）

逛逛发布后的评论区是重要 B2B 询盘入口，可按需配置定时巡检（如每 4 小时）：

- 先区分作者自评与买家评论（作者历史评论通常带有「删除」操作项）。
- 买家评论分级为「选型提问」与「普通闲聊」，仅对提问类输出专业回复（参考 [templates.md](templates.md) §7）；拿不准的生成草稿交人工审核。
- **合规红线**：自动回复发送前必须过合规校验（零电话、零微信、零站外链接），并落盘回复台账留痕。
- 边界：逛逛评论在 Web 光合端可达；「问大家」仅在千牛客户端，定时任务不触达。

## 自动化专项护栏（叠加在 SKILL.md 六条黄金护栏之上）

1. **绝不触碰价格、库存、SKU 规格、运费模板**；非实物链接（补贴/赠品/专拍）永久排除出队列。
2. 每件商品必须看到 `success.htm` 且**重载回读确认**才记为 `done`。
3. 连续 2 件失败立即中止整批任务，记录台账与现场交人工接管。
4. 批量写操作按每批 **5~10 件** 分批推进，保持风险可控、便于抽检。
5. 同一难项连续 2 次不成就地判人工并写回台账，保障整体推进效率。
