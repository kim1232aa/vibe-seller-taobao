from __future__ import annotations

import base64
from collections.abc import Iterator
import json
import sys
from typing import Any

import pytest

from app.chatgpt_core.accounts import AccountService
from app.chatgpt_core.config import APIBackendConfig, CoreConfig
from app.chatgpt_core.errors import (
    ImageGenerationError,
    InvalidAccessTokenError,
    OptionalDependencyError,
)
from app.chatgpt_core.openai_api_backend import (
    DEFAULT_RETRY_ATTEMPTS,
    OpenAIAPIBackend,
)
from app.chatgpt_core.openai_backend_api import (
    RISK_CONTROL_MESSAGE,
    OpenAIBackendAPI,
    RiskControlError,
)
from app.chatgpt_core.protocol import openai_v1_chat_complete
from app.chatgpt_core.protocol.conversation import (
    ConversationRequest,
    collect_image_outputs,
    is_token_invalid_error,
    stream_image_outputs_with_pool,
)
from app.chatgpt_core.protocol.images import (
    IMAGE_EDIT_PRESERVATION_HINT,
    build_image_prompt,
)
from app.chatgpt_core.runtime import BridgeRuntime
from app.chatgpt_core.storage.memory import MemoryStorageBackend
from app.chatgpt_core.utils import pow as pow_utils
from app.chatgpt_core.utils.turnstile import solve_turnstile_token

PNG_1X1 = base64.b64decode(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGA'
    'hKmMIQAAAABJRU5ErkJggg=='
)


def _image_event(conv_id: str = 'conv-1', msg_id: str = 'msg-1') -> str:
    return json.dumps({
        'conversation_id': conv_id,
        'v': {
            'message': {
                'id': msg_id,
                'author': {'role': 'tool'},
                'metadata': {'async_task_type': 'image_gen'},
                'content': {
                    'content_type': 'multimodal_text',
                    'parts': [{
                        'content_type': 'image_asset_pointer',
                        'asset_pointer': 'file-service://img-1',
                    }],
                },
            },
        },
    })


class _ScriptedBackend:
    def __init__(
        self,
        access_token: str,
        *,
        error: Exception | None = None,
        emit_progress_first: bool = False,
    ) -> None:
        self.access_token = access_token
        self.error = error
        self.emit_progress_first = emit_progress_first
        self.closed = False

    def stream_conversation(self, **kwargs: Any) -> Iterator[str]:
        if self.emit_progress_first:
            yield json.dumps({
                'conversation_id': 'conv-progress',
                'v': {
                    'message': {
                        'id': 'msg-progress',
                        'author': {'role': 'assistant'},
                        'content': {'content_type': 'text', 'parts': ['...']},
                    },
                },
            })
        if self.error is not None:
            raise self.error
        yield _image_event(f'conv-{self.access_token}', f'msg-{self.access_token}')
        yield '[DONE]'

    def resolve_conversation_image_urls(self, *args: Any) -> list[str]:
        return ['memory://img-1']

    def download_image_bytes(self, urls: list[str]) -> list[bytes]:
        return [PNG_1X1]

    def get_current_node(self, conversation_id: str) -> str:
        return f'msg-{self.access_token}'

    def close(self) -> None:
        self.closed = True

    def __enter__(self) -> _ScriptedBackend:
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        self.close()


class _FakeHTTPResponse:
    def __init__(
        self,
        status_code: int = 200,
        payload: dict[str, Any] | None = None,
        text: str = '',
        headers: dict[str, str] | None = None,
    ) -> None:
        self.status_code = status_code
        self._payload = payload if payload is not None else {}
        self.text = text or json.dumps(self._payload)
        self.headers = headers or {}
        self.closed = False

    def json(self) -> dict[str, Any]:
        return self._payload

    def close(self) -> None:
        self.closed = True


class _FakeHTTPSession:
    def __init__(self, responses: list[_FakeHTTPResponse]) -> None:
        self.headers: dict[str, str] = {}
        self.responses = list(responses)
        self.closed = False

    def get(self, url: str, **kwargs: Any) -> _FakeHTTPResponse:
        return self.responses.pop(0)

    def post(self, url: str, **kwargs: Any) -> _FakeHTTPResponse:
        return self.responses.pop(0)

    def request(self, method: str, url: str, **kwargs: Any) -> _FakeHTTPResponse:
        return self.responses.pop(0)

    def close(self) -> None:
        self.closed = True


