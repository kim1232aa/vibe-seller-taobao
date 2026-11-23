---
name: qianniu-sycm
description: "Use when collecting the Taobao/Tmall 生意参谋 (SYCM) 经营总览 / 店铺概览 daily trends for a bound 千牛 store, checking missing days, or exporting the collected daily metrics to CSV."
allowed-tools: Bash(browser-use:*)
requires: [qianniu-shared]
---

# Qianniu 生意参谋 (SYCM) — Store Overview Collector

Load `qianniu-shared` first (`Skill` tool): `sycm.taobao.com` shares the 千牛
workbench session via SSO, and `qianniu-shared` covers the human QR/slider+SMS
login, the wrong-account (`店铺名`) check, and the popup-close loop.

## Key Invariants

1. **Same-origin XHR from the SYCM home page — never navigate directly to JSON.**
   Open `https://sycm.taobao.com/portal/home.htm`, wait for render and dismiss
   dialogs (`qianniu-shared § 4`), then execute a synchronous same-origin
   `XMLHttpRequest` (`withCredentials = true`) inside the page. Never navigate the
   tab directly to `trend/v3.json` (leaves raw JSON in the window) and never
   call `http_get` (carries no browser cookies).
2. **Login-guard halt (`LOGIN_REQUIRED`) — human-in-the-loop only.**
   Check both the main document and login iframes (`#alibaba-login-box`,
   `login.taobao.com/member/login.jhtml`, `#fm-login-id`) before running XHR.
   If any login prompt or redirect is detected, halt immediately with
   `LOGIN_REQUIRED` — **never retry in a loop and never drag sliders
   programmatically**. Ask the human to sign in / scan the QR code in the
   visible browser window via `AskUserQuestion`.
3. **`trailing_window` single-day anchor avoids `code: 1003`.**
   SYCM `/portal/coreIndex/new/trend/v3.json?dateType=day&dateRange={dateRange}`
   returns the trailing 30 days of daily series ONLY when given a **single-day
   anchor** (`YYYY-MM-DD%7CYYYY-MM-DD`, where start == end == anchor day,
   default yesterday for `query_anchor=end`). Passing a 30-day span triggers
   SYCM parameter error `code: 1003`. Always compute the anchor URL with
   `.claude/skills/qianniu-sycm/scripts/sycm_metrics.py`.
4. **Valid empty results still record coverage.**
   If a window legitimately returns zero metric rows, import `items=[]` with
   paired `--coverage-start` and `--coverage-end` via
   `.claude/skills/qianniu-sycm/scripts/coverage_ledger.py` so the next run does
   not re-collect the same empty days.

## Declarative Recipes (Built-in + External Directory)

Built-in sanitized overview recipes live under `.claude/skills/qianniu-sycm/recipes/`:
- `tb_shop_overview.json` (`platform: taobao`)
- `tmall_shop_overview.json` (`platform: tmall`)

To load additional or custom recipes without modifying the skill tree, set
`QIANNIU_SYCM_DSL_DIR` or pass `--recipes-dir`:

```bash
python3 .claude/skills/qianniu-sycm/scripts/recipe_loader.py
python3 .claude/skills/qianniu-sycm/scripts/recipe_loader.py \
  --id tb_shop_overview --compile
```

Built-in recipe IDs take precedence over external files with the same `id`.
The loader inspects and binds dates; it does not execute recipe actions.
Only load recipes from a trusted local directory. Schema validation does not
make embedded script expressions safe to execute.

## Workflow

### Step 1: Plan missing coverage (`coverage_ledger.py`)

Check which dates in the trailing 30-day window are missing before opening the
browser (replace `<store-slug>` with a non-sensitive slug and keep ledger data
under the task workspace or `~/.vibe-seller/sycm-ledger/`):

```bash
python3 .claude/skills/qianniu-sycm/scripts/coverage_ledger.py plan \
  --store-id "<store-slug>" \
  --store-dir "./sycm-ledger/<store-slug>" \
  --platform taobao \
  --domain "经营总览" \
  --days 30
```

If `status` is `NO_COLLECTION_REQUIRED`, skip browser collection and export from
the local JSONL store directly (Step 5).

### Step 2: Compute the single-day anchor query (`sycm_metrics.py`)

```bash
python3 .claude/skills/qianniu-sycm/scripts/sycm_metrics.py query --days 30
```

Use `url` / `date_range_encoded` (`YYYY-MM-DD%7CYYYY-MM-DD`) in Step 3, while
keeping `window_start` / `window_end` for coverage ledger recording in Step 4.

### Step 3: Login guard + Same-origin XHR via `browser-use`

Run inside the store's `browser-use` heredoc (`browser-harness`). Replace
`<ANCHOR_DATE_RANGE_ENCODED>` with `date_range_encoded` from Step 2:

