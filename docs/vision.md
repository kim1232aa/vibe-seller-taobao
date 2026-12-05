# Vision — AI image generation

> User guide: [Integrations overview](integrations.md) — gateways are
> configured under Settings → AI → **统一聚合网关池** (one name + URL +
> key per aggregator: Magpie cloud, a local Magpie, 9Router, Birdsun,
> Gemini relays…). The pool discovers each gateway's image / review /
> reasoning models from `/v1/models`, a Gemini-native model gets its
> native aspect-ratio endpoint automatically, and any gateway can be
> synced into an AI-service profile with one click. The legacy
> per-provider Birdsun / Nano Banana slots still work.

General-purpose image generation for tasks: product photos, marketplace
listing images, infographics, banners, or an image the user just wants.
The two original providers — **kie** (kie.ai's unified API) and
**magpie** (an OpenAI-compatible `/v1/images/generations` gateway) —
remain the default routes; every other aggregator added to the pool is
addressed as `<gateway-id>:<model>` and talks the same protocol. The
agent proposes; the **user confirms and can edit** the prompt/model/ratio
before anything is generated; the result renders inline in the task
stream and is saved in the task workspace.

The Taobao-facing workbenches (3:4 main-image fill, material center,
buyer-show, main-image video, detail-page studio) share these gateways
and the per-key health scoring / 24 h cooldown in
`app/main_3_4/gateway_health.py`; a key that answers 401/402/429 is
rotated, and a rate-limited key sits out its cooldown instead of being
retried. The ChatGPT account pool (Settings → 号池) is a separate
same-conversation image route for buyer-show; see
[chatgpt-core-pool.md](chatgpt-core-pool.md).

## Model catalog and capability metadata

Both providers expose confirm-card model rows with derived capability
metadata so the frontend never mirrors a second copy of
`RATIO_CAPABILITIES` or reference rules:

* `aspect_ratios` — list of `W:H` strings the model actually accepts
  (excluding `'auto'`; empty list means ratio selection is unsupported).
* `supports_references` (`bool`) and `max_references` (`int`, `0` when
  references are not accepted, `1` for single-reference models, `14` for
  array/multi-reference models).

### kie.ai (`provider='kie'`)

kie.ai is a unified aggregator — a **single** configured key reaches every
image model through the same `POST /api/v1/jobs/createTask` endpoint. The
selectable set is a **curated** catalog in `app/vision_models.py`
(`IMAGE_FAMILIES`, plain literals), flattened to one `ImageModel` per
tier: our stable `id` (the contract the agent/frontend/tool pass and we
validate) → kie.ai's exact `slug`, plus the `provider`/`label` and a
per-image `usd` price. Per-model `aspect_ratios` and reference limits in
`catalog_public()` are derived directly from `RATIO_CAPABILITIES`
(including `map`-remapped families such as Ideogram) and `ref_field` /
`ref_array` in `app/vision_magpie.py`. The confirm card shows the price
as **$** (English) or **¥** (Chinese, fixed `USD_CNY` rate — an
illustrative hint, not a bill). Default is the first tier of the first
family, **Nano Banana Pro · 2K**.

### Magpie (`provider='magpie'`)

Magpie talks to an OpenAI-compatible gateway at `{magpie_base_url}/v1/images/generations`.
`MAGPIE_MODEL_IDS` in `app/vision_models.py` holds the verified image-output
gateway model ids (`magpie_catalog_public()` serves them offline). Every
outgoing magpie request (generation POST and URL image download GET)
sends a browser-like `User-Agent` header (`MAGPIE_USER_AGENT`) so gateway
edge protections do not reject requests with HTTP 403 (`error code: 1010`).
Magpie computes `size` (`WxH`) via `magpie_size()` and exposes
`MAGPIE_STANDARD_ASPECT_RATIOS` (`1:1`, `3:4`, `4:3`, `2:3`, `3:2`, `9:16`,
`16:9` — `1:1` and `3:4` live-verified, remaining ratios inferred from
the same `magpie_size()` mechanism) with `max_references = 14`. The client
encodes local reference files as data URLs. The task image card and the workbench's single-reference path use
`/v1/images/generations`. The workbench sends multiple references to
`/v1/images/edits` as ordered `images` entries with `image_url`. It requests
an aspect with `size` at the verified recommended tier (3:4 → 1440×1920,
1:1 → 1440×1440; never below 750×1000 / 750×750), states the canvas ratio
in the prompt, and measures the returned image before creating a candidate
(an upstream image between the minimum and the target is kept at its true
pixels — never upscaled). The
client reads the first response image from `b64_json` or downloads its `url`.
See the [Magpie image request implementation](https://github.com/yetone/magpie/blob/main/internal/gateway/image_mcp.go).

Zero-valued Magpie price fields are catalog placeholders.

### Provider selection (`resolve_provider`)

`resolve_provider(provider, model)` routes requests in order:

1. A slash (`/`) in `model` always selects `'magpie'`.
2. An explicit `'kie'` or `'magpie'` `provider` argument is honoured.
3. Otherwise it falls back to the persisted `default_provider` in
   `vision.json` (`'kie'` when unset, preserving existing installs).

Unknown model ids without a slash keep their provider's existing
behaviour and are never silently mapped to the other provider. Passing a
known kie catalog id with explicit/default `'magpie'` is rejected with
HTTP 400 before the confirm card.

**Curation rules** (do not import kie.ai's whole list — it has ~240
models): image-to-image/editing only; each major vendor's current
flagship plus at most one cheaper lane; nothing a sibling strictly
dominates (same vendor, newer, no more expensive); a flat per-image
price, because the card must show a price before the user confirms
(token-priced GPT Image 2.6 Sunburst/Flare are therefore out). Pure
utilities (Recraft bg-removal, Topaz upscale) take no prompt and don't
fit the card.

Current set (tiers in parens): Google — Nano Banana Pro (2K/4K), Nano
Banana 2.1 (1K/2K/4K); OpenAI — GPT Image 2.5 (1K/2K/4K), GPT Image 2.6
Economy (1K); ByteDance — Seedream 5 Pro (1K/2K), Seedream 5 Flash (2K);
Black Forest Labs — Flux-2 Pro (1K/2K), FLUX 3 Klein (1K/2K/4K); Qwen —
Qwen Image 3.0 Pro (1K/2K); xAI — Grok Imagine Image 2.0; Ideogram — V3
Remix (Turbo/Balanced/Quality). Ids that left the catalog are mapped to
a successor in `RETIRED_MODEL_IDS` (`gpt-image-2-2k` → `gpt-image-2-5-2k`),
so an agent, skill or saved schedule prompt naming an old id keeps its
model line instead of falling to the default.

**One selectable option per resolution/quality tier**, so the card shows
the *real* price of each tier instead of one hand-picked number. Each
tier's `extra` injects its own kie param (`resolution` / `quality` /
`size` / `rendering_speed`), merged over the family's `extra` — which
must carry every param the model's schema marks required (Seedream 5
Pro rejects a request without `aspect_ratio`). The other per-model
difference is the **reference-image input**: field name and cardinality
(`image_input`/`input_urls`/`image_urls` arrays, or a single
`image_url`); `generate_image()` builds the `input` from
`ref_field`/`ref_array`, so every model receives its references.

