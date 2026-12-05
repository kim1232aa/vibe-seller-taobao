from __future__ import annotations

import io
import json
from types import SimpleNamespace
import zipfile

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from PIL import Image
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.auth import get_current_user
from app.buyershow.storage import BuyerShowStorage
from app.database import get_db
from app.image_library import media
from app.image_library.paths import (
    LibraryPaths,
    contained_path,
    resolve_image_path,
)
from app.models.base import Base
from app.models.main_3_4 import Main34Candidate, Main34Item
from app.models.material_center import (
    MaterialCenterCandidate,
    MaterialCenterItem,
)
from app.models.store import Store
from app.routers.image_library import get_library_paths, router

pytestmark = pytest.mark.unit
ROOT = '/api/image-library'


def image_bytes(color='red'):
    buf = io.BytesIO()
    Image.new('RGB', (600, 800), color).save(buf, format='PNG')
    return buf.getvalue()


@pytest.fixture
async def library(tmp_path):
    home = tmp_path / '.vibe-seller'
    paths = LibraryPaths(
        home=home,
        data=home / 'data',
        downloads=home / 'downloads',
        materials=home / 'material_center',
        buyershow=home / 'buyershow',
    )
    main_path = paths.home / 'main_3_4' / 'acme' / 'same.png'
    material_path = paths.materials / 'acme' / 'same.png'
    for path in (main_path, material_path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(image_bytes())
    storage = BuyerShowStorage(paths.buyershow)
    task = storage.save_source_and_create_task_sync(
        filename='acme.png',
        raw_bytes=image_bytes(),
        mode='single',
        custom_prompt='自然光',
        ai_model='acme/model-bs',
    )
    meta = storage.write_single_output_sync(
        task['task_id'], image_bytes('blue'), 'acme'
    )
    storage.update_task_sync(
        task['task_id'],
        {
            **meta,
            'status': 'succeeded',
            'reverse_info': {'scene_prompt_cn': '室内自然光'},
            'human_review': {'decision': 'approve', 'note': 'acme'},
        },
    )
    engine = create_async_engine(f'sqlite+aiosqlite:///{tmp_path / "db"}')
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with sessions() as db:
        db.add_all([
            Store(id='s1', name='acme'),
            Store(id='s2', name='acme two'),
            Main34Item(
                id='mi',
                store_id='s1',
                item_id='100000000001',
                title='acme main',
            ),
            MaterialCenterItem(
                id='mc',
                store_id='s2',
                item_id='100000000002',
                title='acme scene',
            ),
        ])
        await db.flush()
        db.add_all([
            Main34Candidate(
                candidate_id='cm',
                workbench_item_id='mi',
                store_id='s1',
                item_id='100000000001',
                image_path=str(main_path),
                model='acme/model-main',
                slot_index=2,
                generation_note=json.dumps({'prompt': '完整主图提示词'}),
                reference_images='["https://example.com/ref.png"]',
                ai_review='{"verdict":"pass","reasons":[]}',
                human_review='{"decision":"reject","note":"换背景"}',
                created_at='2026-12-01T23:30:00+00:00',
            ),
            MaterialCenterCandidate(
                candidate_id='cc',
                center_item_id='mc',
                store_id='s2',
                item_id='100000000002',
                image_path=str(material_path),
                material_type='scene',
                model='acme/model-material',
                custom_prompt='用户附加词',
                generation_note='实际完整素材提示词',
                ai_review={'verdict': 'reject'},
                created_at='2026-12-02T02:00:00+00:00',
            ),
        ])
        await db.commit()

    async def db_override():
        db = sessions()
        try:
            yield db
        finally:
            await db.close()

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_db] = db_override
    app.dependency_overrides[get_library_paths] = lambda: paths
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id='u1', role='admin'
    )
    with TestClient(app) as client:
        yield SimpleNamespace(
            client=client,
            paths=paths,
            sessions=sessions,
            storage=storage,
            main_path=main_path,
            material_path=material_path,
            app=app,
            task_id=task['task_id'],
        )
    await engine.dispose()


def test_aggregates_three_sources_without_duplicate_single_panorama(library):
    response = library.client.get(f'{ROOT}/images')
    assert response.status_code == 200
    data = response.json()
    assert data['total'] == 3
    assert {row['source'] for row in data['items']} == {
        'main34',
        'material',
        'buyershow',
    }
    main = next(r for r in data['items'] if r['source'] == 'main34')
    assert main['prompt'] == '完整主图提示词'
    assert main['prompt_origin'] == 'recorded'
    assert main['human_review']['note'] == '换背景'
    material = next(r for r in data['items'] if r['source'] == 'material')
    assert material['prompt'] == '实际完整素材提示词'
    assert material['custom_prompt'] == '用户附加词'
    buyer = next(r for r in data['items'] if r['source'] == 'buyershow')
    assert buyer['store_id'] is None
    assert buyer['ai_review'] is None
    assert buyer['prompt_origin'] == 'reconstructed'
    assert '自然光' in buyer['prompt']
    assert buyer['time_origin'] == 'file_mtime'


