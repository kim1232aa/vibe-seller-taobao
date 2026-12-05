from __future__ import annotations

from typing import Any

from .openai_api_backend import OpenAIAPIBackend
from .runtime import BridgeRuntime

API_MODEL_PREFIXES = (
    'claude',
    'gemini',
    'deepseek',
    'gpt-5',
    'gpt-4',
    'o1',
    'o3',
    'o4',
)
CHAT_FORWARD_KEYS = (
    'temperature',
    'top_p',
    'n',
    'max_tokens',
    'max_completion_tokens',
    'presence_penalty',
    'frequency_penalty',
    'stop',
    'logit_bias',
    'user',
    'seed',
    'response_format',
    'tools',
    'tool_choice',
    'parallel_tool_calls',
    'logprobs',
    'top_logprobs',
    'reasoning_effort',
    'stream_options',
    'modalities',
    'audio',
    'prediction',
    'store',
    'metadata',
    'service_tier',
)


def is_api_compatible_model(model: str) -> bool:
    """Models whose relay channel carries native tool calls."""
    normalized = str(model or '').strip()
    return normalized.startswith(API_MODEL_PREFIXES) or normalized == (
        'gpt-5-codex'
    )


def is_gateway_client_identity(identity: dict[str, object]) -> bool:
    return str(identity.get('id') or '').strip().startswith('gateway-')


def should_use_api_backend(
    identity: dict[str, object],
    model: str,
    backend_enabled: bool,
) -> bool:
    """Only non-gateway callers may use the configured relay."""
    return (
        bool(backend_enabled)
        and is_api_compatible_model(model)
        and not is_gateway_client_identity(identity)
    )


def relay_backend(runtime: BridgeRuntime) -> OpenAIAPIBackend:
    if runtime.relay_factory is not None:
        return runtime.relay_factory(runtime)
    return OpenAIAPIBackend(runtime.config)


def relay_ready(runtime: BridgeRuntime) -> bool:
    return relay_backend(runtime).is_enabled()


def relay_chat_completion(
    body: dict[str, Any],
    runtime: BridgeRuntime,
) -> Any:
    """Passthrough chat completion, preserving native tool call fields."""
    backend = relay_backend(runtime)
    messages = body.get('messages') or []
    model = str(body.get('model') or 'auto')
    forward = {
        key: body[key] for key in CHAT_FORWARD_KEYS if body.get(key) is not None
    }
    if body.get('stream'):
        return backend.chat_completion_raw_stream(
            messages,
            model=model,
            **forward,
        )
    return backend.chat_completion(
        messages,
        model=model,
        stream=False,
        **forward,
    )


def relay_response(
    body: dict[str, Any],
    runtime: BridgeRuntime,
) -> Any:
    backend = relay_backend(runtime)
    if body.get('stream'):
        return backend.responses_stream_events(body)
    return backend.responses_create(body)


def relay_message(
    body: dict[str, Any],
    runtime: BridgeRuntime,
) -> Any:
    backend = relay_backend(runtime)
    if body.get('stream'):
        return backend.messages_stream_events(body)
    return backend.messages_create(body)
