from __future__ import annotations

import asyncio
import base64
from collections.abc import Iterator
import json
import threading
import time
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import vision
from app.auth import require_admin
from app.chatgpt_core import maintenance
from app.chatgpt_core.accounts import AccountService, anonymize_token
from app.chatgpt_core.config import CoreConfig
from app.chatgpt_core.openai_backend_api import OpenAIBackendAPI
from app.chatgpt_core.protocol.conversation import (
    ConversationRequest,
    collect_image_outputs,
    stream_image_outputs_with_pool,
)
from app.chatgpt_core.storage.memory import MemoryStorageBackend
from app.routers import chatgpt_core as chatgpt_router

PNG_1X1 = base64.b64decode(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGA'
    'hKmMIQAAAABJRU5ErkJggg=='
)


class _FakeEmptySession:
    def __init__(self) -> None:
        self.headers: dict[str, str] = {}

    def close(self) -> None:
        pass


class _PoolBackend:
    def __init__(
        self,
        access_token: str,
        *,
        error: Exception | None = None,
        quota_after: int | None = None,
    ) -> None:
        self.access_token = access_token
        self.error = error
        self.quota_after = quota_after

    def stream_conversation(self, **kwargs: Any) -> Iterator[str]:
        if self.error is not None:
            raise self.error
        yield json.dumps({
            'conversation_id': f'conv-{self.access_token}',
            'v': {
                'message': {
                    'id': f'msg-{self.access_token}',
                    'author': {'role': 'tool'},
                    'metadata': {'async_task_type': 'image_gen'},
                    'content': {
                        'content_type': 'multimodal_text',
                        'parts': [
                            {
                                'content_type': 'image_asset_pointer',
                                'asset_pointer': 'file-service://img-1',
                            }
                        ],
                    },
                },
            },
        })
        yield '[DONE]'

    def resolve_conversation_image_urls(self, *args: Any) -> list[str]:
        return ['memory://img-1']

    def download_image_bytes(self, urls: list[str]) -> list[bytes]:
        return [PNG_1X1]

    def get_current_node(self, conversation_id: str) -> str:
        return f'msg-{self.access_token}'

    def get_user_info(self) -> dict[str, Any]:
        quota = 0 if self.quota_after is None else self.quota_after
        return {
            'email': f'{self.access_token}@example.com',
            'user_id': f'uid-{self.access_token}',
            'type': 'Plus',
            'quota': quota,
            'image_quota_unknown': False,
            'limits_progress': [],
            'default_model_slug': 'auto',
            'restore_at': None,
            'status': '正常' if quota > 0 else '限流',
        }

    def close(self) -> None:
        pass

    def __enter__(self) -> _PoolBackend:
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        pass


def _make_pool(
    accounts_data: list[dict[str, Any]],
    *,
    now: list[float] | None = None,
    config: CoreConfig | None = None,
) -> AccountService:
    clock = now or [1000.0]
    cfg = config or CoreConfig(enabled=True, default_cooldown_seconds=120.0)
    service = AccountService(
        MemoryStorageBackend(),
        config=cfg,
        clock=lambda: clock[0],
    )
    service.add_account_items(accounts_data)
    return service


def test_rate_limit_429_triggers_mark_image_failure_and_rotates() -> None:
    now = [1000.0]
    accounts = _make_pool(
        [
            {'access_token': 'cred-a', 'quota': 3},
            {'access_token': 'cred-b', 'quota': 3},
        ],
        now=now,
    )
    calls: list[str] = []

    def factory(token: str) -> _PoolBackend:
        calls.append(token)
        if token == 'cred-a':
            return _PoolBackend(
                token,
                error=RuntimeError(
                    'auth failed: status=429, body={"retry_after": 45}'
                ),
            )
        return _PoolBackend(token)

    result = collect_image_outputs(
        stream_image_outputs_with_pool(
            ConversationRequest(
                model='gpt-image-2',
                prompt='draw',
                persist_result=False,
            ),
            accounts=accounts,
            backend_factory=factory,
        )
    )
    assert len(result['data']) == 1
    assert calls == ['cred-a', 'cred-b']
    limited = accounts.get_account('cred-a')
    assert limited is not None
    assert limited['status'] == '限流'
    assert limited['restore_at'] == 1045.0
    assert limited['fail'] == 1