def test_filters_shop_source_date_review_and_paginates_stably(library):
    client = library.client
    assert client.get(f'{ROOT}/images?store_id=s1').json()['total'] == 1
    assert (
        client.get(f'{ROOT}/images?store_id=__unassigned__').json()['total']
        == 1
    )
    assert client.get(f'{ROOT}/images?source=material').json()['total'] == 1
    for review in ('human_rejected', 'ai_rejected', 'approved'):
        assert (
            client.get(f'{ROOT}/images?review_status={review}').json()['total']
            == 1
        )
    # 日期按显式 +08:00 区间比较，不能把 UTC 字符串截断当本地日期。
    dated = client.get(
        f'{ROOT}/images?start_date=2026-12-02&end_date=2026-12-02'
        '&timezone_offset=480&source=main34'
    ).json()
    assert dated['total'] == 1
    assert (
        client.get(
            f'{ROOT}/images?start_date=2026-12-02&end_date=2026-12-01'
        ).status_code
        == 422
    )
    assert client.get(f'{ROOT}/images?source=unknown').status_code == 422
    first = client.get(f'{ROOT}/images?limit=1&offset=0').json()
    second = client.get(f'{ROOT}/images?limit=1&offset=1').json()
    assert first['total'] == second['total'] == 3
    assert first['items'][0]['id'] != second['items'][0]['id']


def test_global_tags_are_multi_value_filter_and_delete_cleans_all_links(
    library,
):
    client = library.client
    for image_id, tags in (
        ('main34:cm', [' 春季 ', '活动', '春季']),
        ('material:cc', ['春季']),
    ):
        saved = client.put(
            f'{ROOT}/images/{image_id}/tags', json={'tags': tags}
        )
        assert saved.status_code == 200
    assert client.get(f'{ROOT}/tags').json()['tags'] == [
        {'name': '春季', 'count': 2},
        {'name': '活动', 'count': 1},
    ]
    both = client.get(
        f'{ROOT}/images', params=[('tag', '春季'), ('tag', '活动')]
    ).json()
    assert [r['id'] for r in both['items']] == ['main34:cm']
    preview = client.post(f'{ROOT}/tags/delete-preview', json={'tag': '春季'})
    assert preview.json()['affected_images'] == 2
    removed = client.request('DELETE', f'{ROOT}/tags', json={'tag': '春季'})
    assert removed.json() == {'ok': True, 'removed_from': 2}
    assert client.get(f'{ROOT}/tags').json()['tags'] == [
        {'name': '活动', 'count': 1}
    ]
    assert client.get(f'{ROOT}/images?tag=春季').json()['total'] == 0
    detail = client.get(f'{ROOT}/images/material:cc').json()
    assert detail['tags'] == []
    assert (
        client.put(
            f'{ROOT}/images/missing/tags', json={'tags': ['不可写孤儿']}
        ).status_code
        == 404
    )
    assert (
        client.put(
            f'{ROOT}/images/main34:cm/tags', json={'tags': ['x' * 65]}
        ).status_code
        == 422
    )


def test_thumbnails_cached_as_320_square_and_invalidated(library):
    client = library.client
    url = f'{ROOT}/images/main34:cm/thumbnail'
    first = client.get(url)
    assert first.status_code == 200
    with Image.open(io.BytesIO(first.content)) as thumbnail:
        assert thumbnail.size == (320, 320)
    cache = list(
        (library.paths.data / 'image_library' / 'thumbnails').glob('*')
    )
    assert len(cache) == 1
    old_mtime = cache[0].stat().st_mtime_ns
    assert client.get(url).content == first.content
    assert cache[0].stat().st_mtime_ns == old_mtime
    library.main_path.write_bytes(image_bytes('green'))
    assert client.get(url).content != first.content
    library.main_path.unlink()
    assert client.get(url).status_code == 404


