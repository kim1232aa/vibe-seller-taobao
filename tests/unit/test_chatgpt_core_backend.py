from __future__ import annotations

import base64
import json

from app.chatgpt_core.config import APIBackendConfig, CoreConfig
from app.chatgpt_core.openai_api_backend import OpenAIAPIBackend
from app.chatgpt_core.openai_backend_api import OpenAIBackendAPI


class FakeResponse:
    def __init__(
        self,
        status_code: int = 200,
        payload: dict | None = None,
        text: str = '',
        content: bytes = b'',
    ) -> None:
        self.status_code = status_code
        self.payload = payload or {}
        self.text = text or json.dumps(self.payload)
        self.content = content
        self.closed = False

    def json(self) -> dict:
        return self.payload

    def close(self) -> None:
        self.closed = True


class FakeSession:
    def __init__(self) -> None:
        self.headers = {}
        self.closed = False

    def close(self) -> None:
        self.closed = True


class FakeTransport:
    def __init__(self, responses: list[FakeResponse]) -> None:
        self.responses = list(responses)
        self.calls: list[dict] = []

    def request(self, method: str, url: str, **kwargs) -> FakeResponse:
        self.calls.append({'method': method, 'url': url, **kwargs})
        return self.responses.pop(0)


def test_web_conversation_payload_preserves_protocol_shape() -> None:
    backend = OpenAIBackendAPI(
        'credential-a',
        config=CoreConfig(enabled=True),
        session=FakeSession(),
    )
    payload = backend._conversation_payload(
        [{'role': 'user', 'content': 'hello'}],
        'auto',
        'Asia/Shanghai',
    )

    assert payload['action'] == 'next'
    assert payload['model'] == 'auto'
    assert payload['force_use_sse'] is True
    assert payload['messages'][0]['author'] == {'role': 'user'}
    assert payload['messages'][0]['content'] == {
        'content_type': 'text',
        'parts': ['hello'],
    }
    backend.close()
    assert backend.session.closed is True


def api_backend(
    transport: FakeTransport,
) -> OpenAIAPIBackend:
    config = CoreConfig(
        enabled=True,
        api=APIBackendConfig(
            enabled=True,
            base_url='https://api.example.com',
            api_key='placeholder',
            default_model='auto',
        ),
    )
    return OpenAIAPIBackend(config, transport=transport)


def test_openai_compatible_image_generation_and_edit_payloads() -> None:
    image_b64 = base64.b64encode(b'image-bytes').decode('ascii')
    transport = FakeTransport([
        FakeResponse(payload={
            'created': 10,
            'data': [{'b64_json': image_b64}],
        }),
        FakeResponse(payload={
            'created': 11,
            'data': [{'b64_json': image_b64}],
        }),
    ])
    backend = api_backend(transport)

    generated = backend.image_generation({
        'model': 'gpt-image-2',
        'prompt': 'A geometric placeholder',
        'response_format': 'b64_json',
        'quality': 'high',
    })
    edited = backend.image_edit({
        'model': 'gpt-image-2',
        'prompt': 'Keep the composition',
        'images': [(b'image-bytes', 'input.png', 'image/png')],
        'response_format': 'b64_json',
    })

    assert generated['data'][0]['b64_json'] == image_b64
    assert edited['data'][0]['b64_json'] == image_b64
    generation_call, edit_call = transport.calls
    assert generation_call['url'] == (
        'https://api.example.com/v1/images/generations'
    )
    assert generation_call['headers']['Authorization'] == 'Bearer placeholder'
    assert generation_call['json']['quality'] == 'high'
    assert edit_call['url'] == 'https://api.example.com/v1/images/edits'
    assert edit_call['data']['prompt'].startswith('调用gpt-image-2模型生成')
    assert edit_call['files'][0][0] == 'image'


def test_image_generation_retries_without_unsupported_quality() -> None:
    image_b64 = base64.b64encode(b'image-bytes').decode('ascii')
    transport = FakeTransport([
        FakeResponse(status_code=400, text='quality unsupported'),
        FakeResponse(payload={'data': [{'b64_json': image_b64}]}),
    ])
    backend = api_backend(transport)

    result = backend.image_generation({
        'prompt': 'A geometric placeholder',
        'quality': 'high',
    })

    assert result['data'][0]['b64_json'] == image_b64
    assert len(transport.calls) == 2
    assert 'quality' not in transport.calls[1]['json']


def test_openai_compatible_chat_response_and_anthropic_headers() -> None:
    transport = FakeTransport([
        FakeResponse(payload={
            'choices': [{'message': {'content': 'answer'}}],
        }),
        FakeResponse(payload={'content': [], 'stop_reason': 'end_turn'}),
    ])
    backend = api_backend(transport)

    chat = backend.chat_completion(
        [{'role': 'user', 'content': 'hello'}],
        model='auto',
        temperature=0,
    )
    message = backend.messages_create({
        'model': 'auto',
        'messages': [{'role': 'user', 'content': 'hello'}],
    })

    assert chat['choices'][0]['message']['content'] == 'answer'
    assert message['stop_reason'] == 'end_turn'
    assert transport.calls[0]['json']['temperature'] == 0
    assert transport.calls[1]['headers']['x-api-key'] == 'placeholder'
    assert transport.calls[1]['headers']['anthropic-version'] == '2023-06-01'
