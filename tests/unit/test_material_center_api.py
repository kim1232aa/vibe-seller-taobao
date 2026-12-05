"""Unit/API tests for the independent Material Center router & persistence."""

from __future__ import annotations

import asyncio
import io
import json
from pathlib import Path
import sqlite3
import threading
import time
from types import SimpleNamespace
import zipfile

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
import pytest
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import database
from app.auth import get_current_user
from app.database import get_db
from app.main_3_4 import ecommerce_presets as presets
from app.main_3_4.state import AIOutcome
from app.material_center import batch as material_batch, service_helpers
from app.material_center.batch import MaterialCenterBatchManager
from app.material_center.image_ops import cutout_white_bg_to_transparent_png
from app.material_center.prompts import CopyDraft
from app.material_center.qianniu_sync import (
    QianniuMaterialCenterPage,
    QianniuMaterialCenterRow,
)
from app.material_center.reviewer import MaterialReviewOutcome
from app.material_center.service_helpers import resolve_material_asset_path
import app.models  # noqa: F401
from app.models.base import Base
from app.models.main_3_4 import Main34Item
from app.models.material_center import (
    MaterialCenterBatchJob,
    MaterialCenterCandidate,
)
from app.models.store import Store
from app.models.user import User
from app.routers.material_center import router as material_center_router

pytestmark = pytest.mark.unit

STORE_ID = 'store-mc-1'
ITEM_ID = '100000000001'


def _img_bytes(
    bg: tuple[int, int, int], *, fmt: str = 'JPEG', size: int = 800
) -> bytes:
    img = Image.new('RGB', (size, size), bg)
    draw = ImageDraw.Draw(img)
    m = size // 4
    draw.rectangle((m, m, size - m, size - m), fill=(190, 75, 110))
    buf = io.BytesIO()
    img.save(buf, format=fmt)
    return buf.getvalue()


@pytest.fixture
async def mc_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = tmp_path / 'mc_test.db'
    engine = create_async_engine(f'sqlite+aiosqlite:///{db_path}')
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_maker = async_sessionmaker(engine, expire_on_commit=False)

    async with session_maker() as db:
        user = User(
            id='u-1',
            username='tester',
            email='tester@example.com',
            password_hash='x',
            role='admin',
        )
        store = Store(
            id=STORE_ID,
            name='Sample Store',
            browser_backend='chrome',
            platforms='["taobao"]',
        )
        db.add(user)
        db.add(store)
        await db.commit()

    downloads = tmp_path / 'downloads'
    downloads.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr('app.material_center.service.DOWNLOADS_DIR', downloads)

    async def _override_db():
        db = session_maker()
        try:
            yield db
        finally:
            await db.close()

    def _override_user():
        return SimpleNamespace(id='u-1', username='tester', role='admin')

    app = FastAPI()
    app.state.session_maker = session_maker
    app.include_router(material_center_router)
    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_current_user] = _override_user

    with TestClient(app) as client:
        yield client
    await engine.dispose()


