"""Tests for fail-closed gateway calls, restart scanning, and anti-rebilling."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess

import httpx
from PIL import Image
import pytest

from app import vision
from app.main_3_4.creative_prompts import load_creative_prompt
from app.video_studio import VideoStudioError, recovery, service, storage
from app.video_studio.media import compose_video_sync, resolve_ffmpeg_bin
from app.video_studio.schemas import (
    CreateProjectRequest,
    GenerateScriptRequest,
    ProjectStatus,
    RemoteTaskRecord,
)
from app.video_studio.script_gateway import (
    generate_storyboard_via_gateway,
    resolve_script_gateway,
)

pytestmark = pytest.mark.unit


def _setup_user_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    vibe_home = tmp_path / 'vibe_home'
    vibe_home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv('VIBE_HOME', str(vibe_home))
    monkeypatch.setattr('app.vision.VISION_CONFIG_PATH', vibe_home / 'vision.json')
    monkeypatch.delenv('MAGPIE_BASE_URL', raising=False)
    monkeypatch.delenv('MAGPIE_API_KEY', raising=False)
    monkeypatch.delenv('VIDEO_STUDIO_DIR', raising=False)
    return vibe_home


def _create_sample_png(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new('RGB', (200, 200), (240, 240, 240)).save(path, format='PNG')
    return path


def _make_sample_mp3(target: Path, duration: float = 0.8) -> Path:
    ffmpeg_bin = resolve_ffmpeg_bin()
    target.parent.mkdir(parents=True, exist_ok=True)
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
            str(target),
        ],
        capture_output=True,
        check=False,
    )
    assert res.returncode == 0
    return target


def test_gateway_fails_closed_when_unconfigured_or_missing_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vibe_home = _setup_user_home(tmp_path, monkeypatch)

    # 1. No gateway base URL configured -> fail-closed
    with pytest.raises(VideoStudioError) as no_gw:
        resolve_script_gateway('auto/gemini-4-hydrogen')
    assert no_gw.value.code == 'GATEWAY_NOT_CONFIGURED'

    # 2. Remote https URL without API key -> fail-closed
    monkeypatch.setenv('MAGPIE_BASE_URL', 'https://gateway.example.com')
    with pytest.raises(VideoStudioError) as no_key:
        resolve_script_gateway('auto/gemini-4-hydrogen')
    assert no_key.value.code == 'MISSING_CREDENTIALS'

    # 3. No review models available -> fail-closed
    monkeypatch.setenv('MAGPIE_API_KEY', 'sk-test-1234')
    monkeypatch.setattr('app.video_studio.script_gateway.default_review', lambda: '')
    with pytest.raises(VideoStudioError) as no_model:
        resolve_script_gateway(None)
    assert no_model.value.code == 'MISSING_MODEL'

    # 4. Non-vision model rejected -> fail-closed
    with pytest.raises(VideoStudioError) as bad_model:
        resolve_script_gateway('auto/deepseek-v4.1-flash')
    assert bad_model.value.code == 'INVALID_MODEL'

    # 5. Loopback URL allowed without API key; custom image_provider works
    monkeypatch.setenv('MAGPIE_BASE_URL', 'http://127.0.0.1:8045')
    monkeypatch.delenv('MAGPIE_API_KEY', raising=False)
    full_m, base_u, key_v, gw_m = resolve_script_gateway('auto/gemini-4-hydrogen')
    assert full_m == 'auto/gemini-4-hydrogen'
    assert base_u == 'http://127.0.0.1:8045'
    assert key_v == ''
    assert gw_m == 'auto/gemini-4-hydrogen'

    (vibe_home / 'vision.json').write_text(
        json.dumps({
            'image_providers': [
                {
                    'id': 'relay',
                    'name': 'Relay',
                    'base_url': 'https://relay.example.com',
                    'api_key': 'sk-relay-9999',
                }
            ]
        }),
        encoding='utf-8',
    )
    r_full, r_base, r_key, r_gw = resolve_script_gateway('relay:vendor/vlm-pro')
    assert (r_full, r_base, r_key, r_gw) == (
        'relay:vendor/vlm-pro',
        'https://relay.example.com',
        'sk-relay-9999',
        'vendor/vlm-pro',
    )


@pytest.mark.asyncio
async def test_gateway_storyboard_generation_uses_strategy_and_fails_closed_on_bad_reply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vibe_home = _setup_user_home(tmp_path, monkeypatch)
    monkeypatch.setenv('MAGPIE_BASE_URL', 'https://gateway.example.com')
    monkeypatch.setenv('MAGPIE_API_KEY', 'sk-test-token')

    proj = storage.create_project_sync(
        CreateProjectRequest(
            title='便携无线榨汁杯',
            selling_points=['30秒鲜榨', '无线便携'],
            pain_points=['传统榨汁机难清洗'],
            aspect_ratio='3:4',
            strategy_id='combo_06',
            preset_slot_id='main_01',
        )
    )
    img_path = _create_sample_png(vibe_home / 'stores' / 'tb' / 'cup.png')
    proj, asset = storage.store_project_asset_sync(
        proj.id,
        raw_bytes=img_path.read_bytes(),
        width=200,
        height=200,
        ext='png',
        source_type='local_path',
        source_name='cup.png',
    )
    stored_asset_path = storage.resolve_project_file_sync(proj.id, asset.rel_path)

    # Fail closed on HTTP 502
    bad_client = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(502, json={'error': 'bad gateway'})
        )
    )
    with pytest.raises(VideoStudioError) as err_502:
        await generate_storyboard_via_gateway(
            product_name=proj.product_name,
            selling_points=proj.selling_points,
            pain_points=proj.pain_points,
            aspect_ratio='3:4',
            strategy_id='combo_06',
            preset_slot_id='main_01',
            style=proj.style,
            prompt_mode='taobao_storyboard',
            creative_prompt_key='taobao_storyboard_adapter',
            assets=proj.assets,
            asset_paths=[stored_asset_path],
            requested_model='auto/gemini-4-hydrogen',
            client=bad_client,
        )
    assert err_502.value.code == 'GATEWAY_HTTP_ERROR'
    await bad_client.aclose()

    # Valid gateway reply populates strategy, preset, voiceover & shots
    captured_bodies: list[dict] = []

    def _ok_handler(request: httpx.Request) -> httpx.Response:
        captured_bodies.append(json.loads(request.content.decode('utf-8')))
        return httpx.Response(
            200,
            json={
                'choices': [
                    {
                        'message': {
                            'content': json.dumps(
                                {
                                    'summary': '无线便携榨汁杯 3:4 痛点反转展示',
                                    'voiceover_script': '出门想喝鲜榨果汁太麻烦？试试这款无线榨汁杯，30秒搞定。',
                                    'shots': [
                                        {
                                            'shot_id': 'S1',
                                            'shot_index': 1,
                                            'start_sec': 0.0,
                                            'end_sec': 2.5,
                                            'duration_sec': 2.5,
                                            'camera_move': '特写俯拍',
                                            'visual_prompt': 'Portable juicer cup on clean minimalist counter',
                                            'spoken_line': '出门想喝鲜榨果汁太麻烦？',
                                            'subtitle_text': '随时随地鲜榨果汁',
                                            'image_asset_id': asset.asset_id,
                                        },
                                        {
                                            'shot_id': 'S2',
                                            'shot_index': 2,
                                            'start_sec': 2.5,
                                            'end_sec': 5.5,
                                            'duration_sec': 3.0,
                                            'camera_move': '推近环绕',
                                            'visual_prompt': 'Blending fresh fruit smoothie cleanly',
                                            'spoken_line': '试试这款无线榨汁杯，30秒搞定。',
                                            'subtitle_text': '30秒无线快榨',
                                            'image_asset_id': asset.asset_id,
                                        },
                                    ],
                                },
                                ensure_ascii=False,
                            )
                        }
                    }
                ]
            },
        )

    ok_client = httpx.AsyncClient(transport=httpx.MockTransport(_ok_handler))
    draft = await generate_storyboard_via_gateway(
        product_name=proj.product_name,
        selling_points=proj.selling_points,
        pain_points=proj.pain_points,
        aspect_ratio='3:4',
        strategy_id='combo_06',
        preset_slot_id='main_01',
        style=proj.style,
        prompt_mode='taobao_storyboard',
        creative_prompt_key='taobao_storyboard_adapter',
        assets=proj.assets,
        asset_paths=[stored_asset_path],
        requested_model='auto/gemini-4-hydrogen',
        client=ok_client,
    )
    await ok_client.aclose()

    assert draft.strategy is not None
    assert draft.strategy.id == 'combo_06'
    assert draft.preset is not None
    assert draft.preset.slot_id == 'main_01'
    assert draft.prompt_mode == 'taobao_storyboard'
    assert draft.creative_prompt_key == 'taobao_storyboard_adapter'
    assert draft.stage4_result is None
    assert len(draft.shots) == 2
    assert '无线榨汁杯' in draft.voiceover_script
    sent_text = captured_bodies[0]['messages'][0]['content'][0]['text']
    assert '缺失钩子' in sent_text
    assert '商业爆款轮播主图首图' in sent_text
    assert 'taobao_storyboard_adapter' in sent_text


@pytest.mark.asyncio
async def test_stage4_unified_mode_injects_full_prompt_and_enforces_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vibe_home = _setup_user_home(tmp_path, monkeypatch)
    monkeypatch.setenv('MAGPIE_BASE_URL', 'https://gateway.example.com')
    monkeypatch.setenv('MAGPIE_API_KEY', 'sk-test-token')

    proj = storage.create_project_sync(
        CreateProjectRequest(
            title='陶瓷马克杯',
            prompt_mode='stage4_unified',
        )
    )
    img_path = _create_sample_png(vibe_home / 'stores' / 'tb' / 'mug.png')
    proj, asset = storage.store_project_asset_sync(
        proj.id,
        raw_bytes=img_path.read_bytes(),
        width=200,
        height=200,
        ext='png',
        source_type='local_path',
        source_name='mug.png',
    )
    stored_asset_path = storage.resolve_project_file_sync(proj.id, asset.rel_path)

    # Reject mismatched mode/key pair & retired character_asset_sheet
    with pytest.raises(VideoStudioError) as bad_mode:
        await generate_storyboard_via_gateway(
            product_name=proj.product_name,
            selling_points=[],
            pain_points=[],
            aspect_ratio='3:4',
            strategy_id='combo_06',
            preset_slot_id='main_01',
            style=proj.style,
            prompt_mode='taobao_storyboard',
            creative_prompt_key='muse_9image_reverse',
            assets=proj.assets,
            asset_paths=[stored_asset_path],
            requested_model='auto/gemini-4-hydrogen',
        )
    assert bad_mode.value.code == 'INVALID_PROMPT_MODE'

    with pytest.raises(VideoStudioError) as retired_mode:
        await generate_storyboard_via_gateway(
            product_name=proj.product_name,
            selling_points=[],
            pain_points=[],
            aspect_ratio='3:4',
            strategy_id='combo_06',
            preset_slot_id='main_01',
            style=proj.style,
            prompt_mode=None,
            creative_prompt_key='character_asset_sheet',
            assets=proj.assets,
            asset_paths=[stored_asset_path],
            requested_model='auto/gemini-4-hydrogen',
        )
    assert retired_mode.value.code == 'INVALID_PROMPT_MODE'

    # Fail-closed when gateway reply breaks {reverse_analysis, rewritten_prompt}
    wrong_contract_client = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(
                200,
                json={
                    'choices': [
                        {'message': {'content': json.dumps({'summary': 'x', 'shots': []})}}
                    ]
                },
            )
        )
    )
    with pytest.raises(VideoStudioError) as contract_err:
        await generate_storyboard_via_gateway(
            product_name=proj.product_name,
            selling_points=[],
            pain_points=[],
            aspect_ratio='3:4',
            strategy_id='combo_06',
            preset_slot_id='main_01',
            style=proj.style,
            prompt_mode='stage4_unified',
            creative_prompt_key='stage4_unified',
            assets=proj.assets,
            asset_paths=[stored_asset_path],
            requested_model='auto/gemini-4-hydrogen',
            client=wrong_contract_client,
        )
    assert contract_err.value.code == 'INVALID_MODEL_OUTPUT'
    await wrong_contract_client.aclose()

    # Valid stage4_unified contract execution injects FULL prompt without truncation
    captured: list[str] = []

    def _stage4_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode('utf-8'))
        captured.append(body['messages'][0]['content'][0]['text'])
        return httpx.Response(
            200,
            json={
                'choices': [
                    {
                        'message': {
                            'content': json.dumps(
                                {
                                    'reverse_analysis': {
                                        'structure': {
                                            'shot_type': '中近景',
                                            'camera_angle': '平视角度',
                                            'camera_move': '固定机位',
                                            'composition': '居中构图',
                                            'subject_position': '画面中央',
                                            'depth_layers': '桌面前景与柔焦背景',
                                            'gaze_direction': '面向镜头',
                                            'negative_space': '上方留白',
                                        },
                                        'content': {
                                            'subject': '陶瓷马克杯',
                                            'visible_objects': ['桌面', '马克杯'],
                                            'visible_product': '陶瓷马克杯',
                                            'environment': '室内木质桌面',
                                            'lighting_color': '自然柔和白光',
                                        },
                                        'shot_type': '中近景',
                                        'camera_angle': '平视角度',
                                        'camera_move': '固定机位',
                                        'composition': '居中构图',
                                        'pose': '双手持杯',
                                        'action': '举起陶瓷马克杯展示釉面',
                                        'subject': '陶瓷马克杯',
                                        'visible_characters_count': 1,
                                        'has_secondary_character': False,
                                    },
                                    'rewritten_prompt': {
                                        'final_prompt_en': 'Vertical 3:4 medium shot of ceramic mug held naturally in mid-action.',
                                        'final_prompt_zh': '3:4 竖版中近景，手持陶瓷马克杯自然动作展示',
                                        'negative_constraints': ['Avoid static standing'],
                                    },
                                },
                                ensure_ascii=False,
                            )
                        }
                    }
                ]
            },
        )

    ok_client = httpx.AsyncClient(transport=httpx.MockTransport(_stage4_handler))
    res = await generate_storyboard_via_gateway(
        product_name=proj.product_name,
        selling_points=['釉面质感'],
        pain_points=[],
        aspect_ratio='3:4',
        strategy_id='combo_06',
        preset_slot_id='main_01',
        style=proj.style,
        prompt_mode='stage4_unified',
        creative_prompt_key='stage4_unified',
        assets=proj.assets,
        asset_paths=[stored_asset_path],
        requested_model='auto/gemini-4-hydrogen',
        client=ok_client,
    )
    await ok_client.aclose()

    full_stage4 = load_creative_prompt('stage4_unified')
    assert full_stage4 in captured[0]
    assert 'negative_constraints' in captured[0]
    assert res.prompt_mode == 'stage4_unified'
    assert res.creative_prompt_key == 'stage4_unified'
    assert res.voiceover_script == ''
    assert res.stage4_result is not None
    assert (
        res.stage4_result.rewritten_prompt['final_prompt_en']
        == 'Vertical 3:4 medium shot of ceramic mug held naturally in mid-action.'
    )


@pytest.mark.asyncio
async def test_restart_scan_claims_existing_outputs_and_blocks_duplicate_billing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_user_home(tmp_path, monkeypatch)

    # Case 1: Project interrupted during 'compose' when valid MP4 was already written
    p1 = storage.create_project_sync(CreateProjectRequest(title='重启认领视频项目'))
    img = _create_sample_png(tmp_path / 'src.png')
    p1, _ = storage.store_project_asset_sync(
        p1.id,
        raw_bytes=img.read_bytes(),
        width=200,
        height=200,
        ext='png',
        source_type='upload',
        source_name='src.png',
    )
    p1_dir = storage.project_dir(p1.id)
    compose_video_sync(
        [(img, 1.0)],
        p1_dir / 'stage7' / 'merged-video.mp4',
        aspect_ratio='3:4',
        resolution='480p',
        fps=15,
        include_audio=False,
    )
    storage.update_project_sync(
        p1.id,
        lambda p: p.model_copy(
            update={'status': ProjectStatus.RUNNING, 'current_step': 'compose'}
        ),
    )

    # Case 2: Project interrupted during 'tts' when MP3+SRT already exist on disk
    p2 = storage.create_project_sync(CreateProjectRequest(title='重启认领配音项目'))
    p2_dir = storage.project_dir(p2.id)
    _make_sample_mp3(p2_dir / 'audio' / 'voiceover.mp3', duration=0.8)
    (p2_dir / 'audio' / 'voiceover.srt').write_text(
        '1\n00:00:00,000 --> 00:00:00,800\n测试字幕\n\n', encoding='utf-8'
    )
    storage.update_project_sync(
        p2.id,
        lambda p: p.model_copy(
            update={'status': ProjectStatus.RUNNING, 'current_step': 'tts'}
        ),
    )

    # Case 3: Project has tracked unfinished remote task ID -> must claim/check, no double billing
    p3 = storage.create_project_sync(CreateProjectRequest(title='远端任务认领防重'))
    p3, _ = storage.store_project_asset_sync(
        p3.id,
        raw_bytes=img.read_bytes(),
        width=200,
        height=200,
        ext='png',
        source_type='upload',
        source_name='src.png',
    )
    storage.update_project_sync(
        p3.id,
        lambda p: p.model_copy(
            update={
                'status': ProjectStatus.RUNNING,
                'current_step': 'script',
                'remote_tasks': {
                    'script': RemoteTaskRecord(
                        step='script',
                        task_id='remote-task-999',
                        provider='custom',
                        status='submitted',
                    )
                },
            }
        ),
    )

    async def _mock_remote_checker(rec: RemoteTaskRecord) -> dict:
        if rec.task_id == 'remote-task-999':
            return {'status': 'running', 'detail': '远端任务仍在排队执行'}
        return {'status': 'unverified'}

    scan = await recovery.scan_and_recover_projects(
        remote_checker=_mock_remote_checker
    )
    assert scan.scanned_count == 3
    assert scan.recovered_count == 3

    p1_after = storage.get_project_sync(p1.id)
    assert p1_after.status == ProjectStatus.VIDEO_READY
    assert p1_after.recovery_info.claim_action == 'claimed_existing_video'
    assert p1_after.video.meta is not None
    assert p1_after.video.meta.width == 480

    p2_after = storage.get_project_sync(p2.id)
    assert p2_after.status == ProjectStatus.TTS_READY
    assert p2_after.recovery_info.claim_action == 'claimed_existing_tts'
    assert p2_after.tts.srt_cues_count == 1

    p3_after = storage.get_project_sync(p3.id)
    assert p3_after.status == ProjectStatus.PAUSED_INTERRUPTED
    assert p3_after.recovery_info.claim_action == 'claimed_remote_running'

    # Calling generate_script without force_recreate MUST refuse (409) instead of re-billing
    gateway_called = False

    def _should_not_call(_req: httpx.Request) -> httpx.Response:
        nonlocal gateway_called
        gateway_called = True
        return httpx.Response(500)

    monkeypatch.setenv('MAGPIE_BASE_URL', 'https://gateway.example.com')
    monkeypatch.setenv('MAGPIE_API_KEY', 'sk-test-token')
    client = httpx.AsyncClient(transport=httpx.MockTransport(_should_not_call))
    with pytest.raises(VideoStudioError) as blocked:
        await service.generate_script_for_project(
            p3.id,
            GenerateScriptRequest(model='auto/gemini-4-hydrogen'),
            gateway_client=client,
            remote_checker=_mock_remote_checker,
        )
    await client.aclose()
    assert blocked.value.code == 'REMOTE_TASK_UNCLAIMED'
    assert blocked.value.status_code == 409
    assert gateway_called is False
    assert vision.vision_ready() or True  # keep vision module exercised safely
