"""Offline tests for C3 9-point checks, optional model review, repair & C4 Markdown export."""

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
from app.main_3_4.llm_repair import run_with_repair, validate_parsed_payload
from app.routers.video_studio import (
    get_script_check_gateway_client,
    router as video_studio_router,
)
from app.video_studio import VideoStudioError, storage
from app.video_studio.schemas import (
    CreateProjectRequest,
    ScriptDraftState,
    StoryboardShot,
)
from app.video_studio.script_export import (
    AUDIO_COLUMNS,
    VISUAL_COLUMNS,
    derive_dual_track_rows,
    export_project_script_markdown,
    format_mm_ss_ms,
    render_dual_table_markdown,
)
from app.video_studio.script_review import evaluate_script_nine_checks_async
from app.video_studio.script_schemas import (
    STAGE2_CHECK_KEYS,
    build_taobao_storyboard_schema,
    evaluate_script_nine_checks,
    normalize_stage2_checks,
)

pytestmark = pytest.mark.unit


def _setup_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    vibe_home = tmp_path / 'vibe_home'
    vibe_home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv('VIBE_HOME', str(vibe_home))
    monkeypatch.setattr('app.vision.VISION_CONFIG_PATH', vibe_home / 'vision.json')
    monkeypatch.delenv('MAGPIE_BASE_URL', raising=False)
    monkeypatch.delenv('MAGPIE_API_KEY', raising=False)
    monkeypatch.delenv('VIDEO_STUDIO_DIR', raising=False)
    return vibe_home


def _create_project_with_asset(tmp_path: Path):
    proj = storage.create_project_sync(
        CreateProjectRequest(
            title='便携无线榨汁杯',
            product_name='便携无线榨汁杯',
            selling_points=['30秒鲜榨', '无线便携'],
            pain_points=['传统榨汁机难清洗'],
            aspect_ratio='3:4',
        )
    )
    img_path = tmp_path / 'cup.png'
    Image.new('RGB', (200, 200), (242, 244, 248)).save(img_path, format='PNG')
    proj, asset = storage.store_project_asset_sync(
        proj.id,
        raw_bytes=img_path.read_bytes(),
        width=200,
        height=200,
        ext='png',
        source_type='upload',
        source_name='cup.png',
    )
    return proj, asset


def _good_payload(asset_id: str) -> dict:
    return {
        'summary': '便携无线榨汁杯痛点反转展示',
        'voiceover_script': '出门想喝鲜榨太麻烦？试试这款无线榨汁杯，30秒鲜榨随身带。',
        'shots': [
            {
                'shot_id': 'S1',
                'shot_index': 1,
                'start_sec': 0.0,
                'end_sec': 2.5,
                'duration_sec': 2.5,
                'camera_move': '俯拍推近',
                'visual_prompt': 'Portable blender cup placed on bright kitchen counter',
                'spoken_line': '出门想喝鲜榨太麻烦？',
                'subtitle_text': '拒绝笨重插电榨汁机',
                'image_asset_id': asset_id,
            },
            {
                'shot_id': 'S2',
                'shot_index': 2,
                'start_sec': 2.5,
                'end_sec': 6.0,
                'duration_sec': 3.5,
                'camera_move': '特写环绕',
                'visual_prompt': 'Hand holding wireless juicer blending fresh fruit smoothie',
                'spoken_line': '试试这款无线榨汁杯，30秒鲜榨随身带。',
                'subtitle_text': '30秒鲜榨 · 无线便携',
                'image_asset_id': asset_id,
            },
        ],
    }


