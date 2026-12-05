"""Tests for Muse prompt modes, silent strategy branch & gateway key health/cooldown."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
from PIL import Image
import pytest

from app.main_3_4 import gateway_health
from app.main_3_4.creative_prompts import load_creative_prompt
from app.video_studio import VideoStudioError, storage
from app.video_studio.schemas import CreateProjectRequest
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


@pytest.mark.asyncio
async def test_muse_modes_and_silent_action_strategy_branch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vibe_home = _setup_user_home(tmp_path, monkeypatch)
    monkeypatch.setenv('MAGPIE_BASE_URL', 'https://gateway.example.com')
    monkeypatch.setenv('MAGPIE_API_KEY', 'sk-test-token')

    proj = storage.create_project_sync(
        CreateProjectRequest(title='不锈钢保温杯', has_spoken_line=False)
    )
    img_path = _create_sample_png(vibe_home / 'stores' / 'tb' / 'thermos.png')
    proj, asset = storage.store_project_asset_sync(
        proj.id,
        raw_bytes=img_path.read_bytes(),
        width=200,
        height=200,
        ext='png',
        source_type='local_path',
        source_name='thermos.png',
    )
    stored_asset_path = storage.resolve_project_file_sync(proj.id, asset.rel_path)

    captured_prompts: list[str] = []

    def _silent_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode('utf-8'))
        captured_prompts.append(body['messages'][0]['content'][0]['text'])
        return httpx.Response(
            200,
            json={
                'choices': [
                    {
                        'message': {
                            'content': json.dumps(
                                {
                                    'summary': '纯动作视觉反差展示',
                                    'voiceover_script': '',
                                    'shots': [
                                        {
                                            'shot_id': 'S1',
                                            'shot_index': 1,
                                            'start_sec': 0.0,
                                            'end_sec': 3.0,
                                            'duration_sec': 3.0,
                                            'camera_move': '推近',
                                            'visual_prompt': 'Hand pouring hot water into thermos',
                                            'spoken_line': '',
                                            'subtitle_text': '长效保温实测',
                                            'image_asset_id': asset.asset_id,
                                        }
                                    ],
                                },
                                ensure_ascii=False,
                            )
                        }
                    }
                ]
            },
        )

    silent_client = httpx.AsyncClient(transport=httpx.MockTransport(_silent_handler))
    silent_res = await generate_storyboard_via_gateway(
        product_name=proj.product_name,
        selling_points=['24小时保温'],
        pain_points=[],
        aspect_ratio='3:4',
        strategy_id='combo_06',
        preset_slot_id='main_01',
        style=proj.style,
        prompt_mode='taobao_storyboard',
        has_spoken_line=False,
        assets=proj.assets,
        asset_paths=[stored_asset_path],
        requested_model='auto/gemini-4-hydrogen',
        client=silent_client,
    )
    await silent_client.aclose()

    assert '纯动作与视觉转化' in captured_prompts[0]
    assert '原片人物关系必须保持一致' in captured_prompts[0]
    assert '原片在超市就在超市' not in captured_prompts[0]
    assert silent_res.has_spoken_line is False
    assert silent_res.voiceover_script == ''
    assert silent_res.shots[0].spoken_line == ''

    for mode_name in ('muse_9image_reverse', 'muse_shot_locked_dialogue'):
        muse_prompts: list[str] = []

        def _muse_handler(
            request: httpx.Request, out_list: list[str] = muse_prompts
        ) -> httpx.Response:
            body = json.loads(request.content.decode('utf-8'))
            out_list.append(body['messages'][0]['content'][0]['text'])
            return httpx.Response(
                200,
                json={
                    'choices': [
                        {
                            'message': {
                                'content': json.dumps(
                                    {
                                        'storyline': '开箱展示至日常倒水保温全流程',
                                        'voiceLock': '28岁女性自然清亮口播，语速中等',
                                        'imageAnalyses': [
                                            {'index': 1, 'description': '主图不锈钢保温杯'}
                                        ],
                                        'segments': [
                                            {
                                                'segment_index': 1,
                                                'visualAnchors': '室内木质桌面自然光展示第1张参考图保温杯材质与磨砂瓶身',
                                                'spokenTextZh': '这款不锈钢保温杯出门带一整天都还是烫的。',
                                                'spokenTextEn': '',
                                                'shots': [
                                                    {
                                                        'shot_id': 'S1',
                                                        'shot_index': 1,
                                                        'start_sec': 0.0,
                                                        'end_sec': 3.5,
                                                        'duration_sec': 3.5,
                                                        'camera_move': '俯拍推近',
                                                        'visual_prompt': 'Close-up of stainless steel thermos',
                                                        'spoken_line': '这款不锈钢保温杯出门带一整天都还是烫的。',
                                                        'subtitle_text': '全天长效保温',
                                                        'image_asset_id': asset.asset_id,
                                                    }
                                                ],
                                            }
                                        ],
                                    },
                                    ensure_ascii=False,
                                )
                            }
                        }
                    ]
                },
            )

        muse_client = httpx.AsyncClient(
            transport=httpx.MockTransport(_muse_handler)
        )
        mres = await generate_storyboard_via_gateway(
            product_name=proj.product_name,
            selling_points=['24小时保温'],
            pain_points=[],
            aspect_ratio='3:4',
            strategy_id='combo_06',
            preset_slot_id='main_01',
            style=proj.style,
            prompt_mode=mode_name,
            creative_prompt_key=mode_name,
            has_spoken_line=True,
            assets=proj.assets,
            asset_paths=[stored_asset_path],
            existing_shots=silent_res.shots,
            existing_voiceover='锁定测试口播台词',
            requested_model='auto/gemini-4-hydrogen',
            client=muse_client,
        )
        await muse_client.aclose()
        assert load_creative_prompt(mode_name) in muse_prompts[0]
        assert mres.prompt_mode == mode_name
        assert mres.creative_prompt_key == mode_name
        assert mres.muse_result is not None
        assert '不锈钢保温杯' in mres.voiceover_script
        if mode_name == 'muse_shot_locked_dialogue':
            assert '锁定测试口播台词' in muse_prompts[0]


@pytest.mark.asyncio
async def test_gateway_key_health_failover_and_24h_cooldown_blocks_reuse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vibe_home = _setup_user_home(tmp_path, monkeypatch)
    monkeypatch.setenv('MAGPIE_BASE_URL', 'https://gateway.example.com')
    monkeypatch.setenv('MAGPIE_API_KEY', 'sk-quota-bad,sk-healthy-good')

    proj = storage.create_project_sync(CreateProjectRequest(title='密钥冷却切换'))
    img_path = _create_sample_png(vibe_home / 'stores' / 'tb' / 'k.png')
    proj, asset = storage.store_project_asset_sync(
        proj.id,
        raw_bytes=img_path.read_bytes(),
        width=200,
        height=200,
        ext='png',
        source_type='local_path',
        source_name='k.png',
    )
    stored_asset_path = storage.resolve_project_file_sync(proj.id, asset.rel_path)

    coord = gateway_health.GatewayKeyCoordinator(
        cooldown_path=vibe_home / 'cooldowns.json'
    )
    seen_auths: list[str] = []

    def _failover_handler(request: httpx.Request) -> httpx.Response:
        auth = request.headers.get('Authorization', '')
        seen_auths.append(auth)
        if auth == 'Bearer sk-quota-bad':
            return httpx.Response(
                429,
                json={'error': {'code': 'file_upload_throttled', 'message': '文件上传上限'}},
            )
        return httpx.Response(
            200,
            json={
                'choices': [
                    {
                        'message': {
                            'content': json.dumps(
                                {
                                    'summary': '切换成功',
                                    'voiceover_script': '第二把密钥成功返回。',
                                    'shots': [
                                        {
                                            'shot_id': 'S1',
                                            'shot_index': 1,
                                            'start_sec': 0.0,
                                            'end_sec': 2.0,
                                            'duration_sec': 2.0,
                                            'camera_move': '固定',
                                            'visual_prompt': 'demo',
                                            'spoken_line': '第二把密钥成功返回。',
                                            'subtitle_text': '切换成功',
                                            'image_asset_id': asset.asset_id,
                                        }
                                    ],
                                },
                                ensure_ascii=False,
                            )
                        }
                    }
                ]
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(_failover_handler))
    res = await generate_storyboard_via_gateway(
        product_name=proj.product_name,
        selling_points=[],
        pain_points=[],
        aspect_ratio='3:4',
        strategy_id='combo_06',
        preset_slot_id='main_01',
        style=proj.style,
        assets=proj.assets,
        asset_paths=[stored_asset_path],
        requested_model='auto/gemini-4-hydrogen',
        client=client,
        coordinator=coord,
    )
    await client.aclose()

    assert seen_auths == ['Bearer sk-quota-bad', 'Bearer sk-healthy-good']
    assert res.voiceover_script == '第二把密钥成功返回。'
    assert coord.is_blocked(gateway_health.key_identity('sk-quota-bad')) is True
    assert coord.is_blocked(gateway_health.key_identity('sk-healthy-good')) is False
    assert (vibe_home / 'cooldowns.json').is_file()

    monkeypatch.setenv('MAGPIE_API_KEY', 'sk-quota-bad')
    with pytest.raises(VideoStudioError) as cd_err:
        resolve_script_gateway('auto/gemini-4-hydrogen', coordinator=coord)
    assert cd_err.value.code == 'ALL_KEYS_IN_COOLDOWN'
    assert cd_err.value.status_code == 429

    called_cooled = False

    def _should_not_hit(_req: httpx.Request) -> httpx.Response:
        nonlocal called_cooled
        called_cooled = True
        return httpx.Response(200)

    cooled_client = httpx.AsyncClient(
        transport=httpx.MockTransport(_should_not_hit)
    )
    with pytest.raises(VideoStudioError) as cd_gen_err:
        await generate_storyboard_via_gateway(
            product_name=proj.product_name,
            selling_points=[],
            pain_points=[],
            aspect_ratio='3:4',
            strategy_id='combo_06',
            preset_slot_id='main_01',
            style=proj.style,
            assets=proj.assets,
            asset_paths=[stored_asset_path],
            requested_model='auto/gemini-4-hydrogen',
            client=cooled_client,
            coordinator=coord,
        )
    await cooled_client.aclose()
    assert cd_gen_err.value.code == 'ALL_KEYS_IN_COOLDOWN'
    assert cd_gen_err.value.status_code == 429
    assert called_cooled is False
