---
name: qianniu-shared
description: "Common Taobao/Tmall 千牛 (Qianniu) seller mechanics: chrome-backend login (QR scan as the default path, or the password form whose slide-right nc slider is dragged automatically by default and can be turned off per call, while puzzle/click-select captcha and SMS always stay human), the wrong-account check (the logged-in 店铺名 must match the bound store), closing promo/公告/安全提示 popups after each page load, the 千牛 / 生意参谋 (sycm) / 万相台无界 (one.alimama.com) page map and SSO, the per-store download dir, and the GB18030 CSV caveat. The other qianniu-* skills (qianniu-listing, qianniu-ads) build on it. Use before any browser-use action on a Taobao/Tmall (千牛) store."
---

# Qianniu (Taobao/Tmall) — Shared (auth, navigation, common patterns)

What every 千牛 seller task needs: the workbench login (chrome backend,
human-in-the-loop), the 生意参谋 / 万相台无界 page map + SSO, the per-store
download directory, and the CSV encoding caveat. Operation-specific skills
(`qianniu-listing`, `qianniu-ads`) load this first.

These stores run on the **chrome** browser backend. The slide-right nc slider
is dragged automatically by default; puzzle, click-select and SMS codes are
human steps and are never answered for you (§ 2).

Drive the browser with the store's `browser-use` wrapper and heredoc
helpers as described in the `browser-harness` skill. `cdp(...)` and
`click_at_xy(...)` are Python helpers in the heredoc scope; inside a
`js("…")` string they are undefined, because that code runs in the page.

If the store browser fails to start with *"Executable doesn't exist at
…/chromium-<v>/…Google Chrome for Testing"*, the host is missing
Playwright's Chromium; tell the user it needs a one-time
`python -m playwright install chromium` in the vibe-seller environment.

## 1. Surfaces & URLs

| Surface | URL | Notes |
|---|---|---|
| 千牛工作台 (workbench home) | `https://myseller.taobao.com/` | redirects to `loginmyseller.taobao.com` when logged out |
| 商品管理 (listings) | `https://myseller.taobao.com/home.htm/SellManage/on_sale` | tabs: 全部 / 出售中 / 仓库中 / 预售 / 已售空 / 违规 |
| 生意参谋 (Business Advisor) | `https://sycm.taobao.com/` | retail big-data; product/traffic/transaction reports |
| 万相台无界 (Alimama, ad platform) | `https://one.alimama.com/index.html` | hash-route SPA `#!/...`; ad plans + 报表 live here |

`生意参谋` and `万相台无界` are **separate apps** but share the 千牛 login
session (**SSO**). Once 千牛 is logged in, opening `sycm.taobao.com` or
`one.alimama.com` does **not** need a second login. If the session is dead
they redirect to the Taobao login — that is a **human step** (§ 2).

## 2. Login (chrome backend — slider automated, captcha human)

Puzzle / click-select captcha and SMS codes are **never** answered for you.
The slide-right nc slider **is** dragged automatically by default. Two paths:

**QR scan (preferred).** Open `https://myseller.taobao.com/`, run the
popup-close loop (§ 4), switch the login card to **扫码登录** (click the QR
toggle if it opens on 密码登录), then ask the human to scan with the
手机淘宝/千牛 app and wait until the workbench home renders.

```bash
browser-use <<'PY'
import time
new_tab("https://myseller.taobao.com/")
time.sleep(6)
print("url:", js("return location.href"))          # loginmyseller… = logged out
# (popup-close loop from § 4 here)
PY
```

