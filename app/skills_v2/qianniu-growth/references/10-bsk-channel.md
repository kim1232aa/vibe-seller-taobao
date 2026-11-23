# Phase 3 · CDP vs `bsk` 扩展通道边界与千牛 React 后台配方

> 定位：明确 **CDP 通道（主力写通道）** 与 **`bsk` 浏览器扩展通道（只读巡检/跨 iframe 快照/独立浏览器兜底）** 的已验证能力边界，沉淀千牛 v2 编辑页字段标记、三态安全闸、视频绑定定案与「主图无商品主体」修复 SOP。

## 1. CDP vs `bsk` 通道能力边界矩阵（动手前必看）

在 Vibe Seller 中，每店已内置 CDP 驱动的 `browser-use` 包装器（见 `qianniu-shared` + `browser-harness`），**所有写操作默认直接走 CDP**。仅当外部独立环境未开启 Chrome 远程调试端口、且禁止重启浏览器保登录态时，才引入 `bsk` 扩展通道，且严格遵守下表边界：

| 操作场景 | CDP 通道（`browser-use` / Playwright） | `bsk` 扩展通道 | 结论 |
|---|---|---|---|
| **宝贝标题修改（持久化）** | ✅ 真实输入（`fill_input` / `keyboard.insertText`）+ 真实点击提交，重载回读持久化 | ❌ `bsk fill` / 原生 setter 会让 60 字节计数器变化甚至跳 `success.htm`，但重载即回退旧标题 | **宝贝标题写入一律走 CDP** |
| **导购标题修改** | ✅ 稳定持久化 | ✅ 无字节联动，实测 `bsk fill` 可持久化 | 均可，优先 CDP |
| **自定义下拉属性** | ✅ trigger 展开 → 等异步浮层 2.5s → 真实点击 | ❌ 浮层选项不稳定/不可靠 | **走 CDP** |
| **商品视频绑定（`market.m.taobao.com/app/crs-qn/sucai-selector-ng/` 跨域 iframe；旧域名 `sucai.wangpu.taobao.com` 已于 2026-11-24 核验过期，仅作历史注记）** | ✅ 真实鼠标选中卡片 + 点「确认上传」+ **同脚本无缝点击提交** | ⚠️ `bsk snapshot` 可穿透跨域 iframe 读状态，但 `bsk click` 点不到 hover 复选框 | **读/取证可用 `bsk`，选定绑定+提交必须走 CDP** |
| **文件上传（主图/视频）** | ✅ `upload_file` / `DOM.setFileInputFiles`（暂存至每店下载目录） | ❌ 隐藏 `input[type=file]` 报无几何区域；缺扩展「允许访问文件网址」权限报拒绝 | **走 CDP** |
| **全店列表抓取 / SERP / 只读快照** | ✅ `js(...)` 稳定抓取 | ✅ `bsk evaluate` / `snapshot` 稳定 | 均可 |

## 2. `bsk` 扩展通道核心命令与跨平台注意

前提：Chrome 已安装对应扩展且 `bsk` 可执行文件在 `PATH` 中（macOS/Linux 通常为 `~/.local/bin/bsk`，Windows 为 `%USERPROFILE%\.local\bin\bsk.exe`；禁止在脚本中硬编码个人主机绝对路径）。

```bash
bsk session start --no-focus
bsk navigate --session <sid> <url> --wait-until domcontentloaded --timeout 60s
bsk evaluate --session <sid> "<JS表达式>"
bsk fill --session <sid> --selector <css> --value "<文本>"
bsk press --session <sid> <键名> [--selector <css>]
bsk click --session <sid> --selector <css>
bsk screenshot --session <sid> --out <png路径>
bsk tab list --session <sid>
bsk tab close --session <sid> <tabId>
bsk session list
```

