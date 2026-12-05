from __future__ import annotations

from collections.abc import Callable, Iterator
import io
import math
from typing import Any

from ..accounts import AccountService
from ..content_filter import ContentFilter
from ..errors import ImageGenerationError
from ..runtime import BridgeRuntime, resolve_runtime
from ..services.image_store import ImageStore
from ..services.image_upstream_routing_service import (
    ImageUpstreamRoutingService,
)
from ..utils.helper import parse_image_count
from .conversation import (
    ConversationRequest,
    collect_image_outputs,
    encode_images,
    stream_image_chunks,
    stream_image_outputs_with_pool,
)


def reference_aspect_ratio(
    images: list[tuple[bytes, str, str]],
) -> str | None:
    from PIL import Image  # noqa: PLC0415 — Pillow is an optional extra

    for image_data, _, _ in images:
        if not image_data:
            continue
        try:
            with Image.open(io.BytesIO(image_data)) as image:
                width, height = image.size
        except Exception:
            continue
        if width <= 0 or height <= 0:
            continue
        divisor = math.gcd(int(width), int(height)) or 1
        return f'{int(width) // divisor}:{int(height) // divisor}'
    return None


def local_pool_image_edit(
    body: dict[str, Any],
    *,
    runtime: BridgeRuntime | None = None,
    accounts: AccountService | None = None,
    backend_factory: Callable[[str], Any] | None = None,
    image_store: ImageStore | None = None,
) -> dict[str, Any] | Iterator[dict[str, Any]]:
    images = body.get('images') or []
    encoded_images = encode_images(images)
    if not encoded_images:
        raise ImageGenerationError('image is required')
    outputs = stream_image_outputs_with_pool(
        ConversationRequest(
            prompt=str(body.get('prompt') or ''),
            model=str(body.get('model') or 'gpt-image-2'),
            n=parse_image_count(body.get('n')),
            size=body.get('size') or reference_aspect_ratio(images),
            output_size=body.get('output_size') or body.get('resolution'),
            quality=body.get('quality'),
            response_format=str(body.get('response_format') or 'b64_json'),
            base_url=str(body.get('base_url') or '') or None,
            images=encoded_images,
            message_as_error=True,
            account_email=str(body.get('account_email') or '') or None,
        ),
        accounts=accounts,
        backend_factory=backend_factory,
        image_store=image_store,
        runtime=runtime,
    )
    if body.get('stream'):
        return stream_image_chunks(outputs)
    return collect_image_outputs(outputs)


def _handle_active(
    body: dict[str, Any],
    runtime: BridgeRuntime,
) -> dict[str, Any] | Iterator[dict[str, Any]]:
    if body.get('stream'):
        return local_pool_image_edit(body, runtime=runtime)
    return ImageUpstreamRoutingService(runtime).edit(
        body,
        lambda request: local_pool_image_edit(request, runtime=runtime),
    )


def handle(
    body: dict[str, Any],
    *,
    runtime: BridgeRuntime | None = None,
    filter_requests: bool = True,
) -> dict[str, Any] | Iterator[dict[str, Any]]:
    active = resolve_runtime(runtime)
    active.config.require_external()
    if filter_requests:
        ContentFilter(active.config).check_request(
            str(body.get('prompt') or '')
        )
    return _handle_active(body, active)