Then hand off with `AskUserQuestion` ("scan the QR in the visible window,
then continue"), and poll `location.href` until the workbench loads.

**Password login (fallback).** The live page now opens on 手机扫码, so the
form usually appears only after switching to **账号密码登录**; `autofill_login`
handles that (`tab_switched`) before filling `#fm-login-id` /
`#fm-login-password` and submitting once. After submit it runs the reference
chain: wait up to 8 × 800 ms for the `#nc_1_n1z` slider, drag it to the end
(`app/browser/taobao_slider.py`, three paced variants, `cleared` only when the
knob really disappears), click login once more when a drag was attempted,
wait 3.2 s, judge the session from cookies, then tell "账号或密码不正确" apart
from "需要验证码" and return a Chinese hint.

- `solve_slider=True` is the **default**, matching the reference project.
- Pass `solve_slider=False` to turn the drag off for one call: it then only
  detects the slider, sends **no mouse events at all**, and hands the challenge
  to the human. The switch is a real argument — never a module constant.
- Puzzle, click-select and SMS always come back as
  `needs_human_verification` with the window left open; there is no
  auto-answer and no auto-click on captcha points.
- Risk note: a failed drag **burns the account's attempts for the day**, so
  this is one login at a time — at most three parameter sets per login, no
  retry storm, and never a loop that re-runs the whole login.

Credentials, when used, come from the store profile
(`stores/<slug>/STORE.md`), format `店铺名:子账号名`.

The chrome **profile persists** at `~/.vibe-seller/browser_profiles/<slug>/`,
so login survives restarts — re-login is only needed when the session expires.

### 2.1 Confirm the logged-in account

The chrome profile persists, and a human may have left the window logged into
a different seller account. Data pulled from the wrong account is silently
wrong, and a write lands on someone else's store, so **before any read or
export, confirm the active 店铺名 matches the bound store.** The workbench header renders the sub-account as `店铺名:子账号名`.

```bash
browser-use <<'PY'
print(js(r"""
var t=(document.body.innerText||'').replace(/ /g,' ');
var m=t.match(/([一-龥A-Za-z0-9]{2,40})[:：]([一-龥A-Za-z0-9_]{1,24})/g)||[];
return JSON.stringify(m.slice(0,12));
"""))
PY
```

Compare the extracted `店铺名` (before the `:`/`：`) to the bound store's
店铺名. If it does not match, stop and ask the user with `AskUserQuestion`
which account to use. Keep the detected 店铺名 out of saved knowledge and
reports beyond what the task needs — it is store-identifying data.

## 3. Headed vs headless (so a human can log in / scan)

Window visibility belongs to the backend, not to you: don't pass
`--headed`/`--headless` or close and reopen the browser to change it. The
`chrome` backend is visible when the host has a display. If the human
can't see the window, ask them to turn off "Run browsers in the background"
(中文界面：「后台运行浏览器」) in Settings and restart the store's browser, then retry the login.

## 4. Promo / 公告 / 安全提示 popups — close on sight

千牛, the login pages, 生意参谋, and 万相台 pop ad / 活动 / 公告 / 安全提示
modals on load that eat clicks (an element that won't respond usually has
an invisible overlay on top). After every page load or route change on a
Taobao/千牛 domain, run the detect-and-close loop before interacting, and
re-run it whenever a click doesn't register.

**Close via X / 关闭 / 知道了 / 我知道了 / 稍后 only — never a promo CTA**
(开通 / 立即开通 / 升级 / 立即参加 / 领取 / 报名 / 马上抢 / 一键…): those
subscribe the store to a paid service or join an activity, a write the user
didn't ask for.

```bash
browser-use <<'PY'
print(js(r"""
var closed=0;
document.querySelectorAll('.baxia-dialog-close,.next-dialog-close,.next-overlay-wrapper .next-icon-close').forEach(function(e){if(e.offsetParent){e.click();closed++}});
var BAD=/开通|升级|参加|报名|抢|领取|去逛|立即|马上|一键|体验|试用/;
var OK=/^(知道了|我知道了|关闭|稍后再说|稍后|以后再说|不再提示|跳过|取消|×|✕|✖|x|X)$/;
document.querySelectorAll('[class*=dialog] *,[class*=modal] *,[class*=popup] *,[class*=Dialog] *,[class*=Modal] *').forEach(function(e){
  if(!e.offsetParent||e.children.length)return;
  var t=(e.innerText||e.getAttribute('aria-label')||'').trim();
  if(OK.test(t)&&!BAD.test(t)){e.click();closed++}
});
return 'closed '+closed;
"""))
PY
```

- **Loop until clean** (re-run until it returns `closed 0`, cap ~4 rounds) —
  closing one modal can reveal another.
- **Verify by re-detecting in the DOM** — a background tab can show a stale
  frame in a screenshot. If a synthetic `.click()` won't dismiss it, read
  the X's box and `click_at_xy` its centre (a trusted click). If a
  blocking dialog exposes no close affordance, `js("location.reload()")` and
  re-run.

## 5. Per-store download dir & CSV encoding

Exports (Excel/CSV) the browser downloads land in the per-store dir
`~/.vibe-seller/downloads/<slug>/` (list newest first with `ls -lt`). Copy
what the task delivers into the task CWD; exports later runs will reuse go
to `store-data/<slug>/<area>/<YYYY-MM>/`. Keep captures out of `knowledge/`
and `stores/`, which hold curated facts every task reads.

> **CSV encoding:** Taobao/Tmall CSV exports are **GB18030**, not UTF-8.
> Decode with `encoding='gb18030'` (pandas/`open`) or headers/values render
> as mojibake. Excel (`.xlsx`) exports are fine as-is.

## 6. Single-item v2 editor: trusted input and verified submit

Use the per-store `browser-use` wrapper only. Confirm the bound store (§ 2.1)
**before any read or write**, and obtain the user's approval for the exact
item and fields (see `qianniu-listing`). Open the editor through the exact
item's listing row; don't guess an edit URL or reuse the previous item's tab.
Stop on an unexpected page, login, CAPTCHA, slider, or SMS prompt and hand it
back to the user (§ 2). **Never force-kill or restart the browser to recover
CDP** — close only a task-owned tab when needed; keep the store session intact.

Use `.claude/skills/qianniu-shared/scripts/qianniu_cdp.py` **inside** one
`browser-use` heredoc. It uses the wrapper's existing `js`, `cdp`,
`fill_input`, and `click_at_xy` helpers; it does not connect on its own.
The import and call pattern below assumes three task-local callbacks:
`open_editor` opens the approved item afresh and waits for the title field;
`read_editor` returns a fresh `EditorState` (described below); and
`wait_for_result` waits for the submit outcome, then returns the observed URL.

```python
from pathlib import Path
import sys

sys.path.insert(0, str(Path('.claude/skills/qianniu-shared/scripts/qianniu_cdp.py').parent))
import qianniu_cdp as editor

result = editor.guarded_edit(
    item_id=item_id, old_title=old_title, new_title=new_title,
    open_editor=open_editor, read_editor=read_editor,
    stage=lambda: editor.stage_title(new_title, js=js, cdp=cdp,
                                    click_at_xy=click_at_xy),
    js=js, click_at_xy=click_at_xy, wait_for_result=wait_for_result,
)
```

- **PRE:** Reopen from the listing. Compare the live item ID and exact old
  title with the approved change. `js(editor.TITLE_STATE_JS)` returns the
  title, current URL, and document token together. Use the URL/DOM of the
  actual editor to identify the item; never fill `item_id` from the plan.
  If the URL and DOM disagree or the identity is unknown, return `None`.
- **FILL:** `stage_title` clicks, selects the existing text, checks the
  selection, and uses CDP `Input.insertText`. Do not set `.value` or just
  dispatch events: **a matching title counter does not prove React state
  updated**. For `EditorState(item_id, title, errors, title_count, fields,
  document_token=...)`, use the editor's observed error count and used count
  (the first number in `n/60`), not the Python title length. Unknown signals
  stay `None`; a changed document, nonzero errors, a count outside 1–60, or
  a mismatch in any intended value stops before submit. The
  guard blurs the active field, removes only the known tool overlay or a
  closed dropdown remnant, and rechecks that the trusted click will hit the
  unique `提交宝贝信息` button. Never bypass an unknown overlay with `.click()`.
- **POST:** `success.htm` must report the exact `primaryId`, **then** reopen
  the editor from the listing and read the intended values again. Carry
  `performance.timeOrigin` from `TITLE_STATE_JS` into each `EditorState`
  so the gate rejects a reused pre-submit document. Only `POST/VERIFIED`
  counts as saved. `SKIP` before the click means don't submit; `POST/SKIP`
  means a write may have landed but is unverified. Stop and inspect; don't
  replay it blindly.
- **Portability:** `select_all_chord()` uses `Meta+A` on macOS and
  `Control+A` on Windows/Linux. If the attached browser runs on a different
  OS than the agent, pass its platform explicitly (`darwin`, `win32`, or
  `linux`) to `stage_title`; do not hardcode `Ctrl+A` or a host profile path.

### Brand, media picker, and virtual SKU rows

- **Brand:** Call `stage_brand` from `stage` and include the selected brand
  in `expected_fields`. Fill the visible input and immediately click the
  one exact linked suggestion. No match or multiple matches means stop;
  **never press Enter** (it can submit the entire form). Read the selected
  brand, not the raw autocomplete text, for FILL and POST.
- **Video:** Within the `stage` callback, open the intended video slot and
  use `stage_media` with live asset and confirmation locators. Read the
  host iframe's **content** rectangle in the top viewport and the intended
  element's `getBoundingClientRect()` in its own frame via `js(...,
  target_id=...)`. `iframe_click_point` accepts only the actual HTTPS
  `sucai.wangpu.taobao.com` frame URL and converts the target center to top
  viewport CSS pixels. Use an untransformed frame, account for border and
  padding, don't add scroll or device pixel ratio, and check the hit in both
  documents. Re-find the confirm control after selecting the asset; a
  missing or detached frame means stop. Verify the exact video ID in
  `expected_fields`. Confirm and submit in **the same heredoc without a
  reload, tab switch, or user pause**; the binding is unsaved form state.
- **Virtual SKU tables:** After scrolling to and verifying the exact SKU
  row, gather its visible candidate input boxes even if rendered outside
  the row's DOM subtree. `sku_column_index` takes the header and candidate
  boxes in the same viewport; it returns the unique input within 50 CSS
  pixels of the header's center X or `None` on ambiguity. X matches the
  column, not the row. This helper does not authorize a SKU or stock change.

## 7. Attaching an existing running browser via external CDP

When a Taobao/Tmall seller is already logged into 千牛 in their own running
Chrome/Chromium browser, you can bind its local loopback CDP port to the store
under **Settings → Stores → Edit → Attach Running Browser (Debug Port)** (or
`PUT /api/stores/{store_id}/external-browser` after probing with
`POST /api/stores/{store_id}/external-browser/probe`). Once bound and alive,
`BrowserManager.get_cdp_port(store.id)` returns that external port and the
3:4 main-image workbench (`session_provider.open_verified_session`) attaches
directly with `VerifiedSession.external = True`.

### Hard safety rules (mandatory)

- **绝不强杀、绝不关闭外部浏览器，且外部写入未验证账号身份前 fail-closed**：淘宝登录态是存内存的 session cookie，强杀或关闭外部浏览器进程等于登录丢失。运行时由两层防线兜底：（1）`BrowserManager._guard_stop_external` 拦截已接入的外部会话，解绑或调用 `stop_session` 仅解除绑定并提示「外部浏览器，请手动关闭」，绝不发送 `Browser.close`、终止进程、重启或清理 `--user-data-dir`；（2）`CdpSucaiDriver.close()` 仅关闭自己新建的标签页，`app/main_3_4/wiring.py`、`app/browser/external_writeback.py`（`ExternalWriteRefusedTransport`）与 `session_provider.py` 在外部会话路径调用 `assert_external_action_allowed`；由于外部浏览器尚无可靠的卖家账号身份验证来源，所有外部写回动作（`write_main_3_4` / `write_main_3_4_many`）均在写入前返回 `STORE_MISMATCH` 人工闸门（仅保留只读快照与自建标签页 `reload` 回读），绝不用店铺名称字符串代替账号身份校验。
- **仅连本机 `127.0.0.1` 且拒绝通配/局域网监听与 `--remote-allow-origins`**：只接受 `127.0.0.1` 上 `1..65535` 端口，拒绝主机名和非回环地址，并校验 `/json/version` 返回的 `webSocketDebuggerUrl` 必须为 `ws://127.0.0.1:<port>/devtools/...`；若探测发现对端端口监听在 `0.0.0.0`、`::` 或局域网 IP（即使同时监听 `127.0.0.1`），一律判为 `unsafe_endpoint` 拒绝绑定并在界面提示局域网暴露风险。启动外部浏览器时**严禁**携带 `--remote-allow-origins=*`（避免任意网页经 CDP 窃取登录态）。
- **不读、不写、不导出 cookie 内容**：外部端口探测只做只读 `GET /json/version` 与 `GET /json/list`，不导航、不点击、不读 cookie 值；工作台登录态判断仅保留现有 `is_driver_logged_in`（只看 cookie 名与域），绝不落盘或导出 cookie 内容。
- **归属明示与脱敏**：绑定记录仅保存 `pid`、`--user-data-dir`、绑定时间与归属状态（`mine` / `other` / `unknown`），不记录完整命令行。外部浏览器归属通常为 `other` 或 `unknown`（未确认归属），两者均允许绑定并在界面显式标出。
- **同店自启互斥与跨店端口独占**：同一店铺已有产品自启浏览器运行时，`PUT /external-browser` 返回 HTTP 409 拒绝绑定；同一个本机 CDP 端口只能绑定到一家店铺，若已被其他店铺的自启或外部会话占用，`attach_external_session` 拒绝且 `PUT /external-browser` 返回 HTTP 409 并指明占用方，防止跨店串号以错误账号操作千牛。

