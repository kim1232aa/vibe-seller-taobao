"""Starting a video project from a workbench item, not a blank form.

The 3:4 workbench knows which product it is working on. A video project
started from there must carry that product identity (store + item), so the
result can be written back to the same product and found again later.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.auth import get_current_user
from app.database import get_db
from app.main_3_4 import repository as repo
from app.models.base import Base
from app.models.main_3_4 import Main34Candidate, Main34Item
from app.models.store import Store
from app.routers.video_studio import router as video_studio_router
from app.video_studio import storage
from app.video_studio.media import resolve_ffmpeg_bin
from app.video_studio.schemas import ProjectStatus

pytestmark = pytest.mark.unit


@pytest.fixture
def vs_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    vibe_home = tmp_path / 'vibe_home'
    vibe_home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv('VIBE_HOME', str(vibe_home))
    monkeypatch.delenv('VIDEO_STUDIO_DIR', raising=False)
    monkeypatch.delenv('JIANYING_DRAFT_DIRS', raising=False)

    monkeypatch.setattr(repo, 'VIBE_SELLER_DIR', vibe_home)
    image_dir = vibe_home / 'main_3_4'
    image_dir.mkdir()
    image = io.BytesIO()
    Image.new('RGB', (30, 40), 'navy').save(image, format='PNG')
    image_bytes = image.getvalue()
    (image_dir / 'approved.png').write_bytes(image_bytes)
    engine = create_async_engine(f'sqlite+aiosqlite:///{tmp_path}/test.db')
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def seed():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as db:
            db.add_all([
                Store(id='store-a', name='acme', platforms='["taobao"]'),
                Store(id='store-b', name='other', platforms='["taobao"]'),
            ])
            for suffix in ('1', '2', '3'):
                db.add(
                    Main34Item(
                        id=f'row-{suffix}',
                        store_id='store-a',
                        item_id=f'10000000000{suffix}',
                        title='Example widget',
                    )
                )
            for suffix in ('1', '2'):
                db.add(
                    Main34Candidate(
                        candidate_id=f'approved-{suffix}',
                        workbench_item_id=f'row-{suffix}',
                        store_id='store-a',
                        item_id=f'10000000000{suffix}',
                        slot_index=1,
                        target_aspect='3:4',
                        image_path=str(image_dir / 'approved.png'),
                        generation_method='upload',
                        human_review=json.dumps({'decision': 'approve'}),
                    )
                )
            await db.commit()

    asyncio.run(seed())

    async def session():
        db = sessions()
        try:
            yield db
        finally:
            await db.close()

    app = FastAPI()
    app.include_router(video_studio_router)
    app.state.sessions = sessions
    app.state.image_bytes = image_bytes
    app.state.image_path = str(image_dir / 'approved.png')
    app.dependency_overrides[get_db] = session
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id='u-1', username='tester', role='admin'
    )
    try:
        with TestClient(app) as client:
            yield client
    finally:
        asyncio.run(engine.dispose())


def test_create_project_from_item_carries_store_and_item(vs_client) -> None:
    res = vs_client.post(
        '/api/video-studio/projects/from-item',
        json={
            'store_id': 'store-a',
            'item_id': '100000000001',
            'title': 'Example widget',
            'product_name': 'Example widget',
            'selling_points': ['compact'],
        },
    )

    assert res.status_code == 200, res.text
    body = res.json()
    assert body['store_id'] == 'store-a'
    assert body['item_id'] == '100000000001'
    assert body['title'] == 'Example widget'


def test_projects_for_an_item_can_be_listed_back(vs_client) -> None:
    created = vs_client.post(
        '/api/video-studio/projects/from-item',
        json={
            'store_id': 'store-a',
            'item_id': '100000000002',
            'title': 'Second widget',
        },
    ).json()

    listed = vs_client.get(
        '/api/video-studio/projects',
        params={'store_id': 'store-a', 'item_id': '100000000002'},
    )

    assert listed.status_code == 200
    rows = listed.json()
    assert created['id'] in [p['id'] for p in rows]
    assert all(p['item_id'] == '100000000002' for p in rows)


def test_from_item_requires_an_item_id(vs_client) -> None:
    res = vs_client.post(
        '/api/video-studio/projects/from-item',
        json={'store_id': 'store-a', 'title': 'No item'},
    )

    assert res.status_code == 400


def test_from_item_imports_confirmed_images_without_retyping(vs_client):
    res = vs_client.post(
        '/api/video-studio/projects/from-item',
        json={'store_id': 'store-a', 'item_id': '100000000001'},
    )
    assert res.status_code == 200, res.text
    project = res.json()
    assert project['title'] == 'Example widget'
    assert project['product_name'] == 'Example widget'
    assert len(project['assets']) == 1
    asset = project['assets'][0]
    assert (asset['width'], asset['height']) == (30, 40)
    assert (
        asset['sha256']
        == hashlib.sha256(vs_client.app.state.image_bytes).hexdigest()
    )
    assert vs_client.get(asset['preview_url']).content == (
        vs_client.app.state.image_bytes
    )
    assert project['confirmations']['images']['confirmed'] is True
    assert project['confirmations']['script']['confirmed'] is False
    assert project['confirmations']['output']['confirmed'] is False


def test_from_item_only_uses_active_approved_portrait_candidates(vs_client):
    async def seed_more():
        async with vs_client.app.state.sessions() as db:
            for cid, slot, aspect, review, created in (
                ('old-approved', 2, '3:4', 'approve', '2026-01-01'),
                ('new-pending', 2, '3:4', None, '2026-01-02'),
                ('square', 1, '1:1', 'approve', '2026-01-02'),
                ('rejected', 3, '3:4', 'reject', '2026-01-02'),
            ):
                db.add(
                    Main34Candidate(
                        candidate_id=cid,
                        workbench_item_id='row-1',
                        store_id='store-a',
                        item_id='100000000001',
                        slot_index=slot,
                        target_aspect=aspect,
                        image_path=vs_client.app.state.image_path,
                        generation_method='upload',
                        human_review=json.dumps({'decision': review}),
                        created_at=created,
                    )
                )
            await db.commit()

    asyncio.run(seed_more())
    res = vs_client.post(
        '/api/video-studio/projects/from-item',
        json={
            'store_id': 'store-a',
            'item_id': '100000000001',
            'title': 'Example widget',
        },
    )
    assert res.status_code == 200, res.text
    assert len(res.json()['assets']) == 1


@pytest.mark.parametrize(
    ('store_id', 'item_id', 'status'),
    [
        ('store-a', 'not-found', 404),
        ('store-b', '100000000001', 404),
        ('store-a', '100000000003', 409),
        ('', '100000000001', 400),
    ],
)
def test_from_item_rejects_missing_product_or_confirmation(
    vs_client, store_id, item_id, status
):
    res = vs_client.post(
        '/api/video-studio/projects/from-item',
        json={
            'store_id': store_id,
            'item_id': item_id,
            'title': 'Example widget',
        },
    )
    assert res.status_code == status, res.text
    assert vs_client.get('/api/video-studio/projects').json() == []


def test_from_item_can_reopen_existing_project_instead_of_duplicating(
    vs_client,
):
    body = {
        'store_id': 'store-a',
        'item_id': '100000000001',
        'title': 'Example widget',
        'reuse_existing': True,
    }
    first = vs_client.post('/api/video-studio/projects/from-item', json=body)
    second = vs_client.post('/api/video-studio/projects/from-item', json=body)
    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    assert first.json()['id'] == second.json()['id']
    assert len(vs_client.get('/api/video-studio/projects').json()) == 1


def test_from_item_repairs_a_legacy_empty_bound_project(vs_client):
    old = vs_client.post(
        '/api/video-studio/projects',
        json={
            'title': 'Example widget',
            'store_id': 'store-a',
            'item_id': '100000000001',
        },
    ).json()
    res = vs_client.post(
        '/api/video-studio/projects/from-item',
        json={
            'store_id': 'store-a',
            'item_id': '100000000001',
            'reuse_existing': True,
        },
    )
    assert res.status_code == 200, res.text
    assert res.json()['id'] == old['id']
    assert len(res.json()['assets']) == 1
    assert res.json()['confirmations']['images']['confirmed'] is True


def _open_confirmed_product_video(vs_client, *, second_image=False):
    if second_image:
        path = Path(vs_client.app.state.image_path).with_name('side.png')
        Image.new('RGB', (120, 160), 'red').save(path)

        async def seed_side_image():
            async with vs_client.app.state.sessions() as db:
                db.add(
                    Main34Candidate(
                        candidate_id='side-image',
                        workbench_item_id='row-1',
                        store_id='store-a',
                        item_id='100000000001',
                        slot_index=2,
                        target_aspect='3:4',
                        image_path=str(path),
                        generation_method='upload',
                        human_review=json.dumps({'decision': 'approve'}),
                    )
                )
                await db.commit()

        asyncio.run(seed_side_image())

    res = vs_client.post(
        '/api/video-studio/projects/from-item',
        json={'store_id': 'store-a', 'item_id': '100000000001'},
    )
    assert res.status_code == 200, res.text
    project = res.json()
    prefix = '/api/video-studio/projects/' + project['id']
    assert len(project['assets']) == (2 if second_image else 1)
    res = vs_client.put(
        f'{prefix}/script',
        json={
            'voiceover_script': 'Example voiceover',
            'shots': [{
                'shot_index': 1,
                'duration_sec': 1.0,
                'image_asset_id': project['assets'][-1]['asset_id'],
            }],
        },
    )
    assert res.status_code == 200, res.text
    res = vs_client.post(f'{prefix}/confirm-script', json={})
    assert res.status_code == 200, res.text
    return project['id'], prefix


def _decode_selected_frames(path, *indices):
    selection = '+'.join(f'eq(n\\,{index})' for index in indices)
    proc = subprocess.run(
        [resolve_ffmpeg_bin(), '-v', 'error', '-i', str(path),
         '-vf', f'select={selection}', '-vsync', '0', '-f', 'rawvideo',
         '-pix_fmt', 'rgb24', '-threads', '1', '-'],
        capture_output=True,
        check=True,
    )
    size = (1080, 1440)
    stride = size[0] * size[1] * 3
    assert len(proc.stdout) == stride * len(indices)
    return [
        Image.frombytes('RGB', size, proc.stdout[i:i + stride])
        for i in range(0, len(proc.stdout), stride)
    ]


def _navy_bounds(frame):
    blue = frame.getchannel('B').point(lambda v: 255 if v < 160 else 0)
    return blue.getbbox()


def test_item_default_carousel_uses_all_confirmed_images_and_keeps_cover(
    vs_client,
):
    Image.new('RGB', (120, 160), 'navy').save(vs_client.app.state.image_path)
    pid, prefix = _open_confirmed_product_video(vs_client, second_image=True)
    legacy = vs_client.post(f'{prefix}/compose', json={'fps': 29})
    output = storage.project_dir(pid) / 'stage7' / 'merged-video.mp4'
    assert legacy.status_code == 200, legacy.text
    legacy_hash = legacy.json()['video']['input_hash']
    storage.update_project_sync(
        pid,
        lambda p: p.model_copy(update={
            'status': ProjectStatus.PAUSED_INTERRUPTED,
            'current_step': 'compose',
        }),
    )

    composed = vs_client.post(f'{prefix}/compose', json={})
    assert composed.status_code == 200, composed.text
    video = composed.json()['video']
    meta = video['meta']
    assert (meta['width'], meta['height'], meta['fps']) == (1080, 1440, 30)
    assert meta['vcodec'] == 'h264'
    assert not meta['has_audio']
    assert not video['include_audio']
    assert meta['duration'] >= 5.0
    assert video['input_hash'] != legacy_hash

    cover, zoomed, flip, second = _decode_selected_frames(output, 0, 45, 68, 80)
    cover_box = _navy_bounds(cover)
    zoom_box = _navy_bounds(zoomed)
    flip_box = _navy_bounds(flip)
    assert cover_box is not None
    assert zoom_box is not None
    assert flip_box is not None
    cw, ch = cover_box[2] - cover_box[0], cover_box[3] - cover_box[1]
    assert (cw, ch) == (120, 160)
    assert zoom_box[2] - zoom_box[0] > cw
    assert flip_box[2] - flip_box[0] < cw / 2
    assert flip_box[3] - flip_box[1] == ch
    assert min(cover.getpixel((0, 0))) >= 250
    assert cover.getpixel((540, 720))[2] > 110
    assert second.getpixel((540, 720))[0] > 230

    repeat = vs_client.post(f'{prefix}/compose', json={})
    assert repeat.status_code == 200, repeat.text
    assert repeat.json()['recovery_info']['claim_action'] == (
        'claimed_existing_video'
    )
    storage.update_project_sync(
        pid,
        lambda p: p.model_copy(update={
            'status': ProjectStatus.PAUSED_INTERRUPTED,
            'current_step': 'compose',
        }),
    )
    reverted = vs_client.post(f'{prefix}/compose', json={'fps': 29})
    assert reverted.status_code == 200, reverted.text
    assert reverted.json()['video']['meta']['fps'] == 29
    assert reverted.json()['video']['input_hash'] == legacy_hash


def test_item_explicit_static_and_existing_voiceover_keep_static_render(
    vs_client,
):
    cover = Image.new('RGB', (120, 160), 'white')
    cover.paste('navy', (24, 24, 96, 136))
    cover.save(vs_client.app.state.image_path)
    pid, prefix = _open_confirmed_product_video(vs_client)
    static = vs_client.post(f'{prefix}/compose', json={
        'mode': 'static', 'include_audio': False,
    })
    assert static.status_code == 200, static.text
    assert static.json()['video']['meta']['has_audio'] is False
    output = storage.project_dir(pid) / 'stage7' / 'merged-video.mp4'
    start, later = _decode_selected_frames(output, 0, 20)
    bounds = _navy_bounds(start)
    assert bounds is not None
    assert _navy_bounds(later) == bounds

    audio = storage.project_dir(pid) / 'audio' / 'voiceover.mp3'
    audio.parent.mkdir(exist_ok=True)
    subprocess.run(
        [resolve_ffmpeg_bin(), '-v', 'error', '-f', 'lavfi', '-i',
         'anullsrc=r=16000:cl=mono', '-t', '1', '-c:a', 'libmp3lame',
         str(audio)],
        capture_output=True,
        check=True,
    )
    storage.update_project_sync(
        pid,
        lambda p: p.model_copy(update={
            'tts': p.tts.model_copy(update={
                'mp3_rel_path': 'audio/voiceover.mp3', 'input_hash': 'test-tts',
            }),
        }),
    )
    voiced = vs_client.post(f'{prefix}/compose', json={})
    assert voiced.status_code == 200, voiced.text
    assert voiced.json()['video']['meta']['has_audio'] is True
    start, later = _decode_selected_frames(output, 0, 20)
    assert _navy_bounds(start) == _navy_bounds(later) == bounds

    silent = vs_client.post(f'{prefix}/compose', json={'mode': 'carousel'})
    assert silent.status_code == 200, silent.text
    assert silent.json()['video']['meta']['has_audio'] is False
    assert silent.json()['video']['meta']['duration'] >= 5.0


def test_item_carousel_reports_missing_ffmpeg_without_replacing_old_video(
    vs_client, monkeypatch,
):
    pid, prefix = _open_confirmed_product_video(vs_client)
    static = vs_client.post(f'{prefix}/compose', json={'mode': 'static'})
    assert static.status_code == 200, static.text
    output = storage.project_dir(pid) / 'stage7' / 'merged-video.mp4'
    previous = output.read_bytes()
    monkeypatch.setenv(
        'VIDEO_STUDIO_FFMPEG_BIN', str(output.with_name('missing-ffmpeg'))
    )
    failed = vs_client.post(f'{prefix}/compose', json={'mode': 'carousel'})
    assert failed.status_code == 503, failed.text
    assert failed.json()['detail']['code'] == 'FFMPEG_UNAVAILABLE'
    assert output.read_bytes() == previous
    assert storage.get_project_sync(pid).status == ProjectStatus.FAILED


def test_from_item_checks_actual_image_aspect_before_creating(vs_client):
    Image.new('RGB', (40, 40), 'navy').save(
        vs_client.app.state.image_path, format='PNG'
    )
    res = vs_client.post(
        '/api/video-studio/projects/from-item',
        json={
            'store_id': 'store-a',
            'item_id': '100000000001',
        },
    )
    assert res.status_code == 409, res.text
    assert res.json()['detail']['code'] == 'MAIN_IMAGE_ASPECT_INVALID'
    assert vs_client.get('/api/video-studio/projects').json() == []