### Kept current by the `vision_catalog` sync job

`app/vision_catalog.py` serves the catalog (validation + served state;
the network steps live in `app/vision_catalog_sync.py`) and refreshes it on the
central sync scheduler (`vision_catalog`, daily) — **only on an install
with a kie.ai key** (and never in `VISION_FAKE` mode). This sync is only for
kie.ai; Magpie's model list is bundled and does not use it. A Vision settings
save with a kie.ai key triggers a background run when the scheduler is
armed for that job. Three steps, each failing soft (the previous or bundled
data keeps being served):

1. **Catalog** — fetch `app/vision_models.py` from `main`
   (`VISION_CATALOG_URL` overrides), parse it with `ast.literal_eval`
   (never executed), validate every family (allowlisted reference
   fields, no static `prompt`/reference params, slug/id shapes, price
   ceiling). An invalid family falls back to its bundled copy; a body
   with no valid family is rejected. Unlike provider presets, the
   bundled list is **not** a floor: dropping a superseded model on main
   is how curation reaches installs.
2. **Prices** — kie.ai's public pricing table
   (`POST /client/v1/model-pricing/page`, no key, paged). Each tier
   names its own row: `price_key` (the row anchor's `model=` value, else
   its path) plus `price_terms` (word sequences that must appear in the
   row description). Only `per image` rows count; conflicting rows, no
   row, or a price more than 4x from the bundled one keep the bundled
   price. `test_every_bundled_tier_has_one_live_price` pins that every
   tier resolves against a captured table.
