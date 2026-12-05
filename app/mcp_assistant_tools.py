"""Restricted-session dispatch for the workspace assistant.

A ``--tools`` session (``app.ai.workspace_assistant``) has no task id.
Read-only monitoring is user-scoped; a mutating action is refused
rather than guessed. Image generation writes the workspace
``generated_images/`` directly — no task confirm card, nothing parked
on a task the assistant does not have. Write operations are left to
the task Agent and to humans.
"""

import asyncio
from pathlib import Path
import re
from typing import Any
from urllib.parse import quote
import uuid

from app import vision
from app.ai.workspace_assistant import ASSISTANT_READONLY_WORKBENCH_ACTIONS
from app.config import VIBE_SELLER_DIR
from app.mcp_taobao_merchant_tools import taobao_image_library
from app.mcp_taobao_workbenches import (
    taobao_competitor_watch,
    taobao_price_watch,
)

ApiCall = Any


async def assistant_store(*, executing: bool) -> str:
    """Store binding for a restricted session.

    Read-only monitoring is user-scoped: the REST routes take no
    store_id. A mutating action has nowhere to bind — it is refused,
    and the model asks the user rather than picking a store itself.
    """
    if not executing:
        return ''
    raise ValueError(
        '该写操作/扫描需要绑定店铺的任务，请到对应店铺新建任务执行；'
        '如需指定店铺，请告诉我店名。'
    )


async def assistant_library_store(call_api: ApiCall) -> str:
    """The image-library list filter, from the caller's own stores.

    The REST route filters by store_id. Without a task, the assistant
    lists each store it can see and unions them, so it never reads a
    store the signed-in user does not own.
    """
    stores = await call_api('GET', '/api/stores')
    if not isinstance(stores, list):
        return ''
    return ','.join(
        str(s['id']) for s in stores if isinstance(s, dict) and s.get('id')
    )


def _library_union(*responses: Any) -> Any:
    """Merge same-shape catalog pages into one.

    The image-library list returns ``{items, total, limit, offset,
    stores}``; a multi-store assistant merges the pages instead of
    handing the model one store's slice at a time.
    """
    pages = [r for r in responses if isinstance(r, dict)]
    if not pages:
        return responses[0] if responses else None
    if len(pages) == 1:
        return pages[0]
    items: list = []
    stores: dict = {}
    for page in pages:
        page_items = page.get('items')
        if isinstance(page_items, list):
            items.extend(page_items)
        for store in page.get('stores') or []:
            if isinstance(store, dict) and store.get('id') is not None:
                stores[store['id']] = store
    return {
        'items': items,
        'total': sum(int(page.get('total') or 0) for page in pages),
        'limit': pages[0].get('limit'),
        'offset': pages[0].get('offset'),
        'stores': sorted(stores.values(), key=lambda s: str(s.get('id'))),
    }


async def assistant_image_library(call_api: ApiCall, arguments: dict) -> Any:
    """Image-library dispatch for a store-less assistant session.

    The task tool forces ``store_id`` to the bound store. Here the
    signed-in user's stores are listed and each queried through the
    same handler (``task_store`` supplies the store — ``options`` may
    not). A write never reaches the REST layer.
    """
    raw = arguments.get('action')
    action = raw if isinstance(raw, str) else ''
    if action not in ASSISTANT_READONLY_WORKBENCH_ACTIONS.get(
        'vibe_seller_taobao_image_library', frozenset()
    ):
        raise ValueError('图库写入/打包请到店铺任务里做；这里只能查询。')
    store_ids = await assistant_library_store(call_api)
    if not store_ids:
        return {'items': [], 'total': 0, 'stores': []}
    pages = []
    for store_id in store_ids.split(','):

        async def bound(*, executing: bool, _sid=store_id) -> str:
            await assistant_store(executing=executing)
            return _sid

        pages.append(
            await taobao_image_library(
                arguments, call_api=call_api, task_store=bound
            )
        )
    if action == 'list':
        return _library_union(*pages)
    for page in pages:
        if isinstance(page, dict) and not (
            page.get('error') or page.get('detail')
        ):
            return page
    return pages[0] if pages else None


async def assistant_workbench(
    call_api: ApiCall, handler: Any, name: str, arguments: dict
) -> Any:
    """Run a monitoring handler with the assistant's store rules.

    Read-only actions hit the user-scoped REST routes. ``scan`` (and
    any other mutating action) is refused before it can pick a store.
    """
    raw = arguments.get('action')
    action = raw if isinstance(raw, str) else ''
    if action not in ASSISTANT_READONLY_WORKBENCH_ACTIONS.get(
        name, frozenset()
    ):
        raise ValueError(
            '该操作需要绑定店铺的任务（写操作留给任务 Agent 与人工）；'
            '这里只能查询。如需扫描/下单，请到对应店铺新建任务。'
        )
    return await handler(
        arguments, call_api=call_api, task_store=assistant_store
    )


def _vision_generated_name(raw: Any) -> str:
    """A .png basename under generated_images/, agent-supplied or not."""
    base = Path(str(raw or '')).name or 'image.png'
    base = re.sub(r'[^A-Za-z0-9._-]', '_', base)
    if not base.lower().endswith('.png'):
        base = base + '.png'
    return base


async def assistant_generate_image(arguments: dict) -> dict:
    """Image generation without a task workspace.

    The task tool posts to ``/api/tasks/{id}/image/generate`` and waits
    for the user's confirm card. The assistant has no task, so it
    generates directly into ``generated_images/`` under the workspace
    root (the same directory the vision router owns) and returns the
    path. No confirm card is created — nothing is parked on a task the
    assistant does not have.
    """
    prompt = str(arguments.get('prompt') or '').strip()
    if not prompt:
        raise ValueError('prompt is required')
    provider = vision.resolve_provider(
        arguments.get('provider'), arguments.get('model')
    )
    if not vision.is_fake() and not vision.backend_configured(provider):
        raise ValueError('未配置生图服务。请先在 设置 → AI → Vision 里配置。')
    model = vision.resolve_request_model(provider, arguments.get('model'))
    output_name = _vision_generated_name(arguments.get('output_name'))
    png = await vision.generate_image(
        prompt=prompt,
        model=model,
        reference_images=list(arguments.get('reference_images') or []),
        task_dir=VIBE_SELLER_DIR,
        aspect_ratio=arguments.get('aspect_ratio'),
        provider=provider,
    )
    out_dir = VIBE_SELLER_DIR / 'generated_images'
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / output_name
    if out_path.exists():
        out_path = out_dir / f'{out_path.stem}-{uuid.uuid4().hex[:6]}.png'
    await asyncio.to_thread(out_path.write_bytes, png)
    rel_path = f'generated_images/{out_path.name}'
    return {
        'status': 'ok',
        'path': rel_path,
        'url': f'/api/workspace/file/raw?path={quote(rel_path, safe="/")}',
        'prompt': prompt,
        'model': model,
    }


WATCH_HANDLERS = {
    'vibe_seller_taobao_price_watch': taobao_price_watch,
    'vibe_seller_taobao_competitor_watch': taobao_competitor_watch,
}