def test_nine_checks_all_pass_and_legacy_alias_normalization(tmp_path, monkeypatch):
    _setup_env(tmp_path, monkeypatch)
    _proj, asset = _create_project_with_asset(tmp_path)
    report = evaluate_script_nine_checks(
        _good_payload(asset.asset_id),
        valid_asset_ids=[asset.asset_id],
        has_spoken_line=True,
        product_name='便携无线榨汁杯',
        selling_points=['30秒鲜榨', '无线便携'],
        expected_shot_count=2,
    )
    assert report.ok is True
    assert report.passed_count == 9
    assert report.total_count == 9
    assert tuple(report.checks.keys()) == STAGE2_CHECK_KEYS
    for item in report.items:
        assert item.passed is True
        assert item.reason.strip() != ''
        assert item.source == 'heuristic'

    normalized = normalize_stage2_checks({'guCount': True, 'crossGuContinuity': True})
    assert normalized['shotCount'] is True
    assert normalized['shotContinuity'] is True
    assert normalized['productMigration'] is False


def test_nine_checks_catch_each_failure_mode_with_chinese_reason(tmp_path, monkeypatch):
    _setup_env(tmp_path, monkeypatch)
    _proj, asset = _create_project_with_asset(tmp_path)
    base = _good_payload(asset.asset_id)

    # 1. shotCount mismatch
    rep_count = evaluate_script_nine_checks(
        base, valid_asset_ids=[asset.asset_id], expected_shot_count=4
    )
    assert rep_count.checks['shotCount'] is False
    assert '4' in next(i for i in rep_count.items if i.key == 'shotCount').reason

    # 2. marketingStructure missing summary
    bad_struct = {**base, 'summary': ''}
    rep_struct = evaluate_script_nine_checks(bad_struct, valid_asset_ids=[asset.asset_id])
    assert rep_struct.checks['marketingStructure'] is False

    # 3. productMigration missing product & selling points or legacy moss residue
    bad_mig = {
        **base,
        'summary': '通用家居好物推荐',
        'voiceover_script': '日常出门带一瓶水，轻松补水很方便。',
        'shots': [
            {
                **base['shots'][0],
                'spoken_line': '日常出门带一瓶水，',
                'subtitle_text': '出门补水',
            },
            {
                **base['shots'][1],
                'spoken_line': '轻松补水很方便。',
                'subtitle_text': '轻便出行',
            },
        ],
    }
    rep_mig = evaluate_script_nine_checks(
        bad_mig,
        valid_asset_ids=[asset.asset_id],
        product_name='便携无线榨汁杯',
        selling_points=['30秒鲜榨'],
    )
    assert rep_mig.checks['productMigration'] is False
    assert '便携无线榨汁杯' in next(
        i for i in rep_mig.items if i.key == 'productMigration'
    ).reason

    # 4. noFabricatedProductInfo catches ungrounded promo & extreme words
    bad_fab = {
        **base,
        'voiceover_script': '出门想喝鲜榨太麻烦？全网第一无线榨汁杯前50名免费送。',
    }
    rep_fab = evaluate_script_nine_checks(
        bad_fab,
        valid_asset_ids=[asset.asset_id],
        product_name='便携无线榨汁杯',
        selling_points=['30秒鲜榨'],
    )
    assert rep_fab.checks['noFabricatedProductInfo'] is False

    # 5. spokenWindowFit catches overcrowded line in short 1.0s shot
    bad_win = {
        **base,
        'shots': [
            {
                **base['shots'][0],
                'end_sec': 1.0,
                'duration_sec': 1.0,
                'spoken_line': '这句台词实在太长了短短一秒根本不可能完整自然地念完甚至还带了很多解释',
            },
            base['shots'][1],
        ],
    }
    rep_win = evaluate_script_nine_checks(bad_win, valid_asset_ids=[asset.asset_id])
    assert rep_win.checks['spokenWindowFit'] is False

    # 6. visualCompatibility catches bad asset id & replace phrasing
    bad_vis = {
        **base,
        'shots': [
            {
                **base['shots'][0],
                'visual_prompt': 'Replace the original bottle with a cup',
                'image_asset_id': 'asset_missing',
            },
            base['shots'][1],
        ],
    }
    rep_vis = evaluate_script_nine_checks(bad_vis, valid_asset_ids=[asset.asset_id])
    assert rep_vis.checks['visualCompatibility'] is False

    # 7. naturalSpokenStyle catches AI cliche phrasing
    bad_style = {
        **base,
        'voiceover_script': 'Are you tired of bulky blenders? 本产品采用不锈钢刀头。',
    }
    rep_style = evaluate_script_nine_checks(bad_style, valid_asset_ids=[asset.asset_id])
    assert rep_style.checks['naturalSpokenStyle'] is False

    # 8. voiceContinuity catches disconnected voiceover_script
    bad_voice = {
        **base,
        'voiceover_script': '完全不相关的另一段纯英文广告词。',
    }
    rep_voice = evaluate_script_nine_checks(bad_voice, valid_asset_ids=[asset.asset_id])
    assert rep_voice.checks['voiceContinuity'] is False

    # 9. shotContinuity catches timeline gap > 0.5s
    bad_cont = {
        **base,
        'shots': [
            base['shots'][0],
            {**base['shots'][1], 'start_sec': 4.5, 'end_sec': 8.0},
        ],
    }
    rep_cont = evaluate_script_nine_checks(bad_cont, valid_asset_ids=[asset.asset_id])
    assert rep_cont.checks['shotContinuity'] is False