def _make_pool(
    accounts_data: list[dict[str, Any]],
    *,
    config: CoreConfig | None = None,
) -> AccountService:
    cfg = config or CoreConfig(enabled=True, default_cooldown_seconds=120.0)
    service = AccountService(MemoryStorageBackend(), config=cfg)
    service.add_account_items(accounts_data)
    return service


def test_stream_image_error_not_swallowed_after_progress() -> None:
    accounts = _make_pool([{'access_token': 'cred-a', 'quota': 2}])
    request = ConversationRequest(
        model='gpt-image-2',
        prompt='draw',
        persist_result=False,
    )
    outputs = stream_image_outputs_with_pool(
        request,
        accounts=accounts,
        backend_factory=lambda tok: _ScriptedBackend(
            tok,
            emit_progress_first=True,
            error=RuntimeError('upstream stream broke'),
        ),
    )
    first = next(outputs)
    assert first.kind == 'progress'
    with pytest.raises(ImageGenerationError, match='upstream stream broke'):
        list(outputs)


def test_stream_image_partial_result_kept_when_second_image_fails() -> None:
    accounts = _make_pool([{'access_token': 'cred-a', 'quota': 1}])
    request = ConversationRequest(
        model='gpt-image-2',
        prompt='draw two',
        n=2,
        persist_result=False,
    )
    result = collect_image_outputs(
        stream_image_outputs_with_pool(
            request,
            accounts=accounts,
            backend_factory=lambda tok: _ScriptedBackend(tok),
        )
    )
    assert len(result['data']) == 1


def test_token_invalid_keywords_and_401_detection() -> None:
    assert is_token_invalid_error('code=token_expired') is True
    assert is_token_invalid_error('Your token is expired') is True
    assert is_token_invalid_error('auth failed: status=401, body={}') is True
    assert is_token_invalid_error('status=500, body={}') is False

    session_req = _FakeHTTPSession([_FakeHTTPResponse(status_code=401)])
    backend = OpenAIBackendAPI(
        'cred-a',
        config=CoreConfig(enabled=True),
        session=session_req,
    )
    with pytest.raises(InvalidAccessTokenError):
        backend._get_chat_requirements()

    session_conv = _FakeHTTPSession([
        _FakeHTTPResponse(status_code=200, text='<html></html>'),
        _FakeHTTPResponse(status_code=200, payload={'token': 'req-tok'}),
        _FakeHTTPResponse(status_code=401),
    ])
    backend_conv = OpenAIBackendAPI(
        'cred-a',
        config=CoreConfig(enabled=True),
        session=session_conv,
    )
    with pytest.raises(InvalidAccessTokenError):
        list(backend_conv.stream_conversation(prompt='hello'))
    assert session_conv.responses == []

    anon = OpenAIBackendAPI(
        '',
        config=CoreConfig(enabled=True, allow_anonymous=True),
        session=_FakeHTTPSession([_FakeHTTPResponse(status_code=401)]),
    )
    with pytest.raises(RuntimeError) as exc_info:
        anon._get_chat_requirements()
    assert not isinstance(exc_info.value, InvalidAccessTokenError)


def test_picture_stream_401_and_cloudflare_503_raise_typed_errors() -> None:
    backend_401 = OpenAIBackendAPI(
        'cred-a',
        config=CoreConfig(enabled=True),
        session=_FakeHTTPSession([
            _FakeHTTPResponse(status_code=200, text='<html></html>'),
            _FakeHTTPResponse(status_code=200, payload={'token': 'req-tok'}),
            _FakeHTTPResponse(status_code=401),
        ]),
    )
    with pytest.raises(InvalidAccessTokenError):
        list(backend_401._stream_picture_conversation('draw', 'gpt-image-2', []))

    backend_cf = OpenAIBackendAPI(
        'cred-a',
        config=CoreConfig(enabled=True),
        session=_FakeHTTPSession([
            _FakeHTTPResponse(
                status_code=503,
                text='<html>Attention Required! | Cloudflare</html>',
                headers={'cf-mitigated': 'challenge'},
            ),
        ]),
    )
    with pytest.raises(RiskControlError) as cf_exc:
        list(backend_cf._stream_picture_conversation('draw', 'gpt-image-2', []))
    assert RISK_CONTROL_MESSAGE in str(cf_exc.value)