- **跨平台 UTF-8 传参**：不要直接在终端命令里拼接含中文的长参数（Windows PowerShell 5.1 给原生 `bsk.exe` 传参会吞/乱码中文）。统一用 Python 或 Node.js 将 spec 写成 UTF-8 JSON 文件（无 BOM），通过 `subprocess.run` / `spawnSync` 以参数数组形式调用 `bsk`，JS 片段单独存放 `.js` 文件读取。
- **`--no-focus` 窗口移出视野（防遮挡但不碰用户窗口）**：`--no-focus` 创建的 Agent 窗口仍可能出现在屏幕上，如需移到屏幕外，**只移动 title 精确匹配当前导航页的窗口**，绝不动用户自己的标签页/窗口：
  - **Windows**：用 Win32 `SetWindowPos` 将精确匹配标题的窗口移到虚拟屏幕右侧外（`vs.Right + 400`）。
  - **macOS**：可通过 AppleScript（`System Events` 设置窗口 `position`，需辅助功能权限）按精确标题移动；若无权限则保持窗口可见，接受不遮挡手动工作流。
  - **Linux**：X11 下可用 `wmctrl -r "<精确标题>" -e ...` / `xdotool` 移出屏幕；Wayland 不允许程序任意改窗位，保持窗口可见即可。
- **会话高频超时与幂等性**：`bsk` 会话在 2~3 分钟闲置或长链后可能静默失效（报 `session not registered or already stopped`）。务必把一次任务串成**单脚本串行链**，每件商品操作前执行 PRE 状态校验，失效即重建会话重跑。
- **用户标签页保护**：`tab list` 中仅可关闭 `scope=agent` 的纯数字 `tabId`，严禁触碰 `scope=user` 的用户标签页；操作完成后用 `bsk session list` 确认无残留会话。

## 3. 千牛 v2 编辑页字段两步标记配方（CDP / `bsk` 通用）

编辑页 URL：`https://upload.taobao.com/auction/publish/edit.htm?item_num_id={ID}&auto=false&itemId={ID}`（自动跳转 `item.upload.taobao.com/sell/v2/publish.htm`）。

- **进页必按 `Esc`** 关闭「商品发布提示」浮层，并切换到「基本信息」标签。
- 字段容器统一为 `.sell-component-info-wrapper-wrap`，标签在 `.sell-component-info-wrapper-label`。
- **两步标记法**：先 `evaluate` 给目标控件写入 `data-tbop` 属性，再用稳定选择器操作：

| 字段 | 标记规则（在 wrapper 内按 label 匹配） | 操作选择器 |
|---|---|---|
| 宝贝标题 | label 含「宝贝标题」的 `input`/`textarea` → `data-tbop="btitle"` | `[data-tbop='btitle']`（**写入仅走 CDP**） |
| 导购标题 | label 含「导购标题」 → `data-tbop="guide"` | `[data-tbop='guide']` |
| 型号 | label 含「型号」 → `data-tbop="model3"` | `[data-tbop='model3']` |
| 品牌 | label 精确「品牌」的 `.next-select` → `data-tbop="brand"` | `[data-tbop='brand'] input` |
| 提交按钮 | 文本精确等于「提交宝贝信息」的 `button` → `data-tbop="submit"` | `[data-tbop='submit']` |

**品牌联想框注意**：

- 品牌下拉是虚拟化列表；**绝不在品牌输入框按 `Enter`**（会误触发表单提交），收起下拉一律用 `Escape`。
- 填写品牌时，必须在填入后**当场点击联想下拉菜单 `.options-content` 中的匹配项**；若联想菜单未弹出或未点中，React 在失焦/提交时可能丢弃该值。

## 4. 提交四步与重载回读闭环

