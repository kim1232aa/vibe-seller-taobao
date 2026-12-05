from __future__ import annotations

import pytest

from app.chatgpt_core.accounts import AccountService
from app.chatgpt_core.config import CoreConfig
from app.chatgpt_core.storage.memory import MemoryStorageBackend


def make_service(
    *,
    now: list[float] | None = None,
    strategy: str = 'round_robin',
    accounts: list[dict] | None = None,
    concurrency: int = 1,
) -> AccountService:
    clock = now or [1000.0]
    config = CoreConfig(
        account_route_strategy=strategy,
        image_account_concurrency=concurrency,
        default_cooldown_seconds=30,
    )
    service = AccountService(
        MemoryStorageBackend(),
        config=config,
        clock=lambda: clock[0],
    )
    service.add_account_items(accounts or [
        {
            'access_token': 'credential-a',
            'type': 'free',
            'quota': 3,
            'success': 8,
            'fail': 2,
        },
        {
            'access_token': 'credential-b',
            'type': 'Plus',
            'quota': 3,
            'success': 2,
            'fail': 8,
        },
    ])
    return service


def test_round_robin_cursor_survives_exclusion_and_cooldown_expiry() -> None:
    now = [1000.0]
    service = make_service(
        now=now,
        accounts=[
            {'access_token': f'credential-{letter}', 'quota': 5}
            for letter in ('a', 'b', 'c', 'd')
        ],
    )

    assert service.get_text_access_token() == 'credential-a'
    assert service.get_text_access_token() == 'credential-b'
    service.update_account('credential-c', {'status': '异常'})
    assert service.get_text_access_token() == 'credential-d'

    service.mark_image_failure('credential-c', retry_after=30)
    # Text and image selection share one cursor: after serving d, the next
    # candidate wraps to a instead of restarting from a stale modulo index.
    assert service.get_local_image_access_token() == 'credential-a'
    service.release_image_slot('credential-a')

    now[0] += 31
    # Restoring a cooled-down account must not rewind the rotation cursor.
    assert service.get_account('credential-c')['status'] == '正常'
    assert service.get_text_access_token() == 'credential-b'
    assert service.get_text_access_token() == 'credential-c'
    assert service.get_text_access_token() == 'credential-d'


def test_smart_route_uses_health_score_and_recovers_weakest_account() -> None:
    now = [1000.0]
    service = make_service(now=now, strategy='smart')

    assert service.get_text_access_token() == 'credential-a'
    assert service.get_local_image_access_token() == 'credential-a'
    service.release_image_slot('credential-a')

    service.mark_image_failure('credential-a', retry_after=30)
    assert service.get_local_image_access_token() == 'credential-b'
    service.release_image_slot('credential-b')

    now[0] += 31
    assert service.get_account('credential-a')['status'] == '正常'
    # A's cooldown penalty is gone, so smart routing picks the healthy
    # highest-scoring account again rather than a stale modulo position.
    assert service.get_local_image_access_token() == 'credential-a'
    service.release_image_slot('credential-a')


def test_image_concurrency_uses_free_slots_not_only_top_account() -> None:
    service = make_service(strategy='smart', concurrency=2)

    first = service.get_local_image_access_token()
    second = service.get_local_image_access_token()
    assert first == second == 'credential-a'
    third = service.get_local_image_access_token()
    assert third == 'credential-b'
    service.release_image_slot(first)
    service.release_image_slot(second)
    service.release_image_slot(third)


def test_public_account_listing_does_not_expose_secrets() -> None:
    service = make_service()
    service.update_account('credential-a', {
        'refresh_token': 'refresh-secret',
        'proxy': 'http://user:pass@example.com:8080',
        'password': 'not-a-real-password',
    })

    public = service.list_public_accounts()
    serialized = repr(public)
    assert 'credential-a' not in serialized
    assert 'refresh-secret' not in serialized
    assert 'not-a-real-password' not in serialized
    assert public[0]['token_id'].startswith('token:')


def test_text_rotation_and_account_type_filtering() -> None:
    service = make_service()

    assert service.get_text_access_token() == 'credential-a'
    assert service.get_text_access_token() == 'credential-b'
    assert service.get_text_access_token() == 'credential-a'

    service.update_account('credential-a', {'status': '异常'})
    assert service.get_text_access_token() == 'credential-b'
    assert service.get_text_access_token(
        account_email='missing@example.com',
    ) == 'credential-b'


def test_plus_only_and_smart_health_routing() -> None:
    plus_only = make_service(strategy='plus_only')
    assert plus_only.get_text_access_token() == 'credential-b'
    assert plus_only.get_local_image_access_token() == 'credential-b'

    smart = make_service(strategy='smart')
    assert smart.get_text_access_token() == 'credential-a'
    assert smart.get_local_image_access_token() == 'credential-a'


def test_image_slots_rate_limit_cooldown_and_quota_accounting() -> None:
    now = [100.0]
    service = make_service(now=now)

    first = service.get_local_image_access_token()
    second = service.get_local_image_access_token()
    assert {first, second} == {'credential-a', 'credential-b'}
    with pytest.raises(RuntimeError, match='no available image'):
        service.get_local_image_access_token()

    service.mark_image_failure(first, retry_after=30)
    service.release_image_slot(second)
    selected = service.get_local_image_access_token()
    assert selected == second
    assert selected != first
    service.release_image_slot(selected)

    now[0] = 129
    assert service.get_account(first)['status'] == '限流'
    now[0] = 131
    restored = service.get_local_image_access_token()
    assert restored == first
    assert service.get_account(first)['status'] == '正常'

    updated = service.mark_image_result(first, success=True)
    assert updated['quota'] == 2
    assert updated['success'] == 9
    failed = service.mark_image_result(second, success=False)
    assert failed['quota'] == 3
    assert failed['fail'] == 9


def test_invalid_account_is_disabled_without_raw_token_in_error() -> None:
    service = make_service()

    assert service.remove_invalid_token('credential-a', 'offline-check') is False
    assert service.get_account('credential-a')['status'] == '异常'
    assert service.get_text_access_token() == 'credential-b'