def test_pow_vectors_match_upstream_counts_and_order() -> None:
    captured: list[list[Any]] = []
    orig_choice = pow_utils.random.choice

    def spy_choice(seq: Any) -> Any:
        captured.append(list(seq))
        return seq[0]

    pow_utils.random.choice = spy_choice
    try:
        pow_utils.build_pow_config('UA')
    finally:
        pow_utils.random.choice = orig_choice

    nav_list = captured[0]
    win_list = captured[1]
    assert len(nav_list) == 34
    assert len(win_list) == 43
    assert nav_list[0].startswith('registerProtocolHandler\u2212')
    assert 'doNotTrack' in nav_list
    assert nav_list[-1] == (
        'windowControlsOverlay\u2212[object WindowControlsOverlay]'
    )
    assert win_list[:5] == ['0', 'window', 'self', 'document', 'name']
    assert win_list[-3:] == [
        '__NEXT_DATA__',
        '__BUILD_MANIFEST',
        '__NEXT_PRELOADREADY',
    ]


def test_turnstile_localstorage_keys_match_upstream_seven_keys() -> None:
    key = 'p'
    program = [
        [2, 100, 'localStorage'],
        [6, 101, 10, 100],
        [2, 102, 'Object'],
        [6, 103, 10, 102],
        [2, 104, 'keys'],
        [6, 105, 103, 104],
        [17, 106, 105, 101],
        [15, 107, 106],
        [8, 200, 3],
        [7, 200, 107],
    ]
    raw = json.dumps(program)
    xored = ''.join(
        chr(ord(ch) ^ ord(key[idx % len(key)]))
        for idx, ch in enumerate(raw)
    )
    dx = base64.b64encode(xored.encode()).decode()
    solved = solve_turnstile_token(dx, key)
    assert solved is not None
    decoded_keys = json.loads(base64.b64decode(solved).decode())
    assert decoded_keys == [
        'STATSIG_LOCAL_STORAGE_INTERNAL_STORE_V4',
        'STATSIG_LOCAL_STORAGE_STABLE_ID',
        'client-correlated-secret',
        'oai/apps/capExpiresAt',
        'oai-did',
        'STATSIG_LOCAL_STORAGE_LOGGING_REQUEST',
        'UiState.isNavigationCollapsed.1',
    ]


def test_image_max_retries_config_limits_attempts() -> None:
    accounts_zero = _make_pool(
        [{'access_token': f'cred-{i}', 'quota': 3} for i in range(4)],
        config=CoreConfig(enabled=True, image_max_retries=0),
    )
    attempted_zero: list[str] = []

    def fail_factory(token: str) -> _ScriptedBackend:
        attempted_zero.append(token)
        return _ScriptedBackend(token, error=RuntimeError('upstream 500'))

    with pytest.raises(ImageGenerationError, match='upstream 500'):
        list(
            stream_image_outputs_with_pool(
                ConversationRequest(
                    model='gpt-image-2',
                    prompt='draw',
                    persist_result=False,
                ),
                accounts=accounts_zero,
                backend_factory=fail_factory,
            )
        )
    assert len(attempted_zero) == 1

    accounts_two = _make_pool(
        [{'access_token': f'cred-{i}', 'quota': 3} for i in range(4)],
        config=CoreConfig(enabled=True, image_max_retries=2),
    )
    attempted_two: list[str] = []

    def third_succeeds(token: str) -> _ScriptedBackend:
        attempted_two.append(token)
        if len(attempted_two) < 3:
            return _ScriptedBackend(token, error=RuntimeError('502'))
        return _ScriptedBackend(token)

    result = collect_image_outputs(
        stream_image_outputs_with_pool(
            ConversationRequest(
                model='gpt-image-2',
                prompt='draw',
                persist_result=False,
            ),
            accounts=accounts_two,
            backend_factory=third_succeeds,
        )
    )
    assert len(result['data']) == 1
    assert len(attempted_two) == 3


def test_global_proxy_fallback_and_socks5h_normalization(monkeypatch) -> None:
    cfg = CoreConfig.from_env({'CHATGPT_CORE_PROXY': 'socks5://127.0.0.1:7890'})
    assert cfg.proxy == 'socks5h://127.0.0.1:7890'

    accounts = _make_pool(
        [
            {'access_token': 'cred-no-proxy', 'proxy': '', 'proxy_enabled': False},
            {
                'access_token': 'cred-socks5',
                'proxy': 'SOCKS5://user:pass@192.0.2.10:1080',
                'proxy_enabled': True,
            },
        ],
        config=CoreConfig(enabled=True, proxy='socks5://127.0.0.1:7890'),
    )
    fallback_backend = OpenAIBackendAPI(
        'cred-no-proxy',
        config=accounts.config,
        accounts=accounts,
        session=_FakeHTTPSession([]),
    )
    assert (
        fallback_backend._build_session_kwargs()['proxy']
        == 'socks5h://127.0.0.1:7890'
    )

    account_backend = OpenAIBackendAPI(
        'cred-socks5',
        config=accounts.config,
        accounts=accounts,
        session=_FakeHTTPSession([]),
    )
    assert (
        account_backend._build_session_kwargs()['proxy']
        == 'socks5h://user:pass@192.0.2.10:1080'
    )

    monkeypatch.setitem(sys.modules, 'curl_cffi', None)  # as if not installed
    with pytest.raises(OptionalDependencyError):
        OpenAIBackendAPI('cred-no-proxy', config=accounts.config, accounts=accounts)


