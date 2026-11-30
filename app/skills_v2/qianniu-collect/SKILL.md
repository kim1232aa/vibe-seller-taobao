---
name: qianniu-collect
description: "Declarative Taobao/Qianniu collection recipes (13 verified + 2 unverified) and CDP step executor (`app.taobao_collect`). Use when selecting, validating, or running Taobao seller collection recipes with explicit `LOGIN_REQUIRED` human handoff."
allowed-tools: Bash(collect_recipes.py:*)
requires: [qianniu-shared]
---

# Qianniu Collect — Taobao Declarative Recipes

Bundled Taobao collection DSL recipes live under
`.claude/skills/qianniu-collect/recipes/taobao/` (15 recipes total: 13
`verified: true`, 2 `verified: false`), executed step-by-step by
`app.taobao_collect.rpa` over an injected CDP transport.

## Running Recipes in an App Task

Use the task's `vibe_seller_taobao_collection` tool. `list_recipes` lists the
bundled recipes, `preview_recipe` compiles with explicit parameters, and
`run_recipe` runs against the task's assigned store. Pass `recipe_id`, dates,
and recipe parameters under `options`. A response with `ok: false` carries the
failed step or login requirement. A dry run reports the compiled plan.

## Running Recipes from the Command Line (`collect_recipes.py`)

Operators can list, dry-run compile, and run recipes via the server's
`/api/collect/recipes` and `/api/collect/recipes/run` endpoints using
`.claude/skills/qianniu-collect/scripts/collect_recipes.py`:

```bash
CR=.claude/skills/qianniu-collect/scripts/collect_recipes.py
python3 $CR list --platform taobao --verified-only
python3 $CR preview tb_shop_overview --start 2026-10-03 --end 2026-11-01
python3 $CR preview tb_product_overall_metrics --product-id 100000000001
python3 $CR run tb_shop_overview --store <store> --start 2026-10-03 --end 2026-11-01
python3 $CR run tb_product_image_detail --store <store> --product-id 100000000001
python3 $CR run tb_product_image_detail --store <store>
```

When a run needs only product IDs, the server reads them from the selected
store's product list if none were supplied. Explicit IDs take precedence.
An offline preview still requires all missing parameters to be supplied.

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
  - `tb_inventory_product` (`商品供给`, `needsParams: true`). The upstream recipe declares `inventory_context` and `inventory_capture` for `ecommerce.inventory-capture.v1`. The current runner returns `UNSUPPORTED_CAPABILITY` before browser execution because those handlers are unavailable in the upstream runner checked for this port.
  - `tb_traffic_source_excel` (`流量转化`)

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
