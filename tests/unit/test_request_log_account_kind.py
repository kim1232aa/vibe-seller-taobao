import asyncio
import json

from fastapi import FastAPI
import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app import database, request_log, request_log_repository
from app.chatgpt_core.accounts import AccountService, anonymize_token
from app.chatgpt_core.config import CoreConfig
from app.chatgpt_core.errors import InvalidAccessTokenError
from app.chatgpt_core.storage.memory import MemoryStorageBackend
from app.models.request_log import RequestLog
from app.routers import request_logs

pytestmark = pytest.mark.unit
_TOKEN = 'synthetic-account-token-for-logs'
_EMAIL = 'alice@example.com'


@pytest.fixture
async def log_store(monkeypatch, async_engine, async_db_session):
    monkeypatch.setattr(
        database,
        'async_session',
        async_sessionmaker(async_engine, expire_on_commit=False),
    )
    yield async_db_session
    await request_log.drain_pending_calls()


async def _rows(db):
    await request_log.drain_pending_calls()
    return list(await db.scalars(select(RequestLog)))


def _service(**kwargs):
    return AccountService(MemoryStorageBackend(), **kwargs)


def _import(service):
    return service.add_account_items([
        {
            'access_token': _TOKEN,
            'email': _EMAIL,
            'type': 'Plus',
            'quota': 3,
            'refresh_token': 'synthetic-refresh-secret',
            'id_token': 'synthetic-id-secret',
            'proxy': 'http://demo:synthetic-proxy-secret@proxy.example:8080',
        }
    ])


async def test_server_startup_logs_from_a_pool_created_in_a_worker(log_store):
    app = FastAPI()
    app.include_router(request_logs.router)
    async with app.router.lifespan_context(app):
        service = await asyncio.to_thread(_service)
        assert (await asyncio.to_thread(_import, service))['added'] == 1
        rows = await _rows(log_store)
    assert [row.operation for row in rows] == ['account_import']


async def test_exhausting_the_last_image_logs_the_rate_limit(log_store):
    service = _service(
        config=CoreConfig(auto_remove_rate_limited_accounts=True)
    )
    service.add_account_items([{'access_token': _TOKEN, 'quota': 1}])
    assert (
        await asyncio.to_thread(service.mark_image_result, _TOKEN, True) is None
    )
    rows = await _rows(log_store)
    limited = [row for row in rows if row.operation == 'account_rate_limited']
    assert len(limited) == 1
    assert limited[0].request_summary['quota'] == 0
    assert any(row.operation == 'account_delete' for row in rows)


async def test_events_write_account_rows_from_worker_threads(log_store):
    service = _service()
    assert (await asyncio.to_thread(_import, service))['added'] == 1
    await asyncio.to_thread(service.mark_image_failure, _TOKEN, 20)
    await asyncio.to_thread(
        service.remove_invalid_token, _TOKEN, 'image_stream'
    )
    assert (await asyncio.to_thread(service.delete_accounts, [_TOKEN]))[
        'removed'
    ] == 1

    rows = await _rows(log_store)
    assert {row.operation for row in rows} == {
        'account_import',
        'account_rate_limited',
        'account_error',
        'account_delete',
    }
    assert {row.kind for row in rows} == {'account'}
    assert {row.request_summary['account_id'] for row in rows} == {
        anonymize_token(_TOKEN),
    }
    limited = next(r for r in rows if r.operation == 'account_rate_limited')
    assert limited.request_summary['account_status'] == '限流'
    assert limited.status == 'failed'
    assert service.list_accounts() == []


async def test_account_email_and_credentials_never_reach_rows(log_store):
    _import(_service())
    (row,) = await _rows(log_store)
    assert row.request_summary['account_email'] == 'a***@e***.com'
    assert row.request_summary['account_type'] == 'Plus'
    text = json.dumps({
        col.name: getattr(row, col.name) for col in RequestLog.__table__.columns
    })
    for secret in (
        _EMAIL,
        _TOKEN,
        'synthetic-refresh-secret',
        'synthetic-id-secret',
        'synthetic-proxy-secret',
        'proxy.example',
    ):
        assert secret not in text