3. **Availability** — `GET /api/v1/models` with the user's key. A family
   whose slug kie.ai no longer lists is hidden from the card and the
   tool enum (an id for it resolves to the default); a response that
   would hide *every* model is treated as an API change and ignored.

Results are cached at `~/.vibe-seller/cache/vision_catalog.json`
(re-validated on load). The request path never touches the network.
The in-task MCP server reads the catalog at import, so each task's tool
enum reflects the last sync. `tests/e2e/test_vision_catalog_live.py`
(opt-in, `VISION_LIVE_E2E=1`, spends ~$0.3) runs the sync against the
real kie.ai and generates one image per family through the real
upload → confirm path.

**Layering**: the MCP tool is platform-agnostic infrastructure. Platform
knowledge lives in skills — `amazon-image-studio` (Amazon image
requirements, gathering references from Amazon/1688, placeholder
pitfalls) is the first; other marketplaces (noon, MercadoLibre, …) add
their own skills on top of the same tool.

## Pieces

| Concern | Where |
|---|---|
| Config + kie.ai client + confirm registry | `app/vision.py` |
| Magpie gateway client + `http(s)://` / UA / capability derivation | `app/vision_magpie.py` |
| Model catalog (curated data + `MAGPIE_MODEL_IDS`) | `app/vision_models.py` |
| Catalog sync: main + live prices + availability | `app/vision_catalog.py`, job `vision_catalog` in `app/sync/jobs.py` |
| HTTP endpoints | `app/routers/vision.py` |
| MCP tool `vibe_seller_generate_image` | `app/mcp_tool_schemas.py` + `app/mcp_server.py` |
| Settings UI | `frontend/src/components/settings/UnifiedGatewaysPanel.tsx` (Settings → AI → unified gateway pool, incl. legacy Birdsun / Nano Banana slots), `GatewayKeyHealthSection.tsx` (per-key health score, inflight and 24h cooldown), `WorkbenchModelsPanel.tsx` (workbench model lists) |
| Confirm card + inline image | `frontend/src/components/conversation/ImageRequestCard.tsx`, `GeneratedImageCard.tsx` |
| Skill | `app/skills_v2/amazon-image-studio/SKILL.md` |

## Config / secret

Vision configuration lives in `~/.vibe-seller/vision.json` (mode 0600) —
kept out of the DB, mirroring `profiles.json`:

* `kie_api_key` — kie.ai API key (write-only secret; read back only as
  `kie_api_key_set` + last-4 `kie_api_key_masked`). `KIE_API_KEY` env var
  overrides the file.
* `magpie_api_key` — Magpie gateway API key (write-only secret; read back
  only as `magpie_api_key_set` + last-4 `magpie_api_key_masked`).
  `MAGPIE_API_KEY` env var overrides the file.
* `magpie_base_url` — Magpie gateway origin (an endpoint, **not** a
  secret — returned in plaintext alongside `magpie_base_url_set`, mirroring
  profile `ANTHROPIC_BASE_URL`). `MAGPIE_BASE_URL` env var overrides the
  file. **Must use `https://`**: other schemes are rejected with HTTP 400
  at save time and before generation. Supply the base URL, without the
  `/v1/images/generations` suffix; the client appends it. Passing an
  empty string (`""`) clears the stored `magpie_base_url`.
* `default_provider` — persisted fallback provider when a request omits
  `provider` and the model id has no `/`. Must be `'kie'` or `'magpie'`
  (invalid values return HTTP 400 before any file write); unset defaults
  to `'kie'`.
* `birdsun_keys` / `birdsun_base` — the Birdsun gateway (OpenAI-compatible
  images API) used by `birdsun:<model>` workbench ids. Set through
  `birdsun_api_keys` (one key per line; tried in order on 401/402/429) and
  `birdsun_base_url`; `BIRDSUN_KEYS` (comma separated) / `BIRDSUN_BASE`
  env vars override the file. Read back as `birdsun_api_keys_set`,
  `birdsun_key_count`, last-4 `birdsun_api_keys_masked`.
