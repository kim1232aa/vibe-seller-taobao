"""In-task MCP schemas for Taobao workbenches and publish preflight."""

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.taobao_publish.descriptions import DescBackfillRequest
from app.taobao_publish.models import PublishDraft

_ItemId = Annotated[str, Field(pattern=r'^[0-9]{5,24}$')]
_RouteId = Annotated[str, Field(pattern=r'^[A-Za-z0-9_-]{1,64}$')]
_ShopKey = Annotated[
    str, Field(pattern=r'^[A-Za-z0-9_-][A-Za-z0-9._-]{0,252}$')
]
_ImageId = Annotated[str, Field(pattern=r'^[A-Za-z0-9:_-]{1,128}$')]
_DetailSlotId = Literal[
    'detail_01',
    'detail_02',
    'detail_03',
    'detail_04',
    'detail_05',
    'detail_06',
    'detail_07',
]


class _WorkbenchInput(BaseModel):
    model_config = ConfigDict(extra='forbid')

    options: dict[str, Any] = Field(
        default_factory=dict, description='Options for the selected action.'
    )


class TaobaoWorkbenchInput(_WorkbenchInput):
    action: Literal[
        'list',
        'models',
        'generate',
        'retry',
        'review',
        'writeback_plan',
        'batch_start',
        'batch_latest',
        'batch_status',
        'batch_cancel',
        'batch_resume',
        'scan_start',
        'scan_latest',
        'scan_status',
        'scan_cancel',
        'reset_stuck',
    ]
    item_id: _ItemId | None = None
    job_id: _RouteId | None = None


class TaobaoMaterialCenterInput(_WorkbenchInput):
    action: Literal[
        'list',
        'models',
        'presets',
        'sync',
        'generate',
        'cutout_transparent',
        'purify_white',
        'generate_copy',
        'update_copy',
        'review',
        'read_only',
        'refresh_read_only',
        'export',
    ]
    item_id: _ItemId | None = None
    candidate_id: _RouteId | None = None
    entry: Literal['feeds', 'tests'] | None = None


class TaobaoBuyerShowInput(_WorkbenchInput):
    action: Literal[
        'status',
        'models',
        'profile',
        'colors',
        'match_color_preview',
        'identify_product',
        'list',
        'get',
        'upload',
        'reverse',
        'generate',
        'regenerate',
        'batch_generate',
        'export',
    ]
    task_id: _RouteId | None = Field(
        default=None, description='Workbench buyer-show task ID, not AI task.'
    )
    source_paths: list[str] | None = Field(
        default=None,
        min_length=1,
        max_length=10,
        description='Image paths in the current AI task workspace for upload.',
    )


class TaobaoVideoStudioInput(_WorkbenchInput):
    action: Literal[
        'catalog',
        'recommend_strategies',
        'list',
        'create',
        'get',
        'add_local_asset',
        'generate_script',
        'update_script',
        'tts',
        'compose',
        'probe',
        'media_probe',
        'draft',
        'analyze_acoustic',
        'import_muse_local',
        'script_checks',
        'script_export',
        'reverse_capabilities',
        'reverse_get',
        'reverse_options',
        'reverse_upload',
        'reverse_analyze',
        'reverse_transcribe',
        'reverse_migrate',
        'reverse_apply',
        'reverse_frame',
        'writeback_status',
        'export',
        'batch_status',
        'add_batch_image',
        'batch_start',
    ]
    project_id: _RouteId | None = None
    export_kind: Literal['video', 'draft', 'mp3', 'srt'] | None = None
    source_path: str | None = Field(
        default=None,
        description=(
            'Reference video path in the current AI task workspace for '
            'reverse_upload.'
        ),
    )
    frame_index: int | None = Field(
        default=None,
        ge=0,
        le=500,
        description='Zero-based extracted frame index for reverse_frame.',
    )


