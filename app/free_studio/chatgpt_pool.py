from __future__ import annotations

import asyncio
import base64
from pathlib import Path
from typing import Any

from app import vision
from app.free_studio import FreeStudioError

POOL_PROVIDER = 'chatgpt-pool'
POOL_PREFIX = f'{POOL_PROVIDER}/'
POOL_MODEL_ID = f'{POOL_PREFIX}gpt-image-2'


def is_pool_model(model_id: str | None) -> bool:
    return str(model_id or '').strip().startswith(POOL_PREFIX)


def chatgpt_pool_catalog() -> dict[str, Any]:
    from app.buyershow.same_conv import ChatGPTSameConvAdapter  # noqa: PLC0415
    from app.chatgpt_core.runtime import default_runtime  # noqa: PLC0415
    from app.chatgpt_core.services.image_model_service import (  # noqa: PLC0415
        ImageModelService,
    )

    runtime = default_runtime()
    data_dir = runtime.config.data_dir
    service = ImageModelService(
        data_dir / 'image_models.json' if data_dir is not None else None
    )
    available, reason = ChatGPTSameConvAdapter().availability()
    models = []
    for item in service.list_models():
        model_id = f'{POOL_PREFIX}{item["id"]}'
        models.append({
            **item,
            'id': model_id,
            'display_name': f'ChatGPT 号池 / {item["display_name"]}',
            'available': available,
            'unavailable_reason': '' if available else reason,
        })
    return {
        'generation_models': [item['id'] for item in models],
        'models': models,
        'available': available,
        'reason': '' if available else reason,
    }


async def generate_chatgpt_pool_image(
    *,
    prompt: str,
    model: str,
    aspect_ratio: str,
    reference_paths: list[Path],
    output_size: str = '2k',
    pool_runtime: Any = None,
) -> bytes:
    from app.chatgpt_core.protocol.conversation import (  # noqa: PLC0415
        ConversationRequest,
        collect_image_outputs,
        encode_images,
        stream_image_outputs_with_pool,
    )
    from app.chatgpt_core.runtime import resolve_runtime  # noqa: PLC0415

    catalog = chatgpt_pool_catalog()
    record = next(
        (item for item in catalog['models'] if item['id'] == model),
        None,
    )
    if record is None:
        raise FreeStudioError(
            'invalid_request',
            f'号池未启用模型 {model}，请先在号池模型目录启用',
            status_code=400,
        )
    if not catalog['available']:
        raise FreeStudioError(
            'gateway_not_configured',
            catalog['reason'] or 'ChatGPT 号池当前不可用',
            status_code=400,
        )

    runtime = resolve_runtime(pool_runtime)
    images = await asyncio.to_thread(
        lambda: encode_images([
            (path.read_bytes(), path.name, 'image/png')
            for path in reference_paths
        ])
    )
    request = ConversationRequest(
        model=model.removeprefix(POOL_PREFIX),
        prompt=prompt,
        images=images,
        size=aspect_ratio or None,
        output_size=output_size,
        response_format='b64_json',
        persist_result=False,
        message_as_error=True,
    )
    try:
        result = await asyncio.to_thread(
            lambda: collect_image_outputs(
                stream_image_outputs_with_pool(request, runtime=runtime)
            )
        )
    except FreeStudioError:
        raise
    except Exception as exc:
        raise FreeStudioError(
            'upstream_error',
            f'ChatGPT 号池生图失败：{exc}',
            status_code=502,
        ) from exc
    data = result.get('data') or []
    encoded = str(data[0].get('b64_json') or '') if data else ''
    if not encoded:
        raise FreeStudioError(
            'upstream_error',
            'ChatGPT 号池没有返回图片',
            status_code=502,
        )
    raw = base64.b64decode(encoded, validate=True)
    if aspect_ratio:
        vision.assert_image_aspect(raw, aspect_ratio, model)
    return raw
