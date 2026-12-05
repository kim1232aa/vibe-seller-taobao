from __future__ import annotations

import json

from app.chatgpt_core.accounts import AccountService
from app.chatgpt_core.config import CoreConfig
from app.chatgpt_core.protocol import (
    anthropic_v1_messages,
    openai_v1_chat_complete,
    openai_v1_response,
)
from app.chatgpt_core.protocol.conversation_state import (
    iter_conversation_payloads,
)
from app.chatgpt_core.runtime import BridgeRuntime
from app.chatgpt_core.storage.memory import MemoryStorageBackend


class FakeTextBackend:
    """Fake Web transport emitting real conversation SSE payload shapes."""

    def __init__(self, access_token='', script=None):
        self.access_token = access_token
        self.script = list(script or [])
        self.closed = False
        self.last_conversation_id = ''
        self.last_parent_message_id = ''
        self.requests = []

    def stream_conversation(self, **kwargs):
        self.requests.append(kwargs)
        if self.script:
            yield from self.script
            return
        messages = kwargs.get('messages') or []
        last_text = ''
        for message in reversed(messages):
            content = message.get('content')
            if isinstance(content, str):
                last_text = content
                break
        text = f'answer: {last_text}'
        yield json.dumps({
            'conversation_id': 'conversation-1',
            'v': {
                'message': {
                    'id': 'message-1',
                    'author': {'role': 'assistant'},
                    'content': {'content_type': 'text', 'parts': [text]},
                },
            },
        })
        yield '[DONE]'

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.close()


def make_runtime(script=None):
    config = CoreConfig(enabled=True)
    accounts = AccountService(MemoryStorageBackend(), config=config)
    accounts.add_account_items([
        {'access_token': 'credential-a', 'quota': 3},
        {'access_token': 'credential-b', 'quota': 3},
    ])
    runtime = BridgeRuntime(config, accounts)
    runtime.backend_factory = lambda token: FakeTextBackend(token, script)
    return runtime


def test_chat_completion_end_to_end_with_fake_transport() -> None:
    runtime = make_runtime()
    result = openai_v1_chat_complete.handle({
        'model': 'auto',
        'messages': [{'role': 'user', 'content': 'hello'}],
    }, runtime=runtime)

    choice = result['choices'][0]
    assert choice['message']['content'] == 'answer: hello'
    assert choice['finish_reason'] == 'stop'
    assert result['usage']['total_tokens'] > 0

    streamed = list(openai_v1_chat_complete.handle({
        'model': 'auto',
        'stream': True,
        'messages': [{'role': 'user', 'content': 'hello'}],
    }, runtime=runtime))
    assert streamed[0]['object'] == 'chat.completion.chunk'
    assert streamed[0]['choices'][0]['delta']['role'] == 'assistant'
    assert streamed[-1]['choices'][0]['finish_reason'] == 'stop'


def test_responses_protocol_maps_text_and_tool_history() -> None:
    runtime = make_runtime()
    events = list(openai_v1_response.handle({
        'model': 'auto',
        'stream': True,
        'instructions': 'Follow rules',
        'input': [
            {'role': 'user', 'content': [{'type': 'input_text', 'text': 'hi'}]},
        ],
    }, runtime=runtime))

    assert events[0]['type'] == 'response.created'
    completed = events[-1]
    assert completed['type'] == 'response.completed'
    output = completed['response']['output'][0]
    assert output['type'] == 'message'
    assert output['content'][0]['text'] == 'answer: hi'

    collected = openai_v1_response.handle({
        'model': 'auto',
        'input': 'hello',
    }, runtime=runtime)
    assert collected['status'] == 'completed'


def test_anthropic_protocol_maps_text_and_stream_events() -> None:
    runtime = make_runtime()
    response = anthropic_v1_messages.handle({
        'model': 'auto',
        'system': 'You are helpful',
        'messages': [{'role': 'user', 'content': 'hello'}],
    }, runtime=runtime)

    assert response['type'] == 'message'
    assert response['stop_reason'] == 'end_turn'
    assert response['content'][0]['text'] == 'answer: hello'

    events = list(anthropic_v1_messages.handle({
        'model': 'auto',
        'stream': True,
        'messages': [{'role': 'user', 'content': 'hello'}],
    }, runtime=runtime))
    types = [event['type'] for event in events]
    assert types[0] == 'message_start'
    assert 'content_block_delta' in types
    assert types[-1] == 'message_stop'


def test_tool_call_round_trip_from_upstream_text() -> None:
    tool_text = (
        '<tool_calls><tool_call><tool_name>weather</tool_name>'
        '<parameters>{"city":"Paris"}</parameters>'
        '</tool_call></tool_calls>'
    )
    script = [
        json.dumps({
            'conversation_id': 'conversation-1',
            'v': {
                'message': {
                    'id': 'message-1',
                    'author': {'role': 'assistant'},
                    'content': {
                        'content_type': 'text',
                        'parts': [tool_text],
                    },
                },
            },
        }),
        '[DONE]',
    ]
    runtime = make_runtime(script)
    result = openai_v1_chat_complete.handle({
        'model': 'auto',
        'messages': [{'role': 'user', 'content': 'weather?'}],
        'tools': [{
            'type': 'function',
            'function': {'name': 'weather', 'parameters': {}},
        }],
    }, runtime=runtime)

    choice = result['choices'][0]
    assert choice['finish_reason'] == 'tool_calls'
    function = choice['message']['tool_calls'][0]['function']
    assert function['name'] == 'weather'
    assert json.loads(function['arguments']) == {'city': 'Paris'}


def test_history_echo_is_not_double_emitted() -> None:
    payloads = [
        json.dumps({
            'v': {
                'message': {
                    'id': 'm-1',
                    'author': {'role': 'assistant'},
                    'content': {'content_type': 'text', 'parts': ['previous']},
                },
            },
        }),
        json.dumps({
            'v': {
                'message': {
                    'id': 'm-2',
                    'author': {'role': 'assistant'},
                    'content': {'content_type': 'text', 'parts': ['fresh']},
                },
            },
        }),
        '[DONE]',
    ]
    events = list(iter_conversation_payloads(
        iter(payloads),
        'previous',
        ['previous'],
    ))
    deltas = [
        event['delta'] for event in events
        if event['type'] == 'conversation.delta'
    ]
    assert deltas == ['fresh']
    assert events[-1]['type'] == 'conversation.done'
