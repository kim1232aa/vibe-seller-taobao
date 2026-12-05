# Phase 1C · 商品视频（免拍摄 1080×1080 管线）

> 千牛提交成功页的「缺少商品视频」以及质量分审计中的**扶优分 67 分档**，大多因为商品未绑定主图视频。对于缺乏专业拍摄团队的中小卖家，直接利用现有高清商品主图/SKU 图批量生成达标视频，即可快速清零该扣分项。

## 1. 两个版本的定位与画质门槛

| 版本 | 做法 | 已验证达标规格 | 特点 |
|---|---|---|---|
| **轮播版（主力兜底）** | 封面优先（Cover-First）白底产品图 + 轻缓缩放 + Y 轴 3D 卡片翻转轮播 | **1080×1080、30fps、CRF 17、2.5M 码率、H.264 (`yuv420p`)、无声** | 跨平台可批量、零货不对版风险、通过千牛画质校验 |
| **AI 图生视频版（可选）** | 裁去文字区后的干净主图输入图生视频模型，轻推镜头 | 1080p、约 5s、无声 | 观感更丰富，但存在文字乱码或材质重绘失真风险，**必须过视觉 QC**，不合格直接退轮播版 |

⚠️ **画质门槛经验**：`720×720` 或低码率视频容易被千牛素材/质量检测判定为「画质不足」；**统一输出 `1080×1080` + `CRF 17` + `2.5M` 码率**，并确保**第 0 帧（封面帧）为完整清晰的白底商品主体图**（不要用旋转到细线状态的过渡帧做起手封面）。

命名约定：轮播版 `{item_id}.mp4`（如 `100000000001.mp4`），AI 版 `AI_{item_id}.mp4`。以商品 ID 命名便于台账对应与断点续跑。

## 2. 跨平台轮播视频生成脚本（macOS / Linux / Windows 通用）

本技能自带 `.claude/skills/qianniu-growth/scripts/video_carousel.py`，使用 Pillow 逐帧渲染后通过 `rawvideo` 管道交给 `shutil.which('ffmpeg')` 编码，不依赖旧版 ffmpeg 的 `xfade` 滤镜，也不硬编码任何操作系统路径或字体：

```bash
# 检查运行环境（Pillow / ffmpeg / 自动发现的跨平台 CJK 字体）
python3 .claude/skills/qianniu-growth/scripts/video_carousel.py --check-env

# 用主图与 SKU 图生成 1080x1080 CRF17 2.5M 封面优先轮播 MP4
python3 .claude/skills/qianniu-growth/scripts/video_carousel.py \
  main_01.jpg main_02.jpg main_03.jpg \
  -o "$HOME/.vibe-seller/downloads/<slug>/100000000001.mp4" \
  --preview-frame preview_frame0.png

# 如需叠加极简底部字幕，可自动探测系统 CJK 字体或通过 --font 手动指定
python3 .claude/skills/qianniu-growth/scripts/video_carousel.py \
  main_01.jpg main_02.jpg -o 100000000001.mp4 \
  --caption "304不锈钢快装结构" --font /path/to/cjk-font.ttc
```

- CLI 默认保持 1080×1080，`--size` 可指定其他正方形大小；3:4 画布用 `--width 1080 --height 1440`。
- 建议默认**不加文字字幕**（保持干净白底产品画面，彻底规避文字遮挡或牛皮癣判定）。
- 如 `ffmpeg` 未安装：macOS 用 `brew install ffmpeg`，Ubuntu/Debian 用 `apt install ffmpeg`，Windows 用 `winget install Gyan.FFmpeg`。

## 3. 素材获取与主图预处理

- 优先从商品编辑页「1:1 主图」下载自家原图（去掉缩略图后缀如 `_320x320q80_.webp` 获取高清原图）。
- 若主图本身被大片促销横幅或水印遮挡，先按 [10-bsk-channel.md](10-bsk-channel.md) §10 裁剪出干净白底产品主体后再生成视频。
- 如使用外部公开接口抓图，仅抓取店铺自身已上架商品的主图，遵守频率限制，避免高频请求。

## 4. AI 图生视频版的关键坑（仅可选增强，非必需）

1. **喂图前先裁掉文字带**：电商主图上下常压促销条，整图送入模型易重绘成乱码；裁掉上约 18%、下约 22% 文字带，并在负向提示词中禁止「文字、水印、乱码、变形」。
2. **严格视觉 QC**：抽帧核查三项——**货对版（材质与结构未篡改）、无乱码、无几何变形**。部分第三方图生视频服务会把白色四氟部件脑补成镀铬金属件（严重货不对版），**一旦发现直接禁用或弃用，回退轮播版，不反复返工**。
3. **串行限速**：图生视频接口普遍限流（约 1~2 RPM），需串行提交与轮询。

## 5. CDP 上传与绑定闭环（已验证定案，同步自 10 号 §9）

上传与绑定**必须走 CDP 通道**（`browser-use` heredoc 或 Playwright `connectOverCDP`；`bsk` 扩展通道无法点击跨域 iframe 内的悬浮复选框，详见 [10-bsk-channel.md](10-bsk-channel.md) §9）：

1. **暂存文件**：将 `{item_id}.mp4` 放入每店下载目录 `~/.vibe-seller/downloads/<slug>/`（确保浏览器进程有权读取，见 `browser-harness` 上传规范）。
2. **清理干扰覆盖层**：进入商品 v2 编辑页，按 `Esc` 关闭提示浮层，并用 `js(...)` 隐藏悬浮手机预览 iframe 及第三方扩展高亮层。
3. **定位视频槽**：若「上传视频 / 选择视频」槽位因虚拟滚动未挂载，分段向下滚动触发渲染；点击空白视频槽（`emptyVideo` 态）打开「选择视频」弹窗（内嵌 `market.m.taobao.com/app/crs-qn/sucai-selector-ng/` 跨域 iframe；旧域名 `sucai.wangpu.taobao.com` 已于 2026-11-24 核验过期，仅作历史注记）。
4. **上传并刷新素材网格**：在 `sucai-selector-ng` iframe 内通过 `DOM.setFileInputFiles` / `setInputFiles` 上传 MP4；上传完成后**素材列表网格不会自动刷新，必须 reload 该 iframe** 才能看到新视频卡片。
5. **CDP 真实鼠标选中并确认**：使用 CDP 真实点击（`click_at_xy` / Playwright 鼠标点击）选中新视频卡片本体（直接勾选隐藏 checkbox 无效）→ 点击「确认上传(1)」；若弹出智能剪辑提示，选「无需优化，直接上传」。
6. **绑定后立刻无缝提交**：确认视频封面落入编辑页视频槽后，**在同一运行链路内立刻点击「提交宝贝信息」**（视频绑定仅存在于当前表单内存态，刷新或重载即丢失）。
7. **验收与写回台账**：确认 `success.htm` 中「缺少商品视频」检测项已消失，重载编辑页复核视频槽已呈已绑定预览态，再用 `.claude/skills/qianniu-growth/scripts/quality_score_parser.py ledger-upsert` 更新台账 `video_status=uploaded`。

> 节奏建议：每批处理 5~10 件，完成一件写回台账一件，中断后自动跳过已生成与已绑定条目。

## 6. 什么时候判人工

- 商品主图本身全为长图/严重水印遮挡且无干净原图可用 → 先人工替换主图。
- 千牛版本改版导致视频上传入口结构大变、连续 2 次无法触发「选择视频」弹窗 → 暂停并交人工确认新入口。
