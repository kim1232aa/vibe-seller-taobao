"""Real-wiring tests for 10-step batch runner, acoustic routes, Muse import & lifespan."""

from __future__ import annotations

import asyncio
import io
import json
from pathlib import Path
import subprocess
import time
from types import SimpleNamespace
import zipfile

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
import pytest

from app import main as app_main
from app.auth import get_current_user
from app.routers.video_studio import (
    cached_batch_service_count,
    get_batch_service,
    router as video_studio_router,
    shutdown_batch_services,
)
from app.video_studio import storage
from app.video_studio.batch_models import (
    PIPELINE_STEPS,
    BatchImage,
    BatchItem,
    BatchJob,
    BatchStartOptions,
    BatchStep,
)
from app.video_studio.batch_store import BatchStore
from app.video_studio.media import probe_media_sync, resolve_ffmpeg_bin
from app.video_studio.schemas import (
    CreateProjectRequest,
    ProjectStatus,
    ScriptDraftState,
    StoryboardShot,
)

pytestmark = pytest.mark.unit


def _make_png_bytes(size: tuple[int, int] = (240, 320)) -> bytes:
    buf = io.BytesIO()
    Image.new('RGB', size, (235, 240, 248)).save(buf, format='PNG')
    return buf.getvalue()


def _write_tone_mp4(
    path: Path, *, width: int = 480, height: int = 640, duration: float = 2.0
) -> Path:
    ffmpeg_bin = resolve_ffmpeg_bin()
    path.parent.mkdir(parents=True, exist_ok=True)
    res = subprocess.run(
        [
            ffmpeg_bin,
            '-y',
            '-f',
            'lavfi',
            '-i',
            f'color=c=white:s={width}x{height}:d={duration:.2f}:r=15',
            '-f',
            'lavfi',
            '-i',
            f'sine=frequency=210:duration={duration:.2f}',
            '-c:v',
            'libx264',
            '-preset',
            'ultrafast',
            '-c:a',
            'aac',
            '-shortest',
            str(path),
        ],
        capture_output=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr.decode('utf-8', 'replace')
    return path


def _write_fake_tts_sync(mp3_p: Path, srt_p: Path, text: str) -> int:
    ffmpeg_bin = resolve_ffmpeg_bin()
    mp3_p.parent.mkdir(parents=True, exist_ok=True)
    res = subprocess.run(
        [
            ffmpeg_bin,
            '-y',
            '-f',
            'lavfi',
            '-i',
            'anullsrc=r=16000:cl=mono',
            '-t',
            '1.00',
            '-c:a',
            'libmp3lame',
            str(mp3_p),
        ],
        capture_output=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr.decode('utf-8', 'replace')
    srt_p.parent.mkdir(parents=True, exist_ok=True)
    srt_p.write_text(
        f'1\n00:00:00,000 --> 00:00:01,000\n{text}\n\n',
        encoding='utf-8',
    )
    return mp3_p.stat().st_size


def _make_fake_tts_coro():
    async def _fake_tts(
        text: str,
        output_mp3: str | Path,
        output_srt: str | Path,
        *,
        voice: str = 'zh-CN-XiaoxiaoNeural',
        rate: str = '+0%',
    ) -> dict:
        del rate
        mp3_p = Path(output_mp3)
        srt_p = Path(output_srt)
        size = await asyncio.to_thread(_write_fake_tts_sync, mp3_p, srt_p, text)
        return {
            'ok': True,
            'voice': voice,
            'text': text,
            'mp3_path': str(mp3_p),
            'srt_path': str(srt_p),
            'size_bytes': size,
        }

    return _fake_tts


@pytest.fixture
def real_vs_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> TestClient:
    vibe_home = tmp_path / 'vibe_home'
    vibe_home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv('VIBE_HOME', str(vibe_home))
    monkeypatch.delenv('VIDEO_STUDIO_DIR', raising=False)
    monkeypatch.delenv('JIANYING_DRAFT_DIRS', raising=False)
    asyncio.run(shutdown_batch_services())

    app = FastAPI()
    app.include_router(video_studio_router)
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id='u-1', username='tester', role='admin'
    )
    with TestClient(app) as client:
        yield client
    asyncio.run(shutdown_batch_services())


def test_real_default_get_batch_service_runs_all_10_steps_without_501(
    real_vs_client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify default get_batch_service() executes all 10 steps without 501."""
    async def _fake_gateway(**kwargs) -> ScriptDraftState:
        assets = kwargs['assets']
        aid = assets[0].asset_id
        return ScriptDraftState(
            model_used='auto/gemini-4-hydrogen',
            summary='批处理真实接线主图脚本',
            voiceover_script='开箱实测超能装，桌面一秒变整洁。',
            shots=[
                StoryboardShot(
                    shot_id='S1',
                    shot_index=1,
                    start_sec=0.0,
                    end_sec=2.5,
                    duration_sec=2.5,
                    camera_move='俯拍展示',
                    visual_prompt='Clean desk shot 1',
                    spoken_line='开箱实测超能装，',
                    subtitle_text='超能装收纳',
                    image_asset_id=aid,
                ),
                StoryboardShot(
                    shot_id='S2',
                    shot_index=2,
                    start_sec=2.5,
                    end_sec=5.2,
                    duration_sec=2.7,
                    camera_move='特写',
                    visual_prompt='Clean desk shot 2',
                    spoken_line='桌面一秒变整洁。',
                    subtitle_text='一秒整洁',
                    image_asset_id=aid,
                ),
            ],
        )

    monkeypatch.setattr(
        'app.video_studio.service.generate_storyboard_via_gateway',
        _fake_gateway,
    )
    monkeypatch.setattr('app.video.tts.generate_voiceover', _make_fake_tts_coro())

    up_res = real_vs_client.post(
        '/api/video-studio/batch/images/upload',
        files=[('files', ('prod.png', _make_png_bytes(), 'image/png'))],
    )
    assert up_res.status_code == 200
    uploaded_imgs = up_res.json()['images']
    assert len(uploaded_imgs) == 1
    assert real_vs_client.get(uploaded_imgs[0]['preview_url']).status_code == 200

    out_dir = tmp_path / 'batch_out'
    start_res = real_vs_client.post(
        '/api/video-studio/batch/start',
        json={
            'output_dir': str(out_dir),
            'model': 'taobao-main-video',
            'ratio': '3:4',
            'duration': '5',
            'resolution': '480p',
            'concurrency': 2,
            'images': [
                {
                    'file': uploaded_imgs[0]['file'],
                    'original_name': uploaded_imgs[0]['original_name'],
                    'mime_type': uploaded_imgs[0]['mime_type'],
                    'size_bytes': uploaded_imgs[0]['size_bytes'],
                }
            ],
            'urls': [
                'https://item.taobao.com/item.htm?id=100000000001',
                'https://www.tiktok.com/@u/video/1000000000000000002',
            ],
        },
    )
    assert start_res.status_code == 200

    # Poll /api/video-studio/batch/current on the live TestClient loop
    deadline = time.monotonic() + 30.0
    cur_pub = None
    while time.monotonic() < deadline:
        cur_pub = real_vs_client.get('/api/video-studio/batch/current').json()
        if cur_pub and cur_pub['status'] in ('done', 'failed', 'stopped'):
            break
        time.sleep(0.1)

    assert cur_pub is not None
    assert cur_pub['status'] == 'done', cur_pub
    svc = get_batch_service()
    job = svc.store.load()
    assert job is not None
    for it in job.items:
        assert it.status == 'done'
        assert it.done == [s.value for s in PIPELINE_STEPS]
        assert it.project_id.startswith('vs_')
        saved_mp4 = Path(it.file)
        assert saved_mp4.is_file()
        meta = probe_media_sync(saved_mp4)
        assert (meta.width, meta.height) == (480, 640)

    tb_proj = storage.get_project_sync(job.items[0].project_id)
    assert tb_proj.item_id == '100000000001'
    assert tb_proj.confirmations.images.confirmed is True
    assert tb_proj.confirmations.script.confirmed is True
    assert tb_proj.confirmations.output.confirmed is True
    assert tb_proj.draft.summary_json != ''


@pytest.mark.asyncio
async def test_real_batch_stop_resume_and_stage1_acoustic_reference(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    vibe_home = tmp_path / 'vibe_home'
    vibe_home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv('VIBE_HOME', str(vibe_home))
    monkeypatch.delenv('VIDEO_STUDIO_DIR', raising=False)
    monkeypatch.delenv('JIANYING_DRAFT_DIRS', raising=False)
    await shutdown_batch_services()

    ref_mp4 = await asyncio.to_thread(
        _write_tone_mp4,
        vibe_home / 'stores' / 'tb_demo' / 'ref_voice.mp4',
        duration=2.0,
    )
    prod_img_path = vibe_home / 'stores' / 'tb_demo' / 'item.png'
    await asyncio.to_thread(
        lambda: (
            prod_img_path.parent.mkdir(parents=True, exist_ok=True),
            prod_img_path.write_bytes(_make_png_bytes()),
        )
    )
    batch_upload_dir = vibe_home / 'video_studio' / 'batch-images'
    await asyncio.to_thread(
        lambda: (
            batch_upload_dir.mkdir(parents=True, exist_ok=True),
            (batch_upload_dir / 'prod_demo.png').write_bytes(_make_png_bytes()),
        )
    )

    gate_hit = asyncio.Event()
    allow_stage3 = {'open': False}

    async def _gated_gateway(**kwargs) -> ScriptDraftState:
        if not allow_stage3['open']:
            gate_hit.set()
            await asyncio.sleep(30)
        aid = kwargs['assets'][0].asset_id
        return ScriptDraftState(
            model_used='auto/gemini-4-hydrogen',
            summary='断点续跑验证',
            voiceover_script='断点续跑成功。',
            shots=[
                StoryboardShot(
                    shot_id='S1',
                    shot_index=1,
                    start_sec=0.0,
                    end_sec=2.0,
                    duration_sec=2.0,
                    camera_move='特写',
                    visual_prompt='product',
                    spoken_line='断点续跑成功。',
                    subtitle_text='断点续跑',
                    image_asset_id=aid,
                )
            ],
        )

    monkeypatch.setattr(
        'app.video_studio.service.generate_storyboard_via_gateway',
        _gated_gateway,
    )
    monkeypatch.setattr('app.video.tts.generate_voiceover', _make_fake_tts_coro())

    svc = get_batch_service()
    out_dir = tmp_path / 'resume_out'
    await svc.start(
        BatchStartOptions(
            output_dir=str(out_dir),
            model='taobao-main-video',
            ratio='3:4',
            duration='5',
            resolution='480p',
            concurrency=1,
            images=[
                BatchImage(
                    file='prod_demo.png',
                    original_name='prod_demo.png',
                    mime_type='image/png',
                    size_bytes=120,
                )
            ],
            urls=['https://item.taobao.com/item.htm?id=200000000002'],
            reference_video_path=str(ref_mp4),
        )
    )
    await asyncio.wait_for(gate_hit.wait(), timeout=10.0)
    await svc.stop()
    await svc.wait()

    stopped = await asyncio.to_thread(svc.store.load)
    assert stopped is not None
    assert stopped.status == 'stopped'
    assert BatchStep.STAGE1.value in stopped.items[0].done
    assert BatchStep.STAGE3.value not in stopped.items[0].done
    pid = stopped.items[0].project_id
    proj_mid = await asyncio.to_thread(storage.get_project_sync, pid)
    assert proj_mid.acoustic_analysis is not None
    assert len(proj_mid.acoustic_analysis['sentences']) >= 1

    allow_stage3['open'] = True
    await svc.resume()
    await svc.wait()
    done_job = await asyncio.to_thread(svc.store.load)
    assert done_job is not None
    assert done_job.status == 'done'
    saved_exists = await asyncio.to_thread(Path(done_job.items[0].file).is_file)
    assert saved_exists is True
    await shutdown_batch_services()


def test_acoustic_routes_and_muse_import_flow(
    real_vs_client: TestClient, tmp_path: Path
) -> None:
    vibe_home = Path(tmp_path / 'vibe_home')
    tone_mp4 = _write_tone_mp4(
        vibe_home / 'stores' / 'tb_demo' / 'sample_voice.mp4',
        duration=2.0,
    )

    proj = real_vs_client.post(
        '/api/video-studio/projects', json={'title': '声学与Muse测试项目'}
    ).json()
    pid = proj['id']

    srt = '1\n00:00:00,000 --> 00:00:01,500\nhello world check!\n'
    ac_up = real_vs_client.post(
        '/api/video-studio/acoustic/upload',
        files={'file': ('voice.mp4', tone_mp4.read_bytes(), 'video/mp4')},
        data={'srt_text': srt, 'project_id': pid},
    )
    assert ac_up.status_code == 200
    ac_data = ac_up.json()
    assert ac_data['sentences'][0]['gender'] == '女声'
    assert 180 <= ac_data['sentences'][0]['f0_hz'] <= 230
    assert storage.get_project_sync(pid).acoustic_analysis is not None

    ac_local = real_vs_client.post(
        '/api/video-studio/acoustic/analyze',
        json={'path': str(tone_mp4), 'slice_seconds': 1.0},
    )
    assert ac_local.status_code == 200
    assert len(ac_local.json()['sentences']) == 2

    muse_mp4 = _write_tone_mp4(tmp_path / 'muse_merged.mp4', duration=6.0)
    muse_res = real_vs_client.post(
        f'/api/video-studio/projects/{pid}/muse/import',
        files={
            'video': ('merged.mp4', muse_mp4.read_bytes(), 'video/mp4'),
            'srt': ('merged.srt', srt.encode('utf-8'), 'application/x-subrip'),
        },
    )
    assert muse_res.status_code == 200
    muse_proj = muse_res.json()
    gid = muse_proj['muse']['group']['id']
    assert gid.startswith('vgrp_')

    draft_res = real_vs_client.post(
        f'/api/video-studio/projects/{pid}/draft',
        json={'draft_name': 'MuseImportedDraft', 'mode': 'muse'},
    )
    assert draft_res.status_code == 200
    assert draft_res.json()['draft']['zip_rel_path'] == 'drafts/MuseImportedDraft.zip'
    assert '"has_subtitles": true' in draft_res.json()['draft']['summary_json']

    zip_dl = real_vs_client.get(f'/api/video-studio/projects/{pid}/draft/download')
    assert zip_dl.status_code == 200
    with zipfile.ZipFile(io.BytesIO(zip_dl.content)) as zf:
        assert 'draft_content.json' in zf.namelist()

    conf = real_vs_client.post(
        f'/api/video-studio/projects/{pid}/confirm-output',
        json={'confirm_video': True, 'confirm_draft': True},
    )
    assert conf.status_code == 200
    assert conf.json()['status'] == 'completed'

    wb_status = real_vs_client.get(
        f'/api/video-studio/projects/{pid}/writeback?muse_group_id={gid}'
    )
    assert wb_status.status_code == 200
    assert wb_status.json()['can_publish'] is True
    assert wb_status.json()['validation']['ok'] is True


def test_app_lifespan_recovers_interrupted_projects_and_shuts_down_batches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vibe_home = tmp_path / 'vibe_home'
    vibe_home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv('VIBE_HOME', str(vibe_home))
    monkeypatch.delenv('VIDEO_STUDIO_DIR', raising=False)
    asyncio.run(shutdown_batch_services())

    proj = storage.create_project_sync(CreateProjectRequest(title='重启自动扫描验证'))
    _write_tone_mp4(
        storage.project_dir(proj.id) / 'stage7' / 'merged-video.mp4',
        duration=2.0,
    )
    storage.update_project_sync(
        proj.id,
        lambda p: p.model_copy(
            update={'status': ProjectStatus.RUNNING, 'current_step': 'compose'}
        ),
    )

    bstore = BatchStore(vibe_home / 'video_studio' / 'batch-job.json')
    bstore.save(
        BatchJob(
            id='batch_deadbeef',
            status='running',
            output_dir=str(tmp_path / 'out'),
            items=[
                BatchItem(
                    url='https://item.taobao.com/item.htm?id=300000000003',
                    project_id=proj.id,
                    status='running',
                    step='stage7',
                    done=['create', 'resolve'],
                )
            ],
        )
    )

    with TestClient(app_main.app):
        recovered = storage.get_project_sync(proj.id)
        assert recovered.status == ProjectStatus.VIDEO_READY
        assert recovered.recovery_info.claim_action == 'claimed_existing_video'

        reconciled = bstore.load()
        assert reconciled is not None
        assert reconciled.status == 'stopped'
        assert reconciled.items[0].status == 'stopped'

        bstore.update(
            lambda j: setattr(j, 'status', 'done')
            or setattr(j.items[0], 'status', 'done')
        )
        get_batch_service()
        assert cached_batch_service_count() >= 1

    assert cached_batch_service_count() == 0
    after_shutdown = bstore.load()
    assert after_shutdown is not None
    assert after_shutdown.status == 'done'
    assert (
        json.loads(
            (vibe_home / 'video_studio' / 'batch-job.json').read_text(
                encoding='utf-8'
            )
        )['status']
        == 'done'
    )