```bash
browser-use <<'PY'
from pathlib import Path
import time
from urllib.parse import urlsplit

new_tab("https://sycm.taobao.com/portal/home.htm")
wait_for_load(timeout=20.0)
time.sleep(3)

# Close promo/announcement dialogs only (never click promo CTAs)
for _ in range(3):
    closed = js(r"""
    var n = 0;
    var BAD = /开通|升级|参加|报名|抢|领取|去逛|立即|马上|一键|体验|试用/;
    var OK = /^(知道了|我知道了|关闭|稍后再说|稍后|以后再说|不再提示|跳过|取消|×|✕|✖|x|X)$/;
    document.querySelectorAll('.baxia-dialog-close,.next-dialog-close,.next-overlay-wrapper .next-icon-close,[class*="-dialog"] [class*="-close"],[class*="-modal"] [class*="-close"]').forEach(function(el) {
      if (el.offsetParent) { el.click(); n += 1; }
    });
    document.querySelectorAll('[class*=dialog] *,[class*=modal] *').forEach(function(el) {
      if (!el.offsetParent || el.children.length) return;
      var t = (el.innerText || el.getAttribute('aria-label') || '').trim();
      if (OK.test(t) && !BAD.test(t)) { el.click(); n += 1; }
    });
    return n;
    """)
    if not closed:
        break
    time.sleep(0.6)

# Layer 1 & 2 Login Guard -> halt with LOGIN_REQUIRED
info = page_info()
landed = urlsplit(info.get("url", ""))
if landed.hostname in {"loginmyseller.taobao.com", "login.taobao.com", "havanalogin.taobao.com"}:
    raise SystemExit("LOGIN_REQUIRED: redirected to login")
if (landed.scheme, landed.netloc, landed.path) != ("https", "sycm.taobao.com", "/portal/home.htm"):
    raise SystemExit("Not on the SYCM home page; no request sent")

main_login = js(r"""
return Boolean(
  document.querySelector("input#fm-login-id, iframe#alibaba-login-box, iframe[src*='login.taobao.com/member/login.jhtml'], input[placeholder*='账号名/邮箱/手机号']")
);
""")
if main_login:
    raise SystemExit("LOGIN_REQUIRED: login prompt or iframe detected")

for hint in ("login.taobao.com", "havanalogin"):
    tid = iframe_target(hint)
    if tid and js("return Boolean(document.querySelector('#fm-login-id'))", target_id=tid):
        raise SystemExit("LOGIN_REQUIRED: cross-origin login form detected")

# Same-origin synchronous XHR with single-day anchor (avoids code:1003)
date_range = "<ANCHOR_DATE_RANGE_ENCODED>"
raw_json = js(f"""
if (location.origin !== 'https://sycm.taobao.com' || location.pathname !== '/portal/home.htm')
    throw new Error('Not on the SYCM home page');
var url = '/portal/coreIndex/new/trend/v3.json?dateType=day&dateRange={date_range}';
var x = new XMLHttpRequest();
x.open('GET', url, false);
x.withCredentials = true;
x.send(null);
if (x.status !== 200) throw new Error('HTTP ' + x.status);
return x.responseText;
""")

if not isinstance(raw_json, str) or not raw_json.strip():
    raise SystemExit("No usable response; leave coverage unchanged")
Path("sycm_overview_raw.json").write_text(raw_json, encoding="utf-8")
print("saved sycm_overview_raw.json")
PY
```

If `LOGIN_REQUIRED` occurs, stop immediately and ask the human to scan the QR
code or complete login in the visible browser window via `AskUserQuestion`.

### Step 4: Parse metrics & import into the JSONL coverage ledger

Parse `content.data.self` daily series (`sycm_metrics.py`) into ledger-ready
items, then import with SHA-256 deduplication (`coverage_ledger.py`):

```bash
python3 .claude/skills/qianniu-sycm/scripts/sycm_metrics.py parse \
  sycm_overview_raw.json --daily > sycm_daily_items.json

python3 .claude/skills/qianniu-sycm/scripts/coverage_ledger.py import \
  --store-id "<store-slug>" \
  --store-dir "./sycm-ledger/<store-slug>" \
  --platform taobao \
  --domain "经营总览" \
  --file sycm_daily_items.json \
  --coverage-start "<WINDOW_START>" \
  --coverage-end "<WINDOW_END>"
```

Run the import only after parsing succeeds. Verify the response dates against
`statDate` and the requested interval: don't infer full coverage from an HTTP
200 or from the anchor. For a partial response, import only the requested rows
and mark only confirmed contiguous intervals (or omit the coverage flags).
Inspect the import receipt: rows rejected by validation leave coverage unchanged.

Use `--empty` only when the authenticated platform explicitly confirms no data
for the interval. A login or permission problem, `code: 1003`, missing dates,
or parse failure is not an empty result.

```bash
python3 .claude/skills/qianniu-sycm/scripts/coverage_ledger.py import \
  --store-id "<store-slug>" \
  --store-dir "./sycm-ledger/<store-slug>" \
  --platform taobao \
  --domain "经营总览" \
  --empty \
  --coverage-start "<WINDOW_START>" \
  --coverage-end "<WINDOW_END>" \
  --note "valid empty result"
```

### Step 5: Query or export CSV (`utf-8-sig` / `gb18030`)

Export the stored daily series cross-platform:
- `--encoding utf-8-sig` (default): UTF-8 with BOM, works on macOS, Linux, and
  modern Windows Excel.
- `--encoding gb18030`: matches legacy Taobao/Tmall Chinese Excel CSV tooling.

```bash
python3 .claude/skills/qianniu-sycm/scripts/coverage_ledger.py export \
  --store-id "<store-slug>" \
  --store-dir "./sycm-ledger/<store-slug>" \
  --domain "经营总览" \
  --encoding utf-8-sig \
  --out "./sycm_overview.csv"
```

## Safety & Hygiene

- Never commit or store real store names, seller IDs, product IDs, or live
  metrics inside `knowledge/` or skill directories (`CLAUDE.md`).
- Keep raw captures and ledgers in the task workspace (`./sycm-ledger/`) or
  `~/.vibe-seller/sycm-ledger/`, using `pathlib.Path` without hardcoded OS
  prefixes.
- Never bypass Taobao login, CAPTCHAs, or slider checks.
