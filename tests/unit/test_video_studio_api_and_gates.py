"""End-to-end API, human-confirmation gates, TTS & JianYing draft tests."""

from __future__ import annotations

import asyncio
import io
from pathlib import Path
import subprocess
from types import SimpleNamespace
import zipfile

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
import pytest

from app.auth import get_current_user
from app.routers.video_studio import router as video_studio_router
from app.video_studio import storage
from app.video_studio.media import resolve_ffmpeg_bin
from app.video_studio.schemas import ScriptDraftState, StoryboardShot

pytestmark = pytest.mark.unit


def _make_png_bytes(size: tuple[int, int] = (240, 240)) -> bytes:
    buf = io.BytesIO()
    Image.new('RGB', size, (235, 240, 248)).save(buf, format='PNG')
    return buf.getvalue()


def _write_real_silent_mp3(path: Path, duration: float = 1.0) -> int:
    ffmpeg_bin = resolve_ffmpeg_bin()
    path.parent.mkdir(parents=True, exist_ok=True)
    res = subprocess.run(
        [
            ffmpeg_bin,
            '-y',
            '-f',
            'lavfi',
            '-i',
            'anullsrc=r=16000:cl=mono',
            '-t',
            f'{duration:.2f}',
            '-c:a',
            'libmp3lame',
            str(path),
        ],
        capture_output=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr.decode('utf-8', 'replace')
    return path.stat().st_size


@pytest.fixture
def vs_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    vibe_home = tmp_path / 'vibe_home'
    vibe_home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv('VIBE_HOME', str(vibe_home))
    monkeypatch.delenv('VIDEO_STUDIO_DIR', raising=False)
    monkeypatch.delenv('JIANYING_DRAFT_DIRS', raising=False)

    app = FastAPI()
    app.include_router(video_studio_router)
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id='u-1', username='tester', role='admin'
    )
    with TestClient(app) as client:
        yield client


def test_catalog_and_strategy_recommendations(vs_client: TestClient) -> None:
    cat_res = vs_client.get('/api/video-studio/catalog')
    assert cat_res.status_code == 200
    data = cat_res.json()
    assert len(data['strategies']) == 30
    assert len(data['presets']) >= 23
    assert len(data['voices']) >= 7
    assert any(r['value'] == '3:4' for r in data['ratios'])
    assert any(r['value'] == '1:1' for r in data['ratios'])
    mode_ids = [m['id'] for m in data['prompt_modes']]
    assert mode_ids == [
        'taobao_storyboard',
        'stage4_unified',
        'muse_9image_reverse',
        'muse_shot_locked_dialogue',
    ]
    assert set(data['creative_prompts']) == {
        'taobao_storyboard_adapter',
        'stage4_unified',
        'muse_9image_reverse',
        'muse_shot_locked_dialogue',
    }
    assert 'character_asset_sheet' not in data['creative_prompts']

    rec_res = vs_client.post(
        '/api/video-studio/recommend-strategies',
        json={
            'product_name': '桌面收纳置物架',
            'selling_points': ['前后对比', '省空间'],
        },
    )
    assert rec_res.status_code == 200
    assert len(rec_res.json()['strategies']) >= 3


