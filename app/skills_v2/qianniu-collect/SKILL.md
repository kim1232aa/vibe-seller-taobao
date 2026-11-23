---
name: qianniu-collect
description: "Declarative Taobao/Qianniu collection recipes (13 verified + 2 unverified) and CDP step executor (`app.taobao_collect`). Use when selecting, validating, or running Taobao seller collection recipes with explicit `LOGIN_REQUIRED` human handoff."
requires: [qianniu-shared]
---

# Qianniu Collect — Taobao Declarative Recipes

Bundled Taobao collection DSL recipes live under
`.claude/skills/qianniu-collect/recipes/taobao/` (15 recipes total: 13
`verified: true`, 2 `verified: false`), executed step-by-step by
`app.taobao_collect.rpa` over an injected CDP transport.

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
  - `tb_inventory_product` (`商品供给`, `needsParams: true`)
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
