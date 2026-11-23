# 13 · 质量分全景审计 SOP（基础分 / 扶优分）

> 场景：淘宝自然搜索与站内 AI 搜索（千问导购）都将商品质量分作为重要流量门槛。本 SOP 用 `SellManage/on_sale` 快速拉齐全店基础分与扶优分全景，借助跨平台解析脚本定位低分根因，并给出已验证的修复路径与 48h 回归校验。

## 1. 双指标语义（先看懂再动手）

| 指标 | 含义 | 常见扣分根因 |
|---|---|---|
| **基础分** | 标题、类目必填属性、主图等基础完整度 | 必填字段空缺（品牌/型号/材质/电压等）、主图违规或被文字遮挡 |
| **扶优分** | 转化与内容加持项 | **扶优分 == 67 档：高概率缺少商品视频**（编辑页「优化建议」会明示「缺少商品视频 扶优 影响用户购买决策」）；其次为详情内容单薄 |
| **未覆盖 (`nc` / `—`)** | 新品或极低流量品尚未出分 | 正常现象，暂无需折腾字段，待出分或积累基础动销后再评估 |

**权威判因入口**：进入商品 v2 编辑页顶栏/左侧「优化建议」面板——红色 `错误(N)` 为必改项，黄色 `建议(N)` 展开逐条核对具体字段名或视频缺失提示。

## 2. 全店抓取与脚本解析配方

1. 打开出售中列表 `https://myseller.taobao.com/home.htm/SellManage/on_sale`（固定 `pageSize=20`，`pageSize=100` 会返回空数据；翻页后等待约 3 秒加载完成）。
2. 每页抓取 `document.body.innerText`（匹配形态 `ID:(\d{10,})` + `基础分\s*(\d+)\s*分` + `扶优分\s*(—|\d+)`），合并保存为 `on_sale_dump.txt`。
3. 调用跨平台解析脚本一次完成解析、分类、基线快照与台账导出：

```bash
python3 .claude/skills/qianniu-growth/scripts/quality_score_parser.py parse \
  on_sale_dump.txt \
  --out-json scores_baseline.json \
  --out-md ledger.md \
  --out-csv ledger.csv
```

脚本自动输出分类统计与优先级队列：

- `P0: base_incomplete`（`base_score < 100`）→ 优先走 Phase 1B 补必填属性 / 查主图主体
- `P1: missing_video`（`fuyou_score == 67`）→ 走 Phase 1C 免拍摄 1080×1080 轮播视频 + CDP 绑定
- `P2: fuyou_improvable`（`fuyou_score < 100` 且非 67）→ 打开编辑页「优化建议」逐项排查
- `P3: not_covered`（`fuyou_score == nc`）→ 新品暂不修改
- `P3: healthy`（`100 / 100`）→ 千牛质量分维度已满，转入标题/GEO/内容侧优化

## 3. 列表页原生筛选器坑位

- 「质量分筛选」是 `next-select` 多选控件：JS 直接点击菜单项只会挂上 tag、**不会触发查询**，必须再点「搜索」按钮才生效。
- **多选 = AND 交集而非 OR 并集**：同时勾选「基础分 60 分以下」与「扶优分 100 分以下」通常会查出 0 件（交集为空）。清除筛选可点 `span.next-select-clear`。
- **高效定点复查替代**：直接在商品搜索框（支持「多个 ID 以逗号或空格分隔」）一次粘贴 5~10 个目标 `item_id` 定点查询。

## 4. 修复路径对照表（同步 10 号 §9 已验证 CDP 视频绑定方案）

| 症状 | 已验证修复路径 | 备注与边界 |
|---|---|---|
| **缺商品视频（扶优 67 分档）** | 1) 用 `.claude/skills/qianniu-growth/scripts/video_carousel.py` 生成 **`1080×1080` + `CRF 17` + `2.5M` 码率、头帧完整白底产品图** 的 `{item_id}.mp4`（如 `100000000001.mp4`）；<br>2) 通过 **CDP 通道**（`browser-use` / Playwright）打开编辑页空视频槽（`emptyVideo` 态）→ 在 `sucai.wangpu.taobao.com` 跨域 iframe 内上传并 reload iframe → 用 CDP 真实鼠标点击选中新卡片 + 点击「确认上传」→ **封面落槽后同一脚本内立刻点击「提交宝贝信息」**（详见 [07-product-video.md](07-product-video.md) §5 与 [10-bsk-channel.md](10-bsk-channel.md) §9） | ⛔ `bsk click` 无法点中跨域 iframe 悬浮复选框，视频绑定与提交**必须走 CDP**；绑定仅存表单态，重载即丢，务必绑定后无缝提交；`720×720`/低码率易被判「画质不足」 |
| **基础分 < 100（字段空缺）** | 进入编辑页按左侧「优化建议」逐项补齐必填属性（品牌联想框填入后必须当场点中 `.options-content` 下拉选项，防止 React 丢值）；若巡检报主图无商品主体，按 [10-bsk-channel.md](10-bsk-channel.md) §10 裁剪白底 800×800 主图重传 | 补齐后确认 `success.htm` 错误清零并重载回读（示例：`100000000001` 属性补全后基础分回升至 100） |
| **类目 schema 无该字段 / 折叠无法展开** | 跳过并写入台账说明，不硬改 | 例如部分类目商品（如示例 `100000000002`）类目 schema 本身不含「材质」字段，无需强求 |
| **扶优未覆盖 (`nc`)** | 暂不修改字段，等待自然出分；新品上线初期做好标题与基础分 100 后静待流量覆盖 | 例如新发布配件链（示例 `100000000003`）常见 `基础 100 / 扶优 nc` 过渡态 |

## 5. 48 小时回归复查节奏

批量修复后约 48 小时，重新抓取全店 `SellManage/on_sale` 并执行基线对比（出现分数回退时退出码为 1，便于告警与回流 Phase 1）：

```bash
python3 .claude/skills/qianniu-growth/scripts/quality_score_parser.py parse \
  on_sale_after_48h.txt --out-json scores_after_48h.json

python3 .claude/skills/qianniu-growth/scripts/quality_score_parser.py diff \
  scores_baseline.json scores_after_48h.json
```

> 当单品在编辑页「优化建议」显示 `错误(0)` / `建议(0)`、列表双分达到 `100 / 100` 且巡检无主图主体告警时，说明该商品在千牛质量分维度已修满，后续重心可转至标题竞品词迭代、站内千问 GEO 与内容获客。
