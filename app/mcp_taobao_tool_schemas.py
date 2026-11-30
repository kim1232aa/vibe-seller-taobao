"""In-task MCP schemas for the Taobao workbench and publish preflight."""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.taobao_publish.descriptions import DescBackfillRequest
from app.taobao_publish.models import PublishDraft


class TaobaoWorkbenchInput(BaseModel):
    model_config = ConfigDict(extra='forbid')

    action: Literal['list', 'models', 'generate', 'retry', 'review', 'writeback_plan']
    item_id: str | None = Field(default=None, pattern=r'^[0-9]{5,24}$')
    options: dict[str, Any] = Field(default_factory=dict)


class TaobaoCollectionInput(BaseModel):
    model_config = ConfigDict(extra='forbid')

    action: Literal[
        'list_records', 'collect_item', 'list_recipes',
        'preview_recipe', 'run_recipe', 'preview_publish',
    ]
    options: dict[str, Any] = Field(default_factory=dict)


TAOBAO_TOOLS = [
    {
        'name': 'vibe_seller_taobao_workbench',
        'description': (
            'Use the material workbench of the store bound to this task. '
            'List scanned items with status, shelf_status, q, limit or offset '
            'in options. Models returns the selectable image and review models. '
            'Generate, retry and review take item_id. Generation options '
            'include slot_indices, target_aspect (1:1 or 3:4), ordered '
            'reference_slots, generation_method, ai_model, ai_mode and '
            'prompt_style. Review accepts candidate_id, slot_indices, '
            'review_model and auto_retry. The UI sees the same candidates '
            'and review results. writeback_plan reads the current plan. '
            'Human approval and submission take place in the workbench UI.'
        ),
        'inputSchema': TaobaoWorkbenchInput.model_json_schema(),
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
