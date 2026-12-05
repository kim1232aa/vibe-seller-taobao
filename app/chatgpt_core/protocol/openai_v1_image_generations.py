from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from ..content_filter import ContentFilter
from ..runtime import BridgeRuntime, resolve_runtime
from ..services.image_upstream_routing_service import (
    ImageUpstreamRoutingService,
)
from ..utils.helper import parse_image_count
from .conversation import (
    ConversationRequest,
    collect_image_outputs,
    stream_image_chunks,
    stream_image_outputs_with_pool,
)


def _local_pool_image_generation(
    body: dict[str, Any],
    *,
    runtime: BridgeRuntime,
) -> dict[str, Any] | Iterator[dict[str, Any]]:
    outputs = stream_image_outputs_with_pool(
        ConversationRequest(
            prompt=str(body.get('prompt') or ''),
            model=str(body.get('model') or 'gpt-image-2'),
            n=parse_image_count(body.get('n')),
            size=body.get('size'),
            output_size=body.get('output_size') or body.get('resolution'),
            quality=body.get('quality'),
            response_format=str(body.get('response_format') or 'b64_json'),
            base_url=str(body.get('base_url') or '') or None,
            message_as_error=True,
            account_email=str(body.get('account_email') or '') or None,
        ),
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
        return _local_pool_image_generation(body, runtime=runtime)
    return ImageUpstreamRoutingService(runtime).generate(
        body,
        lambda request: _local_pool_image_generation(
            request,
            runtime=runtime,
        ),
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