### Launching Chrome 136+ with a local debug port

> 来源说明：以下 Chrome 136+ 绕过默认用户目录限制的思路与 Windows junction 命令摘自参考项目 `refs/taobao-shop-growth/references/05-automation.md`（§ 通道二：CDP 直连 · 接入 SOP）；**所有以下带真实用户目录的启动命令均未在本项目中验证**（macOS / Linux 命令同样**未在实机验证**）。

Chrome 136+ refuses to open `--remote-debugging-port` directly against the
default `User Data` directory. Reference project verbatim guidance:

> 「Chrome 136+ 禁止默认用户目录开调试端口 → 用 **junction 目录**绕过路径检查且保留原登录态：`mklink /J "<Chrome目录>\UDLink" "<Chrome目录>\User Data"`，然后 `chrome.exe --user-data-dir="<Chrome目录>\UDLink" --remote-debugging-port=9222`」

Cross-platform launch examples (do **not** add `--remote-allow-origins`; verify
on your machine before use — **未在本项目中验证**):

- **Windows** (cmd.exe, adapted from `refs/taobao-shop-growth`, 未在本项目中验证):
  ```bat
  mklink /J "%LOCALAPPDATA%\Google\Chrome\UDLink" "%LOCALAPPDATA%\Google\Chrome\User Data"
  chrome.exe --user-data-dir="%LOCALAPPDATA%\Google\Chrome\UDLink" --remote-debugging-port=9222
  ```
- **macOS** (Terminal, **未在实机验证**):
  ```bash
  ln -s "$HOME/Library/Application Support/Google/Chrome" "$HOME/Library/Application Support/Google/Chrome-CDP-Link"
  "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
    --user-data-dir="$HOME/Library/Application Support/Google/Chrome-CDP-Link" \
    --remote-debugging-port=9222
  ```
- **Linux** (shell, **未在实机验证**):
  ```bash
  ln -s "$HOME/.config/google-chrome" "$HOME/.config/google-chrome-cdp-link"
  google-chrome \
    --user-data-dir="$HOME/.config/google-chrome-cdp-link" \
    --remote-debugging-port=9222
  ```

## See also

- `qianniu-listing` — CRUD listings via the Excel bulk round trip.
- `qianniu-ads` — 万相台 report export (analysis) + plan CRUD (review-first).
- `browser-harness` — the browser-use 0.13 heredoc CLI + helper reference.
