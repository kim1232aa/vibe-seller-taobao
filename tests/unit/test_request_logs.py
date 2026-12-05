import asyncio
from datetime import UTC, datetime
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app import database, request_log, request_log_repository, vision
from app.auth import create_token
from app.config import DEFAULT_USER_ID
from app.models.app_settings import AppSettings
from app.models.request_log import RequestLog
from app.models.user import User
from app.password import hash_password

pytestmark = pytest.mark.unit

_LOGS = '/api/request-logs'
_KEY = 'synthetic-gateway-key-4578'
_MODEL = 'demo/image-model'


@pytest.fixture(autouse=True)
def _isolated_gateway(monkeypatch, tmp_path, async_engine):
    monkeypatch.setattr(vision, 'VISION_CONFIG_PATH', tmp_path / 'vision.json')
    monkeypatch.delenv('VISION_FAKE', raising=False)
    monkeypatch.setattr(
        database, 'async_session',
        async_sessionmaker(async_engine, expire_on_commit=False),
    )
    monkeypatch.setattr(vision, 'get_image_providers', lambda: [
        {'id': 'demo-edge', 'base_url': 'https://gateway.example',
         'api_key': _KEY},
    ])


@pytest.fixture
async def admin_client(async_client, test_user, async_db_session):
    password = 'synthetic-test-password'
    test_user.role = 'admin'
    test_user.password_hash = await asyncio.to_thread(hash_password, password)
    async_db_session.add(AppSettings(key='auth_required', value='true'))
    await async_db_session.commit()
    result = await async_client.post('/api/auth/login', json={
        'identifier': test_user.username, 'password': password,
    })
    assert result.status_code == 200
    return async_client


async def _generate(tmp_path, handler, **kwargs):
    args = {
        'prompt': 'Draw a sample item', 'model': f'demo-edge:{_MODEL}',
        'reference_images': [], 'task_dir': tmp_path, 'provider': 'magpie',
    }
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
        return await vision.generate_image(client=c, **(args | kwargs))


async def _logged_rows(client):
    await request_log.drain_pending_calls()
    response = await client.get(_LOGS)
    assert response.status_code == 200
    return response.json()['items']


async def test_unified_image_success_is_visible_in_list_and_detail(
    admin_client, tmp_path
):
    def upstream(request):
        assert request.url.path == '/v1/images/generations'
        assert request.headers['authorization'] == f'Bearer {_KEY}'
        return httpx.Response(200, json={'data': [{'b64_json': 'UE5H'}]})

    assert await _generate(tmp_path, upstream) == b'PNG'
    first = await admin_client.get(_LOGS)
    assert first.status_code == 200
    (row,) = await _logged_rows(admin_client)
    assert row['kind'] == 'call'
    assert row['gateway'] == 'demo-edge'
    assert row['model'] == _MODEL
    assert row['operation'] == 'image_generate'
    assert row['status'] == 'success'
    assert row['http_status'] == 200
    assert row['error_summary'] is None
    assert row['duration_ms'] >= 0
    assert row['time_zone'] == 'Asia/Shanghai'
    assert row['started_at'].endswith('+08:00')
    assert 'request_summary' not in row
    detail = await admin_client.get(f'{_LOGS}/{row["id"]}')
    assert detail.status_code == 200
    assert detail.headers['cache-control'] == 'no-store'
    assert detail.json()['request_summary'] == {
        'prompt_chars': 18, 'reference_count': 0, 'size': None,
        'prompt_truncated': False,
    }


