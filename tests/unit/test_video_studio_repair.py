"""Offline tests for llm_repair integration in video_studio script generation."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
from PIL import Image
import pytest

from app.auth import get_current_user
from app.main_3_4.creative_prompts import load_creative_prompt
from app.main_3_4.llm_repair import ValidationErrorCode
from app.routers.video_studio import router as video_studio_router
from app.video_studio import VideoStudioError, service, storage
from app.video_studio.schemas import (
    CreateProjectRequest,
    GenerateScriptRequest,
    ProjectStatus,
)
from app.video_studio.script_gateway import generate_storyboard_via_gateway

pytestmark = pytest.mark.unit


def _setup_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    vibe_home = tmp_path / 'vibe_home'
    vibe_home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv('VIBE_HOME', str(vibe_home))
    monkeypatch.setattr('app.vision.VISION_CONFIG_PATH', vibe_home / 'vision.json')
    monkeypatch.setenv('MAGPIE_BASE_URL', 'https://gateway.example.com')
    monkeypatch.setenv('MAGPIE_API_KEY', 'sk-offline-test-key')
    monkeypatch.delenv('VIDEO_STUDIO_DIR', raising=False)
    monkeypatch.delenv('VIDEO_STUDIO_SCRIPT_REPAIR_ROUNDS', raising=False)
    return vibe_home


def _make_project_with_asset(
    tmp_path: Path,
    *,
    title: str = '极简防滑吸水垫',
    prompt_mode: str = 'taobao_storyboard',
):
    proj = storage.create_project_sync(
        CreateProjectRequest(
            title=title,
            selling_points=['秒吸水', '防滑耐磨'],
            pain_points=['浴室积水易滑'],
            aspect_ratio='3:4',
            strategy_id='combo_06',
            preset_slot_id='main_01',
            prompt_mode=prompt_mode,  # type: ignore[arg-type]
        )
    )
    img_path = tmp_path / 'mat.png'
    Image.new('RGB', (200, 200), (242, 244, 248)).save(img_path, format='PNG')
    proj, asset = storage.store_project_asset_sync(
        proj.id,
        raw_bytes=img_path.read_bytes(),
        width=200,
        height=200,
        ext='png',
        source_type='upload',
        source_name='mat.png',
    )
    asset_path = storage.resolve_project_file_sync(proj.id, asset.rel_path)
    return proj, asset, asset_path


def _valid_storyboard_payload(asset_id: str) -> dict:
    return {
        'summary': '防滑吸水垫前后痛点反转展示',
        'voiceover_script': '浴室洗完澡总一地水？铺上这块硅藻泥吸水垫，三秒干爽不打滑。',
        'shots': [
            {
                'shot_id': 'S1',
                'shot_index': 1,
                'start_sec': 0.0,
                'end_sec': 2.5,
                'duration_sec': 2.5,
                'camera_move': '俯拍推近',
                'visual_prompt': 'Water droplets on wet bathroom floor before mat',
                'spoken_line': '浴室洗完澡总一地水？',
                'subtitle_text': '拒绝浴室湿滑积水',
                'image_asset_id': asset_id,
            },
            {
                'shot_id': 'S2',
                'shot_index': 2,
                'start_sec': 2.5,
                'end_sec': 6.0,
                'duration_sec': 3.5,
                'camera_move': '低角度特写',
                'visual_prompt': 'Minimalist absorbent mat drying footprint rapidly',
                'spoken_line': '铺上这块硅藻泥吸水垫，三秒干爽不打滑。',
                'subtitle_text': '3秒瞬吸 · 牢牢抓地',
                'image_asset_id': asset_id,
            },
        ],
    }


def _valid_stage4_payload() -> dict:
    return {
        'reverse_analysis': {
            'structure': {
                'shot_type': '中近景',
                'camera_angle': '平视角度',
                'camera_move': '固定机位',
                'composition': '居中构图',
                'subject_position': '画面中央',
                'depth_layers': '极简台面前景与柔和背景',
                'gaze_direction': '面向镜头',
                'negative_space': '顶部预留留白',
            },
            'content': {
                'subject': '防滑吸水垫',
                'visible_objects': ['吸水垫', '水杯'],
                'visible_product': '防滑吸水垫',
                'environment': '明亮浴室台面',
                'lighting_color': '自然柔和日光',
            },
            'shot_type': '中近景',
            'camera_angle': '平视角度',
            'camera_move': '固定机位',
            'composition': '居中构图',
            'pose': '单手轻压演示防滑',
            'action': '人物弯腰铺设垫子并倾倒清水测试吸水',
            'subject': '防滑吸水垫',
            'visible_characters_count': 1,
            'has_secondary_character': False,
        },
        'rewritten_prompt': {
            'final_prompt_en': (
                'Vertical 3:4 medium shot, an adult hand actively pouring water onto the mat '
                'with visible motion. The target product accurately matches the shape, color, '
                'materials, craftsmanship, and details from the supplied product reference image(s).'
            ),
            'final_prompt_zh': '3:4 竖版中近景，人物倾倒清水动态演示吸水垫瞬吸效果',
            'negative_constraints': [
                'Avoid static standing or idle posing.',
                'Do not redesign the target product.',
            ],
        },
    }


@pytest.mark.asyncio
async def test_bad_json_round1_repaired_on_round2_and_persisted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_env(tmp_path, monkeypatch)
    proj, asset, _asset_path = _make_project_with_asset(tmp_path)

    prompts_seen: list[str] = []
    replies = iter([
        '{"summary": "broken json", "shots": [',
        json.dumps(_valid_storyboard_payload(asset.asset_id), ensure_ascii=False),
    ])

    def _handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode('utf-8'))
        prompts_seen.append(body['messages'][0]['content'][0]['text'])
        return httpx.Response(
            200, json={'choices': [{'message': {'content': next(replies)}}]}
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    updated = await service.generate_script_for_project(
        proj.id,
        GenerateScriptRequest(model='auto/gemini-4-hydrogen'),
        gateway_client=client,
    )
    await client.aclose()

    assert len(prompts_seen) == 2
    assert '<<<FAILED_OUTPUT>>>' in prompts_seen[1]
    assert ValidationErrorCode.JSON_SYNTAX_ERROR.value in prompts_seen[1]
    assert updated.status == ProjectStatus.SCRIPT_READY
    assert updated.script.repair_rounds_used == 1
    assert updated.script.repair_max_rounds == 2
    assert updated.script.repair_error_summary == ''
    assert len(updated.script.repair_attempts) == 2
    assert updated.script.repair_attempts[0].kind == 'generate'
    assert updated.script.repair_attempts[0].ok is False
    assert (
        updated.script.repair_attempts[0].issues[0].code
        == ValidationErrorCode.JSON_SYNTAX_ERROR.value
    )
    assert updated.script.repair_attempts[1].kind == 'repair'
    assert updated.script.repair_attempts[1].ok is True

    persisted = storage.get_project_sync(proj.id)
    assert len(persisted.script.repair_attempts) == 2
    assert persisted.script.shots[0].shot_id == 'S1'
    assert persisted.script.shots[1].start_sec == 2.5


@pytest.mark.asyncio
async def test_missing_fields_duplicate_id_and_backwards_timestamps_repaired(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_env(tmp_path, monkeypatch)
    proj, asset, _asset_path = _make_project_with_asset(tmp_path)

    bad_payload = _valid_storyboard_payload(asset.asset_id)
    del bad_payload['summary']  # MISSING_FIELD
    bad_payload['shots'][1]['shot_id'] = 'S1'  # DUPLICATE_ID
    bad_payload['shots'][1]['shot_index'] = 1  # DUPLICATE_ID + sequence rule
    bad_payload['shots'][1]['start_sec'] = 1.0  # NON_INCREASING_TIMESTAMP (< 2.5)
    bad_payload['shots'][1]['end_sec'] = 0.5  # NON_INCREASING_TIMESTAMP (end < start)

    prompts_seen: list[str] = []
    call_count = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        body = json.loads(request.content.decode('utf-8'))
        prompts_seen.append(body['messages'][0]['content'][0]['text'])
        if call_count == 1:
            content = json.dumps(bad_payload, ensure_ascii=False)
        else:
            content = json.dumps(
                _valid_storyboard_payload(asset.asset_id), ensure_ascii=False
            )
        return httpx.Response(200, json={'choices': [{'message': {'content': content}}]})

    client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    updated = await service.generate_script_for_project(
        proj.id,
        GenerateScriptRequest(model='auto/gemini-4-hydrogen'),
        gateway_client=client,
    )
    await client.aclose()

    assert call_count == 2
    repair_prompt = prompts_seen[1]
    assert ValidationErrorCode.MISSING_FIELD.value in repair_prompt
    assert ValidationErrorCode.DUPLICATE_ID.value in repair_prompt
    assert ValidationErrorCode.NON_INCREASING_TIMESTAMP.value in repair_prompt
    assert '$.summary' in repair_prompt
    assert '$.shots[1].shot_id' in repair_prompt
    assert '$.shots[1].start_sec' in repair_prompt
    assert updated.script.repair_rounds_used == 1
    assert len(updated.script.shots) == 2


@pytest.mark.asyncio
async def test_multi_round_repair_exhaustion_fails_closed_and_persists_attempts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_env(tmp_path, monkeypatch)
    proj, asset, _asset_path = _make_project_with_asset(tmp_path)

    bad_r1 = _valid_storyboard_payload(asset.asset_id)
    del bad_r1['summary']
    bad_r2 = _valid_storyboard_payload(asset.asset_id)
    bad_r2['shots'][1]['start_sec'] = 0.5  # backwards vs shot 0 end_sec=2.5
    # Round 3 returns refusal prose with embedded valid JSON — must NOT be accepted!
    refusal_r3 = (
        '抱歉，我无法继续查看图片。示例格式如下：'
        + json.dumps(_valid_storyboard_payload(asset.asset_id), ensure_ascii=False)
    )
    replies = iter([
        json.dumps(bad_r1, ensure_ascii=False),
        json.dumps(bad_r2, ensure_ascii=False),
        refusal_r3,
        json.dumps(_valid_storyboard_payload(asset.asset_id), ensure_ascii=False),
    ])
    calls = 0

    def _handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200, json={'choices': [{'message': {'content': next(replies)}}]}
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    with pytest.raises(VideoStudioError) as exc_info:
        await service.generate_script_for_project(
            proj.id,
            GenerateScriptRequest(model='auto/gemini-4-hydrogen'),
            gateway_client=client,
        )
    await client.aclose()

    # Default repair_max_rounds=2 -> exactly 1 generate + 2 repairs = 3 calls (no infinite loop)
    assert calls == 3
    assert exc_info.value.code == 'INVALID_MODEL_OUTPUT'
    assert exc_info.value.status_code == 502
    assert exc_info.value.detail_extra['repair_rounds_used'] == 2

    persisted = storage.get_project_sync(proj.id)
    assert persisted.status == ProjectStatus.FAILED
    assert persisted.script.shots == []  # Never fabricated on failure
    assert persisted.script.repair_rounds_used == 2
    assert persisted.script.repair_max_rounds == 2
    assert '已修复 2/2 轮' in persisted.script.repair_error_summary
    assert len(persisted.script.repair_attempts) == 3
    assert [a.kind for a in persisted.script.repair_attempts] == [
        'generate',
        'repair',
        'repair',
    ]
    assert persisted.script.repair_attempts[2].is_refusal is True


@pytest.mark.asyncio
async def test_stage4_unified_contract_repair_preserves_full_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_env(tmp_path, monkeypatch)
    proj, _asset, asset_path = _make_project_with_asset(
        tmp_path, prompt_mode='stage4_unified'
    )

    bad_stage4 = _valid_stage4_payload()
    del bad_stage4['reverse_analysis']['pose']  # missing field
    bad_stage4['reverse_analysis']['has_secondary_character'] = True  # inconsistent with count=1
    bad_stage4['rewritten_prompt']['final_prompt_en'] = (
        'Replace the original subjects with a minimalist mat on white floor.'
    )

    prompts_seen: list[str] = []
    calls = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        body = json.loads(request.content.decode('utf-8'))
        prompts_seen.append(body['messages'][0]['content'][0]['text'])
        if calls == 1:
            content = json.dumps(bad_stage4, ensure_ascii=False)
        else:
            content = json.dumps(_valid_stage4_payload(), ensure_ascii=False)
        return httpx.Response(200, json={'choices': [{'message': {'content': content}}]})

    client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    state = await generate_storyboard_via_gateway(
        product_name=proj.product_name,
        selling_points=proj.selling_points,
        pain_points=proj.pain_points,
        aspect_ratio='3:4',
        strategy_id='combo_06',
        preset_slot_id='main_01',
        style=proj.style,
        prompt_mode='stage4_unified',
        creative_prompt_key='stage4_unified',
        assets=proj.assets,
        asset_paths=[asset_path],
        requested_model='auto/gemini-4-hydrogen',
        client=client,
    )
    await client.aclose()

    assert calls == 2
    # Full stage4_unified prompt preserved verbatim without truncation
    assert load_creative_prompt('stage4_unified') in prompts_seen[0]
    assert '$.reverse_analysis.pose' in prompts_seen[1]
    assert '$.reverse_analysis.has_secondary_character' in prompts_seen[1]
    assert '$.rewritten_prompt.final_prompt_en' in prompts_seen[1]
    assert state.prompt_mode == 'stage4_unified'
    assert state.repair_rounds_used == 1
    assert state.stage4_result is not None
    assert state.stage4_result.reverse_analysis['pose'] == '单手轻压演示防滑'


@pytest.mark.asyncio
async def test_repair_rounds_config_bound_and_zero_rounds_and_fail_closed_creds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_env(tmp_path, monkeypatch)
    proj, asset, asset_path = _make_project_with_asset(tmp_path)

    # Hard ceiling enforced against direct Python callers
    with pytest.raises(VideoStudioError) as too_high:
        await generate_storyboard_via_gateway(
            product_name=proj.product_name,
            selling_points=[],
            pain_points=[],
            aspect_ratio='3:4',
            strategy_id='combo_06',
            preset_slot_id='main_01',
            style=proj.style,
            assets=proj.assets,
            asset_paths=[asset_path],
            requested_model='auto/gemini-4-hydrogen',
            repair_max_rounds=99,
        )
    assert too_high.value.code == 'INVALID_REPAIR_ROUNDS'
    assert too_high.value.status_code == 400

    # repair_max_rounds=0 stops after 1 invocation
    calls = 0

    def _bad_once(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200, json={'choices': [{'message': {'content': '{"summary": "only"}'}}]}
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(_bad_once))
    with pytest.raises(VideoStudioError) as zero_err:
        await service.generate_script_for_project(
            proj.id,
            GenerateScriptRequest(
                model='auto/gemini-4-hydrogen', repair_max_rounds=0
            ),
            gateway_client=client,
        )
    await client.aclose()
    assert calls == 1
    assert zero_err.value.code == 'INVALID_MODEL_OUTPUT'

    # Fail-closed without credentials even when repair is configured
    monkeypatch.delenv('MAGPIE_API_KEY', raising=False)
    with pytest.raises(VideoStudioError) as no_creds:
        await generate_storyboard_via_gateway(
            product_name=proj.product_name,
            selling_points=[],
            pain_points=[],
            aspect_ratio='3:4',
            strategy_id='combo_06',
            preset_slot_id='main_01',
            style=proj.style,
            assets=proj.assets,
            asset_paths=[asset_path],
            requested_model='auto/gemini-4-hydrogen',
            repair_max_rounds=2,
        )
    assert no_creds.value.code == 'MISSING_CREDENTIALS'

    # HTTP route validates repair_max_rounds ceiling (<= 4)
    app = FastAPI()
    app.include_router(video_studio_router)
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id='u-1', username='tester', role='admin'
    )
    with TestClient(app) as api_client:
        res_422 = api_client.post(
            f'/api/video-studio/projects/{proj.id}/script/generate',
            json={'repair_max_rounds': 10},
        )
        assert res_422.status_code == 422

        # Keep valid asset referenced in unused variable clean
        assert asset.asset_id
