---
name: qianniu-collect
description: "Select, preview, and run read-only Taobao, Tmall, and Pinduoduo seller reports. Check recipe calibration, hand off blocked sessions, and import official report records."
allowed-tools: Bash(collect_recipes.py:*)
requires: [qianniu-shared]
---

# Declarative Seller Report Collection

Bundled Taobao collection DSL recipes live under
`.claude/skills/qianniu-collect/recipes/taobao/` (16 recipes total: 13
`verified: true`, 3 `verified: false`), executed step-by-step by
`app.taobao_collect.rpa` over the store's browser session.

## Pinduoduo Reports

The bundled `recipes/pdd/` inventory has 11 recipes with 8 verified and 3
unverified. In **报表与指标目录**, choose the authorized Pinduoduo store and
use **来源与配方** to run a verified recipe or explicitly trial an unverified
one. Supply the exact `productId` for `pdd_product_detail_single`; Pinduoduo
has no automatic product ID lookup.

The collection domains are 经营总览、流量转化、运营推广、商品供给、服务履约.
Where a source lacks its upstream recipe, download the official export from
the authorized merchant page, format the records as a JSON array, and import
through **店铺台账**. For each record supply its catalog `metricId`, `bizDate`
and numeric `value`. Record a coverage range only after checking the report
for that range, including empty days.

## Running Recipes in an App Task

Use the task's `vibe_seller_taobao_collection` tool. `list_recipes` lists the
bundled recipes, `preview_recipe` compiles with explicit parameters, and
`run_recipe` runs against the task's assigned store. Pass `recipe_id`, dates,
and recipe parameters under `options`. A response with `ok: false` carries the
failed step or login requirement. A dry run reports the compiled plan.

## Running Recipes from the Command Line (`collect_recipes.py`)

Operators can list, dry-run compile, and run recipes via the server's
`/api/collect/recipes` and `/api/collect/recipes/run` endpoints using
`.claude/skills/qianniu-collect/scripts/collect_recipes.py`.

```bash
CR=.claude/skills/qianniu-collect/scripts/collect_recipes.py
python3 $CR list --platform taobao --verified-only
python3 $CR preview tb_shop_overview --start 2026-10-03 --end 2026-11-01
python3 $CR preview tb_product_overall_metrics --product-id 100000000001
python3 $CR run tb_shop_overview --store <store> --start 2026-10-03 --end 2026-11-01
python3 $CR run tb_product_image_detail --store <store> --product-id 100000000001
python3 $CR run tb_product_image_detail --store <store>
```

Taobao runs can resolve missing product IDs from the selected store's
product list. Explicit IDs take precedence. For an offline preview, supply all
required parameters.

- Environment: `VIBE_BASE_URL` (default `http://127.0.0.1:7777`), optional
  `VIBE_TOKEN` Bearer token.
- Output: one JSON object on stdout; exit code `0` means `ok: true`, exit code
  `1` means refusal, `LOGIN_REQUIRED`, or step error.

## Recipe Inventory (`recipes/taobao/*.json`)

- **Verified (`verified: true`, 13 recipes)**:
  - `tb_shop_overview` (`经营总览`)
  - `tb_ads_product_promotion` (`运营推广`)
  - `tb_product_image_detail` (`商品供给`, `needsParams: true`)
  - `tb_product_overall_metrics` (`商品供给`, `needsParams: true`)
  - `tb_product_sku_metrics` (`商品供给`, `needsParams: true`)
  - `tb_product_roi` (`商品供给`, `needsParams: true`)
  - `tb_product_traffic_source` (`流量转化`, `商品供给`, `needsParams: true`)
  - `tb_product_traffic_by_audience` (`运营推广`, `流量转化`, `商品供给`, `needsParams: true`)
  - `tb_product_lost_to_competitor` (`商品供给`, `needsParams: true`)
  - `tb_product_refund_overall` (`商品供给`, `服务履约`, `needsParams: true`)
  - `tb_product_refund_by_sku` (`商品供给`, `服务履约`, `needsParams: true`)
  - `tb_product_refund_completed` (`商品供给`, `服务履约`, `needsParams: true`)
  - `tb_product_refund_reason` (`商品供给`, `服务履约`, `needsParams: true`)
- **Unverified (`verified: false`, excluded from scheduled selection by default)**:
  - `tb_inventory_product` (`商品供给`, `needsParams: true`). `inventory_context` validates `scope=single|top|all`, `productId`, and `requestedLimit` before browser execution. `inventory_capture` retains every page, validates stock and product identity, rejects truncated/duplicate pages, and returns `outputs.inventory_capture` (`ecommerce.inventory-capture.v1`). Single queries must uniquely match the requested ID. The handler is implemented locally because the upstream runner only declares it; the live page remains unverified.
  - `tb_traffic_source_excel` (`流量转化`)
  - `tb_shop_top_items` (`商品供给`, `经营总览`). Reads only the currently logged-in shop's TOP list at `/cc/item/view/excel/top.json`; rejects `shopId`, `sellerId`, and `competitorId`. Optional parameters: `page=1`, `pageSize=10`, `dateType=Recent`, `device=0`, `order=desc`, `orderBy=payAmt`. Use `--start` / `--end` for the range. `outputs.sycm_top` contains ranked items, zero-preserving metrics, missing metric names, and original rows. Endpoint parameters and response variants still require live calibration; stop on login, permission or verification errors.

The runtime validates `collection.capabilities.before` and `.after` before
using the browser. Unconfirmed Pinduoduo glyphs return
`PDD_FONT_DECRYPT_FAILED` with the original output. Hand off to the merchant or
use an official export. Ledger validation rejects protected characters and
unresolved glyph markers in incoming records.

```bash
python3 $CR preview tb_inventory_product --param scope=single --param productId=100000000001
python3 $CR run tb_inventory_product --store <store> --param scope=top --param requestedLimit=20
python3 $CR preview tb_shop_top_items --start 2026-11-01 --end 2026-11-07
```

## Safety & Execution Rules

- **Login guard (`LOGIN_REQUIRED`)**: when a login box/iframe is visible, the
  recipe asserts it must be hidden and immediately fails with `LOGIN_REQUIRED`.
  Stop immediately and hand off to the human user — never auto-login, never
  retry in a loop, and never attempt CAPTCHA/slider bypassing.
- **No silent skips for unsupported actions**: out-of-table step actions fail
  with `UNSUPPORTED_ACTION` and report both `recipe_id` and `step_id`.
- **Selection & refusal**: scheduled selection filters by `platform`,
  `verified`, `unsupported`, `needsParams` (gated by platform parameter
  support), and `domains` intersection, and refuses explicitly when nothing
  is runnable.