def test_end_to_end_pipeline_with_separate_human_confirmations_and_draft_safety(
    vs_client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Create project
    create_res = vs_client.post(
        '/api/video-studio/projects',
        json={
            'title': '双层桌面收纳盒',
            'product_name': '双层桌面收纳盒',
            'selling_points': ['分类收纳', '防水易擦'],
            'aspect_ratio': '3:4',
            'resolution': '480p',
            'style': '现代极简商业风',
            'strategy_id': 'combo_06',
            'preset_slot_id': 'main_01',
        },
    )
    assert create_res.status_code == 200
    proj = create_res.json()
    pid = proj['id']

    # 2. Upload image & reject unsafe path
    bad_local = vs_client.post(
        f'/api/video-studio/projects/{pid}/assets/local',
        json={'path': '../../etc/passwd'},
    )
    assert bad_local.status_code == 400

    up_res = vs_client.post(
        f'/api/video-studio/projects/{pid}/assets/upload',
        files={'file': ('product.png', _make_png_bytes(), 'image/png')},
    )
    assert up_res.status_code == 200
    proj = up_res.json()
    assert len(proj['assets']) == 1
    asset_id = proj['assets'][0]['asset_id']
    assert proj['confirmations']['images']['confirmed'] is False

    # 3. Generate script via mocked gateway
    async def _fake_gateway(**_kwargs) -> ScriptDraftState:
        return ScriptDraftState(
            model_used='auto/gemini-4-hydrogen',
            summary='桌面收纳前后反差演示',
            voiceover_script='桌面总是乱糟糟？用这款双层收纳盒三分钟整洁如新。',
            shots=[
                StoryboardShot(
                    shot_index=1,
                    duration_sec=1.0,
                    camera_move='俯拍对比',
                    visual_prompt='Cluttered desk before organizer',
                    spoken_line='桌面总是乱糟糟？',
                    subtitle_text='桌面杂乱痛点',
                    image_asset_id=asset_id,
                ),
                StoryboardShot(
                    shot_index=2,
                    duration_sec=1.0,
                    camera_move='特写展示',
                    visual_prompt='Tidy minimalist organizer on desk',
                    spoken_line='用这款双层收纳盒三分钟整洁如新。',
                    subtitle_text='双层分类收纳',
                    image_asset_id=asset_id,
                ),
            ],
        )

    monkeypatch.setattr(
        'app.video_studio.service.generate_storyboard_via_gateway',
        _fake_gateway,
    )
    script_res = vs_client.post(
        f'/api/video-studio/projects/{pid}/script/generate',
        json={'model': 'auto/gemini-4-hydrogen'},
    )
    assert script_res.status_code == 200
    assert script_res.json()['confirmations']['script']['confirmed'] is False

    # Edit script manually -> script remains unconfirmed
    edit_res = vs_client.put(
        f'/api/video-studio/projects/{pid}/script',
        json={
            'summary': '修改后创意概述',
            'voiceover_script': '桌面总杂乱？双层收纳盒一放搞定。',
            'shots': script_res.json()['script']['shots'],
        },
    )
    assert edit_res.status_code == 200
    assert edit_res.json()['confirmations']['script']['confirmed'] is False

    # 4. Separate human confirmation gates block downstream steps before confirmation
    blocked_tts = vs_client.post(
        f'/api/video-studio/projects/{pid}/tts',
        json={'voice': 'zh-CN-XiaoxiaoNeural'},
    )
    assert blocked_tts.status_code == 409

    # Confirm script first, still cannot compose before image confirmation
    conf_script = vs_client.post(
        f'/api/video-studio/projects/{pid}/confirm-script',
        json={'note': '文案口播确认'},
    )
    assert conf_script.status_code == 200
    assert conf_script.json()['confirmations']['script']['confirmed'] is True
    assert conf_script.json()['confirmations']['images']['confirmed'] is False

    blocked_compose = vs_client.post(
        f'/api/video-studio/projects/{pid}/compose',
        json={'aspect_ratio': '3:4', 'resolution': '480p'},
    )
    assert blocked_compose.status_code == 409

    # Confirm images separately
    conf_imgs = vs_client.post(
        f'/api/video-studio/projects/{pid}/confirm-images',
        json={'note': '主图构图确认'},
    )
    assert conf_imgs.status_code == 200
    assert conf_imgs.json()['confirmations']['images']['confirmed'] is True

    # 5. Offline TTS mock producing real MP3 via FFmpeg + SRT
    def _write_fake_tts_files(
        mp3_p: Path, srt_p: Path, text: str
    ) -> int:
        size = _write_real_silent_mp3(mp3_p, duration=1.0)
        srt_p.parent.mkdir(parents=True, exist_ok=True)
        srt_p.write_text(
            f'1\n00:00:00,000 --> 00:00:00,900\n{text}\n\n',
            encoding='utf-8',
        )
        return size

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
        size = await asyncio.to_thread(
            _write_fake_tts_files, mp3_p, srt_p, text
        )
        return {
            'ok': True,
            'voice': voice,
            'text': text,
            'mp3_path': str(mp3_p),
            'srt_path': str(srt_p),
            'size_bytes': size,
        }

    monkeypatch.setattr('app.video.tts.generate_voiceover', _fake_tts)
    tts_res = vs_client.post(
        f'/api/video-studio/projects/{pid}/tts',
        json={'voice': 'zh-CN-XiaoxiaoNeural', 'rate': '+0%'},
    )
    assert tts_res.status_code == 200
    tts_data = tts_res.json()['tts']
    assert tts_data['srt_cues_count'] == 1

    srt_dl = vs_client.get(
        f'/api/video-studio/projects/{pid}/tts/download?kind=srt'
    )
    assert srt_dl.status_code == 200
    assert '双层收纳盒' in srt_dl.text

    # 6. Compose 3:4 short video via real FFmpeg & probe via ffprobe
    comp_res = vs_client.post(
        f'/api/video-studio/projects/{pid}/compose',
        json={'aspect_ratio': '3:4', 'resolution': '480p', 'fps': 15},
    )
    assert comp_res.status_code == 200
    vid_meta = comp_res.json()['video']['meta']
    assert (vid_meta['width'], vid_meta['height']) == (480, 640)
    assert vid_meta['aspect'] == '3:4'
    assert vid_meta['has_audio'] is True

    # 7. JianYing draft generation (install_into_editor defaults False; never overwrites)
    editor_dir = tmp_path / 'mock_jianying_drafts'
    existing_draft = editor_dir / 'TaobaoSafeDraft'
    existing_draft.mkdir(parents=True)
    sentinel = existing_draft / 'existing_user_work.txt'
    sentinel.write_text('keep-me', encoding='utf-8')
    monkeypatch.setenv('JIANYING_DRAFT_DIRS', str(editor_dir))

    draft_res = vs_client.post(
        f'/api/video-studio/projects/{pid}/draft',
        json={'draft_name': 'TaobaoSafeDraft'},
    )
    assert draft_res.status_code == 200
    draft_info = draft_res.json()['draft']
    assert draft_info['install_into_editor'] is False
    assert draft_info['copied_targets'] == []
    assert sentinel.read_text(encoding='utf-8') == 'keep-me'

    # Download ZIP and verify draft files are inside
    zip_dl = vs_client.get(f'/api/video-studio/projects/{pid}/draft/download')
    assert zip_dl.status_code == 200
    with zipfile.ZipFile(io.BytesIO(zip_dl.content)) as zf:
        names = set(zf.namelist())
        assert 'draft_content.json' in names

    # Explicit install_into_editor=True requires output confirmation first (409)
    blocked_install = vs_client.post(
        f'/api/video-studio/projects/{pid}/draft',
        json={
            'draft_name': 'TaobaoSafeDraft',
            'install_into_editor': True,
            'force_recreate': True,
        },
    )
    assert blocked_install.status_code == 409

    # Confirm final output (Gate 3)
    conf_out = vs_client.post(
        f'/api/video-studio/projects/{pid}/confirm-output',
        json={'confirm_video': True, 'confirm_draft': True, 'note': '验收通过'},
    )
    assert conf_out.status_code == 200
    assert conf_out.json()['status'] == 'completed'
    assert conf_out.json()['confirmations']['output']['confirmed'] is True

    # Even with install_into_editor=True + allow_replace=True, existing JianYing dir draft is NEVER overwritten
    safe_install = vs_client.post(
        f'/api/video-studio/projects/{pid}/draft',
        json={
            'draft_name': 'TaobaoSafeDraft',
            'install_into_editor': True,
            'allow_replace': True,
            'force_recreate': True,
        },
    )
    assert safe_install.status_code == 200
    assert safe_install.json()['draft']['copied_targets'] == []
    assert 'Custom' in safe_install.json()['draft']['skipped_targets']
    assert sentinel.read_text(encoding='utf-8') == 'keep-me'

    # Default allow_replace=False rejects overwriting an existing project draft name
    no_replace = vs_client.post(
        f'/api/video-studio/projects/{pid}/draft',
        json={'draft_name': 'TaobaoSafeDraft'},
    )
    assert no_replace.status_code == 409
    assert no_replace.json()['detail']['code'] == 'DRAFT_ALREADY_EXISTS'

    # Unsafe draft_name is rejected (400 INVALID_DRAFT_NAME)
    bad_draft_name = vs_client.post(
        f'/api/video-studio/projects/{pid}/draft',
        json={'draft_name': '../escape'},
    )
    assert bad_draft_name.status_code == 400
    assert bad_draft_name.json()['detail']['code'] == 'INVALID_DRAFT_NAME'

    # Mode='muse' cannot bypass missing Muse group gate (409 MUSE_GROUP_GATE_FAILED)
    muse_blocked = vs_client.post(
        f'/api/video-studio/projects/{pid}/draft',
        json={'draft_name': 'MuseBypassAttempt', 'mode': 'muse'},
    )
    assert muse_blocked.status_code == 409
    assert muse_blocked.json()['detail']['code'] == 'MUSE_GROUP_GATE_FAILED'

    # Optional export_zip=False creates draft folder without zip
    no_zip_draft = vs_client.post(
        f'/api/video-studio/projects/{pid}/draft',
        json={
            'draft_name': 'NoZipDraft',
            'export_zip': False,
            'force_recreate': True,
        },
    )
    assert no_zip_draft.status_code == 200
    assert no_zip_draft.json()['draft']['zip_rel_path'] is None
    assert no_zip_draft.json()['draft']['draft_rel_dir'] == 'drafts/NoZipDraft'

    # Compose 1:1 ratio and verify ffprobe via /probe
    comp_11 = vs_client.post(
        f'/api/video-studio/projects/{pid}/compose',
        json={
            'aspect_ratio': '1:1',
            'resolution': '480p',
            'fps': 15,
            'force_recreate': True,
        },
    )
    assert comp_11.status_code == 200
    meta_11 = comp_11.json()['video']['meta']
    assert (meta_11['width'], meta_11['height']) == (480, 480)
    assert meta_11['aspect'] == '1:1'

    reprobe = vs_client.post(f'/api/video-studio/projects/{pid}/probe')
    assert reprobe.status_code == 200
    assert reprobe.json()['aspect'] == '1:1'


def test_failure_preserves_intermediate_artifacts(
    vs_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid = vs_client.post(
        '/api/video-studio/projects', json={'title': '异常保留产物测试'}
    ).json()['id']
    vs_client.post(
        f'/api/video-studio/projects/{pid}/assets/upload',
        files={'file': ('a.png', _make_png_bytes(), 'image/png')},
    )
    vs_client.post(f'/api/video-studio/projects/{pid}/confirm-images', json={})
    vs_client.put(
        f'/api/video-studio/projects/{pid}/script',
        json={
            'summary': '测试',
            'voiceover_script': '测试保留产物',
            'shots': [
                {
                    'shot_index': 1,
                    'duration_sec': 1.5,
                    'camera_move': '固定',
                    'visual_prompt': 'product',
                    'spoken_line': '测试保留产物',
                    'subtitle_text': '测试保留产物',
                    'image_asset_id': None,
                }
            ],
        },
    )
    vs_client.post(f'/api/video-studio/projects/{pid}/confirm-script', json={})

    def _boom(*_args, **_kwargs):
        raise RuntimeError('simulated ffmpeg crash')

    monkeypatch.setattr('app.video_studio.production.compose_video_sync', _boom)
    with pytest.raises(RuntimeError, match='simulated ffmpeg crash'):
        vs_client.post(
            f'/api/video-studio/projects/{pid}/compose',
            json={'aspect_ratio': '1:1', 'resolution': '480p'},
        )

    persisted = storage.get_project_sync(pid)
    assert persisted.status.value == 'failed'
    assert 'simulated ffmpeg crash' in (persisted.last_error or '')
    assert len(persisted.assets) == 1
    assert persisted.confirmations.images.confirmed is True
    assert persisted.confirmations.script.confirmed is True