def test_batch_zip_keeps_colliding_names_and_trace_package_has_exact_prompt(
    library,
):
    response = library.client.post(
        f'{ROOT}/download.zip',
        json={
            'image_ids': ['main34:cm', 'material:cc', 'main34:cm'],
        },
    )
    assert response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert len(archive.namelist()) == 2
        assert all(name.endswith('same.png') for name in archive.namelist())
        assert len(set(archive.namelist())) == 2
    trace = library.client.get(f'{ROOT}/traces/main34:cm/archive.zip')
    assert trace.status_code == 200
    with zipfile.ZipFile(io.BytesIO(trace.content)) as archive:
        assert len(archive.namelist()) == 2
        text = archive.read('prompt.txt').decode('utf-8')
        assert 'acme/model-main' in text
        assert '完整主图提示词' in text
        assert 'https://example.com/ref.png' in text
        assert '换背景' in text
    traces = library.client.get(f'{ROOT}/traces?source=material').json()
    assert traces['total'] == 1
    assert traces['items'][0]['prompt'] == '实际完整素材提示词'
    single = library.client.get(f'{ROOT}/images/main34:cm/download')
    assert single.content == library.main_path.read_bytes()
    assert 'attachment' in single.headers['content-disposition']
    assert (
        library.client.post(
            f'{ROOT}/download.zip',
            json={'image_ids': ['main34:cm', 'main34:missing']},
        ).status_code
        == 404
    )


@pytest.mark.parametrize(
    'bad',
    [
        '../outside.png',
        '..\\outside.png',
        '.env.png',
        'https://example.com/a.png',
        'nested/../../outside.png',
        'image.svg',
    ],
)
async def test_rejects_unsafe_candidate_paths_for_all_file_operations(
    library, bad
):
    async with library.sessions() as db:
        candidate = await db.get(Main34Candidate, 'cm')
        candidate.image_path = bad
        await db.commit()
    for suffix in ('file', 'download', 'thumbnail'):
        response = library.client.get(f'{ROOT}/images/main34:cm/{suffix}')
        assert response.status_code == 404
    assert (
        library.client.get(f'{ROOT}/traces/main34:cm/archive.zip').status_code
        == 404
    )
    assert (
        library.client.post(
            f'{ROOT}/download.zip', json={'image_ids': ['main34:cm']}
        ).status_code
        == 404
    )


async def test_rejects_absolute_outside_and_symlink_escape(library, tmp_path):
    outside = tmp_path / 'outside.png'
    outside.write_bytes(image_bytes())
    async with library.sessions() as db:
        candidate = await db.get(MaterialCenterCandidate, 'cc')
        candidate.image_path = str(outside)
        await db.commit()
    assert (
        library.client.get(f'{ROOT}/images/material:cc/download').status_code
        == 404
    )
    link = library.main_path.parent / 'linked.png'
    link.symlink_to(outside)
    async with library.sessions() as db:
        candidate = await db.get(Main34Candidate, 'cm')
        candidate.image_path = str(link)
        await db.commit()
    assert (
        library.client.get(f'{ROOT}/images/main34:cm/thumbnail').status_code
        == 404
    )


def test_buyer_asset_traversal_is_not_laundered_by_basename(library):
    library.storage.update_task_sync(
        library.task_id,
        {
            'panorama_filename': '../../state.json',
            'splits': [{'filename': '../../state.json'}],
        },
    )
    rows = library.client.get(f'{ROOT}/images?source=buyershow').json()['items']
    assert len(rows) == 1
    assert library.client.get(rows[0]['image_url']).status_code == 404


def test_redraw_payload_preserves_origin_and_has_safe_library_reference(
    library,
):
    response = library.client.get(f'{ROOT}/images/main34:cm/redraw')
    assert response.status_code == 200
    redraw = response.json()
    assert redraw['version'] == 1
    assert redraw['target'] == 'main34'
    assert redraw['store_id'] == 's1'
    assert redraw['item_id'] == '100000000001'
    assert redraw['slot_index'] == 2
    assert redraw['candidate_id'] == 'cm'
    assert redraw['prompt'] == '完整主图提示词'
    assert redraw['reference_image_url'] == (f'{ROOT}/images/main34%3Acm/file')


async def test_trace_reports_missing_snapshot_and_reads_fresh_candidate(
    library,
):
    async with library.sessions() as db:
        candidate = await db.get(Main34Candidate, 'cm')
        candidate.generation_note = 'legacy, no snapshot'
        candidate.ai_review = '{bad json'
        candidate.human_review = None
        await db.commit()
    detail = library.client.get(f'{ROOT}/images/main34:cm').json()
    assert detail['prompt'] == ''
    assert detail['prompt_origin'] == 'missing'
    assert detail['review_status'] == 'unreviewed'
    assert 'prompt_missing' in detail['limitations']
    async with library.sessions() as db:
        candidate = await db.get(Main34Candidate, 'cm')
        candidate.generation_note = '{"prompt":"最新记录"}'
        await db.commit()
        assert len(list(await db.scalars(select(Main34Candidate)))) == 1
    assert (
        library.client.get(f'{ROOT}/images/main34:cm').json()['prompt']
        == '最新记录'
    )


