# Taobao / Tmall (Qianniu) Seller Surfaces & Site Reference

> Read-only reference for Taobao C-shop (淘宝集市) and Tmall (天猫) seller operations. For exact browser-automation commands and login recipes, load the `qianniu-shared` skill first.

## Core Seller Surfaces & URLs

| Surface | URL | Notes |
|---|---|---|
| 千牛工作台 (Qianniu Workbench) | `https://myseller.taobao.com/` | Redirects to `loginmyseller.taobao.com` (with `havanalogin.taobao.com` iframe) when logged out |
| 商品管理 · 出售中 (SellManage) | `https://myseller.taobao.com/home.htm/SellManage/on_sale` | Tabs: 全部 / 出售中 / 仓库中 / 预售 / 已售空 / 违规. Supports `current=1..N&pageSize=20` (`pageSize=100` returns empty). Search box accepts comma- or space-separated item IDs |
| 商品质量分 / 商品巡检 | 千牛工作台 → 商品 → 商品质量分 | Covers full catalog with 基础分 / 扶优分 and row-level 「编辑商品 / 立即优化」 links that preserve category context |
| 商品 v2 编辑页 (Item Editor) | `https://upload.taobao.com/auction/publish/edit.htm?item_num_id={itemId}&auto=false&itemId={itemId}` | Redirects to `item.upload.taobao.com/sell/v2/publish.htm`. Successful submit lands on `https://item.upload.taobao.com/sell/v2/success.htm?primaryId={itemId}&...`. Direct URL swaps can bounce back to the last edited item — prefer opening from the list/quality page or a fresh tab |
| 素材空间 (Media Picker iframe) | `https://sucai.wangpu.taobao.com/` | Cross-origin iframe embedded inside item-editor image/video upload dialogs |
| 生意参谋 (SYCM / Business Advisor) | `https://sycm.taobao.com/` | Retail analytics: natural search visitors, item quality/fuyou trends, inquiry conversion, transaction reports |
| 万相台无界 (One Alimama Ads) | `https://one.alimama.com/index.html` | Hash-route SPA (`#!/...`) for ad campaigns (计划) and performance report (报表) exports |
| 光合平台 / 逛逛 (Guanghe Content) | `https://guanghe.taobao.com/` | Seller content publishing & comment management for 逛逛. PC Guanghe 2.0 provides no post-publish edit entry for published image-text posts (requires mobile Guanghe App) |
| 淘宝搜索 (Public SERP) | `https://s.taobao.com/search?q={encoded_keyword}` | First page is authoritative (`s=44` pagination resets to page 1). Logged-in seller ranking differs from buyer ranking due to personalization |
| 淘宝开放平台 (TOP API) | `https://open.taobao.com/` | Official REST gateway: `https://gw.api.taobao.com/router/rest` (Tmall / company entity only; see boundary below) |

### Surfaces NOT Available on Web

- **「问大家」与评价管理**: Web seller-center links redirect back to the item list. These workflows are only accessible in the **千牛 PC client** or **手机千牛 App** and must be handed off as manual tasks.
- **淘宝 AI 搜索 (千问购物助手)**: Buyer-facing AI shopping recommendations only appear in the mobile Taobao App. On PC, item detail pages expose a 「问问 AI」 input box that can be used as a read-only structured-info completeness probe.

## SSO & Session Boundaries

- **Single Sign-On (SSO)**: `myseller.taobao.com` (千牛), `sycm.taobao.com` (生意参谋), `one.alimama.com` (万相台无界), and `guanghe.taobao.com` (光合平台) share the same Taobao seller session. Once logged into 千牛, opening SYCM, One Alimama, or Guanghe does not require a second login.
- **Human-in-the-Loop Auth**: Taobao login uses QR code scan (preferred) or password + slider captcha + SMS. Never automate slider drags; hand auth off to the user.
- **Verify Logged-In Account**: Because browser profiles persist across runs, always check the workbench header `店铺名:子账号名` matches the bound store before reading or writing (see `qianniu-shared`).
- **Session Cookies Live in Memory**: Never force-kill the browser process; abrupt termination invalidates session cookies and forces a fresh scan/login.
- **Dismiss Popups Safely**: 千牛, SYCM, and One Alimama render promo/公告/安全提示 overlays after page loads. Close them only with neutral dismiss controls (关闭 / 知道了 / 稍后再说 / `×`) — never click subscription or campaign CTAs (开通 / 升级 / 报名 / 领取).

## C-Shop vs Tmall TOP API Boundary

Taobao Open Platform's "Merchant Self-Developed App (商家自研应用 / 商家后台系统)" policy enforces **two simultaneous gates** (standard updated 2025-08):

1. **Company legal entity**: Alipay enterprise verification is required.
2. **Tmall store eligibility**: Open only to Tmall sellers (天猫卖家). **Taobao marketplace C-shops (淘宝集市卖家) are not eligible** — even if the developer account upgrades to an enterprise entity, a non-Tmall store still fails approval.

| Store Type | Official TOP API Self-Dev | Recommended Data & Automation Path |
|---|---|---|
| **Taobao C-shop (淘宝集市)** | Not supported | Browser workflows (`qianniu-shared`, `qianniu-growth`, `qianniu-listing`, `qianniu-ads`), read-only public SERP/competitor checks, manual order triage, local FAQ knowledge base, or a Taobao Service Market SaaS app |
| **Tmall / Eligible Enterprise Store** | Supported (approval ~1 week) | Read-only TOP API (`hmac-sha256`, `>= 500ms` request pacing, `refresh_token` automation for 24h `SessionKey` expiry) for order triage, daily reports, and price monitoring; keep listing creation, pricing, and shipment actions under human approval |

## Downloads & GB18030 CSV Decoding

- Store browser exports save under `~/.vibe-seller/downloads/<slug>/`.
- **GB18030 CSV caveat**: CSV files exported from 千牛, 生意参谋, and 万相台无界 use **GB18030** encoding rather than UTF-8. Reading them as UTF-8 produces mojibake in Chinese headers and values. Always decode with `encoding='gb18030'` first (or try `utf-8-sig` then `gb18030` when handling mixed local and platform CSVs).
- **Excel (`.xlsx`) exports** are standard UTF-8 OOXML and can be read directly with `openpyxl`.

## Related Skills

- `qianniu-shared` — chrome-backend login, account verification, popup dismissal, download paths
- `qianniu-growth` — full-funnel C-shop/Tmall organic growth (diagnosis, 60-byte titles, required attributes, 1080x1080 product video, Guanghe/GEO, quality-score audits)
- `qianniu-listing` — Excel bulk listing export, edit, import, and result verification
- `qianniu-ads` — 万相台无界 report export parsing and campaign review