def test_sync_generate_cutout_review_and_archive_end_to_end(
    mc_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _fake_fetch_page(_store, _mgr, *, query='', page=1, page_size=10):
        return QianniuMaterialCenterPage(
            current_page=page,
            page_size=page_size,
            total=1,
            items=[
                QianniuMaterialCenterRow(
                    item_id=ITEM_ID,
                    title='Sample Lip Serum',
                    price='19.9',
                    shelf_status='in_stock',
                    cover_url='https://img.alicdn.com/example/s1.jpg',
                    qianniu_assets={
                        'main_count': 5,
                        'white_bg': {
                            'url': None,
                            'status': '待补充',
                            'issue': None,
                        },
                        'transparent': {
                            'url': None,
                            'status': None,
                            'issue': None,
                        },
                        'scene': {'url': None, 'status': None, 'issue': None},
                        'video': {'count': 0, 'status': None},
                        'activity': {'count': 0, 'status': None},
                        'copy_fields': {
                            'sell_point_1': '',
                            'sell_point_2': '',
                            'short_title': '',
                            'item_title_8': '',
                            'recommend_reason': '',
                        },
                        'quality_issues': [],
                    },
                )
            ],
        )

    async def _fake_refs(_store, _mgr, _item_id):
        return [
            {
                'slot': 1,
                'url': 'https://img.alicdn.com/example/s1.jpg',
                'kind': '1:1主图',
            },
            {
                'slot': 2,
                'url': 'https://img.alicdn.com/example/s2.jpg',
                'kind': '1:1主图',
            },
        ]

    async def _fake_fetch_bytes(_self, _url: str) -> bytes:
        return _img_bytes((244, 244, 246), fmt='JPEG', size=800)

    async def _fake_brief(*_args, **_kwargs) -> str:
        return 'Studio product on pure white background.'

    async def _fake_generate_img(**_kwargs) -> bytes:
        # Slightly off-white studio output to exercise purify + cutout too.
        return _img_bytes((242, 243, 244), fmt='PNG', size=800)

    async def _fake_review(**_kwargs) -> MaterialReviewOutcome:
        return MaterialReviewOutcome(
            verdict=AIOutcome.PASS,
            reasons=(),
            checks={'same_product': True, 'pure_white_bg': True},
            model='auto/qwen4-max',
        )

    async def _fake_copy(**_kwargs) -> CopyDraft:
        return CopyDraft(
            sell_point_1='水光镜面保湿护唇',
            sell_point_2='轻盈水润淡唇纹',
            short_title='水光镜面护唇油',
            item_title_8='水光护唇油',
            recommend_reason='镜面水润不粘腻',
        )

    monkeypatch.setattr(
        'app.material_center.service.fetch_material_center_page',
        _fake_fetch_page,
    )
    monkeypatch.setattr(
        'app.material_center.service.fetch_item_square_references', _fake_refs
    )
    monkeypatch.setattr(
        'app.main_3_4.source_fetcher.HttpSourceImageFetcher.fetch',
        _fake_fetch_bytes,
    )
    monkeypatch.setattr(
        'app.material_center.service.write_material_brief', _fake_brief
    )
    monkeypatch.setattr('app.vision.generate_image', _fake_generate_img)
    monkeypatch.setattr(
        'app.material_center.service.review_material_candidate', _fake_review
    )
    monkeypatch.setattr(
        'app.material_center.service.generate_copy_draft', _fake_copy
    )

    # 1. Sync single item
    sync_res = mc_client.post(
        f'/api/stores/{STORE_ID}/material-center/sync',
        json={
            'query': ITEM_ID,
            'page': 1,
            'page_size': 10,
            'fetch_slots': True,
        },
    )
    assert sync_res.status_code == 200
    assert sync_res.json()['synced_count'] == 1

    # 2. List with missing filter
    list_res = mc_client.get(
        f'/api/stores/{STORE_ID}/material-center/items?missing_type=white_bg&q={ITEM_ID}'
    )
    assert list_res.status_code == 200
    items = list_res.json()['items']
    assert len(items) == 1
    assert len(items[0]['reference_images']) == 2

    # 3. Generate white_bg
    gen_res = mc_client.post(
        f'/api/stores/{STORE_ID}/material-center/items/{ITEM_ID}/generate',
        json={
            'material_type': 'white_bg',
            'reference_slots': [1],
            'auto_review': True,
        },
    )
    assert gen_res.status_code == 200
    white_cand = gen_res.json()['candidate']
    assert white_cand['material_type'] == 'white_bg'
    assert white_cand['ai_review']['verdict'] == 'pass'

    # 4. Purify white_bg
    purify_res = mc_client.post(
        f'/api/stores/{STORE_ID}/material-center/items/{ITEM_ID}/purify-white',
        json={'candidate_id': white_cand['candidate_id'], 'auto_review': True},
    )
    assert purify_res.status_code == 200
    purified_id = purify_res.json()['candidate']['candidate_id']

    # 5. Cutout transparent PNG directly from purified white_bg
    cutout_res = mc_client.post(
        f'/api/stores/{STORE_ID}/material-center/items/{ITEM_ID}/cutout-transparent',
        json={'source_candidate_id': purified_id, 'auto_review': True},
    )
    assert cutout_res.status_code == 200
    trans_cand = cutout_res.json()['candidate']
    assert trans_cand['material_type'] == 'transparent'
    assert trans_cand['has_alpha'] is True
    assert trans_cand['image_format'] == 'png'

    # 6. Generate copy draft + update copy
    copy_res = mc_client.post(
        f'/api/stores/{STORE_ID}/material-center/items/{ITEM_ID}/generate-copy',
        json={'reference_slots': [1]},
    )
    assert copy_res.status_code == 200
    assert copy_res.json()['copy_draft']['item_title_8'] == '水光护唇油'

    # 7. Reject opaque upload for transparent slot
    opaque_jpg = _img_bytes((255, 255, 255), fmt='JPEG', size=800)
    bad_up = mc_client.post(
        f'/api/stores/{STORE_ID}/material-center/items/{ITEM_ID}/upload',
        data={
            'material_type': 'transparent',
            'target_aspect': '1:1',
            'auto_review': 'false',
        },
        files={'file': ('fake.jpg', opaque_jpg, 'image/jpeg')},
    )
    assert bad_up.status_code == 422

    # Valid RGBA PNG upload works
    rgba_bytes, _, _ = cutout_white_bg_to_transparent_png(opaque_jpg)
    ok_up = mc_client.post(
        f'/api/stores/{STORE_ID}/material-center/items/{ITEM_ID}/upload',
        data={
            'material_type': 'transparent',
            'target_aspect': '1:1',
            'auto_review': 'false',
        },
        files={'file': ('real.png', rgba_bytes, 'image/png')},
    )
    assert ok_up.status_code == 200

    # 8. Approve purified white_bg + transparent PNG and download archive.zip
    for cid in (purified_id, ok_up.json()['candidate']['candidate_id']):
        hr = mc_client.post(
            f'/api/stores/{STORE_ID}/material-center/items/{ITEM_ID}/candidates/{cid}/human-review',
            json={'decision': 'approve', 'checklist': {'c1': True}},
        )
        assert hr.status_code == 200

    arc = mc_client.get(
        f'/api/stores/{STORE_ID}/material-center/items/{ITEM_ID}/archive.zip'
    )
    assert arc.status_code == 200
    with zipfile.ZipFile(io.BytesIO(arc.content)) as zf:
        names = set(zf.namelist())
        assert f'2_{ITEM_ID}_white.jpg' in names
        assert f'3_{ITEM_ID}_transparent.png' in names
        assert 'copy_fields.txt' in names


def test_store_assets_dir_uses_material_center_root_outside_downloads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    mc_root = tmp_path / 'mc_root'
    monkeypatch.setattr(service_helpers, '_CONFIG_MATERIAL_CENTER_DIR', mc_root)
    store = Store(id=STORE_ID, name='Sample Store', browser_backend='chrome')

    target = service_helpers._store_assets_dir(
        store, ITEM_ID, service_helpers._CONFIG_DOWNLOADS_DIR
    )
    assert target.parent.parent == mc_root


def test_resolve_material_asset_path_recovers_legacy_prev_archive(
    tmp_path: Path,
):
    legacy = (
        tmp_path
        / 'acme'
        / 'material_center'
        / ITEM_ID
        / f'2_{ITEM_ID}_white.jpg'
    )
    archived = (
        tmp_path
        / 'acme'
        / '_prev'
        / '20261202T112126Z'
        / 'material_center'
        / ITEM_ID
        / f'2_{ITEM_ID}_white.jpg'
    )
    archived.parent.mkdir(parents=True, exist_ok=True)
    archived.write_bytes(b'jpeg-bytes')

    assert resolve_material_asset_path(legacy) == archived


def test_preset_save_reset_and_batch_routes_persist(
    mc_client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Custom preset templates are editable over HTTP, not only on disk."""
    store_file = tmp_path / 'studio_preset_prompts.json'
    monkeypatch.setattr(presets, 'PRESET_PROMPTS_FILE', store_file)

    listed = mc_client.get(f'/api/stores/{STORE_ID}/material-center/presets')
    assert listed.status_code == 200
    slot = listed.json()['presets'][0]
    sid = slot['slot_id']
    original = slot['template']

    saved = mc_client.put(
        f'/api/stores/{STORE_ID}/material-center/presets/{sid}',
        json={'template': '自定义提示词 {prod_name}'},
    )
    assert saved.status_code == 200
    assert saved.json()['preset']['template'] == '自定义提示词 {prod_name}'
    assert store_file.is_file()

    reread = mc_client.get(f'/api/stores/{STORE_ID}/material-center/presets')
    assert reread.json()['presets'][0]['template'] == '自定义提示词 {prod_name}'

    reset = mc_client.delete(
        f'/api/stores/{STORE_ID}/material-center/presets/{sid}'
    )
    assert reset.status_code == 200
    assert reset.json()['presets'][0]['template'] == original

    batch = mc_client.put(
        f'/api/stores/{STORE_ID}/material-center/presets',
        json={'presets': [{'slot_id': sid, 'template': '批量改 {prod_name}'}]},
    )
    assert batch.status_code == 200
    assert batch.json()['presets'][0]['template'] == '批量改 {prod_name}'

    reset_all = mc_client.delete(
        f'/api/stores/{STORE_ID}/material-center/presets/all'
    )
    assert reset_all.status_code == 200
    assert reset_all.json()['presets'][0]['template'] == original


@pytest.mark.asyncio
async def test_material_sync_updates_only_observed_main_image_video(
    mc_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    session_maker = mc_client.app.state.session_maker

    async def seed(status: str, item_id: str) -> None:
        async with session_maker() as db:
            db.add(
                Main34Item(
                    store_id=STORE_ID,
                    item_id=item_id,
                    title='视频状态',
                    source_images='[]',
                    current_3_4_images='[]',
                    video_status=status,
                    status='missing_3_4',
                )
            )
            await db.commit()

    await seed('unknown', ITEM_ID)
    await seed('present', 'unchanged-item')

    async def fetch_page(_store, _mgr, *, query='', page=1, page_size=10):
        return QianniuMaterialCenterPage(
            current_page=1,
            page_size=10,
            total=2,
            items=[
                QianniuMaterialCenterRow(
                    item_id=ITEM_ID,
                    title='缺视频',
                    qianniu_assets={
                        'video': {
                            'count': 0,
                            'status': None,
                            'observed': True,
                        }
                    },
                ),
                QianniuMaterialCenterRow(
                    item_id='unchanged-item',
                    title='未观察',
                    qianniu_assets={
                        'video': {
                            'count': None,
                            'status': None,
                            'observed': False,
                        }
                    },
                ),
            ],
        )

    async def empty_refs(*_args, **_kwargs):
        return []

    monkeypatch.setattr(
        'app.material_center.service.fetch_material_center_page', fetch_page
    )
    monkeypatch.setattr(
        'app.material_center.service.fetch_item_square_references', empty_refs
    )
    res = mc_client.post(
        f'/api/stores/{STORE_ID}/material-center/sync', json={}
    )
    assert res.status_code == 200
    async with session_maker() as db:
        rows = {
            row.item_id: row.video_status
            for row in (await db.scalars(select(Main34Item))).all()
        }
    assert rows[ITEM_ID] == 'missing'
    assert rows['unchanged-item'] == 'present'


def test_preset_routes_reject_empty_unknown_and_malformed(
    mc_client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        presets, 'PRESET_PROMPTS_FILE', tmp_path / 'presets.json'
    )
    base = f'/api/stores/{STORE_ID}/material-center/presets'
    sid = mc_client.get(base).json()['presets'][0]['slot_id']

    assert (
        mc_client.put(f'{base}/{sid}', json={'template': '  '}).status_code
        == 400
    )
    assert (
        mc_client.put(
            f'{base}/no_such_slot', json={'template': 'x'}
        ).status_code
        == 404
    )
    assert mc_client.delete(f'{base}/no_such_slot').status_code == 404
    assert mc_client.put(base, json={'presets': []}).status_code == 400
    assert (
        mc_client.put(base, json={'presets': [{'slot_id': sid}]}).status_code
        == 400
    )
    assert (
        mc_client.put(
            base, json={'presets': [{'slot_id': 'nope', 'template': 'x'}]}
        ).status_code
        == 404
    )


def _seed_batch_items(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    *,
    store_id: str = STORE_ID,
    item_ids: list[str] | None = None,
) -> list[str]:
    targets = item_ids or [ITEM_ID, '100000000002']

    async def _fake_fetch_page(_store, _mgr, *, query='', page=1, page_size=10):
        return QianniuMaterialCenterPage(
            current_page=page,
            page_size=page_size,
            total=len(targets),
            items=[
                QianniuMaterialCenterRow(
                    item_id=iid,
                    title=f'Batch Product {iid}',
                    price='29.9',
                    shelf_status='on_sale',
                    cover_url=f'https://img.alicdn.com/example/{iid}_1.jpg',
                    qianniu_assets={
                        'main_count': 5,
                        'white_bg': {
                            'url': None,
                            'status': '待补充',
                            'issue': None,
                        },
                        'transparent': {
                            'url': None,
                            'status': None,
                            'issue': None,
                        },
                        'scene': {'url': None, 'status': None, 'issue': None},
                        'copy_fields': {
                            'sell_point_1': '',
                            'sell_point_2': '',
                            'short_title': '',
                            'item_title_8': '',
                            'recommend_reason': '',
                        },
                        'quality_issues': [],
                    },
                )
                for iid in targets
            ],
        )

    async def _fake_refs(_store, _mgr, iid):
        return [
            {'slot': 1, 'url': f'https://img.alicdn.com/example/{iid}_1.jpg'}
        ]

    monkeypatch.setattr(
        'app.material_center.service.fetch_material_center_page',
        _fake_fetch_page,
    )
    monkeypatch.setattr(
        'app.material_center.service.fetch_item_square_references', _fake_refs
    )
    res = client.post(
        f'/api/stores/{store_id}/material-center/sync',
        json={'page': 1, 'page_size': 10, 'fetch_slots': True},
    )
    assert res.status_code == 200
    return targets


def _stub_batch_ai(
    monkeypatch: pytest.MonkeyPatch, calls: list[tuple[str, str]]
):
    async def _fake_fetch_bytes(_self, _url: str) -> bytes:
        return _img_bytes((244, 244, 246), fmt='JPEG', size=800)

    async def _fake_brief(*_args, **kwargs) -> str:
        mt = kwargs.get('material_type')
        return f'brief-{getattr(mt, "value", mt)}'

    async def _fake_generate_img(**kwargs) -> bytes:
        prompt = str(kwargs.get('prompt') or '')
        calls.append(('generate', prompt))
        return _img_bytes((248, 248, 248), fmt='PNG', size=800)

    async def _fake_review(**kwargs) -> MaterialReviewOutcome:
        return MaterialReviewOutcome(
            verdict=AIOutcome.PASS,
            reasons=(),
            checks={'same_product': True},
            model='auto/qwen4-max',
        )

    async def _fake_copy(**kwargs) -> CopyDraft:
        calls.append(('copy', str(kwargs.get('title') or '')))
        return CopyDraft(
            sell_point_1='水光镜面护唇',
            sell_point_2='轻盈不粘腻',
            short_title='水光护唇油',
            item_title_8='水光护唇',
            recommend_reason='提亮显嫩',
        )

    monkeypatch.setattr(
        'app.main_3_4.source_fetcher.HttpSourceImageFetcher.fetch',
        _fake_fetch_bytes,
    )
    monkeypatch.setattr(
        'app.material_center.service.write_material_brief', _fake_brief
    )
    monkeypatch.setattr('app.vision.generate_image', _fake_generate_img)
    monkeypatch.setattr(
        'app.material_center.service.review_material_candidate', _fake_review
    )
    monkeypatch.setattr(
        'app.material_center.service.generate_copy_draft', _fake_copy
    )


def _wait_batch_terminal(
    client: TestClient, store_id: str, job_id: str, *, timeout: float = 5.0
) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        res = client.get(
            f'/api/stores/{store_id}/material-center/batch-jobs/{job_id}'
        )
        assert res.status_code == 200
        data = res.json()
        if data['status'] in ('completed', 'stopped', 'interrupted', 'failed'):
            return data
        time.sleep(0.02)
    raise AssertionError(f'Batch job {job_id} did not finish in {timeout}s')


@pytest.mark.asyncio
async def test_material_batch_persists_isolates_stores_and_skips_valid_on_resume(
    mc_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
) -> None:
    session_maker = mc_client.app.state.session_maker
    other_store_id = 'store-mc-2'
    async with session_maker() as db:
        db.add(
            Store(
                id=other_store_id,
                name='Other Store',
                browser_backend='chrome',
                platforms='["taobao"]',
            )
        )
        await db.commit()

    targets = _seed_batch_items(mc_client, monkeypatch)
    _seed_batch_items(
        mc_client,
        monkeypatch,
        store_id=other_store_id,
        item_ids=['200000000001'],
    )

    calls: list[tuple[str, str]] = []
    _stub_batch_ai(monkeypatch, calls)

    mismatched_commits = []
    sync_session = session_maker.class_.sync_session_class

    def check_commit(session):
        if session.bind is not session_maker.kw['bind'].sync_engine:
            return
        database = session.bind.url.database
        with sqlite3.connect(database) as reader:
            candidates = set(
                reader.execute(
                    'SELECT candidate_id FROM material_center_candidates'
                )
            )
            recorded = set()
            for (slots,) in reader.execute(
                'SELECT slots FROM material_center_batch_jobs'
            ):
                recorded.update(
                    (slot['candidate_id'],)
                    for slot in json.loads(slots)
                    if slot.get('candidate_id')
                )
            if candidates - recorded:
                mismatched_commits.append(len(candidates - recorded))

    event.listen(sync_session, 'after_commit', check_commit)
    request.addfinalizer(
        lambda: event.remove(sync_session, 'after_commit', check_commit)
    )
    # First batch covers all four material cells across two products.
    create_res = mc_client.post(
        f'/api/stores/{STORE_ID}/material-center/batch-jobs',
        json={
            'item_ids': targets,
            'slot_types': ['white_bg', 'transparent', 'scene', 'copy'],
            'only_pending': True,
        },
    )
    assert create_res.status_code == 202
    job = _wait_batch_terminal(mc_client, STORE_ID, create_res.json()['job_id'])
    assert job['status'] == 'completed'
    assert job['succeeded'] == 8
    assert job['failed'] == 0
    assert not mismatched_commits, (
        'candidate must commit with its successful cell'
    )
    # white_bg + scene AI generate = 2*2=4 calls (transparent uses cutout from white_bg!), copy = 2 calls
    assert len([c for c in calls if c[0] == 'generate']) == 4
    assert len([c for c in calls if c[0] == 'copy']) == 2

    # Store isolation: other store sees no job and cannot read STORE_ID's job
    assert (
        mc_client.get(
            f'/api/stores/{other_store_id}/material-center/batch-jobs/latest'
        ).json()
        is None
    )
    assert (
        mc_client.get(
            f'/api/stores/{other_store_id}/material-center/batch-jobs/{job["job_id"]}'
        ).status_code
        == 404
    )

    # Second batch with only_pending=True skips all existing valid slots without duplicate consumption
    calls.clear()
    skip_res = mc_client.post(
        f'/api/stores/{STORE_ID}/material-center/batch-jobs',
        json={
            'item_ids': targets,
            'slot_types': ['white_bg', 'transparent', 'scene', 'copy'],
            'only_pending': True,
        },
    )
    assert skip_res.status_code == 202
    skip_job = _wait_batch_terminal(
        mc_client, STORE_ID, skip_res.json()['job_id']
    )
    assert skip_job['status'] == 'completed'
    assert skip_job['skipped'] == 8
    assert calls == []

    # Explicit redo_all (only_pending=False) regenerates all slots
    calls.clear()
    redo_res = mc_client.post(
        f'/api/stores/{STORE_ID}/material-center/batch-jobs',
        json={
            'item_ids': [targets[0]],
            'slot_types': ['white_bg', 'scene', 'copy'],
            'only_pending': False,
        },
    )
    assert redo_res.status_code == 202
    redo_job = _wait_batch_terminal(
        mc_client, STORE_ID, redo_res.json()['job_id']
    )
    assert redo_job['succeeded'] == 3
    assert len([c for c in calls if c[0] == 'generate']) == 2
    assert len([c for c in calls if c[0] == 'copy']) == 1


@pytest.mark.asyncio
async def test_material_batch_stops_after_current_slot_and_resumes_checking_disk_artifacts(
    mc_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    targets = _seed_batch_items(mc_client, monkeypatch)
    calls: list[tuple[str, str]] = []
    _stub_batch_ai(monkeypatch, calls)

    slot1_entered = threading.Event()
    allow_slot1_finish = asyncio.Event()
    gen_count = 0

    async def _gated_generate_img(**kwargs) -> bytes:
        nonlocal gen_count
        gen_count += 1
        calls.append(('generate', str(kwargs.get('prompt') or '')))
        if gen_count == 1:
            slot1_entered.set()
            await allow_slot1_finish.wait()
        return _img_bytes((248, 248, 248), fmt='PNG', size=800)

    monkeypatch.setattr('app.vision.generate_image', _gated_generate_img)

    create_res = mc_client.post(
        f'/api/stores/{STORE_ID}/material-center/batch-jobs',
        json={
            'item_ids': targets,
            'slot_types': ['white_bg', 'scene'],
            'only_pending': True,
        },
    )
    assert create_res.status_code == 202
    job_id = create_res.json()['job_id']
    assert slot1_entered.wait(timeout=3.0)

    # While slot 1 is running: single-item generate on target[0] is rejected (409) and second batch is 409
    dup_batch = mc_client.post(
        f'/api/stores/{STORE_ID}/material-center/batch-jobs',
        json={
            'item_ids': targets,
            'slot_types': ['white_bg'],
            'only_pending': True,
        },
    )
    assert dup_batch.status_code == 409
    single_busy = mc_client.post(
        f'/api/stores/{STORE_ID}/material-center/items/{targets[0]}/generate',
        json={'material_type': 'white_bg'},
    )
    assert single_busy.status_code == 409

    # Request stop while slot 1 is still running
    stop_res = mc_client.post(
        f'/api/stores/{STORE_ID}/material-center/batch-jobs/{job_id}/stop'
    )
    assert stop_res.status_code == 200
    assert stop_res.json()['stop_requested'] is True

    allow_slot1_finish.set()
    stopped_job = _wait_batch_terminal(mc_client, STORE_ID, job_id)
    assert stopped_job['status'] == 'stopped'
    # Slot 1 finished and persisted, slots 2..4 stopped cleanly without running
    assert stopped_job['slots'][0]['status'] == 'succeeded'
    assert all(s['status'] == 'stopped' for s in stopped_job['slots'][1:])
    assert gen_count == 1
    first_cand_id = stopped_job['slots'][0]['candidate_id']
    assert first_cand_id

    # Delete the artifact file on disk for slot 1 -> resume must NOT skip slot 1!
    async with mc_client.app.state.session_maker() as db:
        cand_row = await db.get(MaterialCenterCandidate, first_cand_id)
        assert cand_row is not None
        await asyncio.to_thread(Path(cand_row.image_path).unlink)

    calls.clear()
    resume_res = mc_client.post(
        f'/api/stores/{STORE_ID}/material-center/batch-jobs/{job_id}/resume',
        json={'only_pending': True},
    )
    assert resume_res.status_code == 202
    resumed = _wait_batch_terminal(
        mc_client, STORE_ID, resume_res.json()['job_id']
    )
    assert resumed['status'] == 'completed'
    assert resumed['succeeded'] == 4
    # Because slot 1's file was deleted, all 4 slots regenerated!
    assert len([c for c in calls if c[0] == 'generate']) == 4

    # Now stop again after 1 slot, keep its file intact, and resume: slot 1 MUST be skipped!
    calls.clear()
    gen_count = 0
    slot1_entered.clear()
    allow_slot1_finish.clear()
    create2 = mc_client.post(
        f'/api/stores/{STORE_ID}/material-center/batch-jobs',
        json={
            'item_ids': targets,
            'slot_types': ['white_bg', 'scene'],
            'only_pending': False,
        },
    )
    assert create2.status_code == 202
    job2_id = create2.json()['job_id']
    assert slot1_entered.wait(timeout=3.0)
    mc_client.post(
        f'/api/stores/{STORE_ID}/material-center/batch-jobs/{job2_id}/stop'
    )
    allow_slot1_finish.set()
    stopped2 = _wait_batch_terminal(mc_client, STORE_ID, job2_id)
    assert stopped2['slots'][0]['status'] == 'succeeded'

    calls.clear()
    resume2 = mc_client.post(
        f'/api/stores/{STORE_ID}/material-center/batch-jobs/{job2_id}/resume',
        json={'only_pending': True},
    )
    assert resume2.status_code == 202
    done2 = _wait_batch_terminal(mc_client, STORE_ID, resume2.json()['job_id'])
    assert done2['status'] == 'completed'
    # Slot 0 kept its valid artifact from stopped2; only the remaining 3 slots ran!
    assert len([c for c in calls if c[0] == 'generate']) == 3


@pytest.mark.asyncio
async def test_material_batch_recovers_interrupted_job_on_restart(
    mc_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_batch_items(mc_client, monkeypatch, item_ids=[ITEM_ID])
    calls: list[tuple[str, str]] = []
    _stub_batch_ai(monkeypatch, calls)

    # Create a real candidate for white_bg first
    gen_res = mc_client.post(
        f'/api/stores/{STORE_ID}/material-center/items/{ITEM_ID}/generate',
        json={'material_type': 'white_bg', 'auto_review': False},
    )
    assert gen_res.status_code == 200
    wb_cid = gen_res.json()['candidate']['candidate_id']
    item_pk = gen_res.json()['item']['id']

    # Persist an interrupted-looking running job directly in DB (simulating server crash mid-batch)
    session_maker = mc_client.app.state.session_maker
    async with session_maker() as db:
        db.add(
            MaterialCenterBatchJob(
                id='mc-crash-job-1',
                store_id=STORE_ID,
                user_id='u-1',
                status='running',
                only_pending=True,
                slot_types=['white_bg', 'scene'],
                options={'only_pending': True},
                slots=[
                    {
                        'slot_key': f'{ITEM_ID}:white_bg',
                        'center_item_id': item_pk,
                        'item_id': ITEM_ID,
                        'item_title': 'Batch Product',
                        'slot_type': 'white_bg',
                        'status': 'succeeded',
                        'candidate_id': wb_cid,
                    },
                    {
                        'slot_key': f'{ITEM_ID}:scene',
                        'center_item_id': item_pk,
                        'item_id': ITEM_ID,
                        'item_title': 'Batch Product',
                        'slot_type': 'scene',
                        'status': 'running',
                        'candidate_id': None,
                    },
                ],
                current_slot_key=f'{ITEM_ID}:scene',
            )
        )
        await db.commit()

    manager = MaterialCenterBatchManager(session_maker)
    await manager.recover()

    latest = mc_client.get(
        f'/api/stores/{STORE_ID}/material-center/batch-jobs/latest'
    )
    assert latest.status_code == 200
    latest_data = latest.json()
    assert latest_data['job_id'] == 'mc-crash-job-1'
    assert latest_data['status'] == 'interrupted'
    assert latest_data['slots'][0]['status'] == 'succeeded'
    assert latest_data['slots'][1]['status'] == 'interrupted'

    calls.clear()
    resumed = mc_client.post(
        f'/api/stores/{STORE_ID}/material-center/batch-jobs/mc-crash-job-1/resume',
        json={'only_pending': True},
    )
    assert resumed.status_code == 202
    done = _wait_batch_terminal(mc_client, STORE_ID, resumed.json()['job_id'])
    assert done['status'] == 'completed'
    assert len([c for c in calls if c[0] == 'generate']) == 1


def test_batch_routes_use_the_request_engine_without_an_injected_factory(
    mc_client,
):
    del mc_client.app.state.session_maker

    res = mc_client.get(
        f'/api/stores/{STORE_ID}/material-center/batch-jobs/latest'
    )

    assert res.status_code == 200, res.text
    assert res.json() is None


async def test_default_request_session_keeps_the_application_factory():
    async with database.async_session() as db:
        factory = material_batch.resolve_session_factory(FastAPI(), db)

    assert factory is database.async_session