class TaobaoDetailStudioInput(_WorkbenchInput):
    action: Literal[
        'models',
        'store_items',
        'list',
        'create',
        'get',
        'update',
        'upload_references',
        'import_store_references',
        'plan',
        'update_slot',
        'refine_slot',
        'generate_slot',
        'review_slot',
        'batch_generate',
        'batch_stop',
        'export',
    ]
    project_id: _RouteId | None = None
    slot_id: _DetailSlotId | None = None
    source_paths: list[str] | None = Field(
        default=None,
        min_length=1,
        max_length=14,
        description=(
            'Image paths in the current AI task workspace for '
            'upload_references.'
        ),
    )


class TaobaoImageLibraryInput(_WorkbenchInput):
    action: Literal[
        'list',
        'get',
        'redraw',
        'download',
        'trace_archive',
        'batch_download',
        'set_tags',
    ]
    image_id: _ImageId | None = None


class TaobaoItemManageInput(_WorkbenchInput):
    action: Literal[
        'capabilities',
        'query_items',
        'preview_action',
        'get_plan',
        'readback',
        'excel_export',
        'excel_inspect',
        'excel_preview',
        'excel_file',
        'import_results',
        'health_candidates',
    ]
    plan_id: _RouteId | None = None
    source_path: str | None = Field(
        default=None,
        description=(
            'Path to an .xlsx workbook or scored .json report inside the '
            'current AI task workspace.'
        ),
    )


class TaobaoMarketingInput(_WorkbenchInput):
    action: Literal[
        'list',
        'create',
        'get',
        'update',
        'preview',
        'cancel',
        'task_prompt',
        'mark_execution',
        'record_results',
    ]
    draft_id: _RouteId | None = None


class TaobaoPriceWatchInput(_WorkbenchInput):
    action: Literal['list', 'create', 'check', 'alerts', 'history']
    watch_id: _RouteId | None = Field(
        default=None, description='Required for check and history.'
    )


class TaobaoCompetitorWatchInput(_WorkbenchInput):
    action: Literal['list', 'scan', 'snapshots', 'snapshot', 'diff']
    shop_key: _ShopKey | None = Field(
        default=None,
        description='Shop key from list; required except for list.',
    )
    snapshot_id: _RouteId | None = Field(
        default=None, description='Required for snapshot.'
    )


class CompetitorScanOptions(BaseModel):
    model_config = ConfigDict(extra='forbid')

    max_pages: int | None = Field(default=None, ge=1)


class CompetitorDiffOptions(BaseModel):
    model_config = ConfigDict(extra='forbid')

    base: _RouteId | None = None
    target: _RouteId | None = None


class TaobaoCollectionInput(BaseModel):
    model_config = ConfigDict(extra='forbid')

    action: Literal[
        'list_records',
        'collect_item',
        'list_recipes',
        'preview_recipe',
        'run_recipe',
        'preview_publish',
    ]
    options: dict[str, Any] = Field(default_factory=dict)


