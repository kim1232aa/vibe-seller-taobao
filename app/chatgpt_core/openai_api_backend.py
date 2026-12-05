from __future__ import annotations

from collections.abc import Callable, Iterator
import json
import time
from typing import Any

from .config import APIBackendConfig, CoreConfig
from .errors import ImageGenerationError, OptionalDependencyError
from .protocol.conversation import normalize_session_model
from .protocol.images import (
    build_image_prompt,
    normalize_image_quality,
    prepare_image_bytes,
)
from .remote_images import (
    RemoteImageNormalizer,
    extract_remote_image_items,
    iter_sse_data_lines,
    quality_unsupported_response,
    require_image_data,
)
from .services.image_store import ImageStore

DEFAULT_RETRY_ATTEMPTS = 3
RETRY_STATUSES = {502, 503, 504, 520, 522, 524}
PASSTHROUGH_KEYS = (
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
IMAGE_FORWARD_KEYS = (
    'size',
    'output_size',
    'response_format',
    'style',
    'background',
    'moderation',
)
EDIT_FORWARD_KEYS = ('size', 'output_size', 'response_format', 'background')


class HttpxTransport:
    """Default relay transport. Only constructed after explicit enablement."""

    def __init__(self) -> None:
        try:
            import httpx  # noqa: PLC0415 — optional at call time only
        except ImportError as exc:
            raise OptionalDependencyError(
                'httpx',
                'OpenAI-compatible relay backend',
            ) from exc
        self._client = httpx.Client()

    def request(self, method: str, url: str, **kwargs: Any) -> Any:
        return self._client.request(method, url, **kwargs)

    def stream(self, method: str, url: str, **kwargs: Any) -> Iterator[Any]:
        with self._client.stream(method, url, **kwargs) as response:
            yield response

    def close(self) -> None:
        self._client.close()


class OpenAIAPIBackend:
    """OpenAI-compatible relay used for images and native tool calling.

    All endpoints are opt-in through ``CoreConfig.api``; no request is made
    unless both the bridge and the relay are enabled with a base URL and key.
    """

    def __init__(
        self,
        config: CoreConfig | None = None,
        *,
        transport: Any = None,
        image_store: ImageStore | None = None,
        retry_attempts: int = DEFAULT_RETRY_ATTEMPTS,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.config = config or CoreConfig()
        self.transport = transport
        self.image_store = image_store
        self.retry_attempts = max(1, int(retry_attempts))
        self.sleep = sleep

    @property
    def api(self) -> APIBackendConfig:
        return self.config.api

    def require_ready(self) -> APIBackendConfig:
        self.config.require_external()
        self.api.require_ready()
        return self.api

    def is_enabled(self) -> bool:
        return self.config.enabled and self.api.is_ready()

    def _url(self, path: str) -> str:
        base_url = self.api.normalized_base_url()
        clean_path = '/' + str(path or '').lstrip('/')
        if base_url.endswith('/v1') and clean_path.startswith('/v1/'):
            clean_path = clean_path[3:]
        return f'{base_url}{clean_path}'

    def _headers(self, *, anthropic: bool = False) -> dict[str, str]:
        self.require_ready()
        key = self.api.api_key.strip()
        if anthropic:
            return {
                'x-api-key': key,
                'anthropic-version': '2023-06-01',
                'Content-Type': 'application/json',
            }
        return {
            'Authorization': f'Bearer {key}',
            'Content-Type': 'application/json',
        }

    def _transport(self) -> Any:
        if self.transport is None:
            self.transport = HttpxTransport()
        return self.transport

    def _request(
        self,
        method: str,
        path: str,
        *,
        timeout: int | None = None,
        headers: dict[str, str] | None = None,
        **kwargs: Any,
    ) -> Any:
        self.require_ready()
        url = self._url(path)
        request_headers = headers or self._headers()
        timeout = timeout or self.api.timeout_seconds
        last_error: Exception | None = None
        for attempt in range(self.retry_attempts):
            response = None
            try:
                response = self._transport().request(
                    method,
                    url,
                    headers=request_headers,
                    timeout=timeout,
                    **kwargs,
                )
                if response.status_code not in RETRY_STATUSES:
                    return response
                last_error = ImageGenerationError(
                    self._error_message('relay', response)
                )
            except ImageGenerationError:
                raise
            except Exception as exc:
                last_error = exc
            finally:
                if (
                    response is not None
                    and response.status_code in RETRY_STATUSES
                ):
                    self._close(response)
            if attempt < self.retry_attempts - 1:
                self.sleep(0.5 * (2**attempt))
        raise ImageGenerationError(
            f'relay request failed after {self.retry_attempts} attempts: '
            f'{last_error}'
        )

    @staticmethod
    def _error_message(context: str, response: Any) -> str:
        text = str(getattr(response, 'text', '') or '')[:500]
        return f'{context} error (HTTP {response.status_code}): {text}'

    @staticmethod
    def _close(response: Any) -> None:
        close = getattr(response, 'close', None)
        if callable(close):
            close()

    def _json(self, response: Any, context: str) -> dict[str, Any]:
        if response.status_code != 200:
            message = self._error_message(context, response)
            self._close(response)
            raise ImageGenerationError(message)
        try:
            payload = response.json()
        except ValueError as exc:
            raise ImageGenerationError(
                f'{context} returned a non-JSON response'
            ) from exc
        return payload if isinstance(payload, dict) else {}

    def _image_normalizer(self) -> RemoteImageNormalizer:
        store = self.image_store
        if store is None:
            raise ImageGenerationError(
                'an ImageStore is required to persist relay images',
                status_code=503,
                code='image_store_unavailable',
            )
        return RemoteImageNormalizer(
            base_url=self.api.normalized_base_url(),
            prepare_bytes=prepare_image_bytes,
            save_bytes=lambda data: store.save(data),
            download=self._download_image,
        )

    def _download_image(self, url: str) -> bytes | None:
        self.require_ready()
        try:
            response = self._transport().request('GET', url, timeout=120)
        except Exception:
            return None
        if response.status_code != 200:
            self._close(response)
            return None
        return bytes(getattr(response, 'content', b'') or b'')

    def _normalize_image_response(
        self,
        result: dict[str, Any],
        body: dict[str, Any],
    ) -> dict[str, Any]:
        if self.image_store is None:
            # No persistence configured: extract the image items but keep the
            # upstream bytes/URLs as returned instead of requiring a store.
            items = extract_remote_image_items(result)
            return {**result, 'data': items} if items else result
        return self._image_normalizer().normalize_response(result, body)

    def list_models(self) -> list[dict[str, Any]]:
        if not self.is_enabled():
            return []
        try:
            response = self._request('GET', '/v1/models', timeout=15)
            payload = self._json(response, 'relay models')
        except Exception:
            return []
        models = payload.get('data')
        if not isinstance(models, list):
            return []
        return [
            {'id': str(item.get('id') or ''), 'name': str(item.get('id') or '')}
            for item in models
            if isinstance(item, dict) and item.get('id')
        ]

    def chat_completion(
        self,
        messages: list[dict[str, Any]],
        model: str = '',
        stream: bool = False,
        **kwargs: Any,
    ) -> dict[str, Any] | Iterator[str]:
        self.require_ready()
        payload = self._chat_payload(messages, model, stream, kwargs)
        if stream:
            return self._stream_chat_text(payload)
        response = self._request('POST', '/v1/chat/completions', json=payload)
        return self._json(response, 'relay chat completion')

    def _chat_payload(
        self,
        messages: list[dict[str, Any]],
        model: str,
        stream: bool,
        kwargs: dict[str, Any],
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            'model': normalize_session_model(
                model or self.api.default_model or 'auto'
            ),
            'messages': messages,
            'stream': stream,
        }
        for key in PASSTHROUGH_KEYS:
            value = kwargs.get(key)
            if value is not None:
                payload[key] = value
        return payload

    def chat_completion_raw_stream(
        self,
        messages: list[dict[str, Any]],
        model: str = '',
        **kwargs: Any,
    ) -> Iterator[dict[str, Any]]:
        """Yield upstream chunks verbatim so native tool calls survive."""
        self.require_ready()
        payload = self._chat_payload(messages, model, True, kwargs)
        for event in self._stream_events('/v1/chat/completions', payload):
            if event == '[DONE]':
                return
            try:
                chunk = json.loads(event)
            except json.JSONDecodeError:
                continue
            if isinstance(chunk, dict):
                yield chunk

    def _stream_chat_text(self, payload: dict[str, Any]) -> Iterator[str]:
        for chunk in self.chat_completion_raw_stream(
            payload['messages'],
            payload['model'],
            **{
                key: value
                for key, value in payload.items()
                if key not in {'messages', 'model', 'stream'}
            },
        ):
            choices = chunk.get('choices') or []
            if not choices:
                continue
            delta = choices[0].get('delta') or {}
            content = delta.get('content')
            if content:
                yield str(content)

    def _stream_events(
        self,
        path: str,
        payload: dict[str, Any],
        *,
        anthropic: bool = False,
    ) -> Iterator[str]:
        self.require_ready()
        headers = self._headers(anthropic=anthropic)
        stream = getattr(self._transport(), 'stream', None)
        if callable(stream):
            responses = stream(
                'POST',
                self._url(path),
                headers=headers,
                json=payload,
                timeout=self.api.timeout_seconds,
            )
            for response in responses:
                if response.status_code != 200:
                    message = self._error_message('relay stream', response)
                    self._close(response)
                    raise ImageGenerationError(message)
                try:
                    yield from iter_sse_data_lines(response.iter_bytes())
                finally:
                    self._close(response)
            return
        response = self._request(
            'POST',
            path,
            headers=headers,
            json=payload,
            stream=True,
        )
        if response.status_code != 200:
            message = self._error_message('relay stream', response)
            self._close(response)
            raise ImageGenerationError(message)
        try:
            iterator = getattr(response, 'iter_bytes', None)
            if callable(iterator):
                chunks = iterator()
            else:
                lines = getattr(response, 'iter_lines', None)
                chunks = lines() if callable(lines) else iter(())
            yield from iter_sse_data_lines(chunks)
        finally:
            self._close(response)

    def _response_payload(self, body: dict[str, Any]) -> dict[str, Any]:
        payload = dict(body)
        if not payload.get('model'):
            payload['model'] = self.api.default_model or 'auto'
        payload['model'] = normalize_session_model(str(payload['model']))
        return payload

    def responses_create(self, body: dict[str, Any]) -> dict[str, Any]:
        payload = self._response_payload(body)
        payload['stream'] = False
        response = self._request('POST', '/v1/responses', json=payload)
        return self._json(response, 'relay responses')

    def responses_stream_events(
        self,
        body: dict[str, Any],
    ) -> Iterator[dict[str, Any]]:
        payload = self._response_payload(body)
        payload['stream'] = True
        yield from self._decoded_events('/v1/responses', payload)

    def _decoded_events(
        self,
        path: str,
        payload: dict[str, Any],
        *,
        anthropic: bool = False,
    ) -> Iterator[dict[str, Any]]:
        for event in self._stream_events(path, payload, anthropic=anthropic):
            if event == '[DONE]':
                continue
            try:
                decoded = json.loads(event)
            except json.JSONDecodeError:
                continue
            if isinstance(decoded, dict):
                yield decoded

    def messages_create(self, body: dict[str, Any]) -> dict[str, Any]:
        payload = dict(body)
        if not payload.get('model'):
            payload['model'] = self.api.default_model or 'auto'
        payload['stream'] = False
        response = self._request(
            'POST',
            '/v1/messages',
            json=payload,
            headers=self._headers(anthropic=True),
        )
        return self._json(response, 'relay anthropic messages')

    def messages_stream_events(
        self,
        body: dict[str, Any],
    ) -> Iterator[dict[str, Any]]:
        payload = dict(body)
        if not payload.get('model'):
            payload['model'] = self.api.default_model or 'auto'
        payload['stream'] = True
        yield from self._decoded_events(
            '/v1/messages',
            payload,
            anthropic=True,
        )

    def _image_payload(self, body: dict[str, Any]) -> dict[str, Any]:
        model = str(body.get('model') or 'gpt-image-2')
        payload: dict[str, Any] = {
            'model': model,
            'prompt': build_image_prompt(
                str(body.get('prompt') or ''),
                body.get('size'),
                False,
                body.get('quality'),
                model,
            ),
            'n': max(1, int(body.get('n') or 1)),
            'quality': normalize_image_quality(body.get('quality')),
        }
        for key in IMAGE_FORWARD_KEYS:
            if body.get(key) is not None:
                payload[key] = body[key]
        if body.get('resolution') is not None and not payload.get('output_size'):
            payload['output_size'] = body['resolution']
        return payload

    def image_generation(self, body: dict[str, Any]) -> dict[str, Any]:
        payload = self._image_payload(body)
        response = self._request(
            'POST',
            '/v1/images/generations',
            json=payload,
        )
        if response.status_code != 200 and quality_unsupported_response(
            response.status_code,
            str(getattr(response, 'text', '') or ''),
        ):
            self._close(response)
            fallback = dict(payload)
            fallback.pop('quality', None)
            response = self._request(
                'POST',
                '/v1/images/generations',
                json=fallback,
            )
        result = self._json(response, 'relay image generation')
        return self._normalize_image_response(result, body)

    def _edit_data(self, body: dict[str, Any]) -> dict[str, str]:
        model = str(body.get('model') or 'gpt-image-2')
        data: dict[str, str] = {
            'model': model,
            'prompt': build_image_prompt(
                str(body.get('prompt') or ''),
                body.get('size'),
                True,
                body.get('quality'),
                model,
            ),
            'n': str(max(1, int(body.get('n') or 1))),
            'quality': normalize_image_quality(body.get('quality')),
        }
        for key in EDIT_FORWARD_KEYS:
            if body.get(key) is not None:
                data[key] = str(body[key])
        if body.get('resolution') is not None and not data.get('output_size'):
            data['output_size'] = str(body['resolution'])
        return data

    @staticmethod
    def _edit_files(
        images: list[Any],
    ) -> list[tuple[str, tuple[Any, ...]]]:
        files = []
        for data, filename, content_type in images:
            files.append((
                'image',
                (
                    filename or 'image.png',
                    bytes(data),
                    content_type or 'image/png',
                ),
            ))
        return files

    def image_edit(self, body: dict[str, Any]) -> dict[str, Any]:
        data = self._edit_data(body)
        images = list(body.get('images') or [])
        if not images:
            raise ImageGenerationError(
                'image is required',
                status_code=400,
                error_type='invalid_request_error',
                code='image_required',
            )
        headers = self._headers()
        headers.pop('Content-Type', None)
        response = self._request(
            'POST',
            '/v1/images/edits',
            headers=headers,
            data=data,
            files=self._edit_files(images),
        )
        if response.status_code != 200 and quality_unsupported_response(
            response.status_code,
            str(getattr(response, 'text', '') or ''),
        ):
            self._close(response)
            fallback = dict(data)
            fallback.pop('quality', None)
            response = self._request(
                'POST',
                '/v1/images/edits',
                headers=headers,
                data=fallback,
                files=self._edit_files(images),
            )
        result = self._json(response, 'relay image edit')
        return self._normalize_image_response(result, body)

    def responses_image_generation(
        self,
        body: dict[str, Any],
    ) -> dict[str, Any]:
        """Generate through the Responses ``image_generation`` tool."""
        payload = {
            'model': normalize_session_model(
                str(
                    self.api.default_model
                    or body.get('model')
                    or 'auto'
                )
            ),
            'input': build_image_prompt(
                str(body.get('prompt') or ''),
                body.get('size'),
                False,
                body.get('quality'),
                body.get('model') or 'gpt-image-2',
            ),
            'tools': [{'type': 'image_generation'}],
            'tool_choice': {'type': 'image_generation'},
            'stream': False,
        }
        response = self._request('POST', '/v1/responses', json=payload)
        result = self._json(response, 'relay responses image generation')
        normalized = self._normalize_image_response(result, body)
        data = require_image_data(normalized)
        return {
            'created': normalized.get('created') or int(time.time()),
            'data': data,
        }

    def simple_completion(
        self,
        prompt: str,
        model: str = '',
        system: str = '',
    ) -> str:
        messages = []
        if system:
            messages.append({'role': 'system', 'content': system})
        messages.append({'role': 'user', 'content': prompt})
        result = self.chat_completion(messages, model=model)
        if not isinstance(result, dict):
            return ''
        choices = result.get('choices') or []
        if not choices:
            return ''
        return str((choices[0].get('message') or {}).get('content') or '')

    def close(self) -> None:
        close = getattr(self.transport, 'close', None)
        if callable(close):
            close()

    def __enter__(self) -> OpenAIAPIBackend:
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        self.close()


def is_api_backend_enabled(runtime: Any) -> bool:
    return OpenAIAPIBackend(runtime.config).is_enabled()


def list_api_models(runtime: Any) -> list[dict[str, Any]]:
    if not is_api_backend_enabled(runtime):
        return []
    return OpenAIAPIBackend(runtime.config).list_models()
