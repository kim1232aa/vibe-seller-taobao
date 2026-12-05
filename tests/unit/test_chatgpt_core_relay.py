from __future__ import annotations

import base64
import json

import pytest

from app.chatgpt_core.config import APIBackendConfig, CoreConfig
from app.chatgpt_core.errors import (
    BridgeDisabledError,
    CredentialRequiredError,
    ImageGenerationError,
)
from app.chatgpt_core.openai_api_backend import OpenAIAPIBackend
from app.chatgpt_core.protocol import (
    anthropic_v1_messages,
    openai_v1_chat_complete,
    openai_v1_response,
)
from app.chatgpt_core.relay_routing import should_use_api_backend
from app.chatgpt_core.remote_images import (
    extract_remote_image_items,
    iter_sse_data_lines,
    quality_unsupported_response,
)
from app.chatgpt_core.runtime import BridgeRuntime


class FakeResponse:
    def __init__(self, payload=None, status_code=200, text='', chunks=()):
        self.status_code = status_code
        self.payload = payload or {}
        self.text = text or json.dumps(self.payload)
        self.content = self.text.encode('utf-8')
        self.chunks = list(chunks)
        self.closed = False

    def json(self):
        return self.payload

    def iter_bytes(self):
        return iter(self.chunks)

    def close(self):
        self.closed = True


class FakeTransport:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append({'method': method, 'url': url, **kwargs})
        return self.responses.pop(0)


def enabled_config(**api_kwargs):
    values = {
        'enabled': True,
        'base_url': 'https://relay.example.com',
        'api_key': 'placeholder',
        'default_model': 'auto',
        **api_kwargs,
    }
    return CoreConfig(enabled=True, api=APIBackendConfig(**values))


def test_disabled_or_missing_credentials_fail_closed() -> None:
    backend = OpenAIAPIBackend(CoreConfig(), transport=FakeTransport([]))
    with pytest.raises(BridgeDisabledError):
        backend.chat_completion([{'role': 'user', 'content': 'hello'}])

    no_key = CoreConfig(
        enabled=True,
        api=APIBackendConfig(
            enabled=True,
            base_url='https://relay.example.com',
            api_key='',
        ),
    )
    backend = OpenAIAPIBackend(no_key, transport=FakeTransport([]))
    with pytest.raises(CredentialRequiredError):
        backend.image_generation({'prompt': 'placeholder'})
    assert backend.is_enabled() is False

    invalid = enabled_config(base_url='not-a-url')
    with pytest.raises(ValueError):
        OpenAIAPIBackend(invalid).require_ready()


def test_chat_stream_preserves_native_tool_call_chunks() -> None:
    chunks = [
        b'data: {"choices":[{"delta":{"role":"assistant"}}]}\n\n',
        (
            b'data: {"choices":[{"delta":{"tool_calls":[{"index":0,'
            b'"function":{"name":"lookup","arguments":"{\\"q\\":1}"}}]}}]}\n\n'
        ),
        b'data: [DONE]\n\n',
    ]
    transport = FakeTransport([
        FakeResponse(payload={}, chunks=chunks),
    ])
    backend = OpenAIAPIBackend(enabled_config(), transport=transport)

    events = list(backend.chat_completion_raw_stream(
        [{'role': 'user', 'content': 'hello'}],
        model='auto',
        tools=[{'type': 'function'}],
    ))

    assert len(events) == 2
    tool_calls = events[1]['choices'][0]['delta']['tool_calls']
    assert tool_calls[0]['function']['name'] == 'lookup'
    assert transport.calls[0]['json']['tools'] == [{'type': 'function'}]
    assert transport.calls[0]['json']['stream'] is True


