"""In-task MCP schemas for local Taobao validation and backfill planning."""

from app.taobao_publish.descriptions import DescBackfillRequest
from app.taobao_publish.models import PublishDraft

TAOBAO_TOOLS = [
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