@pytest.mark.asyncio
async def test_nine_checks_plug_into_llm_repair_and_optional_model_review(
    tmp_path, monkeypatch
):
    _setup_env(tmp_path, monkeypatch)
    _proj, asset = _create_project_with_asset(tmp_path)
    schema = build_taobao_storyboard_schema(
        [asset.asset_id],
        has_spoken_line=True,
        product_name='便携无线榨汁杯',
        selling_points=['30秒鲜榨'],
    )

    bad = _good_payload(asset.asset_id)
    bad['voiceover_script'] = '你是不是也觉得榨汁机太重？全网第一好物买一送一。'
    bad['shots'][0]['spoken_line'] = '你是不是也觉得榨汁机太重？'
    bad['shots'][1]['spoken_line'] = '全网第一好物买一送一。'

    assert validate_parsed_payload(bad, schema).ok is False

    prompts_seen: list[str] = []
    replies = iter([
        json.dumps(bad, ensure_ascii=False),
        json.dumps(_good_payload(asset.asset_id), ensure_ascii=False),
    ])

    async def _fake_model(prompt: str) -> str:
        prompts_seen.append(prompt)
        return next(replies)

    outcome = await run_with_repair('生成分镜', schema, _fake_model, max_rounds=3)
    assert outcome.ok is True
    assert outcome.repair_rounds_used == 1
    assert 'nine_check:productMigration' in prompts_seen[1]
    assert 'nine_check:noFabricatedProductInfo' in prompts_seen[1]

    # Default enable_model_review=False never calls model_fn
    called = 0

    async def _review_fn(_prompt: str) -> str:
        nonlocal called
        called += 1
        return json.dumps({
            'naturalSpokenStyle': {
                'passed': False,
                'reason': '模型复核：口播偏书面语，缺少口语感叹词',
            },
            'visualCompatibility': {
                'passed': True,
                'reason': '模型复核：画面动作与无线榨汁场景匹配',
            },
        }, ensure_ascii=False)

    heuristic_only = await evaluate_script_nine_checks_async(
        _good_payload(asset.asset_id),
        enable_model_review=False,
        model_fn=_review_fn,
        valid_asset_ids=[asset.asset_id],
        product_name='便携无线榨汁杯',
        selling_points=['30秒鲜榨'],
    )
    assert called == 0
    assert heuristic_only.model_review_used is False
    assert heuristic_only.ok is True

    with_review = await evaluate_script_nine_checks_async(
        _good_payload(asset.asset_id),
        enable_model_review=True,
        model_fn=_review_fn,
        valid_asset_ids=[asset.asset_id],
        product_name='便携无线榨汁杯',
        selling_points=['30秒鲜榨'],
    )
    assert called == 1
    assert with_review.model_review_used is True
    assert with_review.ok is False
    assert with_review.checks['naturalSpokenStyle'] is False
    assert with_review.checks['visualCompatibility'] is True
    style_item = next(i for i in with_review.items if i.key == 'naturalSpokenStyle')
    assert style_item.source == 'model'
    assert '偏书面语' in style_item.reason