* `nano_banana_key` / `nano_banana_base` — the Gemini-native
  `generateContent` gateway used by `nano:<model>` ids. Set through
  `nano_banana_api_key` / `nano_banana_base_url`; env `NANO_BANANA_KEY` /
  `NANO_BANANA_BASE` override. Read back as `nano_banana_api_key_set` +
  last-4 `nano_banana_api_key_masked`.
* Both gateway URLs must be `https://`. An empty key field keeps the stored
  key (the REST secret guard restores it); `clear_secrets` (a list drawn
  from `kie_api_key`, `magpie_api_key`, `birdsun_api_keys`,
  `nano_banana_api_key`) erases keys explicitly.
* `image_providers` — gateways the admin adds from Settings, each
  `{id, name, base_url, api_key}`. A gateway on the same machine is just one
  of these (`base_url: http://127.0.0.1:34251`); nothing in the code
  classifies a gateway as local or remote. Its models are `<id>:<model>`
  (the `birdsun:` / `nano:` convention) and `app/vision.py::_generate_magpie`
  strips the prefix, calling that gateway's URL with its key; an unprefixed
  id always goes to the default Magpie gateway. `name` is display-only —
  the workbench picker renders `<name> / <model>`. At most 8 entries; ids are
  `a-z 0-9 _ -`, the reserved words (`magpie`, `kie`, `birdsun`, `nano`) are
  refused. An omitted, blank, or masked `api_key` keeps the saved key for
  the same ID and URL. Set it to `null` to clear that provider's key.
  Models of a removed gateway disappear from the workbench options and
  requests that still name that gateway are rejected.
* `workbench_generation_models` / `workbench_review_models` (+
  `workbench_default_*_model`) — the 3:4 workbench's editable model lists,
  edited through `GET/PUT /api/vision/workbench-models` (Settings → AI →
  Main-image workbench models). Absent means the built-in lists. Every
  reader goes through `app/main_3_4/model_registry.py`: the pickers
  (`…/main-3-4/ai-models`), the review allow-list and the default used when
  a request names no model, so the UI never offers an id the server
  refuses. Added ids are checked for a callable route (`vendor/model`,
  `birdsun:`, `nano:`, or `<id>:` of a configured `image_providers`
  entry); ids measured unusable are refused (the codex proxy
  that ignores `size` for generation, `KNOWN_NON_VISION_MODELS` for review).

Admin-only to update; omitting a field on `PUT /api/vision/config` leaves
the stored value intact, and invalid inputs never modify `vision.json`.
See `app/vision.py` and `app/vision_magpie.py`.

## Not configured → tool hidden, agent guides the user

Image generation is **conditionally registered**: when neither provider
has its required settings (a kie.ai key, or a Magpie key and base URL)
and `VISION_FAKE` is off, `mcp_server._visible_tools()` drops
`vibe_seller_generate_image` from `tools/list`. The MCP process is
per-task, so the set is read once at task start (no `list_changed`;
a provider configured mid-task appears on the next task).

Discoverability is one line, in ONE place — **not** per-skill:
`VISION_SETUP_BREADCRUMB` in `app/task_runner.py`, appended by
`_build_system_extra()` **only** under the same unconfigured condition
(configured tasks pay zero tokens). It tells the agent to guide the user
to Settings → AI → Vision and to emit the link `[Settings → AI →
Vision](#vision-setup)`. The frontend (`MessageBubble`) renders that
`#vision-setup` href as an inline CTA button that navigates to the
Vision settings panel — the visible text may be translated, the href is
the stable contract. Skills carry nothing about setup.

Tests: `tests/unit/test_mcp_tool_visibility.py` (hide/show/fake) +
`tests/unit/test_prompt_assembly.py::TestVisionSetupBreadcrumb`.

## Routes