def test_openai_api_backend_default_retry_attempts_is_3() -> None:
    class _RelayTransport:
        def __init__(self) -> None:
            self.calls = 0

        def request(self, method: str, url: str, **kwargs: Any) -> _FakeHTTPResponse:
            self.calls += 1
            if self.calls == 1:
                return _FakeHTTPResponse(status_code=502, text='bad gateway')
            if self.calls == 2:
                return _FakeHTTPResponse(status_code=503, text='unavailable')
            return _FakeHTTPResponse(
                status_code=200,
                payload={'choices': [{'message': {'content': 'ok'}}]},
            )

    sleeps: list[float] = []
    cfg = CoreConfig(
        enabled=True,
        api=APIBackendConfig(
            enabled=True,
            base_url='https://relay.example.com',
            api_key='placeholder',
        ),
    )
    transport = _RelayTransport()
    backend = OpenAIAPIBackend(cfg, transport=transport, sleep=sleeps.append)
    assert backend.retry_attempts == DEFAULT_RETRY_ATTEMPTS == 3
    res = backend.chat_completion([{'role': 'user', 'content': 'hi'}])
    assert res['choices'][0]['message']['content'] == 'ok'
    assert transport.calls == 3
    assert sleeps == [0.5, 1.0]


def test_image_prompts_preserve_full_edit_and_panorama_constraints() -> None:
    assert '中文、英文、数字、Logo、图表标注、海报文案或界面文字' in (
        IMAGE_EDIT_PRESERVATION_HINT
    )
    assert '不要臆造、替换、遗漏字符或生成乱码' in (
        IMAGE_EDIT_PRESERVATION_HINT
    )
    pano = build_image_prompt('room', '2:1')
    assert '画面需要表现完整环绕空间' in pano
    assert (
        'flat preview may look horizontally stretched or polar-distorted'
        in pano
    )
    assert '适合正方形画幅' in build_image_prompt('cube', '1:1')
    assert '适合展示画面细节' in build_image_prompt('scene', '4:3')
    assert '适合人物肖像或竖向场景' in build_image_prompt('portrait', '3:4')