def test_auth_is_required_for_gallery_files_tags_and_archives(library):
    def refuse():
        raise HTTPException(401, 'Not authenticated')

    library.app.dependency_overrides[get_current_user] = refuse
    for url in (
        'images',
        'traces',
        'tags',
        'images/main34:cm/file',
        'images/main34:cm/thumbnail',
        'traces/main34:cm/archive.zip',
    ):
        assert library.client.get(f'{ROOT}/{url}').status_code == 401
    assert (
        library.client.put(
            f'{ROOT}/images/main34:cm/tags', json={'tags': ['x']}
        ).status_code
        == 401
    )


def test_pillow_missing_reports_capability_without_blocking_library(
    library, monkeypatch
):
    monkeypatch.setattr(media, 'Image', None)
    thumbnail = library.client.get(f'{ROOT}/images/main34:cm/thumbnail')
    assert thumbnail.status_code == 503
    assert '未安装 Pillow' in thumbnail.json()['detail']
    assert library.client.get(f'{ROOT}/images').json()['total'] == 3
    assert (
        library.client.get(f'{ROOT}/images/main34:cm/download').status_code
        == 200
    )


def test_archive_limits_are_enforced_before_streaming(library, monkeypatch):
    monkeypatch.setattr(media, 'MAX_ARCHIVE_BYTES', 1)
    response = library.client.post(
        f'{ROOT}/download.zip',
        json={
            'image_ids': ['main34:cm', 'material:cc'],
        },
    )
    assert response.status_code == 413
    assert response.headers['content-type'] == 'application/json'
    assert (
        library.client.post(
            f'{ROOT}/download.zip',
            json={
                'image_ids': ['main34:cm'] * 101,
            },
        ).status_code
        == 422
    )


def test_corrupt_buyer_index_is_reported_without_rewriting_it(library):
    state = library.storage.state_file
    state.write_text('{broken', encoding='utf-8')
    response = library.client.get(f'{ROOT}/images')
    assert response.status_code == 503
    assert '买家秀索引无法读取' in response.json()['detail']
    assert state.read_text(encoding='utf-8') == '{broken'
    assert library.client.get(f'{ROOT}/images/main34:cm').status_code == 200


def test_material_legacy_archive_recovery_stays_in_download_whitelist(library):
    current = (
        library.paths.downloads
        / 'acme'
        / 'material_center'
        / '100000000001'
        / 'same.png'
    )
    archived = (
        library.paths.downloads
        / 'acme'
        / '_prev'
        / '20261202T010000Z'
        / 'material_center'
        / '100000000001'
        / 'same.png'
    )
    archived.parent.mkdir(parents=True)
    archived.write_bytes(image_bytes('green'))
    record = SimpleNamespace(
        source='material', image_path=str(current), task_id=None
    )
    assert resolve_image_path(record, library.paths) == archived.resolve()


async def test_image_ids_isolate_same_candidate_ids_across_sources(library):
    async with library.sessions() as db:
        candidate = await db.get(MaterialCenterCandidate, 'cc')
        candidate.candidate_id = 'cm'
        await db.commit()
    client = library.client
    client.put(f'{ROOT}/images/main34:cm/tags', json={'tags': ['主图标签']})
    detail = client.get(f'{ROOT}/images/material:cm').json()
    assert detail['tags'] == []
    removed = client.request('DELETE', f'{ROOT}/tags', json={'tag': '不存在'})
    assert removed.json()['removed_from'] == 0
    client.put(f'{ROOT}/images/main34:cm/tags', json={'tags': []})
    assert client.get(f'{ROOT}/tags').json()['tags'] == []


def test_hidden_runtime_home_is_allowed_but_hidden_children_are_rejected(
    tmp_path,
):
    root = tmp_path / '.vibe-seller' / 'main_3_4'
    asset = root / 'acme' / 'image.png'
    asset.parent.mkdir(parents=True)
    asset.write_bytes(image_bytes())
    assert contained_path(str(asset), (root,)) == asset.resolve()
    hidden = root / '.private' / 'image.png'
    hidden.parent.mkdir()
    hidden.write_bytes(image_bytes())
    with pytest.raises(HTTPException) as refused:
        contained_path(str(hidden), (root,))
    assert refused.value.status_code == 404


def test_candidates_without_stored_dimensions_report_the_file(library):
    size = library.main_path.stat().st_size
    listed = library.client.get(f'{ROOT}/images').json()['items']
    main = next(r for r in listed if r['source'] == 'main34')
    detail = library.client.get(f'{ROOT}/images/main34:cm').json()
    for row in (main, detail):
        assert (row['width'], row['height']) == (600, 800)
        assert row['size_bytes'] == size
    library.main_path.unlink()
    gone = library.client.get(f'{ROOT}/images/main34:cm')
    assert gone.status_code == 200
    assert (gone.json()['width'], gone.json()['size_bytes']) == (0, 0)