TAOBAO_TOOLS = [
    {
        'name': 'vibe_seller_taobao_workbench',
        'description': (
            'Use the material workbench of the store bound to this task. '
            'List scanned items with status, shelf_status, q, limit or offset '
            'in options. Models returns the selectable image and review models. '
            'Generate, retry and review take item_id. Generation always runs '
            'pure AI full-image generation with an auto-written brief, and '
            'options include slot_indices, target_aspect (1:1 or 3:4), ordered '
            'reference_slots, ai_model, and prompt_model. Review accepts '
            'candidate_id, slot_indices, review_model and auto_retry. The UI '
            'sees the same candidates and review results. writeback_plan reads '
            'the current plan. batch_start takes options.item_ids. scan_start '
            'uses CDP and requires manual verification if challenged. Check '
            'progress via batch_latest/scan_latest or batch_status/scan_status '
            'with job_id. reset_stuck only recovers overdue items. Human '
            'approval and submission take place in the workbench UI.'
        ),
        'inputSchema': TaobaoWorkbenchInput.model_json_schema(),
    },
    {
        'name': 'vibe_seller_taobao_material_center',
        'description': (
            'Work in the Material Center of the bound Taobao/Tmall store. '
            'List items and missing materials, sync from Qianniu, list models '
            'and presets, and generate candidate images or copy drafts. '
            'Generate requires item_id and options.material_type (white_bg, '
            'transparent or scene). AI review requires item_id and '
            'candidate_id. read_only and refresh_read_only require entry '
            '(feeds or tests). Export saves a review ZIP in this task, not '
            'a submission. Human review and Qianniu writeback are UI-only.'
        ),
        'inputSchema': TaobaoMaterialCenterInput.model_json_schema(),
    },
    {
        'name': 'vibe_seller_taobao_buyershow',
        'description': (
            'Check status, models, profile and colors, list existing buyer '
            'show jobs, reverse reference images and generate candidates via '
            'the gateway. identify_product updates the shared product profile. '
            'The workbench queue is shared across stores; use '
            'the buyer-show task_id, not the AI task ID. Upload takes '
            'source_paths in this task workspace. Approve images in the UI; '
            'export saves a ZIP only after recorded human approval.'
        ),
        'inputSchema': TaobaoBuyerShowInput.model_json_schema(),
    },
    {
        'name': 'vibe_seller_taobao_video_studio',
        'description': (
            'Prepare main-image video for the bound store: create a project, '
            'add local assets, generate a script, TTS and a preview video, '
            'run script 9-point checks (script_checks) and export dual-table '
            'scripts (script_export with options.format=json|markdown), probe '
            'media (probe/media_probe), reverse/transcribe/migrate/apply '
            'reference videos (reverse_capabilities, reverse_get, '
            'reverse_options, reverse_upload with source_path, reverse_analyze, '
            'reverse_transcribe, reverse_migrate, reverse_apply, reverse_frame '
            'with frame_index), check writeback status, or export project '
            'files to the task. Project actions take project_id; export also '
            'takes export_kind. Start a local video batch via batch_start and '
            'inspect the shared batch via batch_status. Single-project '
            'confirmations and all Qianniu submissions stay in the UI.'
        ),
        'inputSchema': TaobaoVideoStudioInput.model_json_schema(),
    },
    {
        'name': 'vibe_seller_taobao_detail_studio',
        'description': (
            'Prepare 7-slot Taobao detail-page images for the bound store: '
            'inspect models and specs (models), list synced store items '
            '(store_items), list/create/get/update store-scoped projects, '
            'upload reference images from this task workspace '
            '(upload_references with source_paths) or import URLs belonging to '
            'this store’s synced items (import_store_references), plan 7 slots '
            '(plan), edit/refine/generate/AI-review individual slots (update_slot, '
            'refine_slot, generate_slot, review_slot with slot_id '
            'detail_01..detail_07), run/stop batch generation (batch_generate, '
            'batch_stop), and export a review ZIP to the task workspace '
            '(export, optional options.approved_only). Human confirmation and '
            'project deletion stay in the Detail Studio UI.'
        ),
        'inputSchema': TaobaoDetailStudioInput.model_json_schema(),
    },
    {
        'name': 'vibe_seller_taobao_image_library',
        'description': (
            'Query and reuse generated images belonging to this task’s bound '
            'store in the Image Library (main34 and material sources only). '
            'Actions: list (filters in options; store_id is forced to the '
            'bound store), get, redraw, download (saves image into this task '
            'workspace), trace_archive (saves prompt/trace ZIP), batch_download '
            '(options.image_ids, all verified same-store), and set_tags '
            '(options.tags on a same-store image_id). Unassigned global '
            'sources (buyershow, free_studio) and global tag deletion stay in '
            'the Image Library UI.'
        ),
        'inputSchema': TaobaoImageLibraryInput.model_json_schema(),
    },
    {
        'name': 'vibe_seller_taobao_item_manage',
        'description': (
            'Read live listing items and prepare product-management previews '
            'for the bound Taobao/Tmall store: capabilities, query_items '
            '(options.scope on_sale|inventory|recycle), preview_action '
            '(up|down|delete|restore preview plan), get_plan, readback, '
            'excel_export (saves .xlsx to task workspace), excel_inspect '
            '(source_path .xlsx), excel_preview, excel_file (saves import.xlsx '
            'to task workspace), import_results (plan_id + source_path .xlsx), '
            'and health_candidates (store-health scored.json). Live execute '
            'and import confirmations are Web UI human-only; PlanStore '
            'isolates plans by (store_id, owner_id), so AI-created plans '
            'cannot be executed directly and require operator preview/confirm '
            'in the Item Manage UI.'
        ),
        'inputSchema': TaobaoItemManageInput.model_json_schema(),
    },
    {
        'name': 'vibe_seller_taobao_marketing',
        'description': (
            'Manage marketing drafts (activity, coupon, item_discount) for '
            'the bound store: list, create, get, update, preview, cancel, '
            'task_prompt (for confirmed/executing drafts), mark_execution '
            '(claims a human-confirmed draft for this task), and '
            'record_results (reports per-item readback results). Human '
            'confirmation (confirm) is Web UI-only; real Qianniu browser '
            'writes still require step-by-step AskUserQuestion confirmation '
            'per qianniu-marketing.'
        ),
        'inputSchema': TaobaoMarketingInput.model_json_schema(),
    },
    {
        'name': 'vibe_seller_taobao_collection',
        'description': (
            'Work with the collection and publish preview of this task’s '
            'bound store. list_records reads saved items. collect_item uses '
            'options.url (or item_id), use_mtop and fetch_desc. list_recipes '
            'accepts platform, domain and verified_only. preview_recipe and '
            'run_recipe take recipe_id, start, end, params and other normal '
            'recipe options. preview_publish takes collected_item_id plus '
            'publish preview options. It returns the preview without '
            'submitting it. Use the Collect and Publish view to submit.'
        ),
        'inputSchema': TaobaoCollectionInput.model_json_schema(),
    },
    {
        'name': 'vibe_seller_taobao_price_watch',
        'description': (
            'Monitor public Taobao/Tmall product prices for the current task '
            'identity. list and alerts return its watches and price alerts. '
            'create requires options.url (a public HTTPS product page); '
            'optional settings are label, threshold_percent, interval_minutes, '
            'price_selector and notify_bot_id. check and history require '
            'watch_id. If check returns human_required, stop and tell the '
            'user that browser verification requires a human.'
        ),
        'inputSchema': TaobaoPriceWatchInput.model_json_schema(),
    },
    {
        'name': 'vibe_seller_taobao_competitor_watch',
        'description': (
            'Watch public listings of peer shops registered in Competitor '
            'Watch. list returns shop keys and pacing state. For the other '
            'actions supply shop_key. scan uses the task’s bound store '
            'browser and returns a snapshot and diff; options.max_pages may '
            'only lower the backend cap. snapshots lists saved scans, '
            'snapshot reads one by snapshot_id, and diff compares snapshots '
            '(optional options.base and options.target IDs). If scanning is '
            'paused for verification, direct the user to the Competitor Watch '
            'UI; do not resume automatically.'
        ),
        'inputSchema': TaobaoCompetitorWatchInput.model_json_schema(),
    },
    {
        'name': 'vibe_seller_taobao_validate_publish',
        'description': (
            'Precheck a Taobao draft locally before creating an item. '
            'Checks ordered main-image slots (first image is the cover), '
            'explicit 3:4 dimensions, Pid/Vid mappings and any attached '
            'video. Map video states to the named local enum values; '
            'unknown or unapproved states block the precheck. Returns '
            'ok, errors and warnings with field paths. Does not upload '
            'anything or call Taobao.'
        ),
        'inputSchema': PublishDraft.model_json_schema(),
    },
    {
        'name': 'vibe_seller_taobao_plan_desc_backfill',
        'description': (
            'Plan the description edit for an existing Taobao item. '
            'Supply the new item ID, original PC HTML and/or mobile JSON, '
            'and separate original-to-uploaded URL maps for that item. '
            'For mobile JSON, identify the confirmed image URL fields by '
            'path, e.g. [*].content.url or [1].src. Returns DESC_REWRITTEN '
            'with both requested descriptions, or NEEDS_DESC_BACKFILL '
            'with unresolved references and no partial payload. This is '
            'a local rewrite, not an HTML sanitizer or a submit call. '
            'Retry for the same item ID; do not create another item.'
        ),
        'inputSchema': DescBackfillRequest.model_json_schema(),
    },
]