```
1. submit_guard：
   - 定位「提交宝贝信息」按钮 → scrollIntoView → 标记 data-tbop="submit"
   - 移除/隐藏残留 overlay（如 browser-skill-overlay 或关闭状态的 .options-content）
   - activeElement.blur()
2. CDP 真实点击 [data-tbop='submit']（若被扩展高亮层拦截，见 §8 兜底）
3. 等待跳转，核对 URL 形如：
   https://item.upload.taobao.com/sell/v2/success.htm?primaryId={ID}&catId=...&isEdit=true
   且页面含「商品提交成功」+ 基础分 + 扶优分
4. 重载回读（不可省）：重新打开该商品编辑页，逐字段读回实际值与目标值完全一致才标记 done
```

## 5. PRE / FILL / POST 三态安全闸（批量必选）

批量任务每件商品必须通过三态校验，任意一态不符立即 `SKIP`、绝不提交：

```
PRE  = 加载编辑页 → 读取当前宝贝标题 → 必须匹配预期旧标题（防会话失效、防重定向串品）
FILL = CDP 真实输入新值 → 读回输入框值 + 校验错误数为 0 + 字节数 ≤ 60（先过 title_validator.py）
POST = 提交后 URL 含 success.htm 且 primaryId == 目标 item_id → 重载编辑页回读一致
```

> 当会话静默失效导致 `PRE` 读到空标题时，安全闸会自动拦截整批 `SKIP` 实现零误提交，重建会话即可幂等续跑。

## 6. 数据采集配方（选品与观测）

- **全店在售扫描**：访问 `https://myseller.taobao.com/home.htm/SellManage/on_sale?current=1..N&pageSize=20`（⚠️ `pageSize=100` 不支持会返回空数据），抓取 `document.body.innerText` 后交给 `.claude/skills/qianniu-growth/scripts/quality_score_parser.py parse` 自动提取 `ID:(\d{10,})`、基础分、扶优分与待办清单。
- **搜索竞品采样**：`https://s.taobao.com/search?q={encodeURIComponent(关键词)}` 提取首屏商品卡；⚠️ 翻页参数 `s=44` 会被平台回退第 1 页，位次结论以首页为准。
- **千人千面口径**：卖家登录态排名 ≠ 买家自然排名（受画像/地域/设备影响），报告须注明观测视角，或结合综合排序与销量排序双采。
- **详情页「问问 AI」探针**：Web 端无独立千问购物搜索页（`ai.taobao.com` 是旧站）；商品详情页的「问问 AI」输入框（`textarea[class*='textarea--']`）可直接提问验证商品结构化参数是否被 AI 正确读懂。

## 7. 红线（通道无关，每次必守）

1. **绝不强杀/强退 Chrome**（丢失内存态登录 Cookie）。
2. 永不未经授权修改价格、库存、SKU 规格表、运费模板。
3. 台账驱动：每件三态证据与回读结果落盘，中断后从台账续跑。
4. 同一操作连败 2 次即停手汇报，不盲目重试。
5. 绝不触碰用户个人标签页。

## 8. 实测高频坑位汇总

1. **`BROWSER-SKILL-OVERLAY` 挡住提交按钮**：点击选择器返回成功但页面无跳转时，执行 `document.elementFromPoint(cx, cy)` 排查；若命中 `browser-skill-overlay`（移走后可能再生），先在点击前移除该 overlay 节点，或在确认焦点后用 JS 原生兜底 `btn.scrollIntoView({block:'center'}); btn.click();`。
2. **宝贝标题框 `bsk fill` 不持久化（已结案）**：`bsk` 的 `fill`、`click→fill→Enter`、`nativeInputValueSetter + input/change` 均可能让 60 字节计数器同步并跳 `success.htm`，但重载后仍是旧标题。**计数器同步 ≠ React 表单 state 同步**。已验证正解：**CDP 真实键入**（`browser-use` 的 `fill_input` 或 Playwright `locator.click` → 全选 → `keyboard.insertText` → 真实点击提交 → `success.htm` → 重载回读）。点击前务必移除 `browser-skill-overlay`。
3. **品牌联想丢值**：`fill` 后未点中 `.options-content` 联想项会被 React 丢弃；两步间不要插入多余重渲染。
4. **类目属性折叠**：未填长尾字段被收进「展开补充更多信息」且点击无法展开时，无稳定自动化唤出配方，先确认字段可见再纳入批处理。
5. **列表页多选筛选器坑**：详见 [13-quality-score-audit.md](13-quality-score-audit.md) §3（JS 点击菜单项只挂 tag 不查、多选是 AND 交集）。
6. **`fromAIPublish=true` URL 参数**：导航到 `publish.htm?itemId={ID}` 后平台可能自动追加该参数，不代表进入了复制发布页；**唯一判定标准仍是标题框是否已载入该商品的原有标题**。