def test_expired_zero_quota_account_marked_pending_refresh_not_normal() -> None:
    now = [1000.0]
    accounts = _make_pool(
        [
            {
                'access_token': 'cred-a',
                'quota': 0,
                'image_quota_unknown': False,
                'status': '限流',
                'restore_at': 1030.0,
            }
        ],
        now=now,
    )
    now[0] = 1031.0
    account = accounts.get_account('cred-a')
    assert account is not None
    assert account['status'] == '待刷新'
    assert account['needs_refresh'] is True
    assert account['restore_at'] is None
    assert accounts._is_image_account_available(account) is False
    assert 'cred-a' in accounts.list_limited_tokens()


def test_maintenance_refresh_limited_accounts_recovers_before_restore() -> None:
    now = [1000.0]
    refreshed_tokens: list[str] = []
    accounts = _make_pool(
        [
            {
                'access_token': 'cred-a',
                'quota': 0,
                'image_quota_unknown': False,
                'status': '限流',
                'restore_at': 1030.0,
            }
        ],
        now=now,
    )

    def factory(token: str) -> _PoolBackend:
        refreshed_tokens.append(token)
        return _PoolBackend(token, quota_after=5)

    accounts.backend_factory = factory
    now[0] = 1031.0
    summary = maintenance.refresh_limited_accounts(accounts)
    assert refreshed_tokens == ['cred-a']
    assert summary['refreshed'] == 1
    recovered = accounts.get_account('cred-a')
    assert recovered is not None
    assert recovered['status'] == '正常'
    assert recovered['quota'] == 5
    assert recovered['needs_refresh'] is False
    assert accounts.get_local_image_access_token() == 'cred-a'


def test_maintenance_refresh_keeps_still_zero_quota_unavailable() -> None:
    now = [1000.0]
    accounts = _make_pool(
        [
            {
                'access_token': 'cred-a',
                'quota': 0,
                'image_quota_unknown': False,
                'status': '限流',
                'restore_at': 1030.0,
            }
        ],
        now=now,
    )
    accounts.backend_factory = lambda tok: _PoolBackend(tok, quota_after=0)
    now[0] = 1031.0
    summary = maintenance.refresh_limited_accounts(accounts)
    assert summary['refreshed'] == 1
    still_limited = accounts.get_account('cred-a')
    assert still_limited is not None
    assert still_limited['status'] == '限流'
    assert still_limited['quota'] == 0
    assert accounts._is_image_account_available(still_limited) is False


def test_stream_image_outputs_with_pool_waits_for_slot_release() -> None:
    accounts = _make_pool(
        [{'access_token': 'cred-a', 'quota': 3}],
        config=CoreConfig(enabled=True, image_account_concurrency=1),
    )
    held = accounts.get_local_image_access_token()
    assert held == 'cred-a'

    def release_soon() -> None:
        time.sleep(0.05)
        accounts.release_image_slot(held)

    releaser = threading.Thread(target=release_soon)
    releaser.start()
    result = collect_image_outputs(
        stream_image_outputs_with_pool(
            ConversationRequest(
                model='gpt-image-2',
                prompt='draw',
                persist_result=False,
            ),
            accounts=accounts,
            backend_factory=lambda tok: _PoolBackend(tok),
        )
    )
    releaser.join(timeout=2.0)
    assert len(result['data']) == 1


def test_list_public_accounts_whitelist_blocks_fingerprint_and_secrets() -> (
    None
):
    accounts = _make_pool([
        {
            'access_token': 'cred-secret',
            'refresh_token': 'ref-secret',
            'id_token': 'id-secret',
            'password': 'pw-secret',
            'mailbox': {'addr': 'box@example.com'},
            'proxy': 'http://u:p@127.0.0.1:8888',
            'proxy_enabled': True,
            'fp': {'user-agent': 'secret-ua'},
            'oai-device-id': 'dev-123',
            'oai-session-id': 'sess-456',
            'user-agent': 'custom-ua',
            'impersonate': 'chrome120',
            'sec-ch-ua': '"Custom"',
            'sec-ch-ua-mobile': '?0',
            'sec-ch-ua-platform': '"macOS"',
            'extra_unknown': 'leak-me',
            'type': 'Plus',
            'quota': 5,
        }
    ])
    public = accounts.list_public_accounts()
    assert len(public) == 1
    item = public[0]
    for hidden in (
        'access_token',
        'refresh_token',
        'id_token',
        'password',
        'mailbox',
        'proxy',
        'fp',
        'oai-device-id',
        'oai-session-id',
        'user-agent',
        'impersonate',
        'sec-ch-ua',
        'sec-ch-ua-mobile',
        'sec-ch-ua-platform',
        'extra_unknown',
    ):
        assert hidden not in item
    assert item['token_id'].startswith('token:')
    assert item['proxy_enabled'] is True
    assert item['quota'] == 5

    backend = OpenAIBackendAPI(
        'cred-secret',
        config=CoreConfig(enabled=True),
        accounts=accounts,
        session=_FakeEmptySession(),
    )
    assert backend.device_id == 'dev-123'
    assert backend.session_id == 'sess-456'
    assert backend.user_agent == 'custom-ua'


