from __future__ import annotations

import base64
import json

import pytest

from app.chatgpt_core.config import CoreConfig
from app.chatgpt_core.errors import (
    BridgeDisabledError,
    CredentialRequiredError,
)
from app.chatgpt_core.openai_backend_api import OpenAIBackendAPI
from app.chatgpt_core.protocol import (
    anthropic_v1_messages,
    openai_v1_chat_complete,
    openai_v1_image_generations,
    openai_v1_response,
)
from app.chatgpt_core.protocol.conversation import normalize_messages


def test_openai_xml_tools_map_to_completion_response() -> None:
    text = (
        'I will check. '
        '<tool_calls><tool_call><tool_name>weather</tool_name>'
        '<parameters>{"city":"Paris","days":2}</parameters>'
        '</tool_call></tool_calls>'
    )
    calls = openai_v1_chat_complete._tool_calls_from_text(text)
    response = openai_v1_chat_complete.completion_response(
        'auto',
        openai_v1_chat_complete._strip_tool_markup(text),
        created=123,
        tool_calls=calls,
    )

    choice = response['choices'][0]
    assert choice['finish_reason'] == 'tool_calls'
    assert choice['message']['content'] == 'I will check.'
    function = choice['message']['tool_calls'][0]['function']
    assert function['name'] == 'weather'
    assert json.loads(function['arguments']) == {
        'city': 'Paris',
        'days': 2,
    }
    assert response['created'] == 123


def test_tool_choice_forced_and_parallel_filters() -> None:
    text = (
        '<tool_call><tool_name>first</tool_name><parameters>{}</parameters>'
        '</tool_call><tool_call><tool_name>second</tool_name>'
        '<parameters>{"x":1}</parameters></tool_call>'
    )
    calls = openai_v1_chat_complete._tool_calls_from_text(text)
    choice = {
        'mode': 'forced',
        'forced_name': 'second',
        'parallel': False,
    }

    filtered = openai_v1_chat_complete._apply_choice_filter(calls, choice)
    assert len(filtered) == 1
    assert filtered[0]['function']['name'] == 'second'


def test_anthropic_tool_blocks_and_stream_events() -> None:
    text = (
        'Before '
        '<tool_calls><tool_call><tool_name>lookup</tool_name>'
        '<parameters><city><![CDATA[Paris]]></city></parameters>'
        '</tool_call></tool_calls>'
    )
    content, stop_reason = anthropic_v1_messages.content_blocks(
        text,
        tools=[{'name': 'lookup'}],
    )
    assert stop_reason == 'tool_use'
    assert content[0] == {'type': 'text', 'text': 'Before'}
    assert content[1]['type'] == 'tool_use'
    assert content[1]['name'] == 'lookup'
    assert content[1]['input'] == {'city': 'Paris'}

    chunks = [
        {'choices': [{'delta': {'content': text}}]},
        {'choices': [{'delta': {}, 'finish_reason': 'stop'}]},
    ]
    events = list(anthropic_v1_messages.stream_events(
        chunks,
        'auto',
        input_tokens=7,
        output_tokens=lambda value: len(value),
        tools=[{'name': 'lookup'}],
    ))
    assert events[0]['type'] == 'message_start'
    assert events[0]['message']['usage']['input_tokens'] == 7
    tool_start = next(
        event for event in events
        if event['type'] == 'content_block_start'
        and event['content_block']['type'] == 'tool_use'
    )
    assert tool_start['content_block']['name'] == 'lookup'
    message_delta = next(
        event for event in events if event['type'] == 'message_delta'
    )
    assert message_delta['delta']['stop_reason'] == 'tool_use'


def test_response_history_and_image_mapping() -> None:
    image_bytes = b'image-placeholder'
    encoded = base64.b64encode(image_bytes).decode('ascii')
    input_items = [
        {
            'type': 'function_call',
            'name': 'lookup',
            'arguments': {'q': 'value'},
            'call_id': 'call-1',
        },
        {
            'type': 'function_call_output',
            'call_id': 'call-1',
            'output': {'answer': 42},
        },
        {
            'role': 'user',
            'content': [
                {'type': 'input_text', 'text': 'Edit this'},
                {
                    'type': 'input_image',
                    'image_url': f'data:image/png;base64,{encoded}',
                },
            ],
        },
    ]

    messages = openai_v1_response.messages_from_input(input_items, 'Follow rules')
    assert messages[0] == {'role': 'system', 'content': 'Follow rules'}
    assert '<tool_name>lookup</tool_name>' in messages[1]['content']
    assert 'Tool result call-1' in messages[2]['content']
    assert messages[3]['role'] == 'user'
    assert openai_v1_response.extract_response_image(input_items) == (
        image_bytes,
        'image/png',
    )

    items = openai_v1_response.image_output_items(
        'prompt',
        [{'b64_json': encoded}],
        item_id='image-1',
    )
    assert items == [{
        'id': 'image-1',
        'type': 'image_generation_call',
        'status': 'completed',
        'result': encoded,
        'revised_prompt': 'prompt',
    }]


def test_message_normalization_preserves_image_bytes() -> None:
    encoded = base64.b64encode(b'raw-image').decode('ascii')
    messages = normalize_messages([
        {
            'role': 'user',
            'content': [
                {'type': 'text', 'text': 'reference'},
                {
                    'type': 'image_url',
                    'image_url': {
                        'url': f'data:image/webp;base64,{encoded}',
                    },
                },
            ],
        },
    ])

    content = messages[0]['content']
    assert content[0] == {'type': 'text', 'text': 'reference'}
    assert content[1]['type'] == 'image'
    assert content[1]['data'] == b'raw-image'
    assert content[1]['mime'] == 'image/webp'


@pytest.mark.parametrize('body', [
    {'messages': [{'role': 'user', 'content': 'hello'}]},
    {'input': 'hello'},
    {'messages': [{'role': 'user', 'content': 'hello'}], 'stream': True},
])
def test_protocol_entrypoints_fail_closed_by_default(body: dict) -> None:
    handlers = [
        openai_v1_chat_complete.handle,
        openai_v1_response.handle,
        anthropic_v1_messages.handle,
        openai_v1_image_generations.handle,
    ]
    for handler in handlers:
        with pytest.raises(BridgeDisabledError):
            handler(body)


def test_web_backend_requires_explicit_enablement_and_credential() -> None:
    with pytest.raises(BridgeDisabledError):
        OpenAIBackendAPI()

    with pytest.raises(CredentialRequiredError):
        OpenAIBackendAPI(config=CoreConfig(enabled=True))