def test_dual_table_markdown_export_from_project_and_stage2_dict(tmp_path, monkeypatch):
    _setup_env(tmp_path, monkeypatch)
    proj, asset = _create_project_with_asset(tmp_path)

    with pytest.raises(VideoStudioError) as empty_err:
        export_project_script_markdown(proj)
    assert empty_err.value.code == 'SCRIPT_NOT_FOUND'
    assert empty_err.value.status_code == 404

    assert format_mm_ss_ms(62.25) == '01:02.250'
    assert len(VISUAL_COLUMNS) == 19
    assert len(AUDIO_COLUMNS) == 15

    proj_with_script = proj.model_copy(
        update={
            'script': ScriptDraftState(
                summary='测试 | 竖线转义\n多行说明',
                voiceover_script='试试这款无线榨汁杯，30秒鲜榨。',
                shots=[
                    StoryboardShot(
                        shot_id='S1',
                        shot_index=1,
                        start_sec=0.0,
                        end_sec=2.5,
                        duration_sec=2.5,
                        camera_move='俯拍推近',
                        visual_prompt='Cup on table | sunlight\nnext line',
                        spoken_line='试试这款无线榨汁杯，',
                        subtitle_text='无线便携',
                        image_asset_id=asset.asset_id,
                    ),
                    StoryboardShot(
                        shot_id='S2',
                        shot_index=2,
                        start_sec=2.5,
                        end_sec=5.5,
                        duration_sec=3.0,
                        camera_move='特写',
                        visual_prompt='Blending smoothie',
                        spoken_line='30秒鲜榨。',
                        subtitle_text='30秒鲜榨',
                        image_asset_id=asset.asset_id,
                    ),
                ],
            )
        }
    )
    exported = export_project_script_markdown(proj_with_script)
    assert len(exported['shot_rows']) == 2
    assert len(exported['audio_rows']) == 2
    assert exported['shot_rows'][0]['开始时间'] == '00:00.000'
    assert exported['shot_rows'][1]['结束时间'] == '00:05.500'
    md = exported['markdown']
    assert '# 产品迁移后镜头画面表' in md
    assert '# 产品迁移后语音对白表' in md
    assert 'Cup on table \\| sunlight<br>next line' in md
    assert '| 镜头编号 | 开始时间 |' in md
    assert '| 镜头编号 | 改写后英文口播 |' in md

    # Also supports Stage 2 dual-table dict directly
    stage2_dict = {
        '迁移策略': '08 Before / After 型',
        '视轨': [
            {col: f'v_{col}' for col in VISUAL_COLUMNS}
            | {'镜头编号': '镜头1', '开始时间': '00:00.000', '结束时间': '00:03.000', '持续时间': '00:03.000'}
        ],
        '听轨': [
            {col: f'a_{col}' for col in AUDIO_COLUMNS}
            | {'镜头编号': '镜头1', '改写后英文口播': '[Character A]: Ready!', '中文翻译': '[成年女性A]: 准备好了！'}
        ],
    }
    shot_r, audio_r = derive_dual_track_rows(stage2_dict)
    assert len(shot_r) == 1 and len(audio_r) == 1
    md2 = render_dual_table_markdown(stage2_dict)
    assert '[Character A]: Ready!' in md2
    assert '[成年女性A]: 准备好了！' in md2