def test_chat_completion_forwards_multiturn_ids_and_account_email() -> None:
    accounts = _make_pool([
        {'access_token': 'cred-a', 'email': 'a@example.com'},
        {'access_token': 'cred-b', 'email': 'b@example.com'},
    ])
    recorded: list[dict[str, Any]] = []

    class _MultiTurnBackend:
        def __init__(self, token: str) -> None:
            self.access_token = token
            self.last_conversation_id = ''
            self.last_parent_message_id = ''

        def stream_conversation(self, **kwargs: Any) -> Iterator[str]:
            recorded.append({'token': self.access_token, **kwargs})
            yield json.dumps({
                'conversation_id': 'conv-next',
                'v': {
                    'message': {
                        'id': 'msg-next',
                        'author': {'role': 'assistant'},
                        'content': {'content_type': 'text', 'parts': ['ok']},
                    },
                },
            })
            yield '[DONE]'

        def close(self) -> None:
            pass

        def __enter__(self) -> _MultiTurnBackend:
            return self

        def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
            pass

    runtime = BridgeRuntime(
        CoreConfig(enabled=True),
        accounts,
        backend_factory=_MultiTurnBackend,
    )
    res = openai_v1_chat_complete.handle(
        {
            'model': 'auto',
            'messages': [{'role': 'user', 'content': 'follow up'}],
            'conversation_id': 'conv-prev',
            'parent_message_id': 'msg-prev',
            'account_email': 'b@example.com',
        },
        runtime=runtime,
    )
    assert recorded[0]['token'] == 'cred-b'
    assert recorded[0]['conversation_id'] == 'conv-prev'
    assert recorded[0]['parent_message_id'] == 'msg-prev'
    assert res['conversation_id'] == 'conv-next'
    assert res['_conversation_id'] == 'conv-next'
    assert res['parent_message_id'] == 'msg-next'
    assert res['_parent_message_id'] == 'msg-next'
    assert res['account_email'] == 'b@example.com'
    assert res['_account_email'] == 'b@example.com'

    stream_chunks = list(
        openai_v1_chat_complete.handle(
            {
                'model': 'auto',
                'stream': True,
                'messages': [{'role': 'user', 'content': 'stream follow up'}],
                'conversation_id': 'conv-s1',
                'parent_message_id': 'msg-s1',
                'account_email': 'b@example.com',
            },
            runtime=runtime,
        )
    )
    assert stream_chunks[0]['choices'][0]['delta']['content'] == 'ok'
    assert recorded[-1]['token'] == 'cred-b'
    assert recorded[-1]['conversation_id'] == 'conv-s1'
    assert recorded[-1]['parent_message_id'] == 'msg-s1'

    retry_calls: list[dict[str, Any]] = []

    class _RetryToolBackend:
        def __init__(self, token: str) -> None:
            self.access_token = token
            self.last_conversation_id = ''
            self.last_parent_message_id = ''

        def stream_conversation(self, **kwargs: Any) -> Iterator[str]:
            retry_calls.append({'token': self.access_token, **kwargs})
            reply = (
                'no tool'
                if len(retry_calls) == 1
                else '<tool_calls><tool_call><tool_name>ping</tool_name>'
                '<parameters>{}</parameters></tool_call></tool_calls>'
            )
            yield json.dumps({
                'conversation_id': f'conv-r{len(retry_calls)}',
                'v': {
                    'message': {
                        'id': f'msg-r{len(retry_calls)}',
                        'author': {'role': 'assistant'},
                        'content': {'content_type': 'text', 'parts': [reply]},
                    },
                },
            })
            yield '[DONE]'

        def close(self) -> None:
            pass

        def __enter__(self) -> _RetryToolBackend:
            return self

        def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
            pass

    retry_runtime = BridgeRuntime(
        CoreConfig(enabled=True),
        accounts,
        backend_factory=_RetryToolBackend,
    )
    tool_res = openai_v1_chat_complete.handle(
        {
            'model': 'auto',
            'messages': [{'role': 'user', 'content': 'ping'}],
            'tools': [{'type': 'function', 'function': {'name': 'ping'}}],
            'tool_choice': 'required',
            'conversation_id': 'conv-init',
            'parent_message_id': 'msg-init',
            'account_email': 'b@example.com',
        },
        runtime=retry_runtime,
    )
    assert len(retry_calls) == 2
    assert retry_calls[1]['token'] == 'cred-b'
    assert retry_calls[1]['conversation_id'] == 'conv-r1'
    assert retry_calls[1]['parent_message_id'] == 'msg-r1'
    assert tool_res['conversation_id'] == 'conv-r2'
    assert tool_res['parent_message_id'] == 'msg-r2'
    assert tool_res['account_email'] == 'b@example.com'


def test_risk_control_stops_pool_without_burning_other_accounts() -> None:
    accounts = _make_pool([
        {'access_token': 'cred-a', 'quota': 3},
        {'access_token': 'cred-b', 'quota': 3},
        {'access_token': 'cred-c', 'quota': 3},
    ])
    called: list[str] = []

    def cf_factory(token: str) -> _ScriptedBackend:
        called.append(token)
        return _ScriptedBackend(
            token,
            error=RuntimeError(
                'bootstrap failed: status=403, '
                'body=<html><title>Just a moment...</title></html>'
            ),
        )

    with pytest.raises(RiskControlError) as exc_info:
        list(
            stream_image_outputs_with_pool(
                ConversationRequest(
                    model='gpt-image-2',
                    prompt='draw',
                    persist_result=False,
                ),
                accounts=accounts,
                backend_factory=cf_factory,
            )
        )
    assert RISK_CONTROL_MESSAGE in str(exc_info.value)
    assert called == ['cred-a']

    backend = OpenAIBackendAPI(
        'cred-a',
        config=CoreConfig(enabled=True),
        session=_FakeHTTPSession([]),
    )
    with pytest.raises(RiskControlError) as ark_exc:
        backend._build_requirements({'arkose': {'required': True}})
    assert RISK_CONTROL_MESSAGE in str(ark_exc.value)