| Method | Path | Notes |
|---|---|---|
| GET | `/api/vision/config` | `{kie_api_key_set, kie_api_key_masked, magpie_api_key_set, magpie_api_key_masked, magpie_base_url, magpie_base_url_set, default_provider, models, magpie_models, default_model, fake}` — never raw API keys |
| PUT | `/api/vision/config` | Update `{kie_api_key, magpie_api_key, magpie_base_url, default_provider, birdsun_api_keys, birdsun_base_url, nano_banana_api_key, nano_banana_base_url, image_providers, clear_secrets}` (admin only; validates provider and the base URL before saving — Magpie accepts `http://` for a gateway on this machine) |
| GET | `/api/vision/workbench-models` | The workbench model lists, defaults, built-ins and `customized` flags (any user) |
| PUT | `/api/vision/workbench-models` | Admin-only: replace `generation_models` / `review_models`, set `default_*_model`, or `reset_generation` / `reset_review` |
| POST | `/api/tasks/{id}/image/generate` | MCP-tool entry + confirm gate (see below) |
| POST | `/api/tasks/{id}/image/confirm` | User's approve/edit/cancel |

## Poll budget is per resolution tier (and a timeout is resumable)

kie.ai generation is async: `createTask` returns a `taskId`, then we poll
`recordInfo` until `success`. Two rules, both learned from one live
failure:

**1. The budget scales with output pixels.** It used to be a flat
`60 × 4s = 240s` with a comment sized for 2K ("Pro 2K ~ 60s"). Measured
live against `nano-banana-pro` with the same prompt + reference: 2K lands
in ~60s, **4K took 147s** on one run and **exceeded 240s** on another —
a real user generation, which the flat budget killed at 4m17s. So 4K's
*tail* is what needs covering, not its median: `poll_budget_s()` in
`app/vision.py` reads the tier from the model's own
`extra['resolution']` and gives 1K/2K 240s, 4K **600s**. Quality- or
speed-tier models (`quality`, `rendering_speed`) get the default.
`vibe_seller_generate_image`'s MCP call passes `timeout=None`
(`mcp_server.call_api`), so nothing upstream caps this.

**2. Giving up does not cancel the job — it finishes and is billed.**
The old code raised a bare `RuntimeError('timed out')` and dropped the
`taskId`, orphaning an image the user had already paid for. Now
exhaustion raises `vision.GenerationTimeout`, which carries
`kie_task_id`; the router stores it in `_INFLIGHT[task_id] = (kie_task_id,
model)` and returns **504** whose message tells the agent to retry the
**same** model. That retry resumes the existing job via
`generate_image(resume_task_id=…)` — skipping both the reference upload
and `createTask`, so the already-billed image is collected instead of
bought twice. The handle is keyed by model as well, because resuming
another model's job would return the wrong image.

**Why the message insists on the same model.** The model on the confirm
card is the *user's* choice. On the live failure the agent read
`timed out`, reasoned "let me try a different model", and silently
dropped from the 4K the user had selected to `gpt-image-2-2k` — a
different image, a second charge, and the 4K job abandoned mid-flight.
The 504 text and the tool description now both say: retry the same model,
never substitute.

## Confirm-gate flow

The confirmation is a **server-side block**, not a permission hook — so
it works regardless of the agent's permission mode (auto/bypass or plan):

1. The agent calls `vibe_seller_generate_image`. The MCP proxy forwards
   it to `POST /api/tasks/{id}/image/generate` with a long httpx timeout.
2. Outside `VISION_FAKE`, the endpoint **fails immediately with 400 if
   the selected provider lacks its required settings**.
3. Otherwise it registers a per-request `asyncio.Future`, emits an
   `image_request` SSE event `{task_id, request_id, prompt, model, provider,
   models, reference_images, ...}`, and awaits the future.
4. The frontend renders `ImageRequestCard` — editable prompt, model and
   supported aspect ratios, with Confirm/Cancel — and calls
   `POST /api/tasks/{id}/image/confirm` with `request_id`, `action`, and
   the edited fields to resolve the future.
5. On confirm the endpoint calls the selected provider: kie.ai creates,
   polls and downloads a job, while Magpie requests the image directly.
   It saves the image to `~/.vibe-seller/tasks/{id}/generated_images/<name>.png`,
   emits `image_generated {task_id, request_id, path, url}`, and returns
   the workspace path to the agent. On cancel it returns a `cancelled`
   status and writes nothing.

The user's edited prompt/model win over the agent's proposal. The saved
image is served by the existing `GET /api/tasks/{id}/files/{path}`
endpoint and shown inline via `GeneratedImageCard` (distinct from the
finished-task file explorer).

## Prompt-generality contract (baked into the tool + skill)