async def test_failed_call_drops_credentials_from_storage_and_api(
    admin_client, async_db_session, tmp_path,
):
    prompt = f'Authorization: Bearer {_KEY} token=unknown-secret ' + 'x' * 1500
    ref = 'https://assets.example/ref.png?access_token=signed-ref-secret'

    def upstream(request):
        return httpx.Response(403, json={
            'error': {'message': f'Authorization: Bearer {_KEY}',
                      'api_key': _KEY, 'access_token': 'upstream-secret'},
        })

    with pytest.raises(RuntimeError, match='HTTP 403'):
        await _generate(
            tmp_path, upstream, prompt=prompt, reference_images=[ref],
            model=f'demo-edge:demo/{_KEY}',
        )
    assert (await admin_client.get(_LOGS)).status_code == 200

    (row,) = await _logged_rows(admin_client)
    assert row['model'] == '[redacted]'
    assert row['status'] == 'failed'
    assert row['error_summary'] == 'authentication'
    assert row['http_status'] == 403
    detail = await admin_client.get(f'{_LOGS}/{row["id"]}')
    assert detail.json()['request_summary'] == {
        'prompt_chars': 1000, 'reference_count': 1, 'size': None,
        'prompt_truncated': True,
    }
    stored = (await async_db_session.scalars(select(RequestLog))).one()
    db_text = json.dumps({
        column.name: getattr(stored, column.name)
        for column in RequestLog.__table__.columns
    })
    for text in (db_text, detail.text):
        for secret in (
            _KEY, 'Bearer ', 'unknown-secret', 'signed-ref-secret',
            'upstream-secret', ref, 'x' * 120,
        ):
            assert secret not in text


async def test_birdsun_retry_records_each_actual_request(
    admin_client, tmp_path, monkeypatch
):
    monkeypatch.setattr(vision, 'get_birdsun_api_keys', lambda: [
        'demo-birdsun-1', 'demo-birdsun-2',
    ])
    monkeypatch.setattr(
        vision, 'get_birdsun_base', lambda: 'https://birdsun.example/v1'
    )
    statuses = iter((429, 200))

    def upstream(request):
        assert request.url.path == '/v1/images/generations'
        status = next(statuses)
        payload = ({'error': {'message': 'Rate limit'}} if status == 429
                   else {'data': [{'b64_json': 'UE5H'}]})
        return httpx.Response(status, json=payload)

    assert await _generate(
        tmp_path, upstream, model=_MODEL, provider='birdsun'
    ) == b'PNG'
    assert (await admin_client.get(_LOGS)).status_code == 200
    rows = await _logged_rows(admin_client)
    assert len(rows) == 2
    by_status = {row['status']: row for row in rows}
    assert by_status['failed']['error_summary'] == 'rate_limited'
    assert by_status['success']['http_status'] == 200
    assert {row['gateway'] for row in rows} == {'birdsun.example'}


async def test_gemini_fallback_keeps_distinct_rows(admin_client, tmp_path):
    model = 'gemini-3-pro-image-preview'

    def upstream(request):
        if request.url.path.startswith('/v1beta/models/'):
            return httpx.Response(404, json={'error': 'Unsupported'})
        assert request.url.path == '/v1/images/generations'
        return httpx.Response(200, json={'data': [{'b64_json': 'UE5H'}]})

    assert await _generate(
        tmp_path, upstream, model=f'demo-edge:{model}'
    ) == b'PNG'
    assert (await admin_client.get(_LOGS)).status_code == 200
    rows = await _logged_rows(admin_client)
    assert len(rows) == 2
    assert {(r['operation'], r['http_status']) for r in rows} == {
        ('model_generate', 404), ('image_generate', 200),
    }
    assert {row['gateway'] for row in rows} == {'demo-edge'}
    assert {row['model'] for row in rows} == {model}


