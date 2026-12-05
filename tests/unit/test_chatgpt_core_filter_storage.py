from __future__ import annotations

import json

import pytest

from app.chatgpt_core.config import CoreConfig, ReviewConfig
from app.chatgpt_core.content_filter import ContentFilter
from app.chatgpt_core.errors import (
    ContentFilterError,
    ContentRejectedError,
)
from app.chatgpt_core.storage.database_storage import DatabaseStorageBackend
from app.chatgpt_core.storage.json_storage import JSONStorageBackend


def test_sensitive_word_filter_reads_nested_protocol_content() -> None:
    content_filter = ContentFilter(CoreConfig(sensitive_words=('forbidden',)))
    text = content_filter.request_text({
        'messages': [{
            'role': 'user',
            'content': [
                {'type': 'text', 'text': 'ordinary prefix'},
                {'type': 'input_text', 'text': 'forbidden suffix'},
            ],
        }],
    })
    assert 'ordinary prefix' in text
    assert 'forbidden suffix' in text
    with pytest.raises(ContentRejectedError) as caught:
        content_filter.check_request(text)
    assert caught.value.status_code == 400


def test_ai_review_fails_closed_when_configuration_is_incomplete() -> None:
    content_filter = ContentFilter(CoreConfig(
        enabled=True,
        review=ReviewConfig(enabled=True),
    ))
    with pytest.raises(ContentFilterError) as caught:
        content_filter.check_request('review this')
    assert caught.value.status_code == 400


class ReviewResponse:
    def __init__(self, verdict: str) -> None:
        self.verdict = verdict

    def json(self) -> dict:
        return {
            'choices': [{
                'message': {'content': self.verdict},
            }],
        }


def test_ai_review_uses_injected_offline_transport_and_verdict() -> None:
    calls: list[dict] = []

    def post(url: str, **kwargs) -> ReviewResponse:
        calls.append({'url': url, **kwargs})
        return ReviewResponse('ALLOW')

    config = CoreConfig(
        enabled=True,
        review=ReviewConfig(
            enabled=True,
            base_url='https://review.example.com',
            api_key='placeholder',
            model='review-model',
        ),
    )
    allowed = ContentFilter(config, post=post)
    allowed.check_request('review this')

    assert calls[0]['url'] == (
        'https://review.example.com/v1/chat/completions'
    )
    assert calls[0]['headers']['Authorization'] == 'Bearer placeholder'
    assert calls[0]['json']['model'] == 'review-model'
    assert 'review this' in calls[0]['json']['messages'][0]['content']

    rejected = ContentFilter(
        config,
        post=lambda *args, **kwargs: ReviewResponse('REJECT'),
    )
    with pytest.raises(ContentRejectedError):
        rejected.check_request('review this')


def test_json_storage_round_trip_and_corrupt_file_behavior(tmp_path) -> None:
    storage = JSONStorageBackend(tmp_path / 'accounts.json')
    accounts = [{'access_token': 'credential-a', 'quota': 2}]
    storage.save_accounts(accounts)
    storage.save_auth_keys([{'id': 'key-1', 'key_hash': 'hash'}])
    storage.save_gallery_items([{'id': 'item-1', 'image_rel': 'image.png'}])

    assert storage.load_accounts() == accounts
    assert storage.load_auth_keys()[0]['id'] == 'key-1'
    assert storage.load_gallery_items()[0]['id'] == 'item-1'
    assert storage.health_check()['status'] == 'healthy'

    storage.file_path.write_text('{not-json', encoding='utf-8')
    assert storage.load_accounts() == []


def test_database_storage_round_trip(tmp_path) -> None:
    database_path = (tmp_path / 'accounts.db').as_posix()
    storage = DatabaseStorageBackend(f'sqlite:///{database_path}')
    storage.save_accounts([{'access_token': 'credential-a', 'quota': 4}])
    storage.save_auth_keys([{'id': 'key-1', 'enabled': True}])
    storage.save_gallery_items([{'id': 'gallery-1'}])

    assert storage.load_accounts()[0]['quota'] == 4
    assert storage.load_auth_keys()[0]['id'] == 'key-1'
    assert storage.load_gallery_items()[0]['id'] == 'gallery-1'
    health = storage.health_check()
    assert health['status'] == 'healthy'
    assert health['account_count'] == 1
    assert 'placeholder' not in json.dumps(health)