def test_maintenance_respects_rate_limit_backoff_and_confidence_status(
    tmp_path,
) -> None:
    now = [1000.0]
    refreshed: list[str] = []

    def make_jwt(exp: int) -> str:
        hdr = base64.urlsafe_b64encode(b'{"alg":"none"}').decode().rstrip('=')
        body = (
            base64
            .urlsafe_b64encode(
                json.dumps({'exp': exp, 'email': 'u@example.com'}).encode()
            )
            .decode()
            .rstrip('=')
        )
        return f'{hdr}.{body}.sig'

    valid_tok = make_jwt(9999999999)
    expired_tok = make_jwt(500)
    accounts = _make_pool(
        [
            {'access_token': valid_tok, 'type': 'Plus', 'quota': 3},
            {'access_token': expired_tok, 'type': 'Plus', 'quota': 3},
            {
                'access_token': 'cred-cooling',
                'type': 'Plus',
                'quota': 0,
                'status': '限流',
                'restore_at': 1200.0,
            },
        ],
        now=now,
    )

    # Both numeric and ISO cooldown timestamps must compare as epoch floats.
    accounts.update_account(
        'cred-cooling',
        {
            'restore_at': '1970-01-01T00:20:00Z',
        },
    )
    snap = {a['token_id']: a for a in accounts.list_public_accounts()}
    assert 'cred-cooling' not in accounts.list_limited_tokens()
    assert (
        snap[anonymize_token('cred-cooling')]['status_confidence'] == 'cooldown'
    )

    # Unrefreshed valid_tok is unverified; expired_tok is stale
    snap = {a['token_id']: a for a in accounts.list_public_accounts()}
    assert snap[anonymize_token(valid_tok)]['status_confidence'] == 'unverified'
    assert snap[anonymize_token(expired_tok)]['status_confidence'] == 'stale'
    assert (
        snap[anonymize_token('cred-cooling')]['status_confidence'] == 'cooldown'
    )
    accounts.update_account('cred-cooling', {'restore_at': 1200.0})

    # Successful refresh verifies confidence and sets health_status='alive'
    accounts.backend_factory = lambda tok: (
        refreshed.append(tok) or _PoolBackend(tok, quota_after=4)
    )
    accounts.fetch_remote_info(valid_tok, 'manual_check')
    verified_row = accounts.get_account(valid_tok)
    assert verified_row['health_status'] == 'alive'
    snap2 = {a['token_id']: a for a in accounts.list_public_accounts()}
    assert snap2[anonymize_token(valid_tok)]['status_confidence'] == 'verified'

    # Still inside backoff -> refresh_limited_accounts skips cred-cooling
    refreshed.clear()
    summary_early = maintenance.refresh_limited_accounts(accounts)
    assert summary_early['refreshed'] == 0
    assert refreshed == []

    # After backoff expires AND upstream returns 429 during refresh -> backs off again
    now[0] = 1205.0
    assert 'cred-cooling' in accounts.list_limited_tokens()

    class _429Backend(_PoolBackend):
        def get_user_info(self) -> dict[str, Any]:
            raise RuntimeError('status=429, retry_after=90')

    accounts.backend_factory = lambda tok: _429Backend(tok)
    res_429 = maintenance.refresh_limited_accounts(accounts)
    assert len(res_429['errors']) == 1
    backed_off = accounts.get_account('cred-cooling')
    assert backed_off is not None
    assert backed_off['status'] == '限流'
    assert backed_off['restore_at'] == 1295.0