## 9. 商品视频绑定（选择视频弹窗）已验证定案

**完整流程**：编辑页点击空视频槽（`emptyVideo` 态）→ 弹出「选择视频」（`market.m.taobao.com/app/crs-qn/sucai-selector-ng/` 跨域 iframe）→ 上传或选择已有视频 → 点「确认上传(n)」→ 封面落入视频槽 → **同一脚本内立刻点击「提交宝贝信息」**（视频绑定只存于表单内存态，重载页面会直接丢失）。

> 历史注记：本节与下文原先写作 `sucai.wangpu.taobao.com`，2026-11-24 实测核验该域名已过期，实际素材库 iframe 为 `market.m.taobao.com/app/crs-qn/sucai-selector-ng/`；旧域名仅作历史参考，勿用于当前操作。

**能力与画质定案**：

- `bsk snapshot` 可穿透跨域 iframe 做只读取证，但 `bsk click` 无法点中卡片 hover 复选框。
- **最可靠写通道 = CDP 真实鼠标选中 + 确认上传 + 同脚本无缝提交**（注意确认后 iframe 易 detach/重置，不要拆成多轮手工间隔，绑定与提交一气呵成）。
- 已绑定视频的槽位再次点击会打开预览播放器而非选择器；替换需通过播放器菜单的「替换 / 删除 / 视频裁剪」。
- **画质门槛**：`720×720` / 低码率容易触发「画质不足」；统一使用 `.claude/skills/qianniu-growth/scripts/video_carousel.py` 生成 **`1080×1080` + `CRF 17` + `2.5M` 码率、头帧为完整白底产品图** 的轮播 MP4。
- 避免使用容易篡改商品材质/外观的第三方 AI 图生视频服务，防止货不对版引发售后纠纷。

## 10. 「主图无商品主体」修复 SOP 与上传边界

巡检提示「第一张主图缺失商品主体，或被文案完全遮挡」时的标准修法：

1. **下载定性**：读取编辑页 1:1 主图区首图 `img.src`，去掉缩略图后缀（如 `_320x320q80_.webp`）下载高清原图，目检确认是否为纯文字图或文案覆盖主体。
2. **裁剪干净主体图**：用 Pillow 从自家原图居中裁出完整商品主体，白底填充为 `800×800`（`quality=92`），人工或视觉复核无遮挡/无水印。
3. **CDP 上传替换**：将干净图放入 `~/.vibe-seller/downloads/<slug>/`，编辑页 1:1 主图区点「上传图片」→ 在 `market.m.taobao.com/app/crs-qn/sucai-selector-ng/` 弹窗通过 CDP `DOM.setFileInputFiles` 上传并选中确定 → 提交确认 `success.htm`。

**上传通道边界与双源核查**：

- `bsk upload` 无法操作隐藏 `input[type=file]`，且缺少浏览器扩展的「允许访问文件网址」权限时会报拒绝；涉及文件上传统一走 **CDP**。
- **双源判定**：「主图无商品主体」巡检项与编辑页「优化建议」面板分属两套校验系统——编辑页 `建议(0)` 或双分 100 不代表巡检无主图遮挡问题，应以巡检弹窗 + 编辑页建议双源交叉核对为准。