def test_responses_and_anthropic_stream_decodes_events() -> None:
    chunks = [
        b'event: response.created\ndata: {"type":"response.created"}\n\n',
        b'event: response.output_text.delta\n',
        b'data: {"type":"response.output_text.delta","delta":"hello"}\n\n',
    ]
    transport = FakeTransport([
        FakeResponse(chunks=chunks),
        FakeResponse(chunks=[
            b'data: {"type":"content_block_delta"}\n\n',
            b'data: [DONE]\n\n',
        ]),
    ])
    backend = OpenAIAPIBackend(enabled_config(), transport=transport)

    response_events = list(backend.responses_stream_events({'input': 'hello'}))
    message_events = list(backend.messages_stream_events({
        'model': 'auto',
        'messages': [],
    }))

    assert [event['type'] for event in response_events] == [
        'response.created',
        'response.output_text.delta',
    ]
    assert message_events == [{'type': 'content_block_delta'}]
    assert transport.calls[0]['url'].endswith('/v1/responses')
    assert transport.calls[1]['headers']['x-api-key'] == 'placeholder'


def test_remote_image_extraction_accepts_relay_shapes() -> None:
    encoded = base64.b64encode(b'image-bytes').decode('ascii')
    payload = {
        'output': [{
            'type': 'image_generation_call',
            'result': encoded,
            'revised_prompt': 'placeholder',
        }],
    }
    items = extract_remote_image_items(payload)
    assert items[0]['b64_json'] == encoded
    assert items[0]['revised_prompt'] == 'placeholder'

    nested = extract_remote_image_items({
        'data': [{'image_url': {'url': 'https://cdn.example.com/a.png'}}],
    })
    assert nested[0]['url'] == 'https://cdn.example.com/a.png'
    assert extract_remote_image_items({'data': [{'text': 'no image'}]}) == []


def test_quality_unsupported_and_sse_decoding() -> None:
    assert quality_unsupported_response(
        400,
        'Unknown parameter: quality (unsupported)',
    )
    assert not quality_unsupported_response(500, 'quality unsupported')

    lines = list(iter_sse_data_lines([
        b'data: {"a":1}\n',
        b'\ndata: partial',
        b'-continued\n\ndata: [DONE]\n\n',
    ]))
    assert lines == ['{"a":1}', 'partial-continued', '[DONE]']


def test_relay_error_does_not_leak_authorization_header() -> None:
    transport = FakeTransport([
        FakeResponse(status_code=500, text='upstream exploded'),
    ])
    backend = OpenAIAPIBackend(enabled_config(), transport=transport)
    with pytest.raises(ImageGenerationError) as caught:
        backend.chat_completion([{'role': 'user', 'content': 'hello'}])
    assert 'placeholder' not in str(caught.value)
    assert 'HTTP 500' in str(caught.value)


def test_protocol_handlers_route_api_models_to_relay() -> None:
    transport = FakeTransport([
        FakeResponse(payload={'choices': [{'message': {'content': 'ok'}}]}),
        FakeResponse(payload={'id': 'resp-1', 'output': []}),
        FakeResponse(payload={'content': [], 'stop_reason': 'end_turn'}),
    ])
    runtime = BridgeRuntime.from_env()
    runtime.config = enabled_config()
    backend = OpenAIAPIBackend(runtime.config, transport=transport)
    runtime.relay_factory = lambda active: backend

    chat = openai_v1_chat_complete.handle({
        'model': 'gpt-5-codex',
        'messages': [{'role': 'user', 'content': 'hello'}],
    }, runtime=runtime)
    response = openai_v1_response.handle({
        'model': 'claude-opus',
        'input': 'hello',
    }, runtime=runtime)
    message = anthropic_v1_messages.handle({
        'model': 'claude-opus',
        'messages': [],
    }, runtime=runtime)

    assert chat['choices'][0]['message']['content'] == 'ok'
    assert response['id'] == 'resp-1'
    assert message['stop_reason'] == 'end_turn'
    assert transport.calls[0]['url'].endswith('/v1/chat/completions')
    assert transport.calls[1]['url'].endswith('/v1/responses')
    assert transport.calls[2]['url'].endswith('/v1/messages')


def test_gateway_identity_never_uses_relay() -> None:
    assert should_use_api_backend({}, 'gpt-5-codex', True) is True
    assert should_use_api_backend(
        {'id': 'gateway-client'},
        'gpt-5-codex',
        True,
    ) is False
    assert should_use_api_backend({}, 'auto', True) is False
    assert should_use_api_backend({}, 'gpt-5-codex', False) is False