async def test_refresh_records_quota_and_safe_failure(log_store):
    class Backend:
        fail = False

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def get_user_info(self):
            if self.fail:
                raise RuntimeError(f'upstream echoed {_TOKEN} {_EMAIL}')
            return {'quota': 7, 'email': _EMAIL, 'status': '正常'}

    backend = Backend()
    service = _service(
        config=CoreConfig(enabled=True),
        backend_factory=lambda _: backend,
    )
    _import(service)
    assert (await asyncio.to_thread(service.refresh_accounts, [_TOKEN]))[
        'refreshed'
    ] == 1
    backend.fail = True
    result = await asyncio.to_thread(service.refresh_accounts, [_TOKEN])
    assert len(result['errors']) == 1
    rows = [
        r for r in await _rows(log_store) if r.operation == 'account_refresh'
    ]
    assert len(rows) == 2
    succeeded = next(r for r in rows if r.status == 'success')
    assert succeeded.request_summary['quota'] == 7
    failed = next(r for r in rows if r.status == 'failed')
    assert failed.error_summary == 'account_exception'
    assert _TOKEN not in json.dumps(failed.request_summary)
    assert _EMAIL not in failed.error_summary


@pytest.mark.parametrize('auto_remove', [False, True])
async def test_invalid_refresh_logs_error_before_optional_delete(
    log_store, auto_remove
):
    class Backend:
        def __enter__(self):
            raise InvalidAccessTokenError()

        def __exit__(self, *_args):
            return False

    service = _service(
        config=CoreConfig(
            enabled=True, auto_remove_invalid_accounts=auto_remove
        ),
        backend_factory=lambda _: Backend(),
    )
    _import(service)
    with pytest.raises(InvalidAccessTokenError):
        await asyncio.to_thread(service.fetch_remote_info, _TOKEN)
    rows = await _rows(log_store)
    assert any(r.operation == 'account_error' for r in rows)
    assert any(
        r.operation == 'account_refresh' and r.status == 'failed' for r in rows
    )
    assert any(r.operation == 'account_delete' for r in rows) == auto_remove


async def test_log_write_failure_does_not_interrupt_account_changes(
    log_store,
    monkeypatch,
    caplog,
):
    async def broken_write(*_args):
        raise OSError(f'disk failure {_TOKEN}')

    monkeypatch.setattr(request_log_repository, 'add_call', broken_write)
    service = _service()
    assert (await asyncio.to_thread(_import, service))['added'] == 1
    assert (await asyncio.to_thread(service.mark_image_failure, _TOKEN))[
        'status'
    ] == '限流'
    assert (await asyncio.to_thread(service.delete_accounts, [_TOKEN]))[
        'removed'
    ] == 1
    assert await _rows(log_store) == []
    assert 'Could not write gateway request log' in caplog.text
    assert _TOKEN not in caplog.text


async def test_log_prepare_failure_is_also_bypassed(
    log_store, monkeypatch, caplog
):
    def broken_enqueue(_row):
        raise OSError(f'queue failure {_TOKEN}')

    monkeypatch.setattr(request_log, '_enqueue', broken_enqueue)
    service = _service()
    assert _import(service)['added'] == 1
    assert service.delete_accounts([_TOKEN])['removed'] == 1
    assert 'Could not prepare account request log' in caplog.text
    assert _TOKEN not in caplog.text


async def test_api_filters_account_and_call_and_reads_account_detail(log_store):
    _import(_service())
    await request_log.drain_pending_calls()
    log_store.add(
        RequestLog(
            kind='call',
            started_at_ms=1,
            duration_ms=2,
            gateway='demo',
            model='image',
            operation='image_generate',
            status='success',
            request_summary={},
        )
    )
    await log_store.commit()
    app = FastAPI()
    app.include_router(request_logs.router)
    app.dependency_overrides[request_logs._human_db] = lambda: log_store
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url='http://test',
    ) as client:
        response = await client.get('/api/request-logs?kind=account')
        assert response.status_code == 200
        assert response.json()['total'] == 1
        (row,) = response.json()['items']
        assert row['kind'] == 'account'
        assert row['account_email'] == 'a***@e***.com'
        assert row['account_id'] == anonymize_token(_TOKEN)
        detail = await client.get(f'/api/request-logs/{row["id"]}')
        assert detail.status_code == 200
        assert detail.json()['request_summary']['quota'] == 3
        calls = await client.get('/api/request-logs?kind=call')
        assert [r['kind'] for r in calls.json()['items']] == ['call']
        assert (
            await client.get('/api/request-logs?kind=invalid')
        ).status_code == 422
