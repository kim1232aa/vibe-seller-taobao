"""Unit tests for background 3:4 inventory scan jobs, >50-page scans & resume."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
import json
from typing import Any
from uuid import uuid4

from httpx import ASGITransport, AsyncClient
import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.auth import create_token
from app.database import get_db
from app.main import app
from app.main_3_4.mtop_scan_transport import MtopScanTransport
from app.main_3_4.persistence import Main34ScanJob
from app.main_3_4.scan_jobs import (
    ScanJobManager,
    ScanJobStatus,
)
from app.main_3_4.scan_transport import (
    ScanCheckpoint,
    load_scan_checkpoint,
    save_scan_checkpoint,
)
from app.material_center import qianniu_sync
from app.models.base import Base
from app.models.main_3_4 import Main34Item
from app.models.user import User
from app.routers import main_3_4_scan_jobs
from tests.unit.test_main_3_4_wiring_helpers import (
    dep_overrides,
    isolate_env_and_network as isolate_env_and_network,
    mk_store,
    ws_dir as ws_dir,
)

pytestmark = pytest.mark.unit


def _row(item_id: str, title: str) -> dict[str, Any]:
    return {
        'itemId': item_id,
        'catId': '50010850',
        'disabled': False,
        'itemDesc': {'desc': [{'text': title}, {'text': f'ID:{item_id}'}]},
        'images': {
            'value': [{'url': '//img.alicdn.com/sq.jpg_320x320q80_.webp'}]
        },
        'operator_m': {},
    }


def _mtop_ok(rows: list[dict[str, Any]], *, page: int, size: int, total: int):
    return {
        'ret': ['SUCCESS::调用成功'],
        'data': {
            'result': json.dumps({
                'success': True,
                'data': {
                    'pagination': {
                        'current': page,
                        'pageSize': size,
                        'total': total,
                    },
                    'table': {'dataSource': rows},
                },
            })
        },
    }


class _AsyncScriptedExecutor:
    def __init__(self, handler):
        self._handler = handler
        self.calls: list[tuple[str, int]] = []

    async def call_async(self, data_dict):
        jb = json.loads(data_dict['jsonBody'])
        tab = jb['tab']
        page = jb['pagination']['current']
        self.calls.append((tab, page))
        res = self._handler(tab, page)
        if asyncio.iscoroutine(res):
            return await res
        return res


@pytest_asyncio.fixture
async def scan_job_env(tmp_path, monkeypatch):
    engine = create_async_engine(
        f'sqlite+aiosqlite:///{tmp_path / "scan_jobs.db"}', echo=False
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(
        engine, class_=AsyncSession, expire_on_commit=False
    )
    monkeypatch.setattr(main_3_4_scan_jobs, 'async_session', session_factory)
    if hasattr(app.state, 'main_3_4_scan_jobs'):
        delattr(app.state, 'main_3_4_scan_jobs')

    async def _get_db():
        session = session_factory()
        try:
            yield session
        finally:
            await session.close()

    app.dependency_overrides[get_db] = _get_db
    async with session_factory() as db:
        user = User(
            id=str(uuid4()),
            username='scanuser',
            email='scan@example.test',
            password_hash='$2b$12$test_hash',
            role='user',
            is_active=True,
            created_at=datetime.now(UTC).isoformat(),
        )
        db.add(user)
        await db.commit()
        await db.refresh(user)
        token = create_token(user.id, 'user')
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url='http://test'
        ) as client:
            client.cookies.set('auth_token', token)
            yield client, session_factory
    mgr = getattr(app.state, 'main_3_4_scan_jobs', None)
    if mgr is not None:
        await mgr.stop()
        delattr(app.state, 'main_3_4_scan_jobs')
    app.dependency_overrides.pop(get_db, None)
    await engine.dispose()


async def _wait_for_job_done(
    client: AsyncClient, store_id: str, job_id: str, *, timeout: float = 5.0
) -> dict[str, Any]:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        resp = await client.get(
            f'/api/stores/{store_id}/main-3-4/scan-jobs/{job_id}'
        )
        assert resp.status_code == 200
        data = resp.json()
        if data['status'] not in ('queued', 'running'):
            return data
        await asyncio.sleep(0.02)
    raise AssertionError(f'Scan job {job_id} did not finish within {timeout}s')


def _material_video_row(item_id: str, entries: list | None) -> dict:
    material = []
    if entries is not None:
        video = {
            'name': 'itemVideo',
            'defaultValue': {'materialGroup': [{'list': entries}]},
        }
        material.append({'formVOList': [{'form': {'items': [video]}}]})
    return {'itemId': item_id, 'material': material}


@pytest.mark.parametrize(
    ('endpoint', 'blocked_page'),
    [('scan', None), ('scan-jobs', None), ('scan-jobs', 3)],
)
async def test_store_scan_updates_only_observed_video_status(
    scan_job_env, ws_dir, monkeypatch, endpoint, blocked_page
):
    client, sessions = scan_job_env
    missing_id, unread_id, present_id = (
        '100000000001',
        '100000000002',
        '100000000003',
    )
    async with sessions() as db:
        store_id = (await mk_store(db, name='acme-video-scan')).id
        other_id = (await mk_store(db, name='acme-other-store')).id
        db.add_all([
            Main34Item(
                store_id=store_id, item_id=unread_id, video_status='present'
            ),
            Main34Item(
                store_id=other_id, item_id=missing_id, video_status='present'
            ),
        ])
        await db.commit()

    manager = object()
    material_calls = []
    material_rows = [
        _material_video_row(missing_id, []),
        _material_video_row(unread_id, None),
        _material_video_row(present_id, [{'bizId': '9001'}]),
    ]
    expected = {
        missing_id: 'missing',
        unread_id: 'present',
        present_id: 'unknown' if blocked_page else 'present',
    }

    async def material_query(store, browser_manager, query, data):
        assert store.id == store_id
        assert browser_manager is manager
        assert query is qianniu_sync.MaterialQuery.MATERIALS
        assert data['code'] == 'sellerMaterialDataListV2'
        page = data['currentPage']
        material_calls.append(page)
        if page == blocked_page:
            return {'error': 'human_required'}
        return {
            'status': 200,
            'body': {
                'currentPage': page,
                'pageSize': 1,
                'total': len(material_rows),
                'dataSource': [material_rows[page - 1]],
            },
        }

    monkeypatch.setattr(qianniu_sync, 'fetch_material_query', material_query)
    rows = [_row(item_id, f'Item {item_id}') for item_id in expected]

    def inventory_page(tab, page):
        entries = [] if tab == 'in_stock_sucai' else rows
        return _mtop_ok(entries, page=page, size=20, total=len(entries))

    executor = _AsyncScriptedExecutor(inventory_page)
    prefix = f'/api/stores/{store_id}/main-3-4'
    with dep_overrides(
        get_browser_manager=lambda: manager,
        get_mtop_scan_transport=lambda: MtopScanTransport(executor=executor),
    ):
        response = await client.post(
            f'{prefix}/{endpoint}', json={'mode': 'mtop'}
        )
        if endpoint == 'scan-jobs':
            assert response.status_code == 202, response.text
            job = await _wait_for_job_done(
                client, store_id, response.json()['job_id']
            )
            assert job['status'] == 'completed', job
        else:
            assert response.status_code == 200, response.text
            scan = response.json()
            assert scan['ok']
            assert {
                item['item_id']: item['video_status'] for item in scan['items']
            } == expected

    response = await client.get(f'{prefix}/items')
    assert response.status_code == 200, response.text
    assert {
        item['item_id']: (item['status'], item['video_status'])
        for item in response.json()['items']
    } == {
        item_id: ('missing_3_4', status) for item_id, status in expected.items()
    }
    assert material_calls == [1, 2, 3]
    async with sessions() as db:
        same_item_other_store = await db.scalar(
            select(Main34Item).where(
                Main34Item.store_id == other_id,
                Main34Item.item_id == missing_id,
            )
        )
        assert same_item_other_store.video_status == 'present'


async def test_scan_job_handles_more_than_50_pages_and_dedups_concurrent_clicks(
    scan_job_env, ws_dir
):
    client, sessions = scan_job_env
    async with sessions() as db:
        store = await mk_store(db, name='acme-large')

    gate = asyncio.Event()
    total_pages = 55
    page_size = 20
    total_items = total_pages * page_size

    async def handler(tab: str, page: int):
        if tab == 'all_sucai':
            if page == 2:
                await gate.wait()
            start = (page - 1) * page_size + 1
            rows = [
                _row(str(200000000000 + i), f'Large Item {i}')
                for i in range(start, start + page_size)
            ]
            return _mtop_ok(rows, page=page, size=page_size, total=total_items)
        return _mtop_ok([], page=1, size=page_size, total=0)

    executor = _AsyncScriptedExecutor(handler)
    transport = MtopScanTransport({}, executor=executor)

    with dep_overrides(get_mtop_scan_transport=lambda: transport):
        r1 = await client.post(
            f'/api/stores/{store.id}/main-3-4/scan-jobs',
            json={'mode': 'mtop'},
        )
        assert r1.status_code == 202
        j1 = r1.json()
        assert j1['status'] in ('queued', 'running')

        # Duplicate click returns the same active job_id instead of spawning a second scan.
        r2 = await client.post(
            f'/api/stores/{store.id}/main-3-4/scan-jobs',
            json={'mode': 'mtop'},
        )
        assert r2.status_code == 202
        assert r2.json()['job_id'] == j1['job_id']

        gate.set()
        done = await _wait_for_job_done(client, store.id, j1['job_id'])

    assert done['status'] == 'completed'
    assert done['phase'] == 'done'
    assert done['last_completed_page'] == 55
    assert done['total_pages'] == 55
    assert done['total_items'] == total_items
    assert done['persisted_count'] == total_items
    assert done['resumable'] is False

    items_resp = await client.get(
        f'/api/stores/{store.id}/main-3-4/items?limit=10'
    )
    assert items_resp.status_code == 200
    body = items_resp.json()
    assert body['scan_jobs_supported'] is True
    assert body['total'] == total_items
    assert body['last_scanned_at'] is not None


async def test_scan_job_surfaces_human_required_and_resumes_from_checkpoint(
    scan_job_env, ws_dir
):
    client, sessions = scan_job_env
    async with sessions() as db:
        store = await mk_store(db, name='acme-gate')

    block_p3 = True

    def handler(tab: str, page: int):
        if tab == 'all_sucai':
            if page == 1:
                return _mtop_ok(
                    [_row(str(300000000000 + i), f'I{i}') for i in range(1, 21)],
                    page=1,
                    size=20,
                    total=45,
                )
            if page == 2:
                return _mtop_ok(
                    [
                        _row(str(300000000000 + i), f'I{i}')
                        for i in range(21, 41)
                    ],
                    page=2,
                    size=20,
                    total=45,
                )
            if page == 3 and block_p3:
                return {'ret': ['FAIL_SYS_USER_VALIDATE', 'RGV587_ERROR::SM']}
            return _mtop_ok(
                [_row(str(300000000000 + i), f'I{i}') for i in range(41, 46)],
                page=3,
                size=20,
                total=45,
            )
        return _mtop_ok([], page=1, size=20, total=0)

    executor = _AsyncScriptedExecutor(handler)
    transport = MtopScanTransport({}, executor=executor)

    with dep_overrides(get_mtop_scan_transport=lambda: transport):
        r1 = await client.post(
            f'/api/stores/{store.id}/main-3-4/scan-jobs',
            json={'mode': 'mtop'},
        )
        j1 = await _wait_for_job_done(client, store.id, r1.json()['job_id'])

    assert j1['status'] == 'human_required'
    assert j1['resumable'] is True
    assert j1['last_completed_page'] == 2
    assert j1['next_page'] == 3
    assert j1['persisted_count'] == 40
    assert j1['total_items'] == 45

    latest = await client.get(
        f'/api/stores/{store.id}/main-3-4/scan-jobs/latest'
    )
    assert latest.status_code == 200
    assert latest.json()['status'] == 'human_required'
    assert latest.json()['next_page'] == 3

    block_p3 = False
    executor.calls.clear()
    with dep_overrides(get_mtop_scan_transport=lambda: transport):
        r2 = await client.post(
            f'/api/stores/{store.id}/main-3-4/scan-jobs',
            json={'mode': 'mtop', 'resume': True},
        )
        j2 = await _wait_for_job_done(client, store.id, r2.json()['job_id'])

    assert j2['status'] == 'completed'
    assert j2['resumable'] is False
    assert executor.calls[0] == ('all_sucai', 3)
    assert await load_scan_checkpoint(store.id) is None
    async with sessions() as db:
        count = len(
            (
                await db.scalars(
                    select(Main34Item).where(Main34Item.store_id == store.id)
                )
            ).all()
        )
    assert count == 45


async def test_scan_job_empty_store_sets_last_scanned_at(scan_job_env, ws_dir):
    client, sessions = scan_job_env
    async with sessions() as db:
        store = await mk_store(db, name='acme-empty')

    def handler(tab: str, page: int):
        return _mtop_ok([], page=1, size=20, total=0)

    transport = MtopScanTransport({}, executor=_AsyncScriptedExecutor(handler))
    with dep_overrides(get_mtop_scan_transport=lambda: transport):
        r = await client.post(
            f'/api/stores/{store.id}/main-3-4/scan-jobs',
            json={'mode': 'mtop'},
        )
        done = await _wait_for_job_done(client, store.id, r.json()['job_id'])

    assert done['status'] == 'completed'
    assert done['total_items'] == 0
    assert done['completed_at'] is not None

    items = (await client.get(f'/api/stores/{store.id}/main-3-4/items')).json()
    assert items['total'] == 0
    assert items['last_scanned_at'] == done['completed_at']


async def test_legacy_checkpoint_surfaces_as_resumable_and_recover_marks_interrupted(
    scan_job_env, ws_dir
):
    client, sessions = scan_job_env
    async with sessions() as db:
        store = await mk_store(db, name='acme-legacy-ckpt')
        store_restart = await mk_store(db, name='acme-restart')
        user = (await db.scalars(select(User))).first()
        assert user is not None
        db.add(
            Main34ScanJob(
                id='stuck-scan-job',
                store_id=store_restart.id,
                user_id=user.id,
                status=ScanJobStatus.RUNNING.value,
                phase='scanning_pages',
                mode='auto',
                start_page=1,
                last_completed_page=4,
                next_page=5,
                pages_scanned=4,
                total_items=200,
                page_size=20,
                persisted_count=80,
                created_at=datetime.now(UTC).isoformat(),
                updated_at=datetime.now(UTC).isoformat(),
            )
        )
        await db.commit()

    await save_scan_checkpoint(
        ScanCheckpoint(
            store_id=store.id,
            mode='auto',
            next_page=29,
            last_completed_page=28,
            total_items=1221,
            page_size=20,
            persisted_count=560,
            updated_at=datetime.now(UTC).isoformat(),
        )
    )
    latest = (
        await client.get(f'/api/stores/{store.id}/main-3-4/scan-jobs/latest')
    ).json()
    assert latest['status'] == 'interrupted'
    assert latest['resumable'] is True
    assert latest['last_completed_page'] == 28
    assert latest['next_page'] == 29
    assert latest['persisted_count'] == 560
    assert latest['total_pages'] == 62

    mgr = ScanJobManager(sessions)
    await mgr.recover()
    recovered = await mgr.get(store_restart.id, 'stuck-scan-job')
    assert recovered is not None
    assert recovered.status == ScanJobStatus.INTERRUPTED
    assert recovered.resumable is True
    assert recovered.next_page == 5


async def test_scan_job_cancel_preserves_saved_pages_and_checkpoint(
    scan_job_env, ws_dir
):
    client, sessions = scan_job_env
    async with sessions() as db:
        store = await mk_store(db, name='acme-cancel')

    page1_done = asyncio.Event()
    release_page2 = asyncio.Event()

    async def handler(tab: str, page: int):
        if tab == 'all_sucai' and page == 1:
            page1_done.set()
            return _mtop_ok(
                [_row(str(400000000000 + i), f'C{i}') for i in range(1, 21)],
                page=1,
                size=20,
                total=60,
            )
        if tab == 'all_sucai' and page == 2:
            await release_page2.wait()
        return _mtop_ok([], page=1, size=20, total=0)

    transport = MtopScanTransport({}, executor=_AsyncScriptedExecutor(handler))
    with dep_overrides(get_mtop_scan_transport=lambda: transport):
        r = await client.post(
            f'/api/stores/{store.id}/main-3-4/scan-jobs',
            json={'mode': 'mtop'},
        )
        job_id = r.json()['job_id']
        await asyncio.wait_for(page1_done.wait(), timeout=2.0)
        # Wait until page 1 is persisted in DB
        for _ in range(50):
            snap = (
                await client.get(
                    f'/api/stores/{store.id}/main-3-4/scan-jobs/{job_id}'
                )
            ).json()
            if snap['last_completed_page'] == 1:
                break
            await asyncio.sleep(0.02)

        cancel_resp = await client.post(
            f'/api/stores/{store.id}/main-3-4/scan-jobs/{job_id}/cancel'
        )
        assert cancel_resp.status_code == 200
        cancelled = cancel_resp.json()
        assert cancelled['status'] == 'cancelled'
        assert cancelled['resumable'] is True
        assert cancelled['last_completed_page'] == 1
        assert cancelled['next_page'] == 2

    ckpt = await load_scan_checkpoint(store.id)
    assert ckpt is not None and ckpt.next_page == 2


async def test_scan_job_maps_session_login_redirect_to_login_required(
    scan_job_env, ws_dir, monkeypatch
):
    client, sessions = scan_job_env
    async with sessions() as db:
        store = await mk_store(db, name='acme-login-redirect')

    async def fake_resolve(_store, **kwargs):
        cb = kwargs.get('failure_reason')
        if cb is not None:
            cb('login_redirect')
        return None, None

    async def fake_cookies(_store, _mgr):
        return {}

    monkeypatch.setattr(
        main_3_4_scan_jobs, 'resolve_session_for_store', fake_resolve
    )
    monkeypatch.setattr(
        main_3_4_scan_jobs, 'resolve_managed_mtop_cookies', fake_cookies
    )

    class _NoopBrowserMgr:
        async def start_session(self, _store, _db):
            return None

    with dep_overrides(get_browser_manager=lambda: _NoopBrowserMgr()):
        resp = await client.post(
            f'/api/stores/{store.id}/main-3-4/scan-jobs',
            json={'mode': 'auto'},
        )
        assert resp.status_code == 202
        done = await _wait_for_job_done(client, store.id, resp.json()['job_id'])

    assert done['status'] == 'login_required'
    assert done['error_code'] == 'LOGIN_REQUIRED'
    assert done['resumable'] is True