async def test_kie_upload_and_create_are_logged_without_poll_or_image_bytes(
    admin_client, tmp_path, monkeypatch
):
    monkeypatch.setattr(vision, 'get_kie_api_key', lambda: _KEY)
    monkeypatch.setattr(vision, 'asyncio', SimpleNamespace(
        to_thread=asyncio.to_thread, sleep=AsyncMock(),
    ))
    (tmp_path / 'sample.png').write_bytes(b'fake-image-content')
    model = 'gpt-image-2-5-2k'

    def upstream(request):
        match request.url.path:
            case '/api/file-base64-upload':
                return httpx.Response(200, json={'data': {
                    'url': 'https://images.example/sample.png?key=upload-key',
                }})
            case '/api/v1/jobs/createTask':
                return httpx.Response(200, json={'data': {'taskId': 'demo'}})
            case '/api/v1/jobs/recordInfo':
                return httpx.Response(200, json={'data': {
                    'state': 'success',
                    'resultJson': '{"resultUrls":["https://images.example/out"]}',
                }})
            case '/out':
                return httpx.Response(200, content=b'PNG')
            case _:
                pytest.fail(f'unexpected gateway path {request.url.path}')

    client_type = httpx.AsyncClient
    monkeypatch.setattr(vision.httpx, 'AsyncClient', lambda **opts: client_type(
        transport=httpx.MockTransport(upstream), **opts,
    ))
    assert await vision.generate_image(
        prompt='Draw a sample item', model=model, task_dir=tmp_path,
        reference_images=['sample.png'], provider='kie',
    ) == b'PNG'
    assert (await admin_client.get(_LOGS)).status_code == 200
    rows = await _logged_rows(admin_client)
    assert len(rows) == 2
    assert {(r['operation'], r['model'], r['status']) for r in rows} == {
        ('image_upload', model, 'success'), ('image_create', model, 'success'),
    }
    assert {r['gateway'] for r in rows} == {'kie.ai'}
    for row in rows:
        detail = await admin_client.get(f'{_LOGS}/{row["id"]}')
        assert detail.json()['request_summary']['reference_count'] == 1
        assert 'sample.png' not in detail.text
        assert 'upload-key' not in detail.text


async def test_transport_timeout_keeps_the_original_error(
    admin_client, tmp_path
):
    original = httpx.ReadTimeout('synthetic timeout with private text')

    def upstream(request):
        raise original

    with pytest.raises(httpx.ReadTimeout) as caught:
        await _generate(tmp_path, upstream)
    assert caught.value is original
    assert (await admin_client.get(_LOGS)).status_code == 200
    (row,) = await _logged_rows(admin_client)
    assert row['error_summary'] == 'timeout'
    assert row['http_status'] is None


async def test_write_failure_is_off_the_generation_path(
    admin_client, tmp_path, monkeypatch, caplog,
):
    assert (await admin_client.get(_LOGS)).status_code == 200
    writing = asyncio.Event()
    release = asyncio.Event()

    async def broken_write(*args, **kwargs):
        writing.set()
        await release.wait()
        raise OSError(f'cannot persist: {_KEY}')

    monkeypatch.setattr(request_log_repository, 'add_call', broken_write)

    def upstream(request):
        return httpx.Response(200, json={'data': [{'b64_json': 'UE5H'}]})

    generation = asyncio.create_task(_generate(tmp_path, upstream))
    started_writing = asyncio.create_task(writing.wait())
    try:
        done, _ = await asyncio.wait(
            (generation, started_writing), return_when=asyncio.FIRST_COMPLETED
        )
        assert generation in done
        assert await generation == b'PNG'
    finally:
        release.set()
        await generation
        started_writing.cancel()
        await asyncio.gather(started_writing, return_exceptions=True)
        await request_log.drain_pending_calls()
    assert 'Could not write gateway request log' in caplog.text
    assert _KEY not in caplog.text
    assert (await admin_client.get(_LOGS)).json()['items'] == []


