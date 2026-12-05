from __future__ import annotations

import io
import json
from types import SimpleNamespace
import zipfile

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from PIL import Image
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.auth import get_current_user
from app.database import get_db
from app.free_studio.storage import FreeStudioStorage
from app.image_library.paths import LibraryPaths
from app.models.base import Base
from app.routers.image_library import get_library_paths, router

pytestmark = pytest.mark.unit
ROOT = '/api/image-library'


def png_bytes():
    out = io.BytesIO()
    Image.new('RGB', (320, 480), 'green').save(out, format='PNG')
    return out.getvalue()


@pytest.fixture
async def free_library(tmp_path):
    home = tmp_path / '.vibe-seller'
    paths = LibraryPaths(
        home=home,
        data=home / 'data',
        downloads=home / 'downloads',
        materials=home / 'material_center',
        buyershow=home / 'buyershow',
    )
    storage = FreeStudioStorage(home / 'free_studio')
    session, turn = storage.create_or_append_turn_sync(
        session_id=None,
        title='acme 自由作品',
        prompt='商品置于浅色背景',
        effective_prompt='[参考图控制] 产品一致性 80/100\n商品置于浅色背景',
        model='acme/free-model',
        provider='acme',
        mode='edit',
        output_size='2k',
        aspect_ratio='2:3',
        resolved_aspect_ratio='2:3',
        target_pixels=(320, 480),
        count=2,
        references=[],
        reference_strengths={'product': 80},
    )
    image_id = turn['images'][0]['id']
    storage.record_image_success_sync(
        session['id'], turn['id'], image_id, png_bytes()
    )
    storage.record_image_failure_sync(
        session['id'], turn['id'], turn['images'][1]['id'], '离线示例失败'
    )
    engine = create_async_engine(f'sqlite+aiosqlite:///{tmp_path / "db"}')
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)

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
        id='acme-member',
        role='member',
        is_active=True,
    )
    with TestClient(app) as client:
        yield SimpleNamespace(
            client=client,
            app=app,
            storage=storage,
            session_id=session['id'],
            turn_id=turn['id'],
            image_id=image_id,
            paths=paths,
        )
    await engine.dispose()


def test_free_studio_successes_aggregate_with_prompt_and_original_handoff(
    free_library,
):
    state = free_library
    before = state.storage.state_file.read_bytes()
    listed = state.client.get(f'{ROOT}/images?source=free_studio')
    assert listed.status_code == 200
    data = listed.json()
    assert data['total'] == 1
    record = data['items'][0]
    assert record['id'] == f'free_studio:{state.image_id}'
    assert record['source'] == 'free_studio'
    assert record['prompt'].startswith('[参考图控制] 产品一致性 80/100')
    assert record['custom_prompt'] == '商品置于浅色背景'
    assert record['prompt_origin'] == 'recorded'
    assert record['session_id'] == state.session_id
    assert record['turn_id'] == state.turn_id
    assert record['review_status'] == 'unreviewed'
    assert record['ai_review'] is record['human_review'] is None
    assert state.storage.state_file.read_bytes() == before
    detail = state.client.get(f'{ROOT}/images/{record["id"]}').json()
    assert detail['model'] == 'acme/free-model'
    thumbnail = state.client.get(record['thumbnail_url'])
    assert thumbnail.status_code == 200
    with Image.open(io.BytesIO(thumbnail.content)) as image:
        assert image.size == (320, 320)
    handoff = state.client.get(f'{ROOT}/images/{record["id"]}/redraw').json()
    assert handoff['version'] == 1
    assert handoff['target'] == 'free_studio'
    assert handoff['candidate_id'] == state.image_id
    assert handoff['session_id'] == state.session_id
    assert handoff['turn_id'] == state.turn_id
    assert handoff['reference_image_url'] == record['image_url']


def test_free_studio_trace_and_multi_tag_download_use_local_bytes(free_library):
    state = free_library
    key = f'free_studio:{state.image_id}'
    saved = state.client.put(
        f'{ROOT}/images/{key}/tags',
        json={
            'tags': ['海报', '活动'],
        },
    )
    assert saved.status_code == 200
    selected = state.client.get(f'{ROOT}/traces?tag=海报').json()
    assert selected['total'] == 1
    zip_response = state.client.get(f'{ROOT}/traces/{key}/archive.zip')
    assert zip_response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(zip_response.content)) as archive:
        assert len(archive.namelist()) == 2
        prompt = archive.read('prompt.txt').decode('utf-8')
        assert 'acme/free-model' in prompt
        assert '产品一致性 80/100' in prompt
        assert '商品置于浅色背景' in prompt
        assert archive.read(f'{state.image_id}.png') == png_bytes()
    assert (
        state.client.post(
            f'{ROOT}/download.zip',
            json={
                'image_ids': [key],
            },
        ).status_code
        == 200
    )
    deleted = state.client.request(
        'DELETE', f'{ROOT}/tags', json={'tag': '海报'}
    )
    assert deleted.json()['removed_from'] == 1


def test_free_studio_deleted_results_disappear_from_every_library_route(
    free_library,
):
    state = free_library
    state.storage.delete_turn_part_sync(
        state.session_id, state.turn_id, part='results'
    )
    assert (
        state.client.get(f'{ROOT}/images?source=free_studio').json()['total']
        == 0
    )
    key = f'free_studio:{state.image_id}'
    for suffix in ('', '/file', '/thumbnail', '/download', '/redraw'):
        assert (
            state.client.get(f'{ROOT}/images/{key}{suffix}').status_code == 404
        )
    assert (
        state.client.get(f'{ROOT}/traces/{key}/archive.zip').status_code == 404
    )


def test_free_studio_snapshot_traversal_never_enters_whitelist(
    free_library, tmp_path
):
    state = free_library
    outside = tmp_path / 'outside.png'
    outside.write_bytes(png_bytes())
    path = state.storage.state_file
    original = json.loads(path.read_text(encoding='utf-8'))
    session = original['sessions'][state.session_id]
    session['id'] = str(tmp_path)
    session['turns'][0]['id'] = '.'
    session['turns'][0]['images'][0]['filename'] = 'outside.png'
    path.write_text(json.dumps(original), encoding='utf-8')
    response = state.client.get(f'{ROOT}/images?source=free_studio')
    assert response.status_code == 200
    assert response.json()['total'] == 0
    assert (
        state.client.get(
            f'{ROOT}/images/free_studio:{state.image_id}/file'
        ).status_code
        == 404
    )


def test_free_studio_uses_source_shared_login_policy_and_rejects_signed_out_user(
    free_library,
):
    state = free_library
    assert (
        state.client.get(f'{ROOT}/images?source=free_studio').json()['total']
        == 1
    )

    def signed_out():
        raise HTTPException(401, 'Not authenticated')

    state.app.dependency_overrides[get_current_user] = signed_out
    key = f'free_studio:{state.image_id}'
    for url in (
        f'images/{key}',
        f'images/{key}/file',
        f'images/{key}/thumbnail',
        f'images/{key}/redraw',
        f'traces/{key}/archive.zip',
        'images?source=free_studio',
        'tags',
    ):
        assert state.client.get(f'{ROOT}/{url}').status_code == 401
    assert (
        state.client.post(
            f'{ROOT}/download.zip',
            json={
                'image_ids': [key],
            },
        ).status_code
        == 401
    )
    assert (
        state.client.put(
            f'{ROOT}/images/{key}/tags',
            json={
                'tags': ['acme'],
            },
        ).status_code
        == 401
    )
