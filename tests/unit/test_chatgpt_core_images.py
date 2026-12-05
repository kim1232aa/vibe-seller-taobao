from __future__ import annotations

import base64
import io
import json

from PIL import Image
import pytest

from app.chatgpt_core.accounts import AccountService
from app.chatgpt_core.config import CoreConfig
from app.chatgpt_core.errors import ImageGenerationError
from app.chatgpt_core.protocol.conversation import (
    ConversationRequest,
    collect_image_outputs,
    encode_images,
    prepare_image_bytes,
    stream_image_outputs_with_pool,
)
from app.chatgpt_core.protocol.openai_v1_image_edit import (
    local_pool_image_edit,
    reference_aspect_ratio,
)
from app.chatgpt_core.storage.memory import MemoryStorageBackend


def png_bytes(size: tuple[int, int] = (2, 1)) -> bytes:
    buffer = io.BytesIO()
    Image.new('RGB', size, (20, 40, 60)).save(buffer, format='PNG')
    return buffer.getvalue()


class FakeImageBackend:
    def __init__(self, access_token: str, *, invalid: bool = False) -> None:
        self.access_token = access_token
        self.invalid = invalid
        self.closed = False

    def stream_conversation(self, **kwargs):
        if self.invalid:
            raise RuntimeError('token_invalidated')
        event = {
            'conversation_id': f'conversation-{self.access_token}',
            'v': {
                'message': {
                    'id': f'message-{self.access_token}',
                    'author': {'role': 'tool'},
                    'metadata': {'async_task_type': 'image_gen'},
                    'content': {
                        'content_type': 'multimodal_text',
                        'parts': [{
                            'content_type': 'image_asset_pointer',
                            'asset_pointer': 'file-service://image-result',
                        }],
                    },
                },
            },
        }
        yield json.dumps(event)
        yield '[DONE]'

    def resolve_conversation_image_urls(self, *args) -> list[str]:
        return ['memory://image-result']

    def download_image_bytes(self, urls: list[str]) -> list[bytes]:
        assert urls == ['memory://image-result']
        return [png_bytes()]

    def get_current_node(self, conversation_id: str) -> str:
        return f'message-{self.access_token}'

    def close(self) -> None:
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        self.close()


def image_pool() -> AccountService:
    service = AccountService(MemoryStorageBackend(), config=CoreConfig())
    service.add_account_items([
        {'access_token': 'credential-a', 'quota': 3},
        {'access_token': 'credential-b', 'quota': 3},
    ])
    return service


def test_image_pool_runs_real_conversation_and_rotates_accounts() -> None:
    accounts = image_pool()
    used_tokens: list[str] = []

    def factory(token: str) -> FakeImageBackend:
        used_tokens.append(token)
        return FakeImageBackend(token)

    request = ConversationRequest(
        model='gpt-image-2',
        prompt='A simple geometric placeholder',
        n=2,
        response_format='b64_json',
        persist_result=False,
    )
    result = collect_image_outputs(stream_image_outputs_with_pool(
        request,
        accounts=accounts,
        backend_factory=factory,
    ))

    assert set(used_tokens) == {'credential-a', 'credential-b'}
    assert len(result['data']) == 2
    for item in result['data']:
        decoded = base64.b64decode(item['b64_json'])
        with Image.open(io.BytesIO(decoded)) as image:
            assert image.size == (2, 1)
    accounts_by_id = {
        item['access_token']: item for item in accounts.list_accounts()
    }
    assert accounts_by_id['credential-a']['quota'] == 2
    assert accounts_by_id['credential-b']['quota'] == 2
    assert accounts_by_id['credential-a']['success'] == 1
    assert accounts_by_id['credential-b']['success'] == 1


def test_invalid_image_account_fails_over_to_next_account() -> None:
    accounts = image_pool()

    def factory(token: str) -> FakeImageBackend:
        return FakeImageBackend(token, invalid=token == 'credential-a')

    request = ConversationRequest(
        model='gpt-image-2',
        prompt='A simple geometric placeholder',
        response_format='b64_json',
        persist_result=False,
    )
    result = collect_image_outputs(stream_image_outputs_with_pool(
        request,
        accounts=accounts,
        backend_factory=factory,
    ))

    assert len(result['data']) == 1
    assert accounts.get_account('credential-a')['status'] == '异常'
    assert accounts.get_account('credential-b')['success'] == 1


def test_image_resize_andreference_aspect_ratio() -> None:
    source = png_bytes((8, 4))
    resized = prepare_image_bytes(source, aspect_ratio='4x2')
    with Image.open(io.BytesIO(resized)) as image:
        assert image.size == (4, 2)
    assert reference_aspect_ratio([
        (source, 'reference.png', 'image/png'),
    ]) == '2:1'


def test_image_edit_requires_an_actual_input_image() -> None:
    assert encode_images([
        (b'first', 'a.png', 'image/png'),
        (b'', 'empty.png', 'image/png'),
    ]) == [base64.b64encode(b'first').decode('ascii')]

    with pytest.raises(ImageGenerationError, match='image is required'):
        local_pool_image_edit(
            {'prompt': 'edit', 'images': []},
            accounts=image_pool(),
            backend_factory=FakeImageBackend,
        )