async def test_list_filters_paginate_and_use_shanghai_day(
    admin_client, async_db_session
):
    first = await admin_client.get(_LOGS)
    assert first.status_code == 200
    assert first.json()['items'] == []

    for ident, instant, model, status in (
        ('just-before', datetime(2026, 2, 1, 15, 59, tzinfo=UTC),
         'demo/image', 'failed'),
        ('start', datetime(2026, 2, 1, 16, tzinfo=UTC),
         'demo/image', 'failed'),
        ('latest', datetime(2026, 2, 2, 1, tzinfo=UTC),
         'demo/image_alt', 'failed'),
        ('healthy', datetime(2026, 2, 2, 2, tzinfo=UTC),
         'demo/image', 'success'),
        ('other-model', datetime(2026, 2, 2, 3, tzinfo=UTC),
         'demo/other', 'failed'),
        ('next-day', datetime(2026, 2, 2, 16, tzinfo=UTC),
         'demo/image', 'failed'),
    ):
        async_db_session.add(RequestLog(
            id=ident, started_at_ms=int(instant.timestamp() * 1000),
            kind='call', operation='image_generate', gateway='demo-edge',
            model=model, status=status, duration_ms=4,
            request_summary={'reference_count': 0},
        ))
    await async_db_session.commit()
    params = {
        'status': 'failed', 'model': 'DEMO/Image', 'page_size': 1,
        'start_date': '2026-02-02', 'end_date': '2026-02-02',
    }
    response = await admin_client.get(_LOGS, params=params)
    assert response.headers['cache-control'] == 'no-store'
    assert response.json()['total'] == 2
    assert response.json()['items'][0]['id'] == 'latest'
    response = await admin_client.get(_LOGS, params=params | {'page': 2})
    assert response.json()['items'][0]['id'] == 'start'
    assert response.json()['items'][0]['started_at'].startswith('2026-02-02T00:00')
    response = await admin_client.get(_LOGS, params=params | {'model': '%'})
    assert response.json()['items'] == []
    response = await admin_client.get(_LOGS, params=params | {
        'start_date': '2026-02-03',
    })
    assert response.status_code == 422
    assert (await admin_client.get(f'{_LOGS}/missing')).status_code == 404


@pytest.mark.parametrize('path', [_LOGS, f'{_LOGS}/missing'])
async def test_members_and_machine_credentials_cannot_read(
    authenticated_client, test_user, async_db_session, path
):
    assert (await authenticated_client.get(path)).status_code == 403
    test_user.role = 'admin'
    await async_db_session.commit()
    token = create_token(test_user.id, 'admin')
    authenticated_client.cookies.set('auth_token', token)
    bearer = {'Authorization': f'Bearer {token}'}
    assert (await authenticated_client.get(path, headers=bearer)).status_code == 403
    authenticated_client.cookies.set(
        'auth_token', create_token(test_user.id, 'ai_bot'),
    )
    assert (await authenticated_client.get(path)).status_code == 403
    authenticated_client.cookies.set('auth_token', 'vst_synthetic-only')
    assert (await authenticated_client.get(path)).status_code == 403


async def test_default_admin_without_browser_login_cannot_read(
    async_client, async_db_session, test_user
):
    async_db_session.add(User(
        id=DEFAULT_USER_ID, username='demo-admin', email='admin@example.com',
        password_hash=test_user.password_hash, role='admin', is_active=True,
        created_at=datetime.now(UTC).isoformat(),
    ))
    await async_db_session.commit()
    assert (await async_client.get(_LOGS)).status_code == 403
    assert (await async_client.post('/api/auth/refresh')).status_code == 200
    assert (await async_client.get(_LOGS)).status_code == 403
    async_client.cookies.clear()
    async_db_session.add(AppSettings(key='auth_required', value='true'))
    await async_db_session.commit()
    assert (await async_client.get(_LOGS)).status_code == 401


async def test_user_login_can_refresh_request_logs_access(admin_client):
    assert (await admin_client.get(_LOGS)).status_code == 200
    assert (await admin_client.post('/api/auth/refresh')).status_code == 200
    assert (await admin_client.get(_LOGS)).status_code == 200


async def test_admin_service_cookie_cannot_be_upgraded(
    admin_client, test_user,
):
    service = create_token(test_user.id, 'admin')
    admin_client.cookies.set('auth_token', service)
    assert (await admin_client.get(_LOGS)).status_code == 403
    assert (await admin_client.post('/api/auth/refresh')).status_code == 200
    assert (await admin_client.get(_LOGS)).status_code == 403
