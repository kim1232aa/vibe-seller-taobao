from __future__ import annotations

import base64
import json

import pytest

from app.chatgpt_core import backend_image_mixin as image_mixin
from app.chatgpt_core.backend_image_mixin import ImageBackendMixin
from app.chatgpt_core.config import CoreConfig
from app.chatgpt_core.errors import ImagePollTimeoutError, RetrySentinelError
from app.chatgpt_core.openai_backend_api import OpenAIBackendAPI


class FakeSession:
    def __init__(self):
        self.headers = {}
        self.closed = False

    def close(self):
        self.closed = True


class FakeClock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(round(seconds, 3))
        self.now += max(0.0, seconds)


def conversation_with_image(file_id='image-result'):
    return {
        'current_node': 'message-1',
        'mapping': {
            'message-1': {
                'message': {
                    'id': 'message-1',
                    'create_time': 1,
                    'author': {'role': 'tool'},
                    'metadata': {'async_task_type': 'image_gen'},
                    'content': {
                        'content_type': 'multimodal_text',
                        'parts': [{
                            'content_type': 'image_asset_pointer',
                            'asset_pointer': f'file-service://{file_id}',
                        }],
                    },
                },
            },
        },
    }


class PollBackend(ImageBackendMixin):
    def __init__(self, responses, clock=None, config=None):
        self.config = config or CoreConfig(
            image_poll_interval_seconds=1.0,
            image_poll_initial_wait_seconds=0.0,
        )
        self.responses = list(responses)
        self.calls = 0
        self._fake_clock = clock or FakeClock()
        self.clock = self._fake_clock.time
        self.sleep = self._fake_clock.sleep

    def _get_conversation(self, conversation_id):
        self.calls += 1
        if not self.responses:
            return {'mapping': {}}
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def test_poll_retries_transient_status_then_collects_file_ids() -> None:
    backend = PollBackend([
        RuntimeError('conversation failed: status=503, body={}'),
        RuntimeError('conversation failed: status=429, body={}'),
        conversation_with_image(),
        conversation_with_image(),
    ])

    file_ids, sediment_ids = backend._poll_image_results('conversation-1', 60)

    assert file_ids == ['image-result']
    assert sediment_ids == []
    assert backend.calls == 4
    assert backend._fake_clock.sleeps


def test_poll_raises_timeout_when_no_image_arrives() -> None:
    backend = PollBackend([
        {'mapping': {}},
        {'mapping': {}},
    ])
    with pytest.raises(ImagePollTimeoutError):
        backend._poll_image_results('conversation-1', 5)
    assert backend.calls >= 2


def test_poll_stop_checker_interrupts_waiting() -> None:
    backend = PollBackend([{'mapping': {}}])
    with pytest.raises(InterruptedError):
        backend._poll_image_results(
            'conversation-1',
            5,
            stop_checker=lambda: True,
        )


def test_sentinel_failure_retries_once_then_raises(monkeypatch) -> None:
    backend = OpenAIBackendAPI(
        'credential-a',
        config=CoreConfig(enabled=True, image_sentinel_max_retries=1),
        session=FakeSession(),
    )
    backend._upload_image = lambda *args: None
    backend._bootstrap = lambda: None
    backend._get_chat_requirements = lambda: None
    backend._prepare_image_conversation = lambda *args: 'conduit'
    backend._start_image_generation = lambda *args: None
    calls = {'count': 0}

    def stream(response):
        calls['count'] += 1
        yield 'retry sentinel failure'

    monkeypatch.setattr(image_mixin, 'iter_sse_payloads', stream)
    with pytest.raises(RetrySentinelError):
        list(backend._stream_picture_conversation(
            'placeholder',
            'gpt-image-2',
            [],
        ))
    assert calls['count'] == 2


def test_sentinel_success_after_one_retry_yields_payloads(monkeypatch) -> None:
    backend = OpenAIBackendAPI(
        'credential-a',
        config=CoreConfig(enabled=True, image_sentinel_max_retries=1),
        session=FakeSession(),
    )
    backend._upload_image = lambda *args: None
    backend._bootstrap = lambda: None
    backend._get_chat_requirements = lambda: None
    backend._prepare_image_conversation = lambda *args: 'conduit'
    backend._start_image_generation = lambda *args: None
    attempts = {'count': 0}

    def stream(response):
        attempts['count'] += 1
        if attempts['count'] == 1:
            yield 'retry sentinel failure'
        else:
            yield json.dumps({'conversation_id': 'conversation-1'})
            yield '[DONE]'

    monkeypatch.setattr(image_mixin, 'iter_sse_payloads', stream)
    payloads = list(backend._stream_picture_conversation(
        'placeholder',
        'gpt-image-2',
        [],
    ))
    assert attempts['count'] == 2
    assert payloads[-1] == '[DONE]'


def test_conversation_payload_supports_multimodal_and_continuation() -> None:
    backend = OpenAIBackendAPI(
        'credential-a',
        config=CoreConfig(enabled=True),
        session=FakeSession(),
    )
    encoded = base64.b64encode(b'image-bytes').decode('ascii')
    uploaded = {
        'file_id': 'file-1',
        'file_name': 'image_1.png',
        'file_size': 11,
        'mime_type': 'image/png',
        'width': 2,
        'height': 1,
    }
    backend._upload_image = lambda *args: uploaded

    payload = backend._conversation_payload(
        [{
            'role': 'user',
            'content': [
                {'type': 'input_text', 'text': 'describe'},
                {
                    'type': 'image_url',
                    'image_url': {'url': f'data:image/png;base64,{encoded}'},
                },
            ],
        }],
        'auto',
        'Asia/Shanghai',
        conversation_id='conversation-1',
        parent_message_id='parent-1',
    )

    message = payload['messages'][0]
    assert payload['conversation_id'] == 'conversation-1'
    assert payload['parent_message_id'] == 'parent-1'
    assert message['content']['content_type'] == 'multimodal_text'
    pointer = message['content']['parts'][0]
    assert pointer['asset_pointer'] == 'file-service://file-1'
    assert message['metadata']['attachments'][0]['id'] == 'file-1'


def test_session_headers_and_title_generation() -> None:
    session = FakeSession()
    backend = OpenAIBackendAPI(
        'credential-a',
        config=CoreConfig(enabled=True),
        session=session,
    )
    headers = session.headers
    assert headers['Sec-Ch-Ua-Arch'] == '"x86"'
    assert headers['Priority'] == 'u=1, i'
    assert headers['OAI-Client-Build-Number']
    assert backend.fp['impersonate'] == 'chrome110'

    posted = []

    class TitleSession(FakeSession):
        def post(self, url, **kwargs):
            posted.append({'url': url, **kwargs})
            return None

    backend.session = TitleSession()
    backend.last_conversation_id = 'conversation-1'
    backend.last_parent_message_id = 'message-1'
    backend._generate_conversation_title()
    assert posted[0]['url'].endswith(
        '/backend-api/conversation/gen_title/conversation-1'
    )
    assert posted[0]['json'] == {'message_id': 'message-1'}


def test_anonymous_backend_requires_explicit_allowance() -> None:
    backend = OpenAIBackendAPI(
        config=CoreConfig(enabled=True, allow_anonymous=True),
        session=FakeSession(),
    )
    assert backend._chat_target() == (
        '/backend-anon/conversation',
        'America/Los_Angeles',
    )
    assert 'Authorization' not in backend.session.headers