def test_router_checks_and_export_endpoints(tmp_path, monkeypatch):
    _setup_env(tmp_path, monkeypatch)
    proj, asset = _create_project_with_asset(tmp_path)

    bad_payload = _good_payload(asset.asset_id)
    bad_payload['voiceover_script'] = '你是不是也觉得传统方式麻烦？'
    bad_payload['shots'][0]['spoken_line'] = '你是不是也觉得传统方式麻烦？'
    bad_payload['shots'][1]['spoken_line'] = ''

    def _save_bad(curr):
        return curr.model_copy(
            update={
                'script': ScriptDraftState(
                    summary=bad_payload['summary'],
                    voiceover_script=bad_payload['voiceover_script'],
                    shots=[StoryboardShot(**s) for s in bad_payload['shots']],
                )
            }
        )

    storage.update_project_sync(proj.id, _save_bad)

    gateway_calls = 0

    def _mock_handler(request: httpx.Request) -> httpx.Response:
        nonlocal gateway_calls
        gateway_calls += 1
        body = json.loads(request.content.decode('utf-8'))
        prompt = body['messages'][0]['content']
        if '淘宝短视频审片专家' in prompt:
            return httpx.Response(
                200,
                json={
                    'choices': [{
                        'message': {
                            'content': json.dumps({
                                'naturalSpokenStyle': {
                                    'passed': True,
                                    'reason': '模型复核：语气自然口语化',
                                },
                                'visualCompatibility': {
                                    'passed': True,
                                    'reason': '模型复核：画面动作匹配',
                                },
                            }, ensure_ascii=False)
                        }
                    }]
                },
            )
        return httpx.Response(
            200,
            json={
                'choices': [{
                    'message': {
                        'content': json.dumps(
                            _good_payload(asset.asset_id), ensure_ascii=False
                        )
                    }
                }]
            },
        )

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(_mock_handler))
    app = FastAPI()
    app.include_router(video_studio_router)
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id='u-1', username='tester', role='admin'
    )
    app.dependency_overrides[get_script_check_gateway_client] = lambda: mock_client

    with TestClient(app) as client:
        # 1. Default heuristic checks make zero gateway calls
        res_heur = client.post(
            f'/api/video-studio/projects/{proj.id}/script/checks',
            json={},
        )
        assert res_heur.status_code == 200
        data_h = res_heur.json()
        assert gateway_calls == 0
        assert data_h['report']['ok'] is False
        assert data_h['report']['checks']['naturalSpokenStyle'] is False
        assert data_h['report']['checks']['productMigration'] is False

        # 2. auto_repair=True fails closed without gateway credentials
        res_nocred = client.post(
            f'/api/video-studio/projects/{proj.id}/script/checks',
            json={'auto_repair': True, 'model': 'auto/gemini-4-hydrogen'},
        )
        assert res_nocred.status_code == 400
        assert res_nocred.json()['detail']['code'] in (
            'GATEWAY_NOT_CONFIGURED',
            'MISSING_CREDENTIALS',
        )

        # 3. With gateway configured, auto_repair=True repairs and persists script
        monkeypatch.setenv('MAGPIE_BASE_URL', 'https://gateway.example.com')
        monkeypatch.setenv('MAGPIE_API_KEY', 'sk-offline-test')
        res_rep = client.post(
            f'/api/video-studio/projects/{proj.id}/script/checks',
            json={
                'auto_repair': True,
                'enable_model_review': True,
                'model': 'auto/gemini-4-hydrogen',
                'repair_max_rounds': 2,
            },
        )
        assert res_rep.status_code == 200
        rep_body = res_rep.json()
        assert rep_body['repaired'] is True
        assert rep_body['report']['ok'] is True
        assert rep_body['report']['passed_count'] == 9

        # 4. Export JSON & raw Markdown
        exp_json = client.get(
            f'/api/video-studio/projects/{proj.id}/script/export'
        )
        assert exp_json.status_code == 200
        ej = exp_json.json()
        assert len(ej['shot_columns']) == 19
        assert len(ej['audio_columns']) == 15
        assert len(ej['shot_rows']) == 2
        assert len(ej['audio_rows']) == 2

        exp_md = client.get(
            f'/api/video-studio/projects/{proj.id}/script/export?format=markdown'
        )
        assert exp_md.status_code == 200
        assert 'text/markdown' in exp_md.headers['content-type']
        assert '.md' in exp_md.headers['content-disposition']
        assert '# 产品迁移后镜头画面表' in exp_md.text
        assert '# 产品迁移后语音对白表' in exp_md.text