def test_maintenance_router_lifecycle_starts_once_on_enable_and_stops_on_disable(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(vision, 'VISION_CONFIG_PATH', tmp_path / 'vision.json')
    monkeypatch.setenv('CHATGPT_CORE_DATA_DIR', str(tmp_path / 'pool'))
    monkeypatch.delenv('CHATGPT_CORE_ENABLED', raising=False)
    chatgpt_router.set_runtime(None)
    maintenance.maintenance_controller.stop()

    start_calls: list[tuple[int, int]] = []
    stop_calls: list[int] = []
    real_start = maintenance.start_maintenance_watchers

    def spy_start(accounts, stop_event=None, **kwargs):
        start_calls.append((
            accounts.config.refresh_account_interval_minutes,
            accounts.config.abnormal_account_cleanup_interval_minutes,
        ))
        ev, threads = real_start(
            accounts,
            stop_event=stop_event,
            on_limited=lambda _a: {'refreshed': 0, 'errors': []},
            on_abnormal=lambda _a: 0,
        )
        return ev, threads

    monkeypatch.setattr(maintenance, 'start_maintenance_watchers', spy_start)
    real_stop = maintenance.maintenance_controller.stop

    def spy_stop():
        stop_calls.append(1)
        return real_stop()

    monkeypatch.setattr(maintenance.maintenance_controller, 'stop', spy_stop)

    app = FastAPI()
    app.include_router(chatgpt_router.router)
    app.dependency_overrides[require_admin] = lambda: {'role': 'admin'}

    try:
        with TestClient(app) as client:
            # Disabled at boot -> never starts watchers
            assert start_calls == []
            assert (
                client.get('/api/chatgpt-core/status').json()[
                    'maintenance_running'
                ]
                is False
            )

            # Enable over HTTP -> starts exactly ONE set of watchers
            res_enable = client.post(
                '/api/chatgpt-core/config',
                json={
                    'enabled': True,
                    'refresh_account_interval_minutes': 5,
                    'abnormal_account_cleanup_interval_minutes': 10,
                },
            )
            assert res_enable.status_code == 200
            assert res_enable.json()['maintenance_running'] is True
            assert start_calls == [(5, 10)]
            assert (
                maintenance.maintenance_controller.status()['running'] is True
            )

            # Saving same settings again does NOT start a second watcher
            asyncio.run(
                chatgpt_router.save_config({
                    'enabled': True,
                    'refresh_account_interval_minutes': 5,
                    'abnormal_account_cleanup_interval_minutes': 10,
                })
            )
            assert len(start_calls) == 1

            # Adjusting interval restarts once with new interval
            asyncio.run(
                chatgpt_router.save_config({
                    'enabled': True,
                    'refresh_account_interval_minutes': 2,
                })
            )
            assert start_calls == [(5, 10), (2, 10)]
            assert (
                maintenance.maintenance_controller.status()['running'] is True
            )

            # Disabling stops maintenance cleanly
            res_disable = client.post(
                '/api/chatgpt-core/config',
                json={'enabled': False},
            )
            assert res_disable.status_code == 200
            assert res_disable.json()['maintenance_running'] is False
            assert (
                maintenance.maintenance_controller.status()['running'] is False
            )
            assert len(stop_calls) >= 1
        # Lifespan exit also ensures stopped
        assert maintenance.maintenance_controller.status()['running'] is False
    finally:
        chatgpt_router.set_runtime(None)
        real_stop()


def test_cleanup_abnormal_accounts_respects_toggle_and_inflight() -> None:
    pool_off = _make_pool(
        [
            {
                'access_token': 'bad-idle',
                'status': '异常',
                'quota': 0,
                'health_status': 'deactivated',
            },
        ],
        config=CoreConfig(enabled=True, auto_remove_invalid_accounts=False),
    )
    assert maintenance.cleanup_abnormal_accounts(pool_off) == 0
    assert pool_off.get_account('bad-idle') is not None

    pool_on = _make_pool(
        [
            {
                'access_token': 'bad-idle',
                'status': '异常',
                'quota': 0,
                'health_status': 'deactivated',
            },
            {
                'access_token': 'bad-inflight',
                'status': '异常',
                'quota': 0,
                'health_status': 'deactivated',
            },
            {
                'access_token': 'bad-unverified',
                'status': '异常',
                'quota': 0,
            },
        ],
        config=CoreConfig(enabled=True, auto_remove_invalid_accounts=True),
    )
    pool_on._image_inflight['bad-inflight'] = 1
    assert maintenance.cleanup_abnormal_accounts(pool_on) == 1
    assert pool_on.get_account('bad-idle') is None
    assert pool_on.get_account('bad-inflight') is not None
    assert pool_on.get_account('bad-unverified') is not None