The product's appearance comes **only from the reference images**, never
from prompt words — so the same prompt skeleton works for any product
(a phone charger, a kettle, a lantern). The prompt sets only layout,
background, on-image text (infographics, spelled exactly, in the user's
language), and compliance. The one negative constraint is generic: "do
not invent elements not in the references." The agent writes the prompt
in the user's language and self-audits each result against the original
supplier photo, regenerating with a specific correction if it differs.

## `generated_images/` is model-owned (enforced)

The directory has exactly **one writer**: the vision router, after the
user confirms a generation. Every file there carries provenance — a
`generated_image` task message recording the prompt and the model — and
that message is the claim `GeneratedImageCard` renders those bytes
under. So a locally built or edited file may not TAKE OVER a
`generated_images/` path: to change a generated image — background not
white enough, product too large, wrong crop — the agent calls
`vibe_seller_generate_image` again with the previous image as
`reference_image`. Producing or editing image files anywhere else is
ordinary work (resizing a user's photo to a platform's minimum,
webp→jpg, cropping a screenshot), and the guards inspect nothing there.

Two PreToolUse guards in `app/ai/image_guards.py` hold the invariant
(a third, below the table, is about reading):

| Guard | Denies |
|---|---|
| `check_local_image_edit` (Bash, registered in the `first_bash_deny` chain) | acts landing on `generated_images/` only: a write into it (redirect, inline save), or a file-moving / converting command (`cp`/`mv`/`rm`/`tee`, `magick`/`ffmpeg` …) with the directory among its arguments. A copy OUT (`cat generated_images/… > work.png`) is a read and stays allowed — edit that copy freely |
| `check_generated_image_write` (Write/Edit/MultiEdit/NotebookEdit tool args) | the file-tool hop around the above — any `generated_images/**` target |

**Reading an image is not blocked** (`file`, `stat`, `Image.open` +
numpy): only *overwriting the tool's directory* is. The one exception is the built-in
`Read` tool on a model the catalog labels text-only
(`profiles.model_sees_images` is `False`, e.g. MiniMax M2.x):
`check_image_read_without_vision` refuses it and points the agent at
the page's DOM text. That model's image block is dropped silently, so
whatever it "saw" is invented — in CI one reported campaigns that were
not on the page. Unknown models are left alone. Guards inspect the inline command text
only, so skill scripts that legitimately touch images
(`amazon-listing/scripts/ocr_1688.py` reads them for OCR) are
unaffected. The deny message routes the agent to the correct fix —
regenerate with the previous generated image as a `reference_image` and
a prompt naming only the change — and states that the rule is platform
policy, so the agent does not record a local-processing workaround as
knowledge.

The same blindness applies to images the **user** attaches to a task on
such a model: the backend says so before the model answers — a `notice`
under the user's message, and the agent is told not to Read them — see
[backend.md § Things the backend tells the user itself](backend.md#things-the-backend-tells-the-user-itself).

**Why it is a guard and not just prose.** Task `2fde3b9c` ("keep the
content, only remove the background") generated the image with the
tool, then could not *see* the result: the task ran on a text-only
profile, so `Read` returned an image block the model discarded. It
substituted a numpy pixel audit, judged the background off-white
(254,254,253) and the product over-filled, and rebuilt the deliverable
with `rembg` + Pillow **over the tool's own PNG at the same path**. The
user's inline card still read `model: gpt-image-2-2k` while displaying
a locally composited image, and the agent's knowledge update wrote "prefer rembg over
`vibe_seller_generate_image`" into store knowledge — which would have
made every later image task do the same. Hence the companion rule in
the tool description and `amazon-image-studio` §3: **if you cannot
actually see the image, hand it to the user to judge** (it renders
inline) — never substitute a pixel-measurement proxy, and never act on
what one measured.

## Testing / VISION_FAKE

`VISION_FAKE=1` short-circuits the kie.ai network and returns a
deterministic placeholder PNG, so the whole confirm→save→display path is
exercised offline and for free. Used by the workflow tests
(`tests/workflow/test_wf_vision_image.py`) and the Playwright e2e
(`tests/e2e/test_vision_image_ui.py`). Unit tests:
`tests/unit/test_vision.py`, `tests/unit/test_vision_aspect.py`,
`tests/unit/test_vision_catalog.py`, and
`tests/unit/test_vision_settings_contract.py`.
